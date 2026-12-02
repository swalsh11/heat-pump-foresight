"""Online calibration of the building model, with a learn -> converge -> lock life cycle.

Pure python (no Home Assistant imports) so it can be unit tested and replayed offline.

What it learns, from the 1 h-lead prediction error of the model:
  * three scalar corrections to the gain terms the winter data cannot pin down:
      solar gain (W per unit E-W solar index), a scale on the internal-gain profile,
      and a constant extra gain (W);
  * a per-hour-of-day heat bias (W) that soaks up whatever the scalars cannot.
Both use normalised-LMS steps with hard limits, so a bad sample cannot throw them far.

Life cycle (status):
  learning   adapting, not enough evidence yet
  converged  parameters stopped moving and the error stopped improving (learning mode)
  locked     frozen; the error is watched against the error at lock time
  diverged   locked, and the error has grown well past the lock-time error
  diverging  still learning, but a parameter is pinned at its limit or the error is rising
Each transition into diverged/diverging raises an event the caller turns into a notification.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Dict, List, Optional

MODE_LEARN = "learn"
MODE_LOCKED = "locked"

# hard limits on the learned corrections
LIM_SOLAR_W = (-1465.0, 1535.0)      # added to k_solar_2n_w (0 .. 3000 W absolute)
LIM_GAIN_SCALE = (-0.5, 0.5)         # internal-gain scale = 1 + value
LIM_CONST_W = (-400.0, 400.0)
LIM_BIAS_W = (-300.0, 300.0)
MAX_RESID_W = 2500.0                 # ignore wild single samples beyond this

MIN_SAMPLES_CONVERGE = 96            # about two days at one sample per 30 min
WINDOW = 48                          # samples compared when judging convergence / divergence
DRIFT_TOL = 0.10                     # normalised parameter drift over WINDOW below this = settled
IMPROVE_TOL = 1.05                   # recent rmse must not beat the earlier window by more than 5 %
DIVERGE_FACTOR = 1.5                 # locked: rmse above base * this ...
DIVERGE_MARGIN_K = 0.15              # ... and above base + this
RECOVER_FACTOR = 1.2
NOISE_FLOOR_K = 0.05                 # below this both windows count as equally good


class Calibrator:
    def __init__(self, mode: str = MODE_LEARN, auto_lock: bool = False,
                 mu_theta: float = 0.03, mu_bias: float = 0.08):
        self.mode = mode
        self.auto_lock = auto_lock
        self.mu_theta = mu_theta
        self.mu_bias = mu_bias
        self.theta: List[float] = [0.0, 0.0, 0.0]        # d_solar_w, d_gain_scale, d_const_w
        self.bias: List[float] = [0.0] * 24              # W by local hour
        self.n = 0
        self.errs: deque = deque(maxlen=2 * WINDOW)      # |1 h error| history, K
        self.snaps: deque = deque(maxlen=WINDOW + 1)     # parameter snapshots for drift
        self.lock_rmse: Optional[float] = None
        self.locked_at_n: Optional[int] = None
        self.status = "learning"
        self.events: List[dict] = []                     # pending notifications for the caller
        self._div_flag = False
        self._pinned = 0
        self._best_rmse: Optional[float] = None

    # ------------------------------------------------------------------ apply
    def apply(self, p):
        """Return Params with the learned corrections applied."""
        from dataclasses import replace
        return replace(
            p,
            k_solar_2n_w=min(3000.0, max(0.0, p.k_solar_2n_w + self.theta[0])),
            gain_scale=1.0 + self.theta[1],
            q_bias_2n_w=p.q_bias_2n_w + self.theta[2],
            bias_w_by_hour=tuple(self.bias),
        )

    # ----------------------------------------------------------------- update
    def update(self, hour: int, err_k: float, resp_k_per_kw: float,
               solar_idx: float, gain_kw: float) -> None:
        """One scored 1 h prediction. err_k = actual - predicted; resp = K of indoor
        temperature per kW of extra heat over that hour; solar_idx / gain_kw = the mean
        regressors over the hour the prediction covered."""
        self.n += 1
        self.errs.append(err_k)
        if self.mode == MODE_LEARN and resp_k_per_kw > 1e-3:
            r = max(-MAX_RESID_W, min(MAX_RESID_W, 1000.0 * err_k / resp_k_per_kw))
            x = (solar_idx, gain_kw, 1.0)
            den = sum(v * v for v in x) + 0.2
            lims = (LIM_SOLAR_W, LIM_GAIN_SCALE, LIM_CONST_W)
            scale = (1.0, 1.0 / 1000.0, 1.0)     # gain term is per kW; keep step sizes sensible
            pinned = False
            for i in range(3):
                step = self.mu_theta * x[i] * r / den * scale[i]
                lo, hi = lims[i]
                self.theta[i] = min(hi, max(lo, self.theta[i] + step))
                pinned = pinned or self.theta[i] in (lo, hi)
            h = hour % 24
            self.bias[h] = min(LIM_BIAS_W[1], max(LIM_BIAS_W[0], self.bias[h] + self.mu_bias * r / (1.0 + 0.2)))
            self._pinned = self._pinned + 1 if pinned else 0
            self.snaps.append(tuple(self.theta) + (sum(self.bias) / 24.0,))
        self._evaluate()

    # --------------------------------------------------------------- analysis
    def _rmse(self, vals) -> Optional[float]:
        vals = list(vals)
        return math.sqrt(sum(v * v for v in vals) / len(vals)) if vals else None

    def recent_rmse(self) -> Optional[float]:
        return self._rmse(list(self.errs)[-WINDOW:])

    def _drift(self) -> Optional[float]:
        if len(self.snaps) <= WINDOW:
            return None
        a, b = self.snaps[0], self.snaps[-1]
        norm = (300.0, 0.3, 150.0, 100.0)
        return max(abs(b[i] - a[i]) / norm[i] for i in range(4))

    def _evaluate(self) -> None:
        prev = self.status
        recent = self.recent_rmse()
        if self.mode == MODE_LOCKED:
            base = self.lock_rmse if self.lock_rmse is not None else recent
            last = self._rmse(list(self.errs)[-24:])
            if base is not None and last is not None and len(self.errs) >= 12:
                if (not self._div_flag and last > max(DIVERGE_FACTOR * base, base + DIVERGE_MARGIN_K)):
                    self._div_flag = True
                elif self._div_flag and last < RECOVER_FACTOR * base:
                    self._div_flag = False
            self.status = "diverged" if self._div_flag else "locked"
        else:
            self.status = "learning"
            if self.n >= MIN_SAMPLES_CONVERGE and len(self.errs) >= 2 * WINDOW:
                older = self._rmse(list(self.errs)[:WINDOW])
                drift = self._drift()
                if recent is not None and older is not None and drift is not None \
                        and drift < DRIFT_TOL and (recent * IMPROVE_TOL >= older or older < NOISE_FLOOR_K):
                    self.status = "converged"
                if self._best_rmse is None or recent < self._best_rmse:
                    self._best_rmse = recent
                if (self._pinned >= 24) or (recent is not None and self._best_rmse
                                            and recent > 2.0 * self._best_rmse and recent > 0.3):
                    self.status = "diverging"
            if self.status == "converged" and self.auto_lock:
                self.lock()
        if self.status != prev and self.status in ("diverged", "diverging", "converged", "locked"):
            self.events.append({"kind": self.status, "rmse": recent, "lock_rmse": self.lock_rmse,
                                "n": self.n})

    # ------------------------------------------------------------ mode control
    def lock(self) -> None:
        if self.mode == MODE_LOCKED:
            return
        self.mode = MODE_LOCKED
        self.lock_rmse = max(0.05, self.recent_rmse() or 0.05)
        self.locked_at_n = self.n
        self._div_flag = False
        self.status = "locked"
        self.events.append({"kind": "locked", "rmse": self.lock_rmse, "lock_rmse": self.lock_rmse, "n": self.n})

    def unlock(self) -> None:
        self.mode = MODE_LEARN
        self.lock_rmse = None
        self.locked_at_n = None
        self._div_flag = False
        self.snaps.clear()
        self.status = "learning"

    def reset(self) -> None:
        self.__init__(mode=MODE_LEARN, auto_lock=self.auto_lock, mu_theta=self.mu_theta, mu_bias=self.mu_bias)

    def pop_events(self) -> List[dict]:
        ev, self.events = self.events, []
        return ev

    # -------------------------------------------------------------- reporting
    def summary(self) -> Dict:
        return {
            "mode": self.mode, "status": self.status, "samples": self.n,
            "rmse_1h_recent": None if self.recent_rmse() is None else round(self.recent_rmse(), 3),
            "rmse_at_lock": None if self.lock_rmse is None else round(self.lock_rmse, 3),
            "drift": None if self._drift() is None else round(self._drift(), 3),
            "d_solar_w": round(self.theta[0], 1), "gain_scale": round(1.0 + self.theta[1], 3),
            "d_const_w": round(self.theta[2], 1),
            "bias_w_by_hour": [round(b) for b in self.bias],
            "auto_lock": self.auto_lock,
        }

    # ------------------------------------------------------------ persistence
    def to_dict(self) -> dict:
        return {"mode": self.mode, "auto_lock": self.auto_lock, "theta": self.theta, "bias": self.bias,
                "n": self.n, "errs": list(self.errs), "snaps": [list(s) for s in self.snaps],
                "lock_rmse": self.lock_rmse, "locked_at_n": self.locked_at_n,
                "div": self._div_flag, "best": self._best_rmse}

    def load_dict(self, d: dict) -> None:
        try:
            self.mode = d.get("mode", MODE_LEARN)
            if self.mode not in (MODE_LEARN, MODE_LOCKED):
                self.mode = MODE_LEARN
            th = [float(v) for v in d["theta"]]
            bi = [float(v) for v in d["bias"]]
            if len(th) != 3 or len(bi) != 24:
                raise ValueError("shape")
            self.theta, self.bias = th, bi
            self.n = int(d.get("n", 0))
            self.errs = deque((float(v) for v in d.get("errs", [])), maxlen=2 * WINDOW)
            self.snaps = deque((tuple(float(v) for v in s) for s in d.get("snaps", [])), maxlen=WINDOW + 1)
            self.lock_rmse = d.get("lock_rmse")
            self.locked_at_n = d.get("locked_at_n")
            self._div_flag = bool(d.get("div", False))
            self._best_rmse = d.get("best")
            self._evaluate()
            self.events = []          # a restart is not a transition worth a notification
        except (KeyError, TypeError, ValueError):
            self.reset()
