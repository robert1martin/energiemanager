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
from .forecaster import Forecaster

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = "energiemanager-flow-card.js"
CARD_URL_BASE = f"/{DOMAIN}_static"
CARD_VERSION = "0.5.2"

PLATFORMS: list[Platform] = [Platform.NUMBER, Platform.SWITCH, Platform.SENSOR]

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
    config = dict(entry.options or entry.data)
    coordinator = EnergyCoordinator(hass, config)
    coordinator.forecaster = Forecaster(hass, config, coordinator.tariff)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start after entities restored their counters / parameters
    coordinator.async_start()
    entry.async_on_unload(coordinator.async_stop)
    await coordinator.forecaster.async_start()
    entry.async_on_unload(coordinator.forecaster.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> bool:
    """Add defaults for inputs introduced in later versions.

    The defaults are added without checking that the entities exist: during
    HA startup other integrations (open-meteo, Viessmann, ...) may not be
    loaded yet. Missing entities simply yield empty forecasts and can be
    changed in the options.
    """
    if entry.version == 1 and entry.minor_version < 3:
        from .const import (  # noqa: PLC0415
            CONF_OUTDOOR_TEMP,
            CONF_PV_AC_FORECAST,
            CONF_PV_DC_FORECAST,
            CONF_SPOT_PRICE,
            CONF_WEATHER,
            DEFAULTS,
        )

        new_keys = (CONF_SPOT_PRICE, CONF_PV_AC_FORECAST, CONF_PV_DC_FORECAST, CONF_WEATHER, CONF_OUTDOOR_TEMP)

        def add(values: dict) -> dict:
            out = dict(values)
            for k in new_keys:
                if not out.get(k):
                    out[k] = DEFAULTS[k]
            return out

        hass.config_entries.async_update_entry(
            entry,
            data=add(entry.data),
            options=add(entry.options) if entry.options else entry.options,
            minor_version=3,
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
