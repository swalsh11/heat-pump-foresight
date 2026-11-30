# Probe calibration and sensor bias

Both this project and [heat-pump-anti-cycling](https://github.com/swalsh11/heat-pump-anti-cycling)
reason about heat output, and on this installation heat output is never
measured — it is computed:

```
Q = flow_rate / 60 × 4180 × (T_flow − T_return)
```

So COP, SCOP, the fitted heat-loss coefficient UA and everything derived from
them rest on three inputs: two temperatures and a flow rate. This document
records what those inputs are actually worth.

Reproduce with [`tools/probe_bias.py`](../tools/probe_bias.py).

## The installation has two independent measurement chains

This was not obvious and is the reason the analysis is possible at all. emoncms
archives both:

| Quantity | ESPAltherma chain | Separate heat meter |
|---|---|---|
| Flow temperature | `flow_temp` (= `Outlet PHE(R1T)`) | `heatmeter_FlowT` |
| Return temperature | `return_temp` (= `Inlet temperature(R4T)`) | `heatmeter_ReturnT` |
| Flow rate | `flow_rate` | `heatmeter_FlowRate` |
| Heat output | `heat_output_watts` | `heatmeter_Power` |

Note what is *not* independent: **emoncms is downstream of ESPAltherma**, not
parallel to it. Sampling Home Assistant and emoncms simultaneously every 20 s,
4 of 7 samples matched to 0.01 K and the rest were emoncms showing
ESPAltherma's previous value before catching up. Comparing those two validates
the pipeline, not the measurement. The real cross-check is **heat meter vs
ESPAltherma**.

## The only valid condition for comparing temperatures

Flow and return read the same water **only while it is circulating with no
heat being added** — pump on, compressor off. Then both pairs must agree, and
any residual ΔT is instrument differential bias.

Selection: `flow_rate > 0.5 L/min`, total electrical draw `< 120 W`, and at
least 4 consecutive samples so the loop has equalised.

### Result: all four water probes agree within 0.13 K

30-second data, 10 days, n = 2736:

| Pair | Median | sd | p05 | p95 |
|---|---|---|---|---|
| esp flow − esp return | **+0.100 K** | 0.124 | 0.00 | +0.20 |
| heat meter flow − return | **−0.006 K** | 0.425 | −0.06 | +0.11 |
| hm flow − esp flow | −0.129 K | 0.276 | −0.22 | −0.03 |
| hm return − esp return | −0.024 K | 0.150 | −0.11 | +0.07 |

Confirmed independently on 45 days of 5-minute data (n = 398): esp ΔT
+0.100 K, heat meter ΔT −0.014 K.

The heat meter's pair is the better-matched instrument (≈0.00 K against
ESPAltherma's +0.10 K). The cleanest individual readings in the whole dataset
come from the moment just before a DHW charge, when the pump is circulating
and the compressor has not yet fired:

```
11-21 05:34:40  esp 29.0/28.9  ΔT +0.10 | hm 28.9/29.0  ΔT −0.08
11-26 22:53:10  esp 22.2/22.2  ΔT +0.00 | hm 22.1/22.1  ΔT +0.02
```

**Temperature sensing is not this system's problem.** At a working ΔT of 4.4 K,
a +0.10 K differential is a ~2% heat error.

## The trap: "idle" is not "equilibrium"

A system merely sitting idle is **not** a valid comparison, and using it
produces a dramatic false positive. With the pump stopped, water stagnates and
each probe reads its own local environment rather than the loop.

Summer 2026, stretches with ≥4 h of continuous idleness (n = 1613):

| Hours idle | esp ΔT | heat meter ΔT | esp flow T | esp return T |
|---|---|---|---|---|
| 0–1 | +3.75 | +8.37 | 37.9 | 35.0 |
| 2–3 | +2.20 | +0.50 | 24.5 | 22.6 |
| 4–5 | +3.15 | +0.36 | 24.0 | 20.8 |
| 8–9 | +3.30 | +0.67 | 25.0 | 22.2 |
| 12–13 | +3.05 | +0.77 | 22.2 | 18.9 |

ESPAltherma reports a steady **+3.2 K** that never decays over 13 hours. Taken
at face value that is a huge probe bias — and it is not one, because the same
pair agrees to +0.10 K under circulation. A genuine 3.2 K offset would appear
in both conditions.

The explanation is positional: `Outlet PHE(R1T)` sits inside the unit beside
the plate heat exchanger and stays warm on standby, while `Inlet(R4T)` cools
toward ambient. Testing offset against gain shows no temperature dependence
(ΔT = 3.1, 2.8, 3.3, 3.0, 3.3, 3.0 across flow T 18→29 °C), so it is not a
scale error either. Note the heat meter's probes, mounted together on external
pipework, settle to ~0.5 K as expected.

**This cannot affect COP**, because heat is only ever computed while flow > 0.
It is recorded here so that nobody — including a future reading of this
repository — mistakes it for a calibration offset and "corrects" a 3.2 K error
that does not exist.

### Settled: tested over five days of continuous idleness

The obvious objection is that 4 h is not long enough — given *days* of
idleness, every sensor in a cold system ought to equilibrate. Searching
2026-04-15 → 2026-10-01 found a **121.5 h** stretch (29 May → 3 June) and a
**91.8 h** one. Equilibrium still never arrives, and the reason is now proven
rather than argued, by testing for a diurnal cycle across all deep-idle
samples (≥12 h continuous, n = 2923):

| Hour (UTC) | n | esp ΔT | esp flow T | outdoor |
|---|---|---|---|---|
| 00–03 | 545 | +2.80 | 18.2 | 16.5 |
| 06–09 | 227 | +1.80 | 16.4 | 16.5 |
| 09–12 | 344 | **+1.55** | 18.5 | 13.5 |
| 15–18 | 425 | +2.70 | 21.0 | 13.5 |
| 18–21 | 348 | **+3.40** | 22.3 | 14.5 |
| 21–24 | 362 | +3.10 | 19.7 | 16.5 |

After five days with no heat input anywhere, ESPAltherma's ΔT still swings
**1.55 → 3.40 K on a daily cycle**. A fixed instrument bias cannot vary with
time of day; a real thermal gradient driven by ambient and solar gain on the
unit's casing does exactly this. Individual samples reach −0.20 K, so the
*floor* is near zero — consistent with ~0.1 K of genuine bias plus a large
variable positional gradient.

Overall after ≥12 h idle: esp ΔT median +2.60 (sd 1.21), heat meter ΔT median
+0.84 (sd 0.71). The heat meter's probes, mounted together on external
pipework, show the same structure with smaller amplitude — as expected if the
mechanism is positional.

**Conclusion: there is no usable at-rest calibration on this system.** The
circulating-no-heat condition is the only valid one.

## The actual problem: a 21% flow-rate gain error

The two flow sensors disagree, consistently and by a lot.

| Measure | Value |
|---|---|
| Ratio hm/esp, all circulating (n = 14,108) | **1.212** (sd 0.064) |
| Ratio hm/esp, pump only (n = 2,736) | **1.223** (sd 0.026) |
| Linear fit | `hm_flow = +0.010 + 1.2109 × esp_flow`, R² = 0.971 |

An intercept of +0.010 L/min with a slope of 1.21 is a **pure gain error**, not
an offset. The ratio holds across the full operating range:

| esp flow band (L/min) | n | mean esp | mean hm | ratio |
|---|---|---|---|---|
| 5–7 | 1301 | 6.89 | 8.34 | 1.211 |
| 7–9 | 800 | 7.31 | 8.67 | 1.186 |
| 11–13 | 161 | 12.19 | 15.25 | 1.252 |
| 13–16 | 1385 | 15.04 | 18.38 | 1.222 |
| 16–20 | 489 | 17.09 | 20.46 | 1.198 |

### A specific, checkable hypothesis

**(22/20)² = 1.2100**, against a measured 1.212. A flow element that measures
*velocity* and multiplies by an assumed cross-sectional area produces exactly
an area-ratio error when configured for the wrong bore. One device being set
for 22 mm where the pipe is 20 mm (or 20 where it is 22) reproduces the
observed number almost exactly. For comparison, (28/25)² = 1.2544, which fits
less well.

So the first thing to check is not the sensors but the **configuration**: the
heat meter's programmed pipe bore / K-factor against the actual pipe, and the
Altherma's own expected flow-sensor scaling.

## What it costs, and why the direction matters

Space heating, excluding DHW (n = 1367):

| | Heat meter | ESPAltherma |
|---|---|---|
| Heat output (median) | 3206 W | 2770 W |
| Power ratio | 1.160 | — |
| **Instantaneous COP** | **5.69** | **4.90** |

(The power ratio 1.160 is lower than the flow ratio 1.212 because the ΔT
figures partly offset: 4.368 K heat meter vs 4.600 K esp.)

These two COPs bracket the truth. If the **heat meter** is the one over-reading:

| Quantity | As published | If heat meter is 21% high |
|---|---|---|
| Space-heating COP | 6.18 | ~5.3 |
| Heat loss coefficient UA | 97 W/K | ~83 W/K |
| Design heat loss | 2.33 kW | ~1.99 kW |
| **Oversize factor** | 2.6× | **3.0×** |

That makes the central argument of
[anti-cycling finding 14](https://github.com/swalsh11/heat-pump-anti-cycling/blob/main/REVIEW.md)
*stronger*, not weaker — the unit would be even more oversized relative to the
load, and the case for scheduling over curve-nudging firmer. But every
efficiency figure published in either repository moves.

## Metrology versus control — they are different problems

An important distinction, easily blurred:

- **The heat meter does not influence the heat pump.** It is a passive
  observer with no path into the control loop. It matters only for what gets
  *reported*.
- **The Altherma controls on its own on-board sensors** — R1T, R4T and its own
  flow sensor. ESPAltherma reads those same registers, so both apps in this
  family see exactly what the unit sees.

Consequences:

1. **Control decisions are made on good temperature data.** R1T/R4T agree to
   0.10 K under circulation, so the unit's ΔT and leaving-water control, and
   therefore the start/stop behaviour both projects analyse, rest on sound
   temperature sensing. App 1's detector uses compressor frequency, operating
   mode and defrost state, none of which is affected by any of this.
2. **But if the on-board flow sensor is the inaccurate one**, the unit believes
   it is moving ~6.9 L/min when it is really ~8.4. Its internal heat-output
   figure and its pump-speed control both inherit that error, so it would drive
   the pump harder than necessary to hit a flow or ΔT target. That is a
   control-side consequence, not merely a reporting one, and it is a reason to
   resolve the direction rather than just pick a meter for the graphs.

## Required measurement

Resolving which flow sensor is correctly scaled is **the single
highest-value measurement available on this system.** In rough order of
decisiveness:

1. **Check the configured pipe bore / K-factor** on the heat meter against the
   actual pipe, per the (22/20)² hypothesis above. Cheapest, and most likely to
   explain a clean 21%.
2. **Clamp-on ultrasonic flow meter** as a third opinion. Definitive if
   available.
3. **DHW tank energy balance** — a charge heats a known mass through a known
   ΔT, so solving for implied tank volume under each meter and comparing
   against the cylinder's nameplate identifies the liar. *Attempted: too noisy
   to decide.* Across 37 charges the implied volumes were 272 L (heat meter) vs
   234 L (ESPAltherma) at the median, but with sd ≈ 690 L — coil losses,
   stratification against a single mid-tank probe, and DHW flags spanning data
   gaps swamp the signal. Would need per-charge scrutiny with the cylinder
   volume known, not a bulk median.
4. **IR thermometer on bare pipework** — still worth doing, but note it tests
   *temperature*, which this analysis now shows is already good to 0.13 K. It
   would catch a load-dependent probe-contact error that the circulating test
   is blind to, which is the failure mode behind the 60% error in the case
   study that prompted this work.

## Where a correction belongs

Not inside either app. A template layer in Home Assistant, with the constants
in `input_number` helpers so they can be revised without editing templates:

```yaml
template:
  - sensor:
      - name: "Delta T Calibrated"
        unit_of_measurement: "K"
        state: >
          {{ ((states('sensor.flow_temp') | float
               - states('input_number.probe_flow_offset') | float)
              - states('sensor.return_temp') | float) | round(3) }}
      - name: "Flow Rate Calibrated"
        unit_of_measurement: "L/min"
        state: >
          {{ (states('sensor.flow_rate') | float
              * states('input_number.probe_flow_rate_scale') | float) | round(2) }}
```

Both apps then read the calibrated entities and inherit future corrections for
free — the reason this belongs in a shared layer.

**Do not apply any correction yet.** The temperature offset (+0.10 K, ~2% of
heat) is real but small, and applying it while a 21% flow-rate question is
open would create false precision. Set `probe_flow_offset` to 0.10 and
`probe_flow_rate_scale` to 1.0, and revisit the scale once the flow question is
settled.
