"""Adaptació dels JSON del graf a estructures matemàtiques RCSP."""

import hashlib
import json
import math
from pathlib import Path

from .graph import load_vehicle
from .rcsp import Arc, ChargingOption, Node


def charging_options(raw_node, *, connector_ids=("33",), price_mode="known", simulated_price=0.60):
    if price_mode not in {"known", "simulated"}:
        raise ValueError("Mode de preus desconegut.")
    if not math.isfinite(simulated_price) or simulated_price < 0:
        raise ValueError("La tarifa simulada ha de ser finita i no negativa.")
    options, excluded = [], []
    if raw_node["kind"] != "charger":
        return (), excluded
    for index, connection in enumerate(raw_node.get("compatible_connections", [])):
        reason = None
        power = connection.get("power_kw")
        if (connection.get("connector_type_id") not in connector_ids or connection.get("is_dc") is not True
                or connection.get("is_public_operational_candidate") is not True):
            reason = "incompatible_connector_current_or_access"
        elif type(power) not in (int, float) or not math.isfinite(power) or power <= 0:
            reason = "invalid_power"
        price = connection.get("price_eur_per_kwh_dc")
        source = "declared_dc_eur_kwh"
        usable = (connection.get("price_usable") is True and connection.get("price_applicable_dc") is True
                  and type(price) in (int, float) and math.isfinite(price) and price >= 0)
        if connection.get("is_free") is True and connection.get("price_usable") is True:
            price, source, usable = 0.0, "explicit_free", True
        if not usable:
            if price_mode == "simulated":
                price, source = simulated_price, "simulated_unknown_or_ambiguous"
            else:
                reason = reason or "unknown_or_unusable_price"
        if reason:
            excluded.append({"node_id": raw_node["node_id"], "connection_id": connection.get("connection_id"), "reason": reason})
            continue
        identifier = connection.get("connection_id")
        options.append(ChargingOption(f"{raw_node['node_id']}:{identifier}:{index}", float(power), float(price), source, identifier))
    return tuple(options), excluded


def load_experiment(directory, vehicles_path, *, connector_ids=("33",), price_mode="known", simulated_price=0.60):
    directory = Path(directory)
    paths = [directory / name for name in ("nodes.json", "arcs.json", "summary.json")]
    raw_nodes, raw_arcs, summary = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    if not isinstance(raw_nodes, list) or not isinstance(raw_arcs, list) or not isinstance(summary, dict):
        raise ValueError("Esquema de graf inesperat.")
    previous = summary["vehicle"]
    consumption = previous["consumption_column"].removesuffix("_consumption_kwh_100km")
    if consumption not in {"highway", "combined", "city"}:
        raise ValueError("Columna de consum del graf desconeguda.")
    vehicle = load_vehicle(vehicles_path, year=previous["model_year"], make=previous["make"],
                           model=previous["model"], consumption=consumption)
    rate = vehicle["consumption_kwh_100km"]
    if not math.isclose(rate, previous["consumption_kwh_100km"], rel_tol=0, abs_tol=1e-10):
        raise ValueError("El consum del catàleg ha canviat respecte al graf; cal revisar les dades.")
    nodes, exclusions = [], []
    for raw in raw_nodes:
        options, excluded = charging_options(raw, connector_ids=connector_ids, price_mode=price_mode, simulated_price=simulated_price)
        nodes.append(Node(raw["node_id"], raw["name"], options, raw.get("poi_id")))
        exclusions.extend(excluded)
    arcs, inaccessible = [], 0
    for raw in raw_arcs:
        if raw["reachable"] is not True or raw["distance_km"] is None or raw["duration_min"] is None:
            inaccessible += 1
            continue
        expected = raw["distance_km"] * rate / 100
        if raw["energy_kwh"] is None or not math.isclose(raw["energy_kwh"], expected, rel_tol=1e-10, abs_tol=1e-10):
            raise ValueError("Energia d'un arc inconsistent amb distància i consum del vehicle.")
        # No s'usa feasible_from_full_battery: correspon a les hipòtesis antigues.
        arcs.append(Arc(raw["source"], raw["target"], raw["distance_km"], raw["duration_min"], expected))
    if len(nodes) != summary["nodes"] or len(raw_arcs) != summary["potential_arcs"]:
        raise ValueError("El nombre de nodes o arcs no coincideix amb el manifest del graf.")
    metadata = {"vehicle": vehicle, "graph_battery_kwh": summary["usable_battery_kwh"],
                "graph_battery_source": summary["battery_source"], "graph_reserve_kwh": summary["reserve_kwh"],
                "price_mode": price_mode, "simulated_price_eur_kwh": simulated_price,
                "assumed_connector_ids": list(connector_ids), "excluded_connections": exclusions,
                "inaccessible_arcs_excluded": inaccessible,
                "nodes_with_enabled_charging": sum(bool(n.options) for n in nodes),
                "input_sha256": {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                  for path in paths + [Path(vehicles_path)]},
                "assumptions": ["Vehicle CCS2 compatibility and maximum DC power are explicit experimental parameters, not verified specifications.",
                                "Declared prices/status/access are not live data; memberships are assumed available.",
                                "Constant power and 100% charging efficiency; initial battery energy is already available without purchase cost."]}
    return nodes, arcs, metadata
