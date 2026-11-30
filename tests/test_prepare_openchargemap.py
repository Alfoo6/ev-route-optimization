"""Normalització OCM amb dades sintètiques; fitxers només temporals."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("prepare_openchargemap", SCRIPTS / "06_prepare_openchargemap.py")
preparation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preparation)


def poi(price="0,50€/kWh DC - 0,30€/kWh AC"):
    return {
        "ID": "001", "OperatorID": "007", "OperatorInfo": {"Title": "Operador de prova"},
        "AddressInfo": {"Title": "Estació", "Country": {"ISOCode": "ES"}, "StateOrProvince": "Catalunya",
                        "Town": "Barcelona", "Latitude": "41,4", "Longitude": "2,17", "AccessComments": "Open 24 hours"},
        "Connections": [{"ID": "0002", "ConnectionTypeID": 33, "CurrentTypeID": 30,
                         "ConnectionType": {"Title": "CCS (Type 2)"}, "CurrentType": {"Title": "DC"},
                         "PowerKW": "150,00 kW", "Quantity": 4, "StatusTypeID": 50}],
        "UsageCost": price, "UsageTypeID": 4, "UsageType": {"IsMembershipRequired": True},
        "StatusTypeID": 50, "DateLastVerified": "2026-11-01T00:00:00Z",
        "DataProviderID": 1, "DataProvider": {"Title": "Open Charge Map Contributors",
            "License": "CC BY 4.0", "IsOpenDataLicensed": True},
    }


class NormalisationTests(unittest.TestCase):
    def test_one_row_per_connection_not_per_quantity_and_originals_unchanged(self):
        source = poi()
        source["Connections"].append({**source["Connections"][0], "ID": "0003", "CurrentTypeID": 20, "ConnectionTypeID": 25})
        original = copy.deepcopy(source)
        frame, skipped = preparation.normalise_pois([source])
        self.assertEqual(source, original)
        self.assertEqual(len(frame), 2)
        self.assertEqual(frame.poi_id.tolist(), ["001", "001"])
        self.assertEqual(frame.connection_id.tolist(), ["0002", "0003"])
        self.assertEqual(frame.operator_id.tolist(), ["007", "007"])
        self.assertEqual(frame.quantity.tolist(), [4, 4])
        self.assertEqual(skipped, {})
        self.assertEqual(frame.price_scope.tolist(), ["poi", "poi"])
        self.assertEqual(frame.price_eur_per_kwh.tolist(), [0.5, 0.3])

    def test_numeric_conversion_and_compatibility_thresholds(self):
        source = poi()
        frame, _ = preparation.normalise_pois([source])
        row = frame.iloc[0]
        self.assertAlmostEqual(row.latitude, 41.4)
        self.assertAlmostEqual(row.longitude, 2.17)
        self.assertEqual(row.power_kw, 150)
        for flag in ["is_ccs2", "is_dc", "power_ge_50kw", "power_ge_150kw", "is_mainland", "is_rcsp_candidate"]:
            self.assertTrue(row[flag])
        for power, fifty, one_fifty in [(49.99, False, False), (50, True, False), (150, True, True)]:
            source["Connections"][0]["PowerKW"] = power
            frame, _ = preparation.normalise_pois([source])
            self.assertEqual(bool(frame.at[0, "power_ge_50kw"]), fifty)
            self.assertEqual(bool(frame.at[0, "power_ge_150kw"]), one_fifty)

    def test_missing_fields_stay_unknown_instead_of_false_or_free(self):
        source = {"ID": 1, "Connections": [{}]}
        frame, _ = preparation.normalise_pois([source])
        for field in ["is_mainland", "is_ccs2", "is_dc", "power_ge_50kw", "is_public", "membership_required",
                      "is_operational", "price_usable", "price_applicable_dc", "has_usable_dc_kwh_price"]:
            self.assertTrue(pd.isna(frame.at[0, field]), field)
        self.assertEqual(frame.at[0, "price_text_state"], "missing")
        self.assertTrue(pd.isna(frame.at[0, "price_eur_per_kwh"]))
        self.assertEqual(frame.at[0, "access_type"], "unknown")
        self.assertTrue(frame.at[0, "has_anomaly"])

    def test_price_text_null_blank_and_free_are_distinct(self):
        for text, state in [(None, "null"), ("", "blank"), (" ", "blank"), ("free", "value")]:
            with self.subTest(text=text):
                frame, _ = preparation.normalise_pois([poi(text)])
                self.assertEqual(frame.at[0, "price_text_state"], state)
                if text == "free":
                    self.assertTrue(frame.at[0, "is_free"])
                    self.assertTrue(frame.at[0, "price_usable"])
                    self.assertFalse(frame.at[0, "has_usable_dc_kwh_price"])
                else:
                    self.assertTrue(pd.isna(frame.at[0, "price_usable"]))
                self.assertTrue(pd.isna(frame.at[0, "price_eur_per_kwh"]))
        zero, _ = preparation.normalise_pois([poi("€0/kWh")])
        self.assertTrue(zero.at[0, "is_free"])
        self.assertEqual(zero.at[0, "price_eur_per_kwh"], 0)
        self.assertTrue(zero.at[0, "has_usable_dc_kwh_price"])

    def test_conditional_prices_are_kept_without_inventing_flat_rate(self):
        for text in ["0,39€/kWh + parking fee", "Free for clients", "0,39€/kW", "0.39", "0.05€/min"]:
            with self.subTest(text=text):
                frame, _ = preparation.normalise_pois([poi(text)])
                self.assertEqual(frame.at[0, "usage_cost_raw"], text)
                self.assertTrue(pd.isna(frame.at[0, "price_eur_per_kwh"]))
                self.assertFalse(frame.at[0, "price_usable"])

    def test_ac_only_tariff_not_assigned_to_dc_connection(self):
        frame, _ = preparation.normalise_pois([poi("0,30€/kWh AC")])
        self.assertFalse(frame.at[0, "price_applicable_dc"])
        self.assertFalse(frame.at[0, "price_usable"])
        self.assertTrue(pd.isna(frame.at[0, "price_eur_per_kwh"]))

    def test_numeric_anomalies_are_retained_and_reported(self):
        for power, quantity in [(1500, -2), (0, 0), (-5, 1.5), ("invalid", None)]:
            with self.subTest(power=power):
                source = poi()
                source["Connections"][0].update(PowerKW=power, Quantity=quantity)
                frame, _ = preparation.normalise_pois([source])
                self.assertEqual(len(frame), 1)
                self.assertTrue(frame.at[0, "has_anomaly"])
                if power == "invalid":
                    self.assertTrue(pd.isna(frame.at[0, "power_kw"]))
                    self.assertIn("invalid", frame.at[0, "validation_issues"])
                else:
                    self.assertEqual(frame.at[0, "power_kw"], power)

    def test_duplicates_are_flagged_without_removing_rows(self):
        source = poi()
        source["Connections"].append(copy.deepcopy(source["Connections"][0]))
        frame, _ = preparation.normalise_pois([source])
        self.assertEqual(len(frame), 2)
        for cell in frame.validation_issues:
            self.assertIn("duplicate:record", json.loads(cell))
            self.assertIn("duplicate:poi_connection_key", json.loads(cell))

    def test_all_types_and_territories_are_preserved(self):
        source = poi()
        source["AddressInfo"].update(Latitude=39.6, Longitude=2.6, StateOrProvince="Illes Balears")
        source["Connections"][0].update(ConnectionTypeID=25, CurrentTypeID=20, PowerKW=3.7)
        frame, _ = preparation.normalise_pois([source])
        self.assertEqual(len(frame), 1)
        self.assertFalse(frame.at[0, "is_mainland"])
        self.assertFalse(frame.at[0, "is_rcsp_candidate"])
        source["AddressInfo"]["Country"]["ISOCode"] = "FR"
        frame, skipped = preparation.normalise_pois([source])
        self.assertTrue(frame.empty)
        self.assertEqual(skipped, {"connexions_pais_no_es": 1})

    def test_access_membership_and_status_are_not_conflated(self):
        for usage, status, public, operative, eligible in [
            (4, 50, True, True, True), (6, 50, False, True, False),
            (7, 50, True, True, False), (1, 30, True, False, False), (1, 75, True, None, None),
        ]:
            with self.subTest(usage=usage, status=status):
                source = poi()
                source.update(UsageTypeID=usage, StatusTypeID=status)
                frame, _ = preparation.normalise_pois([source])
                self.assertEqual(bool(frame.at[0, "is_public"]), public)
                for column, expected in [("is_operational", operative), ("is_public_operational_candidate", eligible)]:
                    if expected is None:
                        self.assertTrue(pd.isna(frame.at[0, column]))
                    else:
                        self.assertEqual(bool(frame.at[0, column]), expected)

    def test_hours_and_invalid_dates_are_preserved(self):
        source = poi()
        source.update(DateLastVerified="bad-date", OpeningHours="09:00-17:00")
        frame, _ = preparation.normalise_pois([source])
        self.assertEqual(frame.at[0, "last_verified_raw"], "bad-date")
        self.assertIsNone(frame.at[0, "last_verified"])
        self.assertEqual(frame.at[0, "opening_hours"], "09:00-17:00")
        self.assertEqual(frame.at[0, "access_comments"], "Open 24 hours")

    def test_summary_matches_inspection_using_same_units(self):
        source = poi()
        source["ID"] = 1
        source["AddressInfo"].update(Latitude=41.4, Longitude=2.17)
        source["Connections"][0].update(ID=2, PowerKW=150)
        frame, skipped = preparation.normalise_pois([source])
        report = preparation.summarise(frame, [source], skipped)
        reference = preparation.inspection.inspect_pois([source], preparation.inspection.parse_date("2026-11-30"))
        self.assertTrue(preparation.crosscheck(report, reference)["coincident"])
        self.assertEqual(report["candidats_tecnics_peninsulars"], {"files": 1, "poi": 1})
        self.assertTrue(report["redistribucio_metadades_completes"])

    def test_uninterpretable_connection_is_counted_without_hiding_missing_objects(self):
        source = poi()
        source["Connections"] = [None, {}, "bad"]
        frame, skipped = preparation.normalise_pois([source])
        self.assertEqual(len(frame), 1)
        self.assertEqual(skipped, {"connexio_no_objecte": 2})


class ExportTests(unittest.TestCase):
    def test_export_nullable_flags_ids_and_attribution_without_overwrite(self):
        source = poi(None)
        frame, _ = preparation.normalise_pois([source], "2026-11-30T16:54:45Z")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chargers.csv"
            preparation.save_chargers(frame, path)
            original = path.read_bytes()
            exported = pd.read_csv(path, dtype={c: "string" for c in preparation.ID_COLUMNS}, keep_default_na=False)
            self.assertEqual(exported.at[0, "poi_id"], "001")
            self.assertEqual(exported.at[0, "connection_id"], "0002")
            self.assertEqual(exported.at[0, "price_usable"], "")
            self.assertEqual(exported.at[0, "provider_license"], "CC BY 4.0")
            self.assertEqual(exported.columns.tolist(), preparation.COLUMNS)
            typed = pd.read_csv(path, dtype={**{c: "string" for c in preparation.ID_COLUMNS},
                                             **{c: "boolean" for c in preparation.BOOLEAN_COLUMNS}})
            self.assertTrue(pd.isna(typed.at[0, "price_usable"]))
            self.assertTrue(typed.at[0, "is_rcsp_candidate"])
            with self.assertRaises(FileExistsError):
                preparation.save_chargers(frame, path)
            self.assertEqual(path.read_bytes(), original)
            preparation.save_chargers(frame, path, overwrite=True)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual([p.name for p in Path(directory).iterdir()], ["chargers.csv"])

    def test_export_rejects_another_csv_name_and_write_failure_cleans_temp(self):
        frame, _ = preparation.normalise_pois([poi()])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                preparation.save_chargers(frame, Path(directory) / "chargers_candidates.csv")
            with patch.object(pd.DataFrame, "to_csv", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    preparation.save_chargers(frame, Path(directory) / "chargers.csv")
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
