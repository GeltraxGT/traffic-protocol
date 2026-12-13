#!/usr/bin/env python3
"""Traffic Protocol benchmark (Slice B).

Runs every scenario x policy x seed through traffic.core.simulate and
writes bench/results.json with per-seed raw runs plus means.

Refusal rule (CONTRACT.md / SPEC.md section 10.4): if traffic.core is
absent, this script refuses -- exit 2, clear message, writes nothing.
It never fabricates numbers. If the core is present but broken or
returns metrics missing required keys, exit 1 and write nothing
(a previous results.json is left untouched).

Assumed core interface (SPEC.md section 13):
    from traffic.core import simulate
    metrics = simulate(scenario, policy, seed, ticks) -> dict

Exit codes: 0 success, 2 refused (core absent), 1 error/usage.
Python stdlib only.
"""

import argparse
import importlib
import json
import math
import os
import statistics
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

SCENARIOS = [
    "balanced",
    "rush_hour",
    "side_street",
    "pedestrian_heavy",
    "platoon",
    "overload",
    "light",
]

SCENARIO_INTENT = {
    "balanced": "Comparable demand on all approaches; the neutral case.",
    "rush_hour": "NS-heavy demand; one axis dominates.",
    "side_street": "EW-heavy asymmetric demand; the main-road assumption is wrong.",
    "pedestrian_heavy": "Frequent pedestrian demand; prices the ped guard.",
    "platoon": "Green-wave corridor arrivals; only adaptive offsets.",
    "overload": "Demand above capacity; queues grow, spillback/gridlock, blocked rises.",
    "light": "Sparse traffic; fixed signals waste the most here.",
}

POLICIES = ["fifo", "round_robin", "adaptive"]

# Required metric keys (CONTRACT.md). emergency_delay may be None.
REQUIRED_KEYS = [
    "completed",
    "arrived",
    "blocked",
    "mean_delay",
    "p95_delay",
    "max_delay",
    "per_approach_mean_delay",
    "ped_mean_wait",
    "ped_max_wait",
    "throughput_per_tick",
    "wasted_green_ticks",
    "phase_switches",
    "jain_fairness",
    "emergency_delay",
]

# Small alias set normalised before validation (SPEC.md section 13).
KEY_ALIASES = {
    "throughput": "throughput_per_tick",
    "fairness": "jain_fairness",
    "jain": "jain_fairness",
    "per_approach_delay": "per_approach_mean_delay",
    "ped_wait_mean": "ped_mean_wait",
    "ped_wait_max": "ped_max_wait",
}

REFUSAL = (
    "refusing to run: traffic.core is not present in this checkout "
    "(Slice A core has not landed yet). No numbers were generated "
    "and nothing was written. Merge the core, then re-run."
)


class CoreAbsent(Exception):
    pass


class CoreBroken(Exception):
    pass


def load_simulate():
    """Return traffic.core.simulate or raise CoreAbsent/CoreBroken."""
    try:
        core = importlib.import_module('traffic.core')
    except ModuleNotFoundError as exc:
        # Only a missing traffic.core itself counts as "absent".
        # A missing import *inside* core is a broken core (exit 1).
        if exc.name in ("traffic.core", "traffic"):
            raise CoreAbsent(str(exc)) from exc
        raise CoreBroken(
            "traffic.core exists but failed to import: %s" % exc
        ) from exc
    except Exception as exc:  # syntax error, etc. in core
        raise CoreBroken(
            "traffic.core exists but failed to import: %r" % (exc,)
        ) from exc
    simulate = getattr(core, "simulate", None)
    if simulate is None or not callable(simulate):
        raise CoreBroken(
            "traffic.core is present but exposes no callable "
            "simulate(scenario, policy, seed, ticks); see SPEC.md "
            "section 13 for the assumed interface."
        )
    return simulate


def call_simulate(simulate, scenario, policy, seed, ticks):
    """Call simulate, tolerating keyword / omitted-ticks signatures.

    Only TypeError from argument binding triggers a fallback form;
    a TypeError raised inside the simulation is re-raised after the
    last form so real core bugs are not masked as signature issues.
    """
    attempts = [
        lambda: simulate(scenario, policy, seed, ticks),
        lambda: simulate(
            scenario=scenario, policy=policy, seed=seed, ticks=ticks
        ),
        lambda: simulate(scenario, policy, seed),
        lambda: simulate(scenario=scenario, policy=policy, seed=seed),
    ]
    last_exc = None
    for attempt in attempts:
        try:
            return attempt()
        except TypeError as exc:
            last_exc = exc
    raise CoreBroken(
        "traffic.core.simulate rejected every documented call form "
        "for scenario=%r policy=%r: %s" % (scenario, policy, last_exc)
    )


def normalise_metrics(raw, scenario, policy, seed):
    if not isinstance(raw, dict):
        raise CoreBroken(
            "simulate(%r, %r, seed=%r) returned %s, expected a dict "
            "of metrics" % (scenario, policy, seed, type(raw).__name__)
        )
    metrics = {}
    for key, value in raw.items():
        metrics[KEY_ALIASES.get(key, key)] = value
    missing = [k for k in REQUIRED_KEYS if k not in metrics]
    if missing:
        raise CoreBroken(
            "simulate(%r, %r, seed=%r) metrics missing required "
            "keys: %s (got: %s). Refusing to report partial metrics."
            % (scenario, policy, seed, ", ".join(missing),
               ", ".join(sorted(str(k) for k in metrics)))
        )
    for key in REQUIRED_KEYS:
        value = metrics[key]
        if key == "per_approach_mean_delay":
            if not isinstance(value, dict):
                raise CoreBroken(
                    "per_approach_mean_delay must be a dict over "
                    "approaches, got %s" % type(value).__name__
                )
            for approach, delay in value.items():
                if not _is_number(delay):
                    raise CoreBroken(
                        "per_approach_mean_delay[%r] is not a finite "
                        "number: %r" % (approach, delay)
                    )
        elif key == "emergency_delay" and value is None:
            pass  # SPEC 9.6: null when no priority vehicle completed
        elif not _is_number(value):
            raise CoreBroken(
                "metric %r is not a finite number: %r" % (key, value)
            )
    # Keep only known keys, in contract order, for stable output.
    return {key: metrics[key] for key in REQUIRED_KEYS}


def _is_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def mean_of(values):
    """Mean of non-None values; None if there are none."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    return sum(present) / len(present)


def summarise(runs):
    """Mean (+ stdev where meaningful) of each metric across seed runs."""
    summary = {}
    for key in REQUIRED_KEYS:
        if key == "per_approach_mean_delay":
            approaches = sorted(
                {a for run in runs for a in run[key]}
            )
            summary[key] = {
                approach: mean_of(
                    [run[key].get(approach) for run in runs]
                )
                for approach in approaches
            }
        else:
            values = [run[key] for run in runs]
            summary[key] = mean_of(values)
            present = [v for v in values if v is not None]
            if len(present) > 1:
                summary[key + "_stdev"] = statistics.pstdev(present)
            if key == "emergency_delay":
                summary["emergency_delay_runs"] = len(present)
    return summary


def run_bench(scenarios, policies, seeds, ticks):
    simulate = load_simulate()  # raises CoreAbsent before any work
    results = {
        "schema": 1,
        "ticks_per_run": ticks,
        "seeds": list(seeds),
        "scenarios": {},
        "notes": (
            "Means are over the listed seeds; per-seed raw runs are "
            "preserved under 'runs'. Identical seeded demand is "
            "replayed across policies by the core (SPEC.md 10.1). "
            "Delay = completion - arrival - 1 free-flow tick "
            "(SPEC.md 9.1); overload delay is censored, read "
            "completed/arrived/blocked alongside it."
        ),
    }
    for scenario in scenarios:
        scenario_block = {
            "intent": SCENARIO_INTENT.get(scenario, ""),
            "policies": {},
        }
        for policy in policies:
            runs = []
            for seed in seeds:
                raw = call_simulate(simulate, scenario, policy, seed, ticks)
                runs.append(normalise_metrics(raw, scenario, policy, seed))
            scenario_block["policies"][policy] = {
                "mean": summarise(runs),
                "runs": [
                    dict({"seed": seed}, **run)
                    for seed, run in zip(seeds, runs)
                ],
            }
            print(
                "%-18s %-12s completed=%.1f mean_delay=%.2f "
                "p95=%.2f blocked=%.1f jain=%.3f"
                % (
                    scenario,
                    policy,
                    scenario_block["policies"][policy]["mean"]["completed"],
                    scenario_block["policies"][policy]["mean"]["mean_delay"],
                    scenario_block["policies"][policy]["mean"]["p95_delay"],
                    scenario_block["policies"][policy]["mean"]["blocked"],
                    scenario_block["policies"][policy]["mean"]["jain_fairness"],
                )
            )
        results["scenarios"][scenario] = scenario_block
    return results


def write_results(results, output_path):
    """Atomic write: a failed bench never leaves partial JSON."""
    directory = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=".results-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(results, handle, indent=2, sort_keys=False)
            handle.write("\n")
        os.replace(tmp_path, output_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Usage errors are exit 1 here; exit 2 is reserved for
        # "refused: core absent" so callers can tell them apart.
        self.print_usage(sys.stderr)
        self.exit(1, "%s: error: %s\n" % (self.prog, message))


def parse_args(argv):
    parser = _Parser(
        prog="run_bench.py",
        description=(
            "Traffic Protocol benchmark: scenarios x policies x seeds "
            "via traffic.core.simulate, means written to results.json. "
            "Refuses (exit 2, writes nothing) if traffic.core is absent."
        ),
    )
    parser.add_argument(
        "--ticks", type=int, default=2000,
        help="ticks per run (default: 2000)",
    )
    parser.add_argument(
        "--seeds", default="1,2,3,4,5",
        help="comma-separated seeds (default: 1,2,3,4,5)",
    )
    parser.add_argument(
        "--scenarios", default=",".join(SCENARIOS),
        help="comma-separated scenarios (default: all seven)",
    )
    parser.add_argument(
        "--policies", default=",".join(POLICIES),
        help="comma-separated policies (default: fifo,round_robin,adaptive)",
    )
    parser.add_argument(
        "--output",
        default=os.path.join(REPO_ROOT, "bench", "results.json"),
        help="output JSON path (default: bench/results.json)",
    )
    args = parser.parse_args(argv)
    try:
        args.seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    except ValueError:
        parser.error("--seeds must be comma-separated integers")
    args.scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    args.policies = [p.strip() for p in args.policies.split(",") if p.strip()]
    if args.ticks <= 0:
        parser.error("--ticks must be positive")
    if not args.seeds:
        parser.error("--seeds must name at least one seed")
    unknown = [s for s in args.scenarios if s not in SCENARIOS]
    if unknown:
        parser.error(
            "unknown scenario(s): %s (known: %s)"
            % (", ".join(unknown), ", ".join(SCENARIOS))
        )
    unknown = [p for p in args.policies if p not in POLICIES]
    if unknown:
        parser.error(
            "unknown policy(ies): %s (known: %s)"
            % (", ".join(unknown), ", ".join(POLICIES))
        )
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        results = run_bench(
            args.scenarios, args.policies, args.seeds, args.ticks
        )
    except CoreAbsent:
        print(REFUSAL, file=sys.stderr)
        return 2
    except CoreBroken as exc:
        print("error: %s" % exc, file=sys.stderr)
        print("nothing was written.", file=sys.stderr)
        return 1
    write_results(results, args.output)
    print("wrote %s" % args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
