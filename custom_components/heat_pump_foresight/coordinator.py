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
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import hpf_core as core
from .const import (CONF_DISCOUNT, CONF_EXPORT, CONF_RATE_DAY, CONF_RATE_NIGHT, CONF_RATE_PEAK, CONF_TARIFF,
                    CONF_SPACE_PEAK, CONF_VAT, TARIFF_FIXED, TARIFF_MANUAL, CONF_FLOW_SCALE, CONF_INDOOR, CONF_LAT, CONF_LON, CONF_OUTDOOR, CONF_PRICE,
                    CONF_PV_TODAY, CONF_PV_TOMORROW, CONF_TANK, CONF_WEATHER, DEFAULTS, HORIZON_SLOTS,
                    LOG_FILE, STEP_MIN)
from .gather import _f, build_inputs, manual_tariff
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
        self.tracker = core.AccuracyTracker(step_min=STEP_MIN)
        self.prev_setpoint: float | None = None
        self.log_path = hass.config.path(LOG_FILE)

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
        fixed = None
        exp = None
        mode = self.cfg.get(CONF_TARIFF)
        if mode == TARIFF_MANUAL:
            fixed, exp = manual_tariff(self.cfg)
        elif mode == TARIFF_FIXED:
            vals = [_f(self._state(k)) for k in (CONF_RATE_DAY, CONF_RATE_PEAK, CONF_RATE_NIGHT, CONF_DISCOUNT, CONF_VAT)]
            if None not in vals:
                fixed = tuple(vals)
            exp = _f(self._state(CONF_EXPORT))
        self.params = replace(core.Params(), **({"export_c_per_kwh": exp * 100.0} if exp is not None else {}))
        inp, issues = build_inputs(
            now, STEP_MIN, HORIZON_SLOTS,
            self.cfg.get(CONF_LAT) or self.hass.config.latitude,
            self.cfg.get(CONF_LON) or self.hass.config.longitude,
            forecast, series,
            self._state(CONF_INDOOR), self._state(CONF_OUTDOOR), self._state(CONF_TANK),
            self._state(CONF_PV_TODAY), self._state(CONF_PV_TOMORROW), fixed,
            bool(self.cfg.get(CONF_SPACE_PEAK)))
        if mode in (TARIFF_FIXED, TARIFF_MANUAL) and fixed is None:
            issues.append("fixed tariff helpers unavailable; using price series")
        if inp is None:
            # Inputs are often not ready right after a restart: retry in a minute, not in 30.
            async_call_later(self.hass, 60, self._retry)
            return {"status": "degraded: " + "; ".join(issues), "attrs": {}}
        self.tracker.observe(now, inp.ti0)
        pl = await self.hass.async_add_executor_job(core.plan, self.params, inp, self.prev_setpoint)
        self.prev_setpoint = pl.setpoints[0]
        self.tracker.record(inp.start, pl.sim.ti)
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
            "tariff_compare": ((cmp["saving_c"], {"basis": "dynamic series assumed all-in c/kWh; bill stays fixed", **cmp})
                               if cmp else (None, {"reason": "dynamic price series missing or incomplete"})),
            "accuracy": (summ.get("rmse_24h") if summ.get("rmse_24h") is not None else None, dict(summ)),
            "attrs": {
                "saving_c_vs_baseline": round(pl.saving_c, 1), "plan_cost_c": round(sim.cost_c, 1),
                "baseline_cost_c": round(pl.baseline.cost_c, 1), "plan_starts": sim.starts,
                "baseline_starts": pl.baseline.starts, "plan_kwh": round(sim.energy_kwh, 2),
                "baseline_kwh": round(pl.baseline.energy_kwh, 2), "ti_now": inp.ti0,
                "tank_now": inp.tank0, "tariff": (mode if fixed else "price_series"), "space_peak_as_night": bool(self.cfg.get(CONF_SPACE_PEAK)),
                "price_now_c": round(inp.price_c[0], 2), "export_c": round(self.params.export_c_per_kwh, 2), "calibration": "calibrated" if calibrated else "raw",
                "updated": now.isoformat()},
        }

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
