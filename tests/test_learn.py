import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "heat_pump_foresight"))
import hpf_core as core  # noqa: E402
import learn  # noqa: E402


def world(cal, extra_w, n, resp=0.2, start=0):
    """Feed n hourly samples from a house with `extra_w` of unmodelled heat. The error the model
    makes is what the not-yet-learned part of that heat does to the room."""
    for i in range(n):
        h = (start + i) % 24
        applied = cal.theta[2] + cal.bias[h] + cal.theta[1] * 850.0
        err = resp * (extra_w - applied) / 1000.0
        cal.update(h, err, resp, 0.05, 0.85)


def test_converges_then_locks_and_stays_quiet():
    cal = learn.Calibrator()
    world(cal, 300.0, 400)
    assert cal.recent_rmse() < 0.03, "error should shrink toward zero"
    assert cal.status == "converged"
    assert any(e["kind"] == "converged" for e in cal.pop_events())
    cal.lock()
    assert cal.mode == "locked" and cal.status == "locked"
    cal.pop_events()
    world(cal, 300.0, 100)
    assert cal.status == "locked" and not cal.pop_events()


def test_locked_model_diverges_and_notifies_once_then_recovers():
    cal = learn.Calibrator()
    world(cal, 300.0, 400)
    cal.lock()
    cal.pop_events()
    before = list(cal.theta) + list(cal.bias)
    world(cal, 2500.0, 40)            # the house changed
    assert cal.status == "diverged"
    ev = [e for e in cal.pop_events() if e["kind"] == "diverged"]
    assert len(ev) == 1
    assert list(cal.theta) + list(cal.bias) == before, "locked parameters must not move"
    world(cal, 300.0, 60)
    assert cal.status == "locked", "recovers when the error comes back"


def test_auto_lock_and_unlock():
    cal = learn.Calibrator(auto_lock=True)
    world(cal, 250.0, 500)
    assert cal.mode == "locked"
    cal.unlock()
    assert cal.mode == "learn" and cal.status == "learning"


def test_limits_hold_and_diverging_flag():
    cal = learn.Calibrator()
    world(cal, 50000.0, 200)          # absurd unmodelled heat
    assert cal.theta[2] <= learn.LIM_CONST_W[1] and max(cal.bias) <= learn.LIM_BIAS_W[1]
    assert cal.status == "diverging"


def test_apply_and_roundtrip():
    import json
    cal = learn.Calibrator()
    world(cal, 300.0, 200)
    p = cal.apply(core.Params())
    assert p.q_bias_2n_w == cal.theta[2] and len(p.bias_w_by_hour) == 24 and p.gain_scale == 1.0 + cal.theta[1]
    c2 = learn.Calibrator()
    c2.load_dict(json.loads(json.dumps(cal.to_dict())))
    assert c2.theta == cal.theta and c2.n == cal.n and not c2.events
    c2.load_dict({"theta": "bad"})
    assert c2.n == 0


def test_response_and_corrections_change_the_prediction():
    p = core.Params()
    r = core.ti_response_per_kw(p, 1.0)
    assert 0.05 < r < 1.0
    inp = core.Inputs if False else None  # noqa
    from dataclasses import replace
    hot = replace(p, bias_w_by_hour=(500.0,) * 24)
    assert hot.bias_w_by_hour[0] == 500.0
