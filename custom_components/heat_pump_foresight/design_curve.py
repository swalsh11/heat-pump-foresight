"""Manufacturer (ecodesign, EN 14825 / EU 811/2013) performance curve, loadable by the user.

Pure python. Capacity and COP at outdoor Tj for flow 35 C and 55 C, linearly
interpolated in outdoor temperature and flow temperature (clamped at the ends).
The part-load capacities (Tj >= +2 C, Cdh = 1.00) double as the unit's minimum-modulation
output: see ``min_output_kw``.

The built-in table is the Daikin EBLA06E3V3 6 kW. To use your own unit, put a JSON file
with the same schema as docs/data/ebla06e3v3_ecodesign.json at
<HA config>/heat_pump_foresight/ecodesign.json (see docs/design-performance.md).
Lab values; real installs score lower.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Dict, List, Tuple

W55_COP_SCALE = 0.65     # used only when a file gives W35 data alone (estimate: EBLA06E3V3 ratio is 0.6-0.78)

Table = Dict[float, Tuple[float, float]]    # outdoor C -> (pdh_kw, cop)


class DesignDataError(ValueError):
    """The ecodesign data is missing something or has an implausible value."""


@dataclass(frozen=True)
class DesignCurve:
    name: str
    w35: Table
    w55: Table
    estimated_w55: bool = False

    @property
    def max_kw(self) -> float:
        return max(v[0] for v in self.w35.values())

    @property
    def part_load_temp(self) -> float:
        """Lowest Tj whose declared capacity is below full capacity (the part-load points)."""
        part = [t for t, v in self.w35.items() if v[0] < 0.9 * self.max_kw]
        return min(part) if part else max(self.w35)


def _parse_table(pts: dict, label: str) -> Table:
    if not isinstance(pts, dict) or not pts:
        raise DesignDataError(f"{label}: expected an object of outdoor-temperature points")
    out: Table = {}
    for k, v in pts.items():
        try:
            t = float(k)
            kw, cop = float(v["pdh_kw"]), float(v["cop"])
        except (TypeError, ValueError, KeyError):
            raise DesignDataError(f"{label} point {k!r}: needs numeric pdh_kw and cop") from None
        if not 0.3 <= kw <= 60:
            raise DesignDataError(f"{label} {k} C: pdh_kw {kw} outside 0.3-60 kW")
        if not 1.0 <= cop <= 12:
            raise DesignDataError(f"{label} {k} C: cop {cop} outside 1-12")
        out[t] = (kw, cop)
    if len(out) < 4:
        raise DesignDataError(f"{label}: need at least 4 outdoor temperatures (e.g. -7, 2, 7, 12), got {len(out)}")
    ts = sorted(out)
    if ts[0] > 0 or ts[-1] < 7:
        raise DesignDataError(f"{label}: points must span at least one temperature <= 0 C and one >= 7 C")
    return out


def parse(data: dict) -> DesignCurve:
    """Validate a data dict (see docs/data/ebla06e3v3_ecodesign.json) and return a DesignCurve."""
    if not isinstance(data, dict) or not isinstance(data.get("points"), dict):
        raise DesignDataError("expected an object with a 'points' key holding W35 (and ideally W55)")
    pts = data["points"]
    if "W35" not in pts:
        raise DesignDataError("'points' must contain W35 (flow 35 C)")
    w35 = _parse_table(pts["W35"], "W35")
    est = "W55" not in pts
    w55 = {t: (kw, cop * W55_COP_SCALE) for t, (kw, cop) in w35.items()} if est else _parse_table(pts["W55"], "W55")
    return DesignCurve(str(data.get("unit", "user unit")), w35, w55, est)


def parse_json(text: str) -> DesignCurve:
    try:
        return parse(json.loads(text))
    except json.JSONDecodeError as ex:
        raise DesignDataError(f"not valid JSON: {ex}") from None


def load_file(path: str) -> DesignCurve:
    with open(path, encoding="utf-8") as f:
        return parse_json(f.read())


_W35: Table = {-10: (6.00, 2.49), -7: (6.00, 2.86), -6: (6.10, 3.07), 2: (3.90, 4.25), 7: (3.20, 6.30), 12: (3.30, 7.78)}
_W55: Table = {-10: (5.36, 1.53), -7: (5.90, 1.98), -6: (6.10, 2.12), 2: (3.90, 3.16), 7: (3.00, 4.49), 12: (3.30, 6.10)}
BUILTIN = DesignCurve("Daikin Altherma 3 R EBLA06E3V3 6 kW (built-in)", _W35, _W55)
_active: DesignCurve = BUILTIN


def active() -> DesignCurve:
    return _active


def set_active(curve: DesignCurve | None) -> DesignCurve:
    global _active
    _active = curve or BUILTIN
    return _active


def load_user_file(path: str) -> str:
    """Load ``path`` if it exists and is valid. Returns a status string; never raises (bad files keep the built-in)."""
    import os
    if not os.path.exists(path):
        set_active(None)
        return f"built-in: {BUILTIN.name}"
    try:
        c = set_active(load_file(path))
    except (DesignDataError, OSError) as ex:
        set_active(None)
        return f"built-in (ignored {path}: {ex})"
    return f"user file: {c.name}" + (" (W55 estimated from W35)" if c.estimated_w55 else "")


def _interp(tab: Table, to: float, idx: int) -> float:
    xs = sorted(tab)
    if to <= xs[0]:
        return tab[xs[0]][idx]
    if to >= xs[-1]:
        return tab[xs[-1]][idx]
    for a, b in zip(xs, xs[1:]):
        if a <= to <= b:
            return tab[a][idx] + (to - a) / (b - a) * (tab[b][idx] - tab[a][idx])
    return tab[xs[-1]][idx]


def _at_flow(to: float, tflow: float, idx: int) -> float:
    c = _active
    f = min(1.0, max(0.0, (tflow - 35.0) / 20.0))
    lo, hi = _interp(c.w35, to, idx), _interp(c.w55, to, idx)
    return lo + f * (hi - lo)


def design_cop(to: float, tflow: float) -> float:
    """Declared COP at outdoor ``to`` C and flow ``tflow`` C."""
    return _at_flow(to, tflow, 1)


def design_capacity_kw(to: float, tflow: float = 35.0) -> float:
    """Declared heat output (kW): full capacity when cold, minimum-modulation output when mild."""
    return _at_flow(to, tflow, 0)


def min_output_kw(to: float, tflow: float = 35.0) -> float:
    """Turndown floor (kW) at ``to``: declared part-load capacity, never above full capacity."""
    c = _active
    return min(c.max_kw, design_capacity_kw(max(to, c.part_load_temp), tflow))
