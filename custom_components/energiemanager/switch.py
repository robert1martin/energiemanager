"""Switches of the Energiemanager integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import EnergyCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up switches."""
    coordinator: EnergyCoordinator = entry.runtime_data
    device = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)})
    entities: list[SwitchEntity] = [TariffSwitch(coordinator, entry, device, "dynamic_buy")]
    if coordinator.forecaster is not None:
        entities.append(WpLearningPauseSwitch(coordinator, entry, device))
    if coordinator.planner is not None:
        entities.append(PlannerSwitch(coordinator, entry, device, "allow_grid_charge"))
        entities.append(LearnedIdleSwitch(coordinator, entry, device))
    async_add_entities(entities)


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


class WpLearningPauseSwitch(SwitchEntity):
    """Pause learning of the heat pump load profile (e.g. vacancy mode).

    While on, the hours are excluded from the profile fit. When switched on,
    the exclusion starts ``wp_pause_backdate_days`` ago (attribute
    "since" shows the start) so that recent non-representative days can be
    excluded as well.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "wp_learning_paused"

    def __init__(self, coordinator: EnergyCoordinator, entry: ConfigEntry, device: DeviceInfo) -> None:
        """Initialize."""
        self.fc = coordinator.forecaster
        self._attr_unique_id = f"{entry.entry_id}_wp_learning_paused"
        self.entity_id = f"switch.{DOMAIN}_wp_learning_paused"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        """Register for forecast updates (exclusions are loaded from storage)."""
        await super().async_added_to_hass()
        self.async_on_remove(self.fc.async_add_listener(self.async_write_ha_state))

    @property
    def is_on(self) -> bool:
        """Return pause state."""
        return self.fc.wp_learning_paused

    @property
    def extra_state_attributes(self) -> dict:
        """Exclusion periods."""
        return {
            "excluded_periods": [
                {"start": a.isoformat(), "end": b.isoformat() if b else None}
                for a, b in self.fc.wp_exclusions
            ]
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start pause, backdated by the configured number of days."""
        days = self.coordinator_days()
        since = dt_util.start_of_local_day() - timedelta(days=days)
        await self.fc.async_set_wp_learning_paused(True, since)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End pause."""
        await self.fc.async_set_wp_learning_paused(False)
        self.async_write_ha_state()

    def coordinator_days(self) -> int:
        """Backdate days from the tariff/params (number entity)."""
        return int(getattr(self.fc.tariff, "wp_pause_backdate_days", 0))


class PlannerSwitch(SwitchEntity, RestoreEntity):
    """Boolean optimizer parameter (restored)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EnergyCoordinator, entry: ConfigEntry, device: DeviceInfo, key: str) -> None:
        """Initialize."""
        self.planner = coordinator.planner
        self._key = key
        self._attr_unique_id = f"{entry.entry_id}_param_{key}"
        self.entity_id = f"switch.{DOMAIN}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device
        self._attr_is_on = bool(getattr(self.planner.params, key))

    async def async_added_to_hass(self) -> None:
        """Restore state."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._attr_is_on = last.state == "on"
        self.planner.async_set_param(self._key, self._attr_is_on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        self._attr_is_on = True
        self.planner.async_set_param(self._key, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        self._attr_is_on = False
        self.planner.async_set_param(self._key, False)
        self.async_write_ha_state()


class LearnedIdleSwitch(PlannerSwitch):
    """Use the learned idle consumption instead of the configured values."""

    def __init__(self, coordinator: EnergyCoordinator, entry: ConfigEntry, device: DeviceInfo) -> None:
        """Initialize."""
        self.planner = coordinator.planner
        self._key = "use_learned_idle"
        self._attr_unique_id = f"{entry.entry_id}_param_use_learned_idle"
        self.entity_id = f"switch.{DOMAIN}_use_learned_idle"
        self._attr_translation_key = "use_learned_idle"
        self._attr_device_info = device
        self._attr_is_on = self.planner.use_learned_idle
