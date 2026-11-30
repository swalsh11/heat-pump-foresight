"""Pure input assembly for the planner (no Home Assistant imports, unit-testable)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import hpf_core as core
from .const import MANUAL_DEFAULTS


def _f(v: Any) -> Optional[float]:
    try:
        if v in (None, "unknown", "unavailable", ""):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def band(hour: int, night=(23, 8), peak=(17, 19)) -> str:
    if peak[0] <= hour < peak[1]:
        return "peak"
    if hour >= night[0] or hour < night[1]:
        return "night"
    return "day"


def fixed_price_c(starts: Sequence[datetime], day_eur: float, peak_eur: float, night_eur: float,
                  discount_pct: float, vat_pct: float, night=(23, 8), peak=(17, 19)) -> List[float]:
    """Per-slot import price in c/kWh from the fixed bands: EUR/kWh x (1 - discount) x (1 + VAT) x 100."""
    k = (1 - discount_pct / 100.0) * (1 + vat_pct / 100.0) * 100.0
    rate = {"day": day_eur * k, "peak": peak_eur * k, "night": night_eur * k}
    return [rate[band(s.astimezone(core._DUBLIN).hour, night, peak)] for s in starts]


def space_price_c(starts: Sequence[datetime], day_eur: float, peak_eur: float, night_eur: float,
                  discount_pct: float, vat_pct: float, night=(23, 8), peak=(17, 19)) -> List[float]:
    """Space-heating price when a battery covers the peak: peak-band slots cost the night rate."""
    return [
        p if band(s.astimezone(core._DUBLIN).hour, night, peak) != "peak" else n
        for s, p, n in zip(starts, fixed_price_c(starts, day_eur, peak_eur, night_eur, discount_pct, vat_pct, night, peak),
                           fixed_price_c(starts, night_eur, night_eur, night_eur, discount_pct, vat_pct, night, peak))]


def build_inputs(now_utc: datetime, step: int, n: int, lat: float, lon: float,
                 forecast: Sequence[dict], price_series: Sequence[dict],
                 indoor: Any, outdoor: Any, tank: Any,
                 pv_today: Any, pv_tomorrow: Any,
                 fixed_tariff: Optional[Tuple] = None,
                 space_peak_as_night: bool = False) -> Tuple[Optional[core.Inputs], List[str]]:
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

    if fixed_tariff is not None:
        price = fixed_price_c(starts, *fixed_tariff)
    else:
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
    price_sp = space_price_c(starts, *fixed_tariff) if (fixed_tariff is not None and space_peak_as_night) else None
    return core.Inputs(start, step, t_out, wind, solar, pv, price, ti0, tank0, price_sp), issues


def series_price_c(starts: Sequence[datetime], step: int, series: Sequence[dict]) -> Tuple[Optional[List[float]], int]:
    """Hourly price series -> per-slot c/kWh. Returns (prices or None, slots_missing)."""
    pts = core.parse_price_series(series or [])
    if not pts:
        return None, len(starts)
    raw = core.resample_hourly(pts, starts, step, step_fn=True)
    missing = sum(v is None for v in raw)
    return core.fill_missing(raw, sum(v for v in raw if v is not None) / max(1, len(raw) - missing)), missing


def manual_tariff(cfg: Dict[str, Any]) -> Tuple[Tuple, float]:
    """Rates typed into Options > Electricity rates -> (fixed_tariff tuple, export EUR/kWh)."""
    m = {**MANUAL_DEFAULTS, **{k: v for k, v in cfg.items() if k in MANUAL_DEFAULTS}}
    fixed = (float(m["m_rate_day"]), float(m["m_rate_peak"]), float(m["m_rate_night"]),
             float(m["m_discount_pct"]), float(m["m_vat_pct"]),
             (int(m["m_night_start_h"]), int(m["m_night_end_h"])),
             (int(m["m_peak_start_h"]), int(m["m_peak_end_h"])))
    return fixed, float(m["m_export_eur"])
