"""Planner: runs the optimizer on the forecasts (stage 5, simulation only)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields
from datetime import datetime
import logging
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .calc import Tariff
from .forecast import SLOT
from .forecaster import Forecaster
from .optimizer import BatteryParams, Plan, SlotInput, arbitrage_sell_threshold, optimize
from .reasons import TEXT, explain

_LOGGER = logging.getLogger(__name__)

BATTERY_PARAM_KEYS = tuple(f.name for f in fields(BatteryParams) if f.name != "soc_step_kwh")


class Planner:
    """Recompute the battery schedule whenever forecasts change."""

    def __init__(self, hass: HomeAssistant, forecaster: Forecaster, tariff: Tariff, soc_fn: Callable[[], float | None]) -> None:
        """Initialize."""
        self.hass = hass
        self.fc = forecaster
        self.tariff = tariff
        self.params = BatteryParams()
        self._soc_fn = soc_fn
        self.plan: Plan | None = None
        self.inputs: list[SlotInput] = []
        self.unit_names: dict[str, str] = {}
        self.language = "de"
        self.updated: datetime | None = None
        self.error: str | None = None
        self.inverter_on = True
        # idle consumption: configured values, learned values, switch
        self.use_learned_idle = True
        self.configured_idle = {"on": self.params.idle_on_w, "standby": self.params.idle_standby_w}
        self.learned_idle: dict[str, float | None] = {"on": None, "standby": None}
        self.idle_windows: tuple[int, int] = (0, 0)
        self.idle_eta: float | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsub: CALLBACK_TYPE | None = None
        self._running = False
        self._pending = False

    @callback
    def async_start(self) -> None:
        """Replan on every forecast update."""
        self._unsub = self.fc.async_add_listener(self.async_request)

    @callback
    def async_stop(self) -> None:
        """Stop."""
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def async_add_listener(self, update_cb: Callable[[], None]) -> CALLBACK_TYPE:
        """Register an entity update callback."""
        self._listeners.append(update_cb)

        @callback
        def remove() -> None:
            self._listeners.remove(update_cb)

        return remove

    @callback
    def async_set_param(self, key: str, value: Any) -> None:
        """Change a battery parameter and replan."""
        if key in ("idle_on_w", "idle_standby_w"):
            self.configured_idle["on" if key == "idle_on_w" else "standby"] = value
            self._apply_idle()
            return
        if key == "use_learned_idle":
            self.use_learned_idle = bool(value)
            self._apply_idle()
            return
        if getattr(self.params, key) == value:
            return
        setattr(self.params, key, value)
        if self._unsub is not None:
            self.async_request()

    @callback
    def async_idle_learned(self, idle_on: float | None, idle_standby: float | None) -> None:
        """New learned idle values from the coordinator."""
        self.learned_idle = {"on": idle_on, "standby": idle_standby}
        self._apply_idle()

    def effective_idle(self) -> dict[str, tuple[float, str]]:
        """Idle values used by the optimizer and their source."""
        out = {}
        for k in ("on", "standby"):
            learned = self.learned_idle.get(k)
            if self.use_learned_idle and learned is not None:
                out[k] = (round(learned, 1), "learned")
            else:
                out[k] = (self.configured_idle[k], "configured")
        return out

    @callback
    def _apply_idle(self) -> None:
        eff = self.effective_idle()
        on, sb = eff["on"][0], eff["standby"][0]
        # replan only on relevant changes (learned values drift slowly)
        changed = abs(on - self.params.idle_on_w) >= 2 or abs(sb - self.params.idle_standby_w) >= 2
        self.params.idle_on_w, self.params.idle_standby_w = on, sb
        if self._unsub is None:
            return
        for cb in list(self._listeners):  # show the new values right away
            cb()
        if changed:
            self.async_request()

    # -- planning ------------------------------------------------------------

    def build_inputs(self) -> list[SlotInput]:
        """Slot inputs from the forecaster (only slots with known prices)."""
        d = self.fc.data
        out: list[SlotInput] = []
        for i, start in enumerate(d.slots):
            buy, sell = d.buy[i], d.sell[i]
            if buy is None or sell is None:
                break  # plan only as far as prices are known
            out.append(
                SlotInput(
                    start=start,
                    buy=buy,
                    sell=sell,
                    pv_ac=d.pv_ac[i],
                    pv_dc=d.pv_dc[i],
                    load_main=d.load.get("main", [0.0] * len(d.slots))[i],
                    load_wp=d.load.get("wp", [0.0] * len(d.slots))[i],
                    load_secondary=d.load.get("secondary", [0.0] * len(d.slots))[i],
                )
            )
        return out

    @callback
    def async_request(self) -> None:
        """Schedule a replan (coalesces concurrent requests)."""
        if self._running:
            self._pending = True
            return
        self.hass.async_create_task(self._async_run())

    async def _async_run(self) -> None:
        self._running = True
        try:
            while True:
                self._pending = False
                await self._async_plan_once()
                if not self._pending:
                    break
        finally:
            self._running = False

    async def _async_plan_once(self) -> None:
        inputs = self.build_inputs()
        self.inputs = inputs
        soc = self._soc_fn()
        if not inputs:
            self.plan, self.error = None, "no_prices"
        elif soc is None:
            self.plan, self.error = None, "no_soc"
        else:
            e0 = soc / 100 * self.params.battery_capacity_kwh
            try:
                self.plan = await self.hass.async_add_executor_job(
                    optimize, inputs, e0, self.params, self.tariff, self.inverter_on
                )
                self.error = None
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Optimization failed")
                self.plan, self.error = None, "optimizer_error"
        self.updated = dt_util.utcnow()
        for cb in list(self._listeners):
            cb()

    # -- helpers -------------------------------------------------------------

    @property
    def current(self):
        """Plan of the current slot."""
        if not self.plan or not self.plan.slots:
            return None
        now = dt_util.now()
        for s in self.plan.slots:
            if s.start <= now < s.start + SLOT:
                return s
        return self.plan.slots[0]

    def reason(self) -> tuple[str, str]:
        """Reason key and text for the current slot."""
        if not self.plan or not self.plan.slots:
            txt = TEXT.get(self.language, TEXT["de"])["no_plan"].format(error=self.error or "-")
            return "no_plan", txt
        now = dt_util.now()
        idx = 0
        for i, s in enumerate(self.plan.slots):
            if s.start <= now < s.start + SLOT:
                idx = i
                break
        return explain(self.plan.slots, self.inputs, idx, self.tariff, self.params,
                       self.unit_names, now, self.language)

    def arbitrage_threshold(self) -> float | None:
        """Net feed-in price from which grid charging at the current buy price pays off."""
        d = self.fc.data
        if not d.buy or d.buy[0] is None:
            return None
        return arbitrage_sell_threshold(d.buy[0], self.params)

    def arbitrage_spot_threshold(self) -> float | None:
        """Same threshold expressed as EPEX spot price (incl. feed-in fees)."""
        thr = self.arbitrage_threshold()
        return None if thr is None else self.tariff.spot_for_sell(thr)
