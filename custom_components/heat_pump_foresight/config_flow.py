"""Config + options flow. Options has two sections: Sensors and Electricity rates."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.helpers import selector

from .const import (CONF_FLOW_SCALE, CONF_INDOOR, CONF_OUTDOOR, CONF_PRICE, CONF_PV_TODAY, CONF_PV_TOMORROW, CONF_TANK,
                    CONF_AUTO_LOCK, CONF_GLAZING, CONF_GLAZING_G, CONF_DESIGN_JSON, CONF_NOTIFY, CONF_BER_HLI, CONF_FLOOR_AREA, CONF_GAINS, CONF_GAINS_ENTITY, CONF_LOSS_EVENTS, CONF_HIST_OUT_EXTRA, CONF_HEAT_POWER, CONF_HIST_EXTRA, CONF_UA_PRIOR, CONF_SCHED_MODE, CONF_SCHED_TEXT, CONF_SETPOINT, CONF_TARIFF, CONF_WEATHER, DEFAULTS, DOMAIN, MANUAL_DEFAULTS, SCHED_LEARN, SCHED_TYPED, TARIFF_MANUAL, TARIFF_SERIES)

HOUR_KEYS = ("m_night_start_h", "m_night_end_h", "m_peak_start_h", "m_peak_end_h")


def _ent(domain):
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain))


def _num(lo=0, hi=100, step="any"):
    return selector.NumberSelector(selector.NumberSelectorConfig(min=lo, max=hi, step=step, mode="box"))


def _sensor_schema(cur: dict) -> vol.Schema:
    fields = {}
    for key, dom in ((CONF_INDOOR, "sensor"), (CONF_OUTDOOR, "sensor"), (CONF_TANK, "sensor"),
                     (CONF_WEATHER, "weather"), (CONF_PRICE, "sensor"),
                     (CONF_PV_TODAY, "sensor"), (CONF_PV_TOMORROW, "sensor")):
        fields[vol.Required(key, default=cur.get(key, DEFAULTS[key]))] = _ent(dom)
    fs = cur.get(CONF_FLOW_SCALE) or None
    fields[vol.Optional(CONF_FLOW_SCALE, **({"description": {"suggested_value": fs}} if fs else {}))] = _ent("input_number")
    return vol.Schema(fields)


def _rates_schema(cur: dict) -> vol.Schema:
    mode = cur.get(CONF_TARIFF, TARIFF_MANUAL)
    f = {vol.Required(CONF_TARIFF, default=mode if mode in (TARIFF_MANUAL, TARIFF_SERIES) else TARIFF_MANUAL):
         selector.SelectSelector(selector.SelectSelectorConfig(
             options=[TARIFF_MANUAL, TARIFF_SERIES], translation_key="tariff_mode"))}
    m = {**MANUAL_DEFAULTS, **{k: v for k, v in cur.items() if k in MANUAL_DEFAULTS}}
    for k in ("heat_day_c", "heat_peak_c", "heat_night_c", "dhw_day_c", "dhw_peak_c", "dhw_night_c", "export_c"):
        f[vol.Required(k, default=m[k])] = _num(0, 500)
    for k in HOUR_KEYS:
        f[vol.Required(k, default=m[k])] = _num(0, 24, 1)
    return vol.Schema(f)


def _schedule_schema(cur: dict) -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_SCHED_MODE, default=cur.get(CONF_SCHED_MODE, SCHED_LEARN)): selector.SelectSelector(
            selector.SelectSelectorConfig(options=[SCHED_LEARN, SCHED_TYPED], translation_key="schedule_mode")),
        vol.Required(CONF_SETPOINT, default=cur.get(CONF_SETPOINT, DEFAULTS[CONF_SETPOINT])): selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["climate", "sensor", "number", "input_number"])),
        vol.Optional(CONF_SCHED_TEXT, description={"suggested_value": cur.get(CONF_SCHED_TEXT, "")}):
            selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
    })


def _house_schema(cur: dict) -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_BER_HLI, default=float(cur.get(CONF_BER_HLI, DEFAULTS[CONF_BER_HLI]))): _num(0, 10),
        vol.Required(CONF_FLOOR_AREA, default=float(cur.get(CONF_FLOOR_AREA, DEFAULTS[CONF_FLOOR_AREA]))): _num(10, 1000),
        vol.Optional(CONF_GAINS, description={"suggested_value": cur.get(CONF_GAINS, "")}):
            selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        vol.Optional(CONF_GAINS_ENTITY, **({"description": {"suggested_value": cur.get(CONF_GAINS_ENTITY)}} if cur.get(CONF_GAINS_ENTITY) else {})): _ent("sensor"),
        vol.Optional(CONF_LOSS_EVENTS, description={"suggested_value": cur.get(CONF_LOSS_EVENTS, "")}): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        vol.Required(CONF_HEAT_POWER, default=cur.get(CONF_HEAT_POWER, DEFAULTS[CONF_HEAT_POWER])): _ent("sensor"),
        vol.Required(CONF_UA_PRIOR, default=float(cur.get(CONF_UA_PRIOR, DEFAULTS[CONF_UA_PRIOR]))): _num(20, 1000),
        vol.Optional(CONF_HIST_OUT_EXTRA, description={"suggested_value": cur.get(CONF_HIST_OUT_EXTRA, "")}): selector.TextSelector(),
        vol.Optional(CONF_HIST_EXTRA, description={"suggested_value": cur.get(CONF_HIST_EXTRA, "")}): selector.TextSelector(),
        vol.Optional(CONF_GLAZING, description={"suggested_value": cur.get(CONF_GLAZING, "")}):
            selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        vol.Required(CONF_GLAZING_G, default=float(cur.get(CONF_GLAZING_G, DEFAULTS[CONF_GLAZING_G]))): _num(0.1, 0.9),
        vol.Required(CONF_AUTO_LOCK, default=bool(cur.get(CONF_AUTO_LOCK, False))): bool,
        vol.Optional(CONF_NOTIFY, description={"suggested_value": cur.get(CONF_NOTIFY, "")}): selector.TextSelector(),
    })


def _design_schema(cur: dict) -> vol.Schema:
    return vol.Schema({vol.Optional(CONF_DESIGN_JSON, description={"suggested_value": cur.get(CONF_DESIGN_JSON, "")}):
                       selector.TextSelector(selector.TextSelectorConfig(multiline=True))})


class ForesightConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="Heat Pump Foresight (shadow)", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_sensor_schema({}))

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ForesightOptionsFlow()


class ForesightOptionsFlow(OptionsFlow):
    def _cur(self) -> dict:
        return {**self.config_entry.data, **self.config_entry.options}

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["sensors", "rates", "schedule", "house", "design"])

    async def async_step_sensors(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})
        return self.async_show_form(step_id="sensors", data_schema=_sensor_schema(self._cur()))

    async def async_step_rates(self, user_input=None):
        if user_input is not None:
            clean = {k: (int(v) if k in HOUR_KEYS else v) for k, v in user_input.items()}
            return self.async_create_entry(data={**self.config_entry.options, **clean})
        return self.async_show_form(step_id="rates", data_schema=_rates_schema(self._cur()))

    async def async_step_schedule(self, user_input=None):
        if user_input is not None:
            from .schedule import parse_text
            errors = {}
            if user_input.get(CONF_SCHED_MODE) == SCHED_TYPED:
                try:
                    parse_text(user_input.get(CONF_SCHED_TEXT) or "")
                except ValueError as ex:
                    errors["base"] = "bad_schedule"
                    self._sched_err = str(ex)
            if not errors:
                return self.async_create_entry(data={**self.config_entry.options, **user_input})
            return self.async_show_form(step_id="schedule", data_schema=_schedule_schema({**self._cur(), **user_input}),
                                        errors=errors, description_placeholders={"error": self._sched_err})
        return self.async_show_form(step_id="schedule", data_schema=_schedule_schema(self._cur()),
                                    description_placeholders={"error": ""})

    async def async_step_house(self, user_input=None):
        if user_input is not None:
            from .gather import parse_gains, parse_glazing
            try:
                parse_gains(user_input.get(CONF_GAINS) or "")
                parse_glazing(user_input.get(CONF_GLAZING) or "")
            except ValueError as ex:
                return self.async_show_form(step_id="house", data_schema=_house_schema({**self._cur(), **user_input}),
                                            errors={"base": "bad_gains"}, description_placeholders={"error": str(ex)})
            return self.async_create_entry(data={**self.config_entry.options, **user_input})
        return self.async_show_form(step_id="house", data_schema=_house_schema(self._cur()),
                                    description_placeholders={"error": ""})

    async def async_step_design(self, user_input=None):
        if user_input is not None:
            from . import design_curve
            txt = (user_input.get(CONF_DESIGN_JSON) or "").strip()
            if txt:
                try:
                    design_curve.parse_json(txt)
                except design_curve.DesignDataError as ex:
                    return self.async_show_form(step_id="design", data_schema=_design_schema({**self._cur(), **user_input}),
                                                errors={"base": "bad_design"}, description_placeholders={"error": str(ex)})
            return self.async_create_entry(data={**self.config_entry.options, CONF_DESIGN_JSON: txt})
        return self.async_show_form(step_id="design", data_schema=_design_schema(self._cur()),
                                    description_placeholders={"error": ""})
