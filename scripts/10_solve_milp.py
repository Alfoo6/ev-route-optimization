"""Resol el MILP exacte (cas fictici i graf OSRM local) i el compara amb RCSP, sense xarxa."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.milp import solve_milp
from ev_route.osrm import write_json
from ev_route.rcsp import Config
from ev_route.rcsp_example import synthetic_example
from ev_route.rcsp_io import load_experiment
import re 

TOLERANCE = 1e-4

def _slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    return slug or "custom_route"

def print_result(title, result):
    print(f"\n{title} | lambda={result['config']['lambda_min_eur']:g} min/EUR", flush=True)
    if not result["feasible"]:
        print(f"Sense solució ({result['solver_status']}): {result['diagnosis']}")
    else:
        print("Ruta: " + " -> ".join(result["route"]))
        for visit in result["visits"]:
            print(f"  {visit['node_id']} ({visit['name']}): arribada {visit['arrival_energy_kwh']:.3f}; sortida {visit['departure_energy_kwh']:.3f} kWh")
        for stop in result["stops"]:
            print(f"  Recàrrega {stop['node_id']} / {stop['connection_id'] or stop['option_id']}: "
                  f"{stop['charged_kwh']:.3f} kWh, {stop['effective_power_kw']:g} kW, "
                  f"{stop['charging_minutes']:.3f} min + {stop['fixed_minutes']:g} fixos, "
                  f"{stop['price_eur_kwh']:g} EUR/kWh ({stop['price_source']}), {stop['cost_eur']:.3f} EUR")
        print(f"Distància: {result['distance_km']:.3f} km; conducció: {result['driving_minutes']:.3f} min; "
              f"recàrrega: {result['charging_minutes']:.3f} min; parades fixes: {result['fixed_stop_minutes']:.3f} min.")
        print(f"Cost: {result['cost_eur']:.3f} EUR; temps total: {result['total_minutes']:.3f} min; "
              f"J MILP reproduït: {result['objective_min']:.3f} min equivalents.")
        print(f"Bateria final: {result['final_energy_kwh']:.3f} kWh; validació contínua: {result['validation']['passed']}.")
    gap = result.get("mip_gap")
    node_count = result.get("mip_node_count")
    print(f"Estat solver: {result['solver_status']}; nodes HiGHS: {'n/d' if node_count is None else node_count}; "
          f"gap MIP: {'n/d' if gap is None else f'{gap:.2e}'}; "
          f"càlcul: {result['computation_seconds']:.6f} s.", flush=True)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--case", choices=("synthetic", "real", "all"), default="all", help="Cas a executar.")
    cli.add_argument("--graph-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid", help="Directori del graf local.")
    cli.add_argument("--vehicles", type=Path, default=ROOT / "data/processed/e_cars.csv", help="Catàleg de vehicles.")
    cli.add_argument("--output-dir", type=Path, default=ROOT / "results/milp", help="Directori de sortida del MILP.")
    cli.add_argument("--rcsp-dir", type=Path, default=ROOT / "results/rcsp", help="Resultats RCSP per a la comparativa.")
    cli.add_argument("--lambdas", type=float, nargs="+", default=[0, 1, 2, 3, 4, 5, 7, 10, 15, 20],
                     help="Valors de lambda en min/EUR.")
    cli.add_argument("--capacity-kwh", type=float, help="Capacitat útil; per defecte la del graf.")
    cli.add_argument("--initial-kwh", type=float, help="Energia inicial; per defecte la capacitat.")
    cli.add_argument("--reserve-kwh", type=float, help="Reserva; per defecte la del graf.")
    cli.add_argument("--stop-minutes", type=float, default=5, help="Minuts fixos per parada.")
    cli.add_argument("--vehicle-max-dc-kw", type=float, default=150, help="Hipòtesi experimental, no dada verificada del catàleg.")
    cli.add_argument("--connector-id", action="append", help="ID OCM assumit compatible; per defecte 33 (CCS2).")
    cli.add_argument("--price-mode", choices=("known", "simulated"), default="known", help="Mode de tarifes.")
    cli.add_argument("--simulated-price-eur-kwh", type=float, default=0.60, help="Tarifa usada en mode simulated.")
    cli.add_argument("--origin", default="origin", help="ID del node d'origen del graf real.")
    cli.add_argument("--destination", default="destination", help="ID del node de destinació del graf real.")
    return cli


def rcsp_path(args, weight):
    if args.price_mode == "known":
        return args.rcsp_dir / "sensitivity" / "step_1" / f"lambda_{weight:g}.json"
    return args.rcsp_dir / "barcelona_madrid" / args.price_mode / f"lambda_{weight:g}.json"


def compare(milp, rcsp):
    keys = ("capacity_kwh", "initial_kwh", "reserve_kwh", "vehicle_max_dc_kw", "stop_minutes", "lambda_min_eur")
    return {"objective_diff_min": rcsp["objective_min"] - milp["objective_min"],
            "time_diff_min": rcsp["total_minutes"] - milp["total_minutes"],
            "cost_diff_eur": rcsp["cost_eur"] - milp["cost_eur"],
            "same_route": rcsp["route"] == milp["route"],
            "config_match": all(abs(rcsp["config"][k] - milp["config"][k]) <= TOLERANCE for k in keys),
            "milp_seconds": milp["computation_seconds"], "rcsp_seconds": rcsp["computation_seconds"]}


def print_comparison(rows):
    print("\nComparativa MILP vs RCSP (diferències = RCSP - MILP)")
    print(f"{'lambda':>7} {'dJ(min)':>10} {'dTemps(min)':>12} {'dCost(EUR)':>11} {'mateixa ruta':>13} {'t MILP(s)':>10} {'t RCSP(s)':>10}")
    for row in rows:
        print(f"{row['lambda_min_eur']:>7g} {row['objective_diff_min']:>10.4f} {row['time_diff_min']:>12.4f} "
              f"{row['cost_diff_eur']:>11.4f} {'sí' if row['same_route'] else 'no':>13} "
              f"{row['milp_seconds']:>10.3f} {row['rcsp_seconds']:>10.3f}")
        if not row["config_match"]:
            print(f"  Avís: la configuració de RCSP no coincideix amb la del MILP per a lambda={row['lambda_min_eur']:g}.")
        if row["objective_diff_min"] < -TOLERANCE:
            print(f"  Avís: el MILP és pitjor que RCSP per a lambda={row['lambda_min_eur']:g}; cal revisar.")


def run(args):
    all_results = []
    # El cas manual sempre precedeix el real en mode all. Les seves dades són
    # fixes: els flags de vehicle/bateria/temps corresponen a l'experiment real.
    if args.case in {"synthetic", "all"}:
        for weight in args.lambdas:
            nodes, arcs, config = synthetic_example(weight)
            result = solve_milp(nodes, arcs, "O", "D", config)
            if weight in (0, 10):
                expected_route, expected_j = (["O", "F", "D"], 57) if weight == 0 else (["O", "C", "D"], 67)
                if not result["feasible"] or result["route"] != expected_route or abs(result["objective_min"] - expected_j) > TOLERANCE:
                    raise RuntimeError("El cas fictici no coincideix amb la solució manual; no s'executa el real.")
            result["case"] = "synthetic"
            print_result("Cas fictici", result)
            write_json(args.output_dir / "synthetic" / f"lambda_{weight:g}.json", result)
            all_results.append(result)
    if args.case in {"real", "all"}:
        nodes, arcs, metadata = load_experiment(args.graph_dir, args.vehicles,
            connector_ids=tuple(args.connector_id or ["33"]), price_mode=args.price_mode,
            simulated_price=args.simulated_price_eur_kwh)
        node_names = {node.node_id: node.name for node in nodes}
        origin_name = node_names.get(args.origin, args.origin)
        dest_name = node_names.get(args.destination, args.destination)
        route_title = f"{origin_name}–{dest_name} (MILP)"
        case_slug = _slugify(f"{origin_name}_{dest_name}")

        capacity = args.capacity_kwh if args.capacity_kwh is not None else metadata["graph_battery_kwh"]
        if capacity is None:
            raise ValueError("El graf no té capacitat; cal --capacity-kwh explícita.")
        print(f"\nGraf local: {len(nodes)} nodes, {len(arcs)} arcs; mode tarifes {args.price_mode}; "
              f"{metadata['nodes_with_enabled_charging']} nodes amb recàrrega habilitada.", flush=True)
        print(f"Hipòtesis: bateria {capacity:g} kWh ({metadata['graph_battery_source'] if args.capacity_kwh is None else 'explicit_scenario'}), "
              f"potència DC vehicle {args.vehicle_max_dc_kw:g} kW i connectors {metadata['assumed_connector_ids']}; MILP continu sense xarxa.", flush=True)
        
        out_dir = args.output_dir / case_slug / args.price_mode
        summary = []
        for weight in args.lambdas:
            config = Config(capacity, capacity if args.initial_kwh is None else args.initial_kwh,
                metadata["graph_reserve_kwh"] if args.reserve_kwh is None else args.reserve_kwh,
                1, 1, args.vehicle_max_dc_kw, args.stop_minutes, weight)
            result = solve_milp(nodes, arcs, args.origin, args.destination, config)
            result.update({"case": case_slug, "metadata": metadata})
            print_result(route_title, result)
            write_json(out_dir / f"lambda_{weight:g}.json", result)
            all_results.append(result)
            entry = {"lambda_min_eur": weight, "feasible": result["feasible"],
                     "mip_node_count": result.get("mip_node_count")}
            path = rcsp_path(args, weight)
            if result["feasible"] and path.exists():
                rcsp = json.loads(path.read_text(encoding="utf-8"))
                entry["rcsp_file"] = str(path)
                entry["rcsp_feasible"] = bool(rcsp.get("feasible"))
                if entry["rcsp_feasible"]:
                    entry.update(compare(result, rcsp))
                    entry.update({"milp_objective_min": result["objective_min"], "rcsp_objective_min": rcsp["objective_min"]})
            summary.append(entry)
        compared = [row for row in summary if "objective_diff_min" in row]
        if compared:
            print_comparison(compared)
        else:
            print("\nNo hi ha resultats RCSP factibles per comparar.")
        write_json(out_dir / "summary_milp.json", {"case": case_slug, "price_mode": args.price_mode,
                                                   "rcsp_reference": "sensitivity/step_1" if args.price_mode == "known" else f"{case_slug}/{args.price_mode}",
                                                   "comparison": summary, "metadata": metadata})
    return all_results


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        results = run(args)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0 if all(result["feasible"] for result in results) else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
