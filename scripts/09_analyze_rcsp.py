"""Sensibilitat RCSP local: mateix graf i hipòtesis; només varia lambda i el pas."""

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.osrm import write_json
from ev_route.rcsp import Config, solve
from ev_route.rcsp_io import load_experiment

LAMBDAS = (0, 1, 2, 3, 4, 5, 7, 10, 15, 20)
STEPS = (1, 0.5, 2)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_result(result, nodes, arcs):
    """Comprovació independent dels agregats contra arcs i opcions originals."""
    if not result["feasible"]:
        return {"feasible": False, "diagnosis": result["diagnosis"]}
    config = result["config"]
    mapping = {node.node_id: node for node in nodes}
    edges = {(a.source, a.target): a for a in arcs}
    energy = config["initial_kwh"]
    driving = charging = cost = distance = consumed = fixed = 0.0
    stop_index = 0
    visits = result["visits"]

    def equal(left, right, field):
        if not math.isclose(left, right, abs_tol=1e-7, rel_tol=1e-10):
            raise ValueError(f"Validació independent: {field} inconsistent ({left} != {right}).")

    def bounds():
        if not config["reserve_kwh"] - 1e-8 <= energy <= config["capacity_kwh"] + 1e-8:
            raise ValueError("La reproducció independent vulnera reserva o capacitat.")

    bounds()
    for index, visit in enumerate(visits):
        equal(energy, visit["arrival_energy_kwh"], "energia d'arribada")
        # La llista de parades conserva l'ordre de visites, també si es repeteix
        # un POI. Cada visita amb recàrrega té un increment d'energia de sortida.
        has_stop = (stop_index < len(result["stops"])
                    and result["stops"][stop_index]["node_id"] == visit["node_id"]
                    and math.isclose(result["stops"][stop_index]["arrival_energy_kwh"], energy, abs_tol=1e-8))
        if has_stop:
            stop = result["stops"][stop_index]
            options = {o.option_id: o for o in mapping[visit["node_id"]].options}
            if stop["option_id"] not in options or stop["charged_kwh"] < 0:
                raise ValueError("Recàrrega sense opció compatible o quantitat invàlida.")
            option = options[stop["option_id"]]
            power = min(option.power_kw, config["vehicle_max_dc_kw"])
            equal(power, stop["effective_power_kw"], "potència")
            equal(option.price_eur_kwh, stop["price_eur_kwh"], "tarifa")
            amount = stop["charged_kwh"]
            equal(60 * amount / power, stop["charging_minutes"], "minuts de càrrega")
            equal(amount * option.price_eur_kwh, stop["cost_eur"], "cost de parada")
            equal(config["stop_minutes"], stop["fixed_minutes"], "temps fix de visita")
            energy += amount
            equal(energy, stop["departure_energy_kwh"], "energia de sortida de parada")
            cost += amount * option.price_eur_kwh
            charging += 60 * amount / power
            fixed += config["stop_minutes"]
            stop_index += 1
            bounds()
        equal(energy, visit["departure_energy_kwh"], "energia de sortida")
        if index + 1 < len(visits):
            arc = edges[(visit["node_id"], visits[index + 1]["node_id"])]
            energy -= arc.energy_kwh
            consumed += arc.energy_kwh
            driving += arc.duration_min
            distance += arc.distance_km
            bounds()
    if stop_index != len(result["stops"]) or result["route"] != [v["node_id"] for v in visits]:
        raise ValueError("Ordre de visites/parades inconsistent.")
    for field, value in (("driving_minutes", driving), ("charging_minutes", charging),
            ("fixed_stop_minutes", fixed), ("cost_eur", cost), ("distance_km", distance),
            ("consumed_kwh", consumed), ("final_energy_kwh", energy),
            ("charged_kwh", energy + consumed - config["initial_kwh"]),
            ("total_minutes", driving + charging + fixed),
            ("objective_min", driving + charging + fixed + config["lambda_min_eur"] * cost)):
        equal(value, result[field], field)
    if result["objective_min"] > result["planned_objective_min"] + 1e-7:
        raise ValueError("El J reproduït supera la cota conservadora.")
    return {"feasible": True, "independent_validation_passed": True}


def run_grid(nodes, arcs, baseline, *, lambdas=LAMBDAS, steps=STEPS, repeats=3):
    """El pas de càrrega segueix explícitament el pas d'energia de cada graella."""
    if repeats < 1:
        raise ValueError("Cal almenys una repetició.")
    if len(set(steps)) != len(steps) or len(set(lambdas)) != len(lambdas):
        raise ValueError("No es permeten passos o lambdes duplicats.")
    runs, rows = [], []
    for step in steps:
        for weight in lambdas:
            config = replace(baseline, energy_step_kwh=step, charge_step_kwh=step, lambda_min_eur=weight)
            samples = [solve(nodes, arcs, "origin", "destination", config) for _ in range(repeats)]
            result = samples[0]
            for sample in samples:
                validate_result(sample, nodes, arcs)
                if sample["feasible"] != result["feasible"] or (sample["feasible"] and
                        (sample["actions"] != result["actions"] or sample["states_explored"] != result["states_explored"])):
                    raise ValueError("Resultat no determinista entre repeticions.")
            result["timing_samples_seconds"] = [s["computation_seconds"] for s in samples]
            result["median_computation_seconds"] = statistics.median(result["timing_samples_seconds"])
            result["independent_validation"] = validate_result(result, nodes, arcs)
            row = {"energy_step_kwh": step, "charge_step_kwh": step, "lambda_min_eur": weight,
                   "feasible": result["feasible"], "states_explored": result["states_explored"],
                   "median_seconds": result["median_computation_seconds"]}
            if result["feasible"]:
                row.update({key: result[key] for key in ("route", "total_minutes", "cost_eur", "charged_kwh",
                    "objective_min", "planned_objective_min", "planned_total_minutes", "planned_cost_eur",
                    "final_energy_kwh", "driving_minutes", "charging_minutes", "fixed_stop_minutes")})
                row.update({"stops": len(result["stops"]), "charger_names": [s["name"] for s in result["stops"]],
                            "objective_gap_min": result["planned_objective_min"] - result["objective_min"]})
            else:
                row["diagnosis"] = result["diagnosis"]
            rows.append(row)
            runs.append(result)
    # Comparació dels mateixos plans continus ja vàlids; no és cap nou cercador.
    feasible = [row for row in rows if row["feasible"]]
    for row in feasible:
        weight = row["lambda_min_eur"]
        best = min(feasible, key=lambda r: r["total_minutes"] + weight * r["cost_eur"])
        row["best_observed_replayed_objective_min"] = best["total_minutes"] + weight * best["cost_eur"]
        row["gap_to_best_observed_min"] = row["objective_min"] - row["best_observed_replayed_objective_min"]
        row["best_observed_plan"] = {key: best[key] for key in ("energy_step_kwh", "lambda_min_eur", "route")}
        row["dominated_by_observed_plan"] = any(
            other["total_minutes"] <= row["total_minutes"] + 1e-8 and other["cost_eur"] <= row["cost_eur"] + 1e-8
            and (other["total_minutes"] < row["total_minutes"] - 1e-8 or other["cost_eur"] < row["cost_eur"] - 1e-8)
            for other in feasible)
    changes = []
    for step in steps:
        previous = None
        for row in sorted((r for r in feasible if r["energy_step_kwh"] == step), key=lambda r: r["lambda_min_eur"]):
            if previous is not None and row["route"] != previous["route"]:
                changes.append({"energy_step_kwh": step, "between_lambda": [previous["lambda_min_eur"], row["lambda_min_eur"]],
                                "previous_route": previous["route"], "new_route": row["route"]})
            previous = row
    return runs, rows, changes


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--graph-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid")
    cli.add_argument("--baseline-dir", type=Path, default=ROOT / "results/rcsp/barcelona_madrid/known")
    cli.add_argument("--vehicles", type=Path, default=ROOT / "data/processed/e_cars.csv")
    cli.add_argument("--output-dir", type=Path, default=ROOT / "results/rcsp/sensitivity")
    cli.add_argument("--repeats", type=int, default=3)
    return cli


def run(args):
    original = [json.loads((args.baseline_dir / f"lambda_{weight}.json").read_text(encoding="utf-8")) for weight in (0, 10)]
    baseline = Config(**original[0]["config"])
    if replace(Config(**original[1]["config"]), lambda_min_eur=baseline.lambda_min_eur) != baseline:
        raise ValueError("Les dues solucions inicials no comparteixen els mateixos paràmetres.")
    previous_meta = original[0]["metadata"]
    if previous_meta["price_mode"] != "known":
        raise ValueError("L'auditoria actual requereix les solucions inicials en mode known.")
    nodes, arcs, metadata = load_experiment(args.graph_dir, args.vehicles,
        connector_ids=tuple(previous_meta["assumed_connector_ids"]), price_mode="known",
        simulated_price=previous_meta["simulated_price_eur_kwh"])
    for saved in original:
        validate_result(saved, nodes, arcs)
        for path, digest in saved["metadata"]["input_sha256"].items():
            if sha256(path) != digest:
                raise ValueError(f"Un input de la prova inicial ha canviat: {path}.")
    protected = set(metadata["input_sha256"]) | {str(args.baseline_dir / f"lambda_{w}.json") for w in (0, 10)}
    protected |= {str(p) for p in (ROOT / "src").rglob("*.py")}
    protected |= {str(ROOT / "scripts" / f) for f in ("07_build_route_graph.py", "08_optimize_rcsp.py")}
    protected.add(str(ROOT / "data/processed/chargers.csv"))
    protected.update(str(p) for p in args.graph_dir.iterdir() if p.is_file())
    before = {path: sha256(path) for path in sorted(protected)}
    print(f"30 configuracions locals, {args.repeats} repeticions cadascuna; cap consulta OSRM.", flush=True)
    runs, rows, changes = run_grid(nodes, arcs, baseline, repeats=args.repeats)
    for saved in original:
        candidate = next(r for r in runs if r["config"] == saved["config"])
        if candidate["actions"] != saved["actions"]:
            raise ValueError("La reproducció inicial no coincideix amb les decisions guardades.")
    summary = {"experiment_utc": datetime.now(timezone.utc).isoformat(), "baseline_config": original[0]["config"],
               "metadata": metadata, "repeats": args.repeats, "network_requests": 0,
               "numerical_parameters_varied": ["energy_step_kwh", "charge_step_kwh", "lambda_min_eur"],
               "physical_parameters_unchanged": True, "rows": rows, "route_changes": changes,
               "protected_sha256": before,
               "timing_scope": "median solver time including replay; excludes file I/O and independent validation",
               "best_observed_scope": "only the 30 validated plans; not a continuous global optimum"}
    after = {path: sha256(path) for path in sorted(protected)}
    if before != after:
        raise RuntimeError("S'ha modificat un fitxer protegit durant l'experiment.")
    output = args.output_dir.resolve()
    if any(path.resolve().is_relative_to(output) for path in (args.graph_dir, args.baseline_dir, ROOT / "src", ROOT / "data")):
        raise ValueError("La sortida no pot contenir els directoris originals protegits.")
    for result in runs:
        config = result["config"]
        write_json(output / f"step_{config['energy_step_kwh']:g}" / f"lambda_{config['lambda_min_eur']:g}.json", result)
    write_json(output / "summary.json", summary)
    print("pas | lambda | parades | minuts | EUR | kWh | J reproduït | J discret | estats | segons (mediana)")
    for row in rows:
        if not row["feasible"]:
            print(f"{row['energy_step_kwh']:g} | {row['lambda_min_eur']:g} | INVIABLE: {row['diagnosis']}")
            continue
        print(f"{row['energy_step_kwh']:g} | {row['lambda_min_eur']:g} | {row['stops']} | {row['total_minutes']:.3f} | "
              f"{row['cost_eur']:.3f} | {row['charged_kwh']:.3f} | {row['objective_min']:.3f} | {row['planned_objective_min']:.3f} | "
              f"{row['states_explored']} | {row['median_seconds']:.4f}")
        print("  " + " -> ".join(row["route"]))
    print(f"Resultats: {output}; inputs i solucionador intactes.")
    return summary


def main(argv=None):
    try:
        summary = run(parser().parse_args(argv))
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0 if all(row["feasible"] for row in summary["rows"]) else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
