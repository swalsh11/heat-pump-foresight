"""Constants for Heat Pump Foresight."""
DOMAIN = "heat_pump_foresight"

CONF_INDOOR = "indoor_entity"
CONF_OUTDOOR = "outdoor_entity"
CONF_TANK = "tank_entity"
CONF_WEATHER = "weather_entity"
CONF_PRICE = "price_entity"
CONF_PV_TODAY = "pv_today_entity"
CONF_PV_TOMORROW = "pv_tomorrow_entity"
CONF_FLOW_SCALE = "flow_scale_entity"
CONF_LAT = "lat"
CONF_LON = "lon"

STEP_MIN = 30
HORIZON_SLOTS = 48
LOG_FILE = "hpf_shadow.jsonl"

# Defaults match the reference installation; every one is changeable in the
# config flow / options.
DEFAULTS = {
    CONF_INDOOR: "sensor.indoor_temp",
    CONF_OUTDOOR: "sensor.outdoor_air_temp",
    CONF_TANK: "sensor.dhw_temp",
    CONF_WEATHER: "weather.home",
    CONF_PRICE: "sensor.dynamic_price_series",
    CONF_PV_TODAY: "sensor.energy_production_today",
    CONF_PV_TOMORROW: "sensor.energy_production_tomorrow",
    CONF_FLOW_SCALE: "",
}
