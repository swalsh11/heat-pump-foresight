"""Heat-loss estimator (pure, no Home Assistant imports).

Turns hourly history (room temperature, outdoor temperature, heat delivered to the space, hot-water charges)
into DAILY energy balances and learns the heat-loss coefficient UA (W/K) as a CURVE against outdoor temperature:

    loss_kWh = heat_to_space + useful_gains - stored_energy_change = UA(To) x (Ta - To) x 24 h

The estimate starts from a prior (default 200 W/K, worth ``n0`` pseudo-days) and is updated as days arrive:
each outdoor-temperature bin is a ratio of sums, so a mild day with a small temperature difference counts for
little and a cold day for a lot. Old days fade with a half-life (default two years) so the curve can follow
changes to the house or the weather it sees. Compare like with like (the same season) when reading a trend.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from . import hpf_core as core

EDGES = (-10.0, 0.0, 3.0, 6.0, 9.0, 12.0, 15.0, 25.0)       # outdoor-temperature bins, degC
PRIOR_W_PER_K = 200.0
PRIOR_DAYS = 5.0
PRIOR_DT = 10.0
HALF_LIFE_DAYS = 730.0
MIN_DT = 6.0                                                 # a day needs at least this mean room-outdoor K
MAX_DRIFT = 1.5                                              # and the room must not drift more than this K


def classify_dhw(p_w: Dict[int, float], tank: Dict[int, float]) -> Dict[int, bool]:
    """Hot-water hours: heat >= 2500 W and the tank sensor rising by >= 0.5 K over the hour (F1 0.78)."""
    return {k: (k + 1 in tank and k in tank and tank[k + 1] - tank[k] >= 0.5 and p_w[k] >= 2500.0) for k in p_w}


def _fill(d: Dict[int, float], full: Sequence[int]) -> Dict[int, Optional[float]]:
    out: Dict[int, Optional[float]] = {}
    pk = None
    for k in full:
        if k in d:
            out[k], pk = d[k], k
        else:
            nk = next((j for j in range(k, k + 4) if j in d), None)
            out[k] = None if pk is None or nk is None else d[pk] + (d[nk] - d[pk]) * (k - pk) / (nk - pk)
    return out


def build_days(room: Dict[int, float], outdoor: Dict[int, float], heat_w: Dict[int, float],
               tank: Dict[int, float], p: core.Params, lat: float, lon: float, tz) -> List[dict]:
    """Hourly dicts keyed by epoch hour -> one record per fully covered local day."""
    R = {k: v for k, v in room.items() if 12 <= v <= 30}
    O = {k: v for k, v in outdoor.items() if -15 <= v <= 35}
    P = {k: v for k, v in heat_w.items() if 0 <= v <= 9000}
    keys = sorted(k for k in R if k in O and k in P)
    dhw = classify_dhw(P, tank)
    runs, cur, prev = [], [], None
    for k in keys:
        if prev is not None and k - prev > 3:
            if len(cur) >= 48:
                runs.append(cur)
            cur = []
        cur.append(k)
        prev = k
    if len(cur) >= 48:
        runs.append(cur)
    days: List[dict] = []
    for run in runs:
        full = list(range(run[0], run[-1] + 1))
        Rf, Of, Pf = _fill(R, full), _fill(O, full), _fill(P, full)
        if any(Rf[k] is None or Of[k] is None or Pf[k] is None for k in full):
            continue
        ta = [Rf[k] for k in full]
        to = [Of[k] for k in full]
        tm = core.track_mass(p, ta, to, 1.0)
        warm = 72                                             # hours for the fabric estimate to settle
        by_day: Dict[str, List[int]] = {}
        for i, k in enumerate(full):
            local = datetime.fromtimestamp(k * 3600, timezone.utc).astimezone(tz)
            by_day.setdefault(local.date().isoformat(), []).append(i)
        for day, idx in by_day.items():
            if len(idx) != 24 or idx[0] < warm:
                continue
            q_kwh = g_kwh = 0.0
            n_dhw = 0
            for i in idx:
                k = full[i]
                is_dhw = dhw.get(k, False)
                n_dhw += is_dhw
                q_kwh += 0.0 if is_dhw else Pf[k] / 1000.0
                t_mid = datetime.fromtimestamp(k * 3600 + 1800, timezone.utc)
                local_h = t_mid.astimezone(tz).hour
                s = core.solar_index_faces(t_mid, None, p.solar_faces, lat, lon)
                g_kwh += (p.internal_gain_w_by_hour[local_h] + p.k_solar_2n_w * s + p.q_bias_2n_w) / 1000.0
            i0, i1 = idx[0], idx[-1]
            de = p.ca_kwh_per_k * (ta[i1] - ta[i0]) + p.cm_kwh_per_k * (tm[i1] - tm[i0])
            dt_mean = sum(ta[i] - to[i] for i in idx) / 24.0
            mean_to = sum(to[i] for i in idx) / 24.0
            loss = q_kwh + g_kwh - de
            drift = ta[i1] - ta[i0]
            valid = dt_mean >= MIN_DT and abs(drift) <= MAX_DRIFT and n_dhw <= 8 and loss > 0
            days.append({"d": day, "to": round(mean_to, 2), "ta": round(sum(ta[i] for i in idx) / 24.0, 2),
                         "dt": round(dt_mean, 2), "q": round(q_kwh, 2), "g": round(g_kwh, 2), "de": round(de, 2),
                         "loss": round(loss, 2), "ua": round(1000.0 * loss / (24.0 * dt_mean), 1) if dt_mean > 0 else None,
                         "ok": bool(valid)})
    return days


def merge(old: List[dict], new: List[dict], keep: int = 2000) -> List[dict]:
    by = {r["d"]: r for r in old}
    by.update({r["d"]: r for r in new})
    return [by[d] for d in sorted(by)][-keep:]


def _weights(days: Sequence[dict], today: str, half_life: float) -> List[float]:
    t = datetime.fromisoformat(today)
    return [0.5 ** (max(0.0, (t - datetime.fromisoformat(r["d"])).days) / half_life) for r in days]


def _ratio(days: Sequence[dict], w: Sequence[float], prior: float, n0: float):
    num = n0 * prior / 1000.0 * PRIOR_DT * 24.0
    den = n0 * PRIOR_DT * 24.0
    sxx = sxe = 0.0
    for r, wi in zip(days, w):
        x = r["dt"] * 24.0
        num += wi * r["loss"]
        den += wi * x
        sxx += wi * x * x
        sxe += wi * (r["loss"] - 0.0) ** 2
    ua = num / den if den > 0 else prior / 1000.0
    resid = sum(wi * (r["loss"] - ua * r["dt"] * 24.0) ** 2 for r, wi in zip(days, w))
    se = math.sqrt(resid / max(sxx, 1e-9)) if sxx > 0 else float("nan")
    return ua * 1000.0, (se * 1000.0 if se == se else None), sum(w)


def estimate(days: Sequence[dict], today: str, prior: float = PRIOR_W_PER_K, n0: float = PRIOR_DAYS,
             half_life: float = HALF_LIFE_DAYS) -> dict:
    """Curve of UA against outdoor temperature plus an overall figure, from the valid days so far."""
    ok = [r for r in days if r["ok"]]
    w_all = _weights(ok, today, half_life)
    overall, se, eff = _ratio(ok, w_all, prior, n0)
    bins = []
    for lo, hi in zip(EDGES, EDGES[1:]):
        sel = [(r, w) for r, w in zip(ok, w_all) if lo <= r["to"] < hi]
        d = [r for r, _ in sel]
        w = [x for _, x in sel]
        ua, bse, beff = _ratio(d, w, prior, n0)
        bins.append({"to_from": lo, "to_to": hi, "ua": round(ua, 1), "se": None if bse is None else round(bse, 1),
                     "days": len(d), "eff_days": round(beff, 1)})
    # last 90 days on their own (no prior) versus the same window a year earlier
    def window(a: int, b: int):
        t = datetime.fromisoformat(today)
        rows = [r for r in ok if a <= (t - datetime.fromisoformat(r["d"])).days < b]
        if len(rows) < 8:
            return None
        return round(1000.0 * sum(r["loss"] for r in rows) / sum(r["dt"] * 24.0 for r in rows), 1)
    recent, year_ago = window(0, 90), window(365, 455)
    return {"ua_w_per_k": round(overall, 1), "se_w_per_k": None if se is None else round(se, 1),
            "valid_days": len(ok), "total_days": len(days), "effective_days": round(eff, 1),
            "prior_w_per_k": prior, "bins": bins, "ua_last_90d": recent, "ua_same_window_year_ago": year_ago}


def curve_at(bins: Sequence[dict], to: float) -> float:
    """UA (W/K) at outdoor temperature ``to`` by linear interpolation between bin centres."""
    pts = [((b["to_from"] + b["to_to"]) / 2.0, b["ua"]) for b in bins]
    if to <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if to <= x1:
            return y0 + (y1 - y0) * (to - x0) / (x1 - x0)
    return pts[-1][1]


def annual_loss_kwh(days: Sequence[dict], bins: Sequence[dict], today: str) -> Optional[float]:
    """Heat the house lost over the last 365 logged days, integrating the UA curve over what the weather did."""
    t = datetime.fromisoformat(today)
    rows = [r for r in days if 0 <= (t - datetime.fromisoformat(r["d"])).days < 365 and r["dt"] > 0]
    if len(rows) < 120:
        return None
    return round(sum(curve_at(bins, r["to"]) * r["dt"] * 24.0 / 1000.0 for r in rows) * 365.0 / len(rows), 0)


def parse_events(text: str) -> List[Tuple[str, str]]:
    """'2025-01-15 MVHR fitted' per line -> [('2025-01-15', 'MVHR fitted')]. Raises ValueError on a bad date."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        date, _, label = line.partition(" ")
        datetime.fromisoformat(date)
        out.append((date, label.strip() or date))
    return out


def _ua(rows: Sequence[dict]) -> Optional[float]:
    x = sum(r["dt"] * 24.0 for r in rows)
    return None if x <= 0 else 1000.0 * sum(r["loss"] for r in rows) / x


def compare_event(days: Sequence[dict], date: str, label: str = "", window: int = 180, min_days: int = 5) -> dict:
    """Heat loss in the ``window`` days before and after a dated change to the house (new insulation, windows, MVHR).

    Gives the plain before/after figures and a matched one: only outdoor-temperature bins that both sides cover, each
    weighted by the smaller day count, so a milder or colder spell on one side does not fake a change."""
    ev = datetime.fromisoformat(date)
    ok = [r for r in days if r["ok"]]

    def age(r):
        return (datetime.fromisoformat(r["d"]) - ev).days

    before = [r for r in ok if -window <= age(r) < 0]
    after = [r for r in ok if 0 <= age(r) < window]
    ub, ua = _ua(before), _ua(after)
    num = den = 0.0
    mb = ma = 0.0
    used = []
    for lo, hi in zip(EDGES, EDGES[1:]):
        b = [r for r in before if lo <= r["to"] < hi]
        a = [r for r in after if lo <= r["to"] < hi]
        if len(b) >= min_days and len(a) >= min_days:
            w = min(len(b), len(a))
            num += w * ((_ua(a) or 0) - (_ua(b) or 0))
            mb += w * (_ua(b) or 0)
            ma += w * (_ua(a) or 0)
            den += w
            used.append(f"{lo:g} to {hi:g}")
    res = {"date": date, "label": label or date, "days_before": len(before), "days_after": len(after),
           "ua_before": None if ub is None else round(ub, 1), "ua_after": None if ua is None else round(ua, 1),
           "change_w_per_k": None if ub is None or ua is None else round(ua - ub, 1),
           "matched_bins": used}
    if den > 0:
        res.update({"matched_before": round(mb / den, 1), "matched_after": round(ma / den, 1),
                    "matched_change_w_per_k": round(num / den, 1),
                    "matched_change_pct": round(100.0 * num / mb, 1) if mb else None})
    else:
        res["note"] = "not enough days on both sides in the same outdoor-temperature bins yet"
    return res
