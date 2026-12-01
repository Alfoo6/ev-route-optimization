"""Descarrega el fallback de Canada i normalitza vehicles BEV i PHEV."""

import argparse
from io import BytesIO
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.request import Request, urlopen

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
OUTPUT_PATH = ROOT / "data" / "processed" / "e_cars.csv"
TIMEOUT_SECONDS = 60

SOURCES = {
    "BEV": {
        "filename": "026e45b4-eb63-451f-b34f-d9308ea3a3d9.csv",
        "url": (
            "https://open.canada.ca/data/dataset/98f1a129-f628-4ce4-b24d-6f16bf24dd64/"
            "resource/026e45b4-eb63-451f-b34f-d9308ea3a3d9/download/"
            "my2012-2026-battery-electric-vehicles.csv"
        ),
        "columns": {
            "Model year", "Make", "Model", "Vehicle class", "Motor (kW)",
            "Transmission", "Fuel type", "City (kWh/100 km)",
            "Highway (kWh/100 km)", "Combined (kWh/100 km)",
            "City (Le/100 km)", "Highway (Le/100 km)",
            "Combined (Le/100 km)", "Range (km)", "CO2 emissions (g/km)",
            "CO2 rating", "Smog rating", "Recharge time (h)",
        },
    },
    "PHEV": {
        "filename": "8812228b-a6aa-4303-b3d0-66489225120d.csv",
        "url": (
            "https://open.canada.ca/data/dataset/98f1a129-f628-4ce4-b24d-6f16bf24dd64/"
            "resource/8812228b-a6aa-4303-b3d0-66489225120d/download/"
            "my2012-2026-plug-in-hybrid-electric-vehicles.csv"
        ),
        "columns": {
            "Model year", "Make", "Model", "Vehicle class", "Motor (kW)",
            "Engine size (L)", "Cylinders", "Transmission", "Fuel type 1",
            "Combined Le/100 km", "Range 1 (km)", "Recharge time (h)",
            "Fuel type 2", "City (L/100 km)", "Highway (L/100 km)",
            "Combined (L/100 km)", "Range 2 (km)", "CO2 emissions (g/km)",
            "CO2 rating", "Smog rating",
        },
    },
}

OUTPUT_COLUMNS = [
    "model_year", "make", "model", "vehicle_class", "propulsion_type",
    "motor_kw", "engine_size_l", "cylinders", "transmission", "fuel_type_1",
    "fuel_type_2", "city_consumption_kwh_100km",
    "highway_consumption_kwh_100km", "combined_consumption_kwh_100km",
    "combined_consumption_le_100km", "city_consumption_l_100km",
    "highway_consumption_l_100km", "combined_consumption_l_100km",
    "electric_range_km", "fuel_range_km", "recharge_time_h",
    "co2_emissions_g_km", "co2_rating", "smog_rating", "source_url",
]
INTEGER_COLUMNS = ["model_year", "cylinders"]
TEXT_COLUMNS = [
    "make", "model", "vehicle_class", "propulsion_type", "transmission",
    "fuel_type_1", "fuel_type_2", "co2_rating", "smog_rating", "source_url",
]


class VehicleDataError(ValueError):
    """Error de format o qualitat de les dades de vehicles."""


def _validate_csv(payload: bytes, source: dict) -> None:
    try:
        header = pd.read_csv(BytesIO(payload), encoding="utf-8-sig", nrows=0)
    except (UnicodeError, pd.errors.ParserError, ValueError):
        raise VehicleDataError("La resposta descarregada no és un CSV UTF-8 vàlid.") from None
    missing = source["columns"].difference(header.columns)
    if missing:
        raise VehicleDataError(
            "El CSV descarregat no té les columnes esperades: "
            + ", ".join(sorted(missing))
        )


def _read_csv(path: Path, source: dict) -> pd.DataFrame:
    try:
        frame = pd.read_csv(path, encoding="utf-8-sig", dtype="string", keep_default_na=False)
    except (UnicodeError, pd.errors.ParserError, ValueError):
        raise VehicleDataError(f"CSV invàlid: {path.name}.") from None
    missing = source["columns"].difference(frame.columns)
    if missing:
        raise VehicleDataError(
            f"{path.name} no té les columnes esperades: " + ", ".join(sorted(missing))
        )
    if frame.empty:
        raise VehicleDataError(f"El CSV no conté vehicles: {path.name}.")
    return frame


def download_source(destination: Path, source: dict, *, timeout: float = TIMEOUT_SECONDS) -> bool:
    """Descarrega i valida un CSV només si encara no existeix; retorna si l'ha creat."""
    if destination.exists():
        return False
    request = Request(
        source["url"],
        headers={"User-Agent": "ev-route-optimization/1.0", "Accept": "text/csv"},
    )
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()
    if not payload:
        raise VehicleDataError(f"Open Canada ha retornat un fitxer buit per a {destination.name}.")
    _validate_csv(payload, source)

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{destination.name}-", suffix=".tmp",
            dir=destination.parent, delete=False,
        ) as temporary:
            temporary.write(payload)
            temporary_path = Path(temporary.name)
        temporary_path.rename(destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
    return True


def ensure_raw_sources(raw_dir: Path = RAW_DIR) -> dict[str, Path]:
    """Utilitza els CSV locals i baixa de Open Canada només els que falten."""
    paths = {}
    for kind, source in SOURCES.items():
        path = raw_dir / source["filename"]
        download_source(path, source)
        paths[kind] = path
    return paths


def _clean_text(values: pd.Series) -> pd.Series:
    text = values.astype("string").str.strip()
    return text.mask(text.str.casefold().isin({"", "n/a", "na", "not available"}), pd.NA)


def _numeric(frame: pd.DataFrame, column: str, *, leading: bool = False) -> pd.Series:
    if column not in frame:
        return pd.Series(pd.NA, index=frame.index, dtype="Float64")
    text = _clean_text(frame[column])
    if leading:
        parsed = text.str.extract(r"^\s*([-+]?\d+(?:[.,]\d+)?)", expand=False)
        invalid = text.notna() & parsed.isna()
        text = parsed
    else:
        invalid = pd.Series(False, index=frame.index)
    numbers = pd.to_numeric(text.str.replace(",", ".", regex=False), errors="coerce")
    invalid |= text.notna() & numbers.isna()
    if invalid.any():
        examples = ", ".join(repr(value) for value in text[invalid].head(3).tolist())
        raise VehicleDataError(f"Valor numèric invàlid a «{column}»: {examples}.")
    return numbers.astype("Float64")


def _electric_consumption_from_hybrid(values: pd.Series) -> pd.Series:
    text = _clean_text(values)
    parsed = text.str.extract(
        r"\(\s*(\d+(?:[.,]\d+)?)\s*kwh\s*/\s*100\s*km\s*\)",
        flags=re.IGNORECASE,
        expand=False,
    )
    return pd.to_numeric(parsed.str.replace(",", ".", regex=False), errors="coerce").astype("Float64")


def _vehicle_text(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series(pd.NA, index=frame.index, dtype="string")
    return _clean_text(frame[column])


def prepare_vehicles(bev: pd.DataFrame, phev: pd.DataFrame) -> pd.DataFrame:
    """Retorna una taula comuna; no elimina registres ni modifica els originals."""
    for frame, kind in ((bev, "BEV"), (phev, "PHEV")):
        missing = SOURCES[kind]["columns"].difference(frame.columns)
        if missing:
            raise VehicleDataError(
                f"Falten columnes a les dades {kind}: " + ", ".join(sorted(missing))
            )
        if frame.empty:
            raise VehicleDataError(f"Les dades {kind} no contenen vehicles.")

    electric_use = _electric_consumption_from_hybrid(phev["Combined Le/100 km"])
    bev_rows = pd.DataFrame({
        "model_year": _numeric(bev, "Model year").astype("Int64"),
        "make": _vehicle_text(bev, "Make"),
        "model": _vehicle_text(bev, "Model"),
        "vehicle_class": _vehicle_text(bev, "Vehicle class"),
        "propulsion_type": "BEV",
        "motor_kw": _numeric(bev, "Motor (kW)"),
        "engine_size_l": pd.NA,
        "cylinders": pd.NA,
        "transmission": _vehicle_text(bev, "Transmission"),
        "fuel_type_1": _vehicle_text(bev, "Fuel type"),
        "fuel_type_2": pd.NA,
        "city_consumption_kwh_100km": _numeric(bev, "City (kWh/100 km)"),
        "highway_consumption_kwh_100km": _numeric(bev, "Highway (kWh/100 km)"),
        "combined_consumption_kwh_100km": _numeric(bev, "Combined (kWh/100 km)"),
        "combined_consumption_le_100km": _numeric(bev, "Combined (Le/100 km)"),
        "city_consumption_l_100km": pd.NA,
        "highway_consumption_l_100km": pd.NA,
        "combined_consumption_l_100km": pd.NA,
        "electric_range_km": _numeric(bev, "Range (km)"),
        "fuel_range_km": pd.NA,
        "recharge_time_h": _numeric(bev, "Recharge time (h)"),
        "co2_emissions_g_km": _numeric(bev, "CO2 emissions (g/km)"),
        "co2_rating": _vehicle_text(bev, "CO2 rating"),
        "smog_rating": _vehicle_text(bev, "Smog rating"),
        "source_url": SOURCES["BEV"]["url"],
    })
    phev_rows = pd.DataFrame({
        "model_year": _numeric(phev, "Model year").astype("Int64"),
        "make": _vehicle_text(phev, "Make"),
        "model": _vehicle_text(phev, "Model"),
        "vehicle_class": _vehicle_text(phev, "Vehicle class"),
        "propulsion_type": "PHEV",
        "motor_kw": _numeric(phev, "Motor (kW)"),
        "engine_size_l": _numeric(phev, "Engine size (L)"),
        "cylinders": _numeric(phev, "Cylinders").astype("Int64"),
        "transmission": _vehicle_text(phev, "Transmission"),
        "fuel_type_1": _vehicle_text(phev, "Fuel type 1"),
        "fuel_type_2": _vehicle_text(phev, "Fuel type 2"),
        "city_consumption_kwh_100km": pd.NA,
        "highway_consumption_kwh_100km": pd.NA,
        "combined_consumption_kwh_100km": electric_use,
        "combined_consumption_le_100km": _numeric(
            phev, "Combined Le/100 km", leading=True
        ),
        "city_consumption_l_100km": _numeric(phev, "City (L/100 km)"),
        "highway_consumption_l_100km": _numeric(phev, "Highway (L/100 km)"),
        "combined_consumption_l_100km": _numeric(phev, "Combined (L/100 km)"),
        "electric_range_km": _numeric(phev, "Range 1 (km)"),
        "fuel_range_km": _numeric(phev, "Range 2 (km)"),
        "recharge_time_h": _numeric(phev, "Recharge time (h)"),
        "co2_emissions_g_km": _numeric(phev, "CO2 emissions (g/km)"),
        "co2_rating": _vehicle_text(phev, "CO2 rating"),
        "smog_rating": _vehicle_text(phev, "Smog rating"),
        "source_url": SOURCES["PHEV"]["url"],
    })
    for rows in (bev_rows, phev_rows):
        for column in INTEGER_COLUMNS:
            rows[column] = rows[column].astype("Int64")
        for column in TEXT_COLUMNS:
            rows[column] = rows[column].astype("string")
        for column in set(OUTPUT_COLUMNS) - set(INTEGER_COLUMNS) - set(TEXT_COLUMNS):
            rows[column] = rows[column].astype("Float64")
    result = pd.concat([bev_rows, phev_rows], ignore_index=True)
    if result[["model_year", "make", "model"]].isna().any(axis=None):
        raise VehicleDataError("Hi ha vehicles sense any, marca o model; no s'ha publicat la sortida.")
    return result[OUTPUT_COLUMNS]


def save_vehicles(frame: pd.DataFrame, path: Path = OUTPUT_PATH, *, overwrite: bool = False) -> None:
    """Publica el CSV de manera atòmica i no sobreescriu sense autorització."""
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} ja existeix; torna-ho a executar amb --overwrite.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", prefix=f".{path.name}-",
            suffix=".tmp", dir=path.parent, delete=False,
        ) as temporary:
            frame.to_csv(temporary, index=False)
            temporary_path = Path(temporary.name)
        if path.exists() and not overwrite:
            raise FileExistsError(f"{path} ja existeix; no s'ha sobreescrit.")
        if overwrite:
            os.replace(temporary_path, path)
        else:
            temporary_path.rename(path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def prepare_and_save(
    raw_dir: Path = RAW_DIR,
    output_path: Path = OUTPUT_PATH,
    *,
    overwrite: bool = False,
) -> pd.DataFrame:
    paths = ensure_raw_sources(raw_dir)
    bev = _read_csv(paths["BEV"], SOURCES["BEV"])
    phev = _read_csv(paths["PHEV"], SOURCES["PHEV"])
    prepared = prepare_vehicles(bev, phev)
    save_vehicles(prepared, output_path, overwrite=overwrite)
    return prepared


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--overwrite", action="store_true", help="Autoritza substituir la sortida existent.")
    args = parser.parse_args(argv)
    print(
        "EV Database no ofereix un CSV públic reutilitzable per a aquesta ingesta; "
        "s'utilitza el fallback de vehicles elèctrics i híbrids endollables d'Open Canada."
    )
    try:
        result = prepare_and_save(args.raw_dir, args.output, overwrite=args.overwrite)
    except (VehicleDataError, OSError, pd.errors.ParserError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    bev_count = int(result["propulsion_type"].eq("BEV").sum())
    phev_count = int(result["propulsion_type"].eq("PHEV").sum())
    print(f"{len(result):,} vehicles normalitzats: {bev_count:,} BEV i {phev_count:,} PHEV.")
    print(f"Sortida: {args.output}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
