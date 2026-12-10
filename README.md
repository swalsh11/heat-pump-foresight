# 🔭 Heat Pump Foresight

**Status: planning only — no code yet.** This repository currently holds a
design document and the measurements it is based on. Nothing here controls
anything.

A forecast-aware predictive controller for a Daikin Altherma. Where a room
thermostat reacts to the temperature it measures now, this is intended to
decide the heating and hot-water schedule for the next 24–48 hours from a
measured thermal model of the building plus the weather and electricity-price
forecasts — so the house gets ahead of the weather instead of chasing it.

## Why

The companion project [heat-pump-guardian](https://github.com/swalsh11/heat-pump-guardian)
set out to stop short-cycling reactively, by nudging the weather-compensation
curve when cycling was detected. Measuring the reference house in order to
review that project produced three results that argue for a different
approach:

| Measured | Value | Consequence |
|---|---|---|
| Time constant τ | **~67 h** | The house free-runs at 0.14–0.24 K/h. Heat put in now is still there in 12 hours — so prediction pays, and ±0.5 K of comfort band is ~3.2 kWh of near-lossless storage. |
| Oversize factor | **~2.6×** | Minimum modulated output is roughly double the mild-day load. Demand has to be *shaped*, not trimmed — a curve nudge cannot fix this. |
| Setback recovery cycling | **33.3%** short runs vs **48.8%** otherwise | A deliberate thermal deficit is the only thing that reliably holds an oversized compressor above its turndown floor. Scheduling beats reacting. |

Caveat carried over, and it matters: the first two of those depend on the
unit's own heat meter, which is **not independently verified** — see
[anti-cycling REVIEW.md finding 15](https://github.com/swalsh11/heat-pump-guardian/blob/main/REVIEW.md).
Phase 0 below resolves it before the model is trusted.

## The house model

Foresight models the house with two thermal nodes instead of one: a fast AIR node (the room sensor, the radiators
and furnishings; time constant about 1.5 hours) and a slow FABRIC node (days). The one-node model it used first had a
single 67 hour time constant, which cannot explain why a setpoint change moves the room within hours, and it forecast
worse than "hold the current temperature" beyond a few hours.

`tools/build_records.py` builds an hourly dataset from Home Assistant long-term statistics and `tools/fit_2r2c.py`
fits the model and validates it by leaving one period out. On the reference house the fit uses 366 days (Feb 2025 to
Nov 2026, two winters, two springs, a summer, two autumns) and is validated on 7 held-out seasonal periods. Mean
forecast error (K), against holding the current temperature and against the old one-node model:

| Lead | two-node | hold current temperature | one-node |
|---|---|---|---|
| 1 h | 0.24 | 0.23 | 0.26 |
| 3 h | 0.37 | 0.48 | 0.57 |
| 6 h | 0.42 | 0.66 | 0.77 |
| 12 h | 0.44 | 0.68 | 1.11 |
| 24 h | 0.52 | 0.37 | 1.77 |

Solar gain is modelled for east- and west-facing glazing (the house has a shaded south wall): it peaks in the morning and evening and is tiny in winter (about 0.1 kW in December and January on the fitted numbers, 0.5 kW in June). Leaving solar out altogether forecasts almost as well, which says the same thing.

It beats holding the temperature from about 3 hours to 12 hours and is worse at 24 hours. The fast time constant and
the total heat loss (about 146 W/K) are well determined; the split between the two nodes and the slow time constant
are not. Under **Configure > House** enter your BER heat loss indicator and floor area (shown next to the model's fitted loss on the status sensor: `ber_ua_w_per_k`, `model_ua_w_per_k`, `model_over_ber`) and the useful internal gains from appliances and people by hour. On the reference house the BER figure is about 256 W/K and the fitted loss with useful gains of about 0.65 kW is about 187 W/K (73% of BER); the data cannot separate loss from gains, so treat the loss as a range.

The fabric temperature is not measured: the integration tracks it from the room and outdoor history and shows
it as `fabric_temp` on the status sensor. One 16-day run in April 2025 was excluded because its energy balance was
inconsistent (about 5 times more heat than the temperatures can explain), probably a heat-meter problem.

## Heat-loss estimator

Once a day foresight turns your long-term statistics (room temperature, outdoor temperature, heat delivered, hot-water
charges) into daily energy balances: heat to the space plus useful gains minus the change in stored heat, divided by
(room - outdoor) x 24 h. From those days it learns the loss coefficient **as a curve against outdoor temperature**,
starting from an assumed 200 W/K (worth five pseudo-days) and moving toward the data. Old days fade with a two-year
half-life, so the curve can follow changes to the house or to the weather it sees. It is published as
`sensor.hpf_shadow_heat_loss` (W/K, with long-term statistics so the history is kept for years); its attributes hold the
curve by outdoor-temperature bin with uncertainty, the last 90 days against the same window a year earlier, the BER
figure for comparison, and the heat the house lost over the last 365 days from integrating the curve over the weather.
On first run it backfills from up to 1500 days of statistics. Enter dated changes to the house (new insulation, windows, an MVHR) under **Configure > House**, one per line like `2026-06-01 loft insulation`, and the sensor reports the loss before and after each one, both plainly and matched by outdoor-temperature bin so a colder or milder spell does not fake a change. Set the heat sensor, the starting assumption and any older
room sensors under **Configure > House**. The absolute figure depends on the heat meter's calibration and on the gains you
enter, so read the trend (the same season, year on year) more than the number.

## Prices

Under **Configure > Electricity rates** type the price you effectively pay, in c/kWh including VAT and any discount, for
**space heating** and for **hot water** separately, in each of the day, peak and night bands (so a battery that covers
your heating at peak can be reflected simply by entering that lower price), plus the export rate and the band hours.
Or use a dynamic price series sensor.

Separately, a second planning pass prices the same house on the dynamic price series and publishes
`sensor.hpf_shadow_tariff_compare`: the money saved over the 24 h horizon by being on the dynamic tariff (positive =
dynamic cheaper). It changes nothing; your bill is not affected. The series is assumed to be an all-in c/kWh price.

## Setpoint schedule

Foresight plans around the heat pump's own room-setpoint schedule (setbacks and all) instead of a flat target. Under
**Configure > Setpoint schedule** choose either:

- **Learn it**: it watches the room-setpoint entity (default `climate.altherma_room_temperature`), seeds itself from
  the last 14 days of recorder history, and keeps the last 8 observations per weekday and half hour.
- **Type it in**: one line per change, `HH:MM temperature`, the same every day; each line holds until the next:

```
05:00 21
08:00 19
15:00 21
22:00 19
```

`sensor.hpf_shadow_schedule` shows which is in use and the next 24 hours of setpoints.

## Install (Home Assistant Marketplace)

Requires Home Assistant 2026.11 or newer (the built-in Marketplace).

1. Settings > Marketplace > **Add from link**, enter `swalsh11/heat-pump-foresight`.
2. Open it and select **Install**, then restart Home Assistant.
3. Settings > Devices & services > **Add integration** > *Heat Pump Foresight* and pick your sensors.

It is a shadow-mode integration: it publishes `sensor.hpf_shadow_*` and never controls anything. Older versions ran as an AppDaemon app; the Marketplace does not install apps, so it is now a custom integration.

## Relationship to the other projects

- **[heat-pump-guardian](https://github.com/swalsh11/heat-pump-guardian)** —
  the reactive predecessor. Its short-cycle detector (`core.py`) is kept as
  **instrumentation**: the thing that measures whether this app is working. Its
  *actuator* path is intended to retire once this app can write, because two
  writers on one setpoint is a problem that project is already stuck on
  (its finding 2c) and a third would be indefensible. Its `docs/house-model.md`
  holds the measured thermal model this app is built on.
- **[heat-pump-design-skill](https://github.com/swalsh11/heat-pump-design-skill)** —
  the underlying design and monitoring knowledge: ΔT-starvation, weather
  compensation, emitter sizing, and the data sources both apps read.

## Shared dependency: the probe calibration layer

Both apps read flow and return temperature from the same place, and the heat
output both of them reason about is *computed* from those two probes plus a
flow-rate register. There is no calibration facility in either ESPAltherma or
emoncms, so a correction has to live in Home Assistant as a small template
layer that **both** apps consume. See [docs/calibration.md](docs/calibration.md)
for the method and the measured differential bias.

### Installing the calibration package

[`packages/heatpump_calibration.yaml`](packages/heatpump_calibration.yaml) adds
three `input_number` helpers and corrected template sensors. It reads the
existing `sensor.flow_rate`, `sensor.flow_temp`, `sensor.return_temp`,
`sensor.power_consumption` and `sensor.althermasensors`.

1. Enable packages in `configuration.yaml` if not already:
   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```
2. Copy the file to `<config>/packages/`, check configuration, restart HA.
3. Point both apps at the corrected entities: `sensor.flow_rate_corrected`,
   `sensor.flow_temp_corrected`, `sensor.return_temp_corrected`,
   `sensor.delta_t_corrected`, `sensor.heat_output_corrected` (kW),
   `sensor.heat_output_corrected_watts` and `sensor.cop_corrected`.

Defaults are gain `1.0` and offsets `0`, so the corrected sensors initially
equal the raw ones. Correction is `flow x gain` and `temp - offset`.

**Choosing the gain** (`input_number.heatpump_flow_rate_gain`). Measured
heat meter / ESPAltherma flow ratio is **1.212** (R2 0.971, pure gain), but
which instrument is right is unresolved (heat meter ~70% likely). Leave `1.0`
until decided. Then: if the heat meter is right, set `1.212`; if ESPAltherma
is right, keep `1.0` (and the heat meter's configured bore is the thing to fix,
cf. (22/20)^2 = 1.21). Decide via, in order, the heat meter's configured pipe
bore / K-factor, a clamp-on ultrasonic meter, then the DHW tank energy balance
(see docs/calibration.md). Temperature offsets stay `0` unless an IR/steady
circulating test shows otherwise (measured differential is only +0.10 K).

Validate the template math offline: `python3 tests/test_calibration_templates.py`
(needs `jinja2`, `pyyaml`).

## Documents

- **[docs/plan.md](docs/plan.md)** — the full design: model, controller, objective, phasing, risks.
- **[docs/calibration.md](docs/calibration.md)** — probe bias, how it was measured without instruments, and what it cannot catch.
- **[docs/field-notes-curve-and-setback.md](docs/field-notes-curve-and-setback.md)** — measured effect of a lower curve, shallow vs deep setback and the Madoka offset on short cycling (Nov 2026).
- **[Design performance curve](docs/design-performance.md)** — the unit's manufacturer capacity/COP curve (ecodesign data) and how the installed unit measures against it.

## License

MIT — see [LICENSE](LICENSE).

## Dashboard

`lovelace/smart_control_view.yaml` is a plain-English status page (is it behaving, what is the plan, can I trust it).
Install with `python3 tools/dashboard.py deploy` (needs `HA_URL`, `HA_TOKEN`; backs up the dashboard first) and
verify with `python3 tools/dashboard.py check --live`. Needs the mini-graph-card frontend resource.
