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


def band_price_c(starts: Sequence[datetime], day_c: float, peak_c: float, night_c: float,
                 night=(23, 8), peak=(17, 19)) -> List[float]:
    """Per-slot price in c/kWh from day/peak/night band prices (local Europe/Dublin hours)."""
    rate = {"day": day_c, "peak": peak_c, "night": night_c}
    return [rate[band(s.astimezone(core._DUBLIN).hour, night, peak)] for s in starts]


def build_inputs(now_utc: datetime, step: int, n: int, lat: float, lon: float,
                 forecast: Sequence[dict], price_series: Sequence[dict],
                 indoor: Any, outdoor: Any, tank: Any,
                 pv_today: Any, pv_tomorrow: Any,
                 tariff: Optional[Dict[str, Any]] = None,
                 setpoint_base: Optional[List[float]] = None,
                 tm0: Optional[float] = None, faces=None) -> Tuple[Optional[core.Inputs], List[str]]:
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
    fc = tuple(faces) if faces else ((90.0, 0.5), (270.0, 0.5))
    solar = [core.solar_index_faces(s + timedelta(minutes=step / 2), cl, fc, lat, lon) for s, cl in zip(starts, cloud)]

    price_sp = None
    if tariff is not None:
        price = band_price_c(starts, tariff["dhw"][0], tariff["dhw"][1], tariff["dhw"][2], tariff["night"], tariff["peak"])
        price_sp = band_price_c(starts, tariff["heat"][0], tariff["heat"][1], tariff["heat"][2], tariff["night"], tariff["peak"])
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
    return core.Inputs(start, step, t_out, wind, solar, pv, price, ti0, tank0, price_sp, setpoint_base, tm0), issues


def series_price_c(starts: Sequence[datetime], step: int, series: Sequence[dict]) -> Tuple[Optional[List[float]], int]:
    """Hourly price series -> per-slot c/kWh. Returns (prices or None, slots_missing)."""
    pts = core.parse_price_series(series or [])
    if not pts:
        return None, len(starts)
    raw = core.resample_hourly(pts, starts, step, step_fn=True)
    missing = sum(v is None for v in raw)
    return core.fill_missing(raw, sum(v for v in raw if v is not None) / max(1, len(raw) - missing)), missing


def manual_tariff(cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], float]:
    """Effective prices typed into Options > Electricity rates -> (tariff dict, export c/kWh)."""
    m = {**MANUAL_DEFAULTS, **{k: v for k, v in cfg.items() if k in MANUAL_DEFAULTS}}
    t = {"heat": (float(m["heat_day_c"]), float(m["heat_peak_c"]), float(m["heat_night_c"])),
         "dhw": (float(m["dhw_day_c"]), float(m["dhw_peak_c"]), float(m["dhw_night_c"])),
         "night": (int(m["m_night_start_h"]), int(m["m_night_end_h"])),
         "peak": (int(m["m_peak_start_h"]), int(m["m_peak_end_h"]))}
    return t, float(m["export_c"])


def parse_gains(text: str, default: float = 650.0) -> Tuple[float, ...]:
    """'w0, w1, ... w23' (watts of useful internal gain by local hour) -> 24 floats. Blank = flat default.
    Raises ValueError if the text is not 24 numbers between 0 and 5000."""
    t = (text or "").replace("\n", ",").replace(";", ",")
    vals = [x.strip() for x in t.split(",") if x.strip()]
    if not vals:
        return (default,) * 24
    if len(vals) != 24:
        raise ValueError(f"expected 24 numbers, got {len(vals)}")
    out = tuple(float(v) for v in vals)
    if any(not 0 <= v <= 5000 for v in out):
        raise ValueError("each value must be between 0 and 5000 W")
    return out


# Solar gain per m2 of glazing at full index, W/m2. Calibrated so the reference house (20.1 m2 of
# east+west triple glazing, g = 0.38) gets the 1465 W per unit index that was fitted for it.
SOLAR_W_PER_M2 = 72.8
REF_G = 0.38


def parse_glazing(text: str, g_value: float = REF_G):
    """Glazing by direction, one opening group per line: ``bearing_deg  area_m2  [shading 0..1]``.
    The bearing is the compass direction the window FACES (west = 270). Blank = the default east+west split.
    Returns (faces, k_solar_w): faces = ((bearing, share), ...), k_solar_w = W per unit solar index.
    Raises ValueError on bad text."""
    rows = []
    for ln in (text or "").replace(";", "\n").splitlines():
        parts = ln.replace(",", " ").split()
        if not parts or parts[0].startswith("#"):
            continue
        if len(parts) not in (2, 3):
            raise ValueError(f"line '{ln.strip()}': expected 'bearing area [shading]'")
        az, area = float(parts[0]), float(parts[1])
        shade = float(parts[2]) if len(parts) == 3 else 1.0
        if not 0 <= az <= 360 or not 0 < area <= 200 or not 0 <= shade <= 1:
            raise ValueError(f"line '{ln.strip()}': bearing 0-360, area 0-200 m2, shading 0-1")
        rows.append((az % 360.0, area * shade))
    if not rows:
        return None, None
    tot = sum(a for _, a in rows)
    if tot <= 0:
        raise ValueError("total effective glazing area is zero")
    shares: Dict[float, float] = {}
    for az, a in rows:
        shares[az] = shares.get(az, 0.0) + a
    faces = tuple((az, a / tot) for az, a in sorted(shares.items()))
    return faces, SOLAR_W_PER_M2 * tot * (g_value / REF_G)
