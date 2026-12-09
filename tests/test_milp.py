"""MILP exacte: òptims manuals, energia contínua, subcicles i CLI sense xarxa."""

from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
from io import StringIO
import importlib.util
import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from ev_route.milp import _select_option, solve_milp
from ev_route.rcsp import Arc, ChargingOption, Config, Node, solve as solve_rcsp
from ev_route.rcsp_example import synthetic_example

spec = importlib.util.spec_from_file_location("solve_milp_cli", ROOT / "scripts/10_solve_milp.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def run_cli(argv):
    """Invoca main() de la CLI, amb o sense paràmetre argv."""
    if inspect.signature(cli.main).parameters:
        return cli.main(argv)
    with patch.object(sys, "argv", ["10_solve_milp.py", *argv]):
        return cli.main()


def chain(initial, first, second, options=(ChargingOption("a", 60, 0.1),), stop_minutes=5):
    """Graf O -> A -> D sense arc directe, amb capacitat 20 i reserva 2."""
    nodes = [Node("O", "O"), Node("A", "A", tuple(options)), Node("D", "D")]
    arcs = [Arc("O", "A", 5, 10, first), Arc("A", "D", 5, 10, second)]
    return nodes, arcs, Config(20, initial, 2, stop_minutes=stop_minutes)


class MilpTests(unittest.TestCase):
    def check_synthetic(self, weight, route, total, cost, objective):
        nodes, arcs, config = synthetic_example(weight)
        result = solve_milp(nodes, arcs, "O", "D", config)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["route"], route)
        self.assertAlmostEqual(result["total_minutes"], total, places=6, msg="Temps total incorrecte.")
        self.assertAlmostEqual(result["cost_eur"], cost, places=6, msg="Cost incorrecte.")
        self.assertAlmostEqual(result["objective_min"], objective, places=6, msg="Objectiu incorrecte.")
        self.assertIsInstance(result["mip_node_count"], int)
        self.assertGreaterEqual(result["mip_node_count"], 0)
        self.assertAlmostEqual(result["charged_kwh"], 4.0, places=6)
        self.assertAlmostEqual(result["final_energy_kwh"], 2.0, places=6)
        self.assertTrue(result["validation"]["passed"])
        return result

    def test_synthetic_example_matches_manual_optima(self):
        """Els òptims manuals de l'exemple sintètic coincideixen amb els de RCSP."""
        self.check_synthetic(0, ["O", "F", "D"], 57.0, 2.40, 57.0)
        self.check_synthetic(10, ["O", "C", "D"], 63.0, 0.40, 67.0)

    def test_continuous_milp_avoids_discretization_false_negative(self):
        """Un consum de 64.08 kWh és factible en continu però no amb pas d'1 kWh."""
        nodes = [Node("O", "O"), Node("D", "D")]
        arcs = [Arc("O", "D", 300, 200, 64.08)]
        config = Config(70.839, 70.839, 6.0, energy_step_kwh=1.0)
        self.assertFalse(solve_rcsp(nodes, arcs, "O", "D", config)["feasible"],
                         "RCSP hauria de rebutjar l'arc per l'arrodoniment conservador.")
        result = solve_milp(nodes, arcs, "O", "D", config)
        self.assertTrue(result["feasible"], "El MILP continu hauria de trobar la ruta.")
        self.assertEqual(result["route"], ["O", "D"])
        self.assertAlmostEqual(result["final_energy_kwh"], 70.839 - 64.08, places=6)
        self.assertAlmostEqual(result["validation"]["energy_balance_error_kwh"], 0.0, places=6)

    def test_fixed_stop_cost_and_station_activation_constraints(self):
        """Una càrrega mínima paga el temps fix una vegada; passar sense carregar no el paga."""
        nodes, arcs, config = chain(initial=10, first=5, second=3.25)
        result = solve_milp(nodes, arcs, "O", "D", config)
        self.assertTrue(result["feasible"])
        self.assertEqual(len(result["stops"]), 1, "Cal exactament una parada a A.")
        self.assertAlmostEqual(result["charged_kwh"], 0.25, places=5)
        self.assertAlmostEqual(result["fixed_stop_minutes"], config.stop_minutes, places=6)
        self.assertAlmostEqual(result["stops"][0]["fixed_minutes"], config.stop_minutes, places=6)
        nodes, arcs, config = chain(initial=15, first=5, second=3)
        result = solve_milp(nodes, arcs, "O", "D", config)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["route"], ["O", "A", "D"], "La ruta ha de passar per A.")
        self.assertEqual(result["stops"], [])
        self.assertEqual(result["fixed_stop_minutes"], 0)
        self.assertEqual(result["charged_kwh"], 0)

    def test_subtour_elimination_mtz_prevents_disconnected_cycles(self):
        """El cicle X <-> Y de durada zero no pot formar part de la solució."""
        options = (ChargingOption("o", 60, 0.1),)
        nodes = [Node("O", "O"), Node("A", "A", options), Node("D", "D"),
                 Node("X", "X", options), Node("Y", "Y", options)]
        arcs = [Arc("O", "A", 5, 10, 3), Arc("A", "D", 5, 10, 3),
                Arc("X", "Y", 0, 0, 0), Arc("Y", "X", 0, 0, 0)]
        result = solve_milp(nodes, arcs, "O", "D", Config(20, 10, 2))
        self.assertTrue(result["feasible"])
        self.assertEqual(result["route"], ["O", "A", "D"])
        self.assertFalse({"X", "Y"} & {v["node_id"] for v in result["visits"]})
        self.assertEqual(result["stops"], [])

    def test_multiple_connector_options_deterministic_selection(self):
        """Amb lambda=0 s'escull el connector ràpid i amb lambda=20 el barat."""
        options = (ChargingOption("slow_cheap", 30, 0.1), ChargingOption("fast_pricey", 120, 0.6))
        nodes, arcs, config = chain(initial=8, first=4, second=6, options=options)
        for weight, expected in ((0, "fast_pricey"), (20, "slow_cheap")):
            with self.subTest(weight=weight):
                result = solve_milp(nodes, arcs, "O", "D", replace(config, lambda_min_eur=weight))
                self.assertEqual(result["selected_station_options"]["A"]["option_id"], expected)
                self.assertEqual(result["stops"][0]["option_id"], expected)
        tied = (ChargingOption("b", 60, 0.2), ChargingOption("a", 60, 0.2))
        for ordering in (tied, tied[::-1]):
            self.assertEqual(_select_option(ordering, config)["option"].option_id, "a",
                             "L'empat es resol pel menor option_id.")

    def test_trivial_origin_equals_destination_and_invalid_inputs(self):
        """Origen = destinació és trivial; els paràmetres invàlids llancen ValueError."""
        nodes, arcs, config = synthetic_example()
        result = solve_milp(nodes, arcs, "O", "O", config)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["route"], ["O"])
        self.assertEqual(result["objective_min"], 0.0)
        self.assertEqual(result["solver_status"], "trivial")
        self.assertEqual(result["final_energy_kwh"], config.initial_kwh)
        invalid = (replace(config, reserve_kwh=config.initial_kwh + 1), replace(config, initial_kwh=config.capacity_kwh + 1),
                   replace(config, vehicle_max_dc_kw=0), replace(config, lambda_min_eur=-1),
                   replace(config, stop_minutes=-1), replace(config, capacity_kwh=float("nan")))
        for cfg in invalid:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                solve_milp(nodes, arcs, "O", "D", cfg)
        for origin, destination in (("Z", "D"), ("O", "Z")):
            with self.assertRaises(ValueError):
                solve_milp(nodes, arcs, origin, destination, config)

    def test_infeasible_instance_returns_diagnosis(self):
        """Les instàncies infactibles retornen diagnosi i estat del solver."""
        nodes = [Node("O", "O"), Node("D", "D")]
        result = solve_milp(nodes, [Arc("O", "D", 5, 1, 20)], "O", "D", Config(10, 10, 2))
        self.assertFalse(result["feasible"])
        self.assertIn("diagnosis", result)
        self.assertIn("solver_status", result)
        nodes, arcs, config = chain(initial=3, first=2, second=1)
        result = solve_milp(nodes, arcs, "O", "D", config)
        self.assertFalse(result["feasible"], "L'energia inicial no permet arribar a A.")
        self.assertIn("diagnosis", result)
        self.assertEqual(result["solver_status"], "infeasible")

    def test_cli_synthetic_execution_and_json_output(self):
        """La CLI escriu els JSON sintètics sense xarxa i valida els errors."""
        with tempfile.TemporaryDirectory() as directory, patch("urllib.request.urlopen") as network, redirect_stdout(StringIO()):
            self.assertEqual(run_cli(["--case", "synthetic", "--lambdas", "0", "10", "--output-dir", directory]), 0)
            network.assert_not_called()
            for weight, route in ((0, ["O", "F", "D"]), (10, ["O", "C", "D"])):
                path = Path(directory) / "synthetic" / f"lambda_{weight}.json"
                self.assertTrue(path.exists(), f"Falta {path.name}.")
                result = json.loads(path.read_text(encoding="utf-8"))
                self.assertTrue(result["feasible"])
                self.assertEqual(result["route"], route)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(run_cli(["--case", "synthetic", "--lambdas", "-1"]), 1)

    def test_destination_min_kwh_matches_rcsp_and_validates_bounds(self):
        """La bateria mínima d'arribada força més recàrrega i rebutja límits invàlids."""
        nodes, arcs, config = chain(initial=10, first=5, second=3)
        cfg_high_arrival = replace(config, destination_min_kwh=12.0)
        milp_result = solve_milp(nodes, arcs, "O", "D", cfg_high_arrival)
        rcsp_result = solve_rcsp(nodes, arcs, "O", "D", cfg_high_arrival)

        self.assertTrue(milp_result["feasible"])
        self.assertTrue(rcsp_result["feasible"])
        self.assertAlmostEqual(milp_result["final_energy_kwh"], 12.0, places=6)
        self.assertAlmostEqual(milp_result["charged_kwh"], 10.0, places=6)
        self.assertAlmostEqual(milp_result["objective_min"], rcsp_result["objective_min"], places=6)
        self.assertEqual(milp_result["validation"]["destination_minimum_kwh"], 12.0)

        for bad_min in (1.0, 21.0, float("nan"), True):
            with self.subTest(bad_min=bad_min), self.assertRaises(ValueError):
                solve_milp(nodes, arcs, "O", "D", replace(config, destination_min_kwh=bad_min))

        infeasible_trivial = solve_milp(nodes, arcs, "O", "O", replace(config, destination_min_kwh=12.0))
        self.assertFalse(infeasible_trivial["feasible"])


if __name__ == "__main__":
    unittest.main()
