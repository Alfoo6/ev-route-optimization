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
    "interactive_route", ROOT / "scripts/12_interactive_route.py"
)
interactive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(interactive)


class InteractiveRouteTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
