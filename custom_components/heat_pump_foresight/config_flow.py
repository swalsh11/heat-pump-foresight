"""Config + options flow."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.helpers import selector

from .const import (CONF_FLOW_SCALE, CONF_INDOOR, CONF_OUTDOOR, CONF_PRICE, CONF_PV_TODAY, CONF_PV_TOMORROW,
                    CONF_TANK, CONF_WEATHER, DEFAULTS, DOMAIN)


def _schema(cur: dict) -> vol.Schema:
    def ent(domain):
        return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain))

    def req(key, domain):
        return {vol.Required(key, default=cur.get(key, DEFAULTS[key])): ent(domain)}

    fields = {}
    for key, dom in ((CONF_INDOOR, "sensor"), (CONF_OUTDOOR, "sensor"), (CONF_TANK, "sensor"),
                     (CONF_WEATHER, "weather"), (CONF_PRICE, "sensor"),
                     (CONF_PV_TODAY, "sensor"), (CONF_PV_TOMORROW, "sensor")):
        fields.update(req(key, dom))
    fs = cur.get(CONF_FLOW_SCALE) or None
    fields[vol.Optional(CONF_FLOW_SCALE, **({"description": {"suggested_value": fs}} if fs else {}))] = ent("input_number")
    return vol.Schema(fields)


class ForesightConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="Heat Pump Foresight (shadow)", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_schema({}))

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ForesightOptionsFlow()


class ForesightOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(step_id="init", data_schema=_schema({**self.config_entry.data, **self.config_entry.options}))
