"""Smoke-test the AppDaemon wiring against a fake hass API, offline."""
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "apps" / "heat_pump_foresight"))


class FakeHass:
    def __init__(self):
        self.args = {"log_path": "/nonexistent/dir/x.jsonl"}
        self.states = {}
        self.attrs = {}
        self.published = {}
        self.service_calls = []

    def get_state(self, entity, attribute=None):
        if attribute:
            return self.attrs.get((entity, attribute))
        return self.states.get(entity)

    def set_state(self, entity, state=None, attributes=None):
        self.published[entity] = (state, attributes)

    def call_service(self, name, **kw):
        self.service_calls.append((name, kw))
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        fc = [{"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": 7.0 + (h % 12) * 0.3,
               "wind_speed": 20.0, "cloud_coverage": 80.0} for h in range(24)]
        return {"result": {"response": {"weather.home": {"forecast": fc}}}}

    def log(self, *a, **k):
        pass


def _load():
    mod = types.ModuleType("appdaemon.plugins.hass.hassapi")
    mod.Hass = FakeHass
    for name in ("appdaemon", "appdaemon.plugins", "appdaemon.plugins.hass"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["appdaemon.plugins.hass.hassapi"] = mod
    sys.modules["appdaemon.plugins.hass"].hassapi = mod
    import importlib
    import foresight
    return importlib.reload(foresight)


def test_tick_publishes_shadow_sensors_and_only_reads():
    fs = _load()
    app = fs.HeatPumpForesight()
    app.cfg = dict(fs.DEFAULTS, log_path="/nonexistent/dir/x.jsonl")
    app.params = fs.core.Params()
    app.tracker = fs.core.AccuracyTracker()
    app.prev_setpoint = None
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    app.states.update({"sensor.indoor_temp": "20.6", "sensor.outdoor_air_temp": "8.0",
                       "sensor.dhw_temp": "41.0", "sensor.energy_production_today": "2.0",
                       "sensor.energy_production_tomorrow": "3.0"})
    app.attrs[("sensor.dynamic_price_series", "series")] = [
        {"t": (now + timedelta(hours=h)).isoformat(), "c": 12.0 + (h % 24)} for h in range(-1, 30)]
    app._tick()
    assert app.published["sensor.hpf_shadow_status"][0].startswith("ok")
    for s in ("setpoint", "dhw", "prediction", "accuracy"):
        assert "sensor.hpf_shadow_" + s in app.published
    assert all(e.startswith("sensor.hpf_shadow_") for e in app.published)   # writes only its own sensors
    assert [c[0] for c in app.service_calls] == ["weather/get_forecasts"]
    assert 18.0 < app.published["sensor.hpf_shadow_prediction"][0] < 23.0


def test_missing_indoor_temp_degrades_gracefully():
    fs = _load()
    app = fs.HeatPumpForesight()
    app.cfg = dict(fs.DEFAULTS)
    app.params = fs.core.Params()
    app.tracker = fs.core.AccuracyTracker()
    app.prev_setpoint = None
    app._tick()
    assert app.published["sensor.hpf_shadow_status"][0].startswith("degraded")
