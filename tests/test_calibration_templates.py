#!/usr/bin/env python3
"""Offline check of packages/heatpump_calibration.yaml template math.

Renders every template sensor with jinja2 against a stubbed HA state machine
and compares against an independent Python reference. No HA needed.
    pip install jinja2 pyyaml ; python3 tests/test_calibration_templates.py
"""
import pathlib
import sys

import jinja2
import yaml

PKG = pathlib.Path(__file__).resolve().parent.parent / "packages" / "heatpump_calibration.yaml"
ORDER = ["flow_rate_corrected", "flow_temp_corrected", "return_temp_corrected",
         "delta_t_corrected", "heat_output_corrected",
         "heat_output_corrected_watts", "cop_corrected"]


def load():
    pkg = yaml.safe_load(PKG.read_text())
    sensors = {s["unique_id"]: s for s in pkg["template"][0]["sensor"]}
    return pkg, sensors


def render(tpl, st, attrs):
    env = jinja2.Environment()
    env.globals.update(
        states=lambda e: st.get(e, "unknown"),
        state_attr=lambda e, a: attrs.get(e, {}).get(a),
        is_state_attr=lambda e, a, v: attrs.get(e, {}).get(a) == v,
        has_value=lambda e: st.get(e, "unknown") not in ("unknown", "unavailable", None))
    return env.from_string(tpl).render().strip()


def run(raw, gain=1.0, fo=0.0, ro=0.0, defrost="OFF"):
    _, sensors = load()
    st = {"sensor.flow_rate": raw["flow"], "sensor.flow_temp": raw["tf"],
          "sensor.return_temp": raw["tr"], "sensor.power_consumption": raw["kw"],
          "sensor.althermasensors": "Online",
          "input_number.heatpump_flow_rate_gain": gain,
          "input_number.heatpump_flow_temp_offset": fo,
          "input_number.heatpump_return_temp_offset": ro}
    attrs = {"sensor.althermasensors": {"Defrost Operation": defrost}}
    for uid in ORDER:  # dependency order
        st["sensor." + uid] = render(sensors[uid]["state"], st, attrs)
    return {u: float(st["sensor." + u]) for u in ORDER}


def ref(raw, gain, fo, ro, defrost):
    flow = raw["flow"] * gain
    dt = (raw["tf"] - fo) - (raw["tr"] - ro)
    q = max(flow / 60 * 4.18 * dt, 0) if flow > 0.5 and defrost != "ON" else 0.0
    cop = min(max(q / raw["kw"], 0.5), 8.0) if raw["kw"] > 0.1 and q > 0.1 else 0.0
    return q, cop


def main():
    fails = 0

    def check(name, got, want, tol=0.011):
        nonlocal fails
        ok = abs(got - want) <= tol
        fails += not ok
        print(("ok   " if ok else "FAIL ") + f"{name}: got {got} want {want}")

    # Live snapshot 2026-11-30: flow 7.1, 32.2/28.6, 0.41 kW -> sensor.heat_output 1.78
    live = dict(flow=7.1, tf=32.2, tr=28.6, kw=0.41)
    r = run(live)
    check("default heat == existing sensor.heat_output", r["heat_output_corrected"], 1.78, 0.02)
    check("default flow unchanged", r["flow_rate_corrected"], 7.1)
    check("default dT", r["delta_t_corrected"], 3.6)

    r = run(live, gain=1.212)
    check("gain 1.212 flow", r["flow_rate_corrected"], 8.61)
    check("gain scales heat", r["heat_output_corrected"], ref(live, 1.212, 0, 0, "OFF")[0], 0.02)
    check("gain scales COP", r["cop_corrected"], ref(live, 1.212, 0, 0, "OFF")[1], 0.02)

    r = run(live, ro=-0.1)  # return probe reads 0.1 K low
    check("return offset -> corrected return", r["return_temp_corrected"], 28.7)

    for flow in (0.3, 0.5, 0.6, 7.1, 15.0):
        for tf, tr in ((32.2, 28.6), (28.9, 29.0), (45, 40)):
            for gain in (1.0, 1.212):
                for fo, ro in ((0, 0), (0.1, 0), (0, -0.1), (0.1, 0.05)):
                    for df in ("OFF", "ON"):
                        for kw in (0.05, 0.41, 2.0):
                            raw = dict(flow=flow, tf=tf, tr=tr, kw=kw)
                            r = run(raw, gain, fo, ro, df)
                            q, cop = ref(raw, gain, fo, ro, df)
                            if (abs(r["heat_output_corrected"] - q) > 0.011
                                    or abs(r["cop_corrected"] - cop) > 0.02
                                    or abs(r["heat_output_corrected_watts"]
                                           - round(r["heat_output_corrected"] * 1000)) > 0.5):
                                fails += 1
                                print("FAIL", raw, gain, fo, ro, df, r, q, cop)

    r = run(dict(flow=7.1, tf=28.0, tr=30.0, kw=0.4))
    check("negative dT floors at 0", r["heat_output_corrected"], 0.0)
    r = run(live, defrost="ON")
    check("defrost -> 0", r["heat_output_corrected"], 0.0)

    pkg, _ = load()
    for k, d in pkg["input_number"].items():
        if not d["min"] <= d["initial"] <= d["max"]:
            fails += 1
            print("FAIL bad initial", k)
    print("\n" + ("ALL PASSED" if not fails else f"{fails} FAILURES"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
