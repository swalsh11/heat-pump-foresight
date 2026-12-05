import json
import math
import pathlib
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "heat_pump_foresight"))
import hpf_core as core  # noqa: E402
from hpf_core import Params, Inputs  # noqa: E402

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)


def mk(n=48, to=8.0, price=None, pv=0.0, ti0=20.8, tank0=45.0, solar=0.0, wind=0.0, start=T0):
    price = price or [30.0] * n
    return Inputs(start, 30, [to] * n, [wind] * n, [solar] * n, [pv] * n, price, ti0, tank0)


def test_free_decay_time_constant():
    p = Params(two_node=False, c_kwh_per_k=6.5, ua_w_per_k=97.0, q_int_w=0.0)
    n = 134  # 67 h
    inp = mk(n=n, to=0.0, ti0=20.0)
    r = core.simulate(p, inp, [0.0] * n, dhw_starts=())
    tau = p.c_kwh_per_k / (p.ua_w_per_k / 1000)
    assert math.isclose(tau, 67.0, abs_tol=0.1)
    # after one tau the excess over To should be ~1/e
    assert math.isclose(r.ti[-1], 20.0 / math.e, rel_tol=0.03)
    assert r.starts == 0 and r.q_space_kw[-1] == 0.0


def test_steady_state_energy_balance():
    p = Params(two_node=False, q_min_kw=0.0)
    inp = mk(n=48, to=5.0, ti0=20.8)
    r = core.simulate(p, inp, [20.8] * 48, dhw_starts=())
    q_kwh = sum(q * 0.5 for q in r.q_space_kw)
    expected = 0.097 * (20.8 - 5.0) * 24
    assert math.isclose(q_kwh, expected, rel_tol=0.02)
    assert abs(r.ti[-1] - 20.8) < 0.05


def test_below_turndown_is_cycling_above_is_not():
    p = Params(q_min_kw=1.8)
    mild = core.simulate(p, mk(to=12.0), [20.8] * 48, dhw_starts=())
    assert mild.starts > 20                      # 0.85 kW load << 1.8 kW floor
    cold = core.simulate(p, mk(to=-15.0), [20.8] * 48, dhw_starts=())
    assert cold.starts == 0                      # 3.5 kW load > floor
    assert min(q for q in cold.q_space_kw) >= 1.8


def test_cop_falls_with_lift_and_flow():
    p = Params()
    assert core.carnot_cop(30, 10, p.eta_space, p) > core.carnot_cop(40, 0, p.eta_space, p)
    assert 3.0 < core.carnot_cop(53, 12, p.eta_dhw, p) < 4.5   # measured DHW COP 3.57
    assert 5.0 < core.carnot_cop(31, 10, p.eta_space, p) < 7.0  # measured space COP 6.18


def test_solar_elevation_sane():
    noon_summer = datetime(2026, 6, 21, 12, 30, tzinfo=timezone.utc)
    noon_winter = datetime(2026, 12, 21, 12, 15, tzinfo=timezone.utc)
    assert 55 < core.solar_elevation_deg(noon_summer) < 62
    assert 11 < core.solar_elevation_deg(noon_winter) < 16
    assert core.solar_elevation_deg(datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)) < 0
    assert core.solar_index(noon_winter, 0) > core.solar_index(noon_winter, 100)


def test_pv_profile_integrates_to_daily_total():
    starts = core.slot_starts(T0, 30, 48)
    from datetime import date
    out = core.pv_profile_kw(starts, 30, {date(2026, 12, 1): 3.0})
    assert math.isclose(sum(out) * 0.5, 3.0, rel_tol=0.02)
    assert out[0] == 0 and max(out) > 0.5


def test_planner_never_worse_than_baseline_and_shifts_to_cheap():
    p = Params()
    price = [40.0] * 12 + [10.0] * 8 + [40.0] * 28     # cheap 06:00-10:00
    inp = mk(to=4.0, price=price, ti0=20.8, tank0=44.0)
    pl = core.plan(p, inp)
    assert pl.sim.objective <= pl.baseline.objective + 1e-6
    assert pl.saving_c > 0
    # more space heat energy lands in the cheap window than in an equal-length expensive one
    cheap = sum(pl.sim.e_kwh[12:20])
    dear = sum(pl.sim.e_kwh[28:36])
    assert cheap > dear
    # comfort respected
    lo = p.comfort_target_c - p.comfort_band_c - 0.15
    assert min(pl.sim.ti) >= lo


def test_planner_flat_price_mild_prefers_fewer_starts():
    p = Params()
    inp = mk(to=11.0, ti0=20.8, tank0=45.0)
    pl = core.plan(p, inp)
    assert pl.sim.starts <= pl.baseline.starts
    assert pl.sim.objective <= pl.baseline.objective + 1e-6


def test_dhw_prefers_cheap_and_warm_slot():
    p = Params()
    n = 48
    price = [35.0] * n
    for k in range(6, 10):
        price[k] = 8.0                                  # 03:00-05:00 cheap
    inp = mk(n=n, price=price, tank0=41.5)
    inp.t_out = [3.0 if k < 20 else 12.0 for k in range(n)]
    pl = core.plan(p, inp)
    assert pl.sim.dhw_starts, "a charge is needed to cover the evening draws"
    # the planner is judged on its objective, not on a hard-coded slot: it must beat charging at the cheap slot
    alt = core.simulate(p, inp, pl.setpoints, [6, 16, 26, 38])
    assert pl.sim.objective <= alt.objective + 1e-6
    assert min(pl.sim.tank) > 38.0                      # availability held


def test_dhw_and_space_heating_mutually_exclusive():
    p = Params()
    r = core.simulate(p, mk(to=2.0, tank0=39.0), [21.0] * 48, dhw_starts=None)
    for qs, qd in zip(r.q_space_kw, r.q_dhw_kw):
        assert not (qs > 0 and qd > 0)
    assert r.dhw_starts


def test_pv_self_consumption_lowers_cost():
    p = Params()
    a = core.simulate(p, mk(to=3.0, pv=0.0), [20.8] * 48, ())
    b = core.simulate(p, mk(to=3.0, pv=3.0), [20.8] * 48, ())
    assert b.cost_c < a.cost_c


def test_ols_recovers_parameters_and_fit_building():
    import random
    random.seed(1)
    ua, ks, qi, c = 110.0, 400.0, 150.0, 6.5
    blocks = []
    for _ in range(80):
        h = 6.0
        dT = random.uniform(5, 18)
        s = random.uniform(0, 0.5)
        q = random.uniform(0, 8)
        net = (-ua * dT + ks * s + qi) / 1000 * h
        blocks.append(dict(hours=h, dT=dT, s=s, q_kwh=q, dti=(q + net) / c))
    f = core.fit_building(blocks, c)
    assert math.isclose(f["ua_w_per_k"], ua, rel_tol=1e-6)
    assert math.isclose(f["k_solar_w"], ks, rel_tol=1e-6)
    assert math.isclose(f["q_int_w"], qi, rel_tol=1e-6)


def test_price_parse_resample_fill():
    pts = core.parse_price_series([{"t": "2026-12-01T00:00:00+00:00", "c": 10.0},
                                   {"t": "2026-12-01T01:00:00+00:00", "c": 20.0},
                                   {"t": "bad", "c": 1}, {"c": 3}])
    assert len(pts) == 2
    starts = core.slot_starts(T0, 30, 6)
    v = core.resample_hourly(pts, starts, 30, step_fn=True)
    assert v[0] == 10.0 and v[2] == 20.0 and v[5] is None or v[5] == 20.0
    filled = core.fill_missing([None, 5.0, None, 7.0], 1.0)
    assert filled == [6.0, 5.0, 5.0, 7.0]


def test_accuracy_tracker():
    tr = core.AccuracyTracker(leads_h=(1, 6), step_min=30)
    made = T0
    traj = [20.0 + 0.01 * k for k in range(48)]
    tr.record(made, traj)
    tr.observe(made + timedelta(hours=1), actual=20.0 + 0.01 * 1 - 0.2)   # pred - actual = +0.2
    s = tr.summary()
    assert s["n_1h"] == 1 and math.isclose(s["bias_1h"], 0.2, abs_tol=1e-6)
    assert s["n_6h"] == 0 and s["rmse_6h"] is None




# ---------------------------------------------------------------- two-node building model
def _euler_two_node(p, ta, tm, q_eff, to, hours, n=20000):
    h = hours / n
    for _ in range(n):
        dta = (q_eff + (tm - ta) / p.r_am_k_per_kw - (ta - to) / p.r_ao_k_per_kw) / p.ca_kwh_per_k
        dtm = ((ta - tm) / p.r_am_k_per_kw - (tm - to) / p.r_mo_k_per_kw) / p.cm_kwh_per_k
        ta, tm = ta + h * dta, tm + h * dtm
    return ta, tm


def test_two_node_discretisation_matches_fine_euler():
    p = Params()
    E, Bd = core._disc_for(p, 0.5)
    for ta, tm, q, to in ((20.0, 19.0, 3.0, 5.0), (21.5, 20.5, 0.0, 12.0), (18.0, 19.5, 6.0, -2.0)):
        ea, em = _euler_two_node(p, ta, tm, q, to, 0.5)
        ua = E[0][0] * ta + E[0][1] * tm + Bd[0][0] * q + Bd[0][1] * to
        um = E[1][0] * ta + E[1][1] * tm + Bd[1][0] * q + Bd[1][1] * to
        assert abs(ua - ea) < 1e-3 and abs(um - em) < 1e-3


def test_two_node_fast_and_slow_time_constants():
    """Switch the heat off: the air node drops quickly (about an hour or two), then creeps."""
    p = Params(k_solar_2n_w=0.0, q_bias_2n_w=0.0, internal_gain_w_by_hour=(0.0,) * 24)
    inp = mk(n=96, to=5.0, ti0=21.0)
    traj = core.rollout_with_heat(p, inp, [0.0] * 96)
    assert traj[1] < 21.0 - 0.25          # first hour: already falling about a third of a kelvin
    assert 15.0 < traj[-1] < 19.0         # 48 h later: still well above the outdoors (5 C)
    drop_day1 = 21.0 - traj[47]
    drop_day2 = traj[47] - traj[95]
    assert drop_day2 < drop_day1          # decelerating as the fast node catches up with the mass


def test_mass_tracking_reaches_equilibrium_and_responds():
    p = Params()
    ta = [20.0] * 400
    to = [10.0] * 400
    tm = core.track_mass(p, ta, to, 0.5, tm0=20.0)
    assert tm[0] == 20.0 and tm[-1] < tm[0]
    assert abs(tm[-1] - core.mass_steady(p, 20.0, 10.0)) < 0.6 * abs(tm[0] - core.mass_steady(p, 20.0, 10.0)) + 0.1
    assert core.mass_steady(p, 20.0, 10.0) < 20.0
    assert core.advance_mass(p, 18.0, 20.0, 20.0, 10.0, 10.0, 0.5) > 18.0    # warm air heats the cold mass


def test_two_node_planner_runs_and_respects_setpoint_floor():
    p = Params()
    inp = mk(n=48, to=5.0, ti0=20.0)
    r = core.simulate(p, inp, [20.8] * 48, dhw_starts=())
    assert min(r.ti) > 19.5 and r.energy_kwh > 0


def test_cost_and_start_splits_add_up():
    p = Params()
    inp = mk(to=8.0, ti0=20.8, tank0=45.0)
    pl = core.plan(p, inp)
    for r in (pl.sim, pl.baseline):
        assert math.isclose(r.cost_space_c + r.cost_dhw_c, r.cost_c, rel_tol=1e-6, abs_tol=1e-6)
        assert r.starts == r.space_cycles + len(r.dhw_starts)


def test_accuracy_tracker_roundtrip():
    from datetime import datetime, timezone
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    a = core.AccuracyTracker(step_min=30)
    a.record(t0, [20.0 + 0.01 * k for k in range(50)])
    a.observe(t0 + timedelta(hours=1), 19.9)
    b = core.AccuracyTracker(step_min=30)
    b.load_dict(json.loads(json.dumps(a.to_dict())))
    assert b.summary() == a.summary() and b.summary()["n_1h"] == 1
    assert len(b.preds) == len(a.preds)
    b.load_dict({"errs": "garbage"})
    assert b.summary()["n_1h"] == 0


def test_design_curve_model():
    import design_curve as dc
    assert math.isclose(dc.design_cop(7, 35), 6.30) and math.isclose(dc.design_cop(7, 55), 4.49)
    assert 4.49 < dc.design_cop(7, 45) < 6.30
    assert 3.0 <= dc.min_output_kw(8.0) <= 3.5            # turndown floor, not 1.8
    assert dc.min_output_kw(-10.0) <= 6.0
    p = Params(cop_model="design")
    assert core.q_min_for(8.0, 30.0, p) > 3.0 and core.q_min_for(8.0, 30.0, Params()) == 1.8
    # at 8 C a 2.5 kW load now cycles (below 3.2 kW floor), whereas the default 1.8 kW floor would not
    mild = core.simulate(p, mk(to=8.0), [20.8] * 48, dhw_starts=())
    base = core.simulate(Params(), mk(to=8.0), [20.8] * 48, dhw_starts=())
    assert mild.starts >= base.starts


def test_user_design_file():
    import json, os, tempfile
    import design_curve as dc
    ebla = json.load(open(pathlib.Path(__file__).resolve().parents[1] / "docs" / "data" / "ebla06e3v3_ecodesign.json"))
    c = dc.parse(ebla)
    assert math.isclose(c.w35[7][1], 6.30) and not c.estimated_w55
    # W35-only file: W55 estimated
    only35 = {"unit": "x", "points": {"W35": ebla["points"]["W35"]}}
    assert dc.parse(only35).estimated_w55
    for bad in ({}, {"points": {}}, {"points": {"W35": {"-7": {"pdh_kw": 6, "cop": 3}}}},
                {"points": {"W35": {"2": {"pdh_kw": 4, "cop": 4}, "7": {"pdh_kw": 4, "cop": 5}, "9": {"pdh_kw": 4, "cop": 5}, "12": {"pdh_kw": 4, "cop": 6}}}},
                {"points": {"W35": {"-7": {"pdh_kw": 6, "cop": 99}, "2": {"pdh_kw": 4, "cop": 4}, "7": {"pdh_kw": 4, "cop": 5}, "12": {"pdh_kw": 4, "cop": 6}}}}):
        try:
            dc.parse(bad)
            assert False, bad
        except dc.DesignDataError:
            pass
    d = tempfile.mkdtemp()
    f = os.path.join(d, "e.json")
    assert dc.load_user_file(f).startswith("built-in")
    other = json.loads(json.dumps(ebla))
    for t in other["points"]["W35"].values():
        t["pdh_kw"] *= 2
    json.dump(other, open(f, "w"))
    assert dc.load_user_file(f).startswith("user file")
    assert dc.min_output_kw(8.0) > 6.0                   # doubled capacities took effect
    open(f, "w").write("{nope")
    assert "ignored" in dc.load_user_file(f) and dc.active() is dc.BUILTIN


def test_design_json_text():
    import design_curve as dc
    txt = open(pathlib.Path(__file__).resolve().parents[1] / "docs" / "data" / "ebla06e3v3_ecodesign.json").read()
    assert dc.parse_json(txt).max_kw > 6
    try:
        dc.parse_json("{bad")
        assert False
    except dc.DesignDataError:
        pass
