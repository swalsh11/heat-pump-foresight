"""Build the hourly records file for tools/fit_2r2c.py from Home Assistant long-term statistics.

Usage:
    HA_URL=http://homeassistant.local:8123 HA_TOKEN=... python3 tools/build_records.py out.json \
        --start 2025-02-08 --end 2026-12-01 --lat 51.9 --lon -8.5 \
        --room sensor.indoor_temp --outdoor sensor.outdoor_air_temp --heat sensor.power_heatpump_heatmeter_power \
        --tank sensor.dhw_temp [--room-extra sensor.older_room_sensor ...]

Reads hourly mean statistics over the websocket API (needs the ``websockets`` package), classifies hot-water hours
(heat >= 2500 W and the tank sensor rising by >= 0.5 K over the hour: F1 0.78 against a recorded hot-water flag),
removes implausible readings, interpolates gaps of up to 3 hours and keeps runs of at least 5 days. The token is read
from the environment and never printed or stored.
"""
import argparse
import asyncio
import json
import math
import os
import sys
from datetime import datetime, timezone

try:
    import websockets
except ImportError:  # pragma: no cover
    sys.exit("pip install websockets")

sys.path.insert(0, __import__("pathlib").Path(__file__).resolve().parents[1].joinpath(
    "custom_components", "heat_pump_foresight").as_posix())
import hpf_core as core  # noqa: E402


async def fetch(ids, start, end):
    url = os.environ["HA_URL"].rstrip("/").replace("http", "ws", 1) + "/api/websocket"
    async with websockets.connect(url, max_size=None) as w:
        await w.recv()
        await w.send(json.dumps({"type": "auth", "access_token": os.environ["HA_TOKEN"]}))
        await w.recv()
        await w.send(json.dumps({"id": 1, "type": "recorder/statistics_during_period", "start_time": start,
                                 "end_time": end, "statistic_ids": ids, "period": "hour", "types": ["mean"]}))
        r = json.loads(await w.recv())
    if not r.get("success"):
        sys.exit(f"statistics request failed: {r}")
    return r["result"]


def series(res, ids):
    out = {}
    for i in ids:
        for x in res.get(i, []):
            if x.get("mean") is not None:
                out.setdefault(int(x["start"] // 3600000), x["mean"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--room", required=True)
    ap.add_argument("--room-extra", nargs="*", default=[])
    ap.add_argument("--outdoor", required=True)
    ap.add_argument("--heat", required=True)
    ap.add_argument("--tank", required=True)
    ap.add_argument("--gains", default="", help="24 comma-separated useful internal gains in W by local hour (optional)")
    a = ap.parse_args()
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Dublin")
    gains = [float(x) for x in a.gains.split(",")] if a.gains else []
    ids = [a.room, *a.room_extra, a.outdoor, a.heat, a.tank]
    res = asyncio.run(fetch(ids, a.start + "T00:00:00+00:00", a.end + "T00:00:00+00:00"))
    R = {k: v for k, v in series(res, [a.room, *a.room_extra]).items() if 12 <= v <= 30}
    O = {k: v for k, v in series(res, [a.outdoor]).items() if -15 <= v <= 35}
    P = {k: v for k, v in series(res, [a.heat]).items() if 0 <= v <= 9000}
    TK = series(res, [a.tank])
    t0 = int(datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc).timestamp() // 3600)
    t1 = int(datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc).timestamp() // 3600)
    keys = [k for k in range(t0, t1) if k in R and k in O and k in P]
    runs, cur, prev = [], [], None
    for k in keys:
        if prev is not None and k - prev > 3:
            if len(cur) >= 120:
                runs.append(cur)
            cur = []
        cur.append(k)
        prev = k
    if len(cur) >= 120:
        runs.append(cur)

    def fill(d, full):
        out, pk = {}, None
        for k in full:
            if k in d:
                out[k], pk = d[k], k
            else:
                nk = next((j for j in range(k, k + 4) if j in d), None)
                out[k] = None if pk is None or nk is None else d[pk] + (d[nk] - d[pk]) * (k - pk) / (nk - pk)
        return out

    def sol(k):
        t = datetime.fromtimestamp(k * 3600 + 1800, timezone.utc)
        return core.solar_index_ew(t, 0, a.lat, a.lon)      # east-west glazing, clear sky

    recs = []
    for r in runs:
        full = list(range(r[0], r[-1] + 1))
        Rf, Of, Pf = fill(R, full), fill(O, full), fill(P, full)
        seg = []
        for k in full:
            if None in (Rf[k], Of[k], Pf[k]):
                seg = None
                break
            dhw = k in TK and k + 1 in TK and (TK[k + 1] - TK[k]) >= 0.5 and Pf[k] >= 2500
            row = [k, Rf[k], Of[k], 0.0 if dhw else Pf[k] / 1000.0, sol(k)]
            if gains:
                row.append(gains[datetime.fromtimestamp(k * 3600 + 1800, tz).hour] / 1000.0)
            seg.append(row)
        if seg:
            recs.append(seg)
    json.dump(recs, open(a.out, "w"))
    days = sum(len(s) for s in recs) / 24
    print(f"{len(recs)} runs, {days:.0f} days. Check each run's energy balance before fitting "
          "(mean heat should be near UA x mean room-outdoor difference).")


if __name__ == "__main__":
    main()
