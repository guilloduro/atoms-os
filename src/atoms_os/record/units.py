"""Exact unit conversion over a small SI table, standard library only.

Every factor below is a definition (SI prefixes, 1 min = 60 s, 1 Wh = 3600 J, 1 bar = 100 000 Pa, 1 L = 1 dm3,
1 km/h = 1000/3600 m/s), so conversions are exact: arithmetic is done with fractions and turned into a float only at
the end. Converting between units of different kinds (a mass into a length) is refused, never guessed.

Temperatures in degC are affine, not a scale factor, so they are deliberately not here; differences use K.
If the table needs to grow much beyond this, a full units library can sit behind the same ``convert()`` function.
"""
from __future__ import annotations

from fractions import Fraction as F
from typing import Dict, Tuple

# unit -> (kind, factor to the kind's SI unit)
UNITS: Dict[str, Tuple[str, F]] = {
    "kg": ("mass", F(1)), "g": ("mass", F(1, 1000)), "mg": ("mass", F(1, 10**6)), "t": ("mass", F(1000)),
    "m": ("length", F(1)), "mm": ("length", F(1, 1000)), "cm": ("length", F(1, 100)), "km": ("length", F(1000)),
    "m2": ("area", F(1)), "cm2": ("area", F(1, 10**4)), "mm2": ("area", F(1, 10**6)), "km2": ("area", F(10**6)),
    "m3": ("volume", F(1)), "L": ("volume", F(1, 1000)), "mL": ("volume", F(1, 10**6)),
    "s": ("time", F(1)), "min": ("time", F(60)), "h": ("time", F(3600)), "d": ("time", F(86400)),
    "wk": ("time", F(7 * 86400)),
    "m/s": ("speed", F(1)), "km/h": ("speed", F(1000, 3600)),
    "N": ("force", F(1)), "kN": ("force", F(1000)),
    "Hz": ("frequency", F(1)), "kHz": ("frequency", F(1000)),
    "W": ("power", F(1)), "mW": ("power", F(1, 1000)), "kW": ("power", F(1000)), "MW": ("power", F(10**6)),
    "J": ("energy", F(1)), "kJ": ("energy", F(1000)), "MJ": ("energy", F(10**6)),
    "Wh": ("energy", F(3600)), "kWh": ("energy", F(3600 * 1000)),
    "Pa": ("pressure", F(1)), "kPa": ("pressure", F(1000)), "MPa": ("pressure", F(10**6)), "bar": ("pressure", F(10**5)),
    "K": ("temperature difference", F(1)),
}


class UnitError(ValueError):
    """Unknown unit, or units of different kinds."""


def kind(unit: str) -> str:
    """The physical kind of a unit ('mass', 'length', ...). Unknown units are refused."""
    if unit not in UNITS:
        raise UnitError(f"unknown unit '{unit}'; known: {', '.join(UNITS)}")
    return UNITS[unit][0]


def convert_exact(value, from_unit: str, to_unit: str) -> F:
    """Convert exactly between units of the same kind and return a Fraction; refuse anything else.

    ``value`` goes through ``str()`` first, so the float 0.1 is read as the decimal 0.1, not as its binary neighbour.
    """
    k_from, k_to = kind(from_unit), kind(to_unit)
    if k_from != k_to:
        raise UnitError(f"'{from_unit}' is a {k_from} unit, not a {k_to} unit (wrong kind)")
    if isinstance(value, bool):
        raise UnitError("a boolean is not a quantity")
    return F(str(value)) * UNITS[from_unit][1] / UNITS[to_unit][1]


def convert(value, from_unit: str, to_unit: str) -> float:
    """Convert exactly between units of the same kind; refuse anything else. The result is rounded once, to float."""
    return float(convert_exact(value, from_unit, to_unit))
