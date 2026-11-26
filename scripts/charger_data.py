"""Lectura i conversions compartides, sense modificar ni eliminar registres."""

from pathlib import Path
import re

import pandas as pd


DATA_PATH = Path(__file__).resolve().parents[1] / "data/raw/chargers_spain.csv"
DATE_COLUMN = "FECHA DE ULTIMA MODIFICACION"
INSTALLATION = "COD.INSTALACION"


def load_chargers(path: Path = DATA_PATH) -> pd.DataFrame:
    # L'export és UTF-16 little-endian sense BOM. Les files malformades
    # produeixen un error: no fem servir on_bad_lines="skip" ni filtrem files.
    return pd.read_csv(path, sep=";", encoding="utf-16-le", low_memory=False)


def text_values(values: pd.Series) -> pd.Series:
    """Treu només espais externs i l'embolcall literal d'Excel =\"...\"."""
    return (values.astype("string").str.strip()
            .str.replace(r'^="(.*)"$', r'\1', regex=True).str.strip()
            .replace("", pd.NA))


def numeric_values(values: pd.Series, *, power: bool = False) -> pd.Series:
    text = text_values(values)
    if power:
        # Una unitat desconeguda no es converteix silenciosament a kW.
        text = text.str.replace(r"\s*kW$", "", regex=True, flags=re.IGNORECASE).str.strip()
    return pd.to_numeric(text.str.replace(",", ".", regex=False), errors="coerce")


def prepare_data(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["latitud_num"] = numeric_values(df["LATITUD"])
    df["longitud_num"] = numeric_values(df["LONGITUD"])
    df["potencia_kw"] = numeric_values(df["POTENCIA MAXIMA"], power=True)
    df["data_modificacio"] = pd.to_datetime(
        text_values(df[DATE_COLUMN]), format="%d/%m/%Y %H:%M:%S", errors="coerce"
    )
    return df
