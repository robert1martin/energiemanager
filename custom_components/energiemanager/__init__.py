"""The Energiemanager integration."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import EnergyCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = "energiemanager-flow-card.js"
CARD_URL_BASE = f"/{DOMAIN}_static"
CARD_VERSION = "0.5.2"

PLATFORMS: list[Platform] = [Platform.NUMBER, Platform.SENSOR]

type EnergiemanagerConfigEntry = ConfigEntry[EnergyCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the Lovelace flow card and load it in the frontend."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL_BASE, str(Path(__file__).parent / "frontend"), True)]
    )
    # Version query busts the browser cache after updates
    add_extra_js_url(hass, f"{CARD_URL_BASE}/{CARD_FILE}?v={CARD_VERSION}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> bool:
    """Set up Energiemanager from a config entry."""
    coordinator = EnergyCoordinator(hass, dict(entry.options or entry.data))
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start after entities restored their counters
    coordinator.async_start()
    entry.async_on_unload(coordinator.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
