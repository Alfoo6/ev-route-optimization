"""Dijkstra sobre energia discretitzada. No llegeix fitxers ni accedeix a xarxa."""

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import heapq
import itertools
import math
import time


@dataclass(frozen=True)
class ChargingOption:
    option_id: str
    power_kw: float
    price_eur_kwh: float
    price_source: str = "declared"
    connection_id: str | None = None


@dataclass(frozen=True)
class Node:
    node_id: str
    name: str
    options: tuple[ChargingOption, ...] = ()
    poi_id: str | None = None


@dataclass(frozen=True)
class Arc:
    source: str
    target: str
    distance_km: float
    duration_min: float
    energy_kwh: float


@dataclass(frozen=True)
class Config:
    capacity_kwh: float
    initial_kwh: float
    reserve_kwh: float = 6
    energy_step_kwh: float = 1
    charge_step_kwh: float = 1
    vehicle_max_dc_kw: float = 150
    stop_minutes: float = 5
    lambda_min_eur: float = 0
    destination_min_kwh: float | None = None

    def validate(self):
        for key, value in asdict(self).items():
            if key == "destination_min_kwh" and value is None:
                continue
            if isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Paràmetre no finit o negatiu: {key}.")
        if not (0 <= self.reserve_kwh <= self.initial_kwh <= self.capacity_kwh) or self.capacity_kwh <= self.reserve_kwh:
            raise ValueError("Cal reserva <= energia inicial <= capacitat, i capacitat > reserva.")
        if (self.destination_min_kwh is not None
                and not self.reserve_kwh <= self.destination_min_kwh <= self.capacity_kwh):
            raise ValueError("La bateria mínima d'arribada ha d'estar entre la reserva i la capacitat.")
        if min(self.energy_step_kwh, self.charge_step_kwh, self.vehicle_max_dc_kw) <= 0:
            raise ValueError("Passos d'energia i potència del vehicle han de ser positius.")
        ratio = Decimal(str(self.charge_step_kwh)) / Decimal(str(self.energy_step_kwh))
        if ratio != ratio.to_integral_value():
            raise ValueError("El pas de recàrrega ha de ser múltiple del pas d'energia.")
        if self.max_units < 1:
            raise ValueError("El pas d'energia no deixa cap nivell utilitzable sobre la reserva.")

    def units(self, value, rounding=ROUND_FLOOR):
        return int((Decimal(str(value)) / Decimal(str(self.energy_step_kwh))).to_integral_value(rounding=rounding))

    def available_units(self, energy):
        available = Decimal(str(energy)) - Decimal(str(self.reserve_kwh))
        return int((available / Decimal(str(self.energy_step_kwh))).to_integral_value(rounding=ROUND_FLOOR))

    @property
    def max_units(self):
        return self.available_units(self.capacity_kwh)

    def energy(self, units):
        return float(Decimal(str(self.reserve_kwh)) + units * Decimal(str(self.energy_step_kwh)))


def _validate_graph(nodes, arcs):
    mapping = {node.node_id: node for node in nodes}
    if not nodes or len(mapping) != len(nodes):
        raise ValueError("Calen nodes amb IDs únics.")
    for node in nodes:
        if len({option.option_id for option in node.options}) != len(node.options):
            raise ValueError(f"Opcions de càrrega duplicades a {node.node_id}.")
        for option in node.options:
            if not math.isfinite(option.power_kw) or option.power_kw <= 0 or not math.isfinite(option.price_eur_kwh) or option.price_eur_kwh < 0:
                raise ValueError("La potència ha de ser positiva i el preu no negatiu i conegut.")
    pairs = set()
    for arc in arcs:
        if arc.source not in mapping or arc.target not in mapping:
            raise ValueError("Arc amb un node desconegut.")
        if (arc.source, arc.target) in pairs:
            raise ValueError("Arcs duplicats; cal una única connexió dirigida per parella.")
        pairs.add((arc.source, arc.target))
        if any(not math.isfinite(v) or v < 0 for v in (arc.distance_km, arc.duration_min, arc.energy_kwh)):
            raise ValueError("Recursos dels arcs no finits o negatius.")
    return mapping


def solve(nodes, arcs, origin, destination, config):
    """Minimitza la cota conservadora J al graf finit d'estats.

    Estat (node, unitats sobre reserva, opció activa o -1). Conduir reinicia
    l'opció activa; cada visita paga un únic cost fix i manté el connector.
    La càrrega defineix consignes d'energia. La reproducció contínua compra
    només el que falta fins a la consigna, mai energia que sobreompli la bateria.
    """
    started = time.perf_counter()
    config.validate()
    mapping = _validate_graph(nodes, arcs)
    if origin not in mapping or destination not in mapping:
        raise ValueError("Origen o destinació desconeguts.")
    outgoing = {node.node_id: [] for node in nodes}
    for arc in arcs:
        outgoing[arc.source].append((arc, config.units(arc.energy_kwh, ROUND_CEILING)))
    increment = config.units(config.charge_step_kwh)
    start = (origin, config.available_units(config.initial_kwh), -1)
    destination_min = (config.destination_min_kwh if config.destination_min_kwh is not None
                       else config.reserve_kwh)
    destination_min_units = config.units(destination_min - config.reserve_kwh, ROUND_CEILING)
    # Desempat: menys temps, després menys cost i menys parades.
    labels = {start: (0.0, 0.0, 0.0, 0)}
    parents = {}
    counter = itertools.count()
    heap = [(labels[start], next(counter), start)]
    settled = set()
    final = None
    relaxed = 0

    def relax(state, target, elapsed, cost, stop_count, action):
        nonlocal relaxed
        old = labels[state]
        value = (old[0] + elapsed + config.lambda_min_eur * cost,
                 old[1] + elapsed, old[2] + cost, old[3] + stop_count)
        if target not in settled and (target not in labels or value < labels[target]):
            labels[target] = value
            parents[target] = (state, action)
            heapq.heappush(heap, (value, next(counter), target))
            relaxed += 1

    while heap:
        label, _, state = heapq.heappop(heap)
        if state in settled or label != labels[state]:
            continue
        settled.add(state)
        node_id, units, active = state
        if node_id == destination:
            if units >= destination_min_units:
                final = state
            break
        for arc, required in outgoing[node_id]:
            if required <= units:
                remaining = units - required
                if arc.target == destination and remaining < destination_min_units:
                    continue
                target = (arc.target, remaining, -1)
                relax(state, target, arc.duration_min, 0, 0,
                      {"kind": "drive", **asdict(arc), "model_energy_before_kwh": config.energy(units),
                       "model_energy_after_kwh": config.energy(units - required),
                       "rounded_consumption_kwh": required * config.energy_step_kwh})
        if units + increment <= config.max_units:
            options = mapping[node_id].options
            for index in (range(len(options)) if active == -1 else [active]):
                option = options[index]
                power = min(config.vehicle_max_dc_kw, option.power_kw)
                charge_time = config.charge_step_kwh / power * 60
                fixed = config.stop_minutes if active == -1 else 0
                cost = config.charge_step_kwh * option.price_eur_kwh
                relax(state, (node_id, units + increment, index), charge_time + fixed, cost, int(active == -1),
                      {"kind": "charge", "node_id": node_id, "option": asdict(option),
                       "effective_power_kw": power, "planned_charge_kwh": config.charge_step_kwh,
                       "target_energy_kwh": config.energy(units + increment),
                       "model_charge_minutes": charge_time, "fixed_minutes": fixed,
                       "starts_session": active == -1})

    result = {"feasible": final is not None, "config": asdict(config),
              "states_explored": len(settled), "states_discovered": len(labels), "relaxations": relaxed,
              "state_space_bound": (config.max_units + 1) * sum(1 + len(node.options) for node in nodes),
              "effective_initial_lower_bound_kwh": config.energy(start[1]),
              "effective_capacity_lower_bound_kwh": config.energy(config.max_units),
              "optimization_model": "conservative discretized objective upper bound; charging to energy setpoints"}
    if final is None:
        result["diagnosis"] = {"message": "La cua s'ha esgotat sense arribar a la destinació; no s'han relaxat restriccions.",
                               "nodes_reached": sorted({s[0] for s in settled}),
                               "nodes_with_charging": sum(bool(node.options) for node in nodes),
                               "arcs_exceeding_full_battery": sum(config.units(a.energy_kwh, ROUND_CEILING) > config.max_units for a in arcs),
                               "check": ["Connectivitat dirigida i energia inicial.", "Reserva, capacitat i pas conservador.",
                                         "Compatibilitat i opcions habilitades pel mode de tarifes."]}
    else:
        actions = []
        cursor = final
        while cursor != start:
            cursor, action = parents[cursor]
            actions.append(action)
        actions.reverse()
        result["actions"] = actions
        result["planned_objective_min"] = labels[final][0]
        result["planned_total_minutes"] = labels[final][1]
        result["planned_cost_eur"] = labels[final][2]
        result.update(replay(nodes, actions, origin, destination, config))
        if result["objective_min"] > result["planned_objective_min"] + 1e-7:
            raise RuntimeError("La reproducció supera la cota conservadora de l'objectiu.")
    result["computation_seconds"] = time.perf_counter() - started
    return result


def replay(nodes, actions, origin, destination, config):
    """Reprodueix energia i càrregues físiques amb consums sense arrodonir."""
    mapping = {node.node_id: node for node in nodes}
    energy = config.initial_kwh
    minimum = maximum = energy
    driving = charging = fixed = cost = distance = consumed = 0.0
    visits = [{"node_id": origin, "name": mapping[origin].name, "poi_id": mapping[origin].poi_id,
               "arrival_energy_kwh": energy, "departure_energy_kwh": energy}]
    stops = []
    current_stop = None
    for action in actions:
        if action["kind"] == "drive":
            if action["source"] != visits[-1]["node_id"]:
                raise RuntimeError("Reconstrucció de ruta inconsistent.")
            visits[-1]["departure_energy_kwh"] = energy
            if current_stop is not None:
                current_stop["departure_energy_kwh"] = energy
            energy -= action["energy_kwh"]
            consumed += action["energy_kwh"]
            driving += action["duration_min"]
            distance += action["distance_km"]
            node = mapping[action["target"]]
            visits.append({"node_id": node.node_id, "name": node.name, "poi_id": node.poi_id,
                           "arrival_energy_kwh": energy, "departure_energy_kwh": energy})
            current_stop = None
        elif action["kind"] == "charge":
            node_id = visits[-1]["node_id"]
            if node_id != action["node_id"] or not any(asdict(o) == action["option"] for o in mapping[node_id].options):
                raise RuntimeError("Recàrrega en un node o connector incompatible.")
            if action["starts_session"]:
                current_stop = {"node_id": node_id, "name": mapping[node_id].name, "poi_id": mapping[node_id].poi_id,
                                "arrival_energy_kwh": energy, "departure_energy_kwh": energy,
                                "charged_kwh": 0.0, "planned_charge_kwh": 0.0, "charging_minutes": 0.0,
                                "fixed_minutes": action["fixed_minutes"], "cost_eur": 0.0,
                                "effective_power_kw": action["effective_power_kw"], **action["option"]}
                stops.append(current_stop)
                fixed += action["fixed_minutes"]
            if current_stop is None or current_stop["option_id"] != action["option"]["option_id"]:
                raise RuntimeError("Canvi de connector dins d'una sessió.")
            target = action["target_energy_kwh"]
            if target > config.capacity_kwh + 1e-9:
                raise RuntimeError("Consigna de càrrega superior a la capacitat.")
            amount = max(0.0, target - energy)
            duration = amount / action["effective_power_kw"] * 60
            price = amount * action["option"]["price_eur_kwh"]
            energy += amount
            charging += duration
            cost += price
            current_stop["charged_kwh"] += amount
            current_stop["planned_charge_kwh"] += action["planned_charge_kwh"]
            current_stop["charging_minutes"] += duration
            current_stop["cost_eur"] += price
            current_stop["departure_energy_kwh"] = energy
            visits[-1]["departure_energy_kwh"] = energy
        else:
            raise RuntimeError("Transició desconeguda.")
        minimum, maximum = min(minimum, energy), max(maximum, energy)
        if energy < config.reserve_kwh - 1e-8 or energy > config.capacity_kwh + 1e-8:
            raise RuntimeError("La reproducció contínua vulnera reserva o capacitat.")
        bound = action.get("model_energy_after_kwh", action.get("target_energy_kwh"))
        if energy < bound - 1e-8:
            raise RuntimeError("La bateria real queda sota la cota discretitzada.")
    if visits[-1]["node_id"] != destination:
        raise RuntimeError("La ruta no arriba a la destinació.")
    destination_min = (config.destination_min_kwh if config.destination_min_kwh is not None
                       else config.reserve_kwh)
    if energy < destination_min - 1e-8:
        raise RuntimeError("La bateria final és inferior al mínim d'arribada.")
    charged = sum(stop["charged_kwh"] for stop in stops)
    residual = config.initial_kwh + charged - consumed - energy
    if abs(residual) > 1e-7:
        raise RuntimeError("Balanç energètic inconsistent.")
    total = driving + charging + fixed
    return {"route": [visit["node_id"] for visit in visits], "visits": visits, "stops": stops,
            "distance_km": distance, "driving_minutes": driving, "charging_minutes": charging,
            "fixed_stop_minutes": fixed, "total_minutes": total, "cost_eur": cost,
            "objective_min": total + config.lambda_min_eur * cost, "final_energy_kwh": energy,
            "charged_kwh": charged, "consumed_kwh": consumed,
            "validation": {"passed": True, "continuous_replay": True, "minimum_energy_kwh": minimum,
                           "maximum_energy_kwh": maximum, "destination_minimum_kwh": destination_min,
                           "energy_balance_error_kwh": residual}}
