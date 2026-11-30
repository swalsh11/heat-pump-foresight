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
TARIFF_SERIES = "price_series"
TARIFF_MANUAL = "manual"

# Effective prices (Options > Electricity rates), cents/kWh INCLUDING VAT and any discount: what you
# actually pay per kWh of space heating and of hot water in each band. Placeholders only: set your own.
MANUAL_DEFAULTS = {
    "heat_day_c": 30.0, "heat_peak_c": 35.0, "heat_night_c": 15.0,
    "dhw_day_c": 30.0, "dhw_peak_c": 35.0, "dhw_night_c": 15.0,
    "export_c": 15.0,
    "m_night_start_h": 23, "m_night_end_h": 8,
    "m_peak_start_h": 17, "m_peak_end_h": 19,
}

