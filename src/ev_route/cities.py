"""Gestió de ciutats personalitzades per a la finestra interactiva."""

import csv
import math
import os
from pathlib import Path
import tempfile

CUSTOM_CITY_COLUMNS = ["name", "latitude", "longitude"]


def _parse_coordinate(raw, label, min_value, max_value):
    text = str(raw if raw is not None else "").strip().replace(",", ".")
    if not text:
        raise ValueError(f"{label} és obligatori.")
    try:
        value = float(text)
    except ValueError as error:
        raise ValueError(f"{label} ha de ser un nombre vàlid.") from error
    if not math.isfinite(value) or not min_value <= value <= max_value:
        raise ValueError(f"{label} ha d'estar entre {min_value} i {max_value}.")
    return value


def load_city_coordinates(base_cities, custom_path=None):
    """Combina les ciutats base amb les personalitzades del CSV i les ordena alfabèticament."""
    merged = {name: tuple(coords) for name, coords in base_cities.items()}
    if custom_path is not None:
        path = Path(custom_path)
        if path.exists():
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames:
                    for row in reader:
                        name = (row.get("name") or "").strip()
                        if not name:
                            continue
                        try:
                            lat = _parse_coordinate(row.get("latitude"), "La latitud", -90, 90)
                            lon = _parse_coordinate(row.get("longitude"), "La longitud", -180, 180)
                        except ValueError:
                            continue
                        merged[name] = (lon, lat)
    return dict(sorted(merged.items(), key=lambda item: item[0].casefold()))


def add_custom_city(custom_path, *, name, latitude, longitude, base_cities=None):
    """Valida i desa una ciutat personalitzada en un CSV propi sense alterar les ciutats base."""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Cal indicar el nom de la ciutat.")

    lat = _parse_coordinate(latitude, "La latitud", -90, 90)
    lon = _parse_coordinate(longitude, "La longitud", -180, 180)

    custom_path = Path(custom_path)
    existing = load_city_coordinates(base_cities or {}, custom_path)
    if any(existing_name.casefold() == clean_name.casefold() for existing_name in existing):
        raise ValueError(f"Ja existeix una ciutat anomenada «{clean_name}».")

    rows = []
    if custom_path.exists():
        with custom_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
    rows.append({
        "name": clean_name,
        "latitude": f"{lat:.6f}",
        "longitude": f"{lon:.6f}",
    })

    custom_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{custom_path.name}-",
            suffix=".tmp",
            dir=custom_path.parent,
            delete=False,
        ) as tmp:
            writer = csv.DictWriter(tmp, fieldnames=CUSTOM_CITY_COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow({col: row.get(col, "") for col in CUSTOM_CITY_COLUMNS})
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, custom_path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()

    return clean_name, (lon, lat)
