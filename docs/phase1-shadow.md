# Phase 1: shadow mode

Code: `custom_components/heat_pump_foresight/` (`hpf_core.py` pure python model and planner, `gather.py` input assembly, `coordinator.py` and `sensor.py` Home Assistant wiring), `tools/backtest.py`, `tests/`. Run tests with `pytest tests`.

## What it does

Every 30 min: Met Eireann hourly forecast + Forecast.Solar daily totals (shaped
by sun elevation) + `sensor.dynamic_price_series` + R1T and tank temperature ->
1R1C model + assumed plant -> coordinate-descent search over a room-setpoint
schedule (1 h blocks, +-1 K around target) and DHW charge start slots (hill
climb, up to 5/day). Publishes `sensor.hpf_shadow_*`. It never writes to any
climate/number/select/water-heater entity (a test scans the source).

## Inputs verified present (REST, read-only, 2026-11-30)

`sensor.indoor_temp`, `sensor.broadlink_living_room_temperature`,
`sensor.outdoor_air_temp`, `weather.home` (hourly forecast via
`weather.get_forecasts`, 24 h only), `sensor.dynamic_price_series` (attribute
`series`, hourly, c/kWh), `sensor.energy_production_today/tomorrow`,
`kspark_solis_inverter_pv1_power`/`pv2_power`, `sensor.dhw_temp`.
Forecast.Solar's hourly series is not exposed as an entity, so the hourly PV
shape is reconstructed.

Not present: any calibration-layer entity (`input_number.probe_*`,
`*_calibrated`). Raw sensors are read; phase 1 uses temperatures only, so the
21% flow-rate question affects only the COP fit and the backtest heat input.

## Known simplifications / assumptions (not measured)

- Turndown floor `q_min_kw` = 1.8 kW, COP = ~50% of Carnot, emitter curve,
  DHW draw profile, tank 250 L: all assumed. Fit them before trusting savings.
- Battery/EMHASS-style dispatch and export tariff are ignored beyond a flat
  PV self-consumption credit.
- 24 h forecast horizon only (Met Eireann), so the 48 h extension waits.
