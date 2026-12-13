# Traffic Protocol

Signal timing for request flow — green waves, phase splits, pedestrian
phases, gridlock, adaptive signals, rush hour — modelled as one
simulated junction and specified like a protocol.

**Live demo:** https://geltraxgt.github.io/traffic-protocol/
(in-browser miniature; the bench numbers below are authoritative)

![Traffic Protocol demo: rush hour, adaptive policy, junction and counters](docs/screenshots/demo.png)

![Junction running: phases change, queues discharge](docs/screenshots/junction.gif)

![Overload: all four approaches full, spillback blocked upstream, pedestrian phase running](docs/screenshots/gridlock.png)

This is a simulation and a protocol sketch (Crazy slate 8). It is
**not** a traffic-engineering tool and **not** an IETF standard.
Honest losses are published, not hidden — and there are several,
including scenarios where the adaptive policy is plainly worse than
the baselines. See [Honest losses](#honest-losses).

## What it is

One junction, four vehicle approaches (`N`, `E`, `S`, `W`) plus a
pedestrian phase (`PED`). Phases are `NS`, `EW`, and `PED`;
switching phases costs lost time (yellow/all-red ticks where nobody
discharges). Vehicles have size (trucks consume more discharge
capacity) and some are emergency vehicles. Each approach has finite
storage: arrivals to a full approach are blocked upstream and
counted (`blocked`), never silently dropped, so conservation holds
exactly (`arrived = completed + queued + blocked_waiting`). A
downstream-blockage parameter slows discharge when exits are
blocked, so gridlock is representable.

Four policies run on **identical seeded demand** (same trace,
replayed):

- `fifo` — serve the phase of the oldest waiting vehicle
  (pedestrians count as an approach), minimum green, switch cost paid.
- `round_robin` — fixed-time signal: equal fixed splits NS/EW/PED in
  rotation regardless of queues. Wasted green is counted.
- `adaptive` — the Traffic Protocol: queue-weighted phase choice,
  skip empty phases, extend green while discharging, pedestrian
  phase on demand with a guaranteed maximum ped wait (the ped
  guard), emergency preemption (cost counted), and a green-wave
  offset in the platoon scenario.
- `adaptive_no_ped_guard` — ablation: adaptive with the ped guard
  removed, to price what the guard costs vehicles and buys
  pedestrians.

Full design: [SPEC.md](SPEC.md) (RFC-style, explicitly not IETF —
phases, splits, green-wave offsets, ped guard, preemption, gridlock,
abuse cases such as priority lying and ped-button spam, measurement
rules, honest limits). The binding slice contract is
[CONTRACT.md](CONTRACT.md).

Definitions that matter for reading the table:

- **Delay** = completion tick − arrival tick − 1 free-flow tick,
  never negative. Delay statistics cover completed vehicles only
  (see the overload survivorship warning below).
- **Jain fairness** is Jain's index over per-approach
  `x = 1/(1 + mean_delay)`, over approaches with at least one
  completion (SPEC §9.5, aligned to the core at integration; an
  earlier draft defined it over completed/arrived ratios — that is
  not what these numbers compute). It rewards equal *delay*, not
  equal throughput. The in-browser demo computes Jain over
  completion ratios in miniature; bench numbers are authoritative.
- **Throughput** in the core metrics is `throughput`
  (completed/ticks); the bench normalises it to
  `throughput_per_tick` in `results.json`.
- **Emergency delay** is mean delay of completed emergency
  vehicles; the core returns `0.0` when none completed (a known
  wart, SPEC §9.6 — every bench run below had emergency
  completions, `emergency_delay_runs = 5` throughout).

## Benchmark (real numbers)

`./bin/traffic bench` — 7 scenarios × 4 policies × seeds 1–5,
2000 ticks per run, means over seeds. Raw per-seed runs are in
[bench/results.json](bench/results.json); re-running the bench
reproduces that file byte-for-byte. Every figure in this table is
traceable to `results.json`.

| Scenario | Policy | Completed / arrived | Blocked | Mean delay | p95 delay | Ped mean / max wait | Jain | Wasted green | Emergency delay |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| balanced | fifo | 2343.4 / 2367.0 | 60.8 | 22.29 | 49.4 | 24.41 / 70.0 | 0.970 | 0.0 | 21.72 |
| balanced | round_robin | 2219.6 / 2367.0 | 1028.8 | 69.08 | 168.2 | 16.01 / 36.0 | 0.900 | 302.0 | 63.73 |
| balanced | adaptive | 2355.0 / 2367.0 | 11.6 | 15.15 | 39.0 | 31.11 / 66.4 | 0.963 | 0.0 | 7.95 |
| balanced | adaptive_no_ped_guard | 2359.2 / 2367.0 | 6.4 | 12.73 | 32.6 | 94.59 / 246.8 | 0.973 | 0.0 | 6.27 |
| rush_hour | fifo | 2697.2 / 2791.8 | 1532.4 | 50.89 | 91.0 | 39.93 / 101.6 | 0.950 | 0.0 | 53.20 |
| rush_hour | round_robin | 1736.4 / 2791.8 | 2109.4 | 328.06 | 899.8 | 14.74 / 36.0 | 0.523 | 540.8 | 342.96 |
| rush_hour | adaptive | 2595.4 / 2791.8 | 1246.2 | 51.21 | 108.8 | 40.56 / 145.4 | 0.949 | 0.0 | 39.46 |
| rush_hour | adaptive_no_ped_guard | 2732.2 / 2791.8 | 531.2 | 25.87 | 64.0 | 97.42 / 289.8 | 0.951 | 0.0 | 18.07 |
| side_street | fifo | 2040.4 / 2075.8 | 743.4 | 29.45 | 65.2 | 27.15 / 76.2 | 0.473 | 0.0 | 25.60 |
| side_street | round_robin | 1532.8 / 2075.8 | 1065.6 | 193.81 | 844.6 | 15.35 / 36.0 | 0.726 | 633.8 | 144.82 |
| side_street | adaptive | 2049.6 / 2075.8 | 283.6 | 18.12 | 47.6 | 31.51 / 72.0 | 0.602 | 0.0 | 11.20 |
| side_street | adaptive_no_ped_guard | 2058.6 / 2075.8 | 114.2 | 13.97 | 36.2 | 98.39 / 293.0 | 0.637 | 0.0 | 8.30 |
| pedestrian_heavy | fifo | 1879.6 / 1989.4 | 558.6 | 57.82 | 136.6 | 73.30 / 157.2 | 0.904 | 0.0 | 55.62 |
| pedestrian_heavy | round_robin | 1964.4 / 1989.4 | 34.8 | 22.08 | 53.0 | 262.57 / 503.0 | 0.957 | 81.6 | 21.43 |
| pedestrian_heavy | adaptive | 1164.6 / 1989.4 | 812.4 | 27.10 | 64.0 | 14.67 / 44.2 | 0.957 | 0.0 | 7.05 |
| pedestrian_heavy | adaptive_no_ped_guard | 1164.6 / 1989.4 | 812.4 | 27.10 | 64.0 | 14.67 / 44.2 | 0.957 | 0.0 | 7.05 |
| platoon | fifo | 1474.0 / 1475.2 | 0.0 | 5.85 | 15.4 | 8.71 / 24.4 | 0.950 | 0.0 | 2.37 |
| platoon | round_robin | 1465.0 / 1475.2 | 0.0 | 15.54 | 34.6 | 15.42 / 35.8 | 0.955 | 577.6 | 10.02 |
| platoon | adaptive | 1474.2 / 1475.2 | 0.0 | 4.17 | 18.6 | 17.44 / 57.4 | 0.739 | 11.0 | 3.00 |
| platoon | adaptive_no_ped_guard | 1474.2 / 1475.2 | 0.0 | 4.04 | 18.2 | 19.36 / 88.2 | 0.738 | 11.2 | 2.80 |
| overload | fifo | 2275.2 / 5215.6 | 5087.8 | 572.53 | 1074.2 | 417.59 / 962.0 | 0.998 | 0.0 | 631.89 |
| overload | round_robin | 1925.8 / 5215.6 | 5093.2 | 632.81 | 1204.0 | 15.23 / 36.0 | 0.999 | 292.0 | 743.64 |
| overload | adaptive | 849.4 / 5215.6 | 5063.2 | 199.12 | 385.0 | 59.92 / 108.8 | 0.975 | 0.0 | 155.30 |
| overload | adaptive_no_ped_guard | 816.8 / 5215.6 | 5067.2 | 179.44 | 365.8 | 88.21 / 180.8 | 0.971 | 0.0 | 142.05 |
| light | fifo | 462.2 / 462.8 | 0.0 | 1.81 | 5.0 | 2.75 / 8.2 | 0.999 | 0.0 | 1.13 |
| light | round_robin | 462.0 / 462.8 | 0.0 | 10.55 | 27.6 | 16.65 / 36.0 | 0.993 | 1234.8 | 2.97 |
| light | adaptive | 462.2 / 462.8 | 0.0 | 1.78 | 4.6 | 3.27 / 14.2 | 0.999 | 0.0 | 1.07 |
| light | adaptive_no_ped_guard | 462.2 / 462.8 | 0.0 | 1.78 | 4.6 | 3.27 / 14.2 | 0.999 | 0.0 | 1.07 |

### What the numbers say

- **Balanced / side_street / light:** adaptive has the lowest mean
  delay of the three headline policies (balanced 15.15 vs fifo
  22.29 vs round_robin 69.08; side_street 18.12 vs 29.45 vs
  193.81; light 1.78 vs 1.81 vs 10.55) and by far the lowest
  emergency delay in balanced/side_street. Fixed round-robin wastes
  enormous green (302.0 wasted ticks balanced, 1234.8 in light).
- **Platoon (green wave):** adaptive mean delay 4.17 beats fifo
  5.85 and round_robin 15.54 — but its p95 (18.6) is *worse* than
  fifo's (15.4), its Jain fairness collapses (0.739 vs 0.950/0.955),
  and pedestrians wait longer (17.44 vs fifo 8.71). The green wave
  is bought by favouring the platoon axis. And it is platooned
  arrivals plus a known offset parameter at one junction — there is
  no corridor of junctions here.
- **The ped guard is expensive, and it works.** Removing it
  (`adaptive_no_ped_guard`) cuts vehicle mean delay in balanced
  (15.15 → 12.73), rush_hour (51.21 → 25.87), and side_street
  (18.12 → 13.97) — while pedestrian mean wait explodes
  (31.11 → 94.59, 40.56 → 97.42, 31.51 → 98.39; max waits
  246.8–293.0). That trade is the protocol's explicit policy
  choice, priced.

## Honest losses

- **Pedestrian-heavy is a rout.** Adaptive completes only
  1164.6 of 1989.4 vehicles, vs round_robin's 1964.4 and fifo's
  1879.6, with 812.4 blocked arrivals. Its vehicle mean delay
  (27.10) also loses to round_robin (22.08). What it buys is
  pedestrian wait: 14.67 mean / 44.2 max, vs round_robin starving
  pedestrians at 262.57 mean / 503.0 max. Serving peds on demand at
  this demand rate switches phases so often (485.4 switches vs
  round_robin's 136.0) that vehicle throughput collapses. The
  ablation is identical here — ped demand itself, not the guard,
  triggers the phases. As tuned, adaptive is the wrong policy for
  a pedestrian-heavy junction if vehicle throughput matters.
- **Overload: adaptive completes far fewer vehicles.** 849.4
  completed vs fifo 2275.2 and round_robin 1925.8 (of 5215.6
  arrived; ~5063–5093 blocked under every policy). Its lower mean
  delay (199.12 vs 572.53/632.81) is **survivorship bias**: delay
  covers only completed vehicles, and adaptive completes a small,
  luckier subset while the rest queue or sit blocked upstream.
  Read completed/arrived/blocked first in overload; nobody wins
  overload, and by completions adaptive loses it badly.
- **Rush hour: adaptive loses to plain FIFO.** Mean delay 51.21 vs
  fifo 50.89, p95 108.8 vs 91.0, completed 2595.4 vs 2697.2. The
  ablation shows why: without the ped guard adaptive would post
  25.87 — the guard (plus preemption/switching) eats the entire
  adaptive advantage on the heavy axis. Round-robin is catastrophic
  here (328.06 mean, 1736.4 completed), which is the only reason
  adaptive looks respectable in this row.
- **Fairness:** adaptive's Jain index is worse than fifo's in
  balanced (0.963 vs 0.970), rush_hour (0.949 vs 0.950), platoon
  (0.739 vs 0.950), and overload (0.975 vs 0.998), and worse than
  round_robin's in side_street (0.602 vs 0.726) and platoon.
  Queue-weighting favours heavy approaches; equal delay is not
  what it optimises.
- **Pedestrians under adaptive still wait** in vehicle-heavy
  scenarios (balanced ped mean 31.11 vs round_robin 16.01) — the
  guard bounds the worst case, it does not make peds fast.
- **Single junction, invented constants.** Discharge rates,
  storage, lost time, split bounds, arrival rates, and the ped
  guard value are chosen parameters, not measurements. No turning
  movements, no driver behaviour, no corridor, no real signal
  hardware, no authentication against priority lying / ped-button
  spam / platoon spoofing (SPEC discusses the abuse; the simulation
  assumes honest demand). Results are conditional on all of it.

## How to run

Python 3.10+ stdlib only. No dependencies, no build step.

```bash
./bin/traffic demo                 # all three headline policies, one seeded scenario
./bin/traffic demo --scenario rush_hour --seed 1 --ticks 600
./bin/traffic sim --scenario balanced --policy adaptive --seed 1
./bin/traffic bench                # 7 scenarios x 4 policies x seeds 1-5 -> bench/results.json
python3 -m unittest discover -s tests
```

Exit codes: `0` success, `2` refused (core absent — the bench/CLI
refuse rather than fabricate numbers), `1` usage/runtime error.

The demo is static: open `web/index.html`, or visit the
[live demo](https://geltraxgt.github.io/traffic-protocol/).
Zero external resources.

## Layout

- `traffic/core.py` — simulation core and policies (no I/O).
  `simulate(policy=..., scenario=..., seed=..., ticks=...)`.
- `SPEC.md` — the protocol spec and measurement rules.
- `bench/run_bench.py`, `bench/results.json` — benchmark harness
  and committed real results.
- `bin/traffic` — CLI (`demo|sim|bench`).
- `web/` — in-browser junction demo (miniature mirror of the rules).
- `tests/` — unit tests (core, CLI, smoke).
- `docs/screenshots/` — demo screenshot, junction GIF, gridlock shot.

## Licence

MIT — see [LICENSE](LICENSE).
