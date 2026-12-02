"""Valida un cas fictici i resol el graf OSRM local, sense peticions de xarxa."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.osrm import write_json
from ev_route.rcsp import Config, solve
from ev_route.rcsp_example import synthetic_example
from ev_route.rcsp_io import load_experiment


def print_result(title, result):
    print(f"\n{title} | lambda={result['config']['lambda_min_eur']:g} min/EUR", flush=True)
    if not result["feasible"]:
        print(f"Sense solució: {result['diagnosis']}")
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
              f"J reproduït: {result['objective_min']:.3f}; J discret conservador: {result['planned_objective_min']:.3f} min equivalents.")
        print(f"Bateria final: {result['final_energy_kwh']:.3f} kWh; validació contínua: {result['validation']['passed']}.")
    print(f"Estats explorats: {result['states_explored']}; càlcul: {result['computation_seconds']:.6f} s.", flush=True)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--case", choices=("synthetic", "real", "all"), default="all")
    cli.add_argument("--graph-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid")
    cli.add_argument("--vehicles", type=Path, default=ROOT / "data/processed/e_cars.csv")
    cli.add_argument("--output-dir", type=Path, default=ROOT / "results/rcsp")
    cli.add_argument("--lambdas", type=float, nargs="+", default=[0, 10])
    cli.add_argument("--capacity-kwh", type=float)
    cli.add_argument("--initial-kwh", type=float)
    cli.add_argument("--reserve-kwh", type=float)
    cli.add_argument("--energy-step-kwh", type=float, default=1)
    cli.add_argument("--charge-step-kwh", type=float, help="Per defecte igual al pas d'energia.")
    cli.add_argument("--stop-minutes", type=float, default=5)
    cli.add_argument("--vehicle-max-dc-kw", type=float, default=150, help="Hipòtesi experimental, no dada verificada del catàleg.")
    cli.add_argument("--connector-id", action="append", help="ID OCM assumit compatible; per defecte 33 (CCS2).")
    cli.add_argument("--price-mode", choices=("known", "simulated"), default="known")
    cli.add_argument("--simulated-price-eur-kwh", type=float, default=0.60)
    cli.add_argument("--origin", default="origin")
    cli.add_argument("--destination", default="destination")
    return cli


def run(args):
    all_results = []
    # El cas manual sempre precedeix el real en mode all. Les seves dades són
    # fixes: els flags de vehicle/bateria/temps corresponen a l'experiment real.
    if args.case in {"synthetic", "all"}:
        for weight in args.lambdas:
            nodes, arcs, config = synthetic_example(weight)
            result = solve(nodes, arcs, "O", "D", config)
            if weight in (0, 10):
                expected_route, expected_j = (["O", "F", "D"], 57) if weight == 0 else (["O", "C", "D"], 67)
                if not result["feasible"] or result["route"] != expected_route or abs(result["objective_min"] - expected_j) > 1e-8:
                    raise RuntimeError("El cas fictici no coincideix amb la solució manual; no s'executa el real.")
            result["case"] = "synthetic"
            print_result("Cas fictici", result)
            write_json(args.output_dir / "synthetic" / f"lambda_{weight:g}.json", result)
            all_results.append(result)
    if args.case in {"real", "all"}:
        nodes, arcs, metadata = load_experiment(args.graph_dir, args.vehicles,
            connector_ids=tuple(args.connector_id or ["33"]), price_mode=args.price_mode,
            simulated_price=args.simulated_price_eur_kwh)
        capacity = args.capacity_kwh if args.capacity_kwh is not None else metadata["graph_battery_kwh"]
        if capacity is None:
            raise ValueError("El graf no té capacitat; cal --capacity-kwh explícita.")
        print(f"\nGraf local: {len(nodes)} nodes, {len(arcs)} arcs; mode tarifes {args.price_mode}; "
              f"{metadata['nodes_with_enabled_charging']} nodes amb recàrrega habilitada.", flush=True)
        print(f"Hipòtesis: bateria {capacity:g} kWh ({metadata['graph_battery_source'] if args.capacity_kwh is None else 'explicit_scenario'}), "
              f"potència DC vehicle {args.vehicle_max_dc_kw:g} kW i connectors {metadata['assumed_connector_ids']}; sense xarxa.", flush=True)
        for weight in args.lambdas:
            config = Config(capacity, capacity if args.initial_kwh is None else args.initial_kwh,
                metadata["graph_reserve_kwh"] if args.reserve_kwh is None else args.reserve_kwh,
                args.energy_step_kwh, args.energy_step_kwh if args.charge_step_kwh is None else args.charge_step_kwh,
                args.vehicle_max_dc_kw, args.stop_minutes, weight)
            result = solve(nodes, arcs, args.origin, args.destination, config)
            result.update({"case": "barcelona_madrid", "metadata": metadata})
            print_result("Barcelona–Madrid", result)
            write_json(args.output_dir / "barcelona_madrid" / args.price_mode / f"lambda_{weight:g}.json", result)
            all_results.append(result)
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
