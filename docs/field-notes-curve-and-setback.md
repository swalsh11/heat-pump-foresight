# Field notes: curve, setback and modulation (Nov 2026)

← back to [README](../README.md)

Daikin Altherma (inverter, weather-compensated, room-thermostat feedback), emoncms heat meter + Home Assistant history,
mild-weather window 1 Oct - 21 Nov 2026 (outdoor mostly 6-12 C). "Run" = compressor power above 500 W with hot water excluded;
"short" = 5 minutes or less (see the 6 Dec correction below on the 500 W threshold). One house, one winter's start: treat as a worked example, not a benchmark.

> **Correction (6 Dec 2026): the 500 W run threshold was wrong for mild weather.** At low outdoor temperatures the compressor modulates down to
> 300-700 W (43% of heated samples were under 500 W), so a 500 W threshold split continuous low-modulation runs into many fake short runs.
> With "on" = above 200 W (idle draw is under 40 W for 90% of samples) the picture changes: the run counts and short-run shares below,
> and findings 1-3 in particular, overstate short cycling at 8-14 C. Treat their *direction* as unconfirmed until redone at 200 W.
> Corrected comparison, same outdoor bins (space heating, 200 W threshold):
>
> | Outdoor | Before setbacks (to 7 Nov): starts/24 h, share <=5 min | Latest settings (from 21 Nov): starts/24 h, share <=5 min |
> |---|---|---|
> | 4-6 C | 5.4, 0% | 2.2, 0% |
> | 6-8 C | 4.7, 0% | 4.8, 0% |
> | 8-10 C | 22.1, 33% | 4.4, 0% |
> | 10-12 C | 26.3, 56% | 7.1, 22% |
> | 12-14 C | n/a | 14.3, 44% |
>
> So the latest settings (curve 48 @ -10 C / 25 @ +20 C) hold mild-weather runs long (mean 90-140 min between 6 and 12 C); short cycling returns above about 12 C.
> The 3-hour block table and the setback findings need the same re-run. Method note: pick the threshold from your own data (see below).

## What happened

| Date | Change |
|---|---|
| 25 Oct | Weather curve lowered from 50 @ -10 C / 25 @ +20 C to 48 @ -10 C / 22 @ +20 C |
| ~16 Nov | Room setback raised to 20 C |
| 18 Nov | Setback schedule: 19 C for 22:00-05:00 and 08:00-15:00 |
| 21 Nov | Warm end of curve raised to 25 C @ +20 C; max modulation 5 -> 10 K |

## Findings

1. **A lower curve means shorter runs at the same weather.** Mean run at 9-12 C outdoors fell from 5.0 min (previous winter) to 2.6 min after
   the curve change; at 6-9 C from 9.5 to 7.1 min. Lower flow target = less heat per degree = demand falls below the compressor's
   minimum output sooner. Part of it pre-dated the change (the unit was already cycling in mild October weather).
2. **A shallow setback is the worst setback.** Setting the setback only 1 K below the room's natural overnight level (20 C vs ~20.5-21 C)
   kept the room hovering on the thermostat threshold. Short starts between 00:00 and 06:00 went from about 1 a day to about 15.
   The heat request was on 54% of the night but the compressor ran 16% of it.
3. **A deep, long setback gives clean idle periods but moved the cycling to the evening.** With 19 C schedules the pump drew ~14 W for
   six hours in the day (clean), but starts per day in the evening (18:00-24:00) went from ~30 to ~61. The house barely cools
   (room still 21.0-21.1 C at 05:00), so the benefit is run-hours saved, not a bigger recovery run.
4. **The Madoka's modulation is not the cause.** Computing offset = logged flow setpoint minus the curve value at the same outdoor
   temperature (curve in force at the time): over 14-21 Nov the mean offset was -0.5 K, 5th-95th percentile -2.7 to +1.7 K, and it reached the
   +/-5 K limit about 1% of the time. Across 44 days the correlation between daily starts and mean offset was 0.12 (0.20 after removing outdoor
   temperature). The room feedback trims about 2 K off the flow while the room is above its target, but it does not explain the cycling.
   So raising max modulation from 5 to 10 changes little here.

Starts per day by 3-hour block (space heating only):

| Block | 8-15 Nov | 16-17 Nov (setback 20) | 18-21 Nov (19 C schedule) |
|---|---|---|---|
| 00-03 | 0 | 7.5 | 0.2 |
| 03-06 | 2.4 | 12.0 | 5.8 |
| 06-09 | 16.1 | 11.5 | 14.2 |
| 09-15 | 9.4 | 17.0 | 8.3 |
| 15-18 | 28.1 | 21.0 | 19.8 |
| 18-21 | 22.2 | 12.0 | 39.5 |
| 21-24 | 8.2 | 4.0 | 22.0 |

## Method (reusable)

- Compressor runs from a power feed sampled every 30 s; exclude DHW using the DHW-active flag; count starts, share of runs <=5 min, mean run.
- Madoka offset = `flow_setpoint - curve(outdoor)`, with the curve parameters in force at each timestamp. Clamp outdoor to the curve's end points.
- Compare like-for-like outdoor-temperature bins, never raw daily totals (mild days cycle more whatever the settings).
- Keep a dated change log: the cause of a change in cycling is only recoverable if the date of each change is.

## Heat loss: measured against the BER (Dec 2026)

A house-level cross-check of the assessed heat loss, using the heat meter (space-heating heat only, hot water excluded), Home Assistant outdoor
temperature and room temperatures, one daily balance per day: `UA = (heat to space + useful gains) / ((indoor - outdoor) x 24 h)`.

- **Measured UA about 170 W/K** (11 days from 22 Nov to 5 Dec with 10 K or more indoor-outdoor difference; 164-175 depending on which room sensor is
  used, plausible range 155-180 W/K). The BER-implied figure for the same house is **256 W/K**, so the measured loss is about two thirds of the assessed one.
- **Where the BER overstates, from the construction documents** (unverified by a calculation inside the BER workbook, which cannot be recalculated outside Excel):
  1. *Floor, about 8 W/K (up to 15).* The assessed slab U-value (0.64 W/m2K) is what the ISO 13370 method gives for an **uninsulated** slab of this size; the house has 25 mm EPS under the slab, but on inspection only part of it (taken as 50%) is covered, which gives a blended U of about 0.54 and a floor saving of about 8 W/K (15 W/K if fully covered). The value was a typed-in number, not calculated from the insulation.
  2. *Thermal bridging, up to about 25 W/K.* The assessment uses the default y = 0.15 (about 51 W/K over about 340 m2 of envelope). The measured total only leaves room for ventilation if y is nearer 0.08-0.10. The slab-edge junction (about 6 W/K at a default 0.16 W/mK over about 38 m) is part of that.
  3. *Ventilation and infiltration, the remainder.* The BER leaves about 75 W/K for it after fabric and bridging; the measured balance leaves 20-30 W/K.
- **Wall check.** The documented build-up (render, 100 mm block, 75 mm bead-filled cavity, 100 mm block, 25 mm insulation, 16 mm plasterboard) calculates to U of about 0.29, in line with the assessed 0.30, so the walls are not the discrepancy.
- **Useful gains used: about 840 W** (appliances and people from the useful-gains sensor, minus a server that lives in an outbuilding, plus about 65 W of hot-water-cylinder standing loss in the hot press, measured from overnight tank cooling). A +-150 W error in gains moves UA by about +-9 W/K; December solar gain (about 100-150 W average, not included) would lower it by about 10 W/K.
- **Biggest remaining uncertainties:** only two room sensors, both on the ground floor (living room about 21.0 C, hall about 20.2 C), so the whole-house mean is a guess (upstairs cooler would raise UA by 5-10 W/K); the heat meter's flow reading is validated against the manufacturer curve only to about +-10%; one week-long cold spell is missing (no days below 4 C with enough data).
- Tools: `fabric_ua.py` (fabric by element, slab per ISO 13370, bridging scenarios) in [heat-pump-cycling](https://github.com/swalsh11/heat-pump-cycling); the foresight heat-loss sensor gives the same quantity continuously (about 205 +- 57 W/K over a year, 186 over the last 90 days, before the gains corrections above).
