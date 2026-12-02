"""Selecció heurística de POI del CSV normalitzat d'OCM."""

import json
import math

import numpy as np
import pandas as pd

from .osrm import coordinate_text


EARTH_RADIUS_M = 6371008.8
FILTER_FLAGS = ("is_mainland", "is_ccs2", "is_dc", "is_public_operational_candidate")


def read_chargers(path):
    # Tot el text (també IDs amb zeros inicials) es conserva; només es converteixen
    # numèrics i booleans declarats a l'esquema normalitzat de 06.
    frame = pd.read_csv(path, dtype="string", keep_default_na=False)
    required = {"poi_id", "connection_id", "station_name", "longitude", "latitude", "power_kw", *FILTER_FLAGS}
    if missing := required.difference(frame.columns):
        raise ValueError("Falten columnes a chargers.csv: " + ", ".join(sorted(missing)))
    for column in frame:
        if column.startswith("is_") or column in {"coordinates_valid", "power_valid", "power_ge_50kw",
                "power_ge_150kw", "membership_required", "notice_required", "price_applicable_dc",
                "price_usable", "has_usable_dc_kwh_price", "provider_open_data", "has_anomaly"}:
            if not frame[column].isin(["True", "False", ""]).all():
                raise ValueError(f"Booleà normalitzat invàlid: {column}")
            frame[column] = frame[column].map({"True": True, "False": False, "": pd.NA}).astype("boolean")
    for column in ("longitude", "latitude", "power_kw", "quantity", "price_eur_per_kwh", "price_eur_per_kwh_dc"):
        if column in frame:
            frame[column] = pd.to_numeric(frame[column].replace("", pd.NA), errors="raise").astype("Float64")
    return frame


def _records(frame):
    # pandas transforma anul·lables en null JSON i conserva False/True numèrics.
    return json.loads(frame.to_json(orient="records", force_ascii=False))


def compatible_pois(frame):
    mask = pd.Series(True, index=frame.index)
    for flag in FILTER_FLAGS:
        mask &= frame[flag].eq(True).fillna(False)
    mask &= frame.power_kw.ge(50).fillna(False) & np.isfinite(frame.power_kw).fillna(False)
    mask &= (frame.longitude.between(-180, 180) & frame.latitude.between(-90, 90)).fillna(False)
    eligible = frame.loc[mask & frame.poi_id.ne("")]
    coordinates = {}
    for poi_id, longitude, latitude in eligible[["poi_id", "longitude", "latitude"]].itertuples(index=False, name=None):
        point = (float(longitude), float(latitude))
        if poi_id in coordinates and coordinates[poi_id] != point:
            raise ValueError(f"Coordenades inconsistents dins del POI {poi_id}.")
        coordinates[poi_id] = point
    # Agrupa registres simples: milers de DataFrames amb 61 columnes tenen un
    # cost de memòria molt superior al de les connexions que volem conservar.
    compatible = {}
    for row in _records(eligible):
        compatible.setdefault(row["poi_id"], []).append(row)
    all_connections = {}
    for row in _records(frame.loc[frame.poi_id.isin(compatible)]):
        all_connections.setdefault(row["poi_id"], []).append(row)
    pois = []
    for poi_id, connections in sorted(compatible.items()):
        first = connections[0]
        # Es preserven totes les connexions originals del POI (també AC), i es
        # distingeixen les compatibles per no confondre-les al futur solucionador.
        pois.append({"poi_id": str(poi_id), "station_name": first["station_name"],
                     "longitude": coordinates[poi_id][0], "latitude": coordinates[poi_id][1],
                     "compatible_connections": connections,
                     "connections": all_connections[poi_id]})
    return pois


def _unit_vectors(points):
    radians = np.radians(np.asarray(points, dtype=float))
    lon, lat = radians[:, 0], radians[:, 1]
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


class RouteSegments:
    """Projecció sobre arcs menors de cercle màxim, en metres.

    Esfera de radi mitjà IUGG: error terrestre aproximat <0,6%, sense dependre
    d'un CRS en graus ni requerir paquets GIS. Cada segment s'avalua complet.
    """

    def __init__(self, coordinates):
        coordinate_text(coordinates)
        if len(coordinates) < 2:
            raise ValueError("La geometria necessita almenys dos vèrtexs.")
        vectors = _unit_vectors(coordinates)
        a, b = vectors[:-1], vectors[1:]
        cross = np.cross(a, b)
        norm = np.linalg.norm(cross, axis=1)
        angle = np.arctan2(norm, np.sum(a * b, axis=1))
        if np.any(angle > math.pi - 1e-8):
            raise ValueError("Segment antipodal ambigu.")
        valid = angle > 1e-12
        if not valid.any():
            raise ValueError("La geometria només conté punts coincidents.")
        self.a, self.b, self.angle = a[valid], b[valid], angle[valid]
        self.normal = cross[valid] / norm[valid, None]
        self.tangent = np.cross(self.normal, self.a)
        self.lengths = self.angle * EARTH_RADIUS_M
        self.starts = np.r_[0, np.cumsum(self.lengths)[:-1]]
        self.length_m = float(self.lengths.sum())

    def project(self, point):
        coordinate_text([point])
        p = _unit_vectors([point])[0]
        along_angle = np.arctan2(self.tangent @ p, self.a @ p)
        inside = (along_angle >= 0) & (along_angle <= self.angle)
        start_distance = np.arctan2(np.linalg.norm(np.cross(self.a, p), axis=1), self.a @ p)
        end_distance = np.arctan2(np.linalg.norm(np.cross(self.b, p), axis=1), self.b @ p)
        closest_start = start_distance <= end_distance
        endpoint_distance = np.minimum(start_distance, end_distance)
        cross_track = np.arcsin(np.clip(np.abs(self.normal @ p), 0, 1))
        distance = np.where(inside, cross_track, endpoint_distance) * EARTH_RADIUS_M
        segment = int(np.argmin(distance))
        fraction = along_angle[segment] / self.angle[segment] if inside[segment] else (0 if closest_start[segment] else 1)
        return float(distance[segment]), float(self.starts[segment] + fraction * self.lengths[segment])


def select_candidates(pois, geometry, *, corridor_km=20, max_candidates=18):
    if not math.isfinite(corridor_km) or corridor_km <= 0 or max_candidates < 0:
        raise ValueError("Corredor positiu i nombre de candidats no negatiu obligatoris.")
    segments = RouteSegments(geometry["coordinates"])
    corridor = []
    for poi in pois:
        distance, progress = segments.project((poi["longitude"], poi["latitude"]))
        if distance < corridor_km * 1000:
            corridor.append({**poi, "corridor_distance_km": distance / 1000, "route_progress_km": progress / 1000})
    count = min(max_candidates, len(corridor))
    selected, remaining = [], list(corridor)
    # Objectius equidistants als centres de franges; determinista i sense preus.
    for target in (np.arange(count) + 0.5) * segments.length_m / max(count, 1) / 1000:
        chosen = min(remaining, key=lambda p: (abs(p["route_progress_km"] - target), p["corridor_distance_km"], p["poi_id"]))
        selected.append(chosen)
        remaining.remove(chosen)
    selected.sort(key=lambda p: (p["route_progress_km"], p["poi_id"]))
    progress = [0] + [p["route_progress_km"] for p in selected] + [segments.length_m / 1000]
    return selected, {"compatible_pois": len(pois), "corridor_pois": len(corridor),
                      "selected_pois": len(selected), "route_geometry_length_km": segments.length_m / 1000,
                      "max_selection_gap_km": max(b - a for a, b in zip(progress, progress[1:]))}
