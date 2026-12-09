"""MILP exacte (scipy.optimize.milp / HiGHS) per a la ruta de vehicle elèctric.

No llegeix ni escriu fitxers ni accedeix a xarxa.
"""

from dataclasses import asdict
import math
import time

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .rcsp import Arc, ChargingOption, Config, Node, _validate_graph  # noqa: F401

TOLERANCE = 1e-6
_STATUS_NAMES = {0: "optimal", 1: "limit_reached", 2: "infeasible", 3: "unbounded", 4: "other"}


def _validate_config(config):
    """Valida els paràmetres físics sense exigir requisits de discretització."""
    names = ("capacity_kwh", "initial_kwh", "reserve_kwh", "vehicle_max_dc_kw", "stop_minutes", "lambda_min_eur")
    for name in names:
        value = getattr(config, name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Paràmetre no finit o negatiu: {name}.")
    if not (config.reserve_kwh <= config.initial_kwh <= config.capacity_kwh) or config.capacity_kwh <= config.reserve_kwh:
        raise ValueError("Cal reserva <= energia inicial <= capacitat, i capacitat > reserva.")
    if config.destination_min_kwh is not None:
        dest_min = config.destination_min_kwh
        if isinstance(dest_min, bool) or not isinstance(dest_min, (int, float)) or not math.isfinite(dest_min):
            raise ValueError("Paràmetre no finit o invàlid: destination_min_kwh.")
        if not (config.reserve_kwh <= dest_min <= config.capacity_kwh):
            raise ValueError("La bateria mínima d'arribada ha d'estar entre la reserva i la capacitat.")
    if config.vehicle_max_dc_kw <= 0:
        raise ValueError("La potència màxima del vehicle ha de ser positiva.")


def _select_option(options, config):
    """Tria de forma determinista l'opció amb menor cost marginal equivalent w_k."""
    def key(option):
        power = min(config.vehicle_max_dc_kw, option.power_kw)
        weight = 60.0 / power + config.lambda_min_eur * option.price_eur_kwh
        return (weight, -power, option.price_eur_kwh, option.option_id)
    best = min(options, key=key)
    power = min(config.vehicle_max_dc_kw, best.power_kw)
    return {"option": best, "effective_power_kw": power, "theta_min_per_kwh": 60.0 / power,
            "marginal_cost_min_per_kwh": key(best)[0]}


def _selected_metadata(selected):
    return {node_id: {**asdict(info["option"]), "effective_power_kw": info["effective_power_kw"],
                      "theta_min_per_kwh": info["theta_min_per_kwh"],
                      "marginal_cost_min_per_kwh": info["marginal_cost_min_per_kwh"]}
            for node_id, info in selected.items()}


def _trivial_result(mapping, origin, config, selected, started):
    node = mapping[origin]
    energy = config.initial_kwh
    destination_min = config.destination_min_kwh if config.destination_min_kwh is not None else config.reserve_kwh
    return {"feasible": True, "config": asdict(config), "optimization_model": "exact MILP (scipy.optimize.milp, HiGHS)",
            "solver_status": "trivial", "mip_gap": 0.0, "mip_node_count": 0, "route": [origin],
            "visits": [{"node_id": origin, "name": node.name, "poi_id": node.poi_id,
                        "arrival_energy_kwh": energy, "departure_energy_kwh": energy}],
            "stops": [], "distance_km": 0.0, "driving_minutes": 0.0, "charging_minutes": 0.0,
            "fixed_stop_minutes": 0.0, "total_minutes": 0.0, "cost_eur": 0.0, "objective_min": 0.0,
            "final_energy_kwh": energy, "charged_kwh": 0.0, "consumed_kwh": 0.0,
            "selected_station_options": _selected_metadata(selected),
            "validation": {"passed": True, "continuous_replay": True, "minimum_energy_kwh": energy,
                           "maximum_energy_kwh": energy, "destination_minimum_kwh": destination_min,
                           "energy_balance_error_kwh": 0.0},
            "computation_seconds": time.perf_counter() - started}


def _reachable(start, arc_list):
    adjacency = {}
    for arc in arc_list:
        adjacency.setdefault(arc.source, []).append(arc.target)
    seen, pending = {start}, [start]
    while pending:
        for target in adjacency.get(pending.pop(), []):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def _reconstruct_route(chosen, origin, destination):
    """Reconstrueix el camí ordenat verificant absència de subcicles i bifurcacions."""
    successor = {}
    for arc in chosen:
        if arc.source in successor:
            raise RuntimeError(f"Bifurcació detectada al node {arc.source}.")
        successor[arc.source] = arc
    path, seen, cursor = [], {origin}, origin
    while cursor != destination:
        if cursor not in successor:
            raise RuntimeError("Ruta trencada: no arriba a la destinació.")
        arc = successor[cursor]
        path.append(arc)
        cursor = arc.target
        if cursor in seen:
            raise RuntimeError("Subcicle detectat a la ruta.")
        seen.add(cursor)
    if len(path) != len(chosen):
        raise RuntimeError("Hi ha arcs seleccionats fora del camí origen-destinació (subcicles).")
    return path


def _replay(mapping, path, charges, selected, origin, destination, config):
    """Recalcula de manera contínua i independent energies, temps i costos."""
    energy = config.initial_kwh
    visits = [{"node_id": origin, "name": mapping[origin].name, "poi_id": mapping[origin].poi_id,
               "arrival_energy_kwh": energy, "departure_energy_kwh": energy}]
    stops = []
    driving = charging = fixed = cost = distance = consumed = 0.0
    minimum = maximum = energy
    for arc in path:
        energy -= arc.energy_kwh
        consumed += arc.energy_kwh
        driving += arc.duration_min
        distance += arc.distance_km
        if energy < config.reserve_kwh - TOLERANCE:
            raise RuntimeError(f"Reserva vulnerada en arribar a {arc.target}.")
        node = mapping[arc.target]
        visit = {"node_id": node.node_id, "name": node.name, "poi_id": node.poi_id,
                 "arrival_energy_kwh": energy, "departure_energy_kwh": energy}
        visits.append(visit)
        minimum = min(minimum, energy)
        amount = charges.get(arc.target, 0.0)
        if arc.target != destination and amount > 1e-7:
            if energy + amount > config.capacity_kwh + TOLERANCE:
                raise RuntimeError(f"Capacitat vulnerada en carregar a {arc.target}.")
            amount = min(amount, config.capacity_kwh - energy)
            info = selected[arc.target]
            option = info["option"]
            power = info["effective_power_kw"]
            duration = amount / power * 60.0
            price = amount * option.price_eur_kwh
            stops.append({"node_id": node.node_id, "name": node.name, "poi_id": node.poi_id,
                          "arrival_energy_kwh": energy, "departure_energy_kwh": energy + amount,
                          "charged_kwh": amount, "planned_charge_kwh": amount, "charging_minutes": duration,
                          "fixed_minutes": config.stop_minutes, "cost_eur": price,
                          "effective_power_kw": power, **asdict(option)})
            energy += amount
            visit["departure_energy_kwh"] = energy
            charging += duration
            fixed += config.stop_minutes
            cost += price
            maximum = max(maximum, energy)
    maximum = max(maximum, config.initial_kwh)
    charged = sum(stop["charged_kwh"] for stop in stops)
    residual = config.initial_kwh + charged - consumed - energy
    if abs(residual) > TOLERANCE:
        raise RuntimeError("Balanç energètic inconsistent.")
    if minimum < config.reserve_kwh - TOLERANCE or maximum > config.capacity_kwh + TOLERANCE:
        raise RuntimeError("La reproducció contínua vulnera reserva o capacitat.")
    destination_min = config.destination_min_kwh if config.destination_min_kwh is not None else config.reserve_kwh
    if energy < destination_min - TOLERANCE:
        raise RuntimeError("La bateria final és inferior al mínim d'arribada.")
    total = driving + charging + fixed
    return {"route": [v["node_id"] for v in visits], "visits": visits, "stops": stops,
            "distance_km": distance, "driving_minutes": driving, "charging_minutes": charging,
            "fixed_stop_minutes": fixed, "total_minutes": total, "cost_eur": cost,
            "objective_min": total + config.lambda_min_eur * cost, "final_energy_kwh": energy,
            "charged_kwh": charged, "consumed_kwh": consumed,
            "validation": {"passed": True, "continuous_replay": True, "minimum_energy_kwh": minimum,
                           "maximum_energy_kwh": maximum, "destination_minimum_kwh": destination_min,
                           "energy_balance_error_kwh": residual}}


def solve_milp(nodes, arcs, origin, destination, config):
    """Resol el model MILP exacte de ruta amb recàrrega i en valida la solució contínuament."""
    started = time.perf_counter()
    _validate_config(config)
    mapping = _validate_graph(nodes, arcs)
    if origin not in mapping or destination not in mapping:
        raise ValueError("Origen o destinació desconeguts.")

    candidates = [node.node_id for node in nodes
                  if node.node_id not in (origin, destination) and len(node.options) > 0]
    selected = {k: _select_option(mapping[k].options, config) for k in candidates}
    destination_min = config.destination_min_kwh if config.destination_min_kwh is not None else config.reserve_kwh
    if origin == destination:
        if config.initial_kwh < destination_min - TOLERANCE:
            return {"feasible": False, "config": asdict(config), "solver_status": "infeasible",
                    "mip_node_count": None,
                    "diagnosis": {"message": "L'energia inicial és inferior al mínim d'arribada.",
                                  "candidate_stations": len(candidates), "feasible_arcs": 0,
                                  "nodes_reached": [origin], "destination_reachable": True,
                                  "arcs_exceeding_usable_capacity": 0,
                                  "check": ["Energia inicial i bateria mínima d'arribada."]},
                    "computation_seconds": time.perf_counter() - started}
        return _trivial_result(mapping, origin, config, selected, started)

    n = len(candidates)
    vertices = [origin, destination] + candidates
    vindex = {node_id: pos for pos, node_id in enumerate(vertices)}
    nv = len(vertices)
    usable = config.capacity_kwh - config.reserve_kwh
    feasible_arcs = [a for a in arcs
                     if a.source in vindex and a.target in vindex and a.source != destination
                     and a.target != origin and a.source != a.target and a.energy_kwh <= usable]
    na = len(feasible_arcs)

    def infeasible(message):
        reached = _reachable(origin, feasible_arcs)
        return {"feasible": False, "config": asdict(config), "solver_status": "infeasible",
                "mip_node_count": None,
                "diagnosis": {"message": message, "candidate_stations": n, "feasible_arcs": na,
                              "nodes_reached": sorted(reached),
                              "destination_reachable": destination in reached,
                              "arcs_exceeding_usable_capacity": sum(a.energy_kwh > usable for a in arcs),
                              "check": ["Connectivitat dirigida i energia inicial.",
                                        "Reserva, capacitat i consum dels arcs.",
                                        "Estacions amb opcions de càrrega habilitades."]},
                "computation_seconds": time.perf_counter() - started}

    if not any(a.source == origin for a in feasible_arcs) or not any(a.target == destination for a in feasible_arcs):
        return infeasible("No hi ha cap arc factible que surti de l'origen o arribi a la destinació.")

    # Disposició de variables: x | y | z | q | b_in | b_out | u
    ix = lambda a: a
    iy = lambda c: na + c
    iz = lambda c: na + n + c
    iq = lambda c: na + 2 * n + c
    ib_in = lambda v: na + 3 * n + v
    ib_out = lambda v: na + 3 * n + nv + v
    iu = lambda c: na + 3 * n + 2 * nv + c
    total_vars = na + 3 * n + 2 * nv + n

    cost = np.zeros(total_vars)
    lower = np.zeros(total_vars)
    upper = np.ones(total_vars)
    integrality = np.zeros(total_vars)
    integrality[:na + 2 * n] = 1
    for a, arc in enumerate(feasible_arcs):
        cost[ix(a)] = arc.duration_min
    for c, k in enumerate(candidates):
        info = selected[k]
        cost[iq(c)] = info["theta_min_per_kwh"] + config.lambda_min_eur * info["option"].price_eur_kwh
        cost[iz(c)] = config.stop_minutes
        upper[iq(c)] = usable
        lower[iu(c)], upper[iu(c)] = 1, n
    for v in range(nv):
        lb = destination_min if v == 1 else config.reserve_kwh
        lower[ib_in(v)] = lower[ib_out(v)] = lb
        upper[ib_in(v)] = upper[ib_out(v)] = config.capacity_kwh

    rows, row_lb, row_ub = [], [], []

    def add(coefs, lb, ub):
        rows.append(coefs)
        row_lb.append(lb)
        row_ub.append(ub)

    out_arcs = {k: [] for k in range(nv)}
    in_arcs = {k: [] for k in range(nv)}
    for a, arc in enumerate(feasible_arcs):
        out_arcs[vindex[arc.source]].append(a)
        in_arcs[vindex[arc.target]].append(a)

    # 1. Flux origen-destinació i conservació
    add({ix(a): 1.0 for a in out_arcs[0]}, 1, 1)
    add({ix(a): 1.0 for a in in_arcs[1]}, 1, 1)
    for c in range(n):
        v = c + 2
        add({**{ix(a): 1.0 for a in in_arcs[v]}, iy(c): -1.0}, 0, 0)
        add({**{ix(a): 1.0 for a in out_arcs[v]}, iy(c): -1.0}, 0, 0)

    # 2. Eliminació de subcicles (MTZ)
    for a, arc in enumerate(feasible_arcs):
        i, j = vindex[arc.source] - 2, vindex[arc.target] - 2
        if i >= 0 and j >= 0:
            add({iu(i): 1.0, iu(j): -1.0, ix(a): float(n)}, -np.inf, n - 1)

    # 3. Balanç energètic en nodes i parades
    add({ib_in(0): 1.0}, config.initial_kwh, config.initial_kwh)
    add({ib_out(0): 1.0}, config.initial_kwh, config.initial_kwh)
    add({ib_out(1): 1.0, ib_in(1): -1.0}, 0, 0)
    for c in range(n):
        v = c + 2
        add({ib_out(v): 1.0, ib_in(v): -1.0, iq(c): -1.0}, 0, 0)
        add({iq(c): 1.0, iz(c): -usable}, -np.inf, 0)
        add({iz(c): 1.0, iy(c): -1.0}, -np.inf, 0)

    # 4. Consum en conducció (Big-M)
    for a, arc in enumerate(feasible_arcs):
        i, j = vindex[arc.source], vindex[arc.target]
        big_m = usable + arc.energy_kwh
        add({ib_in(j): 1.0, ib_out(i): -1.0, ix(a): big_m}, -np.inf, big_m - arc.energy_kwh)
        add({ib_out(i): 1.0, ib_in(j): -1.0, ix(a): big_m}, -np.inf, big_m + arc.energy_kwh)

    r_idx, c_idx, vals = [], [], []
    for r, coefs in enumerate(rows):
        for col, val in coefs.items():
            r_idx.append(r)
            c_idx.append(col)
            vals.append(val)
    matrix = coo_matrix((vals, (r_idx, c_idx)), shape=(len(rows), total_vars)).tocsr()

    result = milp(c=cost, constraints=LinearConstraint(matrix, np.array(row_lb), np.array(row_ub)),
                  integrality=integrality, bounds=Bounds(lower, upper),
                  options={"disp": False, "mip_rel_gap": 1e-9})
    status = _STATUS_NAMES.get(result.status, "other")
    mip_node_count = getattr(result, "mip_node_count", None)
    if mip_node_count is not None:
        mip_node_count = int(mip_node_count)
    if result.x is None:
        out = infeasible("El solver no ha trobat cap solució factible: " + str(result.message))
        out["solver_status"] = status
        out["mip_node_count"] = mip_node_count
        gap = getattr(result, "mip_gap", None)
        out["mip_gap"] = None if gap is None else float(gap)
        return out

    solution = result.x
    chosen = [arc for a, arc in enumerate(feasible_arcs) if solution[ix(a)] > 0.5]
    path = _reconstruct_route(chosen, origin, destination)
    charges = {k: max(0.0, float(solution[iq(c)])) for c, k in enumerate(candidates)}
    replay = _replay(mapping, path, charges, selected, origin, destination, config)

    gap = getattr(result, "mip_gap", None)
    output = {"feasible": True, "config": asdict(config),
              "optimization_model": "exact MILP (scipy.optimize.milp, HiGHS); continuous energy, big-M, MTZ",
              "solver_status": status, "mip_gap": None if gap is None else float(gap),
              "mip_node_count": mip_node_count}
    output.update(replay)
    output["selected_station_options"] = _selected_metadata(selected)
    output["computation_seconds"] = time.perf_counter() - started
    return output
