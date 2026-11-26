"""Lectura compartida del CSV original, sense netejar ni eliminar registres."""

from pathlib import Path

import pandas as pd


DATA_PATH = Path(__file__).resolve().parents[1] / "data/raw/chargers_spain.csv"


def load_chargers(path: Path = DATA_PATH) -> pd.DataFrame:
    # L'export és UTF-16 little-endian sense BOM. Les files malformades
    # produeixen un error: no fem servir on_bad_lines="skip" ni filtrem files.
    return pd.read_csv(path, sep=";", encoding="utf-16-le", low_memory=False)
