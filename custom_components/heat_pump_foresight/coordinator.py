"""Coordinator: gathers inputs, runs the planner, scores predictions. SHADOW ONLY."""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import design_curve
from . import hpf_core as core
from .const import (CONF_AUTO_LOCK, CONF_GLAZING, CONF_GLAZING_G, CONF_NOTIFY, CONF_FLOW_SCALE, CONF_INDOOR, CONF_LAT, CONF_LON, CONF_OUTDOOR, CONF_PRICE, CONF_PV_TODAY,
                    CONF_PV_TOMORROW, CONF_SCHED_MODE, CONF_SCHED_TEXT, CONF_SETPOINT, SCHED_TYPED, CONF_TANK, CONF_TARIFF, CONF_WEATHER, DEFAULTS, HORIZON_SLOTS, LOG_FILE,
                    STEP_MIN, TARIFF_MANUAL, CONF_BER_HLI, CONF_FLOOR_AREA, CONF_GAINS, CONF_HEAT_POWER, CONF_UA_PRIOR, CONF_HIST_EXTRA, CONF_GAINS_ENTITY, CONF_LOSS_EVENTS, CONF_HIST_OUT_EXTRA)
from . import heatloss as hl
from . import learn
from . import schedule as sched
from .gather import _f as _num, build_inputs, manual_tariff, parse_gains, parse_glazing
from .tariff_compare import compare

_LOGGER = logging.getLogger(__name__)


class ForesightCoordinator(DataUpdateCoordinator[dict]):
    """Shadow-mode planner. The only service call it makes is the read-only
    weather forecast fetch; it never writes to any climate/number/select/switch."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name="Heat Pump Foresight",
                         update_interval=timedelta(minutes=STEP_MIN))
        self.cfg = {**DEFAULTS, **entry.data, **entry.options}
        self.params = core.Params()
        self.design_status = "built-in"
        self.params_base = self.params
        self.tracker = core.AccuracyTracker(step_min=STEP_MIN)
        self.prev_setpoint: float | None = None
        self.log_path = hass.config.path(LOG_FILE)
        self.learner = sched.ScheduleLearner()
        self._store = Store(hass, 1, "heat_pump_foresight_schedule")
        self._sched_loaded = False
        self._hl_store = Store(hass, 1, "heat_pump_foresight_heatloss")
        self._hl_days: list = []
        self._hl_loaded = False
        self._hl_last: str | None = None
        self._hl_out: tuple = (None, {"reason": "not computed yet"})
        self._acc_store = Store(hass, 1, "heat_pump_foresight_accuracy")
        self._acc_loaded = False
        self.cal = learn.Calibrator(auto_lock=bool(self.cfg.get(CONF_AUTO_LOCK)))
        self._cal_store = Store(hass, 1, "heat_pump_foresight_calibration")
        self._mass_store = Store(hass, 1, "heat_pump_foresight_mass")
        self.tm: float | None = None            # fabric (mass) node temperature estimate
        self._mass_prev: tuple | None = None    # (ta, to, utc timestamp) at the last update

    def _setpoint(self):
        ent = self.cfg.get(CONF_SETPOINT)
        st = self.hass.states.get(ent) if ent else None
        if st is None:
            return None
        raw = st.attributes.get("temperature") if ent.startswith("climate.") else st.state
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    async def _load_schedule(self) -> None:
        self._sched_loaded = True
        data = await self._store.async_load()
        self.learner = sched.ScheduleLearner(data)
        if self.learner.coverage() >= 0.5:
            return
        # Bootstrap from the recorder so learning does not start from nothing.
        ent = self.cfg.get(CONF_SETPOINT)
        try:
            from homeassistant.components.recorder import get_instance, history
            end = dt_util.utcnow()
            start = end - timedelta(days=14)

            def job():
                res = history.get_significant_states(self.hass, start, end, [ent], include_start_time_state=True,
                                                     significant_changes_only=False, minimal_response=False,
                                                     no_attributes=False)
                return res.get(ent, [])

            states = await get_instance(self.hass).async_add_executor_job(job)
            pts = []
            for st in states:
                raw = st.attributes.get("temperature") if ent.startswith("climate.") else st.state
                try:
                    pts.append((st.last_updated, float(raw)))
                except (TypeError, ValueError):
                    pass
            self.learner.observe_many(sched.grid_from_states(pts, start, end, dt_util.DEFAULT_TIME_ZONE))
            _LOGGER.info("schedule bootstrapped from %d recorder states (coverage %.0f%%)", len(pts),
                         100 * self.learner.coverage())
        except Exception as ex:  # noqa: BLE001 - learning must never block planning
            _LOGGER.warning("schedule bootstrap from history failed: %s", ex)

    def _schedule_baseline(self, now_utc, n: int):
        """-> (setpoint_base or None, label, attrs). Typed wins; learned otherwise."""
        tz = dt_util.DEFAULT_TIME_ZONE
        starts = core.slot_starts(now_utc.replace(minute=(now_utc.minute // STEP_MIN) * STEP_MIN, second=0, microsecond=0),
                                  STEP_MIN, n)
        attrs: dict = {"mode": self.cfg.get(CONF_SCHED_MODE)}
        typed = None
        if self.cfg.get(CONF_SCHED_MODE) == SCHED_TYPED:
            try:
                typed = sched.parse_text(self.cfg.get(CONF_SCHED_TEXT) or "")
            except ValueError as ex:
                attrs["error"] = str(ex)
                return None, f"typed schedule invalid: {ex}", attrs
        base = sched.baseline_for(starts, typed, None if typed else self.learner, tz)
        attrs.update({"observations": self.learner.n_obs, "coverage": round(self.learner.coverage(), 2),
                      "next_24h": ([round(v, 1) for v in base[::2]] if base else None),
                      "current_setpoint": self._setpoint()})
        if base is None:
            return None, "flat (no schedule learned yet)", attrs
        return base, ("typed" if typed else f"learned ({self.learner.n_obs} obs)"), attrs

    async def _history_series(self, entity: str, days: int = 14):
        """Recorder history of a numeric entity as a 30 minute hold-last grid [(time, value)]; [] on failure."""
        try:
            from homeassistant.components.recorder import get_instance, history
            end = dt_util.utcnow()
            start = end - timedelta(days=days)

            def job():
                return history.get_significant_states(self.hass, start, end, [entity], include_start_time_state=True,
                                                      significant_changes_only=False, minimal_response=False,
                                                      no_attributes=True).get(entity, [])

            states = await get_instance(self.hass).async_add_executor_job(job)
            pts = []
            for st in states:
                try:
                    pts.append((st.last_updated if hasattr(st, "last_updated") and st.last_updated else
                                dt_util.parse_datetime(st["last_changed"]), float(st.state if hasattr(st, "state") else st["state"])))
                except (TypeError, ValueError, KeyError):
                    pass
            return sched.grid_from_states(pts, start, end)
        except Exception as ex:  # noqa: BLE001
            _LOGGER.warning("history for %s unavailable: %s", entity, ex)
            return []

    async def _update_mass(self, now, ta, to) -> None:
        """Keep the fabric-node temperature estimate current from the air and outdoor readings."""
        if ta is None or to is None:
            return
        ts = now.timestamp()
        if self.tm is None:
            saved = await self._mass_store.async_load()
            if saved and ts - saved.get("ts", 0) < 6 * 3600:
                self.tm, self._mass_prev = saved["tm"], (saved["ta"], saved["to"], saved["ts"])
            else:
                a_grid = await self._history_series(self.cfg[CONF_INDOOR])
                o_grid = await self._history_series(self.cfg[CONF_OUTDOOR])
                n = min(len(a_grid), len(o_grid))
                if n >= 48:
                    a_v = [v for _, v in a_grid[:n]]
                    o_v = [v for _, v in o_grid[:n]]
                    first_a = next((v for v in a_v if v is not None), ta)
                    first_o = next((v for v in o_v if v is not None), to)
                    la, lo = first_a, first_o
                    for i in range(n):
                        la = a_v[i] if a_v[i] is not None else la
                        lo = o_v[i] if o_v[i] is not None else lo
                        a_v[i], o_v[i] = la, lo
                    self.tm = core.track_mass(self.params, a_v, o_v, STEP_MIN / 60.0)[-1]
                    _LOGGER.info("fabric temperature bootstrapped from %d history slots: %.2f C", n, self.tm)
                else:
                    self.tm = core.mass_steady(self.params, ta, to)
                self._mass_prev = (ta, to, ts)
        else:
            pa, po, pt = self._mass_prev
            dt_h = (ts - pt) / 3600.0
            if 0 < dt_h <= 3.0:
                self.tm = core.advance_mass(self.params, self.tm, pa, ta, po, to, dt_h)
            elif dt_h > 3.0:      # long gap: fall back to the equilibrium guess
                self.tm = core.mass_steady(self.params, ta, to)
            self._mass_prev = (ta, to, ts)
        await self._mass_store.async_save({"tm": self.tm, "ta": ta, "to": to, "ts": ts})

    async def _update_heat_loss(self) -> None:
        """Once a day: rebuild daily energy balances from long-term statistics and update the loss curve."""
        today = dt_util.now().date().isoformat()
        if not self._hl_loaded:
            saved = await self._hl_store.async_load()
            self._hl_days = list((saved or {}).get("days", []))
            self._hl_sig = (saved or {}).get("sig")
            self._hl_loaded = True
        extra_ids = [x.strip() for x in (self.cfg.get(CONF_HIST_EXTRA) or "").split(",") if x.strip()]
        sig = "|".join([self.cfg[CONF_INDOOR], *extra_ids, self.cfg[CONF_OUTDOOR], self.cfg.get(CONF_HIST_OUT_EXTRA) or "", self.cfg[CONF_HEAT_POWER],
                        self.cfg[CONF_TANK], ",".join(f"{x:.0f}" for x in self.params_base.internal_gain_w_by_hour),
                        ",".join(f"{a:.0f}:{w:.2f}" for a, w in self.params_base.solar_faces), f"{self.params_base.k_solar_2n_w:.0f}"])
        if getattr(self, "_hl_sig", None) != sig:     # inputs changed: the old daily balances no longer apply, rebuild
            if self._hl_days:
                _LOGGER.info("heat-loss inputs changed: rebuilding the daily history")
            self._hl_days, self._hl_last, self._hl_sig = [], None, sig
        if self._hl_last == today:
            return
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
            extra = [x.strip() for x in (self.cfg.get(CONF_HIST_EXTRA) or "").split(",") if x.strip()]
            room_ids = [self.cfg[CONF_INDOOR], *extra]
            out_ids = [self.cfg[CONF_OUTDOOR], *[x.strip() for x in (self.cfg.get(CONF_HIST_OUT_EXTRA) or "").split(",") if x.strip()]]
            ids = [*room_ids, *out_ids, self.cfg[CONF_HEAT_POWER], self.cfg[CONF_TANK]]
            end = dt_util.utcnow()
            start = end - timedelta(days=(1500 if not self._hl_days else 6))
            tz = dt_util.DEFAULT_TIME_ZONE
            lat = self.cfg.get(CONF_LAT) or self.hass.config.latitude
            lon = self.cfg.get(CONF_LON) or self.hass.config.longitude
            prior = float(self.cfg.get(CONF_UA_PRIOR) or hl.PRIOR_W_PER_K)
            params = self.params_base

            def job():
                res = statistics_during_period(self.hass, start, end, set(ids), "hour", None, {"mean"})

                def series(names):
                    out = {}
                    for name in names:
                        for row in res.get(name, []):
                            m = row.get("mean")
                            t = row.get("start")
                            if m is None or t is None:
                                continue
                            t = t.timestamp() if hasattr(t, "timestamp") else (t / 1000.0 if t > 1e11 else t)
                            out.setdefault(int(t // 3600), m)
                    return out

                sr, so = series(room_ids), series(out_ids)
                sp_, st_ = series([self.cfg[CONF_HEAT_POWER]]), series([self.cfg[CONF_TANK]])

                def first(d):
                    return datetime.fromtimestamp(min(d) * 3600, timezone.utc).date().isoformat() if d else "none"

                new = hl.build_days(sr, so, sp_, st_, params, lat, lon, tz)
                _LOGGER.warning("heat-loss history: room %d h from %s, outdoor %d h from %s, heat %d h from %s, tank %d h -> %d days "
                             "(%s)", len(sr), first(sr), len(so), first(so), len(sp_), first(sp_), len(st_), len(new),
                             ", ".join(f"{k}:{len(v)}" for k, v in res.items()))
                return new

            new = await get_instance(self.hass).async_add_executor_job(job)
            self._hl_days = hl.merge(self._hl_days, new)
            await self._hl_store.async_save({"days": self._hl_days, "sig": sig})
            est = hl.estimate(self._hl_days, today, prior=prior)
            ber = core.ber_ua_w_per_k(self.params)
            est["ber_ua_w_per_k"] = round(ber, 1)
            est["over_ber"] = round(est["ua_w_per_k"] / max(1.0, ber), 2)
            est["loss_kwh_last_365d"] = hl.annual_loss_kwh(self._hl_days, est["bins"], today)
            est["recent_days"] = [[r["d"], r["ua"], r["ok"]] for r in self._hl_days[-10:]]
            try:
                est["events"] = [hl.compare_event(self._hl_days, d_, lab) for d_, lab in
                                 hl.parse_events(self.cfg.get(CONF_LOSS_EVENTS) or "")]
            except ValueError as ex:
                est["events"] = [{"error": str(ex)}]
            est["method"] = ("daily balance: heat to space + useful gains - stored energy change over (room-outdoor) x 24 h; "
                             "starts at the prior, fades old days (half-life 2 years)")
            self._hl_out = (est["ua_w_per_k"], est)
            self._hl_last = today
        except Exception as ex:  # noqa: BLE001 - the estimator must never break the planner
            _LOGGER.warning("heat-loss estimate failed: %s", ex)
            self._hl_out = (None, {"reason": f"failed: {ex}"[:200]})

    @callback
    def _retry(self, _now) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    def _state(self, key: str) -> Any:
        ent = self.cfg.get(key)
        st = self.hass.states.get(ent) if ent else None
        return st.state if st else None

    async def _forecast(self) -> list:
        ent = self.cfg[CONF_WEATHER]
        try:
            res = await self.hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": ent, "type": "hourly"},
                blocking=True, return_response=True)
            return (res or {}).get(ent, {}).get("forecast", [])
        except Exception as ex:  # noqa: BLE001
            _LOGGER.warning("forecast fetch failed for %s: %s", ent, ex)
            return []

    async def _async_update_data(self) -> dict:
        now = datetime.now(timezone.utc)
        price_state = self.hass.states.get(self.cfg[CONF_PRICE])
        series = (price_state.attributes.get("series") if price_state else None) or []
        forecast = await self._forecast()
        if getattr(self, "_design_path", None) is None:
            self._design_path = self.hass.config.path("heat_pump_foresight", "ecodesign.json")
            txt = (self.cfg.get("design_json") or "").strip()
            if txt:
                try:
                    c = design_curve.set_active(design_curve.parse_json(txt))
                    self.design_status = f"user file: {c.name} (from Configure > Design data)"
                except design_curve.DesignDataError as ex:
                    design_curve.set_active(None)
                    self.design_status = f"built-in (ignored Configure > Design data: {ex})"
            else:
                self.design_status = await self.hass.async_add_executor_job(design_curve.load_user_file, self._design_path)
            _LOGGER.info("design curve: %s", self.design_status)
        if not self._sched_loaded:
            await self._load_schedule()
        if self.cfg.get(CONF_SCHED_MODE) != SCHED_TYPED:
            self.learner.observe(dt_util.now(), self._setpoint())
            await self._store.async_save(self.learner.to_dict())
        sp_base, sched_label, sched_attrs = self._schedule_baseline(now, HORIZON_SLOTS)
        tariff, exp = None, None
        mode = self.cfg.get(CONF_TARIFF)
        if mode != "price_series":            # "manual" (and any older value) = typed effective prices
            tariff, exp = manual_tariff(self.cfg)
        try:
            gains = parse_gains(self.cfg.get(CONF_GAINS) or "")
        except ValueError as ex:
            _LOGGER.warning("internal gains setting ignored: %s", ex)
            gains = parse_gains("")
        gains_src = "typed" if (self.cfg.get(CONF_GAINS) or "").strip() else "default"
        gent = self.cfg.get(CONF_GAINS_ENTITY)
        gst = self.hass.states.get(gent) if gent else None
        arr = gst.attributes.get("profile_w_by_hour") if gst is not None else None
        if isinstance(arr, (list, tuple)) and len(arr) == 24:
            try:
                gains, gains_src = tuple(float(x) for x in arr), "sensor"
            except (TypeError, ValueError):
                pass
        self._gains_src = gains_src
        self.params = replace(core.Params(), internal_gain_w_by_hour=gains,
                              ber_hli_w_per_k_m2=float(self.cfg.get(CONF_BER_HLI) or 2.0),
                              floor_area_m2=float(self.cfg.get(CONF_FLOOR_AREA) or 100.0),
                              # a valid user ecodesign file switches the planner to the manufacturer curve
                              cop_model="design" if self.design_status.startswith("user file") else "carnot",
                              **({"export_c_per_kwh": exp} if exp is not None else {}))
        try:
            faces, k_sol = parse_glazing(self.cfg.get(CONF_GLAZING) or "", float(self.cfg.get(CONF_GLAZING_G) or 0.38))
        except ValueError as ex:
            _LOGGER.warning("glazing setting ignored: %s", ex)
            faces, k_sol = None, None
        if faces:
            self.params = replace(self.params, solar_faces=faces, k_solar_2n_w=k_sol)
        self.params_base = self.params          # before learned corrections: the heat-loss estimator must not chase them
        self.params = self.cal.apply(self.params)
        await self._update_heat_loss()
        await self._update_mass(now, _num(self._state(CONF_INDOOR)), _num(self._state(CONF_OUTDOOR)))
        inp, issues = build_inputs(
            now, STEP_MIN, HORIZON_SLOTS,
            self.cfg.get(CONF_LAT) or self.hass.config.latitude,
            self.cfg.get(CONF_LON) or self.hass.config.longitude,
            forecast, series,
            self._state(CONF_INDOOR), self._state(CONF_OUTDOOR), self._state(CONF_TANK),
            self._state(CONF_PV_TODAY), self._state(CONF_PV_TOMORROW), tariff, sp_base, self.tm,
            faces=self.params.solar_faces)
        if inp is None:
            # Inputs are often not ready right after a restart: retry in a minute, not in 30.
            async_call_later(self.hass, 60, self._retry)
            return {"status": "degraded: " + "; ".join(issues), "attrs": {}}
        if not self._acc_loaded:
            self._acc_loaded = True
            saved_acc = await self._acc_store.async_load()
            if saved_acc:
                self.tracker.load_dict(saved_acc)
            saved_cal = await self._cal_store.async_load()
            if saved_cal:
                self.cal.load_dict(saved_cal)
                self.cal.auto_lock = bool(self.cfg.get(CONF_AUTO_LOCK))
        self.tracker.observe(now, inp.ti0)
        for s_ in self.tracker.scored:
            self.cal.update(s_["hour"], s_["err"], s_["resp"], s_["solar"], s_["gain_kw"])
        if self.tracker.scored:
            await self._cal_store.async_save(self.cal.to_dict())
        await self._handle_learning_events()
        pl = await self.hass.async_add_executor_job(core.plan, self.params, inp, self.prev_setpoint)
        self.prev_setpoint = pl.setpoints[0]
        # Shadow mode: the house follows the real schedule, not the plan, so the
        # prediction to score is the baseline trajectory. Scoring the plan's
        # (colder) trajectory against the real room made a false -0.6 K bias.
        n2 = min(2, len(inp.solar_idx))
        h0 = core._local_hour(inp.start, 0, inp.step_min)
        self.tracker.record(inp.start, pl.baseline.ti, {
            "hour": h0, "solar": sum(inp.solar_idx[:n2]) / n2,
            "gain_kw": sum(self.params.internal_gain_w_by_hour[core._local_hour(inp.start, k, inp.step_min)]
                           for k in range(n2)) / n2 / 1000.0,
            "resp": core.ti_response_per_kw(self.params, 1.0, inp.step_min)})
        await self._acc_store.async_save(self.tracker.to_dict())
        cmp = None
        try:
            cmp = await self.hass.async_add_executor_job(compare, self.params, inp, pl, series)
        except Exception as ex:  # noqa: BLE001 - the shadow comparison must never break the main plan
            _LOGGER.warning("dynamic tariff comparison failed: %s", ex)
        await self.hass.async_add_executor_job(self._log_jsonl, inp, pl, cmp)

        def iso(k: int) -> str:
            return (inp.start + timedelta(minutes=inp.step_min * k)).isoformat()

        sim = pl.sim
        sched = [[iso(k), round(sp, 2)] for k, sp in enumerate(pl.setpoints)
                 if k == 0 or pl.setpoints[k] != pl.setpoints[k - 1]]
        starts = [iso(k) for k in pl.dhw_starts]
        summ = self.tracker.summary()
        flow_ent = self.cfg.get(CONF_FLOW_SCALE)
        calibrated = bool(flow_ent and self._state(CONF_FLOW_SCALE) not in (None, "unknown", "unavailable"))
        return {
            "status": "ok" if not issues else "ok: " + "; ".join(issues),
            "setpoint": (round(pl.setpoints[0], 1), {
                "baseline_setpoint": pl.baseline_setpoint, "changes": sched,
                "n_changes": pl.n_setpoint_changes}),
            "dhw": (starts[0] if starts else "none", {
                "starts": starts, "tank_min_pred": round(min(sim.tank), 1),
                "baseline_starts": [iso(k) for k in pl.baseline.dhw_starts]}),
            "prediction": (round(sim.ti[-1], 2), {
                "start": inp.start.isoformat(), "hourly_ti": [round(v, 2) for v in sim.ti[1::2]],
                "min_ti": round(min(sim.ti), 2), "max_ti": round(max(sim.ti), 2)}),
            "schedule": (sched_label, sched_attrs),
            "heat_loss": self._hl_out,
            "learning": (self.cal.status, self.cal.summary()),
            "tariff_compare": ((cmp["saving_c"], {"basis": "dynamic series assumed all-in c/kWh; bill stays fixed", **cmp})
                               if cmp else (None, {"reason": "dynamic price series missing or incomplete"})),
            "accuracy": (summ.get("rmse_24h") if summ.get("rmse_24h") is not None else None, dict(summ)),
            "attrs": {
                "saving_c_vs_baseline": round(pl.saving_c, 1), "plan_cost_c": round(sim.cost_c, 1),
                "baseline_cost_c": round(pl.baseline.cost_c, 1),
                "saving_space_c": round(pl.baseline.cost_space_c - sim.cost_space_c, 1),
                "saving_dhw_c": round(pl.baseline.cost_dhw_c - sim.cost_dhw_c, 1),
                "plan_dhw_starts": len(sim.dhw_starts), "baseline_dhw_starts": len(pl.baseline.dhw_starts),
                "plan_space_cycles": sim.space_cycles, "baseline_space_cycles": pl.baseline.space_cycles,
                "plan_starts": sim.starts, "baseline_starts": pl.baseline.starts,
                "mean_ti_plan": round(sum(sim.ti) / len(sim.ti), 2),
                "mean_ti_baseline": round(sum(pl.baseline.ti) / len(pl.baseline.ti), 2),
                "saving_like_for_like_c": round(pl.saving_c - self._comfort_credit_c(pl, inp), 1),
                "plan_kwh": round(sim.energy_kwh, 2),
                "baseline_kwh": round(pl.baseline.energy_kwh, 2), "ti_now": inp.ti0,
                "tank_now": inp.tank0, "ber_ua_w_per_k": round(core.ber_ua_w_per_k(self.params), 1),
                "model_ua_w_per_k": round(core.model_ua_w_per_k(self.params), 1),
                "model_over_ber": round(core.model_ua_w_per_k(self.params) / max(1.0, core.ber_ua_w_per_k(self.params)), 2),
                "design_loss_kw_model_at_minus3c": round(core.model_ua_w_per_k(self.params) * 24 / 1000.0, 2),
                "design_loss_kw_ber_at_minus3c": round(core.ber_ua_w_per_k(self.params) * 24 / 1000.0, 2),
                "mean_internal_gain_w": round(sum(self.params.internal_gain_w_by_hour) / 24.0), "gains_source": getattr(self, "_gains_src", "default"), "fabric_temp": round(self.tm, 2) if self.tm is not None else None, "tariff": "manual" if tariff else "price_series",
                "price_now_c": round(inp.price_c[0], 2), "export_c": round(self.params.export_c_per_kwh, 2), "calibration": "calibrated" if calibrated else "raw",
                "updated": now.isoformat()},
        }

    async def _handle_learning_events(self) -> None:
        msgs = {
            "converged": ("Foresight calibration has converged",
                          "The learned corrections have stopped moving and the 1 h error has stopped improving. "
                          "Set select.hpf_learning_mode to 'locked' to freeze it (or enable auto-lock in Options > House)."),
            "locked": ("Foresight calibration locked", "Learned corrections are frozen. Error is now watched against the error at lock time."),
            "diverged": ("Foresight calibration has DIVERGED",
                         "The locked model's 1 h error is well above the error when it was locked. Conditions may have changed "
                         "(new insulation, MVHR, sensor move). Set select.hpf_learning_mode to 'learn' to re-learn."),
            "diverging": ("Foresight calibration is diverging",
                          "A learned correction is pinned at its limit or the error is rising while learning. Check sensors and house changes."),
        }
        for ev in self.cal.pop_events():
            title, body = msgs.get(ev["kind"], ("Foresight learning event", ev["kind"]))
            r = ev.get("rmse")
            body = f"{body} (1 h RMSE {r:.2f} K, {ev['n']} samples)" if r is not None else body
            await self._notify(title, body, f"hpf_learning_{ev['kind']}")
        await self._cal_store.async_save(self.cal.to_dict())

    async def _notify(self, title: str, message: str, nid: str) -> None:
        try:
            await self.hass.services.async_call("persistent_notification", "create",
                                                {"title": title, "message": message, "notification_id": nid})
            svc = (self.cfg.get(CONF_NOTIFY) or "").strip()
            if svc.startswith("notify.") and "." in svc:
                dom, name = svc.split(".", 1)
                await self.hass.services.async_call(dom, name, {"title": title, "message": message})
        except Exception as ex:  # noqa: BLE001 - a failed notification must never break the plan
            _LOGGER.warning("learning notification failed: %s", ex)

    async def set_learning_mode(self, mode: str) -> None:
        if mode == learn.MODE_LOCKED:
            self.cal.lock()
        else:
            self.cal.unlock()
        await self._handle_learning_events()
        await self.async_request_refresh()

    def _comfort_credit_c(self, pl, inp) -> float:
        """Value of the colder average indoor temperature the plan accepts (c).
        Subtracting it leaves the saving that is not just 'run the house cooler'."""
        n = len(pl.sim.ti)
        d_k = sum(pl.baseline.ti) / n - sum(pl.sim.ti) / n
        kwh_heat = core.model_ua_w_per_k(self.params) / 1000.0 * d_k * n * inp.dt_h
        price = (sum(inp.price_space_c) / n) if inp.price_space_c is not None else (sum(inp.price_c) / n)
        return kwh_heat / 3.0 * price

    def _log_jsonl(self, inp, pl, cmp=None) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": inp.start.isoformat(), "ti0": inp.ti0, "tank0": inp.tank0,
                    "pred_ti": [round(v, 2) for v in pl.sim.ti],
                    "setpoints": [round(v, 2) for v in pl.setpoints],
                    "dhw_starts": pl.dhw_starts, "saving_c": round(pl.saving_c, 1), "dynamic_compare": cmp,
                    "t_out": [round(v, 1) for v in inp.t_out],
                    "price_c": [round(v, 2) for v in inp.price_c]}) + "\n")
        except OSError as ex:
            _LOGGER.warning("log write failed: %s", ex)
