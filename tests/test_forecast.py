"""Tests for the pure forecast module."""

from datetime import UTC, datetime, timedelta
import pathlib
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(
    0, str(pathlib.Path(__file__).parents[1] / "custom_components" / "energiemanager")
)

from forecast import (  # noqa: E402
    HourlySample,
    LoadProfile,
    PvCorrection,
    build_load_samples,
    hourly_changes,
    parse_price_data,
    parse_pv_attributes,
    slot_floor,
    slot_grid,
    temperature_series,
)

TZ = ZoneInfo("Europe/Berlin")


def test_slot_grid():
    now = datetime(2026, 12, 23, 10, 37, 12, tzinfo=TZ)
    assert slot_floor(now) == datetime(2026, 12, 23, 10, 30, tzinfo=TZ)
    g = slot_grid(now, 1)
    assert len(g) == 4 and g[0].minute == 30 and g[-1] == datetime(2026, 12, 23, 11, 15, tzinfo=TZ)


def test_parse_price_15min_and_hourly():
    data = [
        {"start_time": "2026-12-23T10:00:00+01:00", "end_time": "2026-12-23T10:15:00+01:00", "price_per_kwh": 0.1},
        {"start_time": "2026-12-23T10:15:00+01:00", "end_time": "2026-12-23T10:30:00+01:00", "price_per_kwh": 0.2},
        {"start_time": "2026-12-23T11:00:00+01:00", "end_time": "2026-12-23T12:00:00+01:00", "price_per_kwh": -0.05},
        {"start_time": "broken"},
    ]
    p = parse_price_data(data)
    assert p[datetime(2026, 12, 23, 10, 15, tzinfo=TZ)] == 0.2
    hourly = [v for k, v in p.items() if k.hour == 11]
    assert hourly == [-0.05] * 4


def test_parse_pv_15m():
    attrs = {"wh_period_15m": {"2026-06-21T12:00:00+02:00": 1500, "2026-06-21T12:15:00+02:00": 1250.5}}
    p = parse_pv_attributes(attrs)
    assert p[datetime(2026, 6, 21, 12, 0, tzinfo=TZ)] == 6000
    assert p[datetime(2026, 6, 21, 12, 15, tzinfo=TZ)] == 5002


def test_parse_pv_watts_interpolated():
    attrs = {"watts": {"2026-06-21T12:00:00+02:00": 0, "2026-06-21T13:00:00+02:00": 4000}}
    p = parse_pv_attributes(attrs)
    # slot 12:00 centre 12:07:30 -> 500 W, slot 12:45 centre 12:52:30 -> 3500 W
    assert p[datetime(2026, 6, 21, 12, 0, tzinfo=TZ)] == pytest.approx(500)
    assert p[datetime(2026, 6, 21, 12, 45, tzinfo=TZ)] == pytest.approx(3500)


def test_parse_pv_hourly_fallback():
    p = parse_pv_attributes({"wh_period": {"2026-06-21T12:00:00+02:00": 3000}})
    assert len(p) == 4 and set(p.values()) == {3000.0}
    assert parse_pv_attributes(None) == {}


def test_pv_correction():
    c = PvCorrection()
    assert c.factor == 1.0
    c.add("2026-06-20", 8.0, 10.0)
    assert c.factor == 1.0  # current day not closed yet
    c.add("2026-06-21", 1.0, 1.0)
    assert c.factor == pytest.approx(0.8)
    c.add("2026-06-22", 0, 0)
    assert c.factor == pytest.approx(9 / 11)
    c2 = PvCorrection.from_dict(c.as_dict())
    assert c2.factor == c.factor and c2.today == "2026-06-22"
    # clamp
    c3 = PvCorrection()
    c3.add("a", 100, 10)
    c3.add("b", 0, 0)
    assert c3.factor == 1.5


def _samples(days=28, wp_beta=0.2):
    now = datetime(2026, 12, 23, 0, 0, tzinfo=TZ)
    out = []
    for d in range(days):
        for h in range(24):
            ts = now - timedelta(days=days - d) + timedelta(hours=h)
            temp = -5 + (d % 7) * 2  # -5..7 degC
            base = 0.3 + (0.5 if 17 <= h <= 21 else 0) + (0.2 if ts.weekday() >= 5 else 0)
            kwh = base + wp_beta * max(0, 15 - temp)
            out.append(HourlySample(ts, kwh, temp))
    return now, out


def test_load_profile_plain():
    now, s = _samples(wp_beta=0)
    lp = LoadProfile()
    lp.fit(s, now)
    assert lp.predict_kw(datetime(2026, 12, 23, 18, tzinfo=TZ)) == pytest.approx(0.8)  # Wednesday
    assert lp.predict_kw(datetime(2026, 12, 26, 3, tzinfo=TZ)) == pytest.approx(0.5)  # Saturday


def test_load_profile_temperature():
    now, s = _samples(wp_beta=0.2)
    lp = LoadProfile()
    lp.fit(s, now, use_temp=True)
    assert lp.use_temp and lp.beta == pytest.approx(0.2, rel=1e-3)
    wed18 = datetime(2026, 12, 23, 18, tzinfo=TZ)
    assert lp.predict_kw(wed18, temp=-10) == pytest.approx(0.8 + 0.2 * 25, rel=1e-3)
    assert lp.predict_kw(wed18, temp=20) == pytest.approx(0.8, rel=1e-3)
    assert lp.info()["samples"] == 28 * 24


def test_load_profile_empty():
    lp = LoadProfile()
    lp.fit([], datetime.now(UTC))
    assert lp.predict_kw(datetime.now(TZ)) == 0.0


def test_build_load_samples():
    h1 = datetime(2026, 12, 22, 17, tzinfo=UTC)
    h2 = h1 + timedelta(hours=1)
    stats = {
        "z1i": {h1: 3.0, h2: 100.0}, "z1e": {h1: 0.0, h2: 0.0},
        "z2i": {h1: 2.0, h2: 0.0}, "z2e": {h1: 0.0, h2: 0.0},
        "z3i": {h1: 0.0, h2: 0.0}, "z3e": {h1: 0.5, h2: 0.0},
        "house": {h1: 3600.0}, "t": {h1: 2.0},
    }
    keys = {"z1_import": "z1i", "z1_export": "z1e", "z2_import": "z2i", "z2_export": "z2e",
            "z3_import": "z3i", "z3_export": "z3e", "house_power": "house", "temp": "t"}
    out = build_load_samples(stats, keys, TZ)
    assert [s.kwh for s in out["secondary"]] == [1.0]  # h2 implausible (100 kWh) dropped
    assert out["wp"][0].kwh == 2.5 and out["wp"][0].temp == 2.0
    assert out["main"][0].kwh == pytest.approx(0.1)  # 3.6 - 1.0 - 2.5
    assert out["secondary"][0].start.tzinfo == TZ


def test_hourly_changes():
    ts = datetime(2026, 12, 22, 17, tzinfo=UTC)
    rows = [{"start": ts.timestamp(), "change": 1.5}, {"start": ts.timestamp() + 3600, "change": None}]
    assert hourly_changes(rows) == {ts: 1.5}


def test_temperature_series():
    slots = slot_grid(datetime(2026, 12, 23, 10, 0, tzinfo=TZ), 3)
    fc = [{"datetime": "2026-12-23T10:00:00+01:00", "temperature": 1.0},
          {"datetime": "2026-12-23T11:00:00+01:00", "temperature": 3.0}]
    t = temperature_series(fc, slots, fallback=5.0)
    assert t[0] == 1.0 and t[3] == 1.0 and t[4] == 3.0 and t[8] == 3.0  # held 1 h
    assert t[11] == 3.0
    assert temperature_series([], slots, fallback=4.0) == [4.0] * 12
