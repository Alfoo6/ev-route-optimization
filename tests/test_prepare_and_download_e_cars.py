"""Tests de normalització de BEV/PHEV sense accés a la xarxa."""

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location(
    "prepare_and_download_e_cars", SCRIPTS / "07_prepare_and_download_e-cars.py"
)
vehicles = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vehicles)


def bev_frame(**changes):
    row = {
        "Model year": "2024", "Make": "Nissan", "Model": "LEAF",
        "Vehicle class": "Compact", "Motor (kW)": "110",
        "Transmission": "A1", "Fuel type": "B",
        "City (kWh/100 km)": "18.1", "Highway (kWh/100 km)": "20.2",
        "Combined (kWh/100 km)": "19.0", "City (Le/100 km)": "2.0",
        "Highway (Le/100 km)": "2.3", "Combined (Le/100 km)": "2.1",
        "Range (km)": "240", "CO2 emissions (g/km)": "0",
        "CO2 rating": "10", "Smog rating": "10", "Recharge time (h)": "8",
    }
    row.update(changes)
    return pd.DataFrame([row]).astype("string")


def phev_frame(**changes):
    row = {
        "Model year": "2024", "Make": "Toyota", "Model": "Prius Prime",
        "Vehicle class": "Mid-size", "Motor (kW)": "120",
        "Engine size (L)": "2.0", "Cylinders": "4", "Transmission": "AV",
        "Fuel type 1": "B", "Combined Le/100 km": "1.8 (18.2 kWh/100 km)",
        "Range 1 (km)": "72", "Recharge time (h)": "2.5",
        "Fuel type 2": "X", "City (L/100 km)": "4.5",
        "Highway (L/100 km)": "4.8", "Combined (L/100 km)": "4.6",
        "Range 2 (km)": "800", "CO2 emissions (g/km)": "40",
        "CO2 rating": "9", "Smog rating": "8",
    }
    row.update(changes)
    return pd.DataFrame([row]).astype("string")


class PrepareVehiclesTests(unittest.TestCase):
    def test_normalizes_both_sources_and_parses_hybrid_consumption(self):
        bev = bev_frame()
        phev = phev_frame()
        original_bev = bev.copy(deep=True)
        original_phev = phev.copy(deep=True)

        result = vehicles.prepare_vehicles(bev, phev)

        self.assertEqual(len(result), 2)
        self.assertEqual(result["propulsion_type"].tolist(), ["BEV", "PHEV"])
        self.assertEqual(result.loc[0, "combined_consumption_kwh_100km"], 19.0)
        self.assertEqual(result.loc[0, "electric_range_km"], 240)
        self.assertTrue(pd.isna(result.loc[0, "fuel_range_km"]))
        self.assertEqual(result.loc[1, "combined_consumption_kwh_100km"], 18.2)
        self.assertEqual(result.loc[1, "combined_consumption_le_100km"], 1.8)
        self.assertEqual(result.loc[1, "electric_range_km"], 72)
        self.assertEqual(result.loc[1, "fuel_range_km"], 800)
        self.assertEqual(bev.to_dict(), original_bev.to_dict())
        self.assertEqual(phev.to_dict(), original_phev.to_dict())

    def test_known_missing_values_are_nullable_and_invalid_numeric_values_fail(self):
        bev = bev_frame(**{"CO2 rating": "n/a"})
        result = vehicles.prepare_vehicles(bev, phev_frame())
        self.assertTrue(pd.isna(result.loc[0, "co2_rating"]))

        with self.assertRaisesRegex(vehicles.VehicleDataError, "Motor"):
            vehicles.prepare_vehicles(bev_frame(**{"Motor (kW)": "unknown"}), phev_frame())

    def test_download_validates_csv_and_does_not_replace_existing_raw_file(self):
        source = vehicles.SOURCES["BEV"]
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / source["filename"]
            destination.write_text("existing", encoding="utf-8")
            with patch.object(vehicles, "urlopen", side_effect=AssertionError("unexpected network")):
                self.assertFalse(vehicles.download_source(destination, source))
            self.assertEqual(destination.read_text(encoding="utf-8"), "existing")

            headers = sorted(source["columns"])
            payload = (",".join(headers) + "\n").encode()
            response = MagicMock()
            response.__enter__.return_value.read.return_value = payload
            with patch.object(vehicles, "urlopen", return_value=response) as urlopen:
                new_path = Path(directory) / "new.csv"
                self.assertTrue(vehicles.download_source(new_path, source))
            self.assertEqual(new_path.read_bytes(), payload)
            self.assertEqual(urlopen.call_args.kwargs, {"timeout": vehicles.TIMEOUT_SECONDS})

    def test_download_rejects_unexpected_schema_without_creating_file(self):
        source = vehicles.SOURCES["PHEV"]
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"unexpected,columns\n1,2\n"
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "phev.csv"
            with patch.object(vehicles, "urlopen", return_value=response):
                with self.assertRaises(vehicles.VehicleDataError):
                    vehicles.download_source(destination, source)
            self.assertFalse(destination.exists())

    def test_export_is_protected_against_accidental_overwrite(self):
        result = vehicles.prepare_vehicles(bev_frame(), phev_frame())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "e_cars.csv"
            vehicles.save_vehicles(result, path)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                vehicles.save_vehicles(result, path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(pd.read_csv(path).columns.tolist(), vehicles.OUTPUT_COLUMNS)


if __name__ == "__main__":
    unittest.main()
