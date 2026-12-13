"""Core simulation tests: conservation, determinism, policies, honesty."""

import json
import statistics
import unittest

from traffic import (
    METRIC_KEYS,
    POLICIES,
    SCENARIOS,
    JunctionConfig,
    compare_policies,
    jain_fairness,
    make_scenario,
    make_trace,
    recommended_config,
    run_simulation,
    scenario_names,
    simulate,
)


def mean_metric(scenario, policy, key, seeds=range(3), ticks=600):
    return statistics.mean(
        simulate(policy, scenario, seed=s, ticks=ticks)[key] for s in seeds
    )


class ConservationTest(unittest.TestCase):
    def test_conservation_every_scenario_and_policy(self):
        for scenario in SCENARIOS:
            for seed in (0, 1):
                results = compare_policies(scenario, seed=seed, ticks=300)
                for policy, m in results.items():
                    with self.subTest(scenario=scenario, seed=seed, policy=policy):
                        self.assertEqual(
                            m["arrived"],
                            m["completed"] + m["queued"] + m["blocked_waiting"],
                        )
                        self.assertEqual(
                            m["ped_arrived"], m["ped_completed"] + m["ped_queued"]
                        )
                        self.assertEqual(
                            sum(m["per_approach_arrived"].values()), m["arrived"]
                        )
                        self.assertEqual(
                            sum(m["per_approach_completed"].values()), m["completed"]
                        )
                        self.assertGreaterEqual(m["blocked"], m["blocked_waiting"])

    def test_identical_demand_across_policies(self):
        results = compare_policies("rush_hour", seed=7, ticks=300)
        arrived = {m["arrived"] for m in results.values()}
        ped_arrived = {m["ped_arrived"] for m in results.values()}
        self.assertEqual(len(arrived), 1)
        self.assertEqual(len(ped_arrived), 1)

    def test_trace_not_mutated_by_runs(self):
        trace = make_scenario("balanced", seed=3, ticks=200)
        before = (trace.vehicles, trace.peds)
        for policy in POLICIES:
            run_simulation(policy, trace)
        self.assertEqual((trace.vehicles, trace.peds), before)

    def test_metrics_keys_identical_and_json_serialisable(self):
        for scenario in SCENARIOS:
            results = compare_policies(scenario, seed=0, ticks=200)
            for m in results.values():
                self.assertEqual(tuple(m.keys()), METRIC_KEYS)
                json.dumps(m)  # must not raise

    def test_metric_sanity_bounds(self):
        for scenario in SCENARIOS:
            m = simulate("adaptive", scenario, seed=0, ticks=300)
            self.assertGreaterEqual(m["mean_delay"], 0.0)
            self.assertLessEqual(m["p95_delay"], m["max_delay"])
            self.assertLessEqual(m["mean_delay"], m["max_delay"] + 1e-9)
            self.assertAlmostEqual(m["throughput"], m["completed"] / m["ticks"])
            self.assertGreater(m["jain_fairness"], 0.0)
            self.assertLessEqual(m["jain_fairness"], 1.0)
            self.assertGreaterEqual(m["ped_mean_wait"], 0.0)
            self.assertLessEqual(m["ped_mean_wait"], m["ped_max_wait"] + 1e-9)


class DeterminismTest(unittest.TestCase):
    def test_same_seed_same_trace_and_metrics(self):
        a = make_scenario("rush_hour", seed=42, ticks=300)
        b = make_scenario("rush_hour", seed=42, ticks=300)
        self.assertEqual(a, b)
        self.assertEqual(
            run_simulation("adaptive", a), run_simulation("adaptive", b)
        )

    def test_different_seed_different_trace(self):
        a = make_scenario("balanced", seed=1, ticks=300)
        b = make_scenario("balanced", seed=2, ticks=300)
        self.assertNotEqual(a.vehicles, b.vehicles)

    def test_scenario_names(self):
        self.assertEqual(
            scenario_names(),
            ("balanced", "rush_hour", "side_street", "pedestrian_heavy",
             "platoon", "overload", "light"),
        )


class TimingTest(unittest.TestCase):
    """Exact tick arithmetic: no vehicle completes before it arrives."""

    def test_single_vehicle_on_green_has_zero_delay(self):
        trace = make_trace([(10, "N")], ticks=50)
        for policy in ("fifo", "adaptive", "round_robin"):
            m = run_simulation(policy, trace)
            self.assertEqual(m["completed"], 1)
            self.assertEqual(m["mean_delay"], 0.0)  # completes tick 11, free-flow 1

    def test_single_vehicle_on_red_pays_switch_lost_time(self):
        trace = make_trace([(10, "E")], ticks=50)
        # fifo/adaptive switch at tick 10, lost 10-11, green 12, done 13.
        for policy in ("fifo", "adaptive"):
            self.assertEqual(run_simulation(policy, trace)["mean_delay"], 2.0)
        # round_robin waits out the fixed NS split first.
        self.assertGreater(run_simulation("round_robin", trace)["mean_delay"], 2.0)

    def test_size_weighted_discharge(self):
        # A size-3 truck at rate 1/tick needs 3 ticks: delay 2.
        truck = make_trace([(0, "N", 3)], ticks=50)
        self.assertEqual(run_simulation("adaptive", truck)["mean_delay"], 2.0)
        # Three cars queue FIFO behind each other: delays 0, 1, 2.
        cars = make_trace([(0, "N")] * 3, ticks=50)
        m = run_simulation("adaptive", cars)
        self.assertEqual(m["mean_delay"], 1.0)
        self.assertEqual(m["max_delay"], 2.0)
        # A truck delays the car behind it by its full size.
        mixed = make_trace([(0, "N", 3), (0, "N", 1)], ticks=50)
        self.assertEqual(run_simulation("adaptive", mixed)["max_delay"], 3.0)

    def test_delay_never_negative(self):
        for scenario in SCENARIOS:
            for policy in POLICIES:
                m = simulate(policy, scenario, seed=0, ticks=300)
                self.assertGreaterEqual(m["mean_delay"], 0.0)
                self.assertGreaterEqual(m["max_delay"], 0.0)
                self.assertGreaterEqual(m["ped_max_wait"], 0.0)


class SpillbackAndGridlockTest(unittest.TestCase):
    def test_finite_storage_blocks_and_counts(self):
        trace = make_trace([(0, "N")] * 10, ticks=5)
        m = run_simulation("adaptive", trace, JunctionConfig(storage=3))
        self.assertEqual(m["blocked"], 7)          # 3 admitted, 7 upstream
        self.assertGreater(m["blocked_waiting"], 0)
        self.assertGreater(m["spillback_ticks"], 0)
        self.assertEqual(
            m["arrived"], m["completed"] + m["queued"] + m["blocked_waiting"]
        )

    def test_blocked_vehicles_eventually_admitted_not_dropped(self):
        trace = make_trace([(0, "N")] * 10, ticks=50)
        m = run_simulation("adaptive", trace, JunctionConfig(storage=3))
        self.assertEqual(m["blocked"], 7)
        self.assertEqual(m["blocked_waiting"], 0)
        self.assertEqual(m["completed"], 10)

    def test_downstream_blockage_slows_then_stops_discharge(self):
        trace = make_trace([(0, "N")] * 10, ticks=50)
        free = run_simulation("adaptive", trace, JunctionConfig(downstream_blockage=0.0))
        half = run_simulation("adaptive", trace, JunctionConfig(downstream_blockage=0.5))
        gridlocked = run_simulation(
            "adaptive", trace, JunctionConfig(downstream_blockage=1.0)
        )
        self.assertGreater(half["mean_delay"], free["mean_delay"])
        self.assertEqual(gridlocked["completed"], 0)
        self.assertEqual(gridlocked["queued"], 10)

    def test_overload_spills_back_under_every_policy(self):
        results = compare_policies("overload", seed=0, ticks=600)
        for m in results.values():
            self.assertGreater(m["blocked"], 0)
            self.assertGreater(m["blocked_waiting"], 0)
            self.assertLess(m["completed"], m["arrived"])
        # The recommended overload config carries downstream blockage.
        self.assertGreater(recommended_config("overload").downstream_blockage, 0.0)
        self.assertEqual(recommended_config("balanced").downstream_blockage, 0.0)


class PedestrianGuardTest(unittest.TestCase):
    def _steady_traffic_trace(self):
        vehicles = (
            [(t, "N") for t in range(0, 300, 2)]
            + [(t, "S") for t in range(0, 300, 2)]
            + [(t, "E") for t in range(0, 300, 3)]
        )
        return make_trace(vehicles, peds=[0], ticks=300)

    def test_guard_bounds_lone_pedestrian_wait(self):
        trace = self._steady_traffic_trace()
        m = run_simulation("adaptive", trace)
        self.assertEqual(m["ped_completed"], 1)
        self.assertLessEqual(
            m["ped_max_wait"],
            JunctionConfig().ped_max_wait + JunctionConfig().switch_lost_ticks,
        )

    def test_ablation_without_guard_starves_lone_pedestrian(self):
        trace = self._steady_traffic_trace()
        guarded = run_simulation("adaptive", trace)
        ablated = run_simulation("adaptive_no_ped_guard", trace)
        # The ablation never serves the lone pedestrian in 300 ticks...
        self.assertEqual(ablated["ped_completed"], 0)
        self.assertEqual(ablated["ped_queued"], 1)
        # ...and that is exactly why its vehicle delay is lower.
        self.assertLess(ablated["mean_delay"], guarded["mean_delay"])

    def test_guard_cost_is_visible_in_sparse_pedestrian_scenario(self):
        # Balanced: removing the guard cuts vehicle delay but ped max
        # wait explodes.  Both directions are the honest tradeoff.
        self.assertLess(
            mean_metric("balanced", "adaptive_no_ped_guard", "mean_delay"),
            mean_metric("balanced", "adaptive", "mean_delay"),
        )
        self.assertGreater(
            mean_metric("balanced", "adaptive_no_ped_guard", "ped_max_wait"),
            mean_metric("balanced", "adaptive", "ped_max_wait") + 30,
        )

    def test_pedestrian_heavy_adaptive_protects_pedestrians(self):
        self.assertLess(
            mean_metric("pedestrian_heavy", "adaptive", "ped_max_wait"),
            mean_metric("pedestrian_heavy", "round_robin", "ped_max_wait"),
        )
        self.assertLess(
            mean_metric("pedestrian_heavy", "adaptive", "ped_mean_wait"),
            mean_metric("pedestrian_heavy", "fifo", "ped_mean_wait"),
        )


class EmergencyPreemptionTest(unittest.TestCase):
    def _trace(self):
        vehicles = [(0, "N")] * 20 + [(0, "S")] * 20 + [(2, "E", 1, True)]
        return make_trace(vehicles, ticks=200)

    def test_preemption_cuts_emergency_delay(self):
        trace = self._trace()
        adaptive = run_simulation("adaptive", trace)
        fifo = run_simulation("fifo", trace)
        self.assertEqual(adaptive["emergency_preemptions"], 1)
        self.assertLess(adaptive["emergency_delay"], fifo["emergency_delay"])
        self.assertEqual(adaptive["emergency_completed"], 1)

    def test_preemption_costs_everyone_else_honest_loss(self):
        # The forced switch (and switch back) delays 40 queued vehicles
        # to save one emergency vehicle: adaptive mean delay is *worse*
        # than fifo here.  Published, not hidden.
        trace = self._trace()
        self.assertGreater(
            run_simulation("adaptive", trace)["mean_delay"],
            run_simulation("fifo", trace)["mean_delay"],
        )


class GreenWaveTest(unittest.TestCase):
    def _corridor_trace(self):
        vehicles = []
        for start in range(30, 600, 60):
            vehicles += [(start + i, "N") for i in range(16)]
        vehicles += [(t, "E") for t in range(0, 600, 3)]
        vehicles += [(t, "W") for t in range(1, 600, 3)]
        return make_trace(
            vehicles, ticks=600, platoon_period=60, platoon_offset=30,
            platoon_duration=16,
        )

    def test_green_wave_helps_platoon_approach(self):
        trace = self._corridor_trace()
        wave = run_simulation("adaptive", trace)
        no_wave = run_simulation(
            "adaptive", trace, JunctionConfig(green_wave_enabled=False)
        )
        self.assertLess(
            wave["per_approach_mean_delay"]["N"],
            no_wave["per_approach_mean_delay"]["N"],
        )
        self.assertLess(wave["mean_delay"], no_wave["mean_delay"])

    def test_green_wave_costs_side_street(self):
        trace = self._corridor_trace()
        wave = run_simulation("adaptive", trace)
        no_wave = run_simulation(
            "adaptive", trace, JunctionConfig(green_wave_enabled=False)
        )
        self.assertGreater(
            wave["per_approach_mean_delay"]["E"],
            no_wave["per_approach_mean_delay"]["E"],
        )

    def test_platoon_scenario_adaptive_beats_baselines(self):
        self.assertLess(
            mean_metric("platoon", "adaptive", "mean_delay"),
            mean_metric("platoon", "fifo", "mean_delay"),
        )
        self.assertLess(
            mean_metric("platoon", "adaptive", "mean_delay"),
            mean_metric("platoon", "round_robin", "mean_delay"),
        )
        n_delay = lambda policy: statistics.mean(
            simulate(policy, "platoon", seed=s)["per_approach_mean_delay"]["N"]
            for s in range(3)
        )
        self.assertLess(n_delay("adaptive"), n_delay("fifo"))


class PolicySanityTest(unittest.TestCase):
    def test_adaptive_beats_fixed_time_where_demand_is_uneven(self):
        for scenario in ("balanced", "rush_hour", "side_street", "light"):
            with self.subTest(scenario=scenario):
                self.assertLess(
                    mean_metric(scenario, "adaptive", "mean_delay"),
                    mean_metric(scenario, "round_robin", "mean_delay"),
                )

    def test_adaptive_beats_fifo_in_rush_and_side_street(self):
        for scenario in ("rush_hour", "side_street"):
            with self.subTest(scenario=scenario):
                self.assertLess(
                    mean_metric(scenario, "adaptive", "mean_delay"),
                    mean_metric(scenario, "fifo", "mean_delay"),
                )

    def test_fixed_time_wastes_green_in_light_traffic(self):
        self.assertGreater(
            mean_metric("light", "round_robin", "wasted_green_ticks"),
            mean_metric("light", "adaptive", "wasted_green_ticks") + 50,
        )
        self.assertGreater(
            mean_metric("light", "round_robin", "mean_delay"),
            mean_metric("light", "adaptive", "mean_delay"),
        )

    def test_adaptive_honest_loss_pedestrian_heavy_vehicle_delay(self):
        # Serving pedestrians properly costs vehicle capacity:
        # round_robin (which starves pedestrians) has lower vehicle
        # delay and higher vehicle completion here.
        self.assertGreater(
            mean_metric("pedestrian_heavy", "adaptive", "mean_delay"),
            mean_metric("pedestrian_heavy", "round_robin", "mean_delay"),
        )
        self.assertLess(
            mean_metric("pedestrian_heavy", "adaptive", "completed"),
            mean_metric("pedestrian_heavy", "round_robin", "completed"),
        )

    def test_fifo_pedestrian_starvation_under_overload(self):
        self.assertGreater(
            mean_metric("overload", "fifo", "ped_max_wait"),
            mean_metric("overload", "adaptive", "ped_max_wait"),
        )

    def test_round_robin_switches_on_fixed_cycle(self):
        m = simulate("round_robin", "light", seed=0, ticks=600)
        # Cycle 15+15+8 green + 3*2 lost = 44 ticks -> ~40 switches.
        self.assertGreaterEqual(m["phase_switches"], 35)
        self.assertLessEqual(m["phase_switches"], 45)
        self.assertLessEqual(m["lost_ticks"], 2 * m["phase_switches"])
        self.assertGreaterEqual(m["lost_ticks"], 2 * m["phase_switches"] - 2)

    def test_jain_fairness_definition(self):
        equal = {a: 10.0 for a in "NESW"}
        self.assertAlmostEqual(jain_fairness(equal), 1.0)
        skewed = {"N": 0.0, "E": 99.0, "S": 99.0, "W": 99.0}
        self.assertLess(jain_fairness(skewed), 0.6)
        # Approaches with no completions are excluded.
        self.assertEqual(
            jain_fairness({"N": 5.0, "E": 0.0}, {"N": 3, "E": 0}), 1.0
        )


class ValidationTest(unittest.TestCase):
    def test_unknown_policy_and_scenario_raise(self):
        with self.assertRaises(ValueError):
            simulate("teleport", "balanced")
        with self.assertRaises(ValueError):
            make_scenario("gridlock_forever")
        with self.assertRaises(ValueError):
            recommended_config("nope")

    def test_invalid_trace_raises(self):
        with self.assertRaises(ValueError):
            make_trace([(0, "NE")], ticks=10)
        with self.assertRaises(ValueError):
            make_trace([(10, "N")], ticks=10)
        with self.assertRaises(ValueError):
            make_trace([(0, "N", 0)], ticks=10)
        with self.assertRaises(ValueError):
            make_trace([], peds=[-1], ticks=10)
        with self.assertRaises(ValueError):
            make_trace([], ticks=10, platoon_period=60)  # offset missing

    def test_invalid_config_raises(self):
        with self.assertRaises(ValueError):
            JunctionConfig(downstream_blockage=1.5)
        with self.assertRaises(ValueError):
            JunctionConfig(storage=0)
        with self.assertRaises(ValueError):
            JunctionConfig(min_green=10, max_green=5)
        with self.assertRaises(ValueError):
            JunctionConfig(green_wave_period=60, green_wave_offset=60)


if __name__ == "__main__":
    unittest.main()
