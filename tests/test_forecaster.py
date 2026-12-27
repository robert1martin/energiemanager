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
        self.profiles["secondary"].fit([HourlySample(x.start, 0.4) for x in s], local)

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
    # whole day incl. elapsed slots: add a slot in the past of today
    assert pv.attributes["today_kwh"] == pytest.approx(pv.attributes["today_remaining_kwh"])
    assert float(hass.states.get("sensor.energiemanager_fc_pv_dc").state) == 0

    # WP: beta 0.1 kW/K, temperature -3 from weather -> alpha + 0.1*18
    wp = hass.states.get("sensor.energiemanager_fc_load_wp")
    assert wp.attributes["beta_kw_per_k"] == pytest.approx(0.1, rel=0.01)
    assert float(wp.state) == pytest.approx(1000 + 100 * 18, rel=0.02)
    assert float(hass.states.get("sensor.energiemanager_fc_load_secondary").state) == pytest.approx(400)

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
    assert entry.minor_version == 4
    assert entry.data["name_main"] == "Wir" and entry.data["name_secondary"] == "Markus"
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
    secondary = hass.states.get("sensor.energiemanager_fc_load_secondary")
    assert secondary.attributes["samples"] > 200
    assert float(secondary.state) == pytest.approx(1000, rel=0.01)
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
    assert hass.states.get("sensor.energiemanager_fc_load_secondary").attributes["samples"] > paused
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


async def test_pv_today_includes_elapsed(hass: HomeAssistant) -> None:
    """today_kwh counts the whole day, remaining only from now on."""
    now, _ = _setup_inputs(hass)
    past = now - timedelta(hours=1)
    q = {(past + i * timedelta(minutes=15)).isoformat(): 250 for i in range(4)}  # 1 kWh in the past
    q[now.isoformat()] = 500  # 0.5 kWh now
    if past.date() == now.date():
        hass.states.async_set("sensor.energy_production_today_3", "1.5", {"wh_period_15m": q})
        entry = MockConfigEntry(domain=DOMAIN, data=dict(DEFAULTS), version=1, minor_version=4)
        entry.add_to_hass(hass)
        with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
        pv = hass.states.get("sensor.energiemanager_fc_pv_ac")
        assert pv.attributes["today_kwh"] == pytest.approx(1.5)
        assert pv.attributes["today_remaining_kwh"] == pytest.approx(0.5)
        assert float(hass.states.get("sensor.energiemanager_fc_pv_today").state) == pytest.approx(1.5)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unit_rename_migration(hass: HomeAssistant) -> None:
    """Old markus/wir entities are renamed, names are configurable."""
    from homeassistant.helpers import entity_registry as er

    _setup_inputs(hass)
    cfg = {k: v for k, v in DEFAULTS.items() if k not in ("name_main", "name_secondary")}
    entry = MockConfigEntry(domain=DOMAIN, data=cfg, version=1, minor_version=3)
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_cost_markus_total",
                                  config_entry=entry, suggested_object_id="energiemanager_cost_markus_total")
    old2 = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_energy_wir_own",
                                   config_entry=entry, suggested_object_id="energiemanager_energy_wir_own")
    old3 = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_cost_wp_me",
                                   config_entry=entry, suggested_object_id="energiemanager_cost_wp_me")
    assert old.entity_id == "sensor.energiemanager_cost_markus_total"
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.minor_version == 4
    assert reg.async_get("sensor.energiemanager_cost_secondary_total").unique_id == f"{entry.entry_id}_cost_secondary_total"
    assert reg.async_get("sensor.energiemanager_energy_main_own") is not None
    assert reg.async_get("sensor.energiemanager_cost_wp_main") is not None
    assert reg.async_get("sensor.energiemanager_cost_markus_total") is None
    assert hass.states.get("sensor.energiemanager_cost_secondary_total") is not None
    st = hass.states.get("sensor.energiemanager_status")
    assert st.attributes["unit_names"] == {"main": "Wir", "secondary": "Markus"}
    # name placeholder resolved in entity name
    assert "Markus" in hass.states.get("sensor.energiemanager_power_load_secondary").name
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_planner_simulation(hass: HomeAssistant) -> None:
    """The planner produces a schedule from forecasts and reacts to parameters."""
    now, _ = _setup_inputs(hass)
    # long price horizon: 8 h, expensive in the last 2 h
    prices = []
    for i in range(32):
        p = 0.60 if i >= 24 else 0.10
        prices.append({"start_time": (now + i * timedelta(minutes=15)).isoformat(),
                       "end_time": (now + (i + 1) * timedelta(minutes=15)).isoformat(),
                       "price_per_kwh": p})
    hass.states.async_set("sensor.epex_spot_data_market_price", "0.10",
                          {"unit_of_measurement": "€/kWh", "data": prices})
    cfg = {**DEFAULTS, "battery_soc": "sensor.bat_soc"}
    hass.states.async_set("sensor.bat_soc", "50", {"unit_of_measurement": "%"})

    entry = MockConfigEntry(domain=DOMAIN, data=cfg, version=1, minor_version=4)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mode = hass.states.get("sensor.energiemanager_plan_mode")
    assert mode.state in ("cover_all", "cover_main_wp", "cover_main", "idle", "standby", "export", "grid_charge")
    plan = mode.attributes["plan"]
    assert len(plan) == 32 and mode.attributes["simulation"] is True
    # expensive slots at the end: battery is discharged into the grid (sell 0.582)
    assert any(s["mode"] == "export" for s in plan[24:])
    assert hass.states.get("sensor.energiemanager_plan_benefit").state not in ("unknown", "unavailable")
    arb = hass.states.get("sensor.energiemanager_arbitrage_threshold")
    sell_thr = (0.2566 + 0.95 * 0.0119) / 0.9025
    assert arb.attributes["sell_price_threshold"] == pytest.approx(sell_thr, rel=1e-3)
    assert float(arb.state) == pytest.approx(sell_thr / 0.97, rel=1e-3)  # incl. 3 % fee

    # parameter: no discharge power -> no export
    await hass.services.async_call("number", "set_value",
                                   {"entity_id": "number.energiemanager_discharge_max_kw", "value": 0}, blocking=True)
    await hass.async_block_till_done()
    plan = hass.states.get("sensor.energiemanager_plan_mode").attributes["plan"]
    assert not any(s["mode"] == "export" and s["p"] > 1 for s in plan)

    # no SOC -> plan unavailable with error
    hass.states.async_set("sensor.bat_soc", "unavailable")
    await hass.async_block_till_done()
    entry.runtime_data._recalculate()  # bypass the 1 s throttle of the coordinator
    entry.runtime_data.forecaster.async_rebuild()
    await hass.async_block_till_done()
    st = hass.states.get("sensor.energiemanager_plan_mode")
    assert st.state == "unavailable"
    assert hass.states.get("sensor.energiemanager_status").attributes["planner_error"] == "no_soc"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_plan_reason_in_logbook(hass: HomeAssistant) -> None:
    """Mode changes carry a reason event whose context is used by the state."""
    now, _ = _setup_inputs(hass)
    hass.states.async_set("sensor.bat_soc", "50", {"unit_of_measurement": "%"})
    events = []
    hass.bus.async_listen("energiemanager_plan_reason", lambda e: events.append(e))
    entry = MockConfigEntry(domain=DOMAIN, data={**DEFAULTS, "battery_soc": "sensor.bat_soc"},
                            version=1, minor_version=4)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    st = hass.states.get("sensor.energiemanager_plan_mode")
    assert st.attributes["reason"] and st.attributes["reason_key"]
    assert events and events[-1].data["reason"] == st.attributes["reason"]
    assert st.context.id == events[-1].context.id

    from custom_components.energiemanager.logbook import async_describe_events

    described = {}
    async_describe_events(hass, lambda d, ev, fn: described.setdefault(ev, fn))
    msg = described["energiemanager_plan_reason"](events[-1])
    assert msg["message"] == st.attributes["reason"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_idle_learning_updates_planner(hass: HomeAssistant, freezer) -> None:
    """Measured inverter losses are learned and used by the planner."""
    _setup_inputs(hass)
    hass.states.async_set("sensor.bat_soc", "50", {"unit_of_measurement": "%"})
    cfg = {**DEFAULTS, "battery_soc": "sensor.bat_soc", "battery_power": "sensor.bat_p",
           "house_power": "sensor.house"}
    entry = MockConfigEntry(domain=DOMAIN, data=cfg, version=1, minor_version=4)
    entry.add_to_hass(hass)
    with patch("custom_components.energiemanager.forecaster.Forecaster.async_refit"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    sensor = hass.states.get("sensor.energiemanager_idle_consumption")
    assert float(sensor.state) == 160 and sensor.attributes["source"] == "configured"

    coord = entry.runtime_data
    coord.idle.min_on = 3
    # Night, battery discharging: Z1 import 1000, Z2 500, Z3 -900 (multis feed),
    # house 2400 -> main load 1000; losses = DC balance - main load
    out = 1900
    for i in range(4 * 31):
        load = 1000 + (i // 31) * 300  # vary output per window for the regression
        z3 = -(out + (i // 31) * 300) + load
        hass.states.async_set("sensor.netzzahler_grid_power", "1000", {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.z2_power_total", "500", {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.z3_power_total", str(z3 - load + load), {"unit_of_measurement": "W"})
        multi = -(out + (i // 31) * 300)
        loss = 95 + (-multi) * (1 / 0.95 - 1)
        hass.states.async_set("sensor.bat_p", str(multi - loss), {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.house", str(1000 - z3 + load), {"unit_of_measurement": "W"})
        freezer.tick(timedelta(seconds=10))
        coord._recalculate()
    await hass.async_block_till_done()
    assert coord.idle.on["n"] >= 3
    assert coord.idle.idle_on == pytest.approx(95, abs=5)
    sensor = hass.states.get("sensor.energiemanager_idle_consumption")
    assert sensor.attributes["source"] == "learned"
    assert float(sensor.state) == pytest.approx(95, abs=5)
    assert coord.planner.params.idle_on_w == pytest.approx(95, abs=5)

    # switch off -> configured value again
    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.energiemanager_use_learned_idle"}, blocking=True)
    assert coord.planner.params.idle_on_w == 160
    assert hass.states.get("sensor.energiemanager_idle_consumption").attributes["source"] == "configured"
    assert await hass.config_entries.async_unload(entry.entry_id)
