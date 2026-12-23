"""Integration test with a real Home Assistant test instance."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util

from custom_components.energiemanager.const import DEFAULTS, DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

CONFIG = {
    **DEFAULTS,
    "battery_power": "sensor.bat_power",
    "battery_soc": "sensor.bat_soc",
    "house_power": "sensor.house",
    "spot_price": "sensor.spot",
}


def _set(hass: HomeAssistant, entity_id: str, value, unit="W"):
    hass.states.async_set(entity_id, str(value), {"unit_of_measurement": unit})


def _zielbild(hass: HomeAssistant):
    _set(hass, "sensor.netzzahler_grid_power", 1080)
    _set(hass, "sensor.z2_power_total", 0.18, "kW")
    _set(hass, "sensor.z3_power_total", -842)
    _set(hass, "sensor.pv_zahler_pv_suddach_power", 0)
    _set(hass, "sensor.garage_leistung_pv_ertrag", 0)
    _set(hass, "sensor.bat_power", -1273)
    _set(hass, "sensor.bat_soc", 4.3, "%")
    _set(hass, "sensor.house", 2353)
    hass.states.async_set("sensor.spot", "8.0", {"unit_of_measurement": "ct/kWh"})


def _state(hass, key: str):
    state = hass.states.get(f"sensor.energiemanager_{key}")
    assert state is not None, key
    return state


async def test_config_flow(hass: HomeAssistant) -> None:
    """Config flow creates an entry, second one aborts."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(DEFAULTS))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.ABORT


async def test_flows_and_energy(hass: HomeAssistant, freezer) -> None:
    """Sensors reflect the Zielbild values and energy is integrated."""
    _zielbild(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert float(_state(hass, "power_secondary_grid").state) == 900
    assert float(_state(hass, "power_wp_grid").state) == 180
    assert float(_state(hass, "power_wp_own").state) == 842
    assert float(_state(hass, "power_load_main").state) == 431
    assert float(_state(hass, "battery_soc").state) == 4.3
    assert _state(hass, "status").state == "ok"

    # one hour in 10 s ticks -> WP own energy 0.842 kWh
    for _ in range(360):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert float(_state(hass, "energy_wp_own").state) == pytest.approx(0.842, abs=0.01)

    # Billing after one hour
    p = 0.2566
    wp = 0.18 * p + 0.842 * 0.75 * p
    share = 0.4 / 3 + 0.6 * 72 / 209
    assert float(_state(hass, "cost_wp_total").state) == pytest.approx(wp, rel=0.02)
    assert float(_state(hass, "cost_wp_secondary").state) == pytest.approx(wp * share, rel=0.02)
    assert float(_state(hass, "cost_secondary_energy").state) == pytest.approx(0.9 * p, rel=0.02)
    assert float(_state(hass, "tenant_wp_share").state) == pytest.approx(share * 100, abs=0.01)
    assert float(_state(hass, "sell_price").state) == pytest.approx(0.0776)
    assert _state(hass, "status").attributes["main_method"] == "house_consumption"

    # Change a parameter via number entity (displayed in %)
    await hass.services.async_call(
        "number", "set_value",
        {"entity_id": "number.energiemanager_ww_share", "value": 50}, blocking=True,
    )
    assert float(_state(hass, "tenant_wp_share").state) == pytest.approx(
        (0.5 / 3 + 0.5 * 72 / 209) * 100, abs=0.01
    )

    # Missing mandatory input -> unavailable, no further integration
    hass.states.async_set("sensor.z2_power_total", "unavailable")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _state(hass, "status").state == "unavailable"
    assert _state(hass, "power_wp_grid").state == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_restore(hass: HomeAssistant) -> None:
    """Counters and parameters are restored after restart."""
    from homeassistant.core import State
    from pytest_homeassistant_custom_component.common import mock_restore_cache_with_extra_data

    mock_restore_cache_with_extra_data(hass, [
        (State("sensor.energiemanager_energy_wp_own", "12.5"),
         {"native_value": 12.5, "native_unit_of_measurement": "kWh"}),
        (State("sensor.energiemanager_cost_secondary_total", "33.3"),
         {"native_value": 33.3, "native_unit_of_measurement": "EUR"}),
        (State("number.energiemanager_price_buy", "0.3"),
         {"native_value": 0.3, "native_min_value": 0, "native_max_value": 1,
          "native_step": 0.0001, "native_unit_of_measurement": "EUR/kWh"}),
    ])
    _zielbild(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert float(_state(hass, "energy_wp_own").state) == pytest.approx(12.5, abs=0.001)
    assert float(_state(hass, "cost_secondary_total").state) == pytest.approx(33.3, abs=0.01)
    assert hass.states.get("number.energiemanager_price_buy").state == "0.3"
    assert entry.runtime_data.tariff.price_buy == 0.3


async def test_card_registered(hass: HomeAssistant, _mock_frontend) -> None:
    """The flow card is served and added to the frontend."""
    import pathlib

    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    url = _mock_frontend.call_args[0][1]
    assert url.startswith("/energiemanager_static/energiemanager-flow-card.js")
    cfg = hass.http.async_register_static_paths.call_args[0][0][0]
    assert (pathlib.Path(cfg.path) / "energiemanager-flow-card.js").is_file()
