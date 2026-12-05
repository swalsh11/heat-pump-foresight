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
CONF_SETPOINT = "setpoint_entity"
CONF_SCHED_MODE = "schedule_mode"
CONF_SCHED_TEXT = "schedule_text"
SCHED_LEARN = "learn"
SCHED_TYPED = "typed"
CONF_BER_HLI = "ber_hli"
CONF_FLOOR_AREA = "floor_area_m2"
CONF_GAINS = "internal_gains_w"
CONF_HEAT_POWER = "heat_power_entity"
CONF_UA_PRIOR = "ua_prior_w_per_k"
CONF_HIST_EXTRA = "history_indoor_extra"
CONF_GAINS_ENTITY = "gains_entity"
CONF_LOSS_EVENTS = "loss_events"
CONF_HIST_OUT_EXTRA = "history_outdoor_extra"
CONF_GLAZING = "glazing"
CONF_GLAZING_G = "glazing_g"
CONF_DESIGN_JSON = "design_json"
CONF_AUTO_LOCK = "auto_lock_learning"
CONF_NOTIFY = "notify_service"
CONF_LAT = "lat"
CONF_LON = "lon"

STEP_MIN = 30
HORIZON_SLOTS = 48
LOG_FILE = "hpf_shadow.jsonl"

# Defaults match the reference installation; every one is changeable in the config flow / options.
DEFAULTS = {
    CONF_INDOOR: "sensor.indoor_temp",
    CONF_OUTDOOR: "sensor.outdoor_air_temp",
    CONF_TANK: "sensor.dhw_temp",
    CONF_WEATHER: "weather.home",
    CONF_PRICE: "sensor.dynamic_price_series",
    CONF_PV_TODAY: "sensor.energy_production_today",
    CONF_PV_TOMORROW: "sensor.energy_production_tomorrow",
    CONF_FLOW_SCALE: "",
    CONF_TARIFF: TARIFF_MANUAL,
    CONF_SETPOINT: "climate.altherma_room_temperature",
    CONF_SCHED_MODE: SCHED_LEARN,
    CONF_SCHED_TEXT: "",
    CONF_BER_HLI: 2.0,          # placeholder: your BER/DEAP heat loss indicator, W/K/m2
    CONF_FLOOR_AREA: 100.0,     # placeholder: your floor area, m2
    CONF_HEAT_POWER: "sensor.power_heatpump_heatmeter_power",   # heat delivered, W (a measurement with long-term statistics)
    CONF_UA_PRIOR: 200.0,       # starting assumption for the heat-loss estimator, W/K
    CONF_HIST_EXTRA: "",
    CONF_HIST_OUT_EXTRA: "",    # older outdoor-sensor statistic ids, comma separated (optional)        # older room-sensor statistic ids, comma separated (optional)
    CONF_GAINS: "",
    CONF_LOSS_EVENTS: "",       # dated changes to the house, one per line: 2025-01-15 MVHR fitted
    CONF_GLAZING: "",           # glazing by direction, one line per group: bearing_deg area_m2 [shading 0..1]; blank = east+west split
    CONF_GLAZING_G: 0.38,       # window solar transmittance (g-value); 0.38 = triple glazed
    CONF_AUTO_LOCK: False,      # lock the learned calibration automatically once it has converged
    CONF_NOTIFY: "",            # optional notify service for learning events, e.g. notify.mobile_app_phone
    CONF_GAINS_ENTITY: "",      # optional: a sensor with an attribute profile_w_by_hour (24 values), e.g. Useful Gains             # 24 comma-separated W by local hour; blank = flat 650 W
}

# Effective prices (Options > Electricity rates), cents/kWh INCLUDING VAT and any discount: what you
# actually pay per kWh of space heating and of hot water in each band. Placeholders only: set your own.
MANUAL_DEFAULTS = {
    "heat_day_c": 30.0, "heat_peak_c": 35.0, "heat_night_c": 15.0,
    "dhw_day_c": 30.0, "dhw_peak_c": 35.0, "dhw_night_c": 15.0,
    "export_c": 15.0,
    "m_night_start_h": 23, "m_night_end_h": 8,
    "m_peak_start_h": 17, "m_peak_end_h": 19,
}
