"""Tariff / allocation parameters as number entities."""

from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import BATTERY_PARAMS, DOMAIN, TARIFF_PARAMS
from .coordinator import EnergyCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up parameter entities."""
    coordinator: EnergyCoordinator = entry.runtime_data
    device = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})
    entities: list[RestoreNumber] = [TariffNumber(coordinator, entry, device, key) for key in TARIFF_PARAMS]
    if coordinator.planner is not None:
        entities += [BatteryNumber(coordinator, entry, device, key) for key in BATTERY_PARAMS]
    async_add_entities(entities)


class TariffNumber(RestoreNumber):
    """A tariff parameter; value persisted via restore state."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: EnergyCoordinator, entry: ConfigEntry, device: DeviceInfo, key: str
    ) -> None:
        """Initialize."""
        default, vmin, vmax, step, unit, factor = self._params()[key]
        self.coordinator = coordinator
        self._key = key
        self._factor = factor
        self._attr_unique_id = f"{entry.entry_id}_param_{key}"
        self.entity_id = f"number.{DOMAIN}_{key}"
        self._attr_translation_key = key
        self._attr_translation_placeholders = coordinator.unit_names
        self._attr_device_info = device
        self._attr_native_min_value = vmin * factor
        self._attr_native_max_value = vmax * factor
        self._attr_native_step = step * factor
        self._attr_native_unit_of_measurement = unit
        self._attr_native_value = round(default * factor, 6)

    @staticmethod
    def _params() -> dict:
        return TARIFF_PARAMS

    def _push(self, value: float) -> None:
        self.coordinator.async_set_tariff(self._key, value)

    async def async_added_to_hass(self) -> None:
        """Restore last value and push it to the coordinator."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_number_data()) is not None and (
            last.native_value is not None
        ):
            self._attr_native_value = last.native_value
        self._push(self._attr_native_value / self._factor)

    async def async_set_native_value(self, value: float) -> None:
        """Set a new parameter value."""
        self._attr_native_value = value
        self._push(value / self._factor)
        self.async_write_ha_state()


class BatteryNumber(TariffNumber):
    """Battery / optimizer parameter."""

    @staticmethod
    def _params() -> dict:
        return BATTERY_PARAMS

    def _push(self, value: float) -> None:
        self.coordinator.planner.async_set_param(self._key, value)
