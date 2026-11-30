"""Config + options flow. Options has two sections: Sensors and Electricity rates."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.helpers import selector

from .const import (CONF_DISCOUNT, CONF_EXPORT, CONF_FLOW_SCALE, CONF_INDOOR, CONF_OUTDOOR, CONF_PRICE,
                    CONF_PV_TODAY, CONF_PV_TOMORROW, CONF_RATE_DAY, CONF_RATE_NIGHT, CONF_RATE_PEAK, CONF_SPACE_PEAK, CONF_TANK,
                    CONF_TARIFF, CONF_VAT, CONF_WEATHER, DEFAULTS, DOMAIN, MANUAL_DEFAULTS, TARIFF_FIXED,
                    TARIFF_MANUAL, TARIFF_SERIES)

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
    f = {vol.Required(CONF_TARIFF, default=cur.get(CONF_TARIFF, TARIFF_FIXED)): selector.SelectSelector(
        selector.SelectSelectorConfig(options=[TARIFF_MANUAL, TARIFF_FIXED, TARIFF_SERIES], translation_key="tariff_mode"))}
    f[vol.Required(CONF_SPACE_PEAK, default=bool(cur.get(CONF_SPACE_PEAK, False)))] = bool
    m = {**MANUAL_DEFAULTS, **{k: v for k, v in cur.items() if k in MANUAL_DEFAULTS}}
    for k in ("m_rate_day", "m_rate_peak", "m_rate_night", "m_export_eur"):
        f[vol.Required(k, default=m[k])] = _num(0, 5)
    for k in ("m_discount_pct", "m_vat_pct"):
        f[vol.Required(k, default=m[k])] = _num(0, 100)
    for k in HOUR_KEYS:
        f[vol.Required(k, default=m[k])] = _num(0, 24, 1)
    for key in (CONF_RATE_DAY, CONF_RATE_PEAK, CONF_RATE_NIGHT, CONF_DISCOUNT, CONF_VAT, CONF_EXPORT):
        f[vol.Optional(key, default=cur.get(key, DEFAULTS[key]))] = _ent("input_number")
    return vol.Schema(f)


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
        return self.async_show_menu(step_id="init", menu_options=["sensors", "rates"])

    async def async_step_sensors(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})
        return self.async_show_form(step_id="sensors", data_schema=_sensor_schema(self._cur()))

    async def async_step_rates(self, user_input=None):
        if user_input is not None:
            clean = {k: (int(v) if k in HOUR_KEYS else v) for k, v in user_input.items()}
            return self.async_create_entry(data={**self.config_entry.options, **clean})
        return self.async_show_form(step_id="rates", data_schema=_rates_schema(self._cur()))
