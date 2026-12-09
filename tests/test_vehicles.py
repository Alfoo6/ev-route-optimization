"""Tests per al catàleg unificat de vehicles i el CSV personalitzat."""

import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.cities import add_custom_city, load_city_coordinates
from ev_route.vehicles import (
    CUSTOM_VEHICLE_COLUMNS,
    add_custom_vehicle,
    load_experiment_for_vehicle,
    load_vehicle_catalog,
)


def write_catalog_csv(path, rows):
    fieldnames = [
        "model_year", "make", "model", "propulsion_type",
        "city_consumption_kwh_100km", "highway_consumption_kwh_100km",
        "combined_consumption_kwh_100km", "electric_range_km", "source_url",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


class VehicleCatalogTests(unittest.TestCase):
    def test_add_custom_vehicle_creates_new_csv_and_preserves_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            catalog_path = tmp / "e_cars.csv"
            custom_path = tmp / "custom_e_cars.csv"
            write_catalog_csv(catalog_path, [{
                "model_year": "2026",
                "make": "Tesla",
                "model": "Model 3 Premium-I",
                "propulsion_type": "BEV",
                "city_consumption_kwh_100km": "14.5",
                "highway_consumption_kwh_100km": "16.1",
                "combined_consumption_kwh_100km": "15.3",
                "electric_range_km": "463.0",
                "source_url": "https://example.test",
            }])
            original_bytes = catalog_path.read_bytes()

            created = add_custom_vehicle(
                custom_path,
                year=2025,
                make="BYD",
                model="Seal Design",
                usable_battery_kwh=82.5,
                highway_consumption_kwh_100km=18.0,
                max_dc_kw=150,
                catalog_path=catalog_path,
            )

            self.assertEqual(catalog_path.read_bytes(), original_bytes)
            self.assertTrue(custom_path.is_file())
            self.assertTrue(created["is_custom"])
            self.assertEqual(created["usable_battery_kwh"], 82.5)
            self.assertEqual(created["max_dc_kw"], 150.0)
            self.assertEqual(created["battery_source"], "manual_explicit")

            with custom_path.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, CUSTOM_VEHICLE_COLUMNS)
                rows = list(reader)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["usable_battery_kwh"], "82.5")
                self.assertEqual(rows[0]["max_dc_kw"], "150")

            catalog = load_vehicle_catalog(catalog_path, custom_path)
            self.assertEqual(len(catalog), 2)
            self.assertTrue(catalog[0]["is_custom"])
            self.assertEqual(catalog[0]["make"], "BYD")

            with self.assertRaises(ValueError):
                add_custom_vehicle(
                    custom_path,
                    year=2026,
                    make="tesla",
                    model="model 3 premium-i",
                    usable_battery_kwh=70,
                    highway_consumption_kwh_100km=16,
                    max_dc_kw=150,
                    catalog_path=catalog_path,
                )

    def test_load_experiment_for_vehicle_recomputes_arc_energy(self):
        with tempfile.TemporaryDirectory() as directory:
            graph_dir = Path(directory)
            nodes = [
                {"node_id": "origin", "kind": "origin", "name": "Barcelona", "poi_id": None},
                {"node_id": "destination", "kind": "destination", "name": "Madrid", "poi_id": None},
            ]
            arcs = [
                {"source": "origin", "target": "destination", "distance_km": 200.0,
                 "duration_min": 120.0, "reachable": True, "energy_kwh": 32.2},
            ]
            summary = {
                "nodes": 2,
                "potential_arcs": 1,
                "reserve_kwh": 6.0,
                "base_route_distance_km": 200.0,
                "base_route_duration_min": 120.0,
            }
            (graph_dir / "nodes.json").write_text(json.dumps(nodes), encoding="utf-8")
            (graph_dir / "arcs.json").write_text(json.dumps(arcs), encoding="utf-8")
            (graph_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

            custom_vehicle = {
                "model_year": 2025,
                "make": "BYD",
                "model": "Seal Design",
                "consumption_kwh_100km": 20.0,
                "usable_battery_kwh": 82.5,
                "battery_source": "manual_explicit",
                "max_dc_kw": 150.0,
            }
            _, loaded_arcs, metadata = load_experiment_for_vehicle(graph_dir, custom_vehicle)
            self.assertEqual(len(loaded_arcs), 1)
            self.assertAlmostEqual(loaded_arcs[0].energy_kwh, 40.0, places=6)
            self.assertEqual(metadata["graph_battery_kwh"], 82.5)
            self.assertEqual(metadata["base_route_distance_km"], 200.0)

    def test_add_custom_city_creates_csv_and_rejects_duplicates(self):
        base = {"Barcelona": (2.1734, 41.3851), "Madrid": (-3.7038, 40.4168)}
        with tempfile.TemporaryDirectory() as directory:
            custom_path = Path(directory) / "custom_cities.csv"
            name, coords = add_custom_city(
                custom_path, name="Sabadell", latitude="41,5433", longitude="2.1094", base_cities=base
            )
            self.assertEqual(name, "Sabadell")
            self.assertAlmostEqual(coords[0], 2.1094)
            self.assertAlmostEqual(coords[1], 41.5433)
            merged = load_city_coordinates(base, custom_path)
            self.assertIn("Sabadell", merged)
            with self.assertRaises(ValueError):
                add_custom_city(custom_path, name="barcelona", latitude=41.0, longitude=2.0, base_cities=base)
            with self.assertRaises(ValueError):
                add_custom_city(custom_path, name="BadLat", latitude=95.0, longitude=2.0, base_cities=base)


if __name__ == "__main__":
    unittest.main()
