"""Construeix un primer graf viari OSRM (Barcelona–Madrid per defecte)."""

import argparse
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.candidates import compatible_pois, read_chargers, select_candidates
from ev_route.graph import build_arcs, build_nodes, load_vehicle
from ev_route.osrm import OSRMClient, OSRMError, coordinate_text, write_json


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--origin", nargs=2, type=float, metavar=("LON", "LAT"), default=(2.1734, 41.3851))
    cli.add_argument("--destination", nargs=2, type=float, metavar=("LON", "LAT"), default=(-3.7038, 40.4168))
    cli.add_argument("--origin-name", default="Barcelona")
    cli.add_argument("--destination-name", default="Madrid")
    cli.add_argument("--corridor-km", type=float, default=20)
    cli.add_argument("--max-candidates", type=int, default=18)
    cli.add_argument("--chargers", type=Path, default=ROOT / "data/processed/chargers.csv")
    cli.add_argument("--vehicles", type=Path, default=ROOT / "data/processed/e_cars.csv")
    cli.add_argument("--vehicle-year", type=int, default=2026)
    cli.add_argument("--vehicle-make", default="Tesla")
    cli.add_argument("--vehicle-model", default="Model 3 Premium-I")
    cli.add_argument("--consumption", choices=("highway", "combined", "city"), default="highway")
    cli.add_argument("--usable-battery-kwh", type=float, help="Hipòtesi externa explícita; no consta al catàleg.")
    cli.add_argument("--reserve-kwh", type=float, default=6)
    cli.add_argument("--base-url", default="https://router.project-osrm.org")
    cli.add_argument("--timeout", type=float, default=60)
    cli.add_argument("--max-requests", type=int, default=12)
    cli.add_argument("--table-block-size", type=int, default=10)
    cli.add_argument("--cache-dir", type=Path, default=ROOT / "results/osrm/cache")
    cli.add_argument("--output-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid")
    cli.add_argument("--offline", action="store_true", help="Només reutilitza la memòria cau; no fa xarxa.")
    return cli


def run(args):
    coordinate_text([args.origin, args.destination])
    if not math.isfinite(args.corridor_km) or args.corridor_km <= 0 or not 0 <= args.max_candidates <= 50:
        raise ValueError("Corredor positiu i entre 0 i 50 candidats per experiment.")
    if args.table_block_size < 1:
        raise ValueError("La mida dels blocs ha de ser positiva.")
    vehicle = load_vehicle(args.vehicles, year=args.vehicle_year, make=args.vehicle_make,
                           model=args.vehicle_model, consumption=args.consumption)
    battery = args.usable_battery_kwh if args.usable_battery_kwh is not None else vehicle["estimated_usable_battery_kwh"]
    # Valida les hipòtesis abans de consultar el servidor.
    build_arcs([], {"distances_km": [], "durations_min": []},
               consumption_kwh_100km=vehicle["consumption_kwh_100km"],
               usable_battery_kwh=battery, reserve_kwh=args.reserve_kwh)
    frame = read_chargers(args.chargers)
    pois = compatible_pois(frame)
    client = OSRMClient(args.cache_dir, args.base_url, timeout=args.timeout,
                        max_requests=args.max_requests, offline=args.offline)
    print("Obtenint ruta base OSRM...", flush=True)
    route = client.route(args.origin, args.destination)
    print(f"Ruta base: {route['distance_km']:.2f} km; {route['duration_min']:.2f} min.", flush=True)
    candidates, selection = select_candidates(pois, route["geometry"], corridor_km=args.corridor_km,
                                               max_candidates=args.max_candidates)
    print(f"POI compatibles: {len(pois)}; dins del corredor: {selection['corridor_pois']}; seleccionats: {len(candidates)}.", flush=True)
    nodes = build_nodes(args.origin, args.destination, candidates, args.origin_name, args.destination_name)
    print(f"Obtenint Table per a {len(nodes)} nodes...", flush=True)
    table = client.table([(node["longitude"], node["latitude"]) for node in nodes], block_size=args.table_block_size)
    table["node_ids"] = [node["node_id"] for node in nodes]
    arcs = build_arcs(nodes, table, consumption_kwh_100km=vehicle["consumption_kwh_100km"],
                      usable_battery_kwh=battery, reserve_kwh=args.reserve_kwh)
    summary = {"experiment_utc": datetime.now(timezone.utc).isoformat(),
               "origin": {"name": args.origin_name, "coordinates": args.origin},
               "destination": {"name": args.destination_name, "coordinates": args.destination},
               "base_route_distance_km": route["distance_km"], "base_route_duration_min": route["duration_min"],
               "corridor_km": args.corridor_km, "max_candidates": args.max_candidates, **selection,
               "nodes": len(nodes), "potential_arcs": len(arcs),
               "reachable_arcs": sum(arc["reachable"] for arc in arcs),
               "unreachable_arcs": sum(not arc["reachable"] for arc in arcs),
               "energy_feasible_arcs": sum(arc["feasible_from_full_battery"] is True for arc in arcs),
               "energy_unknown_arcs": sum(arc["feasible_from_full_battery"] is None for arc in arcs),
               "vehicle": vehicle, "usable_battery_kwh": battery, "reserve_kwh": args.reserve_kwh,
               "battery_source": ("explicit_scenario" if args.usable_battery_kwh is not None else
                                  "estimated_from_range_and_combined_consumption" if battery is not None else "unknown"),
               "base_route_energy_kwh": route["distance_km"] * vehicle["consumption_kwh_100km"] / 100,
               "network_requests": client.requests, "cache_hits": client.cache_hits, "osrm_incidents": client.incidents,
               "osrm_provenance": client.provenance,
               "input_sha256": {str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path):
                                 hashlib.sha256(path.read_bytes()).hexdigest() for path in (args.chargers, args.vehicles)},
               "attribution": "Road routing: OSRM / OpenStreetMap contributors (ODbL). Chargers: Open Charge Map and original providers; see connections and README.",
               "limitations": ["Geographic candidate heuristic; no global optimality guarantee.",
                               "Spherical segment distances; terrestrial error approximately <0.6%.",
                               "Declared charger access/status/prices; no real-time availability.",
                               "Constant catalogue consumption; battery capacity approximated from rated range and combined consumption unless explicitly supplied.",
                               "Energy feasibility assumes departure with full usable battery; no charging decisions."]}
    output = args.output_dir
    write_json(output / "base_route.geojson", {"type": "Feature", "geometry": route["geometry"],
               "properties": {key: value for key, value in route.items() if key != "geometry"}})
    write_json(output / "candidates.json", candidates)
    write_json(output / "matrices.json", table)
    write_json(output / "nodes.json", nodes)
    write_json(output / "arcs.json", arcs)
    write_json(output / "summary.json", summary)
    print(f"Graf: {len(nodes)} nodes; {len(arcs)} arcs dirigits potencials (sense bucles).")
    print(f"Arcs inaccessibles: {summary['unreachable_arcs']}; incidències OSRM: {len(client.incidents)}.")
    for incident in client.incidents:
        print(f"  {incident}")
    print(f"Vehicle: {vehicle['model_year']} {vehicle['make']} {vehicle['model']}; consum {vehicle['consumption_kwh_100km']:.2f} kWh/100 km ({args.consumption}).")
    print(f"Energia estimada de la ruta base: {summary['base_route_energy_kwh']:.2f} kWh.")
    if battery is None:
        print("Bateria útil desconeguda; viabilitat energètica dels arcs accessibles desconeguda.")
    else:
        label = "Escenari explícit" if args.usable_battery_kwh is not None else "Bateria útil aproximada (autonomia × consum combinat / 100)"
        print(f"{label}: {battery:.2f} kWh; reserva {args.reserve_kwh:g} kWh; {summary['energy_feasible_arcs']} arcs viables sortint amb bateria plena.")
    print(f"Peticions de xarxa: {client.requests}; respostes reutilitzades: {client.cache_hits}.")
    print(f"Resultats: {output}")
    return summary


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        run(args)
    except (OSRMError, OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
