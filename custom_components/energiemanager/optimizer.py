"""Battery schedule optimizer - dynamic programming over the state of charge.

Pure Python (no HA imports). One decision per 15 minute slot; the decision
is an operating *mode* which mirrors what can later be commanded to the
Victron ESS (grid setpoint at Z1, inverter on / charger only):

    cover_all      ESS setpoint 0 at Z1: battery supplies main, WP, secondary
    cover_main_wp  setpoint = load secondary: battery supplies main + WP
    cover_main     setpoint = load secondary + WP: battery supplies main only
    idle           battery neither charges nor discharges (DC PV is inverted)
    standby        "charger only": no discharge, lower idle consumption
    export         discharge at maximum power, surplus is exported
    grid_charge    charge at maximum power (from PV surplus and grid)

In all modes except idle/export a PV surplus charges the battery.

Value function V[t][inverter_state](E) is computed backwards on an energy
grid with linear interpolation, so small flows are not lost by rounding.
The cost of a slot is the cash flow of the main unit:

    grid import * buy  -  export * sell  -  payments of the secondary unit
    + battery wear (per discharged kWh) + inverter switching

Sign conventions (W): p_ac > 0 = multis feed the AC bus (discharging),
z1 > 0 = grid import.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import math
from typing import Any

DT_H = 0.25
MODES = ("cover_all", "cover_main_wp", "cover_main", "idle", "standby", "export", "grid_charge")
TERMINAL_DISCOUNT = 0.95  # stored energy at horizon end is worth slightly less (uncertainty)
_EPS = 1e-6


@dataclass
class BatteryParams:
    """Battery / inverter parameters."""

    battery_capacity_kwh: float = 84.0
    soc_min: float = 0.0  # %
    soc_max: float = 100.0  # %
    charge_max_kw: float = 11.0  # AC side
    discharge_max_kw: float = 12.0  # AC side, continuous
    eta_charge: float = 0.95  # AC -> battery
    eta_discharge: float = 0.95  # battery -> AC
    eta_mppt: float = 0.98  # DC PV -> battery
    idle_on_w: float = 160.0  # inverter on (taken from battery)
    idle_standby_w: float = 80.0  # charger only (taken from AC)
    wear_eur_per_kwh: float = 0.0119  # per kWh discharged (DC)
    switch_cost_eur: float = 0.05  # per inverter on/off change
    grid_limit_kw: float = 30.0
    allow_grid_charge: bool = True
    soc_step_kwh: float = 0.5


@dataclass
class SlotInput:
    """Forecast for one slot (W, EUR/kWh)."""

    start: datetime
    buy: float
    sell: float
    pv_ac: float = 0.0
    pv_dc: float = 0.0
    load_main: float = 0.0
    load_wp: float = 0.0
    load_secondary: float = 0.0


@dataclass
class SlotPlan:
    """Planned operation of one slot."""

    start: datetime
    mode: str
    p_ac: float
    e_start: float
    e_end: float
    grid: float
    cost: float
    value_per_kwh: float = 0.0  # marginal value of stored energy after the slot (EUR/kWh)


@dataclass
class Plan:
    """Optimization result."""

    slots: list[SlotPlan] = field(default_factory=list)
    cost: float = 0.0  # incl. switching
    terminal_value: float = 0.0
    baseline_cost: float = 0.0
    baseline_terminal_value: float = 0.0
    e_need: float = 0.0
    v1: float = 0.0
    v2: float = 0.0

    @property
    def benefit(self) -> float:
        """Advantage over standard ESS (cover_all) incl. value of remaining energy."""
        return (self.baseline_cost - self.baseline_terminal_value) - (self.cost - self.terminal_value)


class _Model:
    """Physics and economics of one slot."""

    def __init__(self, p: BatteryParams, tariff: Any) -> None:
        self.p = p
        cap = p.battery_capacity_kwh
        self.e_min = cap * min(p.soc_min, p.soc_max) / 100
        self.e_max = cap * max(p.soc_min, p.soc_max) / 100
        self.p_ch = p.charge_max_kw * 1000
        self.p_dis = p.discharge_max_kw * 1000
        # tenant pricing (contract price, independent of a dynamic grid tariff)
        self.t_price = tariff.price_buy
        self.f = tariff.tenant_energy_factor
        self.share = tariff.tenant_wp_share

    # -- physics -----------------------------------------------------------

    def target(self, s: SlotInput, mode: str) -> float:
        """Requested AC power of the multis (before SOC limits)."""
        load = s.load_main + s.load_wp + s.load_secondary
        need_all = load - s.pv_ac
        if mode == "cover_all":
            p = need_all
        elif mode == "cover_main_wp":
            p = s.load_main + s.load_wp - s.pv_ac
        elif mode == "cover_main":
            p = s.load_main - s.pv_ac
        elif mode == "export":
            p = self.p_dis
        elif mode == "grid_charge":
            p = max(-self.p_ch, need_all - self.p.grid_limit_kw * 1000)
        elif mode == "idle":
            p = s.pv_dc * self.p.eta_mppt * self.p.eta_discharge
            if s.sell < 0:
                p = min(p, max(need_all, 0.0))
        else:  # standby: absorb AC surplus only
            p = min(need_all, 0.0)
        return min(max(p, -self.p_ch), self.p_dis)

    def dc_in(self, s: SlotInput, p_ac: float, idle_dc: float) -> float:
        """Net power into the battery (W, DC)."""
        conv = p_ac / self.p.eta_discharge if p_ac > 0 else p_ac * self.p.eta_charge
        return s.pv_dc * self.p.eta_mppt - conv - idle_dc

    def p_for_dc(self, s: SlotInput, d: float, idle_dc: float) -> float:
        """AC power that results in the DC net power d."""
        x = s.pv_dc * self.p.eta_mppt - idle_dc - d
        return x * self.p.eta_discharge if x > 0 else x / self.p.eta_charge

    def economics(self, s: SlotInput, p_ac: float, ac_extra: float) -> tuple[float, float]:
        """Cash flow (EUR) of the main unit for the slot and grid power z1."""
        ls, lw = s.load_secondary, s.load_wp
        z1 = s.load_main + lw + ls + ac_extra - s.pv_ac - p_ac
        z2 = z1 - ls
        sec_grid = min(ls, max(z1, 0.0))
        wp_grid = min(lw, max(z2, 0.0))
        receipts = self.t_price * (
            sec_grid + (ls - sec_grid) * self.f + self.share * (wp_grid + (lw - wp_grid) * self.f)
        )
        cash = max(z1, 0.0) * s.buy - max(-z1, 0.0) * s.sell - receipts
        return cash * DT_H / 1000, z1

    def raw(self, s: SlotInput, mode: str) -> tuple[float, float, float]:
        """Unconstrained (p_ac, dE kWh, cost EUR)."""
        standby = mode == "standby"
        idle_dc = 0.0 if standby else self.p.idle_on_w
        ac_extra = self.p.idle_standby_w if standby else 0.0
        p = self.target(s, mode)
        de = self.dc_in(s, p, idle_dc) * DT_H / 1000
        cost, _ = self.economics(s, p, ac_extra)
        return p, de, cost + max(-de, 0.0) * self.p.wear_eur_per_kwh

    def step(self, s: SlotInput, mode: str, e: float) -> tuple[float, float, float, float]:
        """Exact slot outcome incl. SOC limits: (cost, e_next, p_ac, z1)."""
        p_ = self.p
        standby = mode == "standby"
        idle_dc = 0.0 if standby else p_.idle_on_w
        ac_extra = p_.idle_standby_w if standby else 0.0
        p = self.target(s, mode)
        e_next = e + self.dc_in(s, p, idle_dc) * DT_H / 1000

        if e_next < self.e_min:
            # battery cannot deliver: multis output less (or charge to cover idle)
            p = self.p_for_dc(s, (self.e_min - e) * 1000 / DT_H, idle_dc)
            p = max(p, -self.p_ch)
            if standby:
                p = min(p, 0.0)
            e_next = max(e + self.dc_in(s, p, idle_dc) * DT_H / 1000, min(e, self.e_min))
        elif e_next > self.e_max:
            p_req = self.p_for_dc(s, (self.e_max - e) * 1000 / DT_H, idle_dc)
            if standby:
                p_new = min(p_req, 0.0)  # DC PV beyond is curtailed
            else:
                cap = p_req
                if s.sell < 0:  # do not export DC PV / battery at negative prices
                    need_all = s.load_main + s.load_wp + s.load_secondary - s.pv_ac
                    cap = min(cap, max(need_all, p))
                p_new = min(cap, self.p_dis)
            p = max(p, p_new)
            e_next = min(self.e_max, e + self.dc_in(s, p, idle_dc) * DT_H / 1000)

        cost, z1 = self.economics(s, p, ac_extra)
        cost += max(e - e_next, 0.0) * p_.wear_eur_per_kwh
        return cost, e_next, p, z1

    # -- terminal value ----------------------------------------------------

    def terminal_params(self, slots: list[SlotInput]) -> tuple[float, float, float]:
        """(v1, v2, e_need): value per kWh of the first e_need kWh and beyond."""
        p_ = self.p
        last = slots[-96:]
        deficit = sum(
            max(0.0, s.load_main + s.load_wp + s.load_secondary - s.pv_ac - s.pv_dc * p_.eta_mppt)
            for s in last
        )
        e_need = deficit * DT_H / 1000 / p_.eta_discharge
        mean_buy = sum(s.buy for s in slots) / len(slots)
        mean_sell = sum(s.sell for s in slots) / len(slots)
        # effective efficiency of later use incl. idle consumption of the
        # inverter at the typical deficit power
        n_def = sum(1 for s in last if s.load_main + s.load_wp + s.load_secondary > s.pv_ac)
        p_def = deficit / n_def if n_def else 0.0
        eff = p_.eta_discharge * (p_def / (p_def + p_.idle_on_w * p_.eta_discharge) if p_def > 0 else 0.0)
        v1 = TERMINAL_DISCOUNT * max(0.0, mean_buy * eff - p_.wear_eur_per_kwh)
        v2 = TERMINAL_DISCOUNT * max(0.0, mean_sell * p_.eta_discharge - p_.wear_eur_per_kwh)
        return v1, min(v1, v2), e_need


def _interp(values: list[float], x: float, e_min: float, step: float) -> float:
    pos = (x - e_min) / step
    if pos <= 0:
        return values[0]
    last = len(values) - 1
    if pos >= last:
        return values[last]
    j = int(pos)
    return values[j] + (values[j + 1] - values[j]) * (pos - j)


def optimize(
    slots: list[SlotInput],
    e0: float,
    params: BatteryParams,
    tariff: Any,
    inverter_on: bool = True,
) -> Plan:
    """Compute the cost optimal schedule for the given forecast."""
    if not slots:
        return Plan()
    m = _Model(params, tariff)
    modes = [x for x in MODES if params.allow_grid_charge or x != "grid_charge"]
    mode_inv = {x: 0 if x == "standby" else 1 for x in modes}
    sw_cost = params.switch_cost_eur

    span = m.e_max - m.e_min
    ne = max(2, int(math.ceil(span / max(params.soc_step_kwh, 0.05))) + 1)
    step = span / (ne - 1) if span > 0 else 1.0
    grid = [m.e_min + i * step for i in range(ne)]

    v1, v2, e_need = m.terminal_params(slots)

    def term(e: float) -> float:
        r = e - m.e_min
        return v1 * min(r, e_need) + v2 * max(r - e_need, 0.0)

    v_end = [-term(e) for e in grid]
    n = len(slots)
    values: list[tuple[list[float], list[float]]] = [([], [])] * (n + 1)
    values[n] = (v_end, v_end)

    for t in range(n - 1, -1, -1):
        s = slots[t]
        pre = [(x, mode_inv[x], *m.raw(s, x)) for x in modes]
        v_next = values[t + 1]
        v_off = [0.0] * ne
        v_on = [0.0] * ne
        for i, e in enumerate(grid):
            best_off = best_on = math.inf
            for mode, inv, _p, de, cost in pre:
                en = e + de
                if en < m.e_min - 1e-9 or en > m.e_max + 1e-9:
                    cost, en, _, _ = m.step(s, mode, e)
                v = cost + _interp(v_next[inv], en, m.e_min, step)
                if inv:
                    best_on = min(best_on, v)
                else:
                    best_off = min(best_off, v)
            # value depending on the inverter state *before* the slot
            v_off[i] = min(best_off, best_on + sw_cost)
            v_on[i] = min(best_on, best_off + sw_cost)
        values[t] = (v_off, v_on)

    def forward(policy_modes: list[str] | None) -> tuple[list[SlotPlan], float, float]:
        e = min(max(e0, m.e_min), m.e_max)
        inv = 1 if inverter_on else 0
        out: list[SlotPlan] = []
        total = 0.0
        for t, s in enumerate(slots):
            if policy_modes is None:
                best = None
                for mode in modes:
                    cost, en, p, z1 = m.step(s, mode, e)
                    sw = sw_cost if mode_inv[mode] != inv else 0.0
                    v = cost + sw + _interp(values[t + 1][mode_inv[mode]], en, m.e_min, step)
                    if best is None or v < best[0] - _EPS:
                        best = (v, mode, cost, en, p, z1, sw)
                _, mode, cost, en, p, z1, sw = best  # type: ignore[misc]
            else:
                mode = policy_modes[t]
                cost, en, p, z1 = m.step(s, mode, e)
                sw = sw_cost if mode_inv[mode] != inv else 0.0
            vn = values[t + 1][mode_inv[mode]]
            h = max(step, 0.5)
            lo, hi = max(en - h, m.e_min), min(en + h, m.e_max)
            shadow = (_interp(vn, lo, m.e_min, step) - _interp(vn, hi, m.e_min, step)) / (hi - lo) if hi > lo else 0.0
            out.append(SlotPlan(s.start, mode, round(p, 1), e, en, round(z1, 1), cost, round(shadow, 4)))
            total += cost + sw
            e, inv = en, mode_inv[mode]
        return out, total, term(e)

    plan_slots, cost, tv = forward(None)
    _, b_cost, b_tv = forward(["cover_all"] * n)
    return Plan(plan_slots, cost, tv, b_cost, b_tv, e_need, v1, v2)


def arbitrage_sell_threshold(buy: float, p: BatteryParams) -> float:
    """Sell price above which buying now and selling later pays off (EUR/kWh)."""
    return (buy + p.eta_charge * p.wear_eur_per_kwh) / (p.eta_charge * p.eta_discharge)
