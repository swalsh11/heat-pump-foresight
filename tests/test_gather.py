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


def test_fixed_tariff_matches_bill_bands():
    g = _load("gather")
    core = _load("hpf_core")
    # 2026-12-01 is winter: Dublin == UTC. Hours 00..23 local.
    starts = [datetime(2026, 12, 1, h, 0, tzinfo=timezone.utc) for h in range(24)]
    p = g.fixed_price_c(starts, 0.30, 0.40, 0.20, 10.0, 9.0)
    assert round(p[3], 2) == 19.62    # night
    assert round(p[12], 2) == 29.43   # day
    assert round(p[17], 2) == 39.24   # peak
    assert round(p[18], 2) == 39.24
    assert round(p[19], 2) == 29.43   # peak ends 19:00
    assert round(p[23], 2) == 19.62   # night starts 23:00
    assert round(p[7], 2) == 19.62 and round(p[8], 2) == 29.43


def test_build_inputs_uses_fixed_tariff():
    g = _load("gather")
    now = datetime(2026, 12, 1, 12, 5, tzinfo=timezone.utc)
    fc = _forecast(now)
    inp, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, fc, [], "20.5", "9", "40", None, None,
                            fixed_tariff=(0.30, 0.40, 0.20, 10.0, 9.0))
    assert round(inp.price_c[0], 2) == 29.43


def _series(now, fn):
    base = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    return [{"t": (base + timedelta(hours=h)).isoformat(), "c": fn((base + timedelta(hours=h)).hour)} for h in range(60)]


def test_dynamic_shadow_compare_and_missing():
    g = _load("gather")
    tc = _load("tariff_compare")
    core = _load("hpf_core")
    now = datetime(2026, 12, 1, 12, 5, tzinfo=timezone.utc)
    inp, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", None, None,
                            fixed_tariff=(0.30, 0.40, 0.20, 10.0, 9.0))
    p = core.Params()
    pl = core.plan(p, inp)
    cheap_night = _series(now, lambda h: 5.0 if (h >= 23 or h < 7) else 28.0)
    r = tc.compare(p, inp, pl, cheap_night)
    assert r is not None and r["dynamic_avg_c"] < r["fixed_avg_c"]
    assert r["dynamic_objective_c"] <= r["switch_only_objective_c"] + 1e-6   # optimising can only help the objective
    assert tc.compare(p, inp, pl, []) is None                          # no series: no comparison


def test_manual_rates_and_custom_windows():
    g = _load("gather")
    fixed, export = g.manual_tariff({"m_rate_day": 0.30, "m_rate_peak": 0.40, "m_rate_night": 0.20,
                                     "m_discount_pct": 10, "m_vat_pct": 9, "m_export_eur": 0.12,
                                     "m_night_start_h": 22, "m_night_end_h": 6,
                                     "m_peak_start_h": 16, "m_peak_end_h": 20})
    assert export == 0.12 and fixed[5] == (22, 6) and fixed[6] == (16, 20)
    starts = [datetime(2026, 12, 1, h, 0, tzinfo=timezone.utc) for h in (5, 12, 16, 19, 22)]
    p = g.fixed_price_c(starts, *fixed)
    assert [round(x, 2) for x in p] == [19.62, 29.43, 39.24, 39.24, 19.62]
    d, e = g.manual_tariff({})          # placeholders when nothing is set
    assert d[0] == 0.30 and e == 0.15


def test_space_peak_as_night_prices_heating_only():
    g = _load("gather")
    core = _load("hpf_core")
    now = datetime(2026, 12, 1, 12, 5, tzinfo=timezone.utc)
    fixed = (0.30, 0.40, 0.20, 10.0, 9.0)
    inp, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", None, None,
                            fixed_tariff=fixed, space_peak_as_night=True)
    starts = core.slot_starts(inp.start, 30, 48)
    for s, pc, ps in zip(starts, inp.price_c, inp.price_space_c):
        if 17 <= s.hour < 19:
            assert round(pc, 2) == 39.24 and round(ps, 2) == 19.62      # DHW pays peak, heating pays night
        else:
            assert abs(pc - ps) < 1e-9
    off, _ = g.build_inputs(now, 30, 48, 53.3, -6.3, _forecast(now), [], "20.5", "9", "40", None, None, fixed_tariff=fixed)
    assert off.price_space_c is None


def test_simulate_costs_heating_at_space_price():
    core = _load("hpf_core")
    p = core.Params()
    n = 8
    base = dict(start=datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc), step_min=30, t_out=[2.0] * n, wind_ms=[3.0] * n,
                solar_idx=[0.0] * n, pv_kw=[0.0] * n, ti0=19.0, tank0=50.0)
    hi = core.Inputs(price_c=[40.0] * n, **base)
    lo = core.Inputs(price_c=[40.0] * n, price_space_c=[20.0] * n, **base)
    a = core.simulate(p, hi, [20.8] * n, [])
    b = core.simulate(p, lo, [20.8] * n, [])
    assert b.energy_kwh == a.energy_kwh and b.cost_c < a.cost_c
    assert abs(b.cost_c - a.cost_c / 2) < 1e-6          # no DHW charge here, so heating cost halves exactly
