# Traffic Protocol Specification

```
Document:   Traffic Protocol, Slice B specification
Status:     Experimental simulation sketch. NOT an IETF document,
            NOT an RFC, NOT a traffic-engineering standard, and
            NOT safety-certified for any real junction.
Date:       2026-12-13
Project:    GeltraxGT/traffic-protocol (crazy slate 8)
Contract:   CONTRACT.md in this repository is binding; where this
            document and CONTRACT.md disagree, CONTRACT.md wins
            and the disagreement is a bug to fix, not a choice.
```

## Abstract

The Traffic Protocol is a signal-timing policy for a single simulated
junction with four vehicle approaches and a pedestrian phase. It is a
metaphor made executable: request flow at a junction, where phases are
service windows, queues are backlogs, lost time is context-switch cost,
spillback is a full upstream buffer, and a green wave is batching
aligned to a known arrival rhythm. This document defines the model,
the three policies under comparison (`fifo`, `round_robin`,
`adaptive`), the metrics, the abuse cases, and the measurement rules
so that benchmark numbers mean the same thing to every reader.

Honest losses are published, not hidden. If `adaptive` loses to a
baseline on a scenario, that result stands in the report.

## 1. Terminology

- **Tick**: one discrete simulation step. All times are in ticks.
  A tick has no fixed real-world duration in this model.
- **Approach**: one entry direction: `N`, `E`, `S`, `W` for vehicles,
  plus `PED` for pedestrians.
- **Phase**: a set of approaches given green together: `NS` (N and S),
  `EW` (E and W), `PED` (pedestrians; all vehicles stop).
- **Split**: the number of green ticks allotted to a phase in one
  cycle or service visit.
- **Cycle**: one rotation through the phases a policy chooses to serve.
- **Discharge**: vehicles (or pedestrians) completing the junction
  during a tick of their phase's green.
- **Lost time**: ticks spent switching phases (yellow / all-red)
  during which nobody discharges.
- **Storage**: finite queue capacity of an approach.
- **Spillback**: arrivals finding a full approach and being blocked
  upstream.
- **Gridlock**: discharge degraded because exits/downstream are
  blocked, so green time produces little or no completion.
- **Green wave / offset**: aligning a phase's green window to the
  known arrival time of a platoon released upstream.
- **Ped guard**: the guaranteed maximum pedestrian wait under
  `adaptive`.
- **Preemption**: an emergency (priority) vehicle forcing its phase.

The key words MUST, MUST NOT, SHOULD, and MAY in this document are
used in their ordinary sense for this simulation only. They carry no
IETF BCP 14 force; this is explicitly not an IETF specification.

## 2. Model

### 2.1 Junction and phases

One junction, four vehicle approaches (`N`, `E`, `S`, `W`) and one
pedestrian approach (`PED`). Exactly one phase is green at a time,
or the junction is in lost time between phases. There are no turning
movements, no conflict matrix beyond the phase definitions, no
lane geometry, and no driver behaviour. `NS` and `EW` are the only
vehicle phases; a vehicle from `N` and a vehicle from `S` never
conflict in this model.

### 2.2 Vehicles and pedestrians

- A **vehicle** has: an id, an approach, an arrival tick, a size
  (1 = car; larger = truck, consuming proportionally more discharge
  capacity), and a priority flag (emergency).
- A **pedestrian** has: an id and an arrival tick. Pedestrians are
  low priority but their wait is bounded (Section 6).
- No vehicle or pedestrian completes before it arrives.
- Conservation MUST hold at every tick boundary:

  ```
  arrived = completed + queued + blocked_still_waiting_upstream
  ```

  Blocked arrivals are counted, never silently dropped. A run that
  violates conservation is invalid and MUST NOT be reported.

### 2.3 Discharge

Each green approach discharges up to a fixed rate per tick,
size-weighted: a vehicle of size `s` consumes `s` units of that
approach's per-tick discharge capacity. The pedestrian phase
discharges pedestrians at its own rate. Discharge only happens
during green: not during lost time, not during another phase.

The exact rates are parameters of the core (`traffic/core.py`,
Slice A). Whatever values the core uses, they MUST be identical
across policies within a comparison, and a benchmark report SHOULD
state them or point at the core version that defines them.

### 2.4 Lost time

Switching phases costs lost time: a fixed number of ticks
(yellow/all-red) in which nobody discharges. Every policy pays the
same per-switch cost. A policy that switches often therefore pays
more total lost time; `phase_switches` (Section 9) exists to make
that cost visible rather than letting it hide inside delay.

Minimum green: once a phase starts, it SHOULD run at least a minimum
split before switching (except under emergency preemption,
Section 7), so that lost time is not paid for a one-tick green.

### 2.5 Spillback and gridlock

Each approach has finite storage. An arrival to a full approach is
**blocked upstream**: it does not enter the queue, it is counted in
`blocked`, and it remains part of conservation accounting as still
waiting upstream (it may enter later if the core models retries, in
which case the retry rule MUST be stated by the core; if it never
enters, that MUST be stated too — silently vanishing demand would
flatter every delay number).

A junction whose exits are blocked discharges slower: the core
exposes a downstream-blockage parameter that reduces effective
discharge during green. Gridlock MUST be representable: under
`overload` (Section 10), queues grow, storage fills, `blocked`
rises, and green ticks produce fewer completions. A model in which
overload merely makes queues longer without spillback is not
sufficient.

### 2.6 Determinism

The simulation is deterministic given a seed. The identical seeded
demand trace MUST be replayed across policies: same arrivals, same
sizes, same priority flags, same pedestrian arrivals. Comparing
policies on different demand is a measurement error, not a result.

## 3. Phase splits

A split is how long a phase stays green on one visit.

- **Fixed splits** (`round_robin`): equal fixed splits for `NS`,
  `EW`, and `PED` in rotation, regardless of queues. Green given to
  an empty phase is wasted and counted (`wasted_green_ticks`).
- **Demand splits** (`adaptive`): split length is queue-weighted —
  proportional to the size-weighted queued demand of the phase,
  bounded below by minimum green and above by a maximum green so
  one phase cannot hold the junction indefinitely. Empty phases are
  skipped (no split, no lost time paid to visit them). While a phase
  is actively discharging and its queue is non-empty, green MAY be
  extended up to the maximum.
- **Oldest-first splits** (`fifo`): the junction serves the approach
  of the oldest waiting vehicle (pedestrians count as an approach),
  respecting minimum green and paying switch cost. FIFO has no
  notion of batching: a single old vehicle on a side approach can
  pull a whole phase switch, and that cost is part of what the
  benchmark is meant to expose.

Split bounds (minimum/maximum green, fixed split length, lost-time
ticks) are core parameters. They MUST be the same for every policy
where the concept applies, and MUST NOT be tuned per scenario to
flatter one policy.

## 4. Green-wave offsets

In the `platoon` scenario, vehicles travel (conventionally N→S)
through the junction in platoons released upstream on a cycle. A
platoon released at tick `t0` with travel time `T` to the junction
arrives around `t0 + T`; the **offset** is that arrival time modulo
the cycle length. `adaptive` offsets its `NS` phase so green begins
just before the platoon arrives, letting the platoon discharge
without stopping. Baselines do not offset: `round_robin` keeps its
fixed rotation and `fifo` reacts to whoever is oldest, so platoons
may arrive on red and queue.

Honest scope: this is a single junction with platooned arrivals and
an offset parameter, not a corridor of coordinated signals. There
is no upstream junction being controlled, no platoon dispersion
model beyond what the core's arrival trace encodes, and no claim
that the offset generalises to a real corridor. The specification
says so plainly, per CONTRACT.md.

Offset abuse (spoofed platoons) is covered in Section 11.3.

## 5. Policies

All three policies run identical seeded demand and report identical
metric keys (Section 9).

### 5.1 `fifo`

Serve the approach of the oldest waiting vehicle; pedestrians count
as an approach for oldest-waiting purposes. Respect minimum green;
pay lost time on every switch. FIFO is the fairness-by-arrival
baseline: nobody is overtaken in priority order, but phase switches
are frequent and a lone vehicle can force an expensive switch.

### 5.2 `round_robin`

Fixed-time signal: equal fixed splits `NS`/`EW`/`PED` in rotation
regardless of queues. Predictable, starvation-free by construction,
and wasteful when a phase is empty — most visibly in `light`
traffic, where fixed signals waste the most. Wasted green is
counted, not excused.

### 5.3 `adaptive` (the Traffic Protocol)

- Queue-weighted phase splits (Section 3), bounded by min/max green.
- Skip empty phases entirely.
- Extend green while the phase is discharging, up to max green.
- Pedestrian phase on demand, with the ped guard (Section 6):
  pedestrians are low priority but MUST be served within a
  guaranteed maximum wait.
- Emergency preemption (Section 7), with its cost counted.
- Green-wave offset in the platoon scenario (Section 4).

An optional ablation (`adaptive_no_ped_guard` or similar) MAY be run
to price the ped guard: how much vehicle delay the guarantee costs,
and how much pedestrian wait it saves. If reported, it MUST be
labelled an ablation, not a fourth contender.

Known adaptive risks, stated up front: queue-weighting can starve a
light approach whose queue never outweighs a heavy one (watch
`max_delay` and Jain fairness, Section 9); extending green delays
the cross phase; skipping `PED` until the guard fires makes ped
wait cluster near the bound. These are results to measure, not
defects to hide.

## 6. Pedestrian guard

Pedestrians are low priority: `adaptive` does not give `PED` a fixed
split, and vehicle phases with real queues normally go first. But
low priority MUST NOT mean unbounded wait. The ped guard is a
maximum pedestrian wait `G_ped` (ticks, a core parameter): if the
oldest waiting pedestrian has waited `G_ped` ticks, `PED` MUST be
served next (after any in-progress minimum green and lost time),
ahead of vehicle demand splits. Emergency preemption (Section 7)
MAY jump ahead of a fired ped guard, and if it does, the resulting
ped wait above `G_ped` MUST show up honestly in `ped_max_wait`.

Ped-button spam (Section 11.2) MUST NOT be able to convert the guard
into a denial-of-service on vehicle phases: demand is coalesced
(one pending ped phase, not one per press) and `PED` splits are
bounded like any other split.

## 7. Emergency preemption

A priority (emergency) vehicle forces its phase: when one is waiting
(or arrives), `adaptive` switches to that vehicle's phase as soon
as minimum-green/lost-time mechanics allow, ahead of queue-weighted
splits and ahead of a fired ped guard. Preemption is not free: the
interrupted phase loses its remaining green, lost time is paid, and
the cross traffic's added delay is real. `emergency_delay`
(Section 9) reports what priority vehicles themselves experienced;
the cost to everyone else appears in their delay and in
`phase_switches`. A benchmark MUST NOT report emergency delay
without the surrounding metrics that show who paid for it.

Only `adaptive` preempts. Baselines treat priority vehicles as
ordinary vehicles, which is exactly the contrast the metric exists
to show.

## 8. Scenarios

The bench (Slice B, `bench/run_bench.py`) runs these scenarios.
Scenario names are passed to the core; the demand parameters behind
each name are defined by the core (Slice A) and MUST match the
intent below. If the core's parameters do not match the intent, the
scenario name is misleading and the mismatch MUST be fixed or
renamed before numbers are published.

| Scenario            | Intent |
|---------------------|--------|
| `balanced`          | Comparable demand on all approaches; the neutral case. |
| `rush_hour`         | NS-heavy demand; one axis dominates. |
| `side_street`       | EW-heavy asymmetric demand; the "main road" assumption is wrong. |
| `pedestrian_heavy` | Frequent pedestrian demand; prices the ped guard. |
| `platoon`           | Green-wave corridor arrivals (Section 4); only `adaptive` offsets. |
| `overload`          | Demand above capacity; queues grow, spillback/gridlock appears, `blocked` rises. |
| `light`             | Sparse traffic; fixed signals waste the most here. |

## 9. Metrics

Every run returns a JSON-serialisable dict with the same keys for
every policy. Required keys (CONTRACT.md):

`completed`, `arrived`, `blocked`, `mean_delay`, `p95_delay`,
`max_delay`, per-approach mean delay, `ped_mean_wait`,
`ped_max_wait`, throughput per tick, `wasted_green_ticks`,
`phase_switches`, Jain fairness over approaches, and
`emergency_delay` if priority vehicles are modelled.

### 9.1 Delay convention

```
delay = completion_tick - arrival_tick - free_flow_ticks
```

`free_flow_ticks = 1`: one tick is the free-flow traversal of the
junction (arrive, discharge on immediate green, complete). Delay is
therefore the extra ticks a vehicle spent waiting beyond unimpeded
passage, and MUST never be negative; a vehicle completing on the
tick after arrival has delay 0. Pedestrian wait uses the same
convention: `ped_wait = completion_tick - arrival_tick - 1`, never
negative. Emergency delay is the delay convention applied to
priority vehicles only.

If the core implements a different free-flow constant, the constant
MUST be stated wherever numbers are reported, and this section
updated to match — the convention is part of the result.

Censoring warning: delay statistics cover completed vehicles only.
Under `overload`, the vehicles still queued (or blocked upstream)
at the end are typically the worst-delayed, so `mean_delay` alone
flatters every policy. Reports MUST show `completed`, `arrived`,
and `blocked` alongside delay, especially for `overload`.

### 9.2 Percentiles

`p95_delay` is the 95th percentile of completed-vehicle delay by
the nearest-rank method: sort delays ascending, take the element at
rank `ceil(0.95 * n)`. If `n = 0` (nothing completed), delay
statistics are 0 and `completed = 0` says why.

### 9.3 Throughput

`throughput_per_tick = completed / ticks_run`. It is a completion
rate over the whole run, including lost time and wasted green;
that is the point.

### 9.4 Wasted green and phase switches

A green tick is **wasted** if the green phase discharges nothing
because no vehicle (or, for `PED`, no pedestrian) was queued in that
phase at the start of the tick. Green ticks that discharge nothing
because of downstream blockage are gridlock, not waste, and MUST
NOT be counted as wasted — conflating the two would blame the
policy for the exit's fault. `phase_switches` counts phase changes
(each incurring lost time).

### 9.5 Jain fairness

Fairness is Jain's index over per-approach **inverse-delay scores**
(as implemented in `traffic/core.py:jain_fairness`; this section was
aligned to the core at integration — an earlier draft defined Jain
over service ratios `completed/arrived`, which is *not* what the
published numbers compute):

```
x_i = 1 / (1 + mean_delay_i)    for approach i in {N, E, S, W}
J   = (sum_i x_i)^2 / (n * sum_i x_i^2)
```

- Approaches with zero completions are excluded (`n` counts only
  approaches that completed at least one vehicle). If fewer than two
  approaches count, `J = 1.0` by convention.
- `J = 1.0` means every counted approach had the same mean delay;
  `J` falls as mean delay concentrates on fewer approaches. Note
  this rewards *equal delay*, not equal throughput or equal
  completion fraction: a policy can score well by delaying everyone
  equally, and a policy that favours the heavy axis can score worse
  even while completing more vehicles. Read `J` alongside
  `completed`, `blocked`, and per-approach mean delay.
- Pedestrians are not in `J`; their treatment is reported directly
  via `ped_mean_wait` / `ped_max_wait`, because folding a
  deliberately low-priority class into the fairness index would
  hide the policy choice the ped guard makes explicit.
- The in-browser demo computes Jain over completed/arrived ratios
  in miniature; bench numbers (this definition) are authoritative.

### 9.6 Emergency delay

Mean delay (Section 9.1) of completed priority vehicles. As
implemented in the core, if no priority vehicle completed in a run
the value is `0.0` (not `null`/`None` as an earlier draft required)
— a known wart: 0 would falsely claim instant emergency passage, so
readers MUST check `emergency_completed` in the raw core metrics
before interpreting a 0. The bench normaliser accepts `None` if the
core ever returns it and averages over non-null runs only, reporting
how many runs contributed (`emergency_delay_runs`).

## 10. Measurement rules

1. **Identical demand.** Same seed, same trace, every policy
   (Section 2.6). No per-policy demand tweaks.
2. **Multiple seeds, means reported.** The bench runs several seeds
   per scenario/policy and reports means; per-seed raw runs are
   preserved in `bench/results.json` so any mean can be audited.
   A single-seed result MUST NOT be presented as the result.
3. **No cherry-picking.** All seven scenarios, all three policies,
   all seeds run are reported, including losses. Dropping a seed or
   scenario after seeing results invalidates the comparison.
4. **Refuse, don't fabricate.** If the core (`traffic.core`) is
   absent, the bench and CLI MUST refuse with a clear message and a
   non-zero exit, and MUST NOT write results. Placeholder numbers
   are worse than no numbers.
5. **State the setup.** Reports state ticks per run, seeds, core
   version/commit, and any parameter that differs from defaults.
   No warm-up period is discarded unless explicitly stated.
6. **Conservation check.** `arrived = completed + queued + blocked`
   (Section 2.2) is a precondition for believing any other number.
7. **Overload honesty.** In `overload`, delay is censored
   (Section 9.1); completion and blocked counts are headline
   numbers there, not footnotes.
8. **Demo vs bench.** The browser demo mirrors the rules in
   miniature for intuition; bench numbers are authoritative.

## 11. Abuse cases

The protocol sketch assumes demand signals (priority flags, ped
demand, platoon announcements, queue lengths) can lie. Each abuse
below names the attack, the damage, and the mitigation the design
requires. Mitigations are specified here; whether the simulation
models the attack is stated per case — an unmodelled mitigation is
a design requirement, not a measured result, and MUST NOT be
reported as measured.

### 11.1 Priority lying

**Attack:** a non-emergency vehicle sets the priority flag.
**Damage:** preemption on demand — its phase jumps the queue, cross
traffic pays lost time and delay, a fired ped guard is overridden.
Unbounded, every vehicle claims priority and preemption becomes the
whole policy (a priority-inflation collapse: when everything is
emergency, nothing is).
**Mitigation:** priority MUST be authenticated in any real
deployment (signed credential from an emergency service, not a
self-asserted flag); preemptions per approach per window SHOULD be
rate-limited; every preemption MUST be logged with its cost
(Section 7) so abuse is auditable. In simulation, the flag is
trusted input — the bench measures preemption cost, not
authentication.

### 11.2 Ped-button spam

**Attack:** repeated pedestrian demand signals (button mashing, a
stuck sensor, a script) with few or no actual pedestrians.
**Damage:** `PED` phases fire constantly, vehicle phases starve,
and the ped guard — meant as a floor for pedestrians — becomes a
ceiling on vehicle throughput.
**Mitigation:** demand coalescing (any number of presses = one
pending ped phase); a minimum interval between ped phases unless
the guard's max-wait would be violated by real waiting pedestrians;
ped splits bounded by the same max-green discipline as vehicle
phases. The guard bounds wait for people who exist; it MUST NOT
manufacture phases for signals that don't correspond to people.

### 11.3 Platoon spoofing

**Attack:** a fake platoon announcement (or a real platoon that
never arrives) causes `adaptive` to offset `NS` green to a phantom
arrival.
**Damage:** `NS` green is held for nobody (wasted green), `EW` and
`PED` wait for a ghost, and repeated spoofs can systematically
bias splits toward the spoofed axis.
**Mitigation:** offsets SHOULD be verified against observed arrivals
(trust the queue, not the announcement): if the platoon does not
materialise within a small window, the offset is abandoned and the
phase returns to queue-weighted splits; offset magnitude and
frequency MUST be capped; repeated phantom platoons from one source
SHOULD reduce that source's influence to zero. In simulation,
platoon arrivals are ground truth from the demand trace.

### 11.4 Demand flooding

**Attack:** fabricated arrivals (Sybil vehicles, spoofed queue
sensors) inflate one approach's apparent queue.
**Damage:** queue-weighted splits hand that approach most of the
green; honest approaches starve while the phantom queue "discharges"
nothing real. Finite storage bounds the lie somewhat — a full
approach blocks further arrivals — but a flooder can keep an
approach permanently full.
**Mitigation:** per-approach split weight MUST be capped (max green
already bounds the take per visit; the cap bounds the share across
visits); discharge-verified weighting — an approach whose green
repeatedly discharges far less than its claimed queue SHOULD have
its weight discounted; arrivals SHOULD be authenticated or at
least rate-limited per source in any real deployment. Jain
fairness and per-approach delay (Section 9) are the tripwires that
make flooding visible in results.

### 11.5 General principle

Every input that can move green time — priority, ped demand, platoon
timing, queue length — is an attack surface. The defence pattern is
the same in each case: authenticate the claim, cap its influence,
verify it against observed discharge, and log the cost. A policy
that trusts all four inputs unconditionally is a denial-of-service
invitation with a signal head.

## 12. Honest limits

- **One junction.** No network effects beyond a downstream-blockage
  parameter; no route choice, no rerouting around a red light, no
  neighbouring junction (the green wave is platooned arrivals plus
  an offset, Section 4 — not corridor control).
- **No geometry or behaviour.** No turning conflicts, lane changes,
  acceleration, gap acceptance, amber-running, or pedestrian
  crossing speeds. Discharge is a rate, not a car-following model.
- **Ticks are not seconds.** Nothing here calibrates to a real
  junction's timing, capacity, or safety intervals. This MUST NOT
  be used to time a real signal.
- **Pedestrians are deliberately low priority.** The ped guard
  bounds their wait, but the value judgement — vehicles first,
  pedestrians within a bound — is a policy choice of this sketch,
  stated openly, not a finding.
- **Adaptive can starve.** Queue-weighting favours heavy approaches;
  `max_delay` and Jain fairness exist to catch it, and a scenario
  where `adaptive` wins mean delay but loses fairness or max delay
  is a trade-off to report, not a win to declare.
- **Overload has no winner.** Above capacity, every policy's queues
  grow; differences are in who waits and how much is blocked, not
  in whether delay exists. Censored delay statistics (Section 9.1)
  make overload the easiest scenario to misread.
- **Abuse mitigations are specified, mostly unmodelled**
  (Section 11). The simulation measures timing policies under
  honest demand; it does not measure authentication or spoof
  resistance.
- **Parameters are choices.** Discharge rates, storage, lost time,
  split bounds, and the ped guard value shape every result. They
  are core parameters, identical across policies, and results are
  conditional on them.

## 13. Core interface (as landed)

Slice B was built against CONTRACT.md while Slice A built
`traffic/core.py` in parallel; at integration the adapter and this
section were reconciled to the core as landed:

```python
from traffic.core import simulate

metrics = simulate(policy=policy, scenario=scenario, seed=seed, ticks=ticks)
# scenario: one of "balanced", "rush_hour", "side_street",
#           "pedestrian_heavy", "platoon", "overload", "light"
# policy:   one of "fifo", "round_robin", "adaptive",
#           "adaptive_no_ped_guard" (ablation: adaptive without
#           the pedestrian-wait guard)
# seed:     int
# ticks:    int, run length
# returns:  dict with the Section 9 metric keys:
#           completed, arrived, blocked, mean_delay, p95_delay,
#           max_delay, per_approach_mean_delay (dict over N/E/S/W),
#           ped_mean_wait, ped_max_wait, throughput (vehicles/tick;
#           normalised by the bench to throughput_per_tick),
#           wasted_green_ticks, phase_switches, jain_fairness,
#           emergency_delay (float; 0.0 if none completed, §9.6),
#           plus diagnostics (queued, blocked_waiting, ped counts,
#           per-approach arrived/completed, lost_ticks, ...)
```

The bench and CLI call `simulate` with keyword arguments only
(`policy=`, `scenario=`, `seed=`, `ticks=`) — positional
`(scenario, policy, ...)` was the pre-integration assumption and is
wrong for the landed core. A small set of key aliases is normalised
(e.g. `throughput` → `throughput_per_tick`).
