"""Tests for the battery optimizer."""

from datetime import UTC, datetime, timedelta
import pathlib
import sys

import pytest

sys.path.insert(
    0, str(pathlib.Path(__file__).parents[1] / "custom_components" / "energiemanager")
)

from calc import Tariff  # noqa: E402
from optimizer import (  # noqa: E402
    BatteryParams,
    SlotInput,
    _Model,
    arbitrage_sell_threshold,
    optimize,
)

T0 = datetime(2026, 12, 23, tzinfo=UTC)
TARIFF = Tariff()


def slots(n, **kw):
    base = {"buy": 0.2566, "sell": 0.08, "load_main": 400, "load_wp": 800, "load_secondary": 300}
    base.update(kw)
    return [SlotInput(T0 + i * timedelta(minutes=15), **base) for i in range(n)]


def P(**kw):
    p = BatteryParams(soc_step_kwh=0.25)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def modes(plan):
    return [s.mode for s in plan.slots]


def test_energy_balance_cover_all():
    """cover_all: Z1 = 0 while the battery can deliver, SOC drops accordingly."""
    p = P()
    m = _Model(p, TARIFF)
    s = slots(1)[0]
    cost, e_next, p_ac, z1 = m.step(s, "cover_all", 10.0)
    assert p_ac == pytest.approx(1500)
    assert z1 == pytest.approx(0)
    assert 10.0 - e_next == pytest.approx((1500 / 0.95 + 160) * 0.25 / 1000)
    # receipts of the secondary unit: 300 W own power at 75 % + WP share at 75 %
    receipts = 0.2566 * 0.75 * (300 + TARIFF.tenant_wp_share * 800) * 0.25 / 1000
    wear = (10.0 - e_next) * p.wear_eur_per_kwh
    assert cost == pytest.approx(-receipts + wear)


def test_empty_battery_falls_back_to_grid():
    m = _Model(P(), TARIFF)
    s = slots(1)[0]
    cost, e_next, p_ac, z1 = m.step(s, "cover_all", 0.0)
    assert e_next == pytest.approx(0.0)
    # multis must even charge a little to cover their idle consumption
    assert p_ac <= 0 and z1 >= 1500


def test_full_battery_does_not_export_at_negative_price():
    m = _Model(P(), TARIFF)
    s = slots(1, sell=-0.05, pv_dc=4000, load_main=200, load_wp=0, load_secondary=0)[0]
    _, e_next, p_ac, z1 = m.step(s, "idle", 84.0)
    assert e_next == pytest.approx(84.0)
    assert z1 >= -1  # DC PV curtailed instead of exported
    _, _, _, z1_pos = m.step(slots(1, sell=0.05, pv_dc=4000, load_main=200, load_wp=0, load_secondary=0)[0], "idle", 84.0)
    assert z1_pos < -3000  # positive price: DC PV is fed in


def test_standby_saves_idle_when_empty():
    """Empty battery, nothing to gain: charger only (80 W) instead of on (160 W)."""
    plan = optimize(slots(16), 0.0, P(), TARIFF)
    assert set(modes(plan)) == {"standby"}


def test_secondary_served_from_grid_when_energy_scarce():
    """Battery energy is worth more for main/WP than for the secondary unit (75 %)."""
    p = P(allow_grid_charge=False)
    plan = optimize(slots(96), 5.0, p, TARIFF)
    first = plan.slots[0].mode
    assert first in ("cover_main_wp", "cover_main")
    assert "cover_all" not in modes(plan)[:8]


def test_cover_all_when_energy_plentiful():
    plan = optimize(slots(32), 80.0, P(allow_grid_charge=False), TARIFF)
    assert modes(plan)[0] == "cover_all"


def test_arbitrage_charge_and_export():
    """Cheap now (20 ct), expensive later (60 ct sell): grid charge, then export."""
    n = 32
    ss = slots(n, load_main=0, load_wp=0, load_secondary=0)
    for i, s in enumerate(ss):
        if i < 8:
            s.buy, s.sell = 0.20, 0.0
        elif i >= 24:
            s.buy, s.sell = 0.70, 0.60
        else:
            s.buy, s.sell = 0.30, 0.10
    plan = optimize(ss, 0.0, P(), TARIFF)
    ms = modes(plan)
    assert set(ms[:8]) == {"grid_charge"}
    assert "export" in ms[24:]
    assert plan.benefit > 0
    # not profitable: sell price below threshold
    thr = arbitrage_sell_threshold(0.20, P())
    assert thr == pytest.approx((0.20 + 0.95 * 0.0119) / 0.9025)
    for s in ss[24:]:
        s.sell = thr - 0.02
    plan2 = optimize(ss, 0.0, P(), TARIFF)
    assert "grid_charge" not in modes(plan2)


def test_free_capacity_before_negative_prices():
    """FoxESS cannot be curtailed: empty battery before negative midday prices."""
    n = 48
    ss = slots(n, load_main=300, load_wp=200, load_secondary=200, sell=0.08)
    for i in range(16, 32):  # 4 h of 9 kW AC surplus at negative prices
        ss[i].pv_ac = 9700
        ss[i].sell = -0.10
        ss[i].buy = 0.2566
    plan = optimize(ss, 84.0, P(), TARIFF)
    before = plan.slots[15].e_end
    assert before < 84.0 - 20  # battery made room
    # exported energy at negative prices is small
    neg_export = sum(max(-s.grid, 0) for s in plan.slots[16:32]) * 0.25 / 1000
    assert neg_export < 5


def test_benefit_vs_baseline_non_negative():
    ss = slots(96)
    for i, s in enumerate(ss):
        s.pv_ac = max(0.0, 6000 * (1 - abs(i - 48) / 20))
        s.sell = 0.05 + 0.002 * i
    plan = optimize(ss, 30.0, P(), TARIFF)
    assert plan.benefit >= -0.01
    assert len(plan.slots) == 96
    assert all(0 <= s.e_end <= 84.0 + 1e-6 for s in plan.slots)


def test_reasons():
    """Every mode gets a readable reason; shadow price is reported."""
    from reasons import explain

    names = {"main": "Wir", "secondary": "Markus"}
    now = T0
    # arbitrage scenario -> grid_charge + export reasons
    ss = slots(32, load_main=0, load_wp=0, load_secondary=0)
    for i, s in enumerate(ss):
        s.buy, s.sell = (0.20, 0.0) if i < 8 else ((0.70, 0.60) if i >= 24 else (0.30, 0.10))
    plan = optimize(ss, 0.0, P(), TARIFF)
    key, text = explain(plan.slots, ss, 0, TARIFF, P(), names, now)
    assert key == "grid_charge" and "Netzladen zu 20,0 ct/kWh" in text and "06:00" in text
    idx = next(i for i, s in enumerate(plan.slots) if s.mode == "export")
    key, text = explain(plan.slots, ss, idx, TARIFF, P(), names, now)
    assert key == "export" and "60,0 ct/kWh" in text
    # scarce energy -> secondary from grid
    plan = optimize(slots(96), 5.0, P(allow_grid_charge=False), TARIFF)
    key, text = explain(plan.slots, slots(96), 0, TARIFF, P(), names, now)
    # battery runs empty -> reason explains the idle consumption effect
    assert key == "cover_main_wp_idle" and "statt nur Wir" in text and "Ruhestrom" in text
    assert plan.slots[0].value_per_kwh > 0.2566 * 0.75
    # empty battery -> standby
    plan = optimize(slots(16), 0.0, P(), TARIFF)
    key, text = explain(plan.slots, slots(16), 0, TARIFF, P(), names, now, "en")
    assert key == "standby_empty" and "80 W" in text
    # short horizon: switching not worth it -> stays on, reason says battery empty
    plan = optimize(slots(8), 0.0, P(), TARIFF)
    key, _ = explain(plan.slots, slots(8), 0, TARIFF, P(), names, now)
    assert key == "empty_on"


def test_reason_value_when_battery_lasts():
    """No standby ahead: the classic value reason is used."""
    from reasons import explain

    plan = optimize(slots(32), 40.0, P(allow_grid_charge=False), TARIFF)
    key, text = explain(plan.slots, slots(32), 0, TARIFF, P(), {"main": "Wir", "secondary": "Markus"}, T0)
    assert key in ("cover_main_wp", "cover_all", "cover_main")
    assert "Ruhestrom" not in text
