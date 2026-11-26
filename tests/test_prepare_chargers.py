"""Filtres de candidats i recomptes amb dades sintètiques, sense tocar l'original."""

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("prepare_chargers", SCRIPTS / "03_prepare_chargers.py")
preparation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preparation)


def raw_frame(*changes):
    rows = []
    for index, change in enumerate(changes):
        row = {
            "COD.INSTALACION": f"{index:03}",
            "ID. PUNTO DE RECARGA": f"point-{index}",
            "COD. PUNTO DE RECARGA": f"code-{index}",
            "ID. CONECTOR": "1", "COD.OPERADOR": "operator-1",
            "NOMBRE INSTALACION": "Estació de prova",
            "COMUNIDAD AUTONOMA": "Cataluña", "PROVINCIA": "Barcelona",
            "MUNICIPIO": "Barcelona", "LATITUD": '="41.4000000"',
            "LONGITUD": '="2.1700000"', "POTENCIA MAXIMA": "150,00 kW",
            "TIPO CONECTOR": "IEC_62196_T2_COMBO", "TIPO DE CARGA": "DC",
            "ACCESIBILIDAD": "NODISPONIBLE", "TIPO HORARIO APERTURA": "24/7",
            "HORARIO APERTURA": pd.NA,
            preparation.DATE_COLUMN: "04/07/2023 9:35:26",
        }
        row.update(change)
        rows.append(row)
    return pd.DataFrame(rows)


def select(raw):
    return preparation.prepare_candidates(preparation.prepare_data(raw))


class PreparationTests(unittest.TestCase):
    def test_inclusive_power_limits_and_final_uses_50_not_150(self):
        raw = raw_frame(*[{"POTENCIA MAXIMA": value} for value in
                          ["49,99 kW", "50,00 kW", "149,99 kW", "150,00 kW", "150,01 kW"]])
        candidates, stages, exclusions = select(raw)
        self.assertEqual(stages.loc["DC + CCS2 >= 50 kW"].tolist(), [4, 4, 4])
        self.assertEqual(stages.loc["DC + CCS2 >= 150 kW"].tolist(), [2, 2, 2])
        self.assertEqual(candidates["potencia_kw"].tolist(), [50, 149.99, 150, 150.01])
        self.assertEqual(int(exclusions.sum()) + len(candidates), len(raw))

    def test_territories_and_coordinates_both_determine_mainland(self):
        raw = raw_frame(
            {},
            *[{"COMUNIDAD AUTONOMA": community, "PROVINCIA": province}
              for community, province in [("Balears, Illes", "Balears, Illes"),
                                          ("Canarias", "Palmas, Las"),
                                          ("Ceuta", "Ceuta"), ("Melilla", "Melilla")]],
            {"PROVINCIA": "Santa Cruz de Tenerife"},
            {"LATITUD": "39.5948", "LONGITUD": "2.63586"},
            {"LATITUD": "28.1", "LONGITUD": "-15.4"},
            {"LATITUD": "35.89", "LONGITUD": "-5.32"},
            {"LATITUD": "48.85", "LONGITUD": "2.35"},
            {"COMUNIDAD AUTONOMA": pd.NA},
            {"PROVINCIA": pd.NA},
            {"COMUNIDAD AUTONOMA": "Desconeguda"},
            {"COMUNIDAD AUTONOMA": "  CATALUÑA  ", "LONGITUD": "0"},
        )
        candidates, stages, exclusions = select(raw)
        self.assertEqual(candidates.index.tolist(), [0, 13])
        self.assertEqual(stages.loc["Vàlids peninsulars", "Connectors (files)"], 2)
        self.assertEqual(int(exclusions.sum()) + len(candidates), len(raw))

    def test_numeric_invalid_rows_are_counted_once_in_exclusions(self):
        changes = [{"LATITUD": value} for value in [pd.NA, "error", "inf", "91"]]
        changes += [{"LONGITUD": "181"}]
        changes += [{"POTENCIA MAXIMA": value} for value in [pd.NA, "error", "inf kW", "0 kW", "-1 kW"]]
        changes += [{"LATITUD": "error", "POTENCIA MAXIMA": "error"}]
        raw = raw_frame(*changes)
        candidates, stages, exclusions = select(raw)
        self.assertTrue(candidates.empty)
        self.assertEqual(exclusions.iloc[0], 11)
        self.assertEqual(stages.loc["Coordenades i potències vàlides", "Connectors (files)"], 0)
        self.assertEqual(exclusions.sum(), len(raw))

    def test_dc_ccs2_access_and_dates_are_independent_filters(self):
        raw = raw_frame(
            {"TIPO DE CARGA": "AC_3_PHASE"},
            {"TIPO CONECTOR": "CHADEMO"},
            {"ACCESIBILIDAD": " NO "},
            {"ACCESIBILIDAD": "SI"},
            {"ACCESIBILIDAD": "NODISPONIBLE", preparation.DATE_COLUMN: "01/01/2000 00:00:00"},
            {"ACCESIBILIDAD": pd.NA, preparation.DATE_COLUMN: "invàlida"},
            {"ACCESIBILIDAD": "Altres", preparation.DATE_COLUMN: "01/01/2099 00:00:00"},
        )
        candidates, stages, exclusions = select(raw)
        self.assertEqual(stages.loc["DC", "Connectors (files)"], 6)
        self.assertEqual(stages.loc["DC + CCS2", "Connectors (files)"], 5)
        self.assertEqual(candidates.index.tolist(), [3, 4, 5, 6])
        self.assertEqual(candidates["accessibilitat_desconeguda"].tolist(), [False, True, True, True])
        self.assertEqual(candidates.loc[4, "ACCESIBILIDAD"], "NODISPONIBLE")
        self.assertEqual(candidates.loc[4, preparation.DATE_COLUMN], "01/01/2000 00:00:00")
        self.assertEqual(candidates.loc[5, preparation.DATE_COLUMN], "invàlida")
        self.assertEqual(int(exclusions.sum()) + len(candidates), len(raw))

    def test_identifier_counts_and_multiple_connector_coordinate_statistics(self):
        raw = raw_frame(
            {},
            {"COD.INSTALACION": "000", "ID. PUNTO DE RECARGA": "point-0",
             "COD. PUNTO DE RECARGA": "code-0", "ID. CONECTOR": "2"},
            {"COD.INSTALACION": "000", "LATITUD": "41.41"},
            {},
        )
        raw = pd.concat([raw, raw.iloc[[0]]], ignore_index=True)
        original = raw.copy(deep=True)
        candidates, stages, _ = select(raw)
        pd.testing.assert_frame_equal(raw, original)
        self.assertEqual(stages.loc["Final: >= 50 kW i accés != NO"].tolist(), [5, 3, 2])
        self.assertEqual(len(candidates), 5)  # La fila duplicada es conserva.
        distribution, details = preparation.installation_details(candidates)
        self.assertEqual(distribution["Cataluña"], 2)
        self.assertEqual(details.tolist(), [1, 1])
        _, single_details = preparation.installation_details(candidates.iloc[[0, 4]])
        self.assertEqual(single_details.tolist(), [0, 0])

    def test_missing_identifiers_are_not_counted_as_unique_installations(self):
        raw = raw_frame({}, {"COD.INSTALACION": pd.NA, "ID. PUNTO DE RECARGA": pd.NA})
        candidates, stages, _ = select(raw)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(stages.loc["Final: >= 50 kW i accés != NO"].tolist(), [2, 1, 1])

    def test_export_keeps_identifiers_original_metadata_and_numeric_coordinates(self):
        raw = raw_frame({"POTENCIA MAXIMA": "50,00 kW"})
        candidates, _, _ = select(raw)
        for column in ["COD.INSTALACION", "NOMBRE INSTALACION", "ACCESIBILIDAD",
                       "TIPO HORARIO APERTURA", preparation.DATE_COLUMN]:
            self.assertEqual(candidates.loc[0, column], raw.loc[0, column])
        self.assertAlmostEqual(candidates.loc[0, "latitud_num"], 41.4)
        self.assertAlmostEqual(candidates.loc[0, "longitud_num"], 2.17)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "processed/chargers_candidates.csv"
            preparation.save_candidates(candidates, path)
            exported = pd.read_csv(path, dtype={"COD.INSTALACION": "string"})
            self.assertEqual(exported.loc[0, "COD.INSTALACION"], "000")
            self.assertEqual(exported.loc[0, "potencia_kw"], 50)
            self.assertEqual(exported.columns.tolist(), preparation.OUTPUT_COLUMNS)

    def test_no_candidates_still_produces_a_valid_csv_and_summary(self):
        candidates, _, _ = select(raw_frame({"ACCESIBILIDAD": "NO"}))
        distribution, details = preparation.installation_details(candidates)
        self.assertTrue(distribution.empty)
        self.assertEqual(details.tolist(), [0, 0])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.csv"
            preparation.save_candidates(candidates, path)
            exported = pd.read_csv(path)
            self.assertTrue(exported.empty)
            self.assertEqual(exported.columns.tolist(), preparation.OUTPUT_COLUMNS)


if __name__ == "__main__":
    unittest.main()
