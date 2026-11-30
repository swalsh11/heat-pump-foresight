"""AppDaemon wiring for heat-pump-foresight, PHASE 1: SHADOW MODE ONLY.

Every 30 minutes it gathers the weather forecast, Forecast.Solar totals,
dynamic prices and the current indoor/tank temperatures, runs the planner in
core.py, and PUBLISHES what it would do as sensors. It never writes to a
climate, number, select, switch or water-heater entity. The only service call
is the read-only weather forecast fetch. tests/test_core.py enforces that by
scanning this file.

Published sensors (all prefixed ``sensor.hpf_shadow_``):
  setpoint    state = room setpoint it would command now; attrs = schedule
  dhw         state = next DHW charge start (ISO) or "none"; attrs = all starts
  prediction  state = predicted indoor temp at horizon end; attrs = trajectory
  accuracy    state = 24 h-ahead RMSE (K) once outcomes exist; attrs = by lead
  status      state = ok / degraded reason; attrs = inputs used, saving estimate

Phase-2 gate evidence: each tick's predicted trajectory is scored against the
indoor temperature that actually happens (AccuracyTracker) and appended to a
JSONL log for offline analysis.
"""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import appdaemon.plugins.hass.hassapi as hass

try:
    import hpf_core as core
except ImportError:  # pragma: no cover - package-style import
    from . import hpf_core as core

PFX = "sensor.hpf_shadow_"
DEFAULTS = dict(
    indoor_entity="sensor.indoor_temp",
    outdoor_entity="sensor.outdoor_air_temp",
    tank_entity="sensor.dhw_temp",
    weather_entity="weather.home",
    price_entity="sensor.dynamic_price_series",
    pv_today_entity="sensor.energy_production_today",
    pv_tomorrow_entity="sensor.energy_production_tomorrow",
    # Calibration layer (docs/calibration.md): when the sibling package exists,
    # point these at its *_calibrated entities. Phase 1 only needs them for
    # reporting/COP fitting, the planner itself runs on temperatures.
    flow_scale_entity="input_number.probe_flow_rate_scale",
    log_path="/config/hpf_shadow.jsonl",
    horizon_slots=48,
    step_min=30,
    lat=53.3,
    lon=-6.3,
)


class HeatPumpForesight(hass.Hass):
    def initialize(self):
        self.cfg = {**DEFAULTS, **{k: v for k, v in self.args.items() if k in DEFAULTS}}
        overrides = self.args.get("model", {}) or {}
        self.params = replace(core.Params(), **{k: (tuple(v) if isinstance(v, list) else v)
                                                for k, v in overrides.items()})
        self.tracker = core.AccuracyTracker(step_min=self.cfg["step_min"])
        self.prev_setpoint = None
        self.log("heat-pump-foresight SHADOW mode starting (no actuator writes by design)")
        self.run_in(10, self._tick)
        now = self.datetime()
        first = now.replace(second=0, microsecond=0) + timedelta(minutes=(30 - now.minute % 30))
        self.run_every(self._tick, first, self.cfg["step_min"] * 60)

    # ------------------------------------------------------------------
    def _f(self, entity, attribute=None):
        try:
            v = self.get_state(entity, attribute=attribute)
            return None if v in (None, "unknown", "unavailable", "") else float(v)
        except (TypeError, ValueError):
            return None

    def _forecast(self):
        try:
            r = self.call_service("weather/get_forecasts", entity_id=self.cfg["weather_entity"],
                                  type="hourly", return_result=True)
            res = r.get("result", r) if isinstance(r, dict) else {}
            res = res.get("response", res)
            return res[self.cfg["weather_entity"]]["forecast"]
        except Exception as ex:  # fall back to the legacy attribute
            self.log(f"forecast service failed ({ex}); trying attribute", level="WARNING")
            return self.get_state(self.cfg["weather_entity"], attribute="forecast") or []

    def _gather(self, now_utc):
        c, step = self.cfg, self.cfg["step_min"]
        start = now_utc.replace(minute=(now_utc.minute // step) * step, second=0, microsecond=0)
        n = c["horizon_slots"]
        starts = core.slot_starts(start, step, n)
        issues = []

        fc = self._forecast()
        tp, wp, cp = [], [], []
        for row in fc:
            try:
                t = datetime.fromisoformat(str(row["datetime"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if row.get("temperature") is not None:
                tp.append((t, float(row["temperature"])))
            ws = row.get("wind_speed")
            if ws is not None:
                wp.append((t, core.ms_from_kmh(float(ws))))
            if row.get("cloud_coverage") is not None:
                cp.append((t, float(row["cloud_coverage"])))
        covered = max((t for t, _ in tp), default=start) - start
        if covered < timedelta(hours=20):
            issues.append(f"forecast only covers {covered.total_seconds() / 3600:.0f} h")
        to_now = self._f(c["outdoor_entity"])
        t_out = core.fill_missing(core.resample_hourly(tp, starts, step), to_now if to_now is not None else 8.0)
        wind = core.fill_missing(core.resample_hourly(wp, starts, step), 4.0)
        cloud = core.fill_missing(core.resample_hourly(cp, starts, step), 70.0)
        solar = [core.solar_index(s + timedelta(minutes=step / 2), cl, c["lat"], c["lon"])
                 for s, cl in zip(starts, cloud)]

        price_pts = core.parse_price_series(
            (self.get_state(c["price_entity"], attribute="series") or []))
        price = core.resample_hourly(price_pts, starts, step, step_fn=True)
        if sum(v is None for v in price) > 0:
            issues.append(f"price series missing for {sum(v is None for v in price)} of {n} slots (filled)")
        price = core.fill_missing(price, 30.0)

        local = core._DUBLIN
        today = start.astimezone(local).date()
        daily = {}
        for off, ent in ((0, c["pv_today_entity"]), (1, c["pv_tomorrow_entity"])):
            v = self._f(ent)
            if v is not None:
                daily[today + timedelta(days=off)] = v
        pv = core.pv_profile_kw(starts, step, daily, c["lat"], c["lon"])

        ti0 = self._f(c["indoor_entity"])
        tank0 = self._f(c["tank_entity"])
        if ti0 is None:
            return None, ["indoor temperature unavailable"]
        if tank0 is None:
            tank0 = 42.0
            issues.append("tank temperature unavailable (assumed 42)")
        inp = core.Inputs(start, step, t_out, wind, solar, pv, price, ti0, tank0)
        return inp, issues

    # ------------------------------------------------------------------
    def _tick(self, kwargs=None):
        now = datetime.now(timezone.utc)
        try:
            inp, issues = self._gather(now)
            if inp is None:
                self._publish_status("degraded: " + "; ".join(issues), {})
                return
            self.tracker.observe(now, inp.ti0)
            pl = core.plan(self.params, inp, self.prev_setpoint)
            self.prev_setpoint = pl.setpoints[0]
            self.tracker.record(inp.start, pl.sim.ti)
            self._publish(inp, pl, issues)
            self._log_jsonl(inp, pl)
        except Exception as ex:  # shadow mode must never take the app down
            self.log(f"tick failed: {ex!r}", level="ERROR")
            self._publish_status(f"error: {ex!r}"[:200], {})

    def _iso(self, inp, k):
        return (inp.start + timedelta(minutes=inp.step_min * k)).isoformat()

    def _publish(self, inp, pl, issues):
        sim = pl.sim
        sched = [[self._iso(inp, k), round(sp, 2)] for k, sp in enumerate(pl.setpoints)
                 if k == 0 or pl.setpoints[k] != pl.setpoints[k - 1]]
        self.set_state(PFX + "setpoint", state=round(pl.setpoints[0], 1), attributes={
            "unit_of_measurement": "°C", "friendly_name": "Foresight shadow setpoint",
            "shadow": True, "baseline_setpoint": pl.baseline_setpoint,
            "changes": sched, "n_changes": pl.n_setpoint_changes})
        starts = [self._iso(inp, k) for k in pl.dhw_starts]
        self.set_state(PFX + "dhw", state=starts[0] if starts else "none", attributes={
            "friendly_name": "Foresight shadow DHW charge", "shadow": True,
            "starts": starts, "tank_min_pred": round(min(sim.tank), 1),
            "baseline_starts": [self._iso(inp, k) for k in pl.baseline.dhw_starts]})
        hourly = [round(v, 2) for v in sim.ti[1::2]]
        self.set_state(PFX + "prediction", state=round(sim.ti[-1], 2), attributes={
            "unit_of_measurement": "°C", "friendly_name": "Foresight predicted indoor temp",
            "start": inp.start.isoformat(), "hourly_ti": hourly,
            "min_ti": round(min(sim.ti), 2), "max_ti": round(max(sim.ti), 2)})
        summ = self.tracker.summary()
        self.set_state(PFX + "accuracy", state=summ.get("rmse_24h") if summ.get("rmse_24h") is not None else "n/a",
                       attributes={"unit_of_measurement": "K", "friendly_name": "Foresight 24 h prediction RMSE", **summ})
        self._publish_status("ok" if not issues else "ok: " + "; ".join(issues), {
            "saving_c_vs_baseline": round(pl.saving_c, 1),
            "plan_cost_c": round(sim.cost_c, 1), "baseline_cost_c": round(pl.baseline.cost_c, 1),
            "plan_starts": sim.starts, "baseline_starts": pl.baseline.starts,
            "plan_kwh": round(sim.energy_kwh, 2), "baseline_kwh": round(pl.baseline.energy_kwh, 2),
            "ti_now": inp.ti0, "tank_now": inp.tank0,
            "calibration": "calibrated" if self._f(self.cfg["flow_scale_entity"]) is not None else "raw"})

    def _publish_status(self, state, attrs):
        self.set_state(PFX + "status", state=state[:250], attributes={
            "friendly_name": "Foresight shadow status", "shadow": True,
            "updated": datetime.now(timezone.utc).isoformat(), **attrs})

    def _log_jsonl(self, inp, pl):
        try:
            with open(self.cfg["log_path"], "a") as fh:
                fh.write(json.dumps({
                    "ts": inp.start.isoformat(), "ti0": inp.ti0, "tank0": inp.tank0,
                    "pred_ti": [round(v, 2) for v in pl.sim.ti],
                    "setpoints": [round(v, 2) for v in pl.setpoints],
                    "dhw_starts": pl.dhw_starts, "saving_c": round(pl.saving_c, 1),
                    "t_out": [round(v, 1) for v in inp.t_out],
                    "price_c": [round(v, 2) for v in inp.price_c]}) + "\n")
        except OSError as ex:
            self.log(f"log write failed: {ex}", level="WARNING")
