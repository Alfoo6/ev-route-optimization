"""Tests for interactive city and lambda selection."""

import importlib.util
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "interactive_route", ROOT / "scripts/13_interactive_route.py"
)
interactive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interactive)


class InteractiveRouteTests(unittest.TestCase):
    def test_city_catalog_loads_all_cities_from_csv(self):
        cities = interactive.load_city_coordinates({}, ROOT / "data/processed/cities.csv")

        self.assertEqual(len(cities), 23)
        self.assertEqual(cities["Barcelona"], (2.1734, 41.3851))
        self.assertEqual(cities["Madrid"], (-3.7038, 40.4168))
        self.assertEqual(cities["Mataró"], (2.4445, 41.5381))

    def test_validates_city_pair_and_lambda(self):
        origin, destination, weight = interactive.validate_selection("Barcelona", "Madrid", 7.5)

        self.assertEqual(origin, (2.1734, 41.3851))
        self.assertEqual(destination, (-3.7038, 40.4168))
        self.assertEqual(weight, 7.5)

    def test_rejects_same_city_and_invalid_lambda(self):
        with self.assertRaises(ValueError):
            interactive.validate_selection("Madrid", "Madrid", 1)
        with self.assertRaises(ValueError):
            interactive.validate_selection("Barcelona", "Madrid", float("nan"))
        with self.assertRaises(ValueError):
            interactive.validate_selection("Barcelona", "Madrid", -1)

    def test_graph_cache_is_reused_only_when_inputs_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            graph_dir = root / "results/osrm/interactive/barcelona_to_madrid"
            graph_dir.mkdir(parents=True)
            for name in ("nodes.json", "arcs.json"):
                (graph_dir / name).write_text("[]", encoding="utf-8")

            chargers = root / "data/processed/chargers.csv"
            vehicles = root / "data/processed/e_cars.csv"
            chargers.parent.mkdir(parents=True)
            chargers.write_text("charger data", encoding="utf-8")
            vehicles.write_text("vehicle data", encoding="utf-8")
            inputs = (chargers, vehicles)
            summary = {
                "origin": {"name": "Barcelona", "coordinates": [2.1734, 41.3851]},
                "destination": {"name": "Madrid", "coordinates": [-3.7038, 40.4168]},
                "corridor_km": interactive.DEFAULT_CORRIDOR_KM,
                "max_candidates": interactive.DEFAULT_MAX_CANDIDATES,
                "reserve_kwh": interactive.DEFAULT_RESERVE_KWH,
                "input_sha256": {
                    str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in inputs
                },
            }
            (graph_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

            with patch.object(interactive, "ROOT", root):
                self.assertTrue(interactive.graph_cache_is_current(
                    graph_dir, "Barcelona", "Madrid",
                    (2.1734, 41.3851), (-3.7038, 40.4168),
                ))
                chargers.write_text("updated charger data", encoding="utf-8")
                self.assertFalse(interactive.graph_cache_is_current(
                    graph_dir, "Barcelona", "Madrid",
                    (2.1734, 41.3851), (-3.7038, 40.4168),
                ))

    def test_validates_battery_percentages_and_computes_metrics_and_itinerary(self):
        params = interactive.validate_battery_parameters(80, 150, 75, 25, reserve_kwh=6)
        self.assertAlmostEqual(params["initial_kwh"], 60.0)
        self.assertAlmostEqual(params["destination_min_kwh"], 20.0)

        low_car = interactive.validate_battery_parameters(36, 45, 5, 5, reserve_pct=5)
        self.assertAlmostEqual(low_car["reserve_kwh"], 1.8)
        self.assertAlmostEqual(low_car["initial_kwh"], 1.8)
        self.assertAlmostEqual(low_car["destination_min_kwh"], 1.8)

        with self.assertRaises(ValueError):
            interactive.validate_battery_parameters(80, 150, 5, 20, reserve_kwh=6)

        result = {
            "feasible": True,
            "config": {"capacity_kwh": 80.0, "initial_kwh": 60.0},
            "route": ["origin", "poi:1", "destination"],
            "visits": [
                {"node_id": "origin", "name": "Barcelona", "arrival_energy_kwh": 60.0, "departure_energy_kwh": 60.0},
                {"node_id": "poi:1", "name": "Carregador A", "arrival_energy_kwh": 12.0, "departure_energy_kwh": 52.0},
                {"node_id": "destination", "name": "Madrid", "arrival_energy_kwh": 20.0, "departure_energy_kwh": 20.0},
            ],
            "stops": [{
                "node_id": "poi:1",
                "name": "Carregador A",
                "charged_kwh": 40.0,
                "effective_power_kw": 100.0,
                "price_eur_kwh": 0.45,
                "charging_minutes": 24.0,
                "fixed_minutes": 5.0,
                "cost_eur": 18.0,
            }],
            "distance_km": 620.0,
            "driving_minutes": 360.0,
            "charging_minutes": 24.0,
            "fixed_stop_minutes": 5.0,
            "total_minutes": 389.0,
            "cost_eur": 18.0,
            "consumed_kwh": 80.0,
            "charged_kwh": 40.0,
            "final_energy_kwh": 20.0,
            "objective_min": 389.0,
            "computation_seconds": 0.12,
            "validation": {"minimum_energy_kwh": 12.0},
        }
        metrics = interactive.compute_route_metrics(
            result, {"base_route_distance_km": 610.0, "base_route_duration_min": 350.0}
        )
        self.assertAlmostEqual(metrics["detour_km"], 10.0)
        self.assertAlmostEqual(metrics["final_pct"], 25.0)
        self.assertAlmostEqual(metrics["avg_eur_per_kwh"], 0.45)

        rows = interactive.build_itinerary_rows(result)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["role"], "Recàrrega")
        self.assertEqual(rows[1]["cost"], "18.00 €")
        self.assertIn("6 h 29 min", interactive.result_description("MILP", result))

        milp_better = dict(result, total_minutes=385.0, cost_eur=17.5, objective_min=385.0)
        summary, comp_rows = interactive.build_comparison_data(result, milp_better)
        self.assertIn("Coincideixen", summary)
        self.assertTrue(any(r[0] == "Temps total" and r[3] == "+4.0 min" for r in comp_rows))

        infeasible = {"feasible": False, "computation_seconds": 0.01}
        asym_summary, _ = interactive.build_comparison_data(infeasible, milp_better)
        self.assertIn("MILP ha trobat ruta factible", asym_summary)


if __name__ == "__main__":
    unittest.main()
