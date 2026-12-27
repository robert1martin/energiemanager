"""The Energiemanager integration."""

from __future__ import annotations

from pathlib import Path
import re

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import EnergyCoordinator
from .forecaster import Forecaster
from .planner import Planner

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

CARD_FILE = "energiemanager-flow-card.js"
CARD_URL_BASE = f"/{DOMAIN}_static"
CARD_VERSION = "0.9.0"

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
    coordinator.forecaster.unit_names = coordinator.unit_names
    coordinator.planner = Planner(
        hass, coordinator.forecaster, coordinator.tariff, lambda: coordinator.data.soc
    )
    coordinator.planner.unit_names = coordinator.unit_names
    coordinator.planner.language = "de" if hass.config.language.startswith("de") else "en"
    entry.runtime_data = coordinator
    await coordinator.async_load_idle()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start after entities restored their counters / parameters
    coordinator.async_start()
    entry.async_on_unload(coordinator.async_stop)
    coordinator.planner.idle_windows = (coordinator.idle.on["n"], coordinator.idle.sb["n"])
    coordinator.planner.async_idle_learned(coordinator.idle.idle_on, coordinator.idle.idle_standby)
    coordinator.planner.async_start()
    entry.async_on_unload(coordinator.planner.async_stop)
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

    if entry.version == 1 and entry.minor_version < 4:
        _migrate_unit_names(hass, entry)
    return True


# markus -> secondary, wir -> main (keeps history: unique_id and entity_id are
# renamed in the entity registry, statistics follow the entity_id rename)
_ID_RENAMES = (
    (re.compile(r"(?<![a-z])markus(?![a-z])"), "secondary"),
    (re.compile(r"(?<![a-z])wir(?![a-z])"), "main"),
    (re.compile(r"\bwp_me\b"), "wp_main"),
    (re.compile(r"\bnet_cost_me\b"), "net_cost_main"),
)


def _new_id(value: str) -> str:
    for rx, rep in _ID_RENAMES:
        value = rx.sub(rep, value)
    return value


def _migrate_unit_names(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> None:
    from .const import (  # noqa: PLC0415
        CONF_NAME_MAIN,
        CONF_NAME_SECONDARY,
        DEFAULT_NAME_MAIN,
        DEFAULT_NAME_SECONDARY,
    )

    ent_reg = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        new_uid = _new_id(ent.unique_id)
        new_eid = ent.entity_id
        if ent.entity_id.startswith(("sensor.energiemanager_", "number.energiemanager_")):
            new_eid = _new_id(ent.entity_id)
        if new_uid == ent.unique_id and new_eid == ent.entity_id:
            continue
        if new_eid != ent.entity_id and ent_reg.async_get(new_eid) is not None:
            new_eid = ent.entity_id  # target exists - keep entity_id
        ent_reg.async_update_entity(ent.entity_id, new_unique_id=new_uid, new_entity_id=new_eid)

    def add(values: dict) -> dict:
        out = dict(values)
        out.setdefault(CONF_NAME_MAIN, DEFAULT_NAME_MAIN)
        out.setdefault(CONF_NAME_SECONDARY, DEFAULT_NAME_SECONDARY)
        return out

    hass.config_entries.async_update_entry(
        entry,
        data=add(entry.data),
        options=add(entry.options) if entry.options else entry.options,
        minor_version=4,
    )


async def async_unload_entry(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: EnergiemanagerConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
