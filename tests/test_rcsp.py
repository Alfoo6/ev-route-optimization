"""RCSP sintètic: solucions manuals, conservadorisme i adaptadors sense xarxa."""

from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
from io import StringIO
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ev_route.rcsp import Arc, ChargingOption, Config, Node, replay, solve
from ev_route.rcsp_example import synthetic_example
from ev_route.rcsp_io import charging_options, load_experiment

spec = importlib.util.spec_from_file_location("optimize_rcsp", ROOT / "scripts/08_optimize_rcsp.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def raw_connection(**changes):
    row = {"connection_id": "001", "connector_type_id": "33", "is_dc": True,
           "is_public_operational_candidate": True, "power_kw": 120, "quantity": 8,
           "price_eur_per_kwh_dc": 0.6, "price_usable": True, "price_applicable_dc": True, "is_free": False}
    row.update(changes)
    return row


def raw_node(*connections):
    return {"node_id": "F", "kind": "charger", "name": "Ràpid", "poi_id": "01",
            "compatible_connections": list(connections)}


class SolverTests(unittest.TestCase):
    def test_manual_time_minimum_and_partial_charge(self):
        nodes, arcs, config = synthetic_example(0)
        result = solve(nodes, arcs, "O", "D", config)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["route"], ["O", "F", "D"])
        self.assertEqual(result["visits"][1]["arrival_energy_kwh"], 4)
        self.assertEqual(result["visits"][1]["departure_energy_kwh"], 8)
        self.assertEqual(result["stops"][0]["charged_kwh"], 4)
        self.assertEqual(result["driving_minutes"], 50)
        self.assertEqual(result["charging_minutes"], 2)
        self.assertEqual(result["fixed_stop_minutes"], 5)
        self.assertAlmostEqual(result["cost_eur"], 2.4)
        self.assertEqual(result["total_minutes"], 57)
        self.assertEqual(result["objective_min"], 57)
        self.assertEqual(result["final_energy_kwh"], 2)
        self.assertEqual(result["validation"]["energy_balance_error_kwh"], 0)

    def test_manual_balanced_objective_prefers_cheap_over_fast(self):
        nodes, arcs, config = synthetic_example(10)
        result = solve(nodes, arcs, "O", "D", config)
        self.assertEqual(result["route"], ["O", "C", "D"])
        self.assertEqual(result["charging_minutes"], 8)
        self.assertEqual(result["total_minutes"], 63)
        self.assertAlmostEqual(result["cost_eur"], 0.4)
        self.assertEqual(result["objective_min"], 67)
        self.assertEqual(result["planned_objective_min"], 67)

    def test_infeasible_without_charging_and_with_insufficient_initial_energy(self):
        nodes, arcs, config = synthetic_example()
        no_charging = [replace(n, options=()) for n in nodes]
        for selected, cfg in ((no_charging, config), (nodes, replace(config, initial_kwh=5))):
            result = solve(selected, arcs, "O", "D", cfg)
            self.assertFalse(result["feasible"])
            self.assertIn("message", result["diagnosis"])
            self.assertNotIn("D", result["diagnosis"]["nodes_reached"])

    def test_upward_consumption_rounding_cannot_create_impossible_route(self):
        nodes = [Node("O", "O"), Node("D", "D")]
        result = solve(nodes, [Arc("O", "D", 5, 1, 1.001)], "O", "D", Config(2, 2, 1))
        self.assertFalse(result["feasible"])
        result = solve(nodes, [Arc("O", "D", 5, 1, 1)], "O", "D", Config(2, 2, 1))
        self.assertTrue(result["feasible"])
        self.assertEqual(result["final_energy_kwh"], 1)

    def test_initial_energy_rounds_down_and_reserve_need_not_be_grid_multiple(self):
        nodes = [Node("O", "O"), Node("D", "D")]
        result = solve(nodes, [Arc("O", "D", 5, 1, 1)], "O", "D", Config(2.5, 2.4, 1.5))
        self.assertFalse(result["feasible"])
        result = solve(nodes, [Arc("O", "D", 5, 1, 1)], "O", "D", Config(2.5, 2.5, 1.5))
        self.assertTrue(result["feasible"])
        self.assertEqual(result["final_energy_kwh"], 1.5)

    def test_exact_replay_charges_to_setpoint_without_overfill_or_lost_surplus(self):
        nodes = [Node("O", "O"), Node("F", "F", (ChargingOption("fast", 60, 0.5),)), Node("D", "D")]
        arcs = [Arc("O", "F", 16, 5, 3.2), Arc("F", "D", 39, 5, 7.8)]
        result = solve(nodes, arcs, "O", "D", Config(10.9, 10.9, 2))
        self.assertTrue(result["feasible"])
        self.assertEqual(result["stops"][0]["planned_charge_kwh"], 4)
        self.assertAlmostEqual(result["charged_kwh"], 2.3)
        self.assertAlmostEqual(result["final_energy_kwh"], 2.2)
        self.assertLessEqual(result["validation"]["maximum_energy_kwh"], 10.9)
        self.assertGreaterEqual(result["validation"]["minimum_energy_kwh"], 2)
        self.assertLess(result["objective_min"], result["planned_objective_min"])

    def test_fixed_overhead_once_for_four_increments_and_configurable_charge_steps(self):
        for increment in (1, 2):
            nodes, arcs, config = synthetic_example(charge_step_kwh=increment)
            result = solve(nodes, arcs, "O", "D", config)
            self.assertEqual(result["fixed_stop_minutes"], 5)
            self.assertEqual(sum(a.get("starts_session", False) for a in result["actions"]), 1)
            self.assertEqual(result["charged_kwh"], 4)

    def test_vehicle_power_limit_and_multiple_station_options(self):
        nodes, arcs, config = synthetic_example()
        nodes = [n for n in nodes if n.node_id in {"O", "F", "D"}]
        arcs = [a for a in arcs if a.source in {"O", "F", "D"} and a.target in {"O", "F", "D"}]
        limited = solve(nodes, arcs, "O", "D", replace(config, vehicle_max_dc_kw=30))
        self.assertEqual(limited["charging_minutes"], 8)
        self.assertEqual(limited["stops"][0]["effective_power_kw"], 30)
        nodes[1] = replace(nodes[1], options=nodes[1].options + (ChargingOption("slow_cheap", 30, 0.1),))
        fast = solve(nodes, arcs, "O", "D", config)
        cheap = solve(nodes, arcs, "O", "D", replace(config, lambda_min_eur=10))
        self.assertEqual(fast["stops"][0]["option_id"], "F:fast")
        self.assertEqual(cheap["stops"][0]["option_id"], "slow_cheap")
        self.assertEqual(cheap["fixed_stop_minutes"], 5)

    def test_two_distinct_visits_pay_two_fixed_overheads(self):
        nodes = [Node("O", "O"), Node("A", "A", (ChargingOption("a", 60, 0.1),)),
                 Node("B", "B", (ChargingOption("b", 60, 0.1),)), Node("D", "D")]
        arcs = [Arc("O", "A", 3, 1, 3), Arc("A", "B", 3, 1, 3), Arc("B", "D", 3, 1, 3)]
        result = solve(nodes, arcs, "O", "D", Config(5, 5, 1))
        self.assertEqual(len(result["stops"]), 2)
        self.assertEqual(result["fixed_stop_minutes"], 10)

    def test_zero_weight_cycles_and_free_charging_remain_finite(self):
        nodes = [Node("O", "O"), Node("F", "F", (ChargingOption("free", 60, 0),)), Node("D", "D")]
        arcs = [Arc("O", "F", 0, 0, 0), Arc("F", "O", 0, 0, 0), Arc("F", "D", 7, 1, 7)]
        result = solve(nodes, arcs, "O", "D", Config(10, 4, 2, stop_minutes=0))
        self.assertTrue(result["feasible"])
        self.assertEqual(result["cost_eur"], 0)
        self.assertLessEqual(result["states_explored"], result["state_space_bound"])
        self.assertEqual(result["route"], ["O", "F", "D"])

    def test_returning_to_same_station_starts_a_new_paid_visit(self):
        nodes = [Node("O", "O"), Node("A", "A", (ChargingOption("a", 60, 1),)),
                 Node("B", "B", (ChargingOption("b", 60, 0),)), Node("D", "D")]
        arcs = [Arc("O", "A", 1, 1, 1), Arc("A", "B", 3, 1, 3),
                Arc("B", "A", 2, 1, 2), Arc("A", "D", 8, 1, 8)]
        result = solve(nodes, arcs, "O", "D", Config(10, 4, 2, lambda_min_eur=100))
        self.assertEqual(result["route"], ["O", "A", "B", "A", "D"])
        self.assertEqual([s["node_id"] for s in result["stops"]], ["A", "B", "A"])
        self.assertEqual(result["fixed_stop_minutes"], 15)
        self.assertEqual(result["objective_min"], 431)

    def test_origin_equals_destination_needs_no_stop(self):
        result = solve([Node("O", "O")], [], "O", "O", Config(10, 8, 2))
        self.assertEqual(result["total_minutes"], 0)
        self.assertEqual(result["final_energy_kwh"], 8)
        self.assertEqual(result["stops"], [])

    def test_invalid_parameters_resources_and_duplicate_arcs_are_rejected(self):
        nodes, arcs, config = synthetic_example()
        for cfg in (replace(config, lambda_min_eur=-1), replace(config, energy_step_kwh=0),
                    replace(config, initial_kwh=11), replace(config, reserve_kwh=11),
                    replace(config, vehicle_max_dc_kw=0), replace(config, capacity_kwh=float("nan")),
                    replace(config, charge_step_kwh=1.5), replace(config, energy_step_kwh=20)):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                solve(nodes, arcs, "O", "D", cfg)
        with self.assertRaises(ValueError):
            solve(nodes, arcs + [arcs[0]], "O", "D", config)
        with self.assertRaises(ValueError):
            solve(nodes, [replace(arcs[0], duration_min=-1)], "O", "D", config)

    def test_replay_rejects_tampered_solution_consumption(self):
        nodes, arcs, config = synthetic_example()
        result = solve(nodes, arcs, "O", "D", config)
        actions = [dict(a) for a in result["actions"]]
        actions[-1]["energy_kwh"] += 1
        with self.assertRaisesRegex(RuntimeError, "reserva"):
            replay(nodes, actions, "O", "D", config)


class AdapterAndCliTests(unittest.TestCase):
    def test_unknown_ambiguous_prices_excluded_or_explicitly_simulated(self):
        for changes in ({"price_eur_per_kwh_dc": None, "price_usable": None},
                        {"price_eur_per_kwh_dc": 0.4, "price_usable": False},
                        {"price_applicable_dc": False}, {"price_eur_per_kwh_dc": -0.5}):
            raw = raw_node(raw_connection(**changes))
            known, excluded = charging_options(raw)
            self.assertEqual(known, ())
            self.assertEqual(excluded[0]["reason"], "unknown_or_unusable_price")
            simulated, _ = charging_options(raw, price_mode="simulated", simulated_price=0.7)
            self.assertEqual(simulated[0].price_eur_kwh, 0.7)
            self.assertIn("simulated", simulated[0].price_source)

    def test_unknown_price_mode_changes_available_solution(self):
        nodes, arcs, config = synthetic_example(10)
        raw = raw_node(raw_connection(power_kw=30, price_eur_per_kwh_dc=None, price_usable=None))
        known, _ = charging_options(raw)
        simulated, _ = charging_options(raw, price_mode="simulated", simulated_price=0.1)
        base = [replace(n, options=known) if n.node_id == "C" else n for n in nodes]
        enabled = [replace(n, options=simulated) if n.node_id == "C" else n for n in nodes]
        self.assertEqual(solve(base, arcs, "O", "D", config)["route"], ["O", "F", "D"])
        result = solve(enabled, arcs, "O", "D", config)
        self.assertEqual(result["route"], ["O", "C", "D"])
        self.assertIn("simulated", result["stops"][0]["price_source"])

    def test_compatibility_and_power_not_quantity_and_explicit_free(self):
        compatible, _ = charging_options(raw_node(raw_connection(quantity=100)))
        self.assertEqual(compatible[0].power_kw, 120)
        for changes in ({"connector_type_id": "25"}, {"is_dc": False}, {"is_public_operational_candidate": None}, {"power_kw": 0}):
            options, excluded = charging_options(raw_node(raw_connection(**changes)), price_mode="simulated")
            self.assertFalse(options)
            self.assertTrue(excluded)
        free, _ = charging_options(raw_node(raw_connection(price_eur_per_kwh_dc=None, is_free=True)))
        self.assertEqual(free[0].price_eur_kwh, 0)
        self.assertEqual(free[0].price_source, "explicit_free")

    def test_local_graph_adapter_checks_consistency_and_preserves_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vehicle = root / "vehicles.csv"
            pd.DataFrame([{"model_year": 2026, "make": "Test", "model": "BEV", "propulsion_type": "BEV",
                "highway_consumption_kwh_100km": 20, "combined_consumption_kwh_100km": 20,
                "electric_range_km": 50, "source_url": "https://example.test/vehicle"}]).to_csv(vehicle, index=False)
            content = {"nodes.json": [raw_node(raw_connection()), {"node_id": "D", "name": "D", "kind": "destination"}],
                "arcs.json": [{"source": "F", "target": "D", "distance_km": 30, "duration_min": 20,
                               "energy_kwh": 6, "reachable": True},
                              {"source": "D", "target": "F", "distance_km": None, "duration_min": None, "reachable": False}],
                "summary.json": {"nodes": 2, "potential_arcs": 2, "vehicle": {"model_year": 2026,
                    "make": "Test", "model": "BEV", "consumption_column": "highway_consumption_kwh_100km",
                    "consumption_kwh_100km": 20}, "usable_battery_kwh": 10,
                    "battery_source": "estimated", "reserve_kwh": 2}}
            for name, value in content.items():
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            original = {name: (root / name).read_bytes() for name in content}
            nodes, arcs, metadata = load_experiment(root, vehicle)
            self.assertEqual(len(nodes), 2)
            self.assertEqual(len(arcs), 1)
            self.assertEqual(arcs[0].energy_kwh, 6)
            self.assertEqual(metadata["inaccessible_arcs_excluded"], 1)
            self.assertEqual(original, {name: (root / name).read_bytes() for name in content})
            content["arcs.json"][0]["energy_kwh"] = 1
            (root / "arcs.json").write_text(json.dumps(content["arcs.json"]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                load_experiment(root, vehicle)

    def test_cli_writes_both_synthetic_experiments_without_network(self):
        with tempfile.TemporaryDirectory() as directory, patch("urllib.request.urlopen") as network, redirect_stdout(StringIO()):
            self.assertEqual(cli.main(["--case", "synthetic", "--output-dir", directory]), 0)
            network.assert_not_called()
            for weight, route in ((0, ["O", "F", "D"]), (10, ["O", "C", "D"])):
                result = json.loads((Path(directory) / "synthetic" / f"lambda_{weight}.json").read_text(encoding="utf-8"))
                self.assertEqual(result["route"], route)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(cli.main(["--case", "synthetic", "--lambdas", "-1"]), 1)


if __name__ == "__main__":
    unittest.main()
