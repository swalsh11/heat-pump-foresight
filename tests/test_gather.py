"""Offline tests for input assembly and the shadow-only guard (no Home Assistant needed)."""
import importlib
import pathlib
import re
import sys
import types
from datetime import datetime, timedelta, timezone

PKG_DIR = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "heat_pump_foresight"


def _load(name):
    # Stub package so submodules import without running __init__ (which needs homeassistant).
    if "hpf_pkg" not in sys.modules:
        pkg = types.ModuleType("hpf_pkg")
        pkg.__path__ = [str(PKG_DIR)]
        sys.modules["hpf_pkg"] = pkg
    return importlib.import_module(f"hpf_pkg.{name}")


def _forecast(now, hours=24):
    base = now.replace(minute=0, second=0, microsecond=0)
    return [{"datetime": (base + timedelta(hours=h)).isoformat(), "temperature": 7.0 + (h % 12) * 0.3,
             "wind_speed": 20.0, "cloud_coverage": 80.0} for h in range(hours)]


def test_build_inputs_ok():
    g = _load("gather")
    now = datetime.now(timezone.utc)
    inp, issues = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", "3", "4")
    assert inp is not None and inp.ti0 == 20.5 and inp.tank0 == 40.0
    assert len(inp.t_out) == 48


def test_build_inputs_no_indoor_is_degraded():
    g = _load("gather")
    now = datetime.now(timezone.utc)
    inp, issues = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "unavailable", "9", "40", None, None)
    assert inp is None and "indoor" in issues[0]


def test_short_forecast_is_flagged():
    g = _load("gather")
    now = datetime.now(timezone.utc)
    inp, issues = g.build_inputs(now, 30, 48, 53.3, -6.3, [], [], "20.5", "9", "40", None, None)
    assert inp is not None and any("forecast only covers" in i for i in issues)


def test_shadow_only_no_actuator_calls():
    """The integration may only call the read-only weather forecast service."""
    src = "\n".join(p.read_text() for p in PKG_DIR.glob("*.py"))
    calls = re.findall(r"async_call\(\s*\"(\w+)\",\s*\"(\w+)\"", src)
    assert calls == [("weather", "get_forecasts")], calls
    assert "set_temperature" not in src and "turn_on" not in src


def test_band_prices_follow_hours():
    g = _load("gather")
    starts = [datetime(2026, 12, 1, h, 0, tzinfo=timezone.utc) for h in range(24)]
    p = g.band_price_c(starts, 30.0, 40.0, 15.0)
    assert p[3] == 15.0 and p[12] == 30.0 and p[17] == 40.0 and p[18] == 40.0
    assert p[19] == 30.0 and p[23] == 15.0 and p[7] == 15.0 and p[8] == 30.0


def test_build_inputs_prices_heating_and_dhw_separately():
    g = _load("gather")
    core = _load("hpf_core")
    now = datetime(2026, 12, 1, 12, 5, tzinfo=timezone.utc)
    tariff = {"heat": (30.0, 15.0, 15.0), "dhw": (30.0, 40.0, 15.0), "night": (23, 8), "peak": (17, 19)}
    inp, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", None, None, tariff=tariff)
    starts = core.slot_starts(inp.start, 30, 48)
    for s, pc, ps in zip(starts, inp.price_c, inp.price_space_c):
        if 17 <= s.hour < 19:
            assert pc == 40.0 and ps == 15.0     # hot water pays peak, heating is battery-covered
        else:
            assert pc == ps


def _series(now, fn):
    base = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    return [{"t": (base + timedelta(hours=h)).isoformat(), "c": fn((base + timedelta(hours=h)).hour)} for h in range(60)]


def test_dynamic_shadow_compare_and_missing():
    g = _load("gather")
    tc = _load("tariff_compare")
    core = _load("hpf_core")
    now = datetime(2026, 12, 1, 12, 5, tzinfo=timezone.utc)
    inp, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", None, None,
                            tariff={"heat": (30.0, 40.0, 20.0), "dhw": (30.0, 40.0, 20.0), "night": (23, 8), "peak": (17, 19)})
    p = core.Params()
    pl = core.plan(p, inp)
    cheap_night = _series(now, lambda h: 5.0 if (h >= 23 or h < 7) else 28.0)
    r = tc.compare(p, inp, pl, cheap_night)
    assert r is not None and r["dynamic_avg_c"] < r["fixed_avg_c"]
    assert r["dynamic_objective_c"] <= r["switch_only_objective_c"] + 1e-6   # optimising can only help the objective
    assert tc.compare(p, inp, pl, []) is None                          # no series: no comparison


def test_manual_tariff_parses_and_has_placeholders():
    g = _load("gather")
    t, export = g.manual_tariff({"heat_peak_c": 16.5, "dhw_peak_c": 33.0, "export_c": 19.5,
                                 "m_night_start_h": 22, "m_night_end_h": 6, "m_peak_start_h": 16, "m_peak_end_h": 20})
    assert t["heat"][1] == 16.5 and t["dhw"][1] == 33.0 and export == 19.5
    assert t["night"] == (22, 6) and t["peak"] == (16, 20)
    d, e = g.manual_tariff({})
    assert d["heat"] == (30.0, 35.0, 15.0) and e == 15.0


def test_typed_schedule_parses_and_wraps():
    sc = _load("schedule")
    prof = sc.parse_text("05:00 21\n08:00 19\n15:00 21\n22:00 19  # night\n")
    assert len(prof) == 48
    assert prof[0] == 19 and prof[9] == 19          # 00:00-04:30 still the 22:00 line (wraps)
    assert prof[10] == 21 and prof[15] == 21        # 05:00-07:30
    assert prof[16] == 19 and prof[29] == 19        # 08:00-14:30
    assert prof[30] == 21 and prof[43] == 21        # 15:00-21:30
    assert prof[44] == 19                            # 22:00
    for bad in ("", "5pm 21", "05:00 99", "25:00 20", "05:00"):
        try:
            sc.parse_text(bad)
            assert False, bad
        except ValueError:
            pass


def test_learner_learns_per_weekday_and_falls_back():
    sc = _load("schedule")
    L = sc.ScheduleLearner()
    mon = datetime(2026, 11, 30, 3, 0)      # a Monday
    tue = datetime(2026, 12, 1, 3, 0)
    assert L.predict(mon) is None
    for _ in range(3):
        L.observe(mon, 19.0)
    assert L.predict(mon) == 19.0
    assert L.predict(tue) == 19.0           # no Tuesday data yet: all-days median at that slot
    L.observe(tue, 20.0)
    assert L.predict(tue) == 20.0
    L.observe(mon, 99.0)                    # out of range ignored
    L2 = sc.ScheduleLearner(L.to_dict())
    assert L2.predict(mon) == 19.0


def test_baseline_for_fills_gaps_and_prefers_typed():
    sc = _load("schedule")
    core = _load("hpf_core")
    start = datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc)
    starts = core.slot_starts(start, 30, 48)
    assert sc.baseline_for(starts, None, sc.ScheduleLearner()) is None
    L = sc.ScheduleLearner()
    L.observe(datetime(2026, 11, 30, 12, 0), 21.0)
    b = sc.baseline_for(starts, None, L)
    assert b is not None and all(v == 21.0 for v in b)         # leading and trailing gaps filled
    typed = sc.parse_text("00:00 18\n12:00 22")
    b2 = sc.baseline_for(starts, typed, L)
    assert b2[0] == 18 and b2[24] == 22


def test_grid_from_states_steps_forward():
    sc = _load("schedule")
    start = datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc)
    pts = [(start - timedelta(hours=1), 19.0), (start + timedelta(hours=2), 21.0)]
    grid = sc.grid_from_states(pts, start, start + timedelta(hours=4))
    assert [v for _, v in grid] == [19.0] * 4 + [21.0] * 4


def test_planner_plans_around_a_setback_baseline():
    core = _load("hpf_core")
    p = core.Params()
    n = 48
    base = [19.0 if (k < 10 or 16 <= k < 30) else 21.0 for k in range(n)]
    kw = dict(start=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc), step_min=30, t_out=[5.0] * n, wind_ms=[3.0] * n,
              solar_idx=[0.0] * n, pv_kw=[0.0] * n, price_c=[25.0] * n, ti0=19.0, tank0=48.0)
    flat = core.plan(p, core.Inputs(**kw))
    sched = core.plan(p, core.Inputs(setpoint_base=base, **kw))
    assert flat.baseline_setpoint == p.comfort_target_c and sched.baseline_setpoint == 19.0
    assert abs(sched.setpoints[0] - 19.0) <= 1.0 and abs(sched.setpoints[20] - 19.0) <= 1.0
    assert abs(sched.setpoints[12] - 21.0) <= 1.0
    # the baseline run follows the schedule, so it is not billed a comfort penalty for sitting at 19 overnight
    assert sched.baseline.comfort_c < core.simulate(p, core.Inputs(**kw), base, None).comfort_c


def test_every_name_imported_from_const_exists():
    """Guards against a modified const.py silently dropping a constant the HA modules import."""
    const = _load("const")
    missing = []
    for f in PKG_DIR.glob("*.py"):
        for blk in re.findall(r"from \.const import (\(.*?\)|[^\n]+)", f.read_text(), flags=re.S):
            for name in re.findall(r"[A-Za-z_]+", blk):
                if name.isupper() or name.startswith("CONF_") or name.startswith("TARIFF_") or name.startswith("SCHED_"):
                    if not hasattr(const, name):
                        missing.append((f.name, name))
    assert not missing, missing


def test_east_west_solar_proxy_shape():
    core = _load("hpf_core")
    day = datetime(2026, 6, 21, tzinfo=timezone.utc)
    idx = {h: core.solar_index_ew(day.replace(hour=h), 0, 51.9, -8.5) for h in range(4, 22)}
    assert idx[7] > idx[12] and idx[17] > idx[12]                      # morning and evening beat midday
    assert abs(idx[8] - idx[17]) < 0.1                                  # roughly symmetric around solar noon
    assert core.solar_index_ew(day.replace(hour=1), 0, 51.9, -8.5) == 0.0
    dec = datetime(2026, 12, 21, 11, 0, tzinfo=timezone.utc)
    assert core.solar_index_ew(dec, 0, 51.9, -8.5) < 0.4 * max(idx.values())    # little winter gain
    assert core.solar_index_ew(day.replace(hour=8), 100, 51.9, -8.5) < core.solar_index_ew(day.replace(hour=8), 0, 51.9, -8.5)


def test_parse_gains_and_ber_reference():
    g = _load("gather")
    core = _load("hpf_core")
    assert g.parse_gains("") == (650.0,) * 24
    vals = ",".join(str(100 + i) for i in range(24))
    assert g.parse_gains(vals)[5] == 105.0
    for bad in ("1,2,3", ",".join(["9999"] * 24)):
        try:
            g.parse_gains(bad)
            assert False, bad
        except ValueError:
            pass
    p = core.Params(ber_hli_w_per_k_m2=2.0, floor_area_m2=100.0)
    assert core.ber_ua_w_per_k(p) == 200.0
    assert 100 < core.model_ua_w_per_k(p) < 260      # fitted loss is a plausible house loss coefficient
