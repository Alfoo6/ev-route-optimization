"""Integritat, tarifes i candidats amb dades sintètiques i només fitxers temporals."""

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlencode


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("inspect_openchargemap", SCRIPTS / "05_inspect_openchargemap.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def poi(identifier=1, price=None, **changes):
    result = {
        "ID": identifier, "UsageCost": price,
        "AddressInfo": {"Latitude": 41.4, "Longitude": 2.17, "StateOrProvince": "Catalunya", "Postcode": "08001"},
        "Connections": [{"ID": identifier, "ConnectionTypeID": 33, "CurrentTypeID": 30,
                         "PowerKW": 50, "StatusTypeID": 50}],
        "StatusTypeID": 50, "UsageTypeID": 1,
        "DateLastVerified": "2026-11-01T00:00:00Z",
    }
    result.update(changes)
    return result


class PriceTests(unittest.TestCase):
    def test_single_explicit_rate_with_decimal_and_currency_variants(self):
        for text in ["0,39€/kWh", " €0.39/kWh ", "0.39 EUR/kWh", "0,39 euros por kWh"]:
            with self.subTest(text=text):
                value = audit.classify_price(text)
                self.assertEqual(value["tarifa_plana_eur_kwh"], 0.39)
                self.assertEqual(value["categoria"], "eur_kwh")

    def test_dc_ac_pair_preserves_applicability(self):
        for text in ["0,50€/kWh DC - 0,30€/kWh AC", "0.30€/kWh AC / 0.50€/kWh DC"]:
            with self.subTest(text=text):
                value = audit.classify_price(text)
                self.assertEqual(value["categoria"], "multiples_components")
                self.assertEqual(value["tarifa_dc_eur_kwh"], 0.5)
                self.assertEqual(value["tarifa_ac_eur_kwh"], 0.3)
                self.assertIsNone(value["tarifa_plana_eur_kwh"])

    def test_ac_only_does_not_supply_a_dc_price(self):
        value = audit.classify_price("0,39€/kWh AC")
        self.assertTrue(value["eur_kwh_extret_fiable"])
        self.assertFalse(value["cost_dc_simple_utilitzable"])

    def test_no_implicit_units_rates_or_corrections(self):
        for text in [None, "", " ", "0", "0.39", "€0.39", "0,39€/kW", "0,39€/Wh", "0'20€/kWh", "65cts kw"]:
            with self.subTest(text=text):
                value = audit.classify_price(text)
                self.assertFalse(value["eur_kwh_extret_fiable"])
                self.assertFalse(value["cost_dc_simple_utilitzable"])

    def test_conditional_or_multicomponent_tariffs_are_not_flat_costs(self):
        for text in [
            "0,39€/kWh + parking fee", "0,42€/kWh (0,05€/min parked without charging)",
            "0,40€/kWh >60kW", "from 0.39€/kWh", "0,39€/kWh (members only)",
            "0.30-0.50€/kWh", "0.50€/kWh DC - 0.30€/kWh AC + parking",
        ]:
            with self.subTest(text=text):
                self.assertFalse(audit.classify_price(text)["eur_kwh_extret_fiable"])

    def test_declared_free_is_distinct_from_missing_and_conditional_free(self):
        for text in ["free", "Free", "Gratis/Free"]:
            self.assertTrue(audit.classify_price(text)["gratuit_sense_condicions_al_text"])
        for text in ["Free for clients", "Free first hour", "free charging + parking fee", "free parking"]:
            self.assertFalse(audit.classify_price(text)["cost_dc_simple_utilitzable"])
        self.assertEqual(audit.classify_price("€0/kWh")["tarifa_dc_eur_kwh"], 0)

    def test_categories_and_plausibility_guard(self):
        cases = {"0.05€/min": "per_minut", "15€/charge": "per_sessio", "see app": "informacio_generica",
                 "?": "desconegut", "1€/hour": "altres", "free": "gratuit"}
        for text, category in cases.items():
            self.assertEqual(audit.classify_price(text)["categoria"], category)
        self.assertFalse(audit.classify_price("100€/kWh")["eur_kwh_extret_fiable"])


class DownloadIntegrityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ev-ocm-audit-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def fixture(self, pages):
        manifest = {"countrycode": "ES", "page_size": 1000, "http_requests": len(pages),
                    "terminal_empty_page": True, "total_unique_pois": sum(map(len, pages)), "pages": []}
        cursor = 0
        for index, page in enumerate(pages, 1):
            name = f"page_{index:04d}.json"
            body = json.dumps(page).encode()
            (self.root / name).write_bytes(body)
            ids = [p["ID"] for p in page]
            query = urlencode({"countrycode": "ES", "sortby": "id_asc", "greaterthanid": cursor,
                               "maxresults": 1000, "compact": "false", "verbose": "true"})
            manifest["pages"].append({"file": name, "url": f"https://api.openchargemap.io/v3/poi/?{query}",
                "records": len(page), "first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None,
                "sha256": hashlib.sha256(body).hexdigest()})
            if ids:
                cursor = ids[-1]
        self.save(manifest)
        return manifest

    def save(self, manifest):
        (self.root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_valid_download_counts_and_does_not_modify_files(self):
        self.fixture([[poi(1), poi(2)], [poi(4)], []])
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        pois, _, result = audit.load_download(self.root)
        self.assertEqual(len(pois), 3)
        self.assertEqual(result["hashes_correctes"], 3)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_changed_payload_is_rejected(self):
        self.fixture([[poi()], []])
        (self.root / "page_0001.json").write_bytes(b"[]")
        with self.assertRaisesRegex(audit.AuditError, "SHA-256"):
            audit.load_download(self.root)

    def test_duplicates_between_batches_are_rejected(self):
        self.fixture([[poi(1)], [poi(1)], []])
        with self.assertRaisesRegex(audit.AuditError, "duplicats"):
            audit.load_download(self.root)

    def test_inconsistent_total_or_missing_terminal_page_is_rejected(self):
        manifest = self.fixture([[poi()], []])
        manifest["total_unique_pois"] = 99
        self.save(manifest)
        with self.assertRaisesRegex(audit.AuditError, "Total"):
            audit.load_download(self.root)
        manifest["total_unique_pois"] = 1
        manifest["terminal_empty_page"] = False
        self.save(manifest)
        with self.assertRaisesRegex(audit.AuditError, "buit terminal"):
            audit.load_download(self.root)

    def test_extra_file_and_path_traversal_are_rejected(self):
        manifest = self.fixture([[poi()], []])
        (self.root / "page_9999.json").write_bytes(b"[]")
        with self.assertRaisesRegex(audit.AuditError, "presents"):
            audit.load_download(self.root)
        manifest["pages"][0]["file"] = "../page_0001.json"
        self.save(manifest)
        with self.assertRaisesRegex(audit.AuditError, "Inventari"):
            audit.load_download(self.root)


class CandidateTests(unittest.TestCase):
    def test_filters_apply_to_the_same_connection(self):
        row = poi()
        row["Connections"] = [{"ConnectionTypeID": 33, "CurrentTypeID": 20, "PowerKW": 150},
                              {"ConnectionTypeID": 2, "CurrentTypeID": 30, "PowerKW": 150}]
        self.assertFalse(any(audit.connection_candidate(c) for c in row["Connections"]))
        self.assertTrue(audit.connection_candidate(poi()["Connections"][0]))
        self.assertFalse(audit.connection_candidate({"ConnectionTypeID": 33, "CurrentTypeID": 30, "PowerKW": 49.99}))

    def test_approximate_mainland_and_territory_provenance(self):
        row = poi()
        self.assertTrue(audit.geography(row)["peninsular_aproximat"])
        row["AddressInfo"]["StateOrProvince"] = None
        self.assertEqual(audit.geography(row)["font_regio"], "codi_postal_inferit")
        row["AddressInfo"].update(Latitude=39.6, Longitude=2.6, Postcode="07001")
        self.assertFalse(audit.geography(row)["peninsular_aproximat"])
        row["AddressInfo"]["Latitude"] = float("nan")
        self.assertFalse(audit.geography(row)["coordenades_valides"])

    def test_summary_denominators_status_prices_and_connection_quantities(self):
        rows = [poi(1, "0,50€/kWh DC - 0,30€/kWh AC"), poi(2, "Free for clients"),
                poi(3, None, StatusTypeID=150), poi(4, "free", UsageTypeID=6)]
        rows[0]["Connections"][0]["Quantity"] = 4
        report = audit.inspect_pois(rows, datetime(2026, 11, 30, tzinfo=timezone.utc))
        self.assertEqual(report["estructura"]["entrades_connections"], 4)
        self.assertEqual(report["estructura"]["suma_quantity_informada_no_equival_a_carregadors"], 4)
        self.assertEqual(sum(report["preus"]["categories"].values()), 4)
        self.assertEqual(report["preus"]["percent_eur_kwh_fiable_sobre_tots"], 25)
        self.assertEqual(report["rcsp"]["candidats_tecnics"]["poi"], 4)
        self.assertEqual(report["rcsp"]["candidats_publics_operatius"]["poi"], 2)
        self.assertEqual(report["rcsp"]["candidats_publics_operatius"]["eur_kwh_dc_fiable"], 1)

    def test_age_reference_is_reproducible_and_does_not_validate_tariff_date(self):
        reference = datetime(2026, 11, 30, tzinfo=timezone.utc)
        result = audit.date_summary(["2024-01-01T00:00:00Z", "2027-01-01", None, "bad"], reference)
        self.assertEqual((result["mes_365_dies"], result["futures"], result["absents"], result["invalides"]), (1, 1, 1, 1))


if __name__ == "__main__":
    unittest.main()
