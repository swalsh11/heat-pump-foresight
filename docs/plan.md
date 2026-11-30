# App 2: Predictive heating controller — plan

A forecast-aware model-predictive controller for the Altherma that decides the
heating setpoint for the *next* 24–48 hours instead of reacting to the current
room temperature. Working name: **`heat-pump-foresight`**.

Companion to `heat-pump-anti-cycling` (app 1). As set out in "Relationship to
app 1" below, this app largely **subsumes** app 1 rather than sitting beside it.

---

## 1. Why this house is an unusually good candidate

The thermal model measured for app 1 (see that repo's `docs/house-model.md`)
is the entire case for building this:

| Parameter | Measured | Why it matters here |
|---|---|---|
| **τ = ~67 h** | Newton-cooling fit, 47 off-segments | The house loses only **0.14–0.24 K/h** free-running. Heat put in now is still there in 12 hours. This is what makes prediction pay. |
| **C = 6.5 kWh/K** | τ·UA | A genuine thermal battery. ±0.5 K of comfort band = **3.2 kWh** of shiftable storage, at ~100% round-trip (it is the same heat, just earlier). |
| **UA = 97 W/K** | daily energy balance, 14 steady days | Low absolute demand, so errors are cheap and the comfort band is forgiving. |
| **2.6× oversized** | 2.33 kW design load vs 6.0 kW unit | The compressor *cannot* modulate down to mild-day load. Demand must be **shaped**, not trimmed. |

And the finding that reframes everything: **setback recovery is the healthiest
running this heat pump does** — 33.3% short runs in the 3 h after a setpoint
step-up vs 48.8% at all other times, median run 25 min vs 10 min. A thermal
deficit is the only thing on this house that creates enough demand to hold an
oversized compressor above its turndown floor.

So the right strategy is not "hold 21 °C smoothly". It is **"run the house in
deliberate, forecast-timed charge/discharge cycles, deep enough that the
compressor runs long and hard when it runs at all, and timed so the charging
happens when electricity is cheap and the weather is about to get worse."**
That is a predictive-control problem, and nothing in the Daikin/Madoka stack
can do it.

## 2. What it does that Madoka doesn't

Madoka is a well-made *reactive* thermostat: measure room, compare to
setpoint, apply hysteresis, call for heat. It has no knowledge of the future
and no model of the building. Concretely, this app adds four things:

1. **Feedforward on weather.** Met Éireann hourly forecast is already in HA and
   carries temperature, wind speed, wind gust, cloud coverage, humidity and
   precipitation. Wind drives infiltration; cloud drives solar gain. Both are
   knowable hours ahead and neither is visible to Madoka.
2. **Solar gain anticipation.** Of 121 compressor-off segments, **74 were
   warming, not cooling** — gains dominate this house during the day. Heating
   into a sunny morning is pure waste; Madoka does it every time.
3. **Price arbitrage.** A full day-ahead price series exists
   (`sensor.dynamic_price_series`, with tomorrow published). With 3.2 kWh of
   shiftable storage inside a ±0.5 K band, preheating into cheap half-hours is
   the single largest identified saving.
4. **Cycling as an explicit cost.** The objective function penalises predicted
   demand that falls below the compressor's minimum modulated output — the
   thing app 1 can only react to after the fact.

## 3. Model

Start at **1R1C**, graduate to **2R2C** only if the residuals demand it. The
1R1C parameters are already measured; everything else has to be fitted.

```
C · dTi/dt = Q_heat − (UA + k_wind · v) · (Ti − To) + k_solar · I + Q_int
```

| Term | Status | Source |
|---|---|---|
| `C` = 6.5 kWh/K | **measured** | τ·UA |
| `UA` = 97 W/K | **measured** | daily energy balance |
| `Q_heat` | available | emoncms `hp` feed (thermal), ESPAltherma live |
| `Ti` | available | `sensor.indoor_temp` (ESPAltherma R1T), `sensor.broadlink_living_room_temperature` |
| `To` | available | `sensor.outdoor_air_temp`, forecast from `weather.home` |
| `v` (wind) | available | `weather.home` wind_speed + wind_gust, hourly forecast |
| `k_wind` | **to fit** | regress residuals against wind at matched ΔT |
| `I` (irradiance) | **proxy needed** | Forecast.Solar PV forecast is the best available proxy; `sensor.energy_production_today/tomorrow` are daily totals, so hourly has to come from the integration's own service or be reconstructed from `cloud_coverage` × sun elevation |
| `k_solar` | **to fit** | regress warming off-segments against the irradiance proxy |
| `Q_int` | **to fit** | residual, as a weekday/weekend hourly profile |

The fit is a straightforward least-squares on 45+ days of 5-minute emoncms
history, which is already downloaded and used by app 1's analysis. **No new
data collection is required to build the model** — only to validate it.

### A real obstacle: 2 indoor sensors is not "various sensors"

The entity inventory has exactly **two** independent indoor temperature
sources: `sensor.indoor_temp` (the ESPAltherma R1T reading, physically at the
Madoka) and `sensor.broadlink_living_room_temperature`. A single-zone 1R1C
model is honestly all that two sensors can support.

If per-room control or a multi-zone model is wanted, that is a **hardware
prerequisite, not a software feature**: BLE thermometers (Xiaomi LYWSD03MMC or
similar, ~€5–10 each) via the existing ESP32 Bluetooth proxy at
192.168.0.119. The room geometry is already modelled in `~/house-model/house.json`,
so the zoning would have somewhere to live. **Recommendation: build
single-zone first.** With one emitter circuit and no zone valves, a multi-zone
model has no actuator to act on anyway — extra sensors would improve the
*estimate* of mean house temperature, not enable zone control.

## 4. Controller

- **Horizon** 24 h, extended to 48 h when tomorrow's prices are published.
- **Step** 30 min. Not 15: writes go through the Onecta cloud API, which has a
  ~200 call/day budget that the integration's own polling already eats into.
  48 steps/day with a dead-band so unchanged setpoints are not rewritten keeps
  this comfortably inside budget. **This is the binding constraint on the whole
  design** and it is worth confirming before building.
- **Decision variable** the setpoint — *which* setpoint is the open question in
  §6.
- **Solver** start with a simple one. The search space is small enough that a
  coarse grid/greedy rollout over a handful of candidate schedules, scored by
  simulating the model forward, will do. No need for `cvxpy` on day one; the
  COP term makes it non-linear anyway.

**Objective — all four terms confirmed in scope, plus DHW as a second decision
variable** (weights to be tuned):

```
J = Σ  w_comfort · max(0, |Ti − Tsched| − band)²          comfort, hard-ish
   + w_cost    · price(t) · E(t)                           money
   + w_cycle   · max(0, Q_min_output − Q_demand(t))        cycling
   + w_cop     · (Tflow(t) − Tflow_min(t))                 efficiency
   + w_move    · |Δsetpoint|                               actuator wear / Onecta calls

where E(t) = Q_space(t)/COP(Tflow, To) + Q_dhw(t)/COP_dhw(Ttank, To)
```

The four weighted goals are not independent, and two of the pairs genuinely
conflict — which is the main reason to have one optimiser rather than four
heuristics:

- **cost vs COP**: preheating into a cheap window means heating when it is
  *colder* (overnight), which costs COP. Whether that trade pays depends
  entirely on the price spread, which the optimiser has and a human rule of
  thumb does not.
- **cycling vs COP**: the cycling term wants fewer, deeper, longer runs; the
  COP term wants the lowest flow temperature that satisfies comfort. These pull
  in opposite directions, and today's measurement says the cycling term should
  usually win at mild outdoor temperatures (where 70% of runs are short) and
  the COP term at cold ones (where runs are long anyway).

`COP(Tflow, To)` is fitted from this house's own data — 45 days of paired flow
temperature, outdoor temperature and reported COP are in hand, with the
project's 2.5%/K rule as a sanity check on the fit.

### DHW is in the optimiser from the start

Confirmed in scope, and on the measured numbers it may be the single biggest
term. On 2026-11-30 DHW took **64% of the day's electricity to deliver 51% of
the heat** — 2.37 kWh in for 8.48 kWh out, COP 3.57, against 6.18 for space
heating. It is also the easiest thing to move, because a hot tank is a store
with no comfort cost until someone opens a tap.

Second decision variable: **when to charge the tank** (and to what
temperature), subject to a hot-water-availability constraint. The optimiser
wants to place DHW charges where three things coincide:

1. **Cheap electricity** — from the day-ahead price series.
2. **Warm outdoor air** — DHW COP falls steeply with lift, so an afternoon
   charge at 12 °C beats a 03:00 charge at 4 °C, which directly opposes the
   cheap-rate instinct. This is a real trade the optimiser can resolve and a
   fixed schedule cannot.
3. **Solar surplus** — PV generation is measured (`pv1_power` south,
   `pv2_power` north), so self-consumption is schedulable.

Note this is where the comparable third-party case study got most of its
result: its ~30% saving came from moving DHW into a 7p/kWh window and running
off battery, **not** from its cycling controller. Worth keeping in view when
weighting the terms.

## 5. Relationship to app 1

This app **subsumes** app 1 rather than running alongside it. Two writers on
one actuator is the exact problem app 1 is currently stuck on (its finding
2c), and adding a third would be indefensible.

- App 1 is **reactive**: observe cycling, nudge the curve, wait 24 h.
- App 2 is **predictive**: foresee the conditions that cause cycling and shape
  demand so they do not arise.
- App 1's measured correlations (cycling vs outdoor band, vs room gap) become
  **validation targets** for app 2's model, which is a much better use of them.
- App 1's `core.py` detector stays useful as **instrumentation** — the thing
  that measures whether app 2 is working.

Suggested disposition: keep app 1 as the detector/metrics layer and the
published record of the analysis; retire its *actuator* path once app 2 can
write. The Onecta setback schedule also retires at that point, because app 2
generates the schedule. One writer, finally.

## 6. The decision that shapes everything: control authority

The reference unit runs `control_mode = roomTemperature`, so **Madoka holds
start/stop authority** and the weather-dependent curve only sets how hot the
water is. There are two viable architectures and they are genuinely different
projects:

**Option A — work through Madoka (write the room setpoint).**
The app computes an optimal room-setpoint *trajectory* and writes it ahead of
time; Madoka still does the start/stop. Lower risk, keeps every Daikin safety
and the existing user interface, degrades gracefully to a normal thermostat if
the app dies. But control is indirect and coarse: Madoka's hysteresis sits
between the app's intent and the compressor, and the app cannot directly stop
a short cycle.

**Option B — take authority (`control_mode = leavingWaterTemperature`).**
The app commands flow temperature directly and owns the thermostat function
entirely. Far more control, directly addresses the turndown problem, and makes
the cycling term in the objective genuinely actionable. But: Madoka is demoted
to a display, a bug or an AppDaemon outage leaves the house with no working
thermostat, and the comfort risk lands on an unproven model. A hard
watchdog/failsafe would be mandatory, not optional.

**Recommendation: A first, B later.** Prove the model in shadow mode under
option A, get a season of validated predictions, and only consider B once the
model has earned the trust. The model identification work is identical either
way, so nothing is wasted by deferring the decision — but the answer changes
what gets built in phase 3 onward.

## 7. Phasing

| Phase | What | Risk | Writes? |
|---|---|---|---|
| **0** | Confirm the Onecta write budget empirically; decide §6; optionally add BLE sensors | none | no |
| **1** | Fit `k_wind`, `k_solar`, `Q_int`, `COP(Tflow, To)` offline on the 45 days already downloaded; report fit quality honestly | none | no |
| **2** | **Shadow mode.** Run the forecaster live, publish what it *would* do and its 24 h-ahead temperature prediction as HA sensors. Log prediction vs outcome for 2–4 weeks. This is the phase that decides whether the project is real. | none | no |
| **3** | **Advisory.** Generate a daily schedule, require a human to accept it. | low | on accept |
| **4** | **Closed loop** with a comfort watchdog, hard setpoint bounds, and a dead-man switch that reverts to the Onecta schedule if the app stops publishing. | real | yes |

Phase 2 is the gate. If 24 h-ahead predictions are not within a few tenths of
a kelvin, the MPC objective is being optimised against a fiction and the
project should stop there.

## 8. Honest risks

- **Model error is comfort error.** A 67 h time constant cuts both ways: a bad
  decision is slow to show up *and* slow to correct. The forgiving part is that
  the house drifts at 0.2 K/h, so there is a lot of time to catch it.
- **Onecta rate limit is the hard architectural constraint.** Writes are cloud
  only; ESPAltherma cannot actuate. Everything about the step size follows from
  this.
- **The payoff may be modest on efficiency alone.** This house already runs at
  COP 5.5–6.2 for space heating. Realistic gains: cycling reduction, and price
  arbitrage. The arbitrage case is quantifiable before any code is written and
  **should be, in phase 1**, from the price series and C = 6.5 kWh/K.
- **Solar irradiance is a proxy, not a measurement.** A €15 BH1750 or a simple
  pyranometer on the ESP32 would turn `k_solar` from a fitted fudge factor into
  a measured input. Worth it given gains dominate this house.
- **DHW competes for the compressor** and is 64% of the electricity on a mild
  day. A predictive controller that ignores DHW scheduling is leaving the
  larger lever untouched — arguably DHW timing should be in the same optimiser
  from the start.
