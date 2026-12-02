"""Shadow sensors. Read-only: they describe what the planner WOULD do."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN

SENSORS = (
    ("setpoint", "Foresight shadow setpoint", "°C"),
    ("dhw", "Foresight shadow DHW charge", None),
    ("prediction", "Foresight predicted indoor temp", "°C"),
    ("accuracy", "Foresight 24 h prediction RMSE", "K"),
    ("schedule", "Foresight setpoint schedule", None),
    ("heat_loss", "Foresight heat loss estimate", "W/K"),
    ("tariff_compare", "Foresight dynamic tariff shadow", "c"),
    ("learning", "Foresight learning", None),
    ("status", "Foresight shadow status", None),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(ForesightSensor(coordinator, entry, *s) for s in SENSORS)


class ForesightSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = False

    def __init__(self, coordinator, entry, key, name, unit):
        super().__init__(coordinator)
        self._key = key
        self._attr_name = name
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_native_unit_of_measurement = unit
        self.entity_id = f"sensor.hpf_shadow_{key}"
        if key == "heat_loss":
            self._attr_state_class = SensorStateClass.MEASUREMENT      # long-term statistics keep the curve for years

    def _data(self):
        d = self.coordinator.data or {}
        if self._key == "status":
            return d.get("status", "starting"), d.get("attrs", {})
        v = d.get(self._key)
        return (v[0], v[1]) if v else (None, {})

    @property
    def native_value(self):
        return self._data()[0]

    @property
    def extra_state_attributes(self):
        return {"shadow": True, **self._data()[1]}
