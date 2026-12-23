"""Sensors of the Energiemanager integration (stage 1: data acquisition)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .calc import COST_KEYS
from .const import DOMAIN
from .coordinator import EnergyCoordinator, EnergyData
from .forecast_sensor import FORECAST_SENSORS, ForecastSensor
from .plan_sensor import PLAN_SENSORS, PlanSensor


@dataclass(frozen=True, kw_only=True)
class PowerDescription(SensorEntityDescription):
    """Power sensor description."""

    flow_key: str


@dataclass(frozen=True, kw_only=True)
class EnergyDescription(SensorEntityDescription):
    """Energy counter description."""

    value_fn: Callable[[EnergyCoordinator], float | None]
    restore_fn: Callable[[EnergyCoordinator, float], None]


POWER_SENSORS: tuple[PowerDescription, ...] = tuple(
    PowerDescription(
        key=f"power_{key}",
        translation_key=f"power_{key}",
        flow_key=key,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
    )
    for key in (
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
        "grid_import",
        "grid_export",
        "pv_total",
        "pv_ac",
        "pv_dc",
        "z1",
        "z2",
        "z3",
        "battery",
        "multi_ac",
        "battery_charge",
        "battery_discharge",
        "inverter_losses",
    )
)


def _integrated(key: str) -> EnergyDescription:
    return EnergyDescription(
        key=f"energy_{key}",
        translation_key=f"energy_{key}",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda c, k=key: c.integrator.totals.get(k),
        restore_fn=lambda c, v, k=key: c.integrator.restore(k, v),
    )


ENERGY_SENSORS: tuple[EnergyDescription, ...] = (
    *(
        _integrated(k)
        for k in (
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
        )
    ),
    EnergyDescription(
        key="meter_secondary",
        translation_key="meter_secondary",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda c: c.meter_secondary.total if c.meter_secondary.initialized else None,
        restore_fn=lambda c, v: c.meter_secondary.restore(v),
    ),
    EnergyDescription(
        key="meter_wp",
        translation_key="meter_wp",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_fn=lambda c: c.meter_wp.total if c.meter_wp.initialized else None,
        restore_fn=lambda c, v: c.meter_wp.restore(v),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up sensors."""
    coordinator: EnergyCoordinator = entry.runtime_data
    device = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="Energiemanager",
        manufacturer="Energiemanager",
        model="Kaskade Z1-Z2-Z3",
    )
    entities: list[SensorEntity] = [
        FlowPowerSensor(coordinator, entry, device, d) for d in POWER_SENSORS
    ]
    entities += [EnergyCounterSensor(coordinator, entry, device, d) for d in ENERGY_SENSORS]
    entities += [CostSensor(coordinator, entry, device, key) for key in COST_KEYS]
    entities.append(WpShareSensor(coordinator, entry, device))
    entities.append(SellPriceSensor(coordinator, entry, device))
    entities.append(SocSensor(coordinator, entry, device))
    entities.append(StatusSensor(coordinator, entry, device))
    if coordinator.forecaster is not None:
        entities += [ForecastSensor(coordinator.forecaster, entry, device, d) for d in FORECAST_SENSORS]
    if coordinator.planner is not None:
        entities += [PlanSensor(coordinator.planner, entry, device, d) for d in PLAN_SENSORS]
    async_add_entities(entities)


class _Base(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: EnergyCoordinator,
        entry: ConfigEntry,
        device: DeviceInfo,
        description: SensorEntityDescription,
    ) -> None:
        self.coordinator = coordinator
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_translation_placeholders = coordinator.unit_names
        # Stable, language independent entity ids (used by the flow card)
        self.entity_id = f"sensor.{DOMAIN}_{description.key}"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_listener(self._handle_update))
        if self.entity_description.key == "status" and self.coordinator.planner is not None:
            self.async_on_remove(self.coordinator.planner.async_add_listener(self._handle_update))
        self._handle_update()

    @callback
    def _handle_update(self) -> None:
        self._update_from(self.coordinator.data)
        if self.hass is not None:
            self.async_write_ha_state()

    def _update_from(self, data: EnergyData) -> None:
        raise NotImplementedError


class FlowPowerSensor(_Base):
    """Instantaneous power of a flow."""

    entity_description: PowerDescription

    def _update_from(self, data: EnergyData) -> None:
        value = None
        if data.flows is not None:
            value = getattr(data.flows, self.entity_description.flow_key)
        self._attr_available = value is not None
        self._attr_native_value = round(value, 1) if value is not None else None


class EnergyCounterSensor(_Base, RestoreSensor):
    """Energy counter, restored across restarts."""

    entity_description: EnergyDescription

    async def async_added_to_hass(self) -> None:
        if (last := await self.async_get_last_sensor_data()) is not None:
            try:
                value = float(last.native_value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                value = None
            if value is not None:
                self.entity_description.restore_fn(self.coordinator, value)
        await super().async_added_to_hass()

    def _update_from(self, data: EnergyData) -> None:
        value = self.entity_description.value_fn(self.coordinator)
        self._attr_available = value is not None
        self._attr_native_value = round(value, 4) if value is not None else None


class SocSensor(_Base):
    """Battery state of charge (mirrored for the flow card)."""

    def __init__(self, coordinator, entry, device) -> None:
        super().__init__(
            coordinator,
            entry,
            device,
            SensorEntityDescription(
                key="battery_soc",
                translation_key="battery_soc",
                device_class=SensorDeviceClass.BATTERY,
                state_class=SensorStateClass.MEASUREMENT,
                native_unit_of_measurement=PERCENTAGE,
                suggested_display_precision=1,
            ),
        )

    def _update_from(self, data: EnergyData) -> None:
        self._attr_available = data.soc is not None
        self._attr_native_value = data.soc


class StatusSensor(_Base):
    """Diagnostic status of the data acquisition."""

    def __init__(self, coordinator, entry, device) -> None:
        super().__init__(
            coordinator,
            entry,
            device,
            SensorEntityDescription(
                key="status",
                translation_key="status",
                device_class=SensorDeviceClass.ENUM,
                options=["ok", "degraded", "unavailable"],
            ),
        )

    def _update_from(self, data: EnergyData) -> None:
        if not data.available:
            self._attr_native_value = "unavailable"
        elif data.missing or data.main_method is None:
            self._attr_native_value = "degraded"
        else:
            self._attr_native_value = "ok"
        self._attr_extra_state_attributes = {
            "missing_inputs": data.missing,
            "main_method": data.main_method,
            "unit_names": self.coordinator.unit_names,
            "planner_error": self.coordinator.planner.error if self.coordinator.planner else None,
        }


class CostSensor(_Base, RestoreSensor):
    """Accumulated cost / revenue counter in EUR (restored across restarts).

    Monthly/yearly values: create utility_meter helpers on these sensors.
    """

    def __init__(self, coordinator, entry, device, key: str) -> None:
        super().__init__(
            coordinator,
            entry,
            device,
            SensorEntityDescription(
                key=f"cost_{key}",
                translation_key=f"cost_{key}",
                device_class=SensorDeviceClass.MONETARY,
                state_class=SensorStateClass.TOTAL,
                native_unit_of_measurement="EUR",
                suggested_display_precision=2,
            ),
        )
        self._key = key

    async def async_added_to_hass(self) -> None:
        if (last := await self.async_get_last_sensor_data()) is not None:
            try:
                self.coordinator.restore_cost(self._key, float(last.native_value))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                pass
        await super().async_added_to_hass()

    def _update_from(self, data: EnergyData) -> None:
        value = self.coordinator.costs.get(self._key)
        self._attr_native_value = round(value, 4) if value is not None else 0.0


class WpShareSensor(_Base):
    """Resulting tenant share of the heat pump."""

    def __init__(self, coordinator, entry, device) -> None:
        super().__init__(
            coordinator,
            entry,
            device,
            SensorEntityDescription(
                key="tenant_wp_share",
                translation_key="tenant_wp_share",
                native_unit_of_measurement=PERCENTAGE,
                suggested_display_precision=2,
            ),
        )

    def _update_from(self, data: EnergyData) -> None:
        self._attr_native_value = round(self.coordinator.tariff.tenant_wp_share * 100, 4)


class SellPriceSensor(_Base):
    """Current feed-in price after direct marketing fee."""

    def __init__(self, coordinator, entry, device) -> None:
        super().__init__(
            coordinator,
            entry,
            device,
            SensorEntityDescription(
                key="sell_price",
                translation_key="sell_price",
                native_unit_of_measurement="EUR/kWh",
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=4,
            ),
        )

    def _update_from(self, data: EnergyData) -> None:
        self._attr_available = data.spot is not None
        self._attr_native_value = (
            round(self.coordinator.tariff.sell_price(data.spot), 5) if data.spot is not None else None
        )
        self._attr_extra_state_attributes = {"spot_price": data.spot}
