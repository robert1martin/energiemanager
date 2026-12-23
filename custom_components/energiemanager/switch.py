"""Switches of the Energiemanager integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .coordinator import EnergyCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up switches."""
    coordinator: EnergyCoordinator = entry.runtime_data
    device = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})
    async_add_entities([TariffSwitch(coordinator, entry, device, "dynamic_buy")])


class TariffSwitch(SwitchEntity, RestoreEntity):
    """Boolean tariff parameter (restored)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EnergyCoordinator, entry: ConfigEntry, device: DeviceInfo, key: str) -> None:
        """Initialize."""
        self.coordinator = coordinator
        self._key = key
        self._attr_unique_id = f"{entry.entry_id}_param_{key}"
        self.entity_id = f"switch.{DOMAIN}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device
        self._attr_is_on = bool(getattr(coordinator.tariff, key))

    async def async_added_to_hass(self) -> None:
        """Restore state."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == "on"
        self.coordinator.async_set_tariff(self._key, self._attr_is_on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._set(False)

    async def _set(self, value: bool) -> None:
        self._attr_is_on = value
        self.coordinator.async_set_tariff(self._key, value)
        self.async_write_ha_state()
