"""Tests for the route map's regional filtering and image output."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("MPLBACKEND", "Agg")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("plot_best_route", ROOT / "scripts/11_plot_best_route.py")
plotter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plotter)


def region_feature(nuts_id, *, country="ES", level=2):
    return {
        "type": "Feature",
        "properties": {"CNTR_CODE": country, "LEVL_CODE": level, "NUTS_ID": nuts_id},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-10, 35], [4, 35], [4, 44], [-10, 44], [-10, 35]]],
        },
    }


class PlotBestRouteTests(unittest.TestCase):
    def test_default_output_path_skips_existing_plots(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "best_route.png"
            self.assertEqual(plotter.next_available_path(path), path)

            path.touch()
            second = Path(directory) / "best_route_2.png"
            self.assertEqual(plotter.next_available_path(path), second)

            second.touch()
            self.assertEqual(
                plotter.next_available_path(path),
                Path(directory) / "best_route_3.png",
            )

    def test_selects_only_peninsular_spanish_nuts2_regions(self):
        codes = [
            "ES11", "ES12", "ES13", "ES21", "ES22", "ES23", "ES24", "ES30",
            "ES41", "ES42", "ES43", "ES51", "ES52", "ES53", "ES61", "ES62",
            "ES63", "ES64", "ES70",
        ]
        features = [region_feature(code) for code in codes]
        features.extend([region_feature("PT11", country="PT"), region_feature("ES1", level=1)])

        regions = plotter.mainland_regions({"type": "FeatureCollection", "features": features})

        self.assertEqual(len(regions), 15)
        region_ids = {feature["properties"]["NUTS_ID"] for feature in regions}
        self.assertFalse({"ES53", "ES63", "ES64", "ES70"} & region_ids)

    def test_writes_png_with_road_geometry_and_charge_stop(self):
        regions = [region_feature("ES30")]
        route = ["origin", "charger", "destination"]
        nodes = {"origin": (-3, 40), "charger": (0, 41), "destination": (2, 41)}
        result = {
            "route": route,
            "config": {"lambda_min_eur": 2},
            "visits": [
                {"node_id": "origin", "name": "Barcelona"},
                {"node_id": "charger", "name": "Estació de prova"},
                {"node_id": "destination", "name": "Madrid"},
            ],
            "stops": [{"node_id": "charger", "name": "Estació de prova", "charged_kwh": 12.5}],
        }
        geometries = [
            [[-3, 40], [-1, 40.5], [0, 41]],
            [[0, 41], [1, 41.2], [2, 41]],
        ]

        with tempfile.TemporaryDirectory() as directory:
            output = plotter.plot_route(regions, result, nodes, geometries, Path(directory) / "route.png")

            self.assertTrue(output.is_file())
            self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_coordinate_axis_formatters_use_catalan_hemispheres(self):
        self.assertEqual(plotter.format_longitude(-8), "8° O")
        self.assertEqual(plotter.format_longitude(0), "0°")
        self.assertEqual(plotter.format_longitude(2.5), "2.5° E")
        self.assertEqual(plotter.format_latitude(41.5), "41.5° N")
        self.assertEqual(plotter.format_latitude(-12), "12° S")

    def test_writes_battery_profile_png(self):
        class StubArc:
            def __init__(self, distance_km):
                self.distance_km = distance_km

        result = {
            "feasible": True,
            "config": {"capacity_kwh": 40.0, "reserve_kwh": 2.0, "destination_min_kwh": 4.0},
            "distance_km": 220.0,
            "visits": [
                {"node_id": "origin", "name": "Barcelona", "arrival_energy_kwh": 32.0, "departure_energy_kwh": 32.0},
                {"node_id": "poi:1", "name": "Carregador", "arrival_energy_kwh": 6.0, "departure_energy_kwh": 28.0},
                {"node_id": "destination", "name": "Madrid", "arrival_energy_kwh": 8.0, "departure_energy_kwh": 8.0},
            ],
        }
        arcs_by_pair = {("origin", "poi:1"): StubArc(120.0), ("poi:1", "destination"): StubArc(100.0)}
        with tempfile.TemporaryDirectory() as directory:
            output = plotter.plot_battery_profile(result, arcs_by_pair, Path(directory) / "profile.png")
            self.assertTrue(output.is_file())
            self.assertEqual(output.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
