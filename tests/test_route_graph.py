"""Validació sintètica del graf; no consulta OSRM ni modifica datasets."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ev_route.candidates import EARTH_RADIUS_M, RouteSegments, compatible_pois, read_chargers, select_candidates
from ev_route.graph import build_arcs, build_nodes, load_vehicle
from ev_route.osrm import OSRMClient, OSRMError, coordinate_text, parse_table

spec = importlib.util.spec_from_file_location("build_route_graph", ROOT / "scripts/07_build_route_graph.py")
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)


def connection(poi_id="001", connection_id="0002", lon=0.5, lat=0.01, **changes):
    row = {"poi_id": poi_id, "connection_id": connection_id, "station_name": "Prova",
           "longitude": lon, "latitude": lat, "power_kw": 150, "quantity": 2,
           "is_mainland": True, "is_ccs2": True, "is_dc": True,
           "is_public_operational_candidate": True, "price_eur_per_kwh": None,
           "price_eur_per_kwh_dc": None, "membership_required": None,
           "source": "Open Charge Map", "provider_license": "CC BY 4.0"}
    row.update(changes)
    return row


def vehicle_row(**changes):
    row = {"model_year": 2026, "make": "Tesla", "model": "Model 3 Premium-I", "propulsion_type": "BEV",
           "electric_range_km": 500, "combined_consumption_kwh_100km": 15,
           "highway_consumption_kwh_100km": 17, "source_url": "https://example.test/vehicles"}
    row.update(changes)
    return row


def route_response():
    return {"code": "Ok", "routes": [{"distance": 123456, "duration": 7200,
            "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 0]]}}]}


def table_response(n=3):
    return {"code": "Ok", "distances": [[0 if i == j else (10 * i + j) * 1000 for j in range(n)] for i in range(n)],
            "durations": [[0 if i == j else (10 * i + j) * 60 for j in range(n)] for i in range(n)]}


def response(payload):
    return BytesIO(json.dumps(payload).encode())


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = Path(self.temporary.name)
        self.client = OSRMClient(self.cache)

    def test_longitude_first_route_units_parameters_headers_and_cache(self):
        with patch("ev_route.osrm.urlopen", return_value=response(route_response())) as open_url:
            route = self.client.route((2.1734, 41.3851), (-3.7038, 40.4168))
        request = open_url.call_args.args[0]
        self.assertIn("/2.1734000,41.3851000;-3.7038000,40.4168000?", request.full_url)
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {"geometries": ["geojson"], "overview": ["full"]})
        self.assertIn("ev-route-optimization", request.get_header("User-agent"))
        self.assertEqual(open_url.call_args.kwargs["timeout"], 60)
        self.assertEqual(route["distance_km"], 123.456)
        self.assertEqual(route["duration_min"], 120)
        with patch("ev_route.osrm.urlopen") as open_url:
            cached = OSRMClient(self.cache, offline=True).route((2.1734, 41.3851), (-3.7038, 40.4168))
        open_url.assert_not_called()
        self.assertEqual(route, cached)
        entry = json.loads(next(self.cache.glob("*.json")).read_text(encoding="utf-8"))
        self.assertIn("fetched_utc", entry)

    def test_directed_table_units_nulls_and_no_fallback(self):
        payload = table_response()
        payload["distances"][0][2] = payload["durations"][0][2] = None
        with patch("ev_route.osrm.urlopen", return_value=response(payload)) as open_url:
            table = self.client.table([(0, 0), (1, 0), (2, 0)])
        self.assertEqual(table["distances_km"][0][1], 1)
        self.assertEqual(table["distances_km"][1][0], 10)
        self.assertEqual(table["durations_min"][1][0], 10)
        self.assertIsNone(table["distances_km"][0][2])
        self.assertEqual(parse_qs(urlsplit(open_url.call_args.args[0].full_url).query), {"annotations": ["distance,duration"]})

    def test_rate_limit_between_calls_and_request_budget(self):
        self.client.max_requests = 2
        with patch("ev_route.osrm.urlopen", side_effect=lambda *a, **k: response(route_response())) as open_url, \
             patch("ev_route.osrm.time.monotonic", side_effect=[10, 10.2, 11]), \
             patch("ev_route.osrm.time.sleep") as sleep:
            self.client.route((0, 0), (1, 0))
            self.client.route((0, 0), (2, 0))
            with self.assertRaisesRegex(OSRMError, "Límit"):
                self.client.route((0, 0), (3, 0))
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.8)
        self.assertEqual(open_url.call_count, 2)

    def test_http_and_service_errors_are_not_retried_or_silently_split(self):
        errors = [HTTPError("https://example.test", 429, "rate limit", {"Retry-After": "60"}, BytesIO(b'{}')),
                  URLError("timeout"), TimeoutError("timeout")]
        for error in errors:
            with self.subTest(error=error), patch("ev_route.osrm.urlopen", side_effect=error) as open_url, \
                 patch("ev_route.osrm.time.sleep"):
                with self.assertRaises(OSRMError):
                    self.client.table([(0, 0), (1, 0)])
                self.assertEqual(open_url.call_count, 1)
        with patch("ev_route.osrm.urlopen", return_value=response({"code": "NoRoute"})), patch("ev_route.osrm.time.sleep"):
            with self.assertRaisesRegex(OSRMError, "NoRoute"):
                self.client.route((0, 0), (1, 0))

    def test_size_rejection_only_then_controlled_blocks_and_offline_replay(self):
        calls = []

        def fake(request, **kwargs):
            query = parse_qs(urlsplit(request.full_url).query)
            points = urlsplit(request.full_url).path.rsplit("/", 1)[1].split(";")
            calls.append(query)
            if "sources" not in query:
                raise HTTPError(request.full_url, 400, "too big", {}, BytesIO(b'{"code":"TooBig"}'))
            ids = [int(float(p.split(",")[0])) for p in points]
            sources = [int(i) for i in query["sources"][0].split(";")]
            destinations = [int(i) for i in query["destinations"][0].split(";")]
            return response({"code": "Ok",
                "distances": [[(ids[i] * 10 + ids[j]) * 1000 for j in destinations] for i in sources],
                "durations": [[(ids[i] * 10 + ids[j]) * 60 for j in destinations] for i in sources]})

        points = [(i, 0) for i in range(4)]
        with patch("ev_route.osrm.urlopen", side_effect=fake), patch("ev_route.osrm.time.sleep"):
            table = self.client.table(points, block_size=2)
        self.assertEqual(len(calls), 5)
        self.assertEqual(table["distances_km"][3][1], 31)
        self.assertEqual(table["distances_km"][1][3], 13)
        self.assertTrue(self.client.incidents)
        with patch("ev_route.osrm.urlopen") as open_url:
            cached = OSRMClient(self.cache, offline=True).table(points, block_size=2)
        open_url.assert_not_called()
        self.assertEqual(cached, table)

    def test_small_request_budget_stops_before_partial_block_queries(self):
        self.client.max_requests = 2
        with patch("ev_route.osrm.urlopen", return_value=response({"code": "TooBig"})) as open_url:
            with self.assertRaisesRegex(OSRMError, "pressupost"):
                self.client.table([(i, 0) for i in range(4)])
        self.assertEqual(open_url.call_count, 1)

    def test_invalid_coordinates_config_missing_cache_and_malformed_response(self):
        for point in [(181, 0), (0, 91), (float("nan"), 0), (0, float("inf")), (1,)]:
            with self.subTest(point=point), self.assertRaises(ValueError):
                coordinate_text([point])
        for kwargs in ({"timeout": 0}, {"interval": 0.9}, {"max_requests": 0}):
            with self.assertRaises(ValueError):
                OSRMClient(self.cache, **kwargs)
        with self.assertRaisesRegex(OSRMError, "offline"):
            OSRMClient(self.cache, offline=True).route((0, 0), (1, 0))
        with patch("ev_route.osrm.urlopen", return_value=response({"code": "Ok", "routes": []})):
            with self.assertRaisesRegex(OSRMError, "Geometria"):
                self.client.route((0, 0), (1, 0))

    def test_table_rejects_bad_dimensions_negative_or_fallback(self):
        for payload in ({"distances": [[0]], "durations": []},
                        {"distances": [[-1]], "durations": [[0]]},
                        {"distances": [[float("nan")]], "durations": [[0]]},
                        {"distances": [[0]], "durations": [[0]], "fallback_speed_cells": [[0, 0]]}):
            with self.subTest(payload=payload), self.assertRaises(OSRMError):
                parse_table(payload, 1, 1)


class GeographyAndDataTests(unittest.TestCase):
    def test_distance_to_segment_interior_not_vertices_and_metric_units(self):
        segments = RouteSegments([[0, 0], [2, 0]])
        distance, progress = segments.project((1, 0.1))
        self.assertAlmostEqual(distance / 1000, 11.1195, places=3)
        self.assertAlmostEqual(progress / 1000, 111.195, places=3)
        self.assertGreater(segments.project((-0.1, 0))[0], 11000)
        self.assertAlmostEqual(segments.project((1, 0))[0], 0, places=7)
        # A latitud elevada els graus de longitud no equivalen a graus de latitud.
        high = RouteSegments([[0, 60], [2, 60]])
        self.assertAlmostEqual(high.length_m / 1000, 111.19, delta=0.02)

    def test_repeated_vertices_are_safe_and_projection_tracks_segment_position(self):
        segments = RouteSegments([[0, 0], [0, 0], [1, 0], [2, 0]])
        self.assertAlmostEqual(segments.project((1.5, 0))[1] / segments.length_m, 0.75)
        for geometry in ([[0, 0]], [[0, 0], [0, 0]], [[0, 0], [180, 0]]):
            with self.assertRaises(ValueError):
                RouteSegments(geometry)

    def test_csv_nullable_flags_ids_unknown_prices_and_grouping(self):
        rows = [connection(), connection(connection_id="0003", power_kw=50),
                connection(connection_id="0004", is_ccs2=False, is_dc=False, is_public_operational_candidate=False),
                connection(poi_id="002", is_public_operational_candidate=None),
                connection(poi_id="003", is_dc=False), connection(poi_id="004", power_kw=49.99),
                connection(poi_id="005", is_mainland=False),
                connection(poi_id="006", is_public_operational_candidate=False)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chargers.csv"
            pd.DataFrame(rows).to_csv(path, index=False)
            frame = read_chargers(path)
        self.assertEqual(str(frame.is_dc.dtype), "boolean")
        self.assertTrue(pd.isna(frame.loc[3, "is_public_operational_candidate"]))
        original = frame.copy(deep=True)
        pois = compatible_pois(frame)
        pd.testing.assert_frame_equal(original, frame)
        self.assertEqual(len(pois), 1)
        self.assertEqual(pois[0]["poi_id"], "001")
        self.assertEqual(len(pois[0]["compatible_connections"]), 2)
        self.assertEqual(len(pois[0]["connections"]), 3)
        self.assertEqual(pois[0]["connections"][0]["connection_id"], "0002")
        self.assertIsNone(pois[0]["connections"][0]["price_eur_per_kwh"])

    def test_inconsistent_poi_coordinates_fail_instead_of_inventing_location(self):
        frame = pd.DataFrame([connection(), connection(connection_id="003", lon=1)])
        with self.assertRaisesRegex(ValueError, "inconsistents"):
            compatible_pois(frame)

    def test_poi_location_keeps_csv_precision_before_geometry_operations(self):
        longitude, latitude = 2.0222839264963284, 41.408977089556856
        poi = compatible_pois(pd.DataFrame([connection(lon=longitude, lat=latitude)]))[0]
        self.assertEqual(poi["longitude"], longitude)
        self.assertEqual(poi["latitude"], latitude)

    def test_corridor_and_spread_avoid_dense_endpoints_and_keep_unknown_price(self):
        rows = [connection(poi_id=f"{i:03d}", lon=lon) for i, lon in enumerate(
            [0.001, 0.002, 0.003, 0.1, 0.3, 0.5, 0.7, 0.9, 0.997, 0.998, 0.999])]
        rows += [connection(poi_id="outside", lon=0.5, lat=0.3)]
        pois = compatible_pois(pd.DataFrame(rows))
        selected, counts = select_candidates(pois, {"coordinates": [[0, 0], [1, 0]]}, max_candidates=5)
        self.assertEqual(counts["corridor_pois"], 11)
        self.assertEqual(len(selected), 5)
        self.assertEqual([round(p["longitude"], 1) for p in selected], [0.1, 0.3, 0.5, 0.7, 0.9])
        self.assertIsNone(selected[0]["connections"][0]["price_eur_per_kwh"])
        narrower, _ = select_candidates(pois, {"coordinates": [[0, 0], [1, 0]]}, corridor_km=0.5)
        self.assertEqual(narrower, [])
        none, _ = select_candidates(pois, {"coordinates": [[0, 0], [1, 0]]}, max_candidates=0)
        self.assertEqual(none, [])


class GraphAndVehicleTests(unittest.TestCase):
    def test_nodes_directed_arcs_unreachable_and_energy_reserve(self):
        candidate = {**compatible_pois(pd.DataFrame([connection()]))[0],
                     "route_progress_km": 50, "corridor_distance_km": 1}
        nodes = build_nodes((0, 0), (1, 0), [candidate])
        self.assertEqual([n["node_id"] for n in nodes], ["origin", "poi:001", "destination"])
        table = {"distances_km": [[0, 100, None], [120, 0, 300], [310, 50, 0]],
                 "durations_min": [[0, 60, None], [65, 0, 190], [180, 30, 0]]}
        arcs = build_arcs(nodes, table, consumption_kwh_100km=20, usable_battery_kwh=65, reserve_kwh=5)
        self.assertEqual(len(arcs), 6)
        self.assertEqual(arcs[0]["source_poi_id"], None)
        self.assertEqual(arcs[0]["target_poi_id"], "001")
        self.assertEqual(arcs[0]["energy_kwh"], 20)
        self.assertTrue(arcs[0]["feasible_from_full_battery"])
        self.assertIsNone(arcs[1]["energy_kwh"])
        self.assertFalse(arcs[1]["reachable"])
        self.assertFalse(arcs[1]["feasible_from_full_battery"])
        self.assertEqual(arcs[2]["energy_kwh"], 24)
        self.assertTrue(arcs[3]["feasible_from_full_battery"])  # 60 kWh, inclou llindar
        self.assertFalse(arcs[4]["feasible_from_full_battery"])  # 62 kWh
        unknown = build_arcs(nodes, table, consumption_kwh_100km=20)
        self.assertIsNone(unknown[0]["feasible_from_full_battery"])
        partial = {**table, "durations_min": [[0, None, None], [65, 0, 190], [180, 30, 0]]}
        self.assertFalse(build_arcs(nodes, partial)[0]["reachable"])

    def test_reserve_and_capacity_validation(self):
        for kwargs in ({"usable_battery_kwh": 5, "reserve_kwh": 5}, {"reserve_kwh": -1},
                       {"consumption_kwh_100km": 0}, {"usable_battery_kwh": float("inf")}):
            with self.assertRaises(ValueError):
                build_arcs([], {"distances_km": [], "durations_min": []}, **kwargs)

    def test_vehicle_estimates_capacity_using_range_and_combined_not_highway(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vehicles.csv"
            pd.DataFrame([vehicle_row()]).to_csv(path, index=False)
            vehicle = load_vehicle(path)
            self.assertEqual(vehicle["consumption_kwh_100km"], 17)
            self.assertEqual(vehicle["estimated_usable_battery_kwh"], 75)
            pd.DataFrame([vehicle_row(electric_range_km=None)]).to_csv(path, index=False)
            self.assertIsNone(load_vehicle(path)["estimated_usable_battery_kwh"])
            pd.DataFrame([vehicle_row(), vehicle_row()]).to_csv(path, index=False)
            with self.assertRaisesRegex(ValueError, "únic"):
                load_vehicle(path)

    def test_pipeline_writes_complete_artifacts_and_replays_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chargers, vehicles = root / "chargers.csv", root / "vehicles.csv"
            pd.DataFrame([connection()]).to_csv(chargers, index=False)
            pd.DataFrame([vehicle_row()]).to_csv(vehicles, index=False)
            original = (chargers.read_bytes(), vehicles.read_bytes())
            arguments = ["--origin", "0", "0", "--destination", "1", "0", "--max-candidates", "1",
                         "--chargers", str(chargers), "--vehicles", str(vehicles),
                         "--cache-dir", str(root / "cache"), "--output-dir", str(root / "out")]
            with patch("ev_route.osrm.urlopen", side_effect=[response(route_response()), response(table_response())]), \
                 patch("ev_route.osrm.time.sleep"), redirect_stdout(StringIO()):
                self.assertEqual(pipeline.main(arguments), 0)
            summary = json.loads((root / "out/summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["network_requests"], 2)
            self.assertEqual(summary["nodes"], 3)
            self.assertEqual(summary["potential_arcs"], 6)
            self.assertEqual(summary["usable_battery_kwh"], 75)
            for name in ("base_route.geojson", "candidates.json", "matrices.json", "nodes.json", "arcs.json"):
                self.assertTrue((root / "out" / name).is_file())
            with patch("ev_route.osrm.urlopen") as open_url, redirect_stdout(StringIO()):
                self.assertEqual(pipeline.main(arguments + ["--offline"]), 0)
            open_url.assert_not_called()
            self.assertEqual(original, (chargers.read_bytes(), vehicles.read_bytes()))


if __name__ == "__main__":
    unittest.main()
