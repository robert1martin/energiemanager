"""Pure calculation logic for the Energiemanager integration.

No Home Assistant imports here so the logic can be unit tested standalone.

Sign convention (all powers in W):
    p1, p2, p3  > 0  -> flow from grid side towards the right (import direction)
                < 0  -> flow from PV/battery side towards the grid
    p_pv_ac, p_pv_dc >= 0 -> generation
    p_bat       > 0  -> battery charging, < 0 -> discharging (Victron convention)

Topology (cascade):
    Grid -Z1- [secondary] -Z2- [WP] -Z3- [main, AC-PV, Victron(MPPT, battery)]
"""

from __future__ import annotations

from dataclasses import dataclass, fields

# Unit conversion -----------------------------------------------------------

_POWER_FACTORS = {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0}
_ENERGY_FACTORS = {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0}


def power_to_w(value: float, unit: str | None) -> float:
    """Convert a power value to W (unknown/missing unit is treated as W)."""
    return value * _POWER_FACTORS.get(unit or "W", 1.0)


def energy_to_kwh(value: float, unit: str | None) -> float:
    """Convert an energy value to kWh (unknown/missing unit is treated as kWh)."""
    return value * _ENERGY_FACTORS.get(unit or "kWh", 1.0)


# Power flows ---------------------------------------------------------------


@dataclass(slots=True)
class Flows:
    """Instantaneous power flows in W (all values >= 0 except residual)."""

    load_secondary: float
    load_wp: float
    load_main: float | None
    secondary_grid: float
    secondary_own: float
    wp_grid: float
    wp_own: float
    main_grid: float | None
    main_own: float | None
    grid_to_battery: float | None
    grid_import: float
    grid_export: float
    pv_ac: float
    pv_dc: float
    pv_total: float
    z1: float
    z2: float
    z3: float
    battery: float | None
    multi_ac: float | None
    battery_charge: float | None
    battery_discharge: float | None
    inverter_losses: float | None

    def as_dict(self) -> dict[str, float | None]:
        """Return flows as dict."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _split(load: float, grid_available: float) -> tuple[float, float]:
    """Split a load into (grid, own) given grid power arriving from the left."""
    grid = min(load, max(grid_available, 0.0))
    return grid, load - grid


def compute_flows(
    p1: float,
    p2: float,
    p3: float,
    p_pv_ac: float = 0.0,
    p_pv_dc: float = 0.0,
    p_bat: float | None = None,
    p_acin: float | None = None,
    p_house: float | None = None,
) -> Flows:
    """Compute loads and their origin (grid/own) for the cascade.

    Grid energy can only arrive from the left, own energy only from the right.
    Hence for a load between two meters the grid share is limited by the power
    still flowing to the right at the downstream meter.

    Main unit load:
    * exact, if the AC-in power of the MultiPlus units is known
      (``p_acin`` > 0 = Multis draw power from the AC bus):
          L_Wir = P3 + PV_AC - P_ACin
    * from the total AC consumption of the house (Victron "AC consumption"
      when the ESS grid meter is Z1): ``p_house`` = secondary + WP + main
          L_Wir = P_house - (P1 - P3)
    * approximation via the Victron DC balance (requires ``p_bat``):
          L_Wir = P3 + PV_AC + PV_DC - P_bat
      Here inverter losses and idle consumption are attributed to the main unit.

    Inverter losses (incl. idle consumption) are available if ``p_bat`` and
    one of ``p_acin``/``p_house`` are known:
        DC balance (P3 + PV_AC + PV_DC - P_bat) - L_Wir
    """
    p_pv_ac = max(p_pv_ac, 0.0)
    p_pv_dc = max(p_pv_dc, 0.0)

    load_secondary = max(p1 - p2, 0.0)
    load_wp = max(p2 - p3, 0.0)
    secondary_grid, secondary_own = _split(load_secondary, p1)
    wp_grid, wp_own = _split(load_wp, p2)

    load_main: float | None
    if p_acin is not None:
        load_main = max(p3 + p_pv_ac - p_acin, 0.0)
    elif p_house is not None:
        load_main = max(p_house - (p1 - p3), 0.0)
    elif p_bat is not None:
        load_main = max(p3 + p_pv_ac + p_pv_dc - p_bat, 0.0)
    else:
        load_main = None

    main_grid = main_own = grid_to_battery = None
    if load_main is not None:
        main_grid, main_own = _split(load_main, p3)
        grid_to_battery = max(p3, 0.0) - main_grid

    # AC power of the MultiPlus units (+ = Multis draw from AC bus, - = feed)
    multi_ac: float | None = None
    if p_acin is not None:
        multi_ac = p_acin
    elif load_main is not None:
        multi_ac = p3 + p_pv_ac - load_main

    battery_charge = battery_discharge = inverter_losses = None
    if p_bat is not None:
        battery_charge = max(p_bat, 0.0)
        battery_discharge = max(-p_bat, 0.0)
        if load_main is not None and (p_acin is not None or p_house is not None):
            inverter_losses = max(p3 + p_pv_ac + p_pv_dc - p_bat - load_main, 0.0)

    return Flows(
        load_secondary=load_secondary,
        load_wp=load_wp,
        load_main=load_main,
        secondary_grid=secondary_grid,
        secondary_own=secondary_own,
        wp_grid=wp_grid,
        wp_own=wp_own,
        main_grid=main_grid,
        main_own=main_own,
        grid_to_battery=grid_to_battery,
        grid_import=max(p1, 0.0),
        grid_export=max(-p1, 0.0),
        pv_ac=p_pv_ac,
        pv_dc=p_pv_dc,
        pv_total=p_pv_ac + p_pv_dc,
        z1=p1,
        z2=p2,
        z3=p3,
        battery=p_bat,
        multi_ac=multi_ac,
        battery_charge=battery_charge,
        battery_discharge=battery_discharge,
        inverter_losses=inverter_losses,
    )


# Meter based (exact) consumption -------------------------------------------


def meter_consumption(
    up_import: float, up_export: float, down_import: float, down_export: float
) -> float:
    """Cumulative consumption (kWh) of a load between two bidirectional meters."""
    return (up_import - up_export) - (down_import - down_export)


class MeterDeltaCounter:
    """Accumulate consumption of a load between two bidirectional meters.

    Works on register deltas, so meter offsets do not matter. Deltas where a
    register decreased (meter reset/replacement) or jumped implausibly are
    skipped; the reference is re-based in that case.
    """

    def __init__(self, max_step_kwh: float = 50.0) -> None:
        """Initialize."""
        self.max_step_kwh = max_step_kwh
        self.total = 0.0
        self.initialized = False
        self._last: tuple[float, float, float, float] | None = None

    def restore(self, value_kwh: float) -> None:
        """Restore total after restart."""
        self.total = value_kwh + (self.total if self.initialized else 0.0)
        self.initialized = True

    def update(self, up_imp: float, up_exp: float, down_imp: float, down_exp: float) -> None:
        """Process new register values."""
        cur = (up_imp, up_exp, down_imp, down_exp)
        if self._last is not None:
            deltas = [c - l for c, l in zip(cur, self._last, strict=True)]
            if all(0 <= d <= self.max_step_kwh for d in deltas):
                self.total += meter_consumption(*deltas)
        self._last = cur
        self.initialized = True


# Energy integration --------------------------------------------------------


class EnergyIntegrator:
    """Left Riemann integration of power flows into energy counters (kWh).

    The power value is held until the next update. If the gap between two
    updates exceeds ``max_gap_s`` the interval is discarded (stale data).
    """

    def __init__(self, max_gap_s: float = 120.0) -> None:
        """Initialize."""
        self.max_gap_s = max_gap_s
        self.totals: dict[str, float] = {}
        self._last_ts: float | None = None
        self._last_values: dict[str, float] = {}

    def restore(self, key: str, value_kwh: float) -> None:
        """Restore a counter after restart (adds energy counted meanwhile)."""
        self.totals[key] = value_kwh + self.totals.get(key, 0.0)

    def reset_reference(self) -> None:
        """Forget the last sample (e.g. inputs became unavailable)."""
        self._last_ts = None
        self._last_values = {}

    def update(self, ts: float, values: dict[str, float | None]) -> None:
        """Add the energy since the last sample and store the new sample."""
        if self._last_ts is not None:
            dt = ts - self._last_ts
            if 0 < dt <= self.max_gap_s:
                for key, power in self._last_values.items():
                    self.totals[key] = self.totals.get(key, 0.0) + power * dt / 3_600_000
        if ts >= (self._last_ts or 0):
            self._last_ts = ts
            self._last_values = {k: v for k, v in values.items() if v is not None}
            for key in self._last_values:
                self.totals.setdefault(key, 0.0)


# Billing ---------------------------------------------------------------------

SECONDS_PER_MONTH = 365.25 * 86400 / 12


@dataclass(slots=True)
class Tariff:
    """Tariff and allocation parameters (all prices in EUR, shares 0..1)."""

    price_buy: float = 0.2566  # EUR/kWh grid import (fixed tariff)
    base_fee_month: float = 14.02  # EUR/month grid connection base fee
    tenant_energy_factor: float = 0.75  # tenant price for own power = factor * price_buy
    tenant_base_fee_share: float = 0.5  # tenant share of the base fee
    ww_share: float = 0.40  # share of hot water in heat pump consumption
    tenant_ww_share: float = 1 / 3  # tenant share of hot water
    tenant_heat_share: float = 72 / 209  # tenant share of heated living area
    feedin_fee_pct: float = 0.03  # direct marketing fee, share of the spot price
    feedin_fixed_month: float = 8.93  # EUR/month fixed direct marketing fee
    marketing_month: float = 5.0  # EUR/month variable marketing costs (estimate)
    marketing_per_kwh: float = 0.0  # EUR/kWh volume based marketing costs (optional)
    dynamic_buy: bool = False  # dynamic grid tariff instead of fixed price
    dyn_fees_per_kwh: float = 0.17  # EUR/kWh net: grid fees, levies, electricity tax
    vat: float = 0.19
    wp_pause_backdate_days: float = 3  # learning pause: also exclude the last N days

    @property
    def tenant_wp_share(self) -> float:
        """Tenant share of the heat pump consumption."""
        return self.ww_share * self.tenant_ww_share + (1 - self.ww_share) * self.tenant_heat_share

    def buy_price(self, spot: float | None) -> float | None:
        """Grid import price (EUR/kWh) for a slot.

        Fixed tariff, or dynamic: (spot + fees) * (1 + VAT).
        """
        if not self.dynamic_buy:
            return self.price_buy
        if spot is None:
            return None
        return (spot + self.dyn_fees_per_kwh) * (1 + self.vat)

    def spot_for_sell(self, sell: float) -> float:
        """Spot price needed for a given net feed-in price (inverse of sell_price)."""
        sell_plus = sell + self.marketing_per_kwh
        return sell_plus / (1 - self.feedin_fee_pct) if sell_plus > 0 else sell_plus

    def sell_price(self, spot: float) -> float:
        """Feed-in price after fees (EUR/kWh).

        The percentage fee applies to positive remuneration only (contract:
        "3 % der Stromverguetung"); volume based marketing costs always apply.
        """
        return spot - self.feedin_fee_pct * max(spot, 0.0) - self.marketing_per_kwh


COST_KEYS = (
    "secondary_energy",
    "secondary_base_fee",
    "wp_total",
    "wp_secondary",
    "wp_main",
    "secondary_total",
    "grid_cost",
    "feedin_revenue",
    "feedin_fees",
    "net_cost_main",
)


def cost_increments(
    energy: dict[str, float],
    dt_s: float,
    tariff: Tariff,
    spot: float | None,
) -> dict[str, float]:
    """Cost increments (EUR) for energy deltas (kWh) and elapsed time.

    ``energy`` keys used: secondary_grid, secondary_own, wp_grid, wp_own,
    grid_import, grid_export. Missing keys count as 0.
    If ``spot`` is None the feed-in revenue cannot be determined and is
    omitted (key absent).
    """
    e = {k: energy.get(k, 0.0) for k in ("secondary_grid", "secondary_own", "wp_grid", "wp_own", "grid_import", "grid_export")}
    t = tariff.price_buy
    f = tariff.tenant_energy_factor
    s = tariff.tenant_wp_share
    months = max(dt_s, 0.0) / SECONDS_PER_MONTH

    inc: dict[str, float] = {}
    inc["secondary_energy"] = e["secondary_grid"] * t + e["secondary_own"] * f * t
    inc["secondary_base_fee"] = tariff.base_fee_month * tariff.tenant_base_fee_share * months
    inc["wp_total"] = e["wp_grid"] * t + e["wp_own"] * f * t
    inc["wp_secondary"] = s * inc["wp_total"]
    inc["wp_main"] = inc["wp_total"] - inc["wp_secondary"]
    inc["secondary_total"] = inc["secondary_energy"] + inc["wp_secondary"] + inc["secondary_base_fee"]
    inc["grid_cost"] = e["grid_import"] * t + tariff.base_fee_month * months
    inc["feedin_fees"] = (tariff.feedin_fixed_month + tariff.marketing_month) * months
    revenue = 0.0
    if spot is not None:
        revenue = e["grid_export"] * tariff.sell_price(spot)
        inc["feedin_revenue"] = revenue
    inc["net_cost_main"] = inc["grid_cost"] + inc["feedin_fees"] - inc["secondary_total"] - revenue
    return inc


# Idle consumption of the inverters -----------------------------------------


class IdleEstimator:
    """Learn the idle consumption of the MultiPlus units from measured losses.

    Inputs per sample (W): multi_ac (+ = multis draw from AC, - = feed AC),
    losses (DC balance minus AC load, incl. idle), p_bat (+ = charging) and
    pv_dc. Samples are averaged over windows of ``window_s``.

    * inverter on: windows with the multis feeding AC (discharging). A
      linear model ``losses = idle_on + k * |multi_ac|`` is fitted with
      exponential forgetting; the intercept is the idle consumption.
      With too little spread of the output power, the slope is taken from
      the assumed efficiency and only the offset is learned.
    * charger only: windows without battery and DC PV activity and a small
      AC draw - the AC draw is the idle consumption.
    """

    def __init__(
        self,
        window_s: float = 300.0,
        half_life_days: float = 7.0,
        min_windows_on: int = 12,
        min_windows_standby: int = 6,
        eta_default: float = 0.95,
    ) -> None:
        """Initialize."""
        self.window_s = window_s
        self.half_life_s = half_life_days * 86400
        self.min_on = min_windows_on
        self.min_sb = min_windows_standby
        self.eta_default = eta_default
        # weighted sums for the regression (on) and the mean (standby)
        self.on = {"w": 0.0, "x": 0.0, "y": 0.0, "xx": 0.0, "xy": 0.0, "n": 0}
        self.sb = {"w": 0.0, "y": 0.0, "n": 0}
        self.last_learn_ts: float | None = None
        self._win_start: float | None = None
        self._win_last: float | None = None
        self._acc: dict[str, float] = {}
        self._acc_t = 0.0
        self._max_dc = 0.0
        self._max_bat = 0.0

    # -- sampling ----------------------------------------------------------

    def add(self, ts: float, multi_ac: float, losses: float, p_bat: float, pv_dc: float) -> bool:
        """Add a sample; returns True when a window was learned."""
        learned = False
        if self._win_start is None:
            self._reset(ts)
        elif ts - self._win_start >= self.window_s:
            learned = self._close(ts)
            self._reset(ts)
        if self._win_last is not None:
            dt = ts - self._win_last
            if 0 < dt <= 60:
                for k, v in (("ac", multi_ac), ("loss", losses), ("bat", p_bat), ("dc", pv_dc)):
                    self._acc[k] = self._acc.get(k, 0.0) + v * dt
                self._acc_t += dt
            elif dt > 60:  # data gap - discard window
                self._reset(ts)
        self._max_dc = max(self._max_dc, pv_dc)
        self._max_bat = max(self._max_bat, abs(p_bat))
        self._win_last = ts
        return learned

    def _reset(self, ts: float) -> None:
        self._win_start = ts
        self._win_last = ts
        self._acc = {}
        self._acc_t = 0.0
        self._max_dc = 0.0
        self._max_bat = 0.0

    def _decay(self, ts: float) -> None:
        if self.last_learn_ts is not None and ts > self.last_learn_ts:
            f = 0.5 ** ((ts - self.last_learn_ts) / self.half_life_s)
            for d in (self.on, self.sb):
                for k in d:
                    if k != "n":
                        d[k] *= f
        self.last_learn_ts = ts

    def _close(self, ts: float) -> bool:
        if self._acc_t < 0.8 * self.window_s:
            return False
        m = {k: v / self._acc_t for k, v in self._acc.items()}
        ac, loss, bat, dc = m["ac"], m["loss"], m["bat"], m["dc"]
        if ac <= -50 and ac >= -6000 and 0 <= loss <= 1500:
            # inverting: output power x, losses y
            self._decay(ts)
            x = -ac
            o = self.on
            o["w"] += 1
            o["x"] += x
            o["y"] += loss
            o["xx"] += x * x
            o["xy"] += x * loss
            o["n"] += 1
            return True
        if 10 <= ac <= 400 and self._max_dc < 10 and self._max_bat < 40 and abs(bat) < 25:
            self._decay(ts)
            s = self.sb
            s["w"] += 1
            s["y"] += ac
            s["n"] += 1
            return True
        return False

    # -- results -----------------------------------------------------------

    @property
    def idle_on(self) -> float | None:
        """Learned idle consumption with inverter on (W) or None."""
        o = self.on
        if o["n"] < self.min_on or o["w"] <= 0:
            return None
        w = o["w"]
        mx, my = o["x"] / w, o["y"] / w
        var = o["xx"] / w - mx * mx
        if var > 300.0**2:
            k = (o["xy"] / w - mx * my) / var
            if 0.0 <= k <= 0.25:
                return min(max(my - k * mx, 0.0), 500.0)
        k = 1 / self.eta_default - 1
        return min(max(my - k * mx, 0.0), 500.0)

    @property
    def eta_discharge(self) -> float | None:
        """Estimated discharge efficiency from the slope (info only)."""
        o = self.on
        if o["n"] < self.min_on or o["w"] <= 0:
            return None
        w = o["w"]
        mx, my = o["x"] / w, o["y"] / w
        var = o["xx"] / w - mx * mx
        if var <= 300.0**2:
            return None
        k = (o["xy"] / w - mx * my) / var
        return 1 / (1 + k) if 0.0 <= k <= 0.25 else None

    @property
    def idle_standby(self) -> float | None:
        """Learned idle consumption in charger-only mode (W) or None."""
        s = self.sb
        if s["n"] < self.min_sb or s["w"] <= 0:
            return None
        return s["y"] / s["w"]

    def as_dict(self) -> dict:
        """Serialize."""
        return {"on": self.on, "sb": self.sb, "last": self.last_learn_ts}

    def restore(self, data: dict | None) -> None:
        """Deserialize."""
        if not data:
            return
        self.on.update({k: data.get("on", {}).get(k, v) for k, v in self.on.items()})
        self.sb.update({k: data.get("sb", {}).get(k, v) for k, v in self.sb.items()})
        self.last_learn_ts = data.get("last")
