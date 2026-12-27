"""Human readable reasons for planned operating modes (German / English)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

TEXT = {
    "de": {
        "cover_all": "Akku versorgt das ganze Haus: gespeicherte Energie reicht ({value} ct/kWh Speicherwert < "
                     "{sec_value} ct/kWh Erlös bei {secondary})",
        "cover_main_wp": "{secondary} wird aus dem Netz versorgt: eine Akku-kWh ist {value} ct wert, bei {secondary} "
                         "bringt sie nur {sec_value} ct",
        "cover_main_wp_idle": "{main} + WP aus dem Akku statt nur {main}: Akku wird schneller genutzt "
                              "({hours_fast} h statt {hours_slow} h) und spart rund {idle_kwh} kWh Ruhestrom der Multis "
                              "({idle_on} W) bis zum Wechsel auf Nur Ladegerät",
        "cover_all_idle": "Akku versorgt das ganze Haus: schnellere Nutzung ({hours_fast} h statt {hours_slow} h) spart "
                          "rund {idle_kwh} kWh Ruhestrom der Multis ({idle_on} W)",
        "cover_main": "Nur {main} aus dem Akku: Speicherwert {value} ct/kWh liegt über dem Erlös für WP "
                      "({wp_value} ct) und {secondary} ({sec_value} ct)",
        "idle": "Akku halten: Energie wird später gebraucht ({value} ct/kWh, {when})",
        "idle_negative": "Akku halten, DC-PV wird abgeregelt: negativer Einspeisepreis ({sell} ct)",
        "standby": "Nur Ladegerät: keine sinnvolle Entladung bis {when} – spart {idle_saving} W Ruhestrom",
        "standby_empty": "Nur Ladegerät: Akku leer – spart {idle_saving} W Ruhestrom",
        "export": "Einspeisen: Verkaufspreis {sell} ct/kWh liegt über dem Speicherwert {value} ct/kWh",
        "export_negative_ahead": "Einspeisen: Platz schaffen für PV-Überschuss bei negativen Preisen ab {when}",
        "grid_charge": "Netzladen zu {buy} ct/kWh für Verkauf/Verbrauch ab {when} (Wert {value} ct/kWh)",
        "grid_charge_cheap": "Netzladen: Strom jetzt günstig ({buy} ct/kWh), später teurer (Wert {value} ct/kWh)",
        "empty_on": "Akku leer – Netz versorgt das Haus; Multis bleiben an (Umschalten lohnt sich nur kurz nicht)",
        "no_plan": "Kein Plan: {error}",
    },
    "en": {
        "cover_all": "Battery supplies the whole house: stored energy is plentiful ({value} ct/kWh < {sec_value} ct/kWh "
                     "from {secondary})",
        "cover_main_wp": "{secondary} supplied from grid: a battery kWh is worth {value} ct, {secondary} pays only "
                         "{sec_value} ct",
        "cover_main_wp_idle": "{main} + HP from battery instead of {main} only: battery is used faster "
                              "({hours_fast} h instead of {hours_slow} h), saving about {idle_kwh} kWh idle consumption "
                              "({idle_on} W) until charger-only mode",
        "cover_all_idle": "Battery supplies the whole house: faster use ({hours_fast} h instead of {hours_slow} h) saves "
                          "about {idle_kwh} kWh idle consumption ({idle_on} W)",
        "cover_main": "Only {main} from battery: storage value {value} ct/kWh exceeds heat pump ({wp_value} ct) and "
                      "{secondary} ({sec_value} ct)",
        "idle": "Hold battery: energy is needed later ({value} ct/kWh, {when})",
        "idle_negative": "Hold battery, DC PV curtailed: negative feed-in price ({sell} ct)",
        "standby": "Charger only: no useful discharge until {when} - saves {idle_saving} W idle power",
        "standby_empty": "Charger only: battery empty - saves {idle_saving} W idle power",
        "export": "Export: sell price {sell} ct/kWh exceeds storage value {value} ct/kWh",
        "export_negative_ahead": "Export: make room for PV surplus at negative prices from {when}",
        "grid_charge": "Grid charging at {buy} ct/kWh for use/sale from {when} (value {value} ct/kWh)",
        "grid_charge_cheap": "Grid charging: cheap now ({buy} ct/kWh), more expensive later (value {value} ct/kWh)",
        "empty_on": "Battery empty - grid supplies the house; multis stay on (switching not worth it briefly)",
        "no_plan": "No plan: {error}",
    },
}


def _ct(v: float) -> str:
    return f"{v * 100:.1f}".replace(".", ",")


def _when(t: datetime | None, now: datetime) -> str:
    if t is None:
        return "–"
    t = t.astimezone(now.tzinfo) if now.tzinfo else t
    day = "" if t.date() == now.date() else ("morgen " if (t.date() - now.date()).days == 1 else t.strftime("%d.%m. "))
    return f"{day}{t:%H:%M}"


def _idle_effect(plan_slots: Sequence[Any], inputs: Sequence[Any], index: int, params: Any, mode: str) -> dict | None:
    """Detect the 'use the battery faster to save idle consumption' case.

    Applies when the battery runs empty within the horizon and the plan then
    switches to charger only. Compares how long the remaining energy lasts
    with the chosen (larger) load and with the smaller alternative.
    """
    s = plan_slots[index]
    later = plan_slots[index:]
    standby_at = next((i for i, p in enumerate(later) if p.mode == "standby"), None)
    if standby_at is None or standby_at == 0:
        return None
    if any(p.mode in ("grid_charge", "export", "idle") for p in later[:standby_at]):
        return None
    inp = inputs[index]
    eta = params.eta_discharge
    idle = params.idle_on_w
    big = inp.load_main + inp.load_wp + (inp.load_secondary if mode == "cover_all" else 0.0)
    small = inp.load_main + (inp.load_wp if mode == "cover_all" else 0.0)
    pv = inp.pv_ac + inp.pv_dc
    big_dc = max(big - pv, 0.0) / eta + idle
    small_dc = max(small - pv, 0.0) / eta + idle
    e = s.e_start - params.battery_capacity_kwh * params.soc_min / 100
    if small_dc <= 0 or big_dc <= small_dc or e <= 0.2:
        return None
    h_fast = e * 1000 / big_dc
    h_slow = e * 1000 / small_dc
    saved = (h_slow - h_fast) * (idle - params.idle_standby_w) / 1000
    if saved < 0.05:
        return None
    return {
        "hours_fast": f"{h_fast:.1f}".replace(".", ","),
        "hours_slow": f"{h_slow:.1f}".replace(".", ","),
        "idle_kwh": f"{saved:.1f}".replace(".", ","),
        "idle_on": f"{idle:.0f}",
    }


def explain(
    plan_slots: Sequence[Any],
    inputs: Sequence[Any],
    index: int,
    tariff: Any,
    params: Any,
    names: dict[str, str],
    now: datetime,
    lang: str = "de",
) -> tuple[str, str]:
    """Return (reason_key, text) for the slot at index."""
    txt = TEXT.get(lang, TEXT["de"])
    s = plan_slots[index]
    inp = inputs[index]
    value = s.value_per_kwh
    t_price = tariff.price_buy
    sec_value = t_price * tariff.tenant_energy_factor
    share = tariff.tenant_wp_share
    wp_value = (1 - share) * t_price + share * sec_value
    fmt = {
        "value": _ct(value),
        "sec_value": _ct(sec_value),
        "wp_value": _ct(wp_value),
        "sell": _ct(inp.sell),
        "buy": _ct(inp.buy),
        "idle_saving": f"{params.idle_on_w - params.idle_standby_w:.0f}",
        "main": names.get("main", "main"),
        "secondary": names.get("secondary", "secondary"),
        "when": "–",
    }
    later = list(zip(plan_slots[index + 1 :], inputs[index + 1 :], strict=False))
    mode = s.mode
    key = mode
    empty = s.e_start <= params.battery_capacity_kwh * params.soc_min / 100 + 0.5 and s.e_end <= s.e_start + 0.01
    if mode.startswith("cover") and empty:
        return "empty_on", txt["empty_on"].format(**fmt)
    if mode in ("cover_main_wp", "cover_all"):
        idle = _idle_effect(plan_slots, inputs, index, params, mode)
        if idle is not None:
            fmt.update(idle)
            return f"{mode}_idle", txt[f"{mode}_idle"].format(**fmt)
    if mode == "grid_charge":
        nxt = next((p for p, _ in later if p.mode in ("export", "cover_all", "cover_main_wp", "cover_main")), None)
        if nxt is not None:
            fmt["when"] = _when(nxt.start, now)
        else:
            key = "grid_charge_cheap"
    elif mode == "export":
        neg = next((i for p, i in later if i.sell < 0 and i.pv_ac > 0), None)
        if neg is not None and inp.sell < value + 0.005:
            key = "export_negative_ahead"
            fmt["when"] = _when(neg.start, now)
    elif mode == "idle":
        if inp.sell < 0:
            key = "idle_negative"
        else:
            nxt = next((p for p, _ in later if p.mode in ("export", "cover_all", "cover_main_wp", "cover_main")), None)
            fmt["when"] = _when(nxt.start if nxt else None, now)
    elif mode == "standby":
        cap = params.battery_capacity_kwh
        if s.e_start <= cap * params.soc_min / 100 + 0.5:
            key = "standby_empty"
        else:
            nxt = next((p for p, _ in later if p.mode != "standby"), None)
            fmt["when"] = _when(nxt.start if nxt else None, now)
    return key, txt[key].format(**fmt)
