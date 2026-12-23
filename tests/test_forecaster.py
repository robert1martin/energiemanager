"""Integration tests for stage 4 (forecasts)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant, ServiceResponse, SupportsResponse
from homeassistant.util import dt as dt_util

from custom_components.energiemanager.const import DEFAULTS, DOMAIN
from custom_components.energiemanager.forecast import HourlySample, slot_floor

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def _setup_inputs(hass: HomeAssistant):
    now = slot_floor(dt_util.now())
    for eid, v, unit in (
        ("sensor.netzzahler_grid_power", 1000, "W"),
        ("sensor.z2_power_total", 500, "W"),
        ("sensor.z3_power_total", 200, "W"),
        ("sensor.vitocal_7470763204751123_outside_temperature", 4.0, "°C"),
    ):
        hass.states.async_set(eid, str(v), {"unit_of_measurement": unit})
    prices = [
        {"start_time": (now + i * timedelta(minutes=15)).isoformat(),
         "end_time": (now + (i + 1) * timedelta(minutes=15)).isoformat(),
         "price_per_kwh": 0.10 + 0.01 * i}
        for i in range(8)
    ]
    hass.states.async_set("sensor.epex_spot_data_market_price", "0.10",
                          {"unit_of_measurement": "€/kWh", "data": prices})
    q = {(now + i * timedelta(minutes=15)).isoformat(): 500 for i in range(4)}  # 2000 W
    hass.states.async_set("sensor.energy_production_today_3", "10", {"wh_period_15m": q})
    tomorrow = slot_floor(now + timedelta(days=1)).replace(hour=12, minute=0)
    hass.states.async_set("sensor.energy_production_tomorrow_3", "20",
                          {"wh_period_15m": {tomorrow.isoformat(): 1000}})
    hass.states.async_set("weather.wetter_bermatingen", "cloudy")
    return now, prices


async def test_forecast_sensors(hass: HomeAssistant) -> None:
    """Prices, PV (today + tomorrow), temperature and load are combined."""
    now, _ = _setup_inputs(hass)

    async def get_forecasts(call) -> ServiceResponse:
        return {"weather.wetter_bermatingen": {"forecast": [
            {"datetime": now.isoformat(), "temperature": -3.0},
        ]}}

    hass.services.async_register("weather", "get_forecasts", get_forecasts,
                                 supports_response=SupportsResponse.ONLY)

    async def fake_refit(self):
        s = [HourlySample(dt_util.now() - timedelta(hours=h), 1.0 + 0.1 * max(0, 15 - 5), 5.0) for h in range(1, 200)]
        s += [HourlySample(dt_util.now() - timedelta(hours=h), 1.0, 15.0) for h in range(200, 400)]
        local = dt_util.now()
        self.profiles["wp"].fit(s, local, use_temp=True)
        self.profiles["markus"].fit([HourlySample(x.start, 0.4) for x in s], local)

    entry = MockConfigEntry(domain=DOMAIN, data=dict(DEFAULTS), version=1, minor_version=3)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit", fake_refit):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    spot = hass.states.get("sensor.energiemanager_fc_price_spot")
    assert float(spot.state) == pytest.approx(0.10)
    fc = spot.attributes["forecast"]
    assert len(fc) == 48 * 4
    assert fc[3]["v"] == pytest.approx(0.13) and fc[8]["v"] is None
    sell = hass.states.get("sensor.energiemanager_fc_price_sell").attributes["forecast"]
    assert sell[0]["v"] == pytest.approx(0.097)
    buy = hass.states.get("sensor.energiemanager_fc_price_buy")
    assert float(buy.state) == pytest.approx(0.2566)

    pv = hass.states.get("sensor.energiemanager_fc_pv_ac")
    assert float(pv.state) == 2000
    assert pv.attributes["correction_factor"] == 1.0
    assert pv.attributes["tomorrow_kwh"] == pytest.approx(1.0)
    assert float(hass.states.get("sensor.energiemanager_fc_pv_dc").state) == 0

    # WP: beta 0.1 kW/K, temperature -3 from weather -> alpha + 0.1*18
    wp = hass.states.get("sensor.energiemanager_fc_load_wp")
    assert wp.attributes["beta_kw_per_k"] == pytest.approx(0.1, rel=0.01)
    assert float(wp.state) == pytest.approx(1000 + 100 * 18, rel=0.02)
    assert float(hass.states.get("sensor.energiemanager_fc_load_markus").state) == pytest.approx(400)

    # dynamic tariff switch -> buy price follows spot
    await hass.services.async_call("switch", "turn_on",
                                   {"entity_id": "switch.energiemanager_dynamic_buy"}, blocking=True)
    buy = hass.states.get("sensor.energiemanager_fc_price_buy")
    assert float(buy.state) == pytest.approx((0.10 + 0.17) * 1.19, rel=1e-4)
    assert buy.attributes["forecast"][8]["v"] is None

    # recorder must not store the series
    assert "forecast" in hass.states.get("sensor.energiemanager_fc_load_wp").attributes
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_migration_adds_new_inputs(hass: HomeAssistant) -> None:
    """Entries from v0.5 get the new forecast inputs if entities exist."""
    _setup_inputs(hass)
    old = {k: v for k, v in DEFAULTS.items() if k not in ("spot_price", "pv_ac_forecast", "pv_dc_forecast", "weather", "outdoor_temp")}
    old["spot_price"] = ""  # cleared in options flow earlier
    entry = MockConfigEntry(domain=DOMAIN, data=old, version=1, minor_version=2)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.minor_version == 3
    assert entry.data["pv_ac_forecast"] == "sensor.energy_production_today_3"
    assert entry.data["spot_price"] == "sensor.epex_spot_data_market_price"
    # added even if the entity does not exist yet (other integration still loading)
    assert entry.data["pv_dc_forecast"] == "sensor.energy_production_today_4"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_refit_from_statistics(hass: HomeAssistant, recorder_mock) -> None:
    """Load profiles are fitted from recorder statistics."""
    from homeassistant.components.recorder.statistics import async_import_statistics

    _setup_inputs(hass)
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(days=10)
    sums = {"z1i": 0.0, "z2i": 0.0, "z3i": 0.0}
    rows = {k: [] for k in sums}
    for h in range(240):
        sums["z1i"] += 3.0
        sums["z2i"] += 2.0
        sums["z3i"] += 0.5
        for k in sums:
            rows[k].append({"start": start + timedelta(hours=h), "state": sums[k], "sum": sums[k]})
    for k, sid in (("z1i", "sensor.netzzahler_netz_bezug"), ("z2i", "sensor.z2_bezug"), ("z3i", "sensor.z3_bezug")):
        async_import_statistics(hass, {"source": "recorder", "statistic_id": sid, "name": None,
                                       "unit_of_measurement": "kWh", "has_mean": False, "has_sum": True}, rows[k])
    for sid in ("sensor.netzzahler_netz_einspeisung", "sensor.z2_einspeisung", "sensor.z3_einspeisung"):
        async_import_statistics(hass, {"source": "recorder", "statistic_id": sid, "name": None,
                                       "unit_of_measurement": "kWh", "has_mean": False, "has_sum": True},
                                [{"start": start + timedelta(hours=h), "state": 0, "sum": 0} for h in range(240)])
    await hass.async_block_till_done()
    from homeassistant.components.recorder import get_instance

    await get_instance(hass).async_block_till_done()

    cfg = {k: v for k, v in DEFAULTS.items() if k not in ("weather",)}
    entry = MockConfigEntry(domain=DOMAIN, data=cfg, version=1, minor_version=3)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.forecaster.async_refit()
    entry.runtime_data.forecaster.async_rebuild()
    markus = hass.states.get("sensor.energiemanager_fc_load_markus")
    assert markus.attributes["samples"] > 200
    assert float(markus.state) == pytest.approx(1000, rel=0.01)
    assert float(hass.states.get("sensor.energiemanager_fc_load_wp").state) == pytest.approx(1500, rel=0.01)
    wp_samples = hass.states.get("sensor.energiemanager_fc_load_wp").attributes["samples"]

    # learning pause, backdated 3 days -> fewer WP samples, Markus unchanged
    await hass.services.async_call("switch", "turn_on",
                                   {"entity_id": "switch.energiemanager_wp_learning_paused"}, blocking=True)
    await hass.async_block_till_done()
    sw = hass.states.get("switch.energiemanager_wp_learning_paused")
    assert sw.state == "on" and sw.attributes["excluded_periods"][0]["end"] is None
    paused = hass.states.get("sensor.energiemanager_fc_load_wp").attributes["samples"]
    assert wp_samples - paused >= 3 * 24 - 1
    assert hass.states.get("sensor.energiemanager_fc_load_markus").attributes["samples"] > paused
    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.energiemanager_wp_learning_paused"}, blocking=True)
    sw = hass.states.get("switch.energiemanager_wp_learning_paused")
    assert sw.state == "off" and sw.attributes["excluded_periods"][0]["end"] is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_initial_fit_waits_for_start(hass: HomeAssistant) -> None:
    """Before homeassistant_started the initial fit is deferred."""
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import CoreState

    _setup_inputs(hass)
    hass.set_state(CoreState.starting)
    calls = []

    async def fake_refit(self):
        calls.append(1)

    entry = MockConfigEntry(domain=DOMAIN, data=dict(DEFAULTS), version=1, minor_version=3)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit", fake_refit):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert calls == []
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        assert calls == [1]
    # PV from the forecast sensor that appeared during startup
    assert float(hass.states.get("sensor.energiemanager_fc_pv_ac").state) == 2000
    assert await hass.config_entries.async_unload(entry.entry_id)
