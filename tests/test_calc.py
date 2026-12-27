"""Tests for the pure calculation module."""

import pathlib
import sys

import pytest

sys.path.insert(
    0, str(pathlib.Path(__file__).parents[1] / "custom_components" / "energiemanager")
)

from calc import (  # noqa: E402
    EnergyIntegrator,
    MeterDeltaCounter,
    SECONDS_PER_MONTH,
    Tariff,
    cost_increments,
    compute_flows,
    energy_to_kwh,
    meter_consumption,
    power_to_w,
)


def test_zielbild_example():
    """Values from zielbild.png."""
    f = compute_flows(p1=1080, p2=180, p3=-842, p_pv_ac=0, p_pv_dc=0, p_bat=-1273)
    assert f.load_secondary == 900
    assert f.secondary_grid == 900 and f.secondary_own == 0
    assert f.load_wp == 1022
    assert f.wp_grid == 180 and f.wp_own == 842
    assert f.load_main == 431
    assert f.main_grid == 0 and f.main_own == 431
    assert f.grid_to_battery == 0
    assert f.battery_discharge == 1273 and f.battery_charge == 0
    assert f.grid_import == 1080 and f.grid_export == 0
    assert f.multi_ac == -1273  # dc balance mode: no losses known


def test_own_power_reaches_secondary():
    """Battery supplies the whole house (setpoint 0 at Z1)."""
    f = compute_flows(p1=0, p2=-900, p3=-1900, p_bat=-2300)
    assert f.secondary_own == 900 and f.secondary_grid == 0
    assert f.wp_own == 1000 and f.wp_grid == 0
    assert f.load_main == 400 and f.main_own == 400


def test_partial_own_secondary():
    """Z2 carries 300 W own power left, Markus takes rest from grid."""
    f = compute_flows(p1=600, p2=-300, p3=-1300, p_bat=-1500)
    assert f.load_secondary == 900
    assert f.secondary_own == 300 and f.secondary_grid == 600


def test_export_with_pv():
    """PV surplus exported through the whole cascade."""
    f = compute_flows(p1=-3000, p2=-3800, p3=-5000, p_pv_ac=6000, p_pv_dc=2500, p_bat=3000)
    assert f.grid_export == 3000
    assert f.secondary_own == 800 and f.secondary_grid == 0
    assert f.wp_own == 1200 and f.wp_grid == 0
    assert f.load_main == 500
    assert f.pv_total == 8500


def test_grid_charging_battery():
    """Grid charges battery: P3 exceeds Wir load."""
    f = compute_flows(p1=9000, p2=8000, p3=7000, p_bat=6600)
    assert f.load_main == 400
    assert f.main_grid == 400 and f.main_own == 0
    assert f.grid_to_battery == 6600
    assert f.wp_grid == 1000 and f.secondary_grid == 1000


def test_negative_noise_clamped():
    """Meter noise must not produce negative loads."""
    f = compute_flows(p1=100, p2=105, p3=50, p_bat=0)
    assert f.load_secondary == 0
    assert f.secondary_grid == 0 and f.secondary_own == 0


def test_main_from_acin_and_losses():
    """Exact Wir load via Multi AC-in power, losses incl. idle consumption."""
    # Z3 imports 200 W, FoxESS 3000 W, Multis take 2800 W from AC bus -> Wir 400 W
    f = compute_flows(1000, 500, 200, p_pv_ac=3000, p_pv_dc=1000, p_bat=3600, p_acin=2800)
    assert f.load_main == 400
    assert f.inverter_losses == 200
    assert f.main_grid == 200 and f.main_own == 200
    assert f.multi_ac == 2800


def test_main_missing():
    """Wir unknown without battery or AC-in power."""
    f = compute_flows(1000, 500, 200)
    assert f.load_main is None and f.main_grid is None and f.grid_to_battery is None


def test_units():
    """Unit conversion."""
    assert power_to_w(1.5, "kW") == 1500
    assert power_to_w(10, None) == 10
    assert energy_to_kwh(2500, "Wh") == 2.5
    assert energy_to_kwh(1, "MWh") == 1000


def test_meter_consumption():
    """Exact consumption from bidirectional meters."""
    assert meter_consumption(1000, 200, 500, 300) == 600


def test_integrator():
    """Left Riemann sum, gap handling, restore."""
    integ = EnergyIntegrator(max_gap_s=120)
    integ.restore("a", 10.0)
    integ.update(0, {"a": 3600, "b": None})
    integ.update(60, {"a": 7200})  # 3600 W * 60 s = 0.06 kWh
    assert integ.totals["a"] == pytest.approx(10.06)
    integ.update(1000, {"a": 0})  # gap too large -> discarded
    assert integ.totals["a"] == pytest.approx(10.06)
    integ.update(1030, {"a": 0})
    assert integ.totals["a"] == pytest.approx(10.06)
    assert "b" not in integ.totals
    integ.reset_reference()
    integ.update(1100, {"a": 1000})
    assert integ.totals["a"] == pytest.approx(10.06)


def test_meter_delta_counter():
    """Delta based meter consumption incl. reset handling."""
    c = MeterDeltaCounter()
    c.restore(5.0)
    c.update(1000, 200, 500, 300)  # first sample: reference only
    assert c.total == 5.0
    c.update(1002, 200, 501, 300.5)  # Z1 +2, Z2 net +0.5 -> 1.5 kWh
    assert c.total == pytest.approx(6.5)
    c.update(0, 0, 501, 300.5)  # meter replaced -> skip, rebase
    assert c.total == pytest.approx(6.5)
    c.update(1, 0, 501, 300.5)
    assert c.total == pytest.approx(7.5)


def test_main_from_house_consumption():
    """Victron AC consumption covering the whole cascade."""
    # Zielbild: Markus 900 + WP 1022 + Wir 431 = 2353
    f = compute_flows(1080, 180, -842, p_bat=-1300, p_house=2353)
    assert f.load_main == 431
    assert f.inverter_losses == 27  # DC balance 458 - 431
    assert f.multi_ac == -1273


def test_tariff_share():
    """WP tenant share from the three parameters."""
    t = Tariff()
    assert t.tenant_wp_share == pytest.approx(0.4 / 3 + 0.6 * 72 / 209)  # ~0.340
    assert t.sell_price(0.10) == pytest.approx(0.097)
    assert t.sell_price(-0.10) == pytest.approx(-0.10)
    assert Tariff(marketing_per_kwh=0.002).sell_price(0.10) == pytest.approx(0.095)


def test_cost_increments():
    """Billing for one hour of Zielbild operation."""
    t = Tariff()
    e = {"secondary_grid": 0.9, "secondary_own": 0.0, "wp_grid": 0.18, "wp_own": 0.842,
         "grid_import": 1.08, "grid_export": 0.0}
    inc = cost_increments(e, 3600, t, spot=0.08)
    p = 0.2566
    assert inc["secondary_energy"] == pytest.approx(0.9 * p)
    wp = 0.18 * p + 0.842 * 0.75 * p
    assert inc["wp_total"] == pytest.approx(wp)
    assert inc["wp_secondary"] == pytest.approx(wp * t.tenant_wp_share)
    months = 3600 / SECONDS_PER_MONTH
    assert inc["secondary_base_fee"] == pytest.approx(14.02 * 0.5 * months)
    assert inc["grid_cost"] == pytest.approx(1.08 * p + 14.02 * months)
    assert inc["feedin_revenue"] == 0
    assert inc["net_cost_main"] == pytest.approx(
        inc["grid_cost"] + inc["feedin_fees"] - inc["secondary_total"]
    )
    assert "feedin_revenue" not in cost_increments(e, 0, t, spot=None)


def test_month_of_base_fees():
    """A full month accrues exactly the monthly fees."""
    inc = cost_increments({}, SECONDS_PER_MONTH, Tariff(marketing_month=6), spot=None)
    assert inc["grid_cost"] == pytest.approx(14.02)
    assert inc["secondary_base_fee"] == pytest.approx(7.01)
    assert inc["feedin_fees"] == pytest.approx(14.93)


def test_idle_estimator_regression():
    """Idle and slope are recovered from discharge windows with varying power."""
    from calc import IdleEstimator

    est = IdleEstimator(window_s=300, min_windows_on=6)
    t = 0.0
    for i in range(40):
        out = 300 + (i % 8) * 600  # 300 .. 4500 W
        loss = 110 + out * (1 / 0.94 - 1)
        for _ in range(31):  # one window of 10 s samples
            est.add(t, -out, loss, -(out + loss), 0)
            t += 10
    assert est.idle_on == pytest.approx(110, abs=1)
    assert est.eta_discharge == pytest.approx(0.94, abs=0.002)
    assert est.idle_standby is None


def test_idle_estimator_low_spread_and_standby():
    """Constant low power: offset learned with assumed efficiency; standby mean."""
    from calc import IdleEstimator

    est = IdleEstimator(window_s=300, min_windows_on=6, min_windows_standby=3)
    t = 0.0
    for _ in range(10):
        for _ in range(31):
            est.add(t, -450, 90 + 450 * (1 / 0.95 - 1), -560, 0)
            t += 10
    assert est.idle_on == pytest.approx(90, abs=1)
    assert est.eta_discharge is None
    for _ in range(5):
        for _ in range(31):
            est.add(t, 72, 72, 0, 0)  # charger only: AC draw = idle
            t += 10
    assert est.idle_standby == pytest.approx(72, abs=0.5)
    # gaps discard the window, serialisation round trip
    est2 = IdleEstimator(window_s=300, min_windows_on=6, min_windows_standby=3)
    est2.restore(est.as_dict())
    assert est2.idle_on == pytest.approx(est.idle_on)
    assert est2.idle_standby == pytest.approx(72, abs=0.5)


def test_idle_estimator_ignores_pv_and_charging():
    from calc import IdleEstimator

    est = IdleEstimator(window_s=300, min_windows_standby=1)
    t = 0.0
    for _ in range(3):
        for _ in range(31):
            est.add(t, 100, 300, 2000, 2500)  # DC PV charging - not standby
            t += 10
    assert est.idle_standby is None and est.idle_on is None

