"""Config flow for the Energiemanager integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ACIN_POWER,
    CONF_BAT_POWER,
    CONF_BAT_SOC,
    CONF_HOUSE_POWER,
    CONF_NAME_MAIN,
    CONF_NAME_SECONDARY,
    CONF_OUTDOOR_TEMP,
    CONF_PV_AC_FORECAST,
    CONF_PV_DC_FORECAST,
    CONF_WEATHER,
    CONF_SPOT_PRICE,
    CONF_INVERT_ACIN,
    CONF_INVERT_BAT,
    CONF_PV_AC_ENERGY,
    CONF_PV_AC_POWER,
    CONF_PV_DC_ENERGY,
    CONF_PV_DC_POWER,
    CONF_Z1_EXPORT,
    CONF_Z1_IMPORT,
    CONF_Z1_POWER,
    CONF_Z2_EXPORT,
    CONF_Z2_IMPORT,
    CONF_Z2_POWER,
    CONF_Z3_EXPORT,
    CONF_Z3_IMPORT,
    CONF_Z3_POWER,
    DEFAULTS,
    DOMAIN,
)

_POWER = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="power")
)
_ENERGY = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="energy")
)
_SOC = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
_BOOL = selector.BooleanSelector()

# (key, selector, required)
_TEXT = selector.TextSelector()

FIELDS: tuple[tuple[str, Any, bool], ...] = (
    (CONF_NAME_MAIN, _TEXT, True),
    (CONF_NAME_SECONDARY, _TEXT, True),
    (CONF_Z1_POWER, _POWER, True),
    (CONF_Z1_IMPORT, _ENERGY, False),
    (CONF_Z1_EXPORT, _ENERGY, False),
    (CONF_Z2_POWER, _POWER, True),
    (CONF_Z2_IMPORT, _ENERGY, False),
    (CONF_Z2_EXPORT, _ENERGY, False),
    (CONF_Z3_POWER, _POWER, True),
    (CONF_Z3_IMPORT, _ENERGY, False),
    (CONF_Z3_EXPORT, _ENERGY, False),
    (CONF_PV_AC_POWER, _POWER, False),
    (CONF_PV_AC_ENERGY, _ENERGY, False),
    (CONF_PV_DC_POWER, _POWER, False),
    (CONF_PV_DC_ENERGY, _ENERGY, False),
    (CONF_BAT_POWER, _POWER, False),
    (CONF_INVERT_BAT, _BOOL, False),
    (CONF_BAT_SOC, _SOC, False),
    (CONF_ACIN_POWER, _POWER, False),
    (CONF_INVERT_ACIN, _BOOL, False),
    (CONF_HOUSE_POWER, _POWER, False),
    (CONF_SPOT_PRICE, _SOC, False),
    (CONF_PV_AC_FORECAST, _SOC, False),
    (CONF_PV_DC_FORECAST, _SOC, False),
    (CONF_WEATHER, selector.EntitySelector(selector.EntitySelectorConfig(domain="weather")), False),
    (CONF_OUTDOOR_TEMP, selector.EntitySelector(
        selector.EntitySelectorConfig(domain="sensor", device_class="temperature")), False),
)


def _schema(current: dict[str, Any], use_defaults: bool = False) -> vol.Schema:
    schema: dict[Any, Any] = {}
    for key, sel, required in FIELDS:
        default = current.get(key, DEFAULTS.get(key) if use_defaults else None)
        if sel is _TEXT and not default:
            default = DEFAULTS.get(key)
        if sel is _BOOL:
            schema[vol.Optional(key, default=bool(default))] = sel
            continue
        marker = vol.Required if required else vol.Optional
        if default:
            schema[marker(key, description={"suggested_value": default})] = sel
        else:
            schema[marker(key)] = sel
    return vol.Schema(schema)


class EnergiemanagerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1
    MINOR_VERSION = 4

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Assign input entities."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="Energiemanager", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_schema({}, use_defaults=True))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return options flow."""
        return EnergiemanagerOptionsFlow()


class EnergiemanagerOptionsFlow(OptionsFlow):
    """Re-assign input entities."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = dict(self.config_entry.options or self.config_entry.data)
        return self.async_show_form(step_id="init", data_schema=_schema(current))
