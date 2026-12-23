"""Forecast building blocks (prices, PV, load) - pure Python, no HA imports.

All series use a common 15 minute slot grid. A slot is identified by its
start time (timezone aware). Power values are average W over the slot,
prices EUR/kWh.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
import math

SLOT = timedelta(minutes=15)
SLOTS_PER_HOUR = 4


def _parse(ts: str | datetime) -> datetime:
    return ts if isinstance(ts, datetime) else datetime.fromisoformat(ts)


def slot_floor(ts: datetime) -> datetime:
    """Start of the 15 minute slot containing ts (keeps tz)."""
    return ts.replace(minute=ts.minute - ts.minute % 15, second=0, microsecond=0)


def slot_grid(now: datetime, hours: float) -> list[datetime]:
    """Slots from the current slot for the given horizon."""
    start = slot_floor(now)
    return [start + i * SLOT for i in range(int(hours * SLOTS_PER_HOUR))]


# Prices ----------------------------------------------------------------------


def parse_price_data(entries: Iterable[Mapping], key: str = "price_per_kwh", factor: float = 1.0) -> dict[datetime, float]:
    """Parse EPEX Spot 'data' attribute into slot -> price (EUR/kWh).

    Entries longer than 15 minutes (hourly resolution) are split into slots.
    """
    out: dict[datetime, float] = {}
    for e in entries or []:
        try:
            start = _parse(e["start_time"])
            end = _parse(e["end_time"])
            price = float(e[key]) * factor
        except (KeyError, TypeError, ValueError):
            continue
        t = slot_floor(start)
        while t < end:
            out[t] = price
            t += SLOT
    return out


# PV --------------------------------------------------------------------------


def parse_pv_attributes(attrs: Mapping | None) -> dict[datetime, float]:
    """Parse open-meteo-solar-forecast attributes into slot -> W.

    Preference: wh_period_15m (Wh per quarter, key = start), then watts
    (instantaneous W, linearly interpolated at the slot centre), then
    wh_period (hourly, key = hour start, Wh == average W).
    """
    if not attrs:
        return {}
    if q := attrs.get("wh_period_15m"):
        return {slot_floor(_parse(k)): float(v) * SLOTS_PER_HOUR for k, v in q.items()}
    if w := attrs.get("watts"):
        pts = sorted((_parse(k), float(v)) for k, v in w.items())
        out: dict[datetime, float] = {}
        if not pts:
            return out
        t = slot_floor(pts[0][0])
        end = pts[-1][0]
        i = 0
        while t <= end:
            mid = t + SLOT / 2
            while i + 1 < len(pts) and pts[i + 1][0] <= mid:
                i += 1
            if i + 1 < len(pts):
                (t0, v0), (t1, v1) = pts[i], pts[i + 1]
                frac = (mid - t0) / (t1 - t0) if t1 > t0 else 0
                out[t] = max(v0 + (v1 - v0) * min(max(frac, 0), 1), 0.0)
            else:
                out[t] = pts[i][1]
            t += SLOT
        return out
    if h := attrs.get("wh_period"):
        out = {}
        for k, v in h.items():
            start = _parse(k)
            for i in range(SLOTS_PER_HOUR):
                out[start + i * SLOT] = float(v)
        return out
    return {}


@dataclass
class PvCorrection:
    """Learn a correction factor actual/forecast from daily energy sums."""

    days: int = 14
    min_factor: float = 0.5
    max_factor: float = 1.5
    min_day_kwh: float = 0.5
    history: list[tuple[str, float, float]] = field(default_factory=list)  # (date, actual, forecast)
    today: str | None = None
    actual: float = 0.0
    forecast: float = 0.0

    def add(self, day: str, actual_kwh: float, forecast_kwh: float) -> None:
        """Add energy of an elapsed slot; rolls over on day change."""
        if self.today != day:
            self._close_day()
            self.today = day
        self.actual += max(actual_kwh, 0.0)
        self.forecast += max(forecast_kwh, 0.0)

    def _close_day(self) -> None:
        if self.today is not None and self.forecast >= self.min_day_kwh:
            self.history.append((self.today, self.actual, self.forecast))
            self.history = self.history[-self.days :]
        self.actual = self.forecast = 0.0

    @property
    def factor(self) -> float:
        """Correction factor (1.0 without history)."""
        fc = sum(h[2] for h in self.history)
        if fc < self.min_day_kwh:
            return 1.0
        return min(max(sum(h[1] for h in self.history) / fc, self.min_factor), self.max_factor)

    def as_dict(self) -> dict:
        """Serialize."""
        return {"history": self.history, "today": self.today, "actual": self.actual, "forecast": self.forecast}

    @classmethod
    def from_dict(cls, data: Mapping | None) -> PvCorrection:
        """Deserialize."""
        obj = cls()
        if data:
            obj.history = [tuple(h) for h in data.get("history", [])]  # type: ignore[misc]
            obj.today = data.get("today")
            obj.actual = float(data.get("actual", 0.0))
            obj.forecast = float(data.get("forecast", 0.0))
        return obj


# Load ------------------------------------------------------------------------


def day_type(ts_local: datetime) -> int:
    """0 = Monday-Friday, 1 = Saturday/Sunday."""
    return 1 if ts_local.weekday() >= 5 else 0


@dataclass
class HourlySample:
    """One hour of history (local time of hour start)."""

    start: datetime
    kwh: float
    temp: float | None = None


@dataclass
class LoadProfile:
    """Average load per day type and hour (kWh per hour == avg kW).

    Recent days weigh more (exponential decay with ``half_life_days``).
    For the heat pump an additional temperature term is fitted:
        kwh(h) = alpha[type][hour] + beta * max(0, t_base - T)
    using a within-group (fixed effects) least squares estimate of beta.
    """

    t_base: float = 15.0
    half_life_days: float = 14.0
    alpha: dict[tuple[int, int], float] = field(default_factory=dict)
    beta: float = 0.0
    mean: float = 0.0
    samples: int = 0
    temp_samples: int = 0
    beta_raw: float | None = None
    use_temp: bool = False

    def fit(
        self,
        samples: list[HourlySample],
        now: datetime,
        use_temp: bool = False,
        exclude_since: datetime | None = None,
    ) -> None:
        """Fit the profile.

        ``exclude_since``: ignore samples from this time on (e.g. heat pump
        temporarily in an economy mode that is not representative).
        """
        if exclude_since is not None:
            samples = [s for s in samples if s.start < exclude_since]
        self.samples = len(samples)
        self.temp_samples = sum(1 for s in samples if s.temp is not None)
        self.use_temp = False
        self.beta = 0.0
        self.beta_raw = None
        if not samples:
            self.alpha = {}
            self.mean = 0.0
            return
        groups: dict[tuple[int, int], list[tuple[float, float, float | None]]] = {}
        for s in samples:
            age_days = max((now - s.start).total_seconds() / 86400, 0)
            w = 0.5 ** (age_days / self.half_life_days)
            groups.setdefault((day_type(s.start), s.start.hour), []).append((w, s.kwh, s.temp))
        total_w = sum(w for g in groups.values() for w, _, _ in g)
        self.mean = sum(w * k for g in groups.values() for w, k, _ in g) / total_w

        if use_temp:
            # within-group regression on heating degree
            num = den = 0.0
            for g in groups.values():
                pts = [(w, k, max(0.0, self.t_base - t)) for w, k, t in g if t is not None]
                sw = sum(p[0] for p in pts)
                if sw <= 0 or len(pts) < 3:
                    continue
                mk = sum(w * k for w, k, _ in pts) / sw
                mh = sum(w * h for w, _, h in pts) / sw
                num += sum(w * (k - mk) * (h - mh) for w, k, h in pts)
                den += sum(w * (h - mh) ** 2 for w, _, h in pts)
            if den > 1e-6:
                self.beta_raw = num / den
                self.beta = max(self.beta_raw, 0.0)
                self.use_temp = True

        self.alpha = {}
        for key, g in groups.items():
            sw = sum(w for w, _, _ in g)
            if self.use_temp:
                vals = [(w, k - self.beta * max(0.0, self.t_base - t)) for w, k, t in g if t is not None]
                sw = sum(w for w, _ in vals)
                self.alpha[key] = sum(w * v for w, v in vals) / sw if sw > 0 else self.mean
            else:
                self.alpha[key] = sum(w * k for w, k, _ in g) / sw

    def predict_kw(self, ts_local: datetime, temp: float | None = None) -> float:
        """Predicted average load (kW) for the hour containing ts_local."""
        base = self.alpha.get((day_type(ts_local), ts_local.hour))
        if base is None:
            base = self.alpha.get((1 - day_type(ts_local), ts_local.hour), self.mean)
        if self.use_temp and temp is not None:
            base += self.beta * max(0.0, self.t_base - temp)
        return max(base, 0.0)

    def info(self) -> dict:
        """Model info for attributes."""
        return {
            "samples": self.samples,
            "mean_kw": round(self.mean, 3),
            "beta_kw_per_k": round(self.beta, 4) if self.use_temp else None,
            "temp_samples": self.temp_samples,
            "beta_raw": round(self.beta_raw, 4) if self.beta_raw is not None else None,
        }


def hourly_changes(rows: list[Mapping], key: str = "change") -> dict[datetime, float]:
    """Recorder statistic rows -> {hour start (UTC aware): value}."""
    out: dict[datetime, float] = {}
    for r in rows or []:
        v = r.get(key)
        if v is None:
            continue
        start = r.get("start")
        if isinstance(start, (int, float)):
            start = datetime.fromtimestamp(start, UTC)
        elif isinstance(start, str):
            start = datetime.fromisoformat(start)
        if start is None:
            continue
        out[start] = float(v)
    return out


def build_load_samples(
    stats: Mapping[str, Mapping[datetime, float]],
    keys: Mapping[str, str | None],
    tz: tzinfo,
    max_kwh: float = 30.0,
) -> dict[str, list[HourlySample]]:
    """Derive hourly consumption of secondary, WP and main from meter statistics.

    ``keys`` maps roles (z1_import, z1_export, ..., house_power, temp) to
    statistic ids; ``stats`` maps statistic id -> {hour: value} where energy
    values are hourly changes (kWh) and house_power/temp are hourly means.
    Implausible hours (meter change etc.) are dropped.
    """

    def series(role: str) -> Mapping[datetime, float] | None:
        sid = keys.get(role)
        return stats.get(sid) if sid else None

    roles = ("z1_import", "z1_export", "z2_import", "z2_export", "z3_import", "z3_export")
    ser = {r: series(r) for r in roles}
    out: dict[str, list[HourlySample]] = {"secondary": [], "wp": [], "main": []}
    if any(s is None for s in ser.values()):
        return out
    house = series("house_power")
    temp = series("temp")
    hours = set.intersection(*(set(s.keys()) for s in ser.values()))  # type: ignore[union-attr]
    for h in sorted(hours):
        net = {i: ser[f"z{i}_import"][h] - ser[f"z{i}_export"][h] for i in (1, 2, 3)}  # type: ignore[index]
        secondary = net[1] - net[2]
        wp = net[2] - net[3]
        t = temp.get(h) if temp else None
        local = h.astimezone(tz)
        values = {"secondary": secondary, "wp": wp}
        if house is not None and h in house:
            values["main"] = house[h] / 1000 - secondary - wp
        for name, v in values.items():
            if -0.2 <= v <= max_kwh:
                out[name].append(HourlySample(local, max(v, 0.0), t))
    return out


def temperature_series(
    forecast: Iterable[Mapping] | None, slots: list[datetime], fallback: float | None
) -> list[float | None]:
    """Hourly weather forecast -> temperature per slot (hold last value)."""
    pts = []
    for f in forecast or []:
        try:
            pts.append((_parse(f["datetime"]), float(f["temperature"])))
        except (KeyError, TypeError, ValueError):
            continue
    pts.sort()
    out: list[float | None] = []
    i = 0
    for s in slots:
        while i + 1 < len(pts) and pts[i + 1][0] <= s:
            i += 1
        if pts and pts[i][0] <= s + timedelta(hours=1):
            out.append(pts[i][1])
        else:
            out.append(fallback)
    return out


def finite(v: float | None) -> bool:
    """True for real numbers."""
    return v is not None and math.isfinite(v)
