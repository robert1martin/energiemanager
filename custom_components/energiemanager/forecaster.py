"""Forecast manager: prices, PV and load as 15 minute series (stage 4)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .calc import Tariff, energy_to_kwh, power_to_w
from .const import (
    CONF_HOUSE_POWER,
    CONF_OUTDOOR_TEMP,
    CONF_PV_AC_ENERGY,
    CONF_PV_AC_FORECAST,
    CONF_PV_DC_ENERGY,
    CONF_PV_DC_FORECAST,
    CONF_SPOT_PRICE,
    CONF_WEATHER,
    CONF_Z1_EXPORT,
    CONF_Z1_IMPORT,
    CONF_Z2_EXPORT,
    CONF_Z2_IMPORT,
    CONF_Z3_EXPORT,
    CONF_Z3_IMPORT,
    DOMAIN,
    FORECAST_HORIZON_H,
    HISTORY_DAYS,
)
from .forecast import (
    SLOT,
    LoadProfile,
    PvCorrection,
    build_load_samples,
    hourly_changes,
    parse_price_data,
    parse_pv_attributes,
    slot_grid,
    temperature_series,
)
from .prices import price_to_eur_kwh

_LOGGER = logging.getLogger(__name__)

LOADS = ("secondary", "wp", "main")
STORE_VERSION = 1


@dataclass
class ForecastData:
    """Forecast snapshot (lists aligned with ``slots``)."""

    slots: list[datetime] = field(default_factory=list)
    spot: list[float | None] = field(default_factory=list)
    buy: list[float | None] = field(default_factory=list)
    sell: list[float | None] = field(default_factory=list)
    pv_ac: list[float] = field(default_factory=list)
    pv_dc: list[float] = field(default_factory=list)
    temp: list[float | None] = field(default_factory=list)
    load: dict[str, list[float]] = field(default_factory=dict)
    pv_factor: dict[str, float] = field(default_factory=dict)
    pv_day_kwh: dict[str, dict[str, float]] = field(default_factory=dict)
    load_info: dict[str, dict] = field(default_factory=dict)
    stats_info: dict[str, int] = field(default_factory=dict)
    price_horizon: datetime | None = None
    updated: datetime | None = None


class Forecaster:
    """Collect and compute forecasts."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any], tariff: Tariff) -> None:
        """Initialize."""
        self.hass = hass
        self.config = config
        self.tariff = tariff
        self.data = ForecastData()
        self.unit_names: dict[str, str] = {}
        self.profiles = {name: LoadProfile() for name in LOADS}
        self.pv_corr = {"ac": PvCorrection(), "dc": PvCorrection()}
        self.stats_info: dict[str, int] = {}
        self._store: Store = Store(hass, STORE_VERSION, f"{DOMAIN}_forecast")
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._weather_fc: list[dict] = []
        self._last_pv_slot: dict[str, tuple[datetime, float]] = {}
        self._started_unsub: CALLBACK_TYPE | None = None
        # periods excluded from learning the heat pump profile [(start, end|None)]
        self.wp_exclusions: list[tuple[datetime, datetime | None]] = []

    # -- lifecycle -----------------------------------------------------------

    async def async_start(self) -> None:
        """Load state, fit models and schedule updates."""
        stored = await self._store.async_load() or {}
        for k in self.pv_corr:
            self.pv_corr[k] = PvCorrection.from_dict(stored.get("pv_corr", {}).get(k))
        self.wp_exclusions = [
            (datetime.fromisoformat(a), datetime.fromisoformat(b) if b else None)
            for a, b in stored.get("wp_exclusions", [])
        ]
        watch = [self.config[k] for k in (CONF_SPOT_PRICE, CONF_PV_AC_FORECAST, CONF_PV_DC_FORECAST) if self.config.get(k)]
        watch += [e.replace("_today", "_tomorrow") for e in watch if "_today" in e]
        if watch:
            self._unsubs.append(async_track_state_change_event(self.hass, watch, self._on_input_change))
        # every 15 minutes: rebuild series, account PV correction
        self._unsubs.append(async_track_time_change(self.hass, self._on_quarter, minute=[0, 15, 30, 45], second=5))
        # nightly: refit load profiles
        self._unsubs.append(async_track_time_change(self.hass, self._on_nightly, hour=3, minute=7, second=0))
        # other integrations (open-meteo, weather, recorder) may still be
        # loading: run the initial fit once HA has fully started
        if self.hass.state is CoreState.running:
            self.hass.async_create_task(self._async_initial())
        else:
            self._started_unsub = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, self._on_started
            )

    async def _on_started(self, _event: Any) -> None:
        self._started_unsub = None  # consumed by the bus
        await self._async_initial()

    async def _async_initial(self) -> None:
        await self.async_refit()
        await self.async_refresh_weather()
        self.async_rebuild()

    @callback
    def async_stop(self) -> None:
        """Stop."""
        if self._started_unsub is not None:
            self._started_unsub()
            self._started_unsub = None
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    @callback
    def async_add_listener(self, update_cb: Callable[[], None]) -> CALLBACK_TYPE:
        """Register an entity update callback."""
        self._listeners.append(update_cb)

        @callback
        def remove() -> None:
            self._listeners.remove(update_cb)

        return remove

    # -- events --------------------------------------------------------------

    @callback
    def _on_input_change(self, _event: Any) -> None:
        self.async_rebuild()

    async def _on_quarter(self, now: datetime) -> None:
        self._account_pv(now)
        if now.minute == 0:
            await self.async_refresh_weather()
        self.async_rebuild()
        self._save()

    async def _on_nightly(self, _now: datetime) -> None:
        await self.async_refit()
        self.async_rebuild()

    # -- inputs --------------------------------------------------------------

    def _state(self, key: str):
        entity_id = self.config.get(key)
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return st

    def _float_state(self, key: str) -> float | None:
        st = self._state(key)
        try:
            return float(st.state) if st else None
        except ValueError:
            return None

    async def async_refresh_weather(self) -> None:
        """Fetch hourly forecast of the weather entity."""
        entity_id = self.config.get(CONF_WEATHER)
        if not entity_id or self.hass.states.get(entity_id) is None:
            self._weather_fc = []
            return
        try:
            resp = await self.hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
                blocking=True, return_response=True,
            )
            self._weather_fc = list((resp or {}).get(entity_id, {}).get("forecast", []))
        except Exception as err:  # noqa: BLE001 - weather is optional
            _LOGGER.debug("Weather forecast unavailable: %s", err)
            self._weather_fc = []

    def _pv_series(self, key: str) -> dict[datetime, float]:
        st = self._state(key)
        return parse_pv_attributes(st.attributes) if st else {}

    def _pv_series_two_days(self, key: str) -> dict[datetime, float]:
        """today sensor + matching tomorrow sensor (…_today_x -> …_tomorrow_x)."""
        series = self._pv_series(key)
        entity_id = self.config.get(key) or ""
        if "_today" in entity_id:
            tomorrow = self.hass.states.get(entity_id.replace("_today", "_tomorrow"))
            if tomorrow is not None:
                series.update(parse_pv_attributes(tomorrow.attributes))
        return series

    # -- PV correction -------------------------------------------------------

    def _account_pv(self, now: datetime) -> None:
        """Compare forecast and actual PV energy of the elapsed slot."""
        local = dt_util.as_local(now)
        slot = local.replace(second=0, microsecond=0) - SLOT
        for name, energy_key, fc_key in (
            ("ac", CONF_PV_AC_ENERGY, CONF_PV_AC_FORECAST),
            ("dc", CONF_PV_DC_ENERGY, CONF_PV_DC_FORECAST),
        ):
            st = self._state(energy_key)
            if st is None or not self.config.get(fc_key):
                continue
            try:
                total = energy_to_kwh(float(st.state), st.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
            except ValueError:
                continue
            last = self._last_pv_slot.get(name)
            self._last_pv_slot[name] = (local, total)
            if last is None or not (0 <= total - last[1] < 10) or (local - last[0]) > 2 * SLOT:
                continue
            fc_w = self._pv_series(fc_key).get(slot)
            if fc_w is None:
                continue
            self.pv_corr[name].add(slot.date().isoformat(), total - last[1], fc_w / 4000)

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {
                "pv_corr": {k: v.as_dict() for k, v in self.pv_corr.items()},
                "wp_exclusions": [
                    (a.isoformat(), b.isoformat() if b else None) for a, b in self.wp_exclusions
                ],
            },
            5,
        )

    # -- load models ---------------------------------------------------------

    async def async_refit(self) -> None:
        """Fit load profiles from recorder long term statistics."""
        try:
            from homeassistant.components.recorder import get_instance  # noqa: PLC0415
            from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
                statistics_during_period,
            )
        except ImportError:
            return
        if "recorder" not in self.hass.config.components:
            return
        keys = {
            "z1_import": self.config.get(CONF_Z1_IMPORT),
            "z1_export": self.config.get(CONF_Z1_EXPORT),
            "z2_import": self.config.get(CONF_Z2_IMPORT),
            "z2_export": self.config.get(CONF_Z2_EXPORT),
            "z3_import": self.config.get(CONF_Z3_IMPORT),
            "z3_export": self.config.get(CONF_Z3_EXPORT),
            "house_power": self.config.get(CONF_HOUSE_POWER),
            "temp": self.config.get(CONF_OUTDOOR_TEMP),
        }
        energy_ids = {v for k, v in keys.items() if v and k not in ("house_power", "temp")}
        mean_ids = {v for k, v in keys.items() if v and k in ("house_power", "temp")}
        now = dt_util.utcnow()
        start = now - timedelta(days=HISTORY_DAYS)
        recorder = get_instance(self.hass)
        try:
            energy = await recorder.async_add_executor_job(
                statistics_during_period, self.hass, start, None, energy_ids, "hour",
                {"energy": "kWh"}, {"change"},
            )
            means = await recorder.async_add_executor_job(
                statistics_during_period, self.hass, start, None, mean_ids, "hour",
                {"power": "W", "temperature": "°C"}, {"mean"},
            ) if mean_ids else {}
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not read statistics: %s", err)
            return
        stats = {sid: hourly_changes(rows, "change") for sid, rows in energy.items()}
        stats.update({sid: hourly_changes(rows, "mean") for sid, rows in means.items()})
        # diagnostics: hours of statistics per input (0 = no long term statistics)
        self.stats_info = {role: len(stats.get(sid, {})) for role, sid in keys.items() if sid}
        samples = build_load_samples(stats, keys, dt_util.get_default_time_zone())
        local_now = dt_util.as_local(now)
        samples["wp"] = [
            s for s in samples["wp"]
            if not any(a <= s.start < (b or local_now + timedelta(days=1)) for a, b in self.wp_exclusions)
        ]
        for name in LOADS:
            self.profiles[name].fit(samples[name], local_now, use_temp=(name == "wp"))
        _LOGGER.debug("Load profiles fitted: %s", {n: p.info() for n, p in self.profiles.items()})

    # -- build ---------------------------------------------------------------

    @callback
    def async_rebuild(self) -> None:
        """Rebuild all series on the slot grid."""
        now = dt_util.now()
        slots = slot_grid(now, FORECAST_HORIZON_H)
        d = ForecastData(slots=slots, updated=dt_util.utcnow())

        # prices
        spot_map: dict[datetime, float] = {}
        if st := self._state(CONF_SPOT_PRICE):
            unit = st.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            spot_map = parse_price_data(st.attributes.get("data", []), factor=price_to_eur_kwh(1.0, unit))
        d.spot = [spot_map.get(s) for s in slots]
        d.sell = [self.tariff.sell_price(p) if p is not None else None for p in d.spot]
        d.buy = [self.tariff.buy_price(p) for p in d.spot]
        known = [s for s, p in zip(slots, d.spot, strict=True) if p is not None]
        d.price_horizon = known[-1] + SLOT if known else None

        # PV (W per slot, corrected)
        for name, key in (("ac", CONF_PV_AC_FORECAST), ("dc", CONF_PV_DC_FORECAST)):
            series = self._pv_series_two_days(key)
            f = self.pv_corr[name].factor
            d.pv_factor[name] = round(f, 3)
            setattr(d, f"pv_{name}", [round(series.get(s, 0.0) * f, 1) for s in slots])
            # whole calendar days (incl. elapsed slots of today), corrected
            today = now.date()
            day_sum = {"today": 0.0, "tomorrow": 0.0}
            for s, w in series.items():
                if s.date() == today:
                    day_sum["today"] += w / 4000 * f
                elif s.date() == today + timedelta(days=1):
                    day_sum["tomorrow"] += w / 4000 * f
            d.pv_day_kwh[name] = day_sum

        # temperature and loads
        fallback = self._float_state(CONF_OUTDOOR_TEMP)
        d.temp = temperature_series(self._weather_fc, slots, fallback)
        for name, prof in self.profiles.items():
            d.load[name] = [round(prof.predict_kw(s, t) * 1000, 1) for s, t in zip(slots, d.temp, strict=True)]
            d.load_info[name] = prof.info()
        d.stats_info = dict(self.stats_info)

        self.data = d
        for cb in list(self._listeners):
            cb()

    # -- learning pause ----------------------------------------------------

    @property
    def wp_learning_paused(self) -> bool:
        """True while an open exclusion period exists."""
        return bool(self.wp_exclusions) and self.wp_exclusions[-1][1] is None

    async def async_set_wp_learning_paused(self, paused: bool, since: datetime | None = None) -> None:
        """Start/stop excluding heat pump hours from learning."""
        now = dt_util.now()
        if paused and not self.wp_learning_paused:
            self.wp_exclusions.append((since or now, None))
        elif not paused and self.wp_learning_paused:
            self.wp_exclusions[-1] = (self.wp_exclusions[-1][0], now)
        # keep only exclusions within the history window
        horizon = now - timedelta(days=HISTORY_DAYS)
        self.wp_exclusions = [(a, b) for a, b in self.wp_exclusions if b is None or b > horizon]
        self._save()
        await self.async_refit()
        self.async_rebuild()

    # -- helpers for entities ----------------------------------------------

    def current(self, series: list) -> Any:
        """Value of the current slot."""
        return series[0] if series else None

    def energy_kwh(self, series: list[float], hours: float | None = None, day_offset: int | None = None) -> float:
        """Sum of a W series as kWh (next hours or a local calendar day)."""
        if not self.data.slots:
            return 0.0
        total = 0.0
        if day_offset is not None:
            day = (dt_util.now() + timedelta(days=day_offset)).date()
            for s, v in zip(self.data.slots, series, strict=True):
                if s.date() == day:
                    total += v / 4000
            return total
        n = int((hours or 0) * 4)
        return sum(series[:n]) / 4000


def power_w(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read a power sensor in W."""
    st = hass.states.get(entity_id) if entity_id else None
    if st is None:
        return None
    try:
        return power_to_w(float(st.state), st.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
    except ValueError:
        return None
