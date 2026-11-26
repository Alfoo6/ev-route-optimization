"""Anàlisi descriptiva del CSV; no modifica el fitxer ni descarta registres.

Executa: python scripts/02_analyze_chargers.py
         python scripts/02_analyze_chargers.py --all-hours
"""

import argparse
import csv
from datetime import datetime
import re
import sys
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from charger_data import DATA_PATH, load_chargers


DATE_COLUMN = "FECHA DE ULTIMA MODIFICACION"
INSTALLATION = "COD.INSTALACION"
POWER_LABELS = ["(0, 7.4]", "(7.4, 22]", "(22, 50]", "(50, 150]",
                "(150, 350]", "> 350"]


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


def audit_csv(path=DATA_PATH) -> tuple[int, int]:
    """Recompte independent de registres CSV, incloent camps multilínia."""
    records = blanks = 0
    with path.open(encoding="utf-16-le", newline="") as source:
        reader = csv.reader(source, delimiter=";")
        header = next(reader)
        for row in reader:
            if not row or (len(row) == 1 and not row[0].strip()):
                blanks += 1
                continue
            if len(row) != len(header):
                raise ValueError(
                    f"Registre acabat a la línia {reader.line_num}: "
                    f"{len(row)} camps; se n'esperaven {len(header)}."
                )
            records += 1
    return records, blanks


def power_distribution(df: pd.DataFrame) -> pd.Series:
    power = df["potencia_kw"]
    missing = text_values(df["POTENCIA MAXIMA"]).isna()
    finite = power.notna() & np.isfinite(power)
    bins = pd.cut(power.where(finite & power.gt(0)),
                  [0, 7.4, 22, 50, 150, 350, np.inf], labels=POWER_LABELS)
    counts = bins.value_counts(sort=False).astype("int64")
    return pd.concat([counts, pd.Series({
        "Invàlida: absent": int(missing.sum()),
        "Invàlida: no convertible": int((~missing & power.isna()).sum()),
        "Invàlida: no finita": int((power.notna() & ~np.isfinite(power)).sum()),
        "Invàlida: <= 0": int((finite & power.le(0)).sum()),
    })])


def coordinate_anomalies(df: pd.DataFrame) -> dict[str, pd.Series]:
    lat, lon = df["latitud_num"], df["longitud_num"]
    present = lat.notna() & lon.notna()
    finite = present & np.isfinite(lat) & np.isfinite(lon)
    valid = finite & lat.between(-90, 90) & lon.between(-180, 180)
    # Caixes aproximades: península, Balears, Canàries, Ceuta/Melilla.
    # És un avís geogràfic orientatiu, no una validació de fronteres.
    in_spain = ((lat.between(35.8, 43.9) & lon.between(-9.6, 3.4))
                | (lat.between(38.5, 40.2) & lon.between(1.0, 4.4))
                | (lat.between(27.5, 29.6) & lon.between(-18.3, -13.3))
                | (lat.between(35.1, 36.0) & lon.between(-5.5, -2.8)))
    return {
        "Coordenades absents o no convertibles": ~present,
        "Coordenades no finites": present & ~finite,
        "Fora de rang mundial": finite & ~valid,
        "Latitud o longitud igual a zero (revisar)": finite & (lat.eq(0) | lon.eq(0)),
        "Fora de les caixes aproximades d'Espanya (revisar)": valid & ~in_spain,
    }


def date_anomalies(df: pd.DataFrame, now: pd.Timestamp) -> dict[str, pd.Series]:
    missing = text_values(df[DATE_COLUMN]).isna()
    return {
        "Dates absents": missing,
        "Dates invàlides (dd/mm/aaaa HH:MM:SS)": ~missing & df["data_modificacio"].isna(),
        "Dates futures": df["data_modificacio"].gt(now),
    }


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def print_counts(counts: pd.Series, *, denominator: int | None = None,
                 max_width: int | None = 88) -> None:
    labels = [str(label).replace("\n", " ").replace("\r", " ") for label in counts.index]
    labels = [label if max_width is None or len(label) <= max_width else label[:max_width - 3] + "..."
              for label in labels]
    width = max(map(len, labels), default=0)
    for label, count in zip(labels, counts):
        share = f"  {count / denominator:6.2%}" if denominator else ""
        print(f"  {label:<{width}}  {int(count):>7,}{share}")


def frequencies(values: pd.Series) -> pd.Series:
    # dropna=False manté visibles les dades que falten.
    return text_values(values).fillna("<absent>").value_counts(dropna=False)


def print_anomalies(df: pd.DataFrame, masks: dict[str, pd.Series], columns: list[str]) -> None:
    for label, mask in masks.items():
        mask = mask.fillna(False)
        print(f"  {label}: {int(mask.sum()):,}")
        if mask.any():
            examples = df.loc[mask, [INSTALLATION, *columns]].head(3)
            examples.index = examples.index + 1
            print("    " + examples.to_string(index=True, max_colwidth=32).replace(
                "\n", "\n    "))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-hours", action="store_true",
                        help="Mostra totes les freqüències dels horaris detallats.")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    raw = load_chargers()
    df = prepare_data(raw)
    records, blanks = audit_csv()
    total = len(df)
    print("ANÀLISI DELS PUNTS DE RECÀRREGA")
    print(f"Fitxer: {DATA_PATH}")

    section("1. Registres i identificadors únics")
    print(f"  Registres: {total:,}")
    for column in [INSTALLATION, "ID. PUNTO DE RECARGA", "COD. PUNTO DE RECARGA"]:
        values = text_values(df[column])
        print(f"  {column}: {values.nunique():,} únics; {values.isna().sum():,} absents")
    print("  Cada fila descriu un connector; els recomptes de punts depenen de l'identificador.")

    section("2. Distribució de potències (kW; tots els registres)")
    print_counts(power_distribution(df), denominator=total)

    section("3. Connectors i tipus de càrrega (per registre)")
    print_counts(frequencies(df["TIPO CONECTOR"]), denominator=total)
    print("  Tipus de càrrega originals:")
    charge = text_values(df["TIPO DE CARGA"])
    print_counts(frequencies(charge), denominator=total)
    ac_dc = charge.replace({"AC_1_PHASE": "AC", "AC_3_PHASE": "AC"})
    print("  Resum AC/DC (altres valors es conserven):")
    print_counts(frequencies(ac_dc), denominator=total)

    section("4. Instal·lacions úniques per territori")
    geography = df[[INSTALLATION, "COMUNIDAD AUTONOMA", "PROVINCIA"]].copy()
    for column in geography:
        geography[column] = text_values(geography[column])
    for column in ["COMUNIDAD AUTONOMA", "PROVINCIA"]:
        print(f"  {column}:")
        counts = geography.groupby(column, dropna=False)[INSTALLATION].nunique().sort_values(ascending=False)
        print_counts(counts.rename(index={pd.NA: "<absent>"}))
    print("  Un codi pot comptar en més d'un territori si les dades són inconsistents.")

    section("5. Accessibilitat i horaris (per registre)")
    for column in ["ACCESIBILIDAD", "TIPO HORARIO APERTURA"]:
        print(f"  {column}:")
        print_counts(frequencies(df[column]), denominator=total)
    hours = frequencies(df["HORARIO APERTURA"])
    shown = hours if args.all_hours else hours.head(8)
    print(f"  HORARIO APERTURA: {len(hours):,} valors, incloent absents; "
          f"es mostren {'tots' if args.all_hours else 'els 8 més freqüents'}.")
    print_counts(shown, denominator=total, max_width=None if args.all_hours else 88)
    if len(shown) < len(hours):
        print(f"  Resta: {int(hours.iloc[len(shown):].sum()):,} registres en "
              f"{len(hours) - len(shown):,} valors. Usa --all-hours per veure'ls tots.")

    section("6. Anomalies (no s'elimina cap fila; avisos poden solapar-se)")
    print("  Exemples: màxim 3 per avís; índex = registre de dades (1 és el primer).")
    print_anomalies(df, coordinate_anomalies(df), ["LATITUD", "LONGITUD"])
    power = df["potencia_kw"]
    finite = power.notna() & np.isfinite(power)
    print_anomalies(df, {
        "Potències absents o no convertibles": power.isna(),
        "Potències no finites": power.notna() & ~np.isfinite(power),
        "Potències <= 0": finite & power.le(0),
        "Potències > 1000 kW (llindar orientatiu; revisar)": finite & power.gt(1000),
    }, ["POTENCIA MAXIMA"])
    now = pd.Timestamp(datetime.now(ZoneInfo("Europe/Madrid"))).tz_localize(None)
    print(f"  Referència de dates futures: {now:%d/%m/%Y %H:%M:%S} (Europe/Madrid).")
    print_anomalies(df, date_anomalies(df, now), [DATE_COLUMN])
    dates = df["data_modificacio"].dropna()
    if not dates.empty:
        print(f"  Interval de dates vàlides: {dates.min():%d/%m/%Y %H:%M:%S} — "
              f"{dates.max():%d/%m/%Y %H:%M:%S}")
    for column in ["COMUNIDAD AUTONOMA", "PROVINCIA"]:
        conflicts = geography.groupby(INSTALLATION)[column].nunique().gt(1).sum()
        print(f"  Instal·lacions amb múltiples valors de {column}: {conflicts:,}")

    section("Comprovació de la lectura de 01_inspect_data.py")
    print("  01 i 02 comparteixen load_chargers(); les files malformades generen error.")
    print(f"  Recompte independent amb csv.reader: {records:,}; lectura pandas: {total:,}.")
    print(f"  Files en blanc ignorades per pandas (no són registres): {blanks:,}.")
    if total != records:
        raise RuntimeError(f"Discrepància de lectura: CSV={records}, pandas={total}.")
    print("  Coincideixen: 01_inspect_data.py no descarta cap registre de dades.")
    print("  Les conversions afegeixen columnes en memòria; el CSV original no es modifica.")


if __name__ == "__main__":
    main()
