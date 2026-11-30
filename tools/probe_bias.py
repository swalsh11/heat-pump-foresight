"""Cross-probe temperature and flow bias analysis for a Daikin Altherma with
BOTH an ESPAltherma register feed and a separate heat meter, archived in
emoncms.

Why this exists
---------------
Heat output on this installation is never measured directly. It is computed:

    Q = flow_rate / 60 * 4180 * (T_flow - T_return)

so every error in COP, SCOP, the fitted heat-loss coefficient UA and
everything derived from them comes from three inputs: two temperatures and a
flow rate. This script measures the disagreement between the two independent
probe sets, under the only conditions where such a comparison is valid.

The one valid condition for temperature
---------------------------------------
Flow and return read the same water ONLY while the water is circulating with
no heat being added - pump on, compressor off. Then both pairs must agree and
any residual dT is instrument differential bias.

A system merely sitting "idle" is NOT equivalent, and using it is the trap
this script exists to document. With the pump stopped, water stagnates and
each probe reads its own local environment: on the reference system
`Outlet PHE(R1T)` sits inside the unit beside the plate heat exchanger and
stays warm, while `Inlet(R4T)` cools toward ambient. Measured over 1613
summer samples with >=4 h of continuous idleness, ESPAltherma reported a
steady +3.2 K flow-return difference that never decayed - which looks exactly
like a large probe bias and is not one. Under circulation the same pair agrees
to +0.10 K. The 3.2 K is real stratification between two separated points in
dead water, and because heat is only ever computed while flow > 0, it does not
affect COP at all.

Usage
-----
    EMONCMS_KEY=<readkey> python3 probe_bias.py --days 10 [--interval 30]
    EMONCMS_KEY=<readkey> python3 probe_bias.py --start 2026-07-01 --end 2026-08-20 --interval 600

Feed ids are those of the reference installation; override with --feeds.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.request

U = dt.timezone.utc

DEFAULT_FEEDS = {
    # ESPAltherma-derived chain (local registers, published to emoncms)
    "esp_ft": 532704,   # flow_temp            = Outlet PHE(R1T)
    "esp_rt": 532705,   # return_temp          = Inlet temperature(R4T)
    "esp_fr": 532708,   # flow_rate
    "esp_pw": 532713,   # heat_output_watts
    # Separate heat meter
    "hm_ft": 489804,    # heatmeter_FlowT
    "hm_rt": 489805,    # heatmeter_ReturnT
    "hm_fr": 489806,    # heatmeter_FlowRate
    "hm_pw": 489802,    # heatmeter_Power
    # context
    "dhw": 532710,      # dhw_heating_state
    "state": 532709,    # space_heating_state
    "pw": 489807,       # total_electric_Power
}

PUMP_ONLY_MAX_W = 120   # above this the compressor is contributing heat
MIN_FLOW_LPM = 0.5      # above this the pump is circulating


def fetch_feed(fid, start, end, interval, apikey):
    out, t = [], start
    while t < end:
        t2 = min(t + dt.timedelta(days=4), end)
        url = (f"https://emoncms.org/feed/data.json?id={fid}"
               f"&start={int(t.timestamp()*1000)}&end={int(t2.timestamp()*1000)}"
               f"&interval={interval}&skipmissing=0&limitinterval=0&apikey={apikey}")
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=120) as r:
                    out += json.loads(r.read().decode())
                break
            except Exception as exc:
                if attempt == 3:
                    raise
                print(f"  retry feed {fid}: {exc}", file=sys.stderr)
                time.sleep(5)
        t = t2
    return out


def build_rows(data):
    keys = list(data)
    maps = {k: {t: v for t, v in data[k]} for k in keys}
    stamps = sorted({t for k in keys for t, _ in data[k]})
    return [{"t": t, **{k: maps[k].get(t) for k in keys}} for t in stamps]


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(p * len(values)))]


def summarise(label, values, unit="K", minimum=4):
    if len(values) < minimum:
        print(f"  {label:<40} n={len(values):<6} (too few)")
        return None
    print(f"  {label:<40} n={len(values):<6} median {statistics.median(values):+8.3f} "
          f"mean {statistics.mean(values):+8.3f} sd {statistics.pstdev(values):6.3f} "
          f"p05 {pct(values,0.05):+7.2f} p95 {pct(values,0.95):+7.2f} {unit}")
    return statistics.median(values)


def circulating_no_heat(rows, consecutive=4):
    """Pump circulating, compressor contributing nothing. The only condition
    under which flow and return probes see the same water."""
    out, run = [], 0
    for r in rows:
        ok = (r.get("esp_fr") is not None and r["esp_fr"] > MIN_FLOW_LPM
              and r.get("pw") is not None and r["pw"] < PUMP_ONLY_MAX_W)
        run = run + 1 if ok else 0
        if run >= consecutive:
            out.append(r)
    return out


def diff(rows, a, b):
    return [r[a] - r[b] for r in rows if r.get(a) is not None and r.get(b) is not None]


def report(rows):
    iso = circulating_no_heat(rows)
    print(f"\n=== Circulating, no heat input  (n={len(iso)}) ===")
    print("    The only valid temperature comparison. Residual dT here is "
          "instrument\n    differential bias.")
    res = {}
    res["esp_dT"] = summarise("esp   flow - return", diff(iso, "esp_ft", "esp_rt"))
    res["hm_dT"] = summarise("hm    flow - return", diff(iso, "hm_ft", "hm_rt"))
    res["ft_pair"] = summarise("hm flow   - esp flow", diff(iso, "hm_ft", "esp_ft"))
    res["rt_pair"] = summarise("hm return - esp return", diff(iso, "hm_rt", "esp_rt"))

    print(f"\n=== Flow rate: gain error or offset? ===")
    fr = [r for r in rows
          if r.get("esp_fr") and r.get("hm_fr")
          and r["esp_fr"] > MIN_FLOW_LPM and r["hm_fr"] > MIN_FLOW_LPM]
    res["fr_ratio"] = summarise("RATIO hm/esp (all circulating)",
                                [r["hm_fr"] / r["esp_fr"] for r in fr], "x")
    fro = [r for r in iso
           if r.get("esp_fr") and r.get("hm_fr")
           and r["esp_fr"] > MIN_FLOW_LPM and r["hm_fr"] > MIN_FLOW_LPM]
    summarise("RATIO hm/esp (pump only)",
              [r["hm_fr"] / r["esp_fr"] for r in fro], "x")

    if len(fr) > 20:
        mx = statistics.mean(r["esp_fr"] for r in fr)
        my = statistics.mean(r["hm_fr"] for r in fr)
        den = sum((r["esp_fr"] - mx) ** 2 for r in fr)
        slope = sum((r["esp_fr"] - mx) * (r["hm_fr"] - my) for r in fr) / den
        icept = my - slope * mx
        ssr = sum((r["hm_fr"] - (icept + slope * r["esp_fr"])) ** 2 for r in fr)
        sst = sum((r["hm_fr"] - my) ** 2 for r in fr)
        print(f"\n  fit  hm_flow = {icept:+.4f} + {slope:.4f} * esp_flow   "
              f"R2={1-ssr/sst:.4f}  (n={len(fr)})")
        print(f"  intercept ~0 with slope != 1 means a pure GAIN (scale) error.")
        print(f"  A velocity-measuring element scaled for the wrong pipe bore gives")
        print(f"  exactly an area-ratio error: (22/20)^2 = 1.2100, (28/25)^2 = 1.2544.")

    print(f"\n=== Heat output and COP under each meter ===")
    hp = [r for r in rows
          if (r.get("pw") or 0) > 300 and not (r.get("dhw") or 0) > 0.5
          and r.get("hm_pw") and r.get("esp_pw")
          and r["hm_pw"] > 100 and r["esp_pw"] > 100]
    summarise("heatmeter power", [r["hm_pw"] for r in hp], "W")
    summarise("esp heat_output", [r["esp_pw"] for r in hp], "W")
    summarise("RATIO power hm/esp", [r["hm_pw"] / r["esp_pw"] for r in hp], "x")
    summarise("COP via heat meter", [r["hm_pw"] / r["pw"] for r in hp], "")
    summarise("COP via esp", [r["esp_pw"] / r["pw"] for r in hp], "")
    print("\n  These two COPs bracket the truth. Resolving which flow sensor is")
    print("  correctly scaled is the single highest-value measurement available.")
    return res


def stagnant_contrast(rows, min_idle_hours=4.0):
    """Demonstrate the trap: the same probes compared while water is NOT moving."""
    idle, run = [], []
    for r in rows:
        quiet = ((r.get("pw") is None or r["pw"] < 60)
                 and not (r.get("dhw") or 0) > 0.5
                 and not (r.get("state") or 0) > 0.5)
        if quiet:
            run.append(r)
        else:
            if run:
                idle.append(run)
            run = []
    if run:
        idle.append(run)
    deep = []
    for st in idle:
        t0 = st[0]["t"]
        deep += [r for r in st if (r["t"] - t0) / 3.6e6 >= min_idle_hours]
    print(f"\n=== CONTRAST: stagnant water, idle >= {min_idle_hours} h (n={len(deep)}) ===")
    print("    NOT a valid calibration - shown to prove why. Each probe reads its")
    print("    own local environment when nothing is circulating.")
    summarise("esp   flow - return (stagnant)", diff(deep, "esp_ft", "esp_rt"))
    summarise("hm    flow - return (stagnant)", diff(deep, "hm_ft", "hm_rt"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=10.0)
    ap.add_argument("--start"); ap.add_argument("--end")
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--feeds", help="JSON object overriding feed ids")
    args = ap.parse_args(argv)

    apikey = os.environ.get("EMONCMS_KEY")
    if not apikey:
        print("Set EMONCMS_KEY to your emoncms readkey.", file=sys.stderr)
        return 1

    feeds = dict(DEFAULT_FEEDS)
    if args.feeds:
        feeds.update(json.loads(args.feeds))

    if args.start:
        start = dt.datetime.fromisoformat(args.start).replace(tzinfo=U)
        end = (dt.datetime.fromisoformat(args.end).replace(tzinfo=U)
               if args.end else dt.datetime.now(U))
    else:
        end = dt.datetime.now(U)
        start = end - dt.timedelta(days=args.days)

    print(f"Window {start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC "
          f"at {args.interval}s")
    data = {k: fetch_feed(fid, start, end, args.interval, apikey)
            for k, fid in feeds.items()}
    rows = build_rows(data)
    print(f"{len(rows)} aligned samples")
    report(rows)
    stagnant_contrast(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
