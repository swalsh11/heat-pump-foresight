"""Dynamic-tariff SHADOW comparison (pure, no Home Assistant imports).

Your bill stays on the fixed tariff. This answers "what would the same house cost
on the dynamic price, if foresight optimised for it?" over the planning horizon:

  fixed_plan   = plan optimised on fixed prices, costed on fixed prices (what you'd pay now)
  dynamic_plan = plan optimised on dynamic prices, costed on dynamic prices
  switch_only  = the fixed-optimised plan costed on dynamic prices (switching, not re-optimising)

saving_c > 0 means the dynamic tariff is cheaper (money only) over the horizon. The planner optimises money plus
comfort, cycling and COP terms, so *_objective_c shows the like-for-like score it actually minimised. The series is assumed
to be an all-in import price in c/kWh (VAT and supplier adder included).
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Sequence

from . import hpf_core as core
from .gather import series_price_c


def compare(p: core.Params, inp: core.Inputs, fixed_plan: core.Plan, series: Sequence[dict]) -> Optional[Dict]:
    starts = core.slot_starts(inp.start, inp.step_min, inp.n)
    dyn, missing = series_price_c(starts, inp.step_min, series)
    if dyn is None or missing > inp.n // 4:
        return None  # series absent or mostly missing: no honest comparison
    inp_dyn = replace(inp, price_c=dyn, price_space_c=None)
    dyn_plan = core.plan(p, inp_dyn)
    switch_only = core.simulate(p, inp_dyn, fixed_plan.setpoints, fixed_plan.dhw_starts)
    # The planner is a local search, so it can miss a plan that is already known to be better.
    # Seed it: if the fixed-optimised plan scores better on dynamic prices, that is the dynamic plan.
    source = "search"
    if switch_only.objective < dyn_plan.sim.objective:
        dyn_sim, source = switch_only, "fixed plan reused (search found nothing better)"
    else:
        dyn_sim = dyn_plan.sim
    base_dyn = core.simulate(p, inp_dyn, [p.comfort_target_c] * inp.n, None)

    def money(sim: core.SimResult) -> float:  # money plus the terminal stored-heat value, like Plan.saving_c
        return sim.cost_c + sim.terminal_c

    fixed_cost = money(fixed_plan.sim)
    dyn_cost = money(dyn_sim)
    return {
        "saving_c": round(fixed_cost - dyn_cost, 1),
        "fixed_plan_cost_c": round(fixed_cost, 1),
        "dynamic_plan_cost_c": round(dyn_cost, 1),
        "switch_only_cost_c": round(money(switch_only), 1),
        "fixed_objective_c": round(fixed_plan.sim.objective, 1),
        "dynamic_objective_c": round(dyn_sim.objective, 1),
        "switch_only_objective_c": round(switch_only.objective, 1),
        "fixed_baseline_cost_c": round(money(fixed_plan.baseline), 1),
        "dynamic_baseline_cost_c": round(money(base_dyn), 1),
        "fixed_avg_c": round(sum(inp.price_c) / inp.n, 2),
        "dynamic_avg_c": round(sum(dyn) / inp.n, 2),
        "dynamic_min_c": round(min(dyn), 2),
        "dynamic_max_c": round(max(dyn), 2),
        "dynamic_slots_missing": missing,
        "dynamic_plan_source": source,
        "dynamic_plan_starts": dyn_sim.starts,
        "kwh_fixed_plan": round(fixed_plan.sim.energy_kwh, 2),
        "kwh_dynamic_plan": round(dyn_sim.energy_kwh, 2),
    }
