"""Forecast sensors (stage 4). Series are exposed as 'forecast' attribute.

Attribute format (ApexCharts friendly):
    forecast: [{"t": "<iso start>", "v": <value>}, ...]
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .forecaster import ForecastData, Forecaster

# Attributes stay below the recorder 16 kB limit: series are excluded from the
# recorder via _unrecorded_attributes.


@dataclass(frozen=True, kw_only=True)
class FcDescription(SensorEntityDescription):
    """Forecast sensor description."""

    series_fn: Callable[[ForecastData], list] | None = None
    value_fn: Callable[[Forecaster], Any] | None = None
    attrs_fn: Callable[[Forecaster], dict] | None = None
    digits: int = 1


def _price(key: str, attr: str) -> FcDescription:
    return FcDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement="EUR/kWh",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        digits=5,
        series_fn=lambda d, a=attr: getattr(d, a),
        attrs_fn=lambda f: {"price_horizon": f.data.price_horizon.isoformat() if f.data.price_horizon else None},
    )


def _power(key: str, series_fn, attrs_fn=None) -> FcDescription:
    return FcDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        series_fn=series_fn,
        attrs_fn=attrs_fn,
    )


def _energy(key: str, value_fn) -> FcDescription:
    return FcDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        digits=2,
        value_fn=value_fn,
    )


def _pv_attrs(name: str):
    return lambda f: {
        "correction_factor": f.data.pv_factor.get(name),
        "today_kwh": round(f.data.pv_day_kwh.get(name, {}).get("today", 0.0), 2),
        "today_remaining_kwh": round(f.energy_kwh(getattr(f.data, f"pv_{name}"), day_offset=0), 2),
        "tomorrow_kwh": round(f.data.pv_day_kwh.get(name, {}).get("tomorrow", 0.0), 2),
    }


def _pv_day(day: str):
    return lambda f: sum(v.get(day, 0.0) for v in f.data.pv_day_kwh.values())


def _load_attrs(name: str):
    return lambda f: {
        **f.data.load_info.get(name, {}),
        **({"statistics_hours": f.data.stats_info} if name == "wp" else {}),
        "next_24h_kwh": round(f.energy_kwh(f.data.load.get(name, []), hours=24), 2),
    }


def _total_load(d: ForecastData) -> list[float]:
    if not d.load:
        return []
    return [round(sum(v), 1) for v in zip(*d.load.values(), strict=True)]


def _surplus(d: ForecastData) -> list[float]:
    tl = _total_load(d)
    return [round(a + b - c, 1) for a, b, c in zip(d.pv_ac, d.pv_dc, tl, strict=False)]


FORECAST_SENSORS: tuple[FcDescription, ...] = (
    _price("fc_price_spot", "spot"),
    _price("fc_price_buy", "buy"),
    _price("fc_price_sell", "sell"),
    _power("fc_pv_ac", lambda d: d.pv_ac, _pv_attrs("ac")),
    _power("fc_pv_dc", lambda d: d.pv_dc, _pv_attrs("dc")),
    _power("fc_load_secondary", lambda d: d.load.get("secondary", []), _load_attrs("secondary")),
    _power("fc_load_wp", lambda d: d.load.get("wp", []), _load_attrs("wp")),
    _power("fc_load_main", lambda d: d.load.get("main", []), _load_attrs("main")),
    _power("fc_load_total", _total_load),
    _power("fc_surplus", _surplus),
    _energy("fc_pv_today", _pv_day("today")),
    _energy("fc_pv_today_remaining", lambda f: f.energy_kwh([a + b for a, b in zip(f.data.pv_ac, f.data.pv_dc, strict=True)], day_offset=0)),
    _energy("fc_pv_tomorrow", _pv_day("tomorrow")),
    _energy("fc_load_next_24h", lambda f: f.energy_kwh(_total_load(f.data), hours=24)),
)


class ForecastSensor(SensorEntity):
    """Sensor showing the current slot value and the series as attribute."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"forecast"})

    def __init__(self, fc: Forecaster, entry: ConfigEntry, device: DeviceInfo, description: FcDescription) -> None:
        """Initialize."""
        self.fc = fc
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_translation_placeholders = fc.unit_names
        self.entity_id = f"sensor.{DOMAIN}_{description.key}"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Register listener."""
        await super().async_added_to_hass()
        self.async_on_remove(self.fc.async_add_listener(self._handle_update))
        self._handle_update()

    @callback
    def _handle_update(self) -> None:
        desc = self.entity_description
        d = self.fc.data
        attrs: dict[str, Any] = {}
        value = None
        if desc.series_fn is not None:
            series = desc.series_fn(d) if d.slots else []
            value = series[0] if series else None
            attrs["forecast"] = [
                {"t": s.isoformat(), "v": None if v is None else round(v, desc.digits)}
                for s, v in zip(d.slots, series, strict=False)
            ]
        if desc.value_fn is not None and d.slots:
            value = desc.value_fn(self.fc)
        if desc.attrs_fn is not None and d.slots:
            attrs.update(desc.attrs_fn(self.fc))
        self._attr_native_value = None if value is None else round(value, desc.digits)
        self._attr_available = bool(d.slots)
        self._attr_extra_state_attributes = attrs
        if self.hass is not None:
            self.async_write_ha_state()
