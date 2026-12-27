"""Data collection for the Energiemanager integration (stage 1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import Any

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .calc import (
    IdleEstimator,
    EnergyIntegrator,
    Flows,
    COST_KEYS,
    MeterDeltaCounter,
    Tariff,
    compute_flows,
    cost_increments,
    energy_to_kwh,
    power_to_w,
)
from .const import (
    CONF_ACIN_POWER,
    CONF_BAT_POWER,
    CONF_BAT_SOC,
    CONF_HOUSE_POWER,
    DOMAIN,
    CONF_NAME_MAIN,
    CONF_NAME_SECONDARY,
    CONF_SPOT_PRICE,
    CONF_INVERT_ACIN,
    CONF_INVERT_BAT,
    CONF_PV_AC_ENERGY,
    CONF_PV_AC_POWER,
    CONF_PV_DC_ENERGY,
    CONF_PV_DC_POWER,
    CONF_Z1_EXPORT,
    CONF_Z1_IMPORT,
    CONF_Z1_POWER,
    CONF_Z2_EXPORT,
    CONF_Z2_IMPORT,
    CONF_Z2_POWER,
    CONF_Z3_EXPORT,
    CONF_Z3_IMPORT,
    CONF_Z3_POWER,
    MAX_GAP_S,
    MIN_RECALC_S,
    REQUIRED_POWER,
    UPDATE_INTERVAL_S,
    DEFAULT_NAME_MAIN,
    DEFAULT_NAME_SECONDARY,
)

from .prices import price_to_eur_kwh  # noqa: E402

_LOGGER = logging.getLogger(__name__)

POWER_KEYS = (
    CONF_Z1_POWER,
    CONF_Z2_POWER,
    CONF_Z3_POWER,
    CONF_PV_AC_POWER,
    CONF_PV_DC_POWER,
    CONF_BAT_POWER,
    CONF_ACIN_POWER,
    CONF_HOUSE_POWER,
)
ENERGY_KEYS = (
    CONF_Z1_IMPORT,
    CONF_Z1_EXPORT,
    CONF_Z2_IMPORT,
    CONF_Z2_EXPORT,
    CONF_Z3_IMPORT,
    CONF_Z3_EXPORT,
    CONF_PV_AC_ENERGY,
    CONF_PV_DC_ENERGY,
)

# Flow keys that are integrated into energy counters
INTEGRATED_FLOWS = (
    "load_secondary",
    "secondary_grid",
    "secondary_own",
    "load_wp",
    "wp_grid",
    "wp_own",
    "load_main",
    "main_grid",
    "main_own",
    "grid_to_battery",
    "inverter_losses",
    "grid_import",
    "grid_export",
)



@dataclass
class EnergyData:
    """Snapshot published to entities."""

    available: bool = False
    flows: Flows | None = None
    soc: float | None = None
    spot: float | None = None
    main_method: str | None = None
    meter_secondary_kwh: float | None = None
    meter_wp_kwh: float | None = None
    energy: dict[str, float] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)


class EnergyCoordinator:
    """Read input sensors, compute flows and integrate energies."""

    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:
        """Initialize."""
        self.hass = hass
        self.config = config
        self.data = EnergyData()
        self.integrator = EnergyIntegrator(max_gap_s=MAX_GAP_S)
        # Exact consumption from bidirectional meter registers (delta based)
        self.meter_secondary = MeterDeltaCounter()
        self.meter_wp = MeterDeltaCounter()
        self.tariff = Tariff()
        self.unit_names = {
            "main": config.get(CONF_NAME_MAIN) or DEFAULT_NAME_MAIN,
            "secondary": config.get(CONF_NAME_SECONDARY) or DEFAULT_NAME_SECONDARY,
        }
        self.forecaster: Any = None  # set in __init__.async_setup_entry
        self.planner: Any = None
        self.costs: dict[str, float] = {}
        self.idle = IdleEstimator()
        self._idle_store = Store(hass, 1, f"{DOMAIN}_idle")
        self._cost_ts: float | None = None
        self._cost_energy_ref: dict[str, float] = {}
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._last_calc = 0.0
        self._pending: CALLBACK_TYPE | None = None

    # -- lifecycle ---------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Start listening to input sensors."""
        entities = [
            self.config[k]
            for k in POWER_KEYS + ENERGY_KEYS + (CONF_BAT_SOC, CONF_SPOT_PRICE)
            if self.config.get(k)
        ]
        self._unsubs.append(
            async_track_state_change_event(self.hass, entities, self._on_state_change)
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._on_tick, timedelta(seconds=UPDATE_INTERVAL_S)
            )
        )
        self._recalculate()

    @callback
    def async_stop(self) -> None:
        """Stop listening."""
        # Account energy up to now before shutting down
        self._recalculate()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._pending:
            self._pending()
            self._pending = None

    @callback
    def async_add_listener(self, update_cb: Callable[[], None]) -> CALLBACK_TYPE:
        """Register an entity update callback."""
        self._listeners.append(update_cb)

        @callback
        def remove() -> None:
            self._listeners.remove(update_cb)

        return remove

    # -- event handling ----------------------------------------------------

    @callback
    def _on_state_change(self, event: Event) -> None:
        now = dt_util.utcnow().timestamp()
        wait = self._last_calc + MIN_RECALC_S - now
        if wait <= 0:
            self._recalculate()
        elif self._pending is None:
            self._pending = async_call_later(self.hass, wait, self._on_delayed)

    @callback
    def _on_delayed(self, _now: Any) -> None:
        self._pending = None
        self._recalculate()

    @callback
    def _on_tick(self, _now: Any) -> None:
        self._recalculate()

    # -- reading -----------------------------------------------------------

    def _read(self, key: str, converter: Callable[[float, str | None], float] | None) -> float | None:
        entity_id = self.config.get(key)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        if converter is None:
            return value
        return converter(value, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))

    def _read_power(self, key: str, invert: bool = False) -> float | None:
        value = self._read(key, power_to_w)
        if value is not None and invert:
            value = -value
        return value

    # -- calculation -------------------------------------------------------

    @callback
    def _recalculate(self) -> None:
        now = dt_util.utcnow().timestamp()
        self._last_calc = now
        data = EnergyData()

        powers = {
            k: self._read_power(k)
            for k in (CONF_Z1_POWER, CONF_Z2_POWER, CONF_Z3_POWER, CONF_PV_AC_POWER, CONF_PV_DC_POWER)
        }
        p_bat = self._read_power(CONF_BAT_POWER, self.config.get(CONF_INVERT_BAT, False))
        p_acin = self._read_power(CONF_ACIN_POWER, self.config.get(CONF_INVERT_ACIN, False))
        p_house = self._read_power(CONF_HOUSE_POWER)
        data.soc = self._read(CONF_BAT_SOC, None)
        data.spot = self._read(CONF_SPOT_PRICE, price_to_eur_kwh)

        all_powers = {
            **powers,
            CONF_BAT_POWER: p_bat,
            CONF_ACIN_POWER: p_acin,
            CONF_HOUSE_POWER: p_house,
        }
        data.missing = [
            self.config[k] for k in POWER_KEYS if self.config.get(k) and all_powers[k] is None
        ]

        if any(powers[k] is None for k in REQUIRED_POWER):
            # Z1..Z3 are mandatory - without them nothing meaningful can be computed
            self.integrator.reset_reference()
            data.available = False
        else:
            flows = compute_flows(
                p1=powers[CONF_Z1_POWER],
                p2=powers[CONF_Z2_POWER],
                p3=powers[CONF_Z3_POWER],
                p_pv_ac=powers[CONF_PV_AC_POWER] or 0.0,
                p_pv_dc=powers[CONF_PV_DC_POWER] or 0.0,
                p_bat=p_bat,
                p_acin=p_acin,
                p_house=p_house,
            )
            data.available = True
            data.flows = flows
            if p_acin is not None:
                data.main_method = "acin"
            elif p_house is not None:
                data.main_method = "house_consumption"
            elif p_bat is not None:
                data.main_method = "dc_balance"
            fd = flows.as_dict()
            self.integrator.update(now, {k: fd[k] for k in INTEGRATED_FLOWS})
            if flows.multi_ac is not None and flows.inverter_losses is not None and p_bat is not None:
                if self.idle.add(now, flows.multi_ac, flows.inverter_losses, p_bat, flows.pv_dc):
                    self._idle_learned()

        data.energy = dict(self.integrator.totals)
        data.meter_secondary_kwh = self._meter_update(
            self.meter_secondary, CONF_Z1_IMPORT, CONF_Z1_EXPORT, CONF_Z2_IMPORT, CONF_Z2_EXPORT
        )
        data.meter_wp_kwh = self._meter_update(
            self.meter_wp, CONF_Z2_IMPORT, CONF_Z2_EXPORT, CONF_Z3_IMPORT, CONF_Z3_EXPORT
        )

        self._update_costs(now, data.spot)

        self.data = data
        for update_cb in list(self._listeners):
            update_cb()

    def _meter_update(
        self, counter: MeterDeltaCounter, ui: str, ue: str, di: str, de: str
    ) -> float | None:
        values = [self._read(k, energy_to_kwh) for k in (ui, ue, di, de)]
        if all(v is not None for v in values):
            counter.update(*values)  # type: ignore[arg-type]
        return counter.total if counter.initialized else None

    # -- idle consumption learning ----------------------------------------

    async def async_load_idle(self) -> None:
        """Restore the idle estimator."""
        self.idle.restore(await self._idle_store.async_load())

    @callback
    def _idle_learned(self) -> None:
        self._idle_store.async_delay_save(self.idle.as_dict, 600)
        if self.planner is not None:
            self.planner.idle_windows = (self.idle.on["n"], self.idle.sb["n"])
            eta = self.idle.eta_discharge
            self.planner.idle_eta = None if eta is None else round(eta, 4)
            self.planner.async_idle_learned(self.idle.idle_on, self.idle.idle_standby)

    # -- billing -----------------------------------------------------------

    def restore_cost(self, key: str, value: float) -> None:
        """Restore a cost counter after restart."""
        self.costs[key] = value + self.costs.get(key, 0.0)

    @callback
    def async_set_tariff(self, key: str, value: float) -> None:
        """Change a tariff parameter (applies to future increments only)."""
        if getattr(self.tariff, key) == value:
            return
        setattr(self.tariff, key, value)
        if self._unsubs:  # running: account up to now with old values, then publish
            self._recalculate()
            if self.forecaster is not None:
                self.forecaster.async_rebuild()  # triggers replanning

    def _update_costs(self, now: float, spot: float | None) -> None:
        """Accrue costs from energy counter deltas and elapsed time."""
        totals = self.integrator.totals
        if self._cost_ts is None:
            self._cost_ts = now
            self._cost_energy_ref = dict(totals)
            return
        deltas = {k: v - self._cost_energy_ref.get(k, v) for k, v in totals.items()}
        inc = cost_increments(deltas, now - self._cost_ts, self.tariff, spot)
        for key in COST_KEYS:
            if key in inc:
                self.costs[key] = self.costs.get(key, 0.0) + inc[key]
        self._cost_ts = now
        self._cost_energy_ref = dict(totals)
