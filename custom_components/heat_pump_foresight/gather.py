"""Pure input assembly for the planner (no Home Assistant imports, unit-testable)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import hpf_core as core


def _f(v: Any) -> Optional[float]:
    try:
        if v in (None, "unknown", "unavailable", ""):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def build_inputs(now_utc: datetime, step: int, n: int, lat: float, lon: float,
                 forecast: Sequence[dict], price_series: Sequence[dict],
                 indoor: Any, outdoor: Any, tank: Any,
                 pv_today: Any, pv_tomorrow: Any) -> Tuple[Optional[core.Inputs], List[str]]:
    """Return (Inputs or None, issues). None means indoor temperature unavailable."""
    start = now_utc.replace(minute=(now_utc.minute // step) * step, second=0, microsecond=0)
    starts = core.slot_starts(start, step, n)
    issues: List[str] = []

    tp, wp, cp = [], [], []
    for row in forecast or []:
        try:
            t = datetime.fromisoformat(str(row["datetime"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if row.get("temperature") is not None:
            tp.append((t, float(row["temperature"])))
        if row.get("wind_speed") is not None:
            wp.append((t, core.ms_from_kmh(float(row["wind_speed"]))))
        if row.get("cloud_coverage") is not None:
            cp.append((t, float(row["cloud_coverage"])))
    covered = max((t for t, _ in tp), default=start) - start
    if covered < timedelta(hours=20):
        issues.append(f"forecast only covers {covered.total_seconds() / 3600:.0f} h")
    to_now = _f(outdoor)
    t_out = core.fill_missing(core.resample_hourly(tp, starts, step), to_now if to_now is not None else 8.0)
    wind = core.fill_missing(core.resample_hourly(wp, starts, step), 4.0)
    cloud = core.fill_missing(core.resample_hourly(cp, starts, step), 70.0)
    solar = [core.solar_index(s + timedelta(minutes=step / 2), cl, lat, lon) for s, cl in zip(starts, cloud)]

    price = core.resample_hourly(core.parse_price_series(price_series or []), starts, step, step_fn=True)
    missing = sum(v is None for v in price)
    if missing:
        issues.append(f"price series missing for {missing} of {n} slots (filled)")
    price = core.fill_missing(price, 30.0)

    today = start.astimezone(core._DUBLIN).date()
    daily = {}
    for off, v in ((0, _f(pv_today)), (1, _f(pv_tomorrow))):
        if v is not None:
            daily[today + timedelta(days=off)] = v
    pv = core.pv_profile_kw(starts, step, daily, lat, lon)

    ti0 = _f(indoor)
    if ti0 is None:
        return None, ["indoor temperature unavailable"]
    tank0 = _f(tank)
    if tank0 is None:
        tank0 = 42.0
        issues.append("tank temperature unavailable (assumed 42)")
    return core.Inputs(start, step, t_out, wind, solar, pv, price, ti0, tank0), issues
