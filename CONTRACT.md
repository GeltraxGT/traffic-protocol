# Traffic Protocol — CONTRACT

Binding contract for all slices. Crazy slate 8, GeltraxGT only.
Signal timing for request flow: green waves, phase splits, pedestrian
phases (low priority), gridlock, adaptive signals, rush hour.

This is a simulation and a protocol sketch, not a traffic-engineering
tool and not an IETF standard. Honest losses are published, not hidden.

## Model (Slice A owns `traffic/core.py`)

Discrete ticks. One junction, four vehicle approaches (`N`, `E`, `S`, `W`)
plus a pedestrian phase (`PED`). Phases: `NS` (N+S green), `EW` (E+W
green), `PED` (pedestrians cross, all vehicles stop). Switching phases
costs lost time (yellow/all-red ticks where nobody discharges).

- Vehicle: id, approach, arrival tick, size (1 = car; larger = truck,
  consumes more discharge capacity), priority flag (emergency).
- Pedestrian: id, arrival tick. Low priority but bounded wait.
- Discharge: each green approach discharges up to a fixed rate per tick
  (vehicles, size-weighted). Pedestrian phase discharges peds at its rate.
- Queue spillback / gridlock: each approach has finite storage; arrivals
  to a full approach are blocked upstream and counted (`blocked`), never
  silently dropped. A junction whose exits are blocked discharges slower
  (downstream blockage parameter) — gridlock must be representable.
- Deterministic given a seed. Identical seeded demand trace replayed
  across policies. Conservation: arrived = completed + queued + blocked
  still waiting upstream. No vehicle completes before it arrives.

## Policies (identical demand, same metrics)

- `fifo` — junction serves the approach of the oldest waiting vehicle
  (pedestrians count as an approach), minimum green, switch cost paid.
- `round_robin` — fixed-time signal: equal fixed splits NS/EW/PED in
  rotation regardless of queues (wasted green counted).
- `adaptive` — the Traffic Protocol: queue-weighted phase splits, skip
  empty phases, extend green while discharging, pedestrian phase on
  demand with a guaranteed maximum ped wait, emergency preemption
  (priority vehicle forces its phase, cost counted).
- Optional ablation: `adaptive_no_ped_guard` or similar if useful.

Green wave: a corridor scenario (vehicles travelling N→S through the
junction in platoons released upstream on a cycle) where `adaptive`
offsets its NS phase to the platoon arrival; baselines do not. If a
full corridor model is too much, model platooned arrivals + offset
parameter and say so plainly.

## Metrics (JSON-serialisable dict, same keys every policy)

completed, arrived, blocked, mean_delay, p95_delay, max_delay,
per-approach mean delay, ped mean/max wait, throughput per tick,
wasted_green_ticks, phase_switches, Jain fairness over approaches
(defined in SPEC; state the definition), emergency delay if modelled.
Delay = completion tick − arrival tick − free-flow ticks (state the
free-flow convention; never negative).

## Scenarios (Slice B bench)

balanced, rush_hour (NS-heavy), side_street (EW-heavy asymmetric),
pedestrian_heavy, platoon (green-wave corridor arrivals), overload
(demand above capacity — queues grow, spillback/gridlock appears),
light (sparse traffic — fixed signals waste the most here).
Multiple seeds, means reported. Bench refuses rather than fabricates
if the core is missing.

## Slices

- **A — core**: `traffic/core.py`, `traffic/__init__.py`, `tests/`.
  Pure Python stdlib. No I/O in core.
- **B — spec/bench/CLI**: `SPEC.md` (RFC-style, explicitly not IETF:
  phases, splits, green wave offsets, ped guard, preemption, gridlock,
  abuse — priority lying, ped-button spam, platoon spoofing — measurement
  rules, honest limits), `bench/run_bench.py` writing
  `bench/results.json`, `bin/traffic` CLI (`demo|bench|sim`, exit
  0/2/1; bench refuses without core). `bin/traffic` must be executable
  (mode 100755 in the remote tree).
- **C — demo**: `web/index.html`, `web/traffic.js`, `web/style.css`
  (or similar), root `index.html` redirecting to `web/`. Canvas junction:
  approaches, queues, signal heads, phase indicator, policy toggle
  (fifo / round-robin / adaptive) on identical seeded demand, scenario
  selector incl. rush hour, counters in words (not colour alone),
  labelled in-browser simulation, loading state, keyboard accessible,
  prefers-reduced-motion respected, zero external resources.

## Rules

- Python stdlib only. Tests: `python3 -m unittest discover -s tests`.
- CI green on Python 3.10 and 3.12 before any PR merges.
- Real PRs/issues, real dates, no backdating, never credentials.
- README (integration) reports real benchmark numbers incl. losses.
- Demo mirrors the rules in miniature; bench numbers are authoritative.
