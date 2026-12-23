"""Price unit helpers."""

from __future__ import annotations

# Price units -> factor to EUR/kWh
_PRICE_FACTORS = {
    "EUR/kWh": 1.0,
    "€/kWh": 1.0,
    "ct/kWh": 0.01,
    "EUR/MWh": 0.001,
    "€/MWh": 0.001,
}


def price_to_eur_kwh(value: float, unit: str | None) -> float:
    """Convert a price to EUR/kWh (unknown unit treated as EUR/kWh)."""
    return value * _PRICE_FACTORS.get((unit or "EUR/kWh").replace(" ", ""), 1.0)
