"""Pure-python core for heat-pump-foresight (phase 1, SHADOW MODE).

No Home Assistant / AppDaemon / numpy imports: everything here is a plain
function of plain data so it can be unit-tested offline and replayed against
recorder history (tools/backtest.py) through the exact code path the live app
uses.

Model (single zone, 1R1C, plan section 3)::

    C dTi/dt = Q_heat - (UA + k_wind v)(Ti - To) + k_solar S + Q_int      (legacy one-node model)

Default building model (``Params.two_node``): two nodes, an AIR node Ta (what the room sensor reads, with
the radiators and furnishings, time constant ~1-2 h) and a slow fabric MASS node Tm (days)::

    Ca dTa/dt = Q + (Tm - Ta)/Ram - (Ta - To)/Rao + k_solar S + q_bias
    Cm dTm/dt = (Ta - Tm)/Ram - (Tm - To)/Rmo

fitted by tools/fit_2r2c.py. Tm is not measured: the app tracks it from the room and outdoor history
(``advance_mass``) and passes it in as ``Inputs.tm0``.

Plant: the heat pump delivers whatever the (idealised) room thermostat asks
for, but cannot modulate below ``q_min_kw``. Demand below that is served by
duty-cycling, which is counted as a *start* and is priced (cycling term).
DHW is a second decision variable: charge start slots; the 3-way valve makes
space heating and DHW mutually exclusive within a slot.

All units: kW / kWh / K / hours / cents per kWh. Slots are ``step_min`` long.
"""
from __future__ import annotations

import math
from functools import lru_cache
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple

try:  # package import in Home Assistant, flat import in the tests
    from . import design_curve
except ImportError:  # pragma: no cover
    import design_curve  # type: ignore

try:  # zoneinfo is stdlib on 3.9+, tzdata may be missing on odd installs
    from zoneinfo import ZoneInfo
    _DUBLIN = ZoneInfo("Europe/Dublin")
except Exception:  # pragma: no cover
    _DUBLIN = timezone.utc


# --------------------------------------------------------------------------
# Parameters
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Params:
    # --- building (measured, plan section 1) ---
    c_kwh_per_k: float = 6.5
    ua_w_per_k: float = 97.0
    k_wind_w_per_k_per_ms: float = 0.0     # to fit; 0 until residuals demand it
    k_solar_w: float = 0.0                 # W of gain at solar index 1.0 (to fit)
    q_int_w: float = 0.0                   # internal gains (to fit)
    # --- two-node building model: hourly fit over 366 days (13 runs, Feb 2025 - Nov 2026) with the useful
    # internal gains (appliances, people) held at their estimated values, validated by leaving out each of 7
    # seasonal periods in turn (tools/fit_2r2c.py). Ca sits on its upper bound (6) and Cm is capped at 40: the fast
    # time constant (~1.5 h) is well determined, the split between the nodes is not.
    two_node: bool = True
    ca_kwh_per_k: float = 6.0              # air + radiators + furnishings: fast node
    cm_kwh_per_k: float = 40.0             # fabric: slow node (poorly identified, capped)
    r_am_k_per_kw: float = 0.2929          # air <-> mass
    r_ao_k_per_kw: float = 8.841           # air -> outdoors (ventilation, glazing)
    r_mo_k_per_kw: float = 13.210          # mass -> outdoors
    k_solar_2n_w: float = 1465.0           # W of gain per unit east-west solar index (clear sky); small in winter
    q_bias_2n_w: float = 0.0               # constant extra gain (0: the gains below are explicit)
    # Useful internal gains (appliances and people), W by local hour of day. Placeholder: flat 650 W; enter your own
    # in Configure > House (e.g. 0.65 x the rest-of-house electricity plus about 4 people).
    internal_gain_w_by_hour: Tuple[float, ...] = (650.0,) * 24
    solar_faces: Tuple[Tuple[float, float], ...] = ((90.0, 0.5), (270.0, 0.5))   # (bearing deg, weight): where the glazing faces
    gain_scale: float = 1.0                # learned scale on the internal-gain profile (learn.py)
    bias_w_by_hour: Tuple[float, ...] = (0.0,) * 24   # learned per-hour heat bias, W (learn.py)
    # Reference only: the BER/DEAP heat loss indicator and floor area (HLI x area = calculated loss coefficient).
    ber_hli_w_per_k_m2: float = 2.0
    floor_area_m2: float = 100.0
    # --- plant ---
    q_min_kw: float = 1.8                  # ASSUMPTION: turndown floor of the 6 kW unit
    q_max_kw: float = 6.0
    eta_space: float = 0.50                # fraction of Carnot, space heating (fit from data)
    eta_dhw: float = 0.50
    carnot_hot_offset_k: float = 2.0       # condensing approach
    carnot_cold_offset_k: float = 3.0      # evaporator approach
    cop_min: float = 1.5
    cop_max: float = 8.0
    cycling_cop_penalty: float = 0.10      # fractional COP loss in a duty-cycled slot
    # "carnot": eta x Carnot (default). "design": manufacturer ecodesign curve (design_curve.py) x design_cop_derate.
    # "design" also takes q_min from the declared part-load capacity (about 3.2-3.9 kW) instead of q_min_kw.
    cop_model: str = "carnot"
    design_cop_derate: float = 0.85        # field/lab ratio: measured 0.94-0.99 below 4 C, 0.73-0.82 above 6 C
    # emitter: Tflow = Ti + emitter_a * Q_kw ** emitter_inv_n
    emitter_a: float = 6.3
    emitter_inv_n: float = 0.77
    flow_min_c: float = 25.0
    flow_max_c: float = 45.0
    # --- DHW ---
    tank_c_kwh_per_k: float = 0.29         # ~250 L
    tank_ua_w_per_k: float = 2.8
    tank_set_c: float = 45.0
    tank_min_c: float = 40.0               # availability constraint
    tank_trigger_c: float = 41.0           # reactive (baseline) charge trigger
    q_dhw_kw: float = 3.0                  # thermal charge rate
    dhw_hot_offset_k: float = 8.0          # HP outlet above tank target
    # hot-water draw, kWh thermal into the tank per local hour of day
    dhw_draw_kwh_by_hour: Tuple[float, ...] = (
        0.05, 0.02, 0.02, 0.02, 0.02, 0.05, 0.25, 0.60, 0.40, 0.15, 0.10, 0.10,
        0.15, 0.10, 0.08, 0.08, 0.10, 0.25, 0.45, 0.45, 0.25, 0.15, 0.10, 0.05)
    # --- comfort ---
    comfort_target_c: float = 20.8
    comfort_band_c: float = 0.5
    setpoint_levels_k: Tuple[float, ...] = (-1.0, -0.5, 0.0, 0.5, 1.0)
    # --- tariff / PV ---
    export_c_per_kwh: float = 15.0         # value of a PV kWh not self-consumed
    # --- objective weights ---
    w_comfort_c_per_k2h: float = 300.0     # cents per K^2 per hour outside band
    w_cycle_c_per_start: float = 4.0       # cents per compressor start
    w_cop_c_per_k_h: float = 0.3           # cents per K of flow temp above minimum, per hour
    w_move_c_per_k: float = 1.5            # cents per K of setpoint change (Onecta writes)
    w_tank_c_per_k2h: float = 150.0        # cents per K^2 per hour under tank_min


@dataclass
class Inputs:
    """Everything the model needs for one planning horizon."""
    start: datetime                        # aware; slot 0 starts here
    step_min: int
    t_out: List[float]                     # per slot, degC
    wind_ms: List[float]
    solar_idx: List[float]                 # 0..1 clear-sky-equivalent, thermal gain proxy
    pv_kw: List[float]                     # forecast PV generation, kW
    price_c: List[float]                   # import price, cents/kWh
    ti0: float
    tank0: float
    # Optional separate import price for SPACE HEATING (cents/kWh). When set, space-heating energy is
    # costed at this and DHW energy at price_c. Use it when a battery effectively supplies the heating
    # load at a cheaper rate than the grid tariff, but does not cover hot-water charges.
    price_space_c: Optional[List[float]] = None
    # Optional per-slot BASELINE room setpoint (e.g. the heat pump's own schedule with its setbacks). The
    # comfort band, the baseline run and the planner's +-K moves are all taken around it. None = flat
    # Params.comfort_target_c.
    setpoint_base: Optional[List[float]] = None
    # Fabric (mass) node temperature for the two-node model. None = steady-state guess from ti0 and t_out[0].
    tm0: Optional[float] = None

    @property
    def n(self) -> int:
        return len(self.t_out)

    @property
    def dt_h(self) -> float:
        return self.step_min / 60.0


@dataclass
class SimResult:
    ti: List[float]                        # indoor temp at END of each slot
    tank: List[float]
    q_space_kw: List[float]
    q_dhw_kw: List[float]
    e_kwh: List[float]
    tflow: List[float]
    cost_c: float = 0.0                    # money only (net of PV self-consumption value)
    energy_kwh: float = 0.0
    starts: int = 0
    comfort_c: float = 0.0
    cycle_c: float = 0.0
    cop_c: float = 0.0
    move_c: float = 0.0
    tank_c: float = 0.0
    terminal_c: float = 0.0
    dhw_starts: List[int] = field(default_factory=list)
    cost_space_c: float = 0.0              # money split: space heating part of cost_c
    cost_dhw_c: float = 0.0                # money split: DHW part of cost_c
    space_cycles: int = 0                  # short-cycling space slots (excl. DHW starts)

    @property
    def objective(self) -> float:
        return (self.cost_c + self.comfort_c + self.cycle_c + self.cop_c
                + self.move_c + self.tank_c + self.terminal_c)


# --------------------------------------------------------------------------
# Physics helpers
# --------------------------------------------------------------------------
def carnot_cop(t_hot_c: float, t_cold_c: float, eta: float, p: Params) -> float:
    th = t_hot_c + p.carnot_hot_offset_k + 273.15
    tc = t_cold_c - p.carnot_cold_offset_k + 273.15
    lift = max(th - tc, 8.0)
    return min(p.cop_max, max(p.cop_min, eta * th / lift))


def space_cop(tflow: float, to: float, p: Params) -> float:
    if p.cop_model == "design":
        return min(p.cop_max, max(p.cop_min, p.design_cop_derate * design_curve.design_cop(to, tflow)))
    return carnot_cop(tflow, to, p.eta_space, p)


def q_min_for(to: float, tflow: float, p: Params) -> float:
    if p.cop_model == "design":
        return design_curve.min_output_kw(to, tflow)
    return p.q_min_kw


def flow_temp_for(q_kw: float, ti: float, p: Params) -> float:
    t = ti + p.emitter_a * max(q_kw, 0.0) ** p.emitter_inv_n
    return min(p.flow_max_c, max(p.flow_min_c, t))


def solar_elevation_deg(when: datetime, lat: float = 53.3, lon: float = -6.3) -> float:
    """Approximate solar elevation (NOAA-style, ~0.5 deg), good enough for a shape."""
    u = when.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    g = 2 * math.pi / 365.0 * (doy - 1 + (u.hour - 12) / 24.0)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    minutes = u.hour * 60 + u.minute + u.second / 60.0
    tst = (minutes + eqt + 4 * lon) % 1440
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    sin_el = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))


def solar_position(when: datetime, lat: float = 53.3, lon: float = -6.3) -> Tuple[float, float]:
    """(elevation, compass azimuth from north clockwise), degrees. Same approximations as solar_elevation_deg."""
    u = when.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    g = 2 * math.pi / 365.0 * (doy - 1 + (u.hour - 12) / 24.0)
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    minutes = u.hour * 60 + u.minute + u.second / 60.0
    tst = (minutes + eqt + 4 * lon) % 1440
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    sin_el = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    el = math.asin(max(-1.0, min(1.0, sin_el)))
    az_s = math.atan2(math.sin(ha), math.cos(ha) * math.sin(la) - math.tan(decl) * math.cos(la))  # from south, west +
    return math.degrees(el), (math.degrees(az_s) + 180.0) % 360.0


def solar_index_faces(when: datetime, cloud_pct: Optional[float], faces: Sequence[Tuple[float, float]],
                      lat: float = 53.3, lon: float = -6.3) -> float:
    """Solar-gain proxy for glazing on any set of vertical faces. ``faces`` = (compass bearing the face
    looks toward, weight); weights are the shares of the glazed area (normalised here)."""
    el, az = solar_position(when, lat, lon)
    if el <= 0.5:
        return 0.0
    sin_el = math.sin(math.radians(el))
    cos_el = math.cos(math.radians(el))
    am = 1.0 / (sin_el + 0.50572 * (el + 6.07995) ** -1.6364)
    dni = 0.7 ** (am ** 0.678)
    tot = sum(w for _, w in faces) or 1.0
    direct = dni * sum(w * max(0.0, cos_el * math.cos(math.radians(az - a))) for a, w in faces) / tot
    diffuse = 0.08 * sin_el
    c = 0.5 if cloud_pct is None else min(max(cloud_pct, 0.0), 100.0) / 100.0
    return (direct + diffuse) * (1 - 0.75 * c ** 3.4)


def solar_index_ew(when: datetime, cloud_pct: Optional[float], lat: float = 53.3, lon: float = -6.3) -> float:
    """Solar-gain proxy for a house whose glazing faces EAST and WEST (the south wall shaded).

    Clear-sky direct beam on a vertical east and a vertical west face (cos of the incidence angle, with air-mass
    attenuation) plus a little diffuse, averaged over the two faces, times the cloud factor. It peaks in the
    morning and the evening and is small at midday, unlike a south-facing or horizontal proxy."""
    return solar_index_faces(when, cloud_pct, ((90.0, 0.5), (270.0, 0.5)), lat, lon)


def solar_index(when: datetime, cloud_pct: Optional[float], lat: float = 53.3,
                lon: float = -6.3) -> float:
    """0..~1 thermal-gain proxy: clear-sky shape x Kasten-Czeplak cloud factor."""
    el = solar_elevation_deg(when, lat, lon)
    if el <= 0:
        return 0.0
    clear = math.sin(math.radians(el))
    c = 0.5 if cloud_pct is None else min(max(cloud_pct, 0.0), 100.0) / 100.0
    return clear * (1 - 0.75 * c ** 3.4)


def pv_profile_kw(starts: Sequence[datetime], step_min: int, daily_kwh_by_date: Dict,
                  lat: float = 53.3, lon: float = -6.3, tz=_DUBLIN) -> List[float]:
    """Spread each local day's Forecast.Solar daily total over a sun-elevation
    shape. (Forecast.Solar's own hourly series is not exposed as a REST entity.)"""
    shape = []
    for s in starts:
        mid = s + timedelta(minutes=step_min / 2)
        el = solar_elevation_deg(mid, lat, lon)
        shape.append(max(0.0, math.sin(math.radians(el))) ** 1.3 if el > 0 else 0.0)
    out = [0.0] * len(starts)
    dt_h = step_min / 60.0
    # normalise per local date over a full day of shape values
    days = {}
    for i, s in enumerate(starts):
        days.setdefault(s.astimezone(tz).date(), []).append(i)
    for d, idx in days.items():
        total = daily_kwh_by_date.get(d)
        if total is None:
            continue
        full = 0.0
        t0 = datetime(d.year, d.month, d.day, tzinfo=tz)
        for k in range(int(24 * 60 / step_min)):
            mid = t0 + timedelta(minutes=step_min * k + step_min / 2)
            el = solar_elevation_deg(mid, lat, lon)
            full += max(0.0, math.sin(math.radians(el))) ** 1.3 if el > 0 else 0.0
        if full <= 0:
            continue
        for i in idx:
            out[i] = total * shape[i] / (full * dt_h)
    return out


# --------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------
def _local_hour(start: datetime, k: int, step_min: int, tz=_DUBLIN) -> int:
    return (start + timedelta(minutes=step_min * k)).astimezone(tz).hour



# --------------------------------------------------------------------------
# Two-node building model helpers (pure python 2x2 linear algebra, no numpy)
# --------------------------------------------------------------------------
@lru_cache(maxsize=64)
def _disc2(ca: float, cm: float, ram: float, rao: float, rmo: float, dt_h: float):
    """Exact zero-order-hold discretisation of the two-node model.

    Returns (E, Bd) with x[k+1] = E x[k] + Bd [Q_eff, To], x = [Ta, Tm], Q_eff in kW."""
    a11, a12 = -(1 / ram + 1 / rao) / ca, (1 / ram) / ca
    a21, a22 = (1 / ram) / cm, -(1 / ram + 1 / rmo) / cm
    tr, det = a11 + a22, a11 * a22 - a12 * a21
    disc = max(0.0, tr * tr / 4 - det)
    l1, l2 = tr / 2 + math.sqrt(disc), tr / 2 - math.sqrt(disc)
    e1, e2 = math.exp(l1 * dt_h), math.exp(l2 * dt_h)
    if abs(l1 - l2) < 1e-12:
        E = [[e1 * (1 + (a11 - l1) * dt_h), e1 * a12 * dt_h], [e1 * a21 * dt_h, e1 * (1 + (a22 - l1) * dt_h)]]
    else:
        d = l1 - l2
        E = [[(e1 * (a11 - l2) - e2 * (a11 - l1)) / d, (e1 * a12 - e2 * a12) / d],
             [(e1 * a21 - e2 * a21) / d, (e1 * (a22 - l2) - e2 * (a22 - l1)) / d]]
    # Bd = A^-1 (E - I) B, B = [[1/ca, 1/(rao ca)], [0, 1/(rmo cm)]]
    m = [[E[0][0] - 1, E[0][1]], [E[1][0], E[1][1] - 1]]
    inv = [[a22 / det, -a12 / det], [-a21 / det, a11 / det]]
    ai_m = [[inv[0][0] * m[0][0] + inv[0][1] * m[1][0], inv[0][0] * m[0][1] + inv[0][1] * m[1][1]],
            [inv[1][0] * m[0][0] + inv[1][1] * m[1][0], inv[1][0] * m[0][1] + inv[1][1] * m[1][1]]]
    b = [[1 / ca, 1 / (rao * ca)], [0.0, 1 / (rmo * cm)]]
    Bd = [[ai_m[0][0] * b[0][0] + ai_m[0][1] * b[1][0], ai_m[0][0] * b[0][1] + ai_m[0][1] * b[1][1]],
          [ai_m[1][0] * b[0][0] + ai_m[1][1] * b[1][0], ai_m[1][0] * b[0][1] + ai_m[1][1] * b[1][1]]]
    return E, Bd


def _disc_for(p: "Params", dt_h: float):
    return _disc2(p.ca_kwh_per_k, p.cm_kwh_per_k, p.r_am_k_per_kw, p.r_ao_k_per_kw, p.r_mo_k_per_kw, dt_h)


def ti_response_per_kw(p: "Params", hours: float = 1.0, step_min: int = 30) -> float:
    """Indoor-air temperature rise (K) after ``hours`` of 1 kW of extra heat into the air node,
    starting from rest. Converts a prediction error into an equivalent unmodelled power."""
    dt = step_min / 60.0
    E, Bd = _disc_for(p, dt)
    ti = tm = 0.0
    for _ in range(max(1, int(round(hours / dt)))):
        ti, tm = (E[0][0] * ti + E[0][1] * tm + Bd[0][0] * 1.0, E[1][0] * ti + E[1][1] * tm + Bd[1][0] * 1.0)
    return ti


def model_ua_w_per_k(p: "Params") -> float:
    """Steady-state heat loss coefficient of the two-node model (W/K): air->outdoors plus air->mass->outdoors."""
    return 1000.0 * (1.0 / p.r_ao_k_per_kw + 1.0 / (p.r_am_k_per_kw + p.r_mo_k_per_kw))


def ber_ua_w_per_k(p: "Params") -> float:
    return p.ber_hli_w_per_k_m2 * p.floor_area_m2


def mass_steady(p: "Params", ta: float, to: float) -> float:
    """Mass-node temperature if the fabric were in equilibrium with the air and the outdoors."""
    return (ta / p.r_am_k_per_kw + to / p.r_mo_k_per_kw) / (1 / p.r_am_k_per_kw + 1 / p.r_mo_k_per_kw)


def advance_mass(p: "Params", tm: float, ta_a: float, ta_b: float, to_a: float, to_b: float, dt_h: float) -> float:
    """Advance the mass temperature over dt_h hours given the measured air and outdoor temperatures at both
    ends (inputs held at their mean). The mass equation does not involve the heat input, so Tm can be
    tracked from temperature readings alone."""
    a = (1 / p.r_am_k_per_kw + 1 / p.r_mo_k_per_kw) / p.cm_kwh_per_k
    b = ((ta_a + ta_b) / 2 / p.r_am_k_per_kw + (to_a + to_b) / 2 / p.r_mo_k_per_kw) / p.cm_kwh_per_k
    e = math.exp(-a * dt_h)
    return tm * e + (b / a) * (1 - e)


def track_mass(p: "Params", ta: Sequence[float], to: Sequence[float], dt_h: float,
               tm0: Optional[float] = None) -> List[float]:
    """Mass temperature series from equally spaced air and outdoor temperature series."""
    tm = [mass_steady(p, ta[0], to[0]) if tm0 is None else tm0]
    for i in range(len(ta) - 1):
        tm.append(advance_mass(p, tm[-1], ta[i], ta[i + 1], to[i], to[i + 1], dt_h))
    return tm


def simulate(p: Params, inp: Inputs, setpoints: Sequence[float],
             dhw_starts: Optional[Sequence[int]] = None,
             prev_setpoint: Optional[float] = None) -> SimResult:
    """Roll the model forward. ``dhw_starts`` = slot indices where a charge is
    initiated (runs until tank_set or 6 slots). ``None`` = reactive baseline
    (charge when tank < tank_trigger_c), which is what a plain schedule does."""
    n, dt = inp.n, inp.dt_h
    assert len(setpoints) == n
    ti, tank = inp.ti0, inp.tank0
    res = SimResult([], [], [], [], [], [])
    starts_set = set(dhw_starts) if dhw_starts is not None else None
    charging, charge_len = False, 0
    prev_sp = prev_setpoint if prev_setpoint is not None else setpoints[0]
    cop_ref_sum = 0.0
    two = p.two_node
    if two:
        E2, Bd2 = _disc_for(p, dt)
        tm = inp.tm0 if inp.tm0 is not None else mass_steady(p, ti, inp.t_out[0])
        tm_start = tm
    for k in range(n):
        to = inp.t_out[k]
        loss_kw_per_k = (p.ua_w_per_k + p.k_wind_w_per_k_per_ms * inp.wind_ms[k]) / 1000.0
        hour = _local_hour(inp.start, k, inp.step_min)
        if two:
            gain_kw = (p.k_solar_2n_w * inp.solar_idx[k] + p.q_bias_2n_w
                       + p.internal_gain_w_by_hour[hour] * p.gain_scale + p.bias_w_by_hour[hour]) / 1000.0
        else:
            gain_kw = (p.k_solar_w * inp.solar_idx[k] + p.q_int_w) / 1000.0
        draw = p.dhw_draw_kwh_by_hour[hour] * dt

        # ---- DHW decision ----
        if starts_set is None:
            if not charging and tank < p.tank_trigger_c:
                charging, charge_len = True, 0
        elif k in starts_set and not charging:
            charging, charge_len = True, 0
        q_dhw = 0.0
        e_dhw = 0.0
        if charging:
            need_kwh = max(0.0, (p.tank_set_c - tank) * p.tank_c_kwh_per_k
                           + draw + p.tank_ua_w_per_k * (tank - 20) / 1000 * dt)
            q_dhw = min(p.q_dhw_kw, need_kwh / dt)
            cop_d = carnot_cop(p.tank_set_c + p.dhw_hot_offset_k, to, p.eta_dhw, p)
            e_dhw = q_dhw * dt / cop_d
            charge_len += 1
            if q_dhw <= 1e-6:
                charging = False
            elif tank + (q_dhw * dt - draw) / p.tank_c_kwh_per_k >= p.tank_set_c - 0.1 \
                    or charge_len >= 6:
                charging = False
            if q_dhw > 0 and charge_len == 1:
                res.dhw_starts.append(k)
        tank = tank + (q_dhw * dt - draw
                       - p.tank_ua_w_per_k * (tank - 20) / 1000 * dt) / p.tank_c_kwh_per_k

        # ---- space heating decision ----
        q_sp, e_sp, tflow, cyc = 0.0, 0.0, 0.0, False
        dsp = abs(setpoints[k] - prev_sp)
        prev_sp = setpoints[k]
        if q_dhw <= 1e-6:
            if two:
                # heat needed so that the AIR node reaches the setpoint by the end of the slot
                q_req = ((setpoints[k] - E2[0][0] * ti - E2[0][1] * tm - Bd2[0][1] * to) / Bd2[0][0]) - gain_kw
            else:
                q_req = (p.c_kwh_per_k * (setpoints[k] - ti) / dt
                         + loss_kw_per_k * (ti - to) - gain_kw)
            if q_req >= 0.05:
                qmin = q_min_for(to, flow_temp_for(q_req, ti, p), p)
                if q_req < qmin:
                    cyc = True
                    q_sp = q_req
                else:
                    q_sp = min(q_req, p.q_max_kw)
                tflow = flow_temp_for(max(q_sp, qmin) if cyc else q_sp, ti, p)
                cop = space_cop(tflow, to, p)
                if cyc:
                    cop *= (1 - p.cycling_cop_penalty)
                e_sp = q_sp * dt / cop
                cop_ref_sum += 1
        # ---- state update ----
        if two:
            u0 = q_sp + gain_kw
            ti, tm = (E2[0][0] * ti + E2[0][1] * tm + Bd2[0][0] * u0 + Bd2[0][1] * to,
                      E2[1][0] * ti + E2[1][1] * tm + Bd2[1][0] * u0 + Bd2[1][1] * to)
        else:
            ti = ti + dt / p.c_kwh_per_k * (q_sp - loss_kw_per_k * (ti - to) + gain_kw)

        e = e_sp + e_dhw
        # cost with PV self-consumption: PV covers load first at export value
        pv_kwh = inp.pv_kw[k] * dt
        covered = min(e, pv_kwh)
        if e > 1e-12:
            f_pv = covered / e
            price_sp = inp.price_space_c[k] if inp.price_space_c is not None else inp.price_c[k]
            cost_s = (1 - f_pv) * e_sp * price_sp + (covered * p.export_c_per_kwh) * (e_sp / e)
            cost_d = (1 - f_pv) * e_dhw * inp.price_c[k] + (covered * p.export_c_per_kwh) * (e_dhw / e)
            cost = cost_s + cost_d
        else:
            cost = cost_s = cost_d = 0.0
        res.cost_space_c += cost_s
        res.cost_dhw_c += cost_d
        res.ti.append(ti)
        res.tank.append(tank)
        res.q_space_kw.append(q_sp)
        res.q_dhw_kw.append(q_dhw)
        res.e_kwh.append(e)
        res.tflow.append(tflow)
        res.cost_c += cost
        res.energy_kwh += e
        if cyc:
            res.starts += 1
            res.space_cycles += 1
            res.cycle_c += p.w_cycle_c_per_start
        if tflow > 0:
            res.cop_c += p.w_cop_c_per_k_h * max(0.0, tflow - p.flow_min_c) * dt
        res.move_c += p.w_move_c_per_k * dsp
        base_k = inp.setpoint_base[k] if inp.setpoint_base is not None else p.comfort_target_c
        v = max(0.0, base_k - p.comfort_band_c - ti, ti - (base_k + p.comfort_band_c))
        res.comfort_c += p.w_comfort_c_per_k2h * v * v * dt
        tv = max(0.0, p.tank_min_c - tank)
        res.tank_c += p.w_tank_c_per_k2h * tv * tv * dt
    # DHW charges count as compressor starts too
    res.starts += len(res.dhw_starts)
    res.cycle_c += p.w_cycle_c_per_start * len(res.dhw_starts)

    # Terminal value: heat stored above/below the target at horizon end is worth
    # (or costs) the energy to restore it, at mean price / typical COP.
    mean_price = sum(inp.price_c) / max(1, n)
    mean_price_sp = (sum(inp.price_space_c) / max(1, n)) if inp.price_space_c is not None else mean_price
    cop_typ = carnot_cop((inp.setpoint_base[-1] if inp.setpoint_base is not None else p.comfort_target_c) + 10, sum(inp.t_out) / n, p.eta_space, p)
    tgt_end = inp.setpoint_base[-1] if inp.setpoint_base is not None else p.comfort_target_c
    c_air = p.ca_kwh_per_k if two else p.c_kwh_per_k
    res.terminal_c += (tgt_end - ti) * c_air * mean_price_sp / cop_typ
    if two:   # stored heat in the fabric, relative to where it started
        res.terminal_c += (tm_start - tm) * p.cm_kwh_per_k * mean_price_sp / cop_typ
    cop_t = carnot_cop(p.tank_set_c + p.dhw_hot_offset_k, sum(inp.t_out) / n, p.eta_dhw, p)
    res.terminal_c += (p.tank_set_c - tank) * p.tank_c_kwh_per_k * mean_price / cop_t
    return res


def rollout_with_heat(p: Params, inp: Inputs, q_space_kw: Sequence[float]) -> List[float]:
    """Open-loop indoor-temp prediction given a known heat input per slot.
    Used to validate the building model on its own (no plant/thermostat model)."""
    dt, ti, out = inp.dt_h, inp.ti0, []
    if p.two_node:
        E, Bd = _disc_for(p, dt)
        tm = inp.tm0 if inp.tm0 is not None else mass_steady(p, ti, inp.t_out[0])
        for k in range(inp.n):
            hour = _local_hour(inp.start, k, inp.step_min)
            u0 = q_space_kw[k] + (p.k_solar_2n_w * inp.solar_idx[k] + p.q_bias_2n_w
                                  + p.internal_gain_w_by_hour[hour] * p.gain_scale + p.bias_w_by_hour[hour]) / 1000.0
            ti, tm = (E[0][0] * ti + E[0][1] * tm + Bd[0][0] * u0 + Bd[0][1] * inp.t_out[k],
                      E[1][0] * ti + E[1][1] * tm + Bd[1][0] * u0 + Bd[1][1] * inp.t_out[k])
            out.append(ti)
        return out
    for k in range(inp.n):
        loss = (p.ua_w_per_k + p.k_wind_w_per_k_per_ms * inp.wind_ms[k]) / 1000.0 * (ti - inp.t_out[k])
        gain = (p.k_solar_w * inp.solar_idx[k] + p.q_int_w) / 1000.0
        ti += dt / p.c_kwh_per_k * (q_space_kw[k] - loss + gain)
        out.append(ti)
    return out


# --------------------------------------------------------------------------
# Planner (coarse coordinate descent, plan section 4 "start with a simple one")
# --------------------------------------------------------------------------
@dataclass
class Plan:
    setpoints: List[float]
    dhw_starts: List[int]
    sim: SimResult
    baseline: SimResult
    baseline_setpoint: float
    n_setpoint_changes: int

    @property
    def saving_c(self) -> float:
        """Money saved vs baseline over the horizon (cents), terminal value included."""
        return (self.baseline.cost_c + self.baseline.terminal_c
                - self.sim.cost_c - self.sim.terminal_c)


def _expand(blocks: Sequence[float], block_slots: int, n: int) -> List[float]:
    return [blocks[min(k // block_slots, len(blocks) - 1)] for k in range(n)]


def plan(p: Params, inp: Inputs, prev_setpoint: Optional[float] = None,
         block_min: int = 60, passes: int = 3) -> Plan:
    n = inp.n
    bs = max(1, block_min // inp.step_min)
    nb = math.ceil(n / bs)
    base_list = list(inp.setpoint_base) if inp.setpoint_base is not None else [p.comfort_target_c] * n
    base_sp = base_list[0]
    block_base = [base_list[min(b * bs, n - 1)] for b in range(nb)]
    baseline = simulate(p, inp, base_list, None, prev_setpoint)

    blocks = list(block_base)
    # DHW candidates: none, or one/two charges on a 1 h grid (slot starts)
    grid = list(range(0, n, max(1, 60 // inp.step_min)))
    min_gap = max(1, 180 // inp.step_min)        # charges at least 3 h apart

    def dhw_neighbours(cur: Tuple[int, ...]):
        """Local search: drop one, add one, or move one charge to any grid slot."""
        cur_l = list(cur)
        cands = set()
        cands.add(())
        for i in range(len(cur_l)):
            cands.add(tuple(cur_l[:i] + cur_l[i + 1:]))
            for g in grid:
                cands.add(tuple(sorted(cur_l[:i] + [g] + cur_l[i + 1:])))
        if len(cur_l) < 5:
            for g in grid:
                cands.add(tuple(sorted(cur_l + [g])))
        return [c for c in cands if len(set(c)) == len(c)
                and all(b - a >= min_gap for a, b in zip(c, c[1:]))]

    def score(bl, dhw):
        return simulate(p, inp, _expand(bl, bs, n), dhw, prev_setpoint).objective

    dhw = tuple(baseline.dhw_starts)
    best = score(blocks, dhw)
    for _ in range(passes):
        improved = False
        # DHW given space plan (reactive baseline included as a candidate)
        for _d in range(6):                      # hill-climb the DHW set
            moved = False
            for opt in dhw_neighbours(dhw):
                s = score(blocks, opt)
                if s < best - 1e-9:
                    best, dhw, moved, improved = s, opt, True, True
            if not moved:
                break
        # space blocks given DHW plan
        for b in range(nb):
            cur = blocks[b]
            for lv in [block_base[b] + d for d in p.setpoint_levels_k]:
                if lv == cur:
                    continue
                blocks[b] = lv
                s = score(blocks, dhw)
                if s < best - 1e-9:
                    best, cur, improved = s, lv, True
                blocks[b] = cur
        if not improved:
            break
    sps = _expand(blocks, bs, n)
    sim = simulate(p, inp, sps, dhw, prev_setpoint)
    changes = sum(1 for a, b in zip(sps, sps[1:]) if abs(a - b) > 1e-9)
    return Plan(sps, sorted(sim.dhw_starts), sim, baseline, base_sp, changes)


# --------------------------------------------------------------------------
# Input assembly helpers (pure; the app and the backtest both use them)
# --------------------------------------------------------------------------
def slot_starts(start: datetime, step_min: int, n: int) -> List[datetime]:
    return [start + timedelta(minutes=step_min * k) for k in range(n)]


def resample_hourly(points: Sequence[Tuple[datetime, float]], starts: Sequence[datetime],
                    step_min: int, step_fn: bool = False) -> List[Optional[float]]:
    """Resample (time, value) points onto slot midpoints: linear interpolation,
    or last-value-held if ``step_fn`` (prices are hourly blocks)."""
    pts = sorted(points, key=lambda x: x[0])
    out: List[Optional[float]] = []
    for s in starts:
        t = s + timedelta(minutes=step_min / 2)
        if not pts or t < pts[0][0] - timedelta(minutes=30) or t > pts[-1][0] + timedelta(minutes=90):
            out.append(None)
            continue
        prev = None
        nxt = None
        for pt in pts:
            if pt[0] <= t:
                prev = pt
            else:
                nxt = pt
                break
        if prev is None:
            out.append(pts[0][1])
        elif step_fn or nxt is None:
            out.append(prev[1])
        else:
            f = (t - prev[0]) / (nxt[0] - prev[0])
            out.append(prev[1] + f * (nxt[1] - prev[1]))
    return out


def fill_missing(vals: Sequence[Optional[float]], default: float) -> List[float]:
    known = [v for v in vals if v is not None]
    fb = sum(known) / len(known) if known else default
    out, last = [], None
    for v in vals:
        if v is None:
            out.append(last if last is not None else fb)
        else:
            out.append(v)
            last = v
    return out


def parse_price_series(series: Sequence[dict]) -> List[Tuple[datetime, float]]:
    """sensor.dynamic_price_series attribute ``series``: [{'t': iso, 'c': c/kWh}, ...]"""
    pts = []
    for row in series or []:
        try:
            pts.append((datetime.fromisoformat(str(row["t"]).replace("Z", "+00:00")),
                        float(row["c"])))
        except (KeyError, ValueError, TypeError):
            continue
    return sorted(pts)


def ms_from_kmh(v: float) -> float:
    return v / 3.6


# --------------------------------------------------------------------------
# Model fitting (pure-python OLS)
# --------------------------------------------------------------------------
def ols(rows: Sequence[Sequence[float]], y: Sequence[float]) -> List[float]:
    """Ordinary least squares via normal equations + Gauss-Jordan."""
    m = len(rows[0])
    a = [[sum(r[i] * r[j] for r in rows) for j in range(m)] + [sum(r[i] * yy for r, yy in zip(rows, y))]
         for i in range(m)]
    for i in range(m):
        piv = max(range(i, m), key=lambda r: abs(a[r][i]))
        if abs(a[piv][i]) < 1e-12:
            raise ValueError("singular design matrix")
        a[i], a[piv] = a[piv], a[i]
        d = a[i][i]
        a[i] = [v / d for v in a[i]]
        for r in range(m):
            if r != i:
                f = a[r][i]
                a[r] = [vr - f * vi for vr, vi in zip(a[r], a[i])]
    return [a[i][m] for i in range(m)]


def fit_building(blocks: Sequence[dict], c_kwh_per_k: float) -> dict:
    """Fit UA, k_solar, q_int from block energy balances with C held fixed.

    Each block: dict(dti=K change over block, hours, q_kwh heat delivered,
    dT=mean(Ti-To) K, s=mean solar index). Balance::

        C*dti - q_kwh = h*( -UA/1000 * dT + ks/1000 * s + qi/1000 )
    """
    rows, y = [], []
    for b in blocks:
        h = b["hours"]
        rows.append([-b["dT"] * h / 1000.0, b["s"] * h / 1000.0, h / 1000.0])
        y.append(c_kwh_per_k * b["dti"] - b["q_kwh"])
    ua, ks, qi = ols(rows, y)
    return {"ua_w_per_k": ua, "k_solar_w": ks, "q_int_w": qi, "n": len(rows)}


# --------------------------------------------------------------------------
# Prediction-vs-outcome bookkeeping (phase-2 gate evidence)
# --------------------------------------------------------------------------
class AccuracyTracker:
    """Stores each tick's predicted indoor-temp trajectory and scores it as
    outcomes arrive. Lead buckets in hours."""

    def __init__(self, leads_h=(1, 6, 12, 24), keep_h: int = 72, step_min: int = 30):
        self.leads_h = tuple(leads_h)
        self.keep_h = keep_h
        self.step_min = step_min
        self.preds: Dict[datetime, List[Tuple[float, float]]] = {}   # target -> [(lead_h, pred)]
        self.errs: Dict[float, List[Tuple[datetime, float]]] = {h: [] for h in self.leads_h}
        self.ctx: Dict[datetime, dict] = {}      # 1 h-lead regressors, for the online calibrator
        self.scored: List[dict] = []             # 1 h-lead pairs scored by the last observe()

    def record(self, made_at: datetime, ti_end_of_slot: Sequence[float], ctx: Optional[dict] = None) -> None:
        for k, v in enumerate(ti_end_of_slot):
            tgt = made_at + timedelta(minutes=self.step_min * (k + 1))
            lead = self.step_min * (k + 1) / 60.0
            if lead in self.leads_h:
                self.preds.setdefault(tgt, []).append((lead, v))
                if lead == 1.0 and ctx is not None:
                    self.ctx[tgt] = ctx

    def observe(self, now: datetime, actual: float, tol_min: int = 15) -> None:
        self.scored = []
        for tgt in [t for t in self.preds if abs((t - now).total_seconds()) <= tol_min * 60]:
            c = self.ctx.pop(tgt, None)
            for lead, pred in self.preds.pop(tgt):
                self.errs[lead].append((now, pred - actual))
                if lead == 1.0 and c is not None:
                    self.scored.append({**c, "err": actual - pred})
        cut = now - timedelta(hours=self.keep_h)
        for lead in self.errs:
            self.errs[lead] = [e for e in self.errs[lead] if e[0] >= cut]
        for t in [t for t in self.preds if t < now - timedelta(minutes=tol_min + 1)]:
            self.preds.pop(t)
            self.ctx.pop(t, None)

    def to_dict(self) -> dict:
        return {"ctx": [[t.isoformat(), c] for t, c in self.ctx.items()],
                "preds": [[t.isoformat(), [[l, v] for l, v in ps]] for t, ps in self.preds.items()],
                "errs": {str(l): [[t.isoformat(), e] for t, e in es] for l, es in self.errs.items()}}

    def load_dict(self, d: dict) -> None:
        try:
            self.preds = {datetime.fromisoformat(t): [(float(l), float(v)) for l, v in ps]
                          for t, ps in d.get("preds", [])}
            self.ctx = {datetime.fromisoformat(t): dict(c) for t, c in d.get("ctx", [])}
            for lead in self.leads_h:
                es = d.get("errs", {}).get(str(lead)) or d.get("errs", {}).get(str(float(lead))) or []
                self.errs[lead] = [(datetime.fromisoformat(t), float(e)) for t, e in es]
        except (KeyError, TypeError, ValueError, AttributeError):
            self.preds, self.errs = {}, {h: [] for h in self.leads_h}

    def summary(self) -> Dict[str, Optional[float]]:
        out: Dict[str, Optional[float]] = {}
        for lead, es in self.errs.items():
            vals = [e for _, e in es]
            k = f"{lead:g}h"
            out[f"n_{k}"] = len(vals)
            out[f"bias_{k}"] = round(sum(vals) / len(vals), 3) if vals else None
            out[f"rmse_{k}"] = round(math.sqrt(sum(v * v for v in vals) / len(vals)), 3) if vals else None
        return out
