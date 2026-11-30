"""Room-setpoint schedule for the planner (pure, no Home Assistant imports).

The heat pump already runs its own schedule (setbacks, a warmer daytime). Foresight needs it as the
BASELINE it plans around, so it neither fights it nor measures itself against a flat setpoint. Two sources:

  typed   one line per change, "HH:MM temperature", same every day, e.g.
              05:00 21
              08:00 19
              15:00 21
              22:00 19
          Each line holds until the next one; the last line wraps past midnight to the first.
  learned the schedule is observed from the room-setpoint entity on a 30 minute grid, kept per weekday,
          and replayed forward. Until it has seen a slot it falls back to the all-days median, then to
          None (the planner uses its flat comfort target).
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SLOTS_PER_DAY = 48          # 30 minute grid
KEEP = 8                    # observations kept per (weekday, slot)


def parse_text(text: str) -> List[float]:
    """Typed schedule -> 48 setpoints (one per half hour, local time). Raises ValueError on bad input."""
    rows: List[Tuple[int, float]] = []
    for raw in (text or "").splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        parts = line.replace("=", " ").replace(",", " ").split()
        if len(parts) != 2:
            raise ValueError(f"expected 'HH:MM temperature', got {raw!r}")
        hh, mm = parts[0].split(":")
        minute = int(hh) * 60 + int(mm)
        if not 0 <= minute < 1440:
            raise ValueError(f"time out of range: {parts[0]}")
        temp = float(parts[1])
        if not 5 <= temp <= 30:
            raise ValueError(f"temperature out of range: {temp}")
        rows.append((minute, temp))
    if not rows:
        raise ValueError("no schedule lines")
    rows.sort()
    out = []
    for slot in range(SLOTS_PER_DAY):
        m = slot * 30
        val = rows[-1][1]                      # wraps: before the first line the last line is still in force
        for minute, temp in rows:
            if minute <= m:
                val = temp
        out.append(val)
    return out


def slot_of(local: datetime) -> int:
    return local.hour * 2 + (1 if local.minute >= 30 else 0)


class ScheduleLearner:
    """Remembers the setpoint seen in each (weekday, half-hour) and predicts it."""

    def __init__(self, data: Optional[Dict] = None) -> None:
        self.cells: Dict[str, List[float]] = {}
        self.n_obs = 0
        if data:
            self.cells = {k: [float(x) for x in v] for k, v in data.get("cells", {}).items()}
            self.n_obs = int(data.get("n_obs", 0))

    def to_dict(self) -> Dict:
        return {"cells": self.cells, "n_obs": self.n_obs}

    @staticmethod
    def _key(weekday: int, slot: int) -> str:
        return f"{weekday}:{slot}"

    def observe(self, local: datetime, setpoint: Optional[float]) -> None:
        if setpoint is None or not 5 <= setpoint <= 30:
            return
        cell = self.cells.setdefault(self._key(local.weekday(), slot_of(local)), [])
        cell.append(round(float(setpoint), 2))
        del cell[:-KEEP]
        self.n_obs += 1

    def observe_many(self, rows: Iterable[Tuple[datetime, Optional[float]]]) -> None:
        for t, v in rows:
            self.observe(t, v)

    def predict(self, local: datetime) -> Optional[float]:
        slot = slot_of(local)
        own = self.cells.get(self._key(local.weekday(), slot))
        if own:
            return statistics.median(own)
        allday = [x for wd in range(7) for x in self.cells.get(self._key(wd, slot), [])]
        return statistics.median(allday) if allday else None

    def coverage(self) -> float:
        """Fraction of the 7 x 48 week grid with at least one observation."""
        return len(self.cells) / (7 * SLOTS_PER_DAY)


def baseline_for(starts: Sequence[datetime], typed: Optional[List[float]] = None,
                 learner: Optional[ScheduleLearner] = None, tz=None) -> Optional[List[float]]:
    """Per-slot baseline setpoints for the planner, or None if unknown (planner stays flat).

    ``starts`` are the planning slots (30 minutes). Typed wins if given. A learned schedule with gaps is
    filled forward from the last known value; with no data at all the result is None."""
    vals: List[Optional[float]] = []
    for s in starts:
        local = s.astimezone(tz) if tz else s
        if typed is not None:
            vals.append(typed[slot_of(local)])
        elif learner is not None:
            vals.append(learner.predict(local))
        else:
            vals.append(None)
    if all(v is None for v in vals):
        return None
    last = next(v for v in vals if v is not None)       # leading gaps take the first known value
    out = []
    for v in vals:
        last = v if v is not None else last
        out.append(last)
    return out


def grid_from_states(states: Sequence[Tuple[datetime, Optional[float]]], start: datetime, end: datetime,
                     tz=None) -> List[Tuple[datetime, Optional[float]]]:
    """Time-ordered (timestamp, setpoint) state changes -> a 30 minute grid of (local time, value)."""
    out: List[Tuple[datetime, Optional[float]]] = []
    ordered = sorted(states, key=lambda x: x[0])
    i, cur = 0, None
    t = start
    while t < end:
        while i < len(ordered) and ordered[i][0] <= t:
            cur = ordered[i][1]
            i += 1
        out.append(((t.astimezone(tz) if tz else t), cur))
        t += timedelta(minutes=30)
    return out
