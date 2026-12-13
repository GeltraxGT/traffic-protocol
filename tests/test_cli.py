"""Slice B CLI/bench tests.

These must pass whether or not traffic.core (Slice A) has landed:
- core absent  -> demo/sim/bench refuse with exit 2, write nothing
- core present -> small demo/sim succeed; bench writes to a temp path
Help and usage-error behaviour is asserted either way.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO_ROOT, "bin", "traffic")
BENCH = os.path.join(REPO_ROOT, "bench", "run_bench.py")

CORE_PRESENT = importlib.util.find_spec("traffic.core") is not None


def run_cli(*args):
    return subprocess.run(
        [sys.executable, CLI] + list(args),
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=120,
    )


def run_bench_script(*args):
    return subprocess.run(
        [sys.executable, BENCH] + list(args),
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=300,
    )


class HelpAndUsageTest(unittest.TestCase):
    def test_help_exit_0(self):
        for args in ((), ("help",), ("-h",), ("--help",)):
            result = run_cli(*args)
            self.assertEqual(result.returncode, 0, args)
            self.assertIn("demo", result.stdout)
            self.assertIn("bench", result.stdout)
            self.assertIn("sim", result.stdout)

    def test_unknown_command_exit_1(self):
        result = run_cli("frobnicate")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown command", result.stderr)

    def test_unknown_scenario_exit_1(self):
        result = run_cli("sim", "--scenario", "moon")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown scenario", result.stderr)

    def test_unknown_policy_exit_1(self):
        result = run_cli("sim", "--policy", "chaos")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown policy", result.stderr)

    def test_bad_ticks_exit_1(self):
        result = run_cli("demo", "--ticks", "soon")
        self.assertEqual(result.returncode, 1)

    def test_bench_help_exit_0(self):
        result = run_cli("bench", "--help")
        self.assertEqual(result.returncode, 0)

    def test_bench_script_help_exit_0(self):
        result = run_bench_script("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Refuses", result.stdout)

    def test_bench_unknown_scenario_exit_1(self):
        result = run_bench_script("--scenarios", "moon")
        self.assertEqual(result.returncode, 1)

    def test_cli_is_executable_file(self):
        self.assertTrue(os.path.isfile(CLI))
        self.assertTrue(os.access(CLI, os.X_OK),
                        "bin/traffic must be executable (mode 100755)")


@unittest.skipIf(CORE_PRESENT, "core present: refusal paths not applicable")
class RefusalWithoutCoreTest(unittest.TestCase):
    def test_demo_refuses_exit_2(self):
        result = run_cli("demo")
        self.assertEqual(result.returncode, 2)
        self.assertIn("traffic.core is not present", result.stderr)
        self.assertIn("nothing was written", result.stderr)

    def test_sim_refuses_exit_2(self):
        result = run_cli("sim", "--scenario", "rush_hour",
                         "--policy", "adaptive", "--seed", "3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("traffic.core is not present", result.stderr)
        # No fabricated metrics on stdout.
        self.assertNotIn("mean_delay", result.stdout)

    def test_bench_refuses_exit_2_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, "results.json")
            result = run_cli("bench", "--output", output)
            self.assertEqual(result.returncode, 2)
            self.assertIn("traffic.core is not present", result.stderr)
            self.assertFalse(os.path.exists(output))

    def test_bench_script_refuses_exit_2_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, "results.json")
            result = run_bench_script("--output", output)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(os.path.exists(output))

    def test_refusal_does_not_clobber_existing_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, "results.json")
            with open(output, "w", encoding="utf-8") as handle:
                handle.write('{"sentinel": true}\n')
            result = run_bench_script("--output", output)
            self.assertEqual(result.returncode, 2)
            with open(output, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"sentinel": True})


@unittest.skipUnless(CORE_PRESENT, "core absent: success paths not applicable")
class WithCoreTest(unittest.TestCase):
    def test_demo_small_succeeds(self):
        result = run_cli("demo", "--ticks", "200", "--seed", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        for policy in ("fifo", "round_robin", "adaptive"):
            self.assertIn(policy, result.stdout)

    def test_sim_json_succeeds(self):
        result = run_cli("sim", "--scenario", "balanced",
                         "--policy", "adaptive", "--seed", "1",
                         "--ticks", "200")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["scenario"], "balanced")
        self.assertIn("metrics", payload)

    def test_bench_tiny_writes_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = os.path.join(tmp, "results.json")
            result = run_bench_script(
                "--ticks", "200", "--seeds", "1,2",
                "--scenarios", "balanced,light",
                "--output", output,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(output, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(data["seeds"], [1, 2])
            for scenario in ("balanced", "light"):
                for policy in ("fifo", "round_robin", "adaptive"):
                    block = data["scenarios"][scenario]["policies"][policy]
                    self.assertEqual(len(block["runs"]), 2)
                    self.assertIn("mean_delay", block["mean"])


if __name__ == "__main__":
    unittest.main()
