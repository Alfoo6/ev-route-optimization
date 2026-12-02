"""Cas fictici de sis nodes amb solucions calculables a mà."""

from .rcsp import Arc, ChargingOption, Config, Node


def synthetic_example(lambda_min_eur=0, **changes):
    nodes = [Node("O", "Origen"), Node("F", "Ràpid", (ChargingOption("F:fast", 120, 0.60),)),
             Node("C", "Barat", (ChargingOption("C:cheap", 30, 0.10),)),
             Node("S", "Lent i car", (ChargingOption("S:slow", 20, 0.50),)),
             Node("X", "Carreró sense sortida", (ChargingOption("X:dead", 50, 0.40),)), Node("D", "Destinació")]
    arcs = [Arc("O", "D", 60, 45, 12)]
    for station in ("F", "C", "S"):
        arcs += [Arc("O", station, 30, 20, 6), Arc(station, "D", 30, 30, 6), Arc(station, "O", 30, 20, 6)]
    arcs += [Arc("O", "X", 20, 12, 4), Arc("X", "D", 45, 30, 9), Arc("X", "O", 20, 12, 4)]
    parameters = {"capacity_kwh": 10, "initial_kwh": 10, "reserve_kwh": 2,
                  "vehicle_max_dc_kw": 120, "lambda_min_eur": lambda_min_eur, **changes}
    return nodes, arcs, Config(**parameters)
