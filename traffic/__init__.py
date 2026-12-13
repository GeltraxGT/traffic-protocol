"""Traffic Protocol — signal timing for request flow (simulation).

Public API (see ``traffic.core`` for the full model conventions):

    from traffic import compare_policies, simulate, make_scenario
    results = compare_policies("rush_hour", seed=1, ticks=600)
"""

from .core import (
    APPROACHES,
    FREE_FLOW_TICKS,
    METRIC_KEYS,
    PHASES,
    PHASE_APPROACHES,
    POLICIES,
    SCENARIOS,
    DemandTrace,
    JunctionConfig,
    PedArrival,
    VehicleArrival,
    compare_policies,
    generate_demand,
    jain_fairness,
    make_scenario,
    make_trace,
    recommended_config,
    run_simulation,
    scenario_names,
    simulate,
)

__all__ = [
    "APPROACHES",
    "PHASES",
    "PHASE_APPROACHES",
    "POLICIES",
    "SCENARIOS",
    "FREE_FLOW_TICKS",
    "METRIC_KEYS",
    "VehicleArrival",
    "PedArrival",
    "DemandTrace",
    "JunctionConfig",
    "make_trace",
    "make_scenario",
    "generate_demand",
    "scenario_names",
    "recommended_config",
    "run_simulation",
    "simulate",
    "compare_policies",
    "jain_fairness",
]
