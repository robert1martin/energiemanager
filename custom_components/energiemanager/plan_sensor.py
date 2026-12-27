"""Plan sensors (stage 5, simulation)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfPower
from homeassistant.core import Context, callback
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN, EVENT_PLAN_REASON
from .optimizer import MODES
from .planner import Planner

PLAN_SENSORS = (
    SensorEntityDescription(key="plan_mode", translation_key="plan_mode",
                            device_class=SensorDeviceClass.ENUM, options=[*MODES]),
    SensorEntityDescription(key="plan_power", translation_key="plan_power",
                            device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.WATT,
                            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0),
    SensorEntityDescription(key="plan_soc", translation_key="plan_soc",
                            device_class=SensorDeviceClass.BATTERY, native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1),
    SensorEntityDescription(key="plan_benefit", translation_key="plan_benefit",
                            device_class=SensorDeviceClass.MONETARY, native_unit_of_measurement="EUR",
                            suggested_display_precision=2),
    SensorEntityDescription(key="arbitrage_threshold", translation_key="arbitrage_threshold",
                            native_unit_of_measurement="EUR/kWh", suggested_display_precision=4),
    SensorEntityDescription(key="idle_consumption", translation_key="idle_consumption",
                            device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.WATT,
                            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0),
)


class PlanSensor(SensorEntity):
    """Values of the current plan slot; full schedule in attribute 'plan'."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"plan", "forecast"})

    def __init__(self, planner: Planner, entry: ConfigEntry, device: DeviceInfo, desc: SensorEntityDescription) -> None:
        """Initialize."""
        self.planner = planner
        self.entity_description = desc
        self._attr_unique_id = f"{entry.entry_id}_{desc.key}"
        self.entity_id = f"sensor.{DOMAIN}_{desc.key}"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Register listener."""
        await super().async_added_to_hass()
        self.async_on_remove(self.planner.async_add_listener(self._handle_update))
        self._handle_update()

    @callback
    def _handle_update(self) -> None:
        key = self.entity_description.key
        p = self.planner
        plan = p.plan
        cap = p.params.battery_capacity_kwh or 1
        attrs: dict[str, Any] = {}
        value: Any = None
        cur = p.current
        if key == "idle_consumption":
            eff = p.effective_idle()
            value = eff["on"][0]
            self._attr_available = True
            attrs = {
                "source": eff["on"][1],
                "standby_w": eff["standby"][0],
                "standby_source": eff["standby"][1],
                "learned_on_w": None if p.learned_idle["on"] is None else round(p.learned_idle["on"], 1),
                "learned_standby_w": None if p.learned_idle["standby"] is None else round(p.learned_idle["standby"], 1),
                "configured_on_w": p.configured_idle["on"],
                "configured_standby_w": p.configured_idle["standby"],
                "learn_windows_on": p.idle_windows[0],
                "learn_windows_standby": p.idle_windows[1],
                "eta_discharge_estimate": p.idle_eta,
            }
        elif key == "arbitrage_threshold":
            # state: spot price (comparable to EPEX); net feed-in price as attribute
            value = p.arbitrage_spot_threshold()
            self._attr_available = value is not None
            if value is not None:
                value = round(value, 5)
                attrs = {
                    "sell_price_threshold": round(p.arbitrage_threshold(), 5),
                    "buy_price": p.fc.data.buy[0],
                    "round_trip_efficiency": round(p.params.eta_charge * p.params.eta_discharge, 4),
                    "wear_eur_per_kwh": p.params.wear_eur_per_kwh,
                }
        else:
            self._attr_available = cur is not None
            if cur is not None:
                if key == "plan_mode":
                    value = cur.mode
                    reason_key, reason = p.reason()
                    attrs = {
                        "reason": reason,
                        "reason_key": reason_key,
                        "value_per_kwh": cur.value_per_kwh,
                        "plan": [
                            {"t": s.start.isoformat(), "mode": s.mode, "p": s.p_ac,
                             "soc": round(s.e_end / cap * 100, 1), "grid": s.grid}
                            for s in plan.slots
                        ],
                        "horizon_end": (plan.slots[-1].start).isoformat(),
                        "updated": p.updated.isoformat() if p.updated else None,
                        "simulation": True,
                    }
                elif key == "plan_power":
                    value = cur.p_ac
                    attrs = {"grid_power": cur.grid}
                elif key == "plan_soc":
                    value = round(cur.e_end / cap * 100, 1)
                    attrs = {"forecast": [{"t": s.start.isoformat(), "v": round(s.e_end / cap * 100, 1)} for s in plan.slots]}
                elif key == "plan_benefit":
                    value = round(plan.benefit, 3)
                    attrs = {
                        "plan_cost": round(plan.cost, 3),
                        "baseline_cost": round(plan.baseline_cost, 3),
                        "terminal_value": round(plan.terminal_value, 3),
                        "baseline_terminal_value": round(plan.baseline_terminal_value, 3),
                        "value_per_kwh_stored": round(plan.v1, 4),
                        "value_per_kwh_surplus": round(plan.v2, 4),
                        "reserve_need_kwh": round(plan.e_need, 2),
                    }
        if p.error:
            attrs["error"] = p.error
        changed = value != self._attr_native_value
        self._attr_native_value = value
        self._attr_extra_state_attributes = attrs
        if self.hass is None:
            return
        if key == "plan_mode" and changed and value is not None:
            # Fire an event carrying the reason and use its context for the state
            # change: the logbook ("Was ist passiert") then shows the reason.
            ctx = Context()
            self.hass.bus.async_fire(
                EVENT_PLAN_REASON,
                {"entity_id": self.entity_id, "mode": value, "reason": attrs.get("reason")},
                context=ctx,
            )
            self.async_set_context(ctx)
        self.async_write_ha_state()
