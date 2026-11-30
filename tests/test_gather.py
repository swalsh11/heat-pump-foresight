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
