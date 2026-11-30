#!/usr/bin/env python3
"""Backtest / refit for heat-pump-foresight over Home Assistant recorder history.

READ ONLY: only GETs /api/history/period (one request per entity-group per
day, because large ranges get truncated by HA). The token is read from the
HA_TOKEN environment variable and never printed or stored.

    HA_URL=http://homeassistant.local:8123 HA_TOKEN=... \
      python3 tools/backtest.py fetch  --start 2026-11-01 --end 2026-11-29 --cache hist.json
    python3 tools/backtest.py fit      --cache hist.json [--heat-scale 1.0]
    python3 tools/backtest.py validate --cache hist.json [--fit]
    python3 tools/backtest.py replay   --cache hist.json [--fit]

* fit      least-squares UA / k_solar / q_int from 6 h energy balances (C fixed
           at 6.5 kWh/K, which is only identifiable as the product tau*UA).
* validate open-loop 24 h-ahead indoor-temp prediction from each midnight and
           noon, given the ACTUAL heat delivered (isolates the building model).
* replay   each day: run the planner with perfect-foresight weather/PV and the
           real prices, compare plan vs constant-setpoint baseline INSIDE the
           model, and against the measured actual cost.

Caveats are printed with the results: perfect foresight (no forecast error),
heat taken from the raw ESPAltherma chain (flow-gain error ~21%, see
docs/calibration.md), indoor temp = Madoka R1T.
"""
import argparse
import json
import math
import os
import pathlib
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "heat_pump_foresight"))
import hpf_core as core  # noqa: E402

SERIES = {
    "ti": "sensor.indoor_temp",
    "to": "sensor.outdoor_air_temp",
    "q_w": "sensor.heat_output_watts",
    "p_w": "sensor.power_consumption_watts",
    "dhw_on": "binary_sensor.dhw_heating_active",
    "tank": "sensor.dhw_temp",
    "price": "sensor.dynamic_price_estimate_now",
    "pv1": "sensor.kspark_solis_inverter_pv1_power",
    "pv2": "sensor.kspark_solis_inverter_pv2_power",
}
STEP = 30


# ------------------------------------------------------------------ fetch
def _get(path):
    url = os.environ["HA_URL"].rstrip("/") + path
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["HA_TOKEN"]})
    return json.load(urllib.request.urlopen(req, timeout=120))


def fetch(args):
    d0, d1 = date.fromisoformat(args.start), date.fromisoformat(args.end)
    out = {k: [] for k in SERIES}
    out["cloud"] = []
    d = d0
    while d <= d1:
        a, b = f"{d}T00:00:00+00:00", f"{d}T23:59:59+00:00"
        q = urllib.parse.urlencode({"filter_entity_id": ",".join(SERIES.values()), "end_time": b,
                                    "minimal_response": "", "no_attributes": ""})
        rows = _get(f"/api/history/period/{a}?{q}")
        inv = {v: k for k, v in SERIES.items()}
        for ser in rows:
            if not ser:
                continue
            key = inv.get(ser[0].get("entity_id"))
            for r in ser:
                out[key].append([r["last_changed"], r["state"]])
        w = _get(f"/api/history/period/{a}?" + urllib.parse.urlencode(
            {"filter_entity_id": "weather.home", "end_time": b}))
        for ser in w:
            for r in ser:
                c = (r.get("attributes") or {}).get("cloud_coverage")
                if c is not None:
                    out["cloud"].append([r["last_changed"], c])
        print("fetched", d, file=sys.stderr)
        d += timedelta(days=1)
    pathlib.Path(args.cache).write_text(json.dumps(out))


# ------------------------------------------------------------------ grid
def _t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def to_grid(rows, t0, n, hold=True, default=None):
    """Time-weighted mean of a step-held series per STEP-minute slot."""
    pts = []
    for ts, st in rows:
        try:
            pts.append((_t(ts), float(st) if st not in ("on", "off") else (1.0 if st == "on" else 0.0)))
        except ValueError:
            pass
    pts.sort()
    out = [None] * n
    j = 0
    cur = None
    for k in range(n):
        a = t0 + timedelta(minutes=STEP * k)
        b = a + timedelta(minutes=STEP)
        while j < len(pts) and pts[j][0] <= a:
            cur = pts[j][1]
            j += 1
        acc, known, t, val, jj = 0.0, 0.0, a, cur, j
        while jj < len(pts) and pts[jj][0] < b:
            if val is not None:
                d = (pts[jj][0] - t).total_seconds()
                acc, known = acc + val * d, known + d
            t, val = pts[jj][0], pts[jj][1]
            jj += 1
        if val is not None:
            d = (b - t).total_seconds()
            acc, known = acc + val * d, known + d
        out[k] = acc / known if known > 0 else default
    return out


def load(cache):
    raw = json.loads(pathlib.Path(cache).read_text())
    allt = [_t(r[0]) for k in ("ti", "to") for r in raw[k]]
    t0 = min(allt).replace(hour=0, minute=0, second=0, microsecond=0)
    t1 = max(allt)
    n = int((t1 - t0).total_seconds() // (STEP * 60))
    g = {k: to_grid(raw[k], t0, n) for k in raw}
    g["t0"], g["n"] = t0, n
    return g


def fill(v, default=None):
    out, last = [], default
    for x in v:
        if x is None:
            out.append(last)
        else:
            out.append(x)
            last = x
    return out


# ------------------------------------------------------------------ helpers
def space_q_kw(g, scale):
    """Space-heating heat delivered per slot (kW), DHW slots excluded."""
    q = fill(g["q_w"], 0.0)
    dhw = fill(g["dhw_on"], 0.0)
    return [0.0 if (d or 0) > 0.05 else (x or 0.0) * scale / 1000.0 for x, d in zip(q, dhw)]


def solar_idx(g, k, lat=53.3, lon=-6.3):
    t = g["t0"] + timedelta(minutes=STEP * k + STEP / 2)
    cl = fill(g["cloud"], 70.0)[k] if g["cloud"] else 70.0
    return core.solar_index(t, cl, lat, lon)


def build_fit_blocks(g, scale, hours=6):
    ti, to = fill(g["ti"]), fill(g["to"])
    q = space_q_kw(g, scale)
    sl = int(hours * 60 / STEP)
    blocks = []
    for a in range(0, g["n"] - sl, sl):
        seg = range(a, a + sl + 1)
        if any(ti[k] is None or to[k] is None for k in seg):
            continue
        if any(g["q_w"][k] is None for k in range(a, a + sl)):
            continue
        blocks.append(dict(
            hours=hours, dti=ti[a + sl] - ti[a], q_kwh=sum(q[a:a + sl]) * STEP / 60,
            dT=sum(ti[k] - to[k] for k in range(a, a + sl)) / sl,
            s=sum(solar_idx(g, k) for k in range(a, a + sl)) / sl))
    return blocks


def fit_params(g, scale, base=None):
    base = base or core.Params()
    b = build_fit_blocks(g, scale)
    f = core.fit_building(b, base.c_kwh_per_k)
    return b, f


def inputs_for(g, k0, n, p, ti0, tank0, daily_pv):
    starts = core.slot_starts(g["t0"] + timedelta(minutes=STEP * k0), STEP, n)
    to = fill(g["to"], 8.0)[k0:k0 + n]
    price = fill(g["price"], 30.0)[k0:k0 + n]
    pv = core.pv_profile_kw(starts, STEP, daily_pv)
    return core.Inputs(starts[0], STEP, to, [0.0] * n, [solar_idx(g, k0 + i) for i in range(n)],
                       pv, price, ti0, tank0)


def daily_pv_kwh(g):
    out = {}
    p1, p2 = fill(g["pv1"], 0.0), fill(g["pv2"], 0.0)
    for k in range(g["n"]):
        d = (g["t0"] + timedelta(minutes=STEP * k)).astimezone(core._DUBLIN).date()
        out[d] = out.get(d, 0.0) + ((p1[k] or 0) + (p2[k] or 0)) / 1000.0 * STEP / 60.0
    return out


def params_from(args, g):
    p = core.Params()
    if args.fit:
        _, f = fit_params(g, args.heat_scale)
        p = core.Params(ua_w_per_k=f["ua_w_per_k"], k_solar_w=max(0.0, f["k_solar_w"]),
                        q_int_w=max(0.0, f["q_int_w"]))
    return p


# ------------------------------------------------------------------ commands
def cmd_fit(args):
    g = load(args.cache)
    for sc in (1.0, 1.21):
        b, f = fit_params(g, sc)
        # fit quality: R2 on C*dti
        ys = [6.5 * x["dti"] for x in b]
        pred = [x["q_kwh"] - x["hours"] / 1000 * (f["ua_w_per_k"] * x["dT"] - f["k_solar_w"] * x["s"] - f["q_int_w"]) for x in b]
        ym = sum(ys) / len(ys)
        r2 = 1 - sum((a - c) ** 2 for a, c in zip(ys, pred)) / sum((a - ym) ** 2 for a in ys)
        print(f"heat scale {sc}: n={f['n']} UA={f['ua_w_per_k']:.1f} W/K  k_solar={f['k_solar_w']:.0f} W  "
              f"q_int={f['q_int_w']:.0f} W  R2(C*dTi)={r2:.2f}  -> tau={6.5 / max(f['ua_w_per_k'], 1) * 1000:.0f} h")
    # daily balance UA (no solar/internal terms): sum(Q)/sum(dT) over whole days
    q = space_q_kw(g, 1.0)
    ti, to = fill(g["ti"]), fill(g["to"])
    spd = 48
    num = den = 0.0
    for a in range(0, g["n"] - spd, spd):
        if any(x is None for x in g["q_w"][a:a + spd]):
            continue
        num += sum(q[a:a + spd]) * 0.5 - 6.5 * (ti[a + spd] - ti[a])
        den += sum((ti[k] - to[k]) for k in range(a, a + spd)) * 0.5 / 1000
    print(f"whole-day energy-balance UA (no gains terms, scale 1.0): {num / den:.1f} W/K")


def cmd_validate(args):
    g = load(args.cache)
    p = params_from(args, g)
    print(f"params: UA={p.ua_w_per_k:.1f} ks={p.k_solar_w:.0f} qi={p.q_int_w:.0f}  heat scale {args.heat_scale}")
    q = space_q_kw(g, args.heat_scale)
    ti, to = fill(g["ti"]), fill(g["to"], 8.0)
    errs = {1: [], 6: [], 12: [], 24: []}
    persist = {1: [], 6: [], 12: [], 24: []}
    for k0 in range(0, g["n"] - 49, 24):  # every 12 h
        if ti[k0] is None or any(x is None for x in g["q_w"][k0:k0 + 48]):
            continue
        inp = core.Inputs(g["t0"] + timedelta(minutes=STEP * k0), STEP, to[k0:k0 + 48], [0.0] * 48,
                          [solar_idx(g, k0 + i) for i in range(48)], [0.0] * 48, [0.0] * 48, ti[k0], 42.0)
        pred = core.rollout_with_heat(p, inp, q[k0:k0 + 48])
        for lead in errs:
            j = int(lead * 60 / STEP) - 1
            if ti[k0 + j + 1] is not None:
                errs[lead].append(pred[j] - ti[k0 + j + 1])
                persist[lead].append(ti[k0] - ti[k0 + j + 1])
    for lead, e in errs.items():
        if e:
            print(f"lead {lead:>2} h: n={len(e)} bias={sum(e) / len(e):+.3f} K  RMSE={math.sqrt(sum(x * x for x in e) / len(e)):.3f} K"
                  f"   (persistence RMSE {math.sqrt(sum(x * x for x in persist[lead]) / len(persist[lead])):.3f} K)")


def cmd_replay(args):
    g = load(args.cache)
    p = core.Params(**{}) if not args.fit else params_from(args, g)
    daily = daily_pv_kwh(g)
    ti, tank = fill(g["ti"]), fill(g["tank"], 42.0)
    price = fill(g["price"], 30.0)
    pw = fill(g["p_w"], 0.0)
    rows = []
    for k0 in range(0, g["n"] - 48, 48):
        if ti[k0] is None or any(g["to"][k] is None for k in range(k0, k0 + 48)):
            continue
        inp = inputs_for(g, k0, 48, p, ti[k0], tank[k0], daily)
        pl = core.plan(p, inp)
        actual_kwh = sum((pw[k] or 0) for k in range(k0, k0 + 48)) / 1000 * 0.5
        actual_c = sum((pw[k] or 0) / 1000 * 0.5 * price[k] for k in range(k0, k0 + 48))
        rows.append((inp.start.date(), pl, actual_kwh, actual_c, sum(inp.t_out) / 48))
        print(f"{inp.start.date()} To={rows[-1][4]:5.1f}  actual {actual_kwh:5.1f} kWh {actual_c:6.0f}c | "
              f"model baseline {pl.baseline.energy_kwh:5.1f} kWh {pl.baseline.cost_c:6.0f}c st{pl.baseline.starts:>3} | "
              f"plan {pl.sim.energy_kwh:5.1f} kWh {pl.sim.cost_c:6.0f}c st{pl.sim.starts:>3} | "
              f"saving {pl.saving_c:6.1f}c dhw {len(pl.dhw_starts)} sp-chg {pl.n_setpoint_changes}")
    if rows:
        n = len(rows)
        sb = sum(r[1].baseline.cost_c for r in rows)
        sp = sum(r[1].sim.cost_c for r in rows)
        sav = sum(r[1].saving_c for r in rows)
        print(f"\n{n} days: model baseline {sb / 100:.2f} EUR, plan {sp / 100:.2f} EUR "
              f"({100 * (sb - sp) / sb:.1f}% cost), incl. terminal stored-heat value {sav / 100:.2f} EUR saved "
              f"({sav / n:.1f} c/day); actual measured {sum(r[3] for r in rows) / 100:.2f} EUR, "
              f"{sum(r[2] for r in rows):.0f} kWh vs model baseline {sum(r[1].baseline.energy_kwh for r in rows):.0f} kWh")
        ob = sum(r[1].baseline.objective for r in rows) / n
        op = sum(r[1].sim.objective for r in rows) / n
        print(f"full objective (money+cycling+comfort+COP+moves+tank), c/day: baseline {ob:.0f}, plan {op:.0f}")
        print(f"starts/day: baseline {sum(r[1].baseline.starts for r in rows) / n:.1f}, plan {sum(r[1].sim.starts for r in rows) / n:.1f};"
              f" setpoint changes/day {sum(r[1].n_setpoint_changes for r in rows) / n:.1f}")
        print("CAVEATS: perfect-foresight weather/PV; gains are inside the model's own assumptions "
              "(COP model, turndown floor, DHW draw profile are assumed, not fitted).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch", "fit", "validate", "replay"])
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--cache", default="hist.json")
    ap.add_argument("--fit", action="store_true", help="use fitted UA/k_solar/q_int instead of the measured defaults")
    ap.add_argument("--heat-scale", type=float, default=1.0,
                    help="multiply ESPAltherma heat output (calibration.md: heat meter/ESP = 1.21)")
    a = ap.parse_args()
    {"fetch": fetch, "fit": cmd_fit, "validate": cmd_validate, "replay": cmd_replay}[a.cmd](a)


if __name__ == "__main__":
    main()
