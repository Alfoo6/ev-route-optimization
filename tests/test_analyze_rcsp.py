"""Validació del script d'experiments; sense dades reals ni xarxa."""

from dataclasses import asdict
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ev_route.rcsp import Arc, ChargingOption, Config, Node, solve

spec = importlib.util.spec_from_file_location("analyze_rcsp", ROOT / "scripts/09_analyze_rcsp.py")
analysis = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analysis)


def example():
    nodes = [Node("origin", "O"), Node("fast", "F", (ChargingOption("f", 120, 0.6),)),
             Node("cheap", "C", (ChargingOption("c", 30, 0.1),)), Node("destination", "D")]
    arcs = [Arc("origin", station, 30, 20, 6) for station in ("fast", "cheap")]
    arcs += [Arc(station, "destination", 30, 30, 6) for station in ("fast", "cheap")]
    return nodes, arcs, Config(10, 10, 2)


class SensitivityTests(unittest.TestCase):
    def test_grid_only_varies_lambda_and_energy_quanta_and_is_deterministic(self):
        nodes, arcs, config = example()
        original_nodes, original_arcs, original_config = list(nodes), list(arcs), asdict(config)
        with patch("urllib.request.urlopen") as network:
            runs, rows, changes = analysis.run_grid(nodes, arcs, config, lambdas=(0, 10), steps=(1, 0.5, 2), repeats=2)
        network.assert_not_called()
        self.assertEqual(len(runs), 6)
        self.assertEqual(nodes, original_nodes)
        self.assertEqual(arcs, original_arcs)
        self.assertEqual(asdict(config), original_config)
        for result in runs:
            for key, value in original_config.items():
                if key not in {"lambda_min_eur", "energy_step_kwh", "charge_step_kwh"}:
                    self.assertEqual(result["config"][key], value)
            self.assertEqual(result["config"]["energy_step_kwh"], result["config"]["charge_step_kwh"])
            self.assertTrue(result["independent_validation"]["independent_validation_passed"])
            self.assertEqual(len(result["timing_samples_seconds"]), 2)
        self.assertEqual(len(changes), 3)
        self.assertEqual([row["route"][1] for row in rows], ["fast", "cheap"] * 3)
        self.assertAlmostEqual(rows[1]["objective_min"], 67)

    def test_independent_validation_rejects_wrong_tariff_charge_and_totals(self):
        nodes, arcs, config = example()
        for field in ("price_eur_kwh", "charged_kwh", "fixed_minutes"):
            result = solve(nodes, arcs, "origin", "destination", config)
            result["stops"][0][field] += 1
            with self.subTest(field=field), self.assertRaises(ValueError):
                analysis.validate_result(result, nodes, arcs)
        result = solve(nodes, arcs, "origin", "destination", config)
        result["total_minutes"] += 1
        with self.assertRaises(ValueError):
            analysis.validate_result(result, nodes, arcs)

    def test_bad_grid_and_infeasible_case_are_reported(self):
        nodes, arcs, config = example()
        for kwargs in ({"repeats": 0}, {"steps": (1, 1)}, {"lambdas": (0, 0)}):
            with self.assertRaises(ValueError):
                analysis.run_grid(nodes, arcs, config, **kwargs)
        _, rows, changes = analysis.run_grid([Node("origin", "O"), Node("destination", "D")],
            [], config, lambdas=(0,), steps=(1,), repeats=1)
        self.assertFalse(rows[0]["feasible"])
        self.assertIn("diagnosis", rows[0])
        self.assertEqual(changes, [])


if __name__ == "__main__":
    unittest.main()
