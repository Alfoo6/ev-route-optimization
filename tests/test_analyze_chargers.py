"""Casos límit de conversió i recompte; només utilitzen dades sintètiques."""

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("analyze_chargers", SCRIPTS / "02_analyze_chargers.py")
analysis = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analysis)


def frame(powers):
    size = len(powers)
    return pd.DataFrame({
        "COD.INSTALACION": ["001"] * size,
        "LATITUD": ['="39.5948000"'] * size,
        "LONGITUD": ['="2.6358600"'] * size,
        "POTENCIA MAXIMA": powers,
        analysis.DATE_COLUMN: ["20/11/2026 9:35:26"] * size,
    })


class AnalysisTests(unittest.TestCase):
    def test_conversion_preserves_originals_and_records(self):
        raw = frame(["350,00 kW", '="7,40 kW"', "error"])
        original = raw.copy(deep=True)
        result = analysis.prepare_data(raw)
        pd.testing.assert_frame_equal(raw, original)
        pd.testing.assert_frame_equal(result[raw.columns], original)
        self.assertEqual(len(result), 3)
        self.assertAlmostEqual(result.loc[0, "latitud_num"], 39.5948)
        self.assertAlmostEqual(result.loc[0, "longitud_num"], 2.63586)
        self.assertEqual(result.loc[0, "potencia_kw"], 350)
        self.assertEqual(result.loc[1, "potencia_kw"], 7.4)
        self.assertTrue(pd.isna(result.loc[2, "potencia_kw"]))

    def test_power_bins_include_all_invalid_values_and_boundaries(self):
        raw = frame(["0 kW", "-1 kW", "inf kW", "bad", pd.NA,
                     "7,40 kW", "22 kW", "50 kW", "150 kW", "350 kW", "351 kW", "1 MW"])
        counts = analysis.power_distribution(analysis.prepare_data(raw))
        self.assertEqual(counts.sum(), len(raw))
        self.assertEqual(counts.loc[analysis.POWER_LABELS].tolist(), [1] * 6)
        self.assertEqual(counts["Invàlida: absent"], 1)
        self.assertEqual(counts["Invàlida: no convertible"], 2)
        self.assertEqual(counts["Invàlida: no finita"], 1)
        self.assertEqual(counts["Invàlida: <= 0"], 2)

    def test_coordinates_distinguish_errors_and_geographic_warnings(self):
        raw = frame(["22 kW"] * 8)
        raw["LATITUD"] = ['="39.5948000"', "bad", "91", "inf", "0", "48.85", "28.1", "35.3"]
        raw["LONGITUD"] = ["2.63586", "2", "2", "2", "2", "2.35", "-15.4", "-2.9"]
        masks = list(analysis.coordinate_anomalies(analysis.prepare_data(raw)).values())
        self.assertEqual([int(mask.sum()) for mask in masks], [1, 1, 1, 1, 2])
        self.assertFalse(any(mask.iloc[0] or mask.iloc[6] or mask.iloc[7] for mask in masks))

    def test_dates_use_day_first_and_flag_missing_invalid_and_future(self):
        raw = frame(["22 kW"] * 5)
        raw[analysis.DATE_COLUMN] = ["04/07/2023 9:35:26", "31/02/2026 12:00:00",
                                     pd.NA, "27/11/2026 00:00:00", "26/11/2026 12:00:00"]
        result = analysis.prepare_data(raw)
        self.assertEqual(result.loc[0, "data_modificacio"], pd.Timestamp("2023-07-04 09:35:26"))
        masks = analysis.date_anomalies(result, pd.Timestamp("2026-11-26 12:00:00"))
        self.assertEqual([int(mask.sum()) for mask in masks.values()], [1, 1, 1])

    def test_csv_audit_counts_multiline_records_and_blank_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.csv"
            path.write_text('a;b\n"multi\nline";2\n\n3;4\n', encoding="utf-16-le")
            self.assertEqual(analysis.audit_csv(path), (2, 1))
            path.write_text("a;b\n1;2;3\n", encoding="utf-16-le")
            with self.assertRaises(ValueError):
                analysis.audit_csv(path)


if __name__ == "__main__":
    unittest.main()
