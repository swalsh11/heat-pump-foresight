# Field notes: curve, setback and modulation (Nov 2026)

← back to [README](../README.md)

Daikin Altherma (inverter, weather-compensated, room-thermostat feedback), emoncms heat meter + Home Assistant history,
mild-weather window 1 Oct - 21 Nov 2026 (outdoor mostly 6-12 C). "Run" = compressor power above 500 W with hot water excluded;
"short" = 5 minutes or less. One house, one winter's start: treat as a worked example, not a benchmark.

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
