# Probe calibration

Both this project and [heat-pump-anti-cycling](https://github.com/swalsh11/heat-pump-anti-cycling)
depend on flow and return water temperature, and on the heat output computed
from them. Neither ESPAltherma nor emoncms offers a calibration facility for
those probes, so any correction has to live in Home Assistant, in a layer both
apps read. This document records what the bias actually is.

## Why it matters more than it looks

Heat output is not measured; it is calculated:

```
Q = flow_rate / 60 x 4180 x (T_flow - T_return)
```

Verified against the live entities: 15.0 L/min × 3.0 K → 3135 W computed vs
3130 W reported, matching to 0.2%. The arithmetic is sound. Every error
therefore comes from the three inputs, and because ΔT is small — measured at
**2–3.5 K** during space heating on this house — the *relative* sensitivity to
a ΔT error is large. A 0.5 K differential error at ΔT 3 is a 17% heat error.

Only the **differential** bias matters for heat output. If both probes read
0.4 K high, ΔT and therefore Q are unaffected. If they disagree with each
other, Q is wrong in proportion.

## Measuring the differential bias with no instruments

When the circulation pump runs with the compressor off, water circulates with
no heat being added. Flow and return must converge to the same temperature.
**Whatever ΔT still reads under that condition is the differential bias.**

Selection: total electrical draw between 20 W and 90 W (pump only — the
compressor adds hundreds of watts), DHW inactive, and at least three
consecutive samples in that state so the loop has had time to equalise.

| Window | Samples | Mean ΔT | Median ΔT | p25 | p75 | p95 |
|---|---|---|---|---|---|---|
| 45 days @ 300 s | 938 | +0.140 K | **+0.100 K** | +0.10 | +0.10 | +0.20 |
| One day @ 60 s | 9 | +0.178 K | +0.200 K | +0.10 | +0.20 | +0.30 |

**Result: the flow probe reads ~0.10–0.14 K high relative to the return
probe.** The distribution is tight (p25 = p75 = 0.10 K over 938 samples), so
this is a genuine systematic offset rather than noise.

**Impact:** at a working ΔT of 3.3 K, heat output is **over-reported by about
3–4%**; at ΔT 5, about 2.5%. Good news in context — the third-party case study
that prompted this check found a ~60% *under*-read on a different unit. The
correction is small, but it is a correction, and it is the right sign to know
about before fitting a thermal model.

## What this method cannot catch

Three error sources survive it, and they are the ones capable of a large error:

1. **Flow-rate error.** The 15 L/min figure is an ESPAltherma register and
   enters the heat calculation linearly, so a 20% flow error is a 20% heat
   error. Entirely unverified. Nothing in the pump-only trick touches it.
2. **Load-dependent probe error.** A probe in poor thermal contact, or
   measuring pipe surface rather than water, reads close to correct at
   equilibrium and *diverges once heat is actually flowing*. The pump-only
   condition is an equilibrium condition, so it is blind to exactly this
   failure — **and this is the mode that produced the 60% error in the case
   study.**
3. **Gain (span) error.** The bias is measured at whatever temperature the loop
   happens to be sitting at during pump-only periods, roughly 20–32 °C. A probe
   with a scale error, as opposed to a pure offset, will misread differently at
   45–52 °C where DHW runs.

So this result **narrows** the uncertainty; it does not close it.

## Still required: one physical check

Peel back the lagging at the flow and return pipes near the unit and measure
both with an infrared thermometer or clamp-on probe, at matched positions,
while the compressor runs steadily. Compare against `sensor.flow_temp` and
`sensor.return_temp`. Separately, reconcile the 15 L/min flow reading against a
known steady heat output. That addresses all three residual error sources, and
until it is done the efficiency figures in both repositories should be read as
"as reported by the unit".

## Where the correction belongs

Not in either app. A template sensor pair in Home Assistant, consumed by both:

```yaml
template:
  - sensor:
      - name: "Flow Temp Calibrated"
        unit_of_measurement: "°C"
        state: >
          {{ (states('sensor.flow_temp') | float - 0.10) | round(2) }}
      - name: "Delta T Calibrated"
        unit_of_measurement: "K"
        state: >
          {{ ((states('sensor.flow_temp') | float - 0.10)
              - states('sensor.return_temp') | float) | round(2) }}
```

Put the offset in an `input_number` rather than hard-coding it, so it can be
updated when the physical check above is done without editing templates. Both
apps then point at the calibrated entities and inherit any future correction
for free — which is the actual reason this belongs in a shared layer and not
inside one app's config.

**Do not apply this correction to the thermal model until the physical check is
done.** A 3–4% correction is meaningless if the flow rate turns out to be 20%
off.
