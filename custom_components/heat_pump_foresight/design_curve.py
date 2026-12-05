"""Manufacturer (ecodesign, EN 14825) performance curve for the Daikin EBLA06E3V3 6 kW.

Pure python. Capacity and COP at outdoor Tj for flow 35 C and 55 C, linearly
interpolated in outdoor temperature and flow temperature (clamped at the ends).
The +2/+7/+12 C capacities are declared part-load (Cdh = 1.00) points, so they
double as the unit's minimum-modulation output: see ``min_output_kw``.
Source: docs/data/ebla06e3v3_ecodesign.json. Lab values; real installs score lower.
"""
from __future__ import annotations

from typing import Dict, Tuple

# outdoor C -> (pdh_kw, cop)
_W35: Dict[float, Tuple[float, float]] = {
    -10: (6.00, 2.49), -7: (6.00, 2.86), -6: (6.10, 3.07), 2: (3.90, 4.25), 7: (3.20, 6.30), 12: (3.30, 7.78)}
_W55: Dict[float, Tuple[float, float]] = {
    -10: (5.36, 1.53), -7: (5.90, 1.98), -6: (6.10, 2.12), 2: (3.90, 3.16), 7: (3.00, 4.49), 12: (3.30, 6.10)}


def _interp(tab: Dict[float, Tuple[float, float]], to: float, idx: int) -> float:
    xs = sorted(tab)
    if to <= xs[0]:
        return tab[xs[0]][idx]
    if to >= xs[-1]:
        return tab[xs[-1]][idx]
    for a, b in zip(xs, xs[1:]):
        if a <= to <= b:
            f = (to - a) / (b - a)
            return tab[a][idx] + f * (tab[b][idx] - tab[a][idx])
    return tab[xs[-1]][idx]


def _at_flow(to: float, tflow: float, idx: int) -> float:
    f = min(1.0, max(0.0, (tflow - 35.0) / 20.0))
    lo, hi = _interp(_W35, to, idx), _interp(_W55, to, idx)
    return lo + f * (hi - lo)


def design_cop(to: float, tflow: float) -> float:
    """Declared COP at outdoor ``to`` C and flow ``tflow`` C."""
    return _at_flow(to, tflow, 1)


def design_capacity_kw(to: float, tflow: float = 35.0) -> float:
    """Declared heat output (kW): full capacity when cold, minimum-modulation output when mild."""
    return _at_flow(to, tflow, 0)


def min_output_kw(to: float, tflow: float = 35.0) -> float:
    """Turndown floor (kW) at ``to``: declared part-load capacity, never above 6 kW."""
    return min(6.0, design_capacity_kw(max(to, 2.0), tflow))
