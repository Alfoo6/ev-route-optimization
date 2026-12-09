"""Gestió del catàleg de vehicles elèctrics i del CSV de vehicles manuals."""

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from .rcsp import Arc, Node
from .rcsp_io import charging_options

DEFAULT_VEHICLE_MAX_DC_KW = 150.0
DEFAULT_VEHICLE_KEY = (2026, "Tesla", "Model 3 Premium-I")

CUSTOM_VEHICLE_COLUMNS = [
    "model_year",
    "make",
    "model",
    "vehicle_class",
    "propulsion_type",
    "motor_kw",
    "engine_size_l",
    "cylinders",
    "transmission",
    "fuel_type_1",
    "fuel_type_2",
    "city_consumption_kwh_100km",
    "highway_consumption_kwh_100km",
    "combined_consumption_kwh_100km",
    "combined_consumption_le_100km",
    "city_consumption_l_100km",
    "highway_consumption_l_100km",
    "combined_consumption_l_100km",
    "electric_range_km",
    "fuel_range_km",
    "recharge_time_h",
    "co2_emissions_g_km",
    "co2_rating",
    "smog_rating",
    "source_url",
    "usable_battery_kwh",
    "max_dc_kw",
]


def _positive_float(raw):
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _parse_int_year(raw):
    try:
        year = int(str(raw).strip())
    except (TypeError, ValueError) as error:
        raise ValueError("L'any del vehicle ha de ser un enter vàlid.") from error
    if not 1990 <= year <= 2100:
        raise ValueError("L'any del vehicle ha d'estar entre 1990 i 2100.")
    return year


def _parse_required_positive(raw, label):
    value = _positive_float(raw)
    if value is None:
        raise ValueError(f"{label} ha de ser un nombre positiu.")
    return value


def _read_csv_vehicles(path, *, is_custom, default_max_dc_kw):
    path = Path(path)
    if not path.exists():
        return []
    vehicles = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return []
        for row in reader:
            if (row.get("propulsion_type") or "").strip() != "BEV":
                continue
            try:
                year = _parse_int_year(row.get("model_year"))
            except ValueError:
                continue
            make = (row.get("make") or "").strip()
            model = (row.get("model") or "").strip()
            if not make or not model:
                continue
            highway = _positive_float(row.get("highway_consumption_kwh_100km"))
            combined = _positive_float(row.get("combined_consumption_kwh_100km"))
            city = _positive_float(row.get("city_consumption_kwh_100km"))
            if highway is None:
                continue
            electric_range = _positive_float(row.get("electric_range_km"))
            explicit_battery = _positive_float(row.get("usable_battery_kwh"))
            if explicit_battery is not None:
                battery_kwh = explicit_battery
                battery_source = "manual_explicit"
            elif electric_range is not None and combined is not None:
                battery_kwh = electric_range * combined / 100.0
                battery_source = "estimated_from_range_and_combined_consumption"
            else:
                continue
            max_dc_kw = _positive_float(row.get("max_dc_kw")) or float(default_max_dc_kw)
            suffix = " [Manual]" if is_custom else ""
            vehicles.append({
                "model_year": year,
                "make": make,
                "model": model,
                "consumption_column": "highway_consumption_kwh_100km",
                "consumption_kwh_100km": highway,
                "highway_consumption_kwh_100km": highway,
                "combined_consumption_kwh_100km": combined if combined is not None else highway,
                "city_consumption_kwh_100km": city if city is not None else (combined if combined is not None else highway),
                "electric_range_km": electric_range,
                "usable_battery_kwh": round(battery_kwh, 3),
                "max_dc_kw": round(max_dc_kw, 1),
                "battery_source": battery_source,
                "source_url": (row.get("source_url") or "").strip() or "manual_entry",
                "is_custom": is_custom,
                "source_path": str(path),
                "label": f"{year} {make} {model}{suffix}",
            })
    return vehicles


def load_vehicle_catalog(catalog_path, custom_path=None, *, default_max_dc_kw=DEFAULT_VEHICLE_MAX_DC_KW):
    """Carrega tots els BEV del catàleg oficial i del CSV personalitzat."""
    official = _read_csv_vehicles(catalog_path, is_custom=False, default_max_dc_kw=default_max_dc_kw)
    custom = _read_csv_vehicles(custom_path, is_custom=True, default_max_dc_kw=default_max_dc_kw) if custom_path else []
    custom.sort(key=lambda v: (-v["model_year"], v["make"].casefold(), v["model"].casefold()))
    official.sort(key=lambda v: (-v["model_year"], v["make"].casefold(), v["model"].casefold()))
    return custom + official


def vehicle_key(vehicle):
    return (int(vehicle["model_year"]), vehicle["make"].strip().casefold(), vehicle["model"].strip().casefold())


def add_custom_vehicle(
    custom_path,
    *,
    year,
    make,
    model,
    usable_battery_kwh,
    highway_consumption_kwh_100km,
    max_dc_kw,
    combined_consumption_kwh_100km=None,
    city_consumption_kwh_100km=None,
    electric_range_km=None,
    catalog_path=None,
):
    """Valida i desa un vehicle elèctric manual en un CSV nou sense alterar el catàleg original."""
    parsed_year = _parse_int_year(year)
    clean_make = str(make or "").strip()
    clean_model = str(model or "").strip()
    if not clean_make or not clean_model:
        raise ValueError("Cal indicar marca i model del vehicle.")

    battery = _parse_required_positive(usable_battery_kwh, "La capacitat útil (kWh)")
    highway = _parse_required_positive(highway_consumption_kwh_100km, "El consum en autopista (kWh/100 km)")
    dc_power = _parse_required_positive(max_dc_kw, "La potència màxima DC (kW)")

    if combined_consumption_kwh_100km is not None and str(combined_consumption_kwh_100km).strip():
        combined = _parse_required_positive(combined_consumption_kwh_100km, "El consum combinat (kWh/100 km)")
    else:
        combined = highway

    if city_consumption_kwh_100km is not None and str(city_consumption_kwh_100km).strip():
        city = _parse_required_positive(city_consumption_kwh_100km, "El consum urbà (kWh/100 km)")
    else:
        city = combined

    if electric_range_km is not None and str(electric_range_km).strip():
        est_range = _parse_required_positive(electric_range_km, "L'autonomia (km)")
    else:
        est_range = round(battery * 100.0 / combined, 1)

    existing = []
    if catalog_path:
        existing.extend(_read_csv_vehicles(catalog_path, is_custom=False, default_max_dc_kw=DEFAULT_VEHICLE_MAX_DC_KW))
    custom_path = Path(custom_path)
    if custom_path.exists():
        existing.extend(_read_csv_vehicles(custom_path, is_custom=True, default_max_dc_kw=DEFAULT_VEHICLE_MAX_DC_KW))

    new_key = (parsed_year, clean_make.casefold(), clean_model.casefold())
    if any(vehicle_key(item) == new_key for item in existing):
        raise ValueError(f"Ja existeix un vehicle amb any {parsed_year}, marca «{clean_make}» i model «{clean_model}».")

    existing_rows = []
    if custom_path.exists():
        with custom_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            existing_rows = list(reader)

    new_row = {col: "" for col in CUSTOM_VEHICLE_COLUMNS}
    new_row.update({
        "model_year": str(parsed_year),
        "make": clean_make,
        "model": clean_model,
        "propulsion_type": "BEV",
        "city_consumption_kwh_100km": f"{city:g}",
        "highway_consumption_kwh_100km": f"{highway:g}",
        "combined_consumption_kwh_100km": f"{combined:g}",
        "electric_range_km": f"{est_range:g}",
        "source_url": "manual_entry",
        "usable_battery_kwh": f"{battery:g}",
        "max_dc_kw": f"{dc_power:g}",
    })
    existing_rows.append(new_row)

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
            writer = csv.DictWriter(tmp, fieldnames=CUSTOM_VEHICLE_COLUMNS)
            writer.writeheader()
            for row in existing_rows:
                writer.writerow({col: row.get(col, "") for col in CUSTOM_VEHICLE_COLUMNS})
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, custom_path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()

    return {
        "model_year": parsed_year,
        "make": clean_make,
        "model": clean_model,
        "consumption_column": "highway_consumption_kwh_100km",
        "consumption_kwh_100km": highway,
        "highway_consumption_kwh_100km": highway,
        "combined_consumption_kwh_100km": combined,
        "city_consumption_kwh_100km": city,
        "electric_range_km": est_range,
        "usable_battery_kwh": round(battery, 3),
        "max_dc_kw": round(dc_power, 1),
        "battery_source": "manual_explicit",
        "source_url": "manual_entry",
        "is_custom": True,
        "source_path": str(custom_path),
        "label": f"{parsed_year} {clean_make} {clean_model} [Manual]",
    }


def load_experiment_for_vehicle(directory, vehicle, *, connector_ids=("33",), price_mode="known", simulated_price=0.60):
    """Adapta un graf OSRM en memòria cau a qualsevol vehicle sense tornar a consultar OSRM."""
    directory = Path(directory)
    paths = [directory / name for name in ("nodes.json", "arcs.json", "summary.json")]
    raw_nodes, raw_arcs, summary = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    if not isinstance(raw_nodes, list) or not isinstance(raw_arcs, list) or not isinstance(summary, dict):
        raise ValueError("Esquema de graf inesperat.")

    rate = float(vehicle["consumption_kwh_100km"])
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("El consum del vehicle ha de ser positiu.")

    nodes, exclusions = [], []
    for raw in raw_nodes:
        options, excluded = charging_options(
            raw, connector_ids=connector_ids, price_mode=price_mode, simulated_price=simulated_price
        )
        nodes.append(Node(raw["node_id"], raw["name"], options, raw.get("poi_id")))
        exclusions.extend(excluded)

    arcs, inaccessible = [], 0
    for raw in raw_arcs:
        if raw["reachable"] is not True or raw["distance_km"] is None or raw["duration_min"] is None:
            inaccessible += 1
            continue
        distance = float(raw["distance_km"])
        energy = distance * rate / 100.0
        arcs.append(Arc(raw["source"], raw["target"], distance, float(raw["duration_min"]), energy))

    if len(nodes) != summary["nodes"] or len(raw_arcs) != summary["potential_arcs"]:
        raise ValueError("El nombre de nodes o arcs no coincideix amb el manifest del graf.")

    metadata = {
        "vehicle": dict(vehicle),
        "graph_battery_kwh": vehicle["usable_battery_kwh"],
        "graph_battery_source": vehicle["battery_source"],
        "graph_reserve_kwh": summary["reserve_kwh"],
        "base_route_distance_km": summary.get("base_route_distance_km"),
        "base_route_duration_min": summary.get("base_route_duration_min"),
        "price_mode": price_mode,
        "simulated_price_eur_kwh": simulated_price,
        "assumed_connector_ids": list(connector_ids),
        "excluded_connections": exclusions,
        "inaccessible_arcs_excluded": inaccessible,
        "nodes_with_enabled_charging": sum(bool(n.options) for n in nodes),
        "input_sha256": {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths
        },
        "assumptions": [
            "Vehicle CCS2 compatibility and maximum DC power are explicit experimental parameters, not verified specifications.",
            "Declared prices/status/access are not live data; memberships are assumed available.",
            "Constant power and 100% charging efficiency; initial battery energy is already available without purchase cost.",
        ],
    }
    return nodes, arcs, metadata
