"""Nodes i arcs dirigits, amb energia estàtica i sense decisions de recàrrega."""

import math

import pandas as pd


def load_vehicle(path, *, year=2026, make="Tesla", model="Model 3 Premium-I", consumption="highway"):
    frame = pd.read_csv(path, dtype="string")
    column = f"{consumption}_consumption_kwh_100km"
    required = {"model_year", "make", "model", "propulsion_type", column, "source_url",
                "electric_range_km", "combined_consumption_kwh_100km"}
    if missing := required.difference(frame.columns):
        raise ValueError("Falten columnes al catàleg de vehicles: " + ", ".join(sorted(missing)))
    matches = frame.loc[frame.model_year.eq(str(year)) & frame.make.eq(make) & frame.model.eq(model)
                        & frame.propulsion_type.eq("BEV")]
    if len(matches) != 1:
        raise ValueError(f"Cal identificar un únic BEV; {year} {make} {model} dona {len(matches)} coincidències.")
    row = matches.iloc[0]
    try:
        value = float(row[column])
    except (TypeError, ValueError):
        raise ValueError(f"El vehicle no té consum {consumption} vàlid.") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Consum del vehicle invàlid.")
    def positive_or_none(raw):
        try:
            number = float(raw)
            return number if math.isfinite(number) and number > 0 else None
        except (ValueError, TypeError):
            return None

    electric_range = positive_or_none(row.electric_range_km)
    combined = positive_or_none(row.combined_consumption_kwh_100km)
    estimated_battery = electric_range * combined / 100 if electric_range is not None and combined is not None else None
    return {"model_year": year, "make": make, "model": model, "consumption_column": column,
            "consumption_kwh_100km": value, "source_url": row.source_url,
            "electric_range_km": electric_range, "combined_consumption_kwh_100km": combined,
            "estimated_usable_battery_kwh": estimated_battery,
            "battery_estimation": "electric_range_km * combined_consumption_kwh_100km / 100; approximate, not a measured battery capacity"}


def build_nodes(origin, destination, candidates, origin_name="Barcelona", destination_name="Madrid"):
    nodes = [{"node_id": "origin", "kind": "origin", "name": origin_name, "poi_id": None,
              "longitude": origin[0], "latitude": origin[1]}]
    for poi in candidates:
        nodes.append({"node_id": f"poi:{poi['poi_id']}", "kind": "charger", "name": poi["station_name"],
                      "poi_id": poi["poi_id"], "longitude": poi["longitude"], "latitude": poi["latitude"],
                      "route_progress_km": poi["route_progress_km"], "corridor_distance_km": poi["corridor_distance_km"],
                      "compatible_connections": poi["compatible_connections"], "connections": poi["connections"]})
    nodes.append({"node_id": "destination", "kind": "destination", "name": destination_name, "poi_id": None,
                  "longitude": destination[0], "latitude": destination[1]})
    if len({node["node_id"] for node in nodes}) != len(nodes):
        raise ValueError("Identificadors de nodes duplicats.")
    return nodes


def build_arcs(nodes, table, *, consumption_kwh_100km=None, usable_battery_kwh=None, reserve_kwh=0):
    if consumption_kwh_100km is not None and (not math.isfinite(consumption_kwh_100km) or consumption_kwh_100km <= 0):
        raise ValueError("Consum positiu obligatori.")
    if not math.isfinite(reserve_kwh) or reserve_kwh < 0:
        raise ValueError("Reserva no negativa obligatòria.")
    if usable_battery_kwh is not None and (not math.isfinite(usable_battery_kwh) or usable_battery_kwh <= 0 or reserve_kwh >= usable_battery_kwh):
        raise ValueError("Bateria útil positiva i superior a la reserva obligatòria.")
    n = len(nodes)
    for key in ("distances_km", "durations_min"):
        if len(table[key]) != n or any(len(row) != n for row in table[key]):
            raise ValueError("La matriu no correspon als nodes del graf.")
    arcs = []
    for i, source in enumerate(nodes):
        for j, destination in enumerate(nodes):
            if i == j:
                continue
            distance, duration = table["distances_km"][i][j], table["durations_min"][i][j]
            reachable = distance is not None and duration is not None
            energy = distance * consumption_kwh_100km / 100 if reachable and consumption_kwh_100km is not None else None
            feasible = False if not reachable else None
            if reachable and energy is not None and usable_battery_kwh is not None:
                feasible = energy <= usable_battery_kwh - reserve_kwh + 1e-9
            arcs.append({"source": source["node_id"], "target": destination["node_id"],
                         "source_poi_id": source["poi_id"], "target_poi_id": destination["poi_id"],
                         "distance_km": distance, "duration_min": duration, "reachable": reachable,
                         "energy_kwh": energy, "feasible_from_full_battery": feasible})
    return arcs
