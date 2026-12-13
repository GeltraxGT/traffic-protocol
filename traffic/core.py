"""Traffic Protocol core: a discrete-tick signalised-junction simulation.

Pure Python stdlib, no I/O.  One junction, four vehicle approaches
(``N``/``E``/``S``/``W``) plus pedestrians (``PED``).  Phases are ``NS``
(N+S green), ``EW`` (E+W green) and ``PED`` (pedestrians cross, all
vehicles stop).  Switching phases costs lost ticks (yellow/all-red)
during which nobody discharges.

Model conventions (binding for the bench and the demo):

* Time is discrete ticks.  Arrivals join at the start of their arrival
  tick and may discharge during that same tick.  A vehicle discharged
  during tick ``t`` completes at tick ``t + 1``.
* Free-flow time is :data:`FREE_FLOW_TICKS` = 1 tick, so
  ``delay = completion_tick - arrival_tick - 1`` and delay is never
  negative.  Pedestrian wait uses the same convention.
* Discharge is size-weighted: each green approach receives
  ``discharge_rate`` size-units of discharge capacity per tick
  (scaled by ``1 - downstream_blockage``).  A car has size 1, a truck
  size 2-3; capacity is applied to the head of the queue, partial
  progress on a large vehicle is retained across ticks and phase
  changes, and leftover capacity flows to the next vehicle.  Unused
  capacity is *not* banked beyond one tick's rate.
* Each approach has finite storage (in size-units).  An arrival that
  does not fit waits upstream (spillback): it is counted in
  ``blocked`` (distinct vehicles ever blocked) and, while still
  waiting, in ``blocked_waiting``.  Blocked vehicles are never
  dropped; they are admitted FIFO as storage frees.  Their delay
  still counts from their original arrival tick.
* ``downstream_blockage`` in ``[0, 1]`` models exits that cannot
  accept flow (gridlock): at 1.0 vehicles cannot discharge at all.
  Pedestrian discharge is unaffected.
* Demand is generated once as an immutable :class:`DemandTrace` and
  replayed identically across policies.  Generation is deterministic
  given ``(scenario, seed, ticks)``.
* Conservation holds exactly at the end of every run::

      arrived == completed + queued + blocked_waiting
      ped_arrived == ped_completed + ped_queued

* ``wasted_green_ticks`` counts green ticks in which the green phase
  discharged nothing while some demand (vehicle or pedestrian) was
  waiting somewhere.  Lost (switching) ticks are not green ticks.
* Jain fairness is computed over approaches that completed at least
  one vehicle, on ``x_a = 1 / (1 + mean_delay_a)``:
  ``J = (sum x)^2 / (n * sum x^2)``, in ``(0, 1]``; 1.0 when fewer
  than two approaches completed anything.  It rewards equal mean
  delay, not equal throughput.
* Delay statistics (mean/p95/max, per-approach) cover *completed*
  vehicles only; under overload that is a survivorship-biased subset,
  which is why ``queued``/``blocked_waiting`` are reported alongside.
  p95 uses the nearest-rank method.

Policies (identical demand, identical metric keys):

* ``fifo`` -- serve the phase of the oldest waiting road user
  (pedestrians count as an approach), subject to a minimum green
  while the current phase still has demand.  Note the honest flaw:
  under sustained overload a pedestrian may never be the oldest
  waiter and can starve.
* ``round_robin`` -- fixed-time signal: fixed NS/EW/PED splits in
  rotation regardless of queues; wasted green is counted.
* ``adaptive`` -- the Traffic Protocol: queue-weighted phase splits
  (desired green = minimum green + ticks to clear the phase's queued
  size at its discharge capacity, capped), skip empty phases, extend
  green while discharging when the current phase's pressure still
  dominates, a vehicle starvation guard, pedestrian service on
  batch/soft-wait demand with a guaranteed maximum-wait guard, and
  emergency preemption (a priority vehicle forces its phase
  immediately; the switch cost is paid and counted).  On a platoon
  trace it also offsets the platoon phase to the platoon arrival
  (green wave): it pre-positions before the platoon and holds the
  phase briefly for an imminent platoon instead of switching away
  and back.  Baselines ignore platoon timing.
* ``adaptive_no_ped_guard`` -- ablation: adaptive with the pedestrian
  wait guarantee removed; pedestrians are served only on a full
  batch or an empty road, so a lone pedestrian can wait unboundedly
  under steady vehicle demand.  Everything else (including the green
  wave and preemption) is unchanged.

Green-wave honesty: this is a single junction.  The "corridor" is
modelled as platooned arrivals released upstream on a known cycle
(``platoon_period``/``platoon_offset`` on the trace, overridable via
:class:`JunctionConfig`) plus the offset/hold behaviour above.  There
is no multi-junction corridor, no travel-time variance, and the
adaptive policy is *told* the platoon schedule -- that is the signal
timing plan, and baselines simply do not use it.
"""

from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field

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

APPROACHES = ("N", "E", "S", "W")
PHASES = ("NS", "EW", "PED")
PHASE_APPROACHES = {"NS": ("N", "S"), "EW": ("E", "W"), "PED": ()}
_APPROACH_PHASE = {"N": "NS", "S": "NS", "E": "EW", "W": "EW"}
POLICIES = ("fifo", "round_robin", "adaptive", "adaptive_no_ped_guard")
SCENARIOS = (
    "balanced",
    "rush_hour",
    "side_street",
    "pedestrian_heavy",
    "platoon",
    "overload",
    "light",
)
FREE_FLOW_TICKS = 1

METRIC_KEYS = (
    "policy",
    "scenario",
    "seed",
    "ticks",
    "arrived",
    "completed",
    "queued",
    "blocked",
    "blocked_waiting",
    "spillback_ticks",
    "mean_delay",
    "p95_delay",
    "max_delay",
    "per_approach_mean_delay",
    "per_approach_arrived",
    "per_approach_completed",
    "ped_arrived",
    "ped_completed",
    "ped_queued",
    "ped_mean_wait",
    "ped_max_wait",
    "throughput",
    "wasted_green_ticks",
    "phase_switches",
    "lost_ticks",
    "emergency_arrived",
    "emergency_completed",
    "emergency_delay",
    "emergency_max_delay",
    "emergency_preemptions",
    "jain_fairness",
)


# ---------------------------------------------------------------------------
# Demand traces
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VehicleArrival:
    """One vehicle arriving at ``tick`` on ``approach``.

    ``size`` is in discharge/storage units (1 = car, 2-3 = truck).
    ``priority`` marks an emergency vehicle.
    """

    tick: int
    approach: str
    size: int = 1
    priority: bool = False

    def __post_init__(self):
        if self.approach not in APPROACHES:
            raise ValueError(f"unknown approach {self.approach!r}")
        if not isinstance(self.tick, int) or self.tick < 0:
            raise ValueError(f"arrival tick must be a non-negative int, got {self.tick!r}")
        if not isinstance(self.size, int) or self.size < 1:
            raise ValueError(f"vehicle size must be a positive int, got {self.size!r}")


@dataclass(frozen=True)
class PedArrival:
    """One pedestrian arriving at ``tick``."""

    tick: int

    def __post_init__(self):
        if not isinstance(self.tick, int) or self.tick < 0:
            raise ValueError(f"arrival tick must be a non-negative int, got {self.tick!r}")


@dataclass(frozen=True)
class DemandTrace:
    """Immutable demand replayed identically across policies.

    ``platoon_period``/``platoon_offset``/``platoon_approach`` describe
    an upstream platoon release cycle when present (green wave); the
    platoon phase is the phase of ``platoon_approach``.
    """

    vehicles: tuple = ()
    peds: tuple = ()
    ticks: int = 600
    scenario: str = "custom"
    seed: int = 0
    platoon_period: int | None = None
    platoon_offset: int | None = None
    platoon_approach: str = "N"
    platoon_duration: int | None = None

    def __post_init__(self):
        if not isinstance(self.ticks, int) or self.ticks <= 0:
            raise ValueError(f"ticks must be a positive int, got {self.ticks!r}")
        vehicles = tuple(sorted(self.vehicles, key=lambda v: v.tick))
        peds = tuple(sorted(self.peds, key=lambda p: p.tick))
        for v in vehicles:
            if v.tick >= self.ticks:
                raise ValueError(f"vehicle arrival tick {v.tick} >= ticks {self.ticks}")
        for p in peds:
            if p.tick >= self.ticks:
                raise ValueError(f"pedestrian arrival tick {p.tick} >= ticks {self.ticks}")
        if self.platoon_approach not in APPROACHES:
            raise ValueError(f"unknown platoon approach {self.platoon_approach!r}")
        if (self.platoon_period is None) != (self.platoon_offset is None):
            raise ValueError("platoon_period and platoon_offset must be set together")
        if self.platoon_period is not None:
            if self.platoon_period <= 0:
                raise ValueError("platoon_period must be positive")
            if not 0 <= self.platoon_offset < self.platoon_period:
                raise ValueError("platoon_offset must lie in [0, platoon_period)")
        if self.platoon_duration is not None:
            if self.platoon_period is None:
                raise ValueError("platoon_duration requires platoon_period/offset")
            if self.platoon_duration <= 0:
                raise ValueError("platoon_duration must be positive")
        object.__setattr__(self, "vehicles", vehicles)
        object.__setattr__(self, "peds", peds)


def make_trace(vehicles=(), peds=(), ticks=600, scenario="custom", seed=0,
               platoon_period=None, platoon_offset=None, platoon_approach="N",
               platoon_duration=None):
    """Build a :class:`DemandTrace` from plain tuples (test/bench helper).

    ``vehicles`` items are ``(tick, approach)``, ``(tick, approach,
    size)`` or ``(tick, approach, size, priority)`` tuples, or
    :class:`VehicleArrival` objects.  ``peds`` items are arrival ticks
    or :class:`PedArrival` objects.
    """
    veh = []
    for item in vehicles:
        if isinstance(item, VehicleArrival):
            veh.append(item)
        else:
            veh.append(VehicleArrival(*item))
    ped = [p if isinstance(p, PedArrival) else PedArrival(p) for p in peds]
    return DemandTrace(
        vehicles=tuple(veh), peds=tuple(ped), ticks=ticks,
        scenario=scenario, seed=seed, platoon_period=platoon_period,
        platoon_offset=platoon_offset, platoon_approach=platoon_approach,
        platoon_duration=platoon_duration,
    )


# Per-scenario Poisson arrival rates (vehicles per tick per approach,
# pedestrians per tick).  Discharge capacity is ~1 size-unit/tick per
# green approach, so a phase serving two approaches moves ~2/tick
# while green and roughly half that averaged over a cycle.
_SCENARIO_RATES = {
    #            N     E     S     W    ped
    "balanced": (0.30, 0.30, 0.30, 0.30, 0.08),
    "rush_hour": (0.55, 0.15, 0.55, 0.15, 0.08),
    "side_street": (0.12, 0.55, 0.12, 0.25, 0.08),
    "pedestrian_heavy": (0.25, 0.25, 0.25, 0.25, 0.70),
    "platoon": (0.03, 0.18, 0.08, 0.18, 0.04),
    "overload": (0.65, 0.65, 0.65, 0.65, 0.08),
    "light": (0.06, 0.06, 0.06, 0.06, 0.03),
}
_PLATOON_PERIOD = 60
_PLATOON_OFFSET = 30
_PLATOON_SIZE = 16        # vehicles per platoon, released 1/tick
_PLATOON_SPREAD = 16      # ticks over which a platoon arrives (1/tick = discharge rate)
_EMERGENCY_PROB = 0.004   # per background vehicle


def _poisson(rng, lam):
    """Knuth Poisson draw using only rng.random() (stable across versions)."""
    if lam <= 0:
        return 0
    limit = math.exp(-lam)
    k = 0
    p = 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _vehicle_size(rng):
    r = rng.random()
    if r < 0.85:
        return 1
    if r < 0.95:
        return 2
    return 3


def make_scenario(name, seed=0, ticks=600):
    """Generate the deterministic :class:`DemandTrace` for a scenario.

    Scenarios: ``balanced``, ``rush_hour`` (NS-heavy), ``side_street``
    (EW-heavy asymmetric), ``pedestrian_heavy``, ``platoon``
    (green-wave platoons N->S on a 60-tick cycle, offset 30, over
    light background demand), ``overload`` (demand above capacity;
    queues grow and spill back), ``light`` (sparse).

    Identical ``(name, seed, ticks)`` always yields an identical
    trace.  Raises ``ValueError`` for an unknown scenario.
    """
    if name not in _SCENARIO_RATES:
        raise ValueError(f"unknown scenario {name!r}; expected one of {SCENARIOS}")
    if not isinstance(ticks, int) or ticks <= 0:
        raise ValueError(f"ticks must be a positive int, got {ticks!r}")
    rng = random.Random(f"traffic-protocol:{name}:{seed}")
    rates = _SCENARIO_RATES[name]
    vehicles = []
    peds = []
    for tick in range(ticks):
        for approach, rate in zip(APPROACHES, rates[:4]):
            for _ in range(_poisson(rng, rate)):
                vehicles.append(VehicleArrival(
                    tick=tick, approach=approach, size=_vehicle_size(rng),
                    priority=rng.random() < _EMERGENCY_PROB,
                ))
        for _ in range(_poisson(rng, rates[4])):
            peds.append(PedArrival(tick=tick))
    platoon_period = platoon_offset = None
    if name == "platoon":
        platoon_period, platoon_offset = _PLATOON_PERIOD, _PLATOON_OFFSET
        per_tick = _PLATOON_SIZE // _PLATOON_SPREAD
        start = _PLATOON_OFFSET
        while start < ticks:
            for i in range(_PLATOON_SPREAD):
                t = start + i
                if t >= ticks:
                    break
                for _ in range(per_tick):
                    vehicles.append(VehicleArrival(tick=t, approach="N", size=1))
            start += _PLATOON_PERIOD
    return DemandTrace(
        vehicles=tuple(vehicles), peds=tuple(peds), ticks=ticks,
        scenario=name, seed=seed, platoon_period=platoon_period,
        platoon_offset=platoon_offset, platoon_approach="N",
        platoon_duration=_PLATOON_SPREAD if name == "platoon" else None,
    )


# Alias: generating demand and building a scenario are the same act.
generate_demand = make_scenario


def scenario_names():
    """Return the tuple of scenario names accepted by :func:`make_scenario`."""
    return SCENARIOS


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JunctionConfig:
    """Junction + controller parameters.  All fields have defaults.

    discharge_rate: size-units discharged per tick per green approach.
    ped_rate: pedestrians discharged per tick during PED.
    switch_lost_ticks: lost ticks paid on every phase switch.
    storage: finite approach storage in size-units (spillback beyond).
    downstream_blockage: 0..1 exit blockage scaling vehicle discharge.
    min_green / max_green: adaptive (and FIFO minimum) green bounds.
    fixed_splits: round_robin green ticks for (NS, EW, PED).
    ped_max_wait: adaptive pedestrian guard -- a PED phase is forced
        so it starts by the time the oldest pedestrian has waited
        this long (individual waits can exceed it by the discharge
        time of a large waiting batch).
    ped_soft_wait / ped_batch: adaptive serves pedestrians earlier
        when the oldest wait reaches ped_soft_wait or the waiting
        batch reaches ped_batch.
    max_ped_green: cap on one adaptive PED phase.
    vehicle_max_wait: adaptive starvation guard for vehicle phases.
    green_wave_enabled / green_wave_period / green_wave_offset:
        platoon offsetting for adaptive; period/offset default to the
        trace's platoon schedule when left as None.
    green_wave_hold: ticks before a platoon arrival for which
        adaptive holds the platoon phase instead of switching away.
    green_wave_duration: platoon passage window length; defaults to
        the trace's platoon_duration.  Adaptive holds the platoon
        phase through the window (emergency/ped-guard still override).
    """

    discharge_rate: float = 1.0
    ped_rate: float = 3.0
    switch_lost_ticks: int = 2
    storage: int = 24
    downstream_blockage: float = 0.0
    min_green: int = 8
    max_green: int = 45
    fixed_splits: tuple = (15, 15, 8)
    ped_max_wait: int = 60
    ped_soft_wait: int = 45
    ped_batch: int = 16
    max_ped_green: int = 16
    vehicle_max_wait: int = 90
    green_wave_enabled: bool = True
    green_wave_period: int | None = None
    green_wave_offset: int | None = None
    green_wave_hold: int = 2
    green_wave_duration: int | None = None

    def __post_init__(self):
        if self.discharge_rate <= 0:
            raise ValueError("discharge_rate must be positive")
        if self.ped_rate <= 0:
            raise ValueError("ped_rate must be positive")
        if self.switch_lost_ticks < 0:
            raise ValueError("switch_lost_ticks must be >= 0")
        if self.storage < 1:
            raise ValueError("storage must be >= 1")
        if not 0.0 <= self.downstream_blockage <= 1.0:
            raise ValueError("downstream_blockage must lie in [0, 1]")
        if self.min_green < 1 or self.max_green < self.min_green:
            raise ValueError("require 1 <= min_green <= max_green")
        if len(self.fixed_splits) != 3 or any(s < 1 for s in self.fixed_splits):
            raise ValueError("fixed_splits must be three positive ints (NS, EW, PED)")
        if self.ped_max_wait < 1 or self.ped_soft_wait < 0 or self.ped_batch < 1:
            raise ValueError("pedestrian wait/batch parameters out of range")
        if self.max_ped_green < 1 or self.vehicle_max_wait < 1:
            raise ValueError("max_ped_green and vehicle_max_wait must be >= 1")
        if (self.green_wave_period is None) != (self.green_wave_offset is None):
            raise ValueError("green_wave_period and green_wave_offset must be set together")
        if self.green_wave_period is not None:
            if self.green_wave_period <= 0:
                raise ValueError("green_wave_period must be positive")
            if not 0 <= self.green_wave_offset < self.green_wave_period:
                raise ValueError("green_wave_offset must lie in [0, green_wave_period)")
        if self.green_wave_hold < 0:
            raise ValueError("green_wave_hold must be >= 0")
        if self.green_wave_duration is not None and self.green_wave_duration <= 0:
            raise ValueError("green_wave_duration must be positive")


def recommended_config(scenario):
    """Return the :class:`JunctionConfig` a scenario is meant to run with.

    Only ``overload`` differs from the defaults: downstream blockage
    0.15 (exits partially gridlocked) on top of above-capacity
    demand, so spillback and gridlock both appear.
    """
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; expected one of {SCENARIOS}")
    if scenario == "overload":
        return JunctionConfig(downstream_blockage=0.15)
    return JunctionConfig()


def jain_fairness(per_approach_mean_delay, per_approach_completed=None):
    """Jain index over ``1 / (1 + mean_delay)`` per approach.

    Approaches with no completions are excluded when
    ``per_approach_completed`` is given.  Returns 1.0 when fewer than
    two approaches count.
    """
    xs = []
    for approach, delay in per_approach_mean_delay.items():
        if per_approach_completed is not None and per_approach_completed.get(approach, 0) <= 0:
            continue
        xs.append(1.0 / (1.0 + delay))
    if len(xs) < 2:
        return 1.0
    return (sum(xs) ** 2) / (len(xs) * sum(x * x for x in xs))


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


@dataclass
class _Vehicle:
    vid: int
    approach: str
    arrival: int
    size: int
    priority: bool
    remaining: float = field(default=0.0)
    blocked_ever: bool = False
    completed: bool = False

    def __post_init__(self):
        self.remaining = float(self.size)


@dataclass
class _Ped:
    pid: int
    arrival: int


class _Junction:
    """Mutable simulation state for one run.  Internal."""

    def __init__(self, policy, demand, config):
        self.policy = policy
        self.demand = demand
        self.config = config
        self.queues = {a: deque() for a in APPROACHES}      # admitted
        self.upstream = {a: deque() for a in APPROACHES}    # spillback
        self.stored_units = {a: 0 for a in APPROACHES}
        self.upstream_units = {a: 0 for a in APPROACHES}
        self.emergency_waiting = []
        self.ped_queue = deque()
        self.phase = "NS"
        self.pending_phase = None
        self.lost_remaining = 0
        self.phase_age = 0          # green ticks completed in this phase
        self.discharged_last_tick = False
        self.credit = {a: 0.0 for a in APPROACHES}
        self.ped_credit = 0.0
        # counters / records
        self.phase_switches = 0
        self.lost_ticks = 0
        self.wasted_green_ticks = 0
        self.spillback_ticks = 0
        self.blocked_ever = 0
        self.emergency_preemptions = 0
        self.delays = []                       # completed vehicles
        self.delays_by_approach = {a: [] for a in APPROACHES}
        self.emergency_delays = []
        self.ped_waits = []
        self.completed = 0
        self.ped_completed = 0
        # green-wave schedule (adaptive only)
        self.gw_period = config.green_wave_period
        self.gw_offset = config.green_wave_offset
        if self.gw_period is None and demand.platoon_period is not None:
            self.gw_period = demand.platoon_period
            self.gw_offset = demand.platoon_offset
        self.gw_phase = _APPROACH_PHASE[demand.platoon_approach]
        self.gw_duration = config.green_wave_duration or demand.platoon_duration or 0
        self.gw_active = (
            config.green_wave_enabled
            and self.gw_period is not None
            and policy in ("adaptive", "adaptive_no_ped_guard")
        )

    # -- demand helpers ----------------------------------------------------

    def _admit_upstream(self):
        for a in APPROACHES:
            while self.upstream[a]:
                head = self.upstream[a][0]
                if self.stored_units[a] + head.size > self.config.storage:
                    break
                self.upstream[a].popleft()
                self.upstream_units[a] -= head.size
                self.stored_units[a] += head.size
                self.queues[a].append(head)

    def _arrive_vehicle(self, veh):
        a = veh.approach
        if veh.priority:
            self.emergency_waiting.append(veh)
        # FIFO fairness upstream: never jump ahead of a blocked queue.
        if not self.upstream[a] and self.stored_units[a] + veh.size <= self.config.storage:
            self.stored_units[a] += veh.size
            self.queues[a].append(veh)
        else:
            veh.blocked_ever = True
            self.blocked_ever += 1
            self.upstream_units[a] += veh.size
            self.upstream[a].append(veh)

    def phase_pressure(self, phase):
        """Queued + upstream size-units demanding ``phase`` (peds: count)."""
        if phase == "PED":
            return len(self.ped_queue)
        return sum(
            self.stored_units[a] + self.upstream_units[a]
            for a in PHASE_APPROACHES[phase]
        )

    def phase_oldest_wait(self, phase, tick):
        """Age of the oldest waiter for ``phase``; -1 when nobody waits."""
        if phase == "PED":
            return tick - self.ped_queue[0].arrival if self.ped_queue else -1
        oldest = None
        for a in PHASE_APPROACHES[phase]:
            # FIFO within each queue: only the heads can be oldest.
            for queue in (self.queues[a], self.upstream[a]):
                if queue and (oldest is None or queue[0].arrival < oldest):
                    oldest = queue[0].arrival
        return -1 if oldest is None else tick - oldest

    def any_demand(self):
        return bool(self.ped_queue) or any(
            self.queues[a] or self.upstream[a] for a in APPROACHES
        )

    def oldest_emergency_phase(self):
        waiting = [v for v in self.emergency_waiting if not v.completed]
        if not waiting:
            return None
        oldest = min(waiting, key=lambda v: (v.arrival, APPROACHES.index(v.approach)))
        return _APPROACH_PHASE[oldest.approach]

    def phase_has_emergency(self, phase):
        return any(
            not v.completed and _APPROACH_PHASE[v.approach] == phase
            for v in self.emergency_waiting
        )

    # -- switching -----------------------------------------------------------

    def switch_to(self, target):
        if target == self.phase or self.pending_phase is not None:
            return
        self.phase_switches += 1
        self.discharged_last_tick = False
        if self.config.switch_lost_ticks == 0:
            self.phase = target
            self.phase_age = 0
        else:
            self.pending_phase = target
            self.lost_remaining = self.config.switch_lost_ticks

    # -- policies ------------------------------------------------------------

    def decide(self, tick):
        if self.policy == "round_robin":
            self._decide_round_robin()
        elif self.policy == "fifo":
            self._decide_fifo(tick)
        else:
            self._decide_adaptive(tick)

    def _decide_round_robin(self):
        split = self.config.fixed_splits[PHASES.index(self.phase)]
        if self.phase_age >= split:
            nxt = PHASES[(PHASES.index(self.phase) + 1) % len(PHASES)]
            self.switch_to(nxt)

    def _decide_fifo(self, tick):
        # Oldest waiting road user; ties: vehicles before pedestrians,
        # then approach order N, E, S, W.
        best = None  # (arrival, kind, approach idx, phase)
        for idx, a in enumerate(APPROACHES):
            for queue in (self.queues[a], self.upstream[a]):
                if not queue:
                    continue
                key = (queue[0].arrival, 0, idx)
                if best is None or key < best[:3]:
                    best = key + (_APPROACH_PHASE[a],)
        if self.ped_queue:
            key = (self.ped_queue[0].arrival, 1, len(APPROACHES))
            if best is None or key < best[:3]:
                best = key + ("PED",)
        if best is None:
            return
        target = best[3]
        if target == self.phase:
            return
        if self.phase_pressure(self.phase) == 0 or self.phase_age >= self.config.min_green:
            self.switch_to(target)

    def _next_platoon_tick(self, tick):
        """First platoon arrival tick >= tick, or None if no green wave."""
        if not self.gw_active:
            return None
        offset, period = self.gw_offset, self.gw_period
        if tick <= offset:
            return offset
        k = math.ceil((tick - offset) / period)
        return offset + k * period

    def _ped_due(self, tick, guard_only=False):
        """Whether adaptive should insert a PED phase now."""
        if not self.ped_queue:
            return False
        oldest_wait = tick - self.ped_queue[0].arrival
        if self.policy == "adaptive":
            # Guard: force PED so it *starts* by ped_max_wait.
            if oldest_wait + self.config.switch_lost_ticks >= self.config.ped_max_wait:
                return True
            if guard_only:
                return False
            if len(self.ped_queue) >= self.config.ped_batch:
                return True
            if oldest_wait >= self.config.ped_soft_wait:
                return True
            return False
        # Ablation: no wait guarantee -- batch or empty road only.
        if guard_only:
            return False
        if len(self.ped_queue) >= self.config.ped_batch:
            return True
        vehicle_pressure = self.phase_pressure("NS") + self.phase_pressure("EW")
        return vehicle_pressure == 0

    def _desired_green(self, phase):
        """Queue-weighted split for a vehicle phase."""
        cfg = self.config
        capacity = (
            cfg.discharge_rate * (1.0 - cfg.downstream_blockage)
            * len(PHASE_APPROACHES[phase])
        )
        if capacity <= 0:
            return cfg.max_green
        clear_ticks = math.ceil(self.phase_pressure(phase) / capacity)
        return max(cfg.min_green, min(cfg.max_green, cfg.min_green + clear_ticks))

    def _best_other_vehicle_phase(self, tick):
        """Higher-pressure other vehicle phase, or None if it is empty."""
        other = "EW" if self.phase == "NS" else "NS"
        if self.phase_pressure(other) == 0:
            return None
        return other

    def _decide_adaptive(self, tick):
        cfg = self.config
        current = self.phase

        # 1. Emergency preemption: force the oldest emergency vehicle's
        #    phase immediately, unless one is already being served here.
        emergency_phase = self.oldest_emergency_phase()
        if emergency_phase is not None and emergency_phase != current:
            if not self.phase_has_emergency(current):
                self.emergency_preemptions += 1
                self.switch_to(emergency_phase)
                return

        # 2. Pedestrian max-wait guard overrides everything else
        #    (except an emergency already in the current phase).
        if current != "PED" and self._ped_due(tick, guard_only=True):
            if not self.phase_has_emergency(current):
                self.switch_to("PED")
                return

        # 3. Green wave: hold the platoon phase through the platoon's
        #    passage window, pre-position for an imminent platoon, and
        #    hold briefly rather than switching away and back.
        platoon_tick = self._next_platoon_tick(tick)
        if platoon_tick is not None:
            if (self.gw_duration and tick >= self.gw_offset
                    and (tick - self.gw_offset) % self.gw_period < self.gw_duration):
                if current != self.gw_phase:
                    self.switch_to(self.gw_phase)
                return
            until = platoon_tick - tick
            if current == self.gw_phase and 0 < until <= cfg.green_wave_hold:
                return  # hold the phase; switching away and back costs more
            if current != self.gw_phase and until <= cfg.switch_lost_ticks:
                self.switch_to(self.gw_phase)
                return
            if (current != self.gw_phase and current != "PED"
                    and self.phase_age >= cfg.min_green
                    and until <= cfg.switch_lost_ticks + cfg.green_wave_hold
                    and self.phase_pressure(current) == 0):
                self.switch_to(self.gw_phase)
                return

        # 4. PED phase behaviour: drain the batch, cap the phase,
        #    leave as soon as it is empty.
        if current == "PED":
            if not self.ped_queue:
                target = self._best_other_vehicle_phase(tick) or (
                    "NS" if self.phase_pressure("NS") else
                    "EW" if self.phase_pressure("EW") else None
                )
                if target:
                    self.switch_to(target)
                return
            if self.phase_age >= cfg.max_ped_green and (
                self.phase_pressure("NS") or self.phase_pressure("EW")
            ):
                target = "NS" if self.phase_pressure("NS") >= self.phase_pressure("EW") else "EW"
                self.switch_to(target)
            return

        # 5. Pedestrian batch / soft-wait insertion, at a natural phase
        #    boundary (desired split reached) rather than interrupting
        #    a discharging phase -- the guard in step 2 is the override.
        if self._ped_due(tick) and (
            self.phase_pressure(current) == 0
            or self.phase_age >= self._desired_green(current)
            or len(self.ped_queue) >= 2 * cfg.ped_batch
        ):
            self.switch_to("PED")
            return

        # 6. Skip empty phases.
        if self.phase_pressure(current) == 0:
            other = self._best_other_vehicle_phase(tick)
            if other:
                self.switch_to(other)
            elif self.ped_queue:
                self.switch_to("PED")
            return

        if self.phase_age < cfg.min_green:
            return

        other = self._best_other_vehicle_phase(tick)

        # 7. Vehicle starvation guard: the other phase's oldest waiter
        #    is both beyond the bound and far older than this phase's
        #    (in overload both are ancient; the split cap governs).
        if other:
            other_wait = self.phase_oldest_wait(other, tick)
            current_wait = self.phase_oldest_wait(current, tick)
            if (other_wait >= cfg.vehicle_max_wait
                    and other_wait - current_wait >= cfg.vehicle_max_wait // 2):
                self.switch_to(other)
                return

        # 8. Queue-weighted split, extended while discharging.
        desired = self._desired_green(current)
        if self.phase_age >= cfg.max_green:
            if other:
                self.switch_to(other)
            elif self._ped_due(tick):
                self.switch_to("PED")
            return
        if self.phase_age >= desired:
            if other:
                extending = (
                    self.discharged_last_tick
                    and self.phase_pressure(current) > self.phase_pressure(other)
                    and self.phase_oldest_wait(other, tick) < cfg.vehicle_max_wait
                )
                if not extending:
                    self.switch_to(other)
            elif self._ped_due(tick):
                self.switch_to("PED")

    # -- discharge -----------------------------------------------------------

    def discharge(self, tick):
        """Discharge the green phase for one tick; returns size discharged."""
        cfg = self.config
        discharged = 0.0
        if self.phase == "PED":
            self.ped_credit = min(
                self.ped_credit + cfg.ped_rate, cfg.ped_rate
            ) if not self.ped_queue else self.ped_credit + cfg.ped_rate
            while self.ped_queue and self.ped_credit >= 1.0:
                ped = self.ped_queue.popleft()
                self.ped_credit -= 1.0
                discharged += 1.0
                self.ped_completed += 1
                wait = (tick + 1) - ped.arrival - FREE_FLOW_TICKS
                assert wait >= 0, "pedestrian completed before arriving"
                self.ped_waits.append(wait)
            if not self.ped_queue:
                self.ped_credit = min(self.ped_credit, cfg.ped_rate)
            return discharged

        rate = cfg.discharge_rate * (1.0 - cfg.downstream_blockage)
        for a in PHASE_APPROACHES[self.phase]:
            if not self.queues[a]:
                self.credit[a] = min(self.credit[a] + rate, rate)
                continue
            self.credit[a] += rate
            while self.queues[a] and self.credit[a] > 0:
                head = self.queues[a][0]
                if self.credit[a] >= head.remaining:
                    self.credit[a] -= head.remaining
                    discharged += head.remaining
                    self.queues[a].popleft()
                    self.stored_units[a] -= head.size
                    head.completed = True
                    self.completed += 1
                    delay = (tick + 1) - head.arrival - FREE_FLOW_TICKS
                    assert delay >= 0, "vehicle completed before arriving"
                    self.delays.append(delay)
                    self.delays_by_approach[a].append(delay)
                    if head.priority:
                        self.emergency_delays.append(delay)
                else:
                    discharged += self.credit[a]
                    head.remaining -= self.credit[a]
                    self.credit[a] = 0.0
            if not self.queues[a]:
                self.credit[a] = min(self.credit[a], rate)
        return discharged

    # -- main loop -------------------------------------------------------------

    def run(self):
        demand, cfg = self.demand, self.config
        vehicles_by_tick = {}
        for vid, v in enumerate(demand.vehicles):
            vehicles_by_tick.setdefault(v.tick, []).append(
                _Vehicle(vid, v.approach, v.tick, v.size, v.priority)
            )
        peds_by_tick = {}
        for pid, p in enumerate(demand.peds):
            peds_by_tick.setdefault(p.tick, []).append(_Ped(pid, p.tick))

        for tick in range(demand.ticks):
            self._admit_upstream()
            for veh in vehicles_by_tick.get(tick, ()):
                self._arrive_vehicle(veh)
            for ped in peds_by_tick.get(tick, ()):
                self.ped_queue.append(ped)
            if any(self.upstream[a] for a in APPROACHES):
                self.spillback_ticks += 1

            if self.lost_remaining == 0:
                self.decide(tick)

            if self.lost_remaining > 0:
                # Yellow/all-red: nobody discharges.
                self.lost_ticks += 1
                self.lost_remaining -= 1
                self.discharged_last_tick = False
                if self.lost_remaining == 0:
                    self.phase = self.pending_phase
                    self.pending_phase = None
                    self.phase_age = 0
                continue

            discharged = self.discharge(tick)
            self.discharged_last_tick = discharged > 0
            if discharged == 0 and self.any_demand():
                self.wasted_green_ticks += 1
            self.phase_age += 1

        return self._metrics()

    def _metrics(self):
        demand = self.demand
        queued = sum(len(self.queues[a]) for a in APPROACHES)
        blocked_waiting = sum(len(self.upstream[a]) for a in APPROACHES)
        arrived = len(demand.vehicles)
        # Conservation, exact.
        assert arrived == self.completed + queued + blocked_waiting, (
            arrived, self.completed, queued, blocked_waiting)
        assert len(demand.peds) == self.ped_completed + len(self.ped_queue)

        delays = sorted(self.delays)
        per_approach_mean = {}
        per_approach_arrived = {a: 0 for a in APPROACHES}
        per_approach_completed = {}
        for v in demand.vehicles:
            per_approach_arrived[v.approach] += 1
        for a in APPROACHES:
            ds = self.delays_by_approach[a]
            per_approach_completed[a] = len(ds)
            per_approach_mean[a] = (sum(ds) / len(ds)) if ds else 0.0

        emergency_arrived = sum(1 for v in demand.vehicles if v.priority)
        metrics = {
            "policy": self.policy,
            "scenario": demand.scenario,
            "seed": demand.seed,
            "ticks": demand.ticks,
            "arrived": arrived,
            "completed": self.completed,
            "queued": queued,
            "blocked": self.blocked_ever,
            "blocked_waiting": blocked_waiting,
            "spillback_ticks": self.spillback_ticks,
            "mean_delay": (sum(delays) / len(delays)) if delays else 0.0,
            "p95_delay": float(_nearest_rank(delays, 0.95)) if delays else 0.0,
            "max_delay": float(delays[-1]) if delays else 0.0,
            "per_approach_mean_delay": per_approach_mean,
            "per_approach_arrived": per_approach_arrived,
            "per_approach_completed": per_approach_completed,
            "ped_arrived": len(demand.peds),
            "ped_completed": self.ped_completed,
            "ped_queued": len(self.ped_queue),
            "ped_mean_wait": (sum(self.ped_waits) / len(self.ped_waits)) if self.ped_waits else 0.0,
            "ped_max_wait": float(max(self.ped_waits)) if self.ped_waits else 0.0,
            "throughput": self.completed / demand.ticks,
            "wasted_green_ticks": self.wasted_green_ticks,
            "phase_switches": self.phase_switches,
            "lost_ticks": self.lost_ticks,
            "emergency_arrived": emergency_arrived,
            "emergency_completed": len(self.emergency_delays),
            "emergency_delay": (
                sum(self.emergency_delays) / len(self.emergency_delays)
                if self.emergency_delays else 0.0
            ),
            "emergency_max_delay": (
                float(max(self.emergency_delays)) if self.emergency_delays else 0.0
            ),
            "emergency_preemptions": self.emergency_preemptions,
            "jain_fairness": jain_fairness(per_approach_mean, per_approach_completed),
        }
        assert tuple(metrics.keys()) == METRIC_KEYS
        return metrics


def _nearest_rank(sorted_values, q):
    idx = max(0, math.ceil(q * len(sorted_values)) - 1)
    return sorted_values[idx]


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def run_simulation(policy, demand, config=None):
    """Run one ``policy`` over a :class:`DemandTrace`; return metrics dict.

    The metrics dict is JSON-serialisable and has exactly
    :data:`METRIC_KEYS` for every policy.  The trace is not mutated,
    so the same trace can be replayed across policies.  ``config``
    defaults to :class:`JunctionConfig` defaults (note: unlike
    :func:`simulate`, no scenario-recommended config is applied --
    the trace may be custom).
    """
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; expected one of {POLICIES}")
    if not isinstance(demand, DemandTrace):
        raise TypeError("demand must be a DemandTrace (see make_scenario/make_trace)")
    return _Junction(policy, demand, config or JunctionConfig()).run()


def simulate(policy, scenario="balanced", seed=0, ticks=600, config=None):
    """Generate a scenario trace and run one policy over it.

    When ``config`` is None the scenario's
    :func:`recommended_config` is used (only ``overload`` differs
    from defaults).  Returns the metrics dict.
    """
    demand = make_scenario(scenario, seed=seed, ticks=ticks)
    return run_simulation(policy, demand, config or recommended_config(scenario))


def compare_policies(scenario="balanced", seed=0, ticks=600, policies=POLICIES,
                     config=None):
    """Run several policies over *identical* seeded demand.

    Returns ``{policy: metrics}`` in the order ``policies`` was given.
    When ``config`` is None the scenario's recommended config is used
    for every policy.
    """
    demand = make_scenario(scenario, seed=seed, ticks=ticks)
    cfg = config or recommended_config(scenario)
    return {policy: run_simulation(policy, demand, cfg) for policy in policies}
