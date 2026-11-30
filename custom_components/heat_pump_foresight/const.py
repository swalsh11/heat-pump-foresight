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
CONF_TARIFF = "tariff_mode"
CONF_RATE_DAY = "rate_day_entity"
CONF_RATE_PEAK = "rate_peak_entity"
CONF_RATE_NIGHT = "rate_night_entity"
CONF_DISCOUNT = "discount_entity"
CONF_VAT = "vat_entity"
CONF_EXPORT = "export_rate_entity"
TARIFF_FIXED = "fixed"
TARIFF_SERIES = "price_series"
TARIFF_MANUAL = "manual"
CONF_SPACE_PEAK = "space_peak_as_night"

# Manual rates (entered in Options > Electricity rates). Placeholders only: set your own.
MANUAL_DEFAULTS = {
    "m_rate_day": 0.30,      # EUR/kWh before discount and VAT
    "m_rate_peak": 0.35,
    "m_rate_night": 0.15,
    "m_discount_pct": 0.0,
    "m_vat_pct": 9.0,
    "m_export_eur": 0.15,    # EUR/kWh paid for exported energy
    "m_night_start_h": 23, "m_night_end_h": 8,
    "m_peak_start_h": 17, "m_peak_end_h": 19,
}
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
    CONF_TARIFF: TARIFF_FIXED,
    CONF_RATE_DAY: "input_number.bill_rate_day",
    CONF_RATE_PEAK: "input_number.bill_rate_peak",
    CONF_RATE_NIGHT: "input_number.bill_rate_night",
    CONF_DISCOUNT: "input_number.bill_unit_discount",
    CONF_VAT: "input_number.bill_vat_rate",
    CONF_EXPORT: "input_number.bill_export_rate",
}

# Fixed day/night/peak bands, local (Europe/Dublin) hours: night 23:00-08:00, peak 17:00-19:00, otherwise day.
NIGHT_START_H, NIGHT_END_H = 23, 8
PEAK_START_H, PEAK_END_H = 17, 19
