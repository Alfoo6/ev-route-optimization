"""Plot a feasible MILP route over Spain's peninsular autonomous communities."""

import argparse
import json
import math
from pathlib import Path
import sys
from urllib.request import Request, urlopen

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon
from matplotlib.ticker import FuncFormatter, MaxNLocator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.osrm import OSRMClient, OSRMError


GISCO_URL = (
    "https://gisco-services.ec.europa.eu/distribution/v2/nuts/geojson/"
    "NUTS_RG_01M_2024_4326_LEVL_2.geojson"
)
EXCLUDED_NUTS_IDS = {"ES53", "ES63", "ES64", "ES70"}
EXPECTED_MAINLAND_REGIONS = 15


def read_json(path, description):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError(f"{description} JSON invàlid a {path}: {error}") from error


def fetch_boundaries(path):
    request = Request(
        GISCO_URL,
        headers={"User-Agent": "ev-route-optimization/1.0", "Accept": "application/geo+json"},
    )
    try:
        with urlopen(request, timeout=60) as response:
            data = response.read()
    except OSError as error:
        raise OSError(f"No s'han pogut descarregar els límits de GISCO: {error}") from error

    try:
        payload = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("GISCO ha retornat un GeoJSON invàlid.") from error
    mainland_regions(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return payload


def mainland_regions(payload):
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise ValueError("Els límits han de ser un GeoJSON FeatureCollection.")
    features = payload.get("features")
    if not isinstance(features, list):
        raise ValueError("El GeoJSON de límits no conté features.")

    regions = []
    for feature in features:
        if not isinstance(feature, dict):
            raise ValueError("El GeoJSON de límits conté una feature invàlida.")
        properties = feature.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError("Una feature regional no conté propietats vàlides.")
        if (properties.get("CNTR_CODE") == "ES"
                and str(properties.get("LEVL_CODE")) == "2"
                and properties.get("NUTS_ID") not in EXCLUDED_NUTS_IDS):
            regions.append(feature)

    if len(regions) != EXPECTED_MAINLAND_REGIONS:
        raise ValueError(
            f"S'esperaven {EXPECTED_MAINLAND_REGIONS} comunitats autònomes peninsulars NUTS-2; "
            f"se n'han trobat {len(regions)}."
        )
    for feature in regions:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") not in {"Polygon", "MultiPolygon"}:
            raise ValueError(f"Geometria regional no admesa: {feature['properties'].get('NUTS_ID')}.")
    return sorted(regions, key=lambda feature: feature["properties"]["NUTS_ID"])


def polygon_rings(feature):
    geometry = feature["geometry"]
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            if len(ring) >= 4:
                yield ring


def load_route_data(result_path, graph_dir):
    result = read_json(result_path, "resultat")
    if not isinstance(result, dict):
        raise ValueError("El resultat MILP ha de ser un objecte JSON.")
    if result.get("feasible") is not True:
        raise ValueError(f"El resultat no conté una ruta factible: {result.get('solver_status')}.")
    route = result.get("route")
    if not isinstance(route, list) or not route:
        raise ValueError("El resultat no conté una ruta.")

    raw_nodes = read_json(Path(graph_dir) / "nodes.json", "nodes")
    if not isinstance(raw_nodes, list):
        raise ValueError("nodes.json ha de contenir una llista.")
    nodes = {}
    for node in raw_nodes:
        if not isinstance(node, dict):
            raise ValueError("nodes.json conté un node invàlid.")
        node_id = node.get("node_id")
        longitude, latitude = node.get("longitude"), node.get("latitude")
        if (node_id is None or type(longitude) not in (int, float) or type(latitude) not in (int, float)
                or not math.isfinite(longitude) or not math.isfinite(latitude)
                or not -180 <= longitude <= 180 or not -90 <= latitude <= 90):
            raise ValueError(f"Node sense coordenades numèriques vàlides: {node_id}.")
        nodes[node_id] = (float(longitude), float(latitude))

    missing = [node_id for node_id in route if node_id not in nodes]
    if missing:
        raise ValueError("Falten coordenades al graf per als nodes: " + ", ".join(map(str, missing)))
    return result, nodes


def fetch_route_geometries(route, nodes, cache_dir, *, base_url, timeout, offline):
    if len(route) < 2:
        return [], 0
    client = OSRMClient(
        cache_dir,
        base_url,
        timeout=timeout,
        max_requests=len(route) - 1,
        offline=offline,
    )
    geometries = []
    for source, target in zip(route, route[1:]):
        geometry = client.route(nodes[source], nodes[target])["geometry"]
        if geometry.get("type") != "LineString" or len(geometry.get("coordinates", [])) < 2:
            raise ValueError(f"OSRM no ha retornat una geometria de carretera per a {source} -> {target}.")
        geometries.append(geometry["coordinates"])
    return geometries, client.requests


def format_longitude(value, _pos=None):
    """Formata la longitud en graus amb hemisferi en català (O / E)."""
    rounded = round(float(value), 4)
    if abs(rounded) < 1e-9:
        return "0°"
    hemisphere = "O" if rounded < 0 else "E"
    return f"{abs(rounded):g}° {hemisphere}"


def format_latitude(value, _pos=None):
    """Formata la latitud en graus amb hemisferi en català (N / S)."""
    rounded = round(float(value), 4)
    if abs(rounded) < 1e-9:
        return "0°"
    hemisphere = "N" if rounded > 0 else "S"
    return f"{abs(rounded):g}° {hemisphere}"


def plot_route(regions, result, nodes, route_geometries, output_path, *, show=False):
    route = result["route"]
    visits = {visit["node_id"]: visit for visit in result.get("visits", [])}
    stops = {stop["node_id"]: stop for stop in result.get("stops", [])}
    figure, axis = plt.subplots(figsize=(11, 9))
    axis.set_facecolor("#eef4f8")

    min_lon, min_lat = float("inf"), float("inf")
    max_lon, max_lat = float("-inf"), float("-inf")
    for feature in regions:
        for ring in polygon_rings(feature):
            coordinates = [(point[0], point[1]) for point in ring]
            min_lon = min(min_lon, *(point[0] for point in coordinates))
            max_lon = max(max_lon, *(point[0] for point in coordinates))
            min_lat = min(min_lat, *(point[1] for point in coordinates))
            max_lat = max(max_lat, *(point[1] for point in coordinates))
            axis.add_patch(Polygon(
                coordinates,
                closed=True,
                facecolor="#f5f3ed",
                edgecolor="#777777",
                linewidth=0.8,
                zorder=1,
            ))

    for geometry in route_geometries:
        longitudes = [point[0] for point in geometry]
        latitudes = [point[1] for point in geometry]
        axis.plot(longitudes, latitudes, color="#087eaf", linewidth=2.5, zorder=3)

    route_coordinates = [nodes[node_id] for node_id in route]
    axis.scatter(*route_coordinates[0], color="#16803c", edgecolor="white", s=85, zorder=5)
    axis.scatter(*route_coordinates[-1], color="#d62828", edgecolor="white", s=85, zorder=5)
    if route[0] in visits:
        axis.annotate(visits[route[0]]["name"], route_coordinates[0], xytext=(7, 7),
                      textcoords="offset points", fontsize=8, zorder=6)
    if route[-1] in visits:
        axis.annotate(visits[route[-1]]["name"], route_coordinates[-1], xytext=(7, 7),
                      textcoords="offset points", fontsize=8, zorder=6)

    for node_id, stop in stops.items():
        longitude, latitude = nodes[node_id]
        axis.scatter(longitude, latitude, marker="D", color="#f28e2b", edgecolor="white",
                     s=65, zorder=6)
        axis.annotate(
            f"{stop['name']} (+{stop['charged_kwh']:.1f} kWh)",
            (longitude, latitude),
            xytext=(7, 7),
            textcoords="offset points",
            fontsize=8,
            zorder=7,
        )

    lambda_value = result.get("config", {}).get("lambda_min_eur")
    title = "Ruta òptima del vehicle elèctric"
    if lambda_value is not None:
        title += f"  (λ = {lambda_value:g} min/€)"
    axis.set_title(title, fontsize=14, fontweight="bold", color="#1e293b", pad=14)
    axis.set_xlabel("Longitud", fontsize=9.5, color="#334155", labelpad=8)
    axis.set_ylabel("Latitud", fontsize=9.5, color="#334155", labelpad=8)
    axis.set_xlim(min_lon - 0.3, max_lon + 0.3)
    axis.set_ylim(min_lat - 0.2, max_lat + 0.2)
    middle_latitude = (min_lat + max_lat) / 2
    axis.set_aspect(1 / math.cos(math.radians(middle_latitude)))
    axis.xaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 5, 10]))
    axis.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 5, 10]))
    axis.xaxis.set_major_formatter(FuncFormatter(format_longitude))
    axis.yaxis.set_major_formatter(FuncFormatter(format_latitude))
    axis.tick_params(axis="both", colors="#475569", labelsize=9, length=4, width=0.8, pad=5)
    for spine in axis.spines.values():
        spine.set_color("#b8c0c8")
        spine.set_linewidth(0.8)
    axis.grid(color="#cbd5e1", linestyle="--", linewidth=0.55, alpha=0.8, zorder=0)

    handles = [
        Line2D([0], [0], color="#087eaf", linewidth=2.5, label="Tram per carretera (OSRM)"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#16803c",
               markersize=8, label="Origen"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#d62828",
               markersize=8, label="Destinació"),
        Line2D([0], [0], marker="D", color="w", markerfacecolor="#f28e2b",
               markersize=7, label="Recàrrega"),
    ]
    axis.legend(handles=handles, loc="best", framealpha=0.95)
    figure.text(
        0.5,
        0.02,
        "Límits regionals: Eurostat GISCO, NUTS 2024 (© EuroGeographics). "
        "Carreteres: OpenStreetMap via OSRM.",
        ha="center",
        fontsize=8,
        color="#555555",
    )
    figure.tight_layout(rect=(0, 0.045, 1, 1))
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=180, bbox_inches="tight")
    if show:
        plt.show()
    plt.close(figure)
    return output_path


def plot_battery_profile(result, arcs_by_pair, output_path, *, title_prefix="Perfil de bateria"):
    """Genera el gràfic de l'evolució del % de bateria i kWh al llarg de la ruta."""
    visits = result.get("visits", [])
    if not result.get("feasible") or not visits:
        raise ValueError("Cal una ruta factible amb visites per dibuixar el perfil de bateria.")

    cfg = result.get("config", {})
    capacity = float(cfg.get("capacity_kwh") or 1.0)
    reserve_kwh = float(cfg.get("reserve_kwh") or 0.0)
    dest_min_kwh = cfg.get("destination_min_kwh")
    dest_min_kwh = float(dest_min_kwh) if dest_min_kwh is not None else reserve_kwh

    figure, axis = plt.subplots(figsize=(6.8, 5.4))
    axis.set_facecolor("#f8fafc")

    cum_km = 0.0
    x_positions = [0.0]
    stop_counter = 0

    for idx in range(len(visits) - 1):
        current = visits[idx]
        nxt = visits[idx + 1]
        arc = (arcs_by_pair or {}).get((current["node_id"], nxt["node_id"]))
        leg_km = float(arc.distance_km) if arc is not None else (
            float(result.get("distance_km", 0.0)) / max(1, len(visits) - 1)
        )
        next_km = cum_km + leg_km
        dep_pct = float(current["departure_energy_kwh"]) / capacity * 100.0
        arr_pct = float(nxt["arrival_energy_kwh"]) / capacity * 100.0
        axis.plot([cum_km, next_km], [dep_pct, arr_pct], color="#087eaf", linewidth=2.3, zorder=3)

        nxt_dep_kwh = float(nxt["departure_energy_kwh"])
        nxt_arr_kwh = float(nxt["arrival_energy_kwh"])
        if idx + 1 < len(visits) - 1 and nxt_dep_kwh > nxt_arr_kwh + 1e-5:
            stop_counter += 1
            nxt_dep_pct = nxt_dep_kwh / capacity * 100.0
            charged_kwh = nxt_dep_kwh - nxt_arr_kwh
            axis.plot([next_km, next_km], [arr_pct, nxt_dep_pct], color="#f28e2b", linewidth=2.6, zorder=4)
            axis.scatter([next_km, next_km], [arr_pct, nxt_dep_pct], marker="D", color="#f28e2b",
                         edgecolor="white", s=46, zorder=5)
            axis.annotate(
                f"#{stop_counter} (+{charged_kwh:.1f} kWh)",
                (next_km, nxt_dep_pct),
                xytext=(5, 4),
                textcoords="offset points",
                fontsize=7.5,
                color="#9a3412",
                zorder=6,
            )

        cum_km = next_km
        x_positions.append(cum_km)

    initial_pct = float(visits[0]["departure_energy_kwh"]) / capacity * 100.0
    final_pct = float(visits[-1]["arrival_energy_kwh"]) / capacity * 100.0
    axis.scatter([0.0], [initial_pct], color="#16803c", edgecolor="white", s=70, zorder=6, label="Origen")
    axis.scatter([cum_km], [final_pct], color="#d62828", edgecolor="white", s=70, zorder=6, label="Destinació")

    reserve_pct = reserve_kwh / capacity * 100.0
    axis.axhspan(0, reserve_pct, color="#fee2e2", alpha=0.5, zorder=1)
    axis.axhline(reserve_pct, color="#dc2626", linestyle="--", linewidth=1.2, zorder=2,
                 label=f"Reserva ({reserve_pct:.0f}% · {reserve_kwh:.1f} kWh)")

    if dest_min_kwh > reserve_kwh + 1e-5:
        dest_min_pct = dest_min_kwh / capacity * 100.0
        axis.axhline(dest_min_pct, color="#7c3aed", linestyle=":", linewidth=1.3, zorder=2,
                     label=f"Mín. arribada ({dest_min_pct:.0f}% · {dest_min_kwh:.1f} kWh)")

    x_max = max(cum_km, 1.0)
    axis.set_xlim(-x_max * 0.03, x_max * 1.06)
    axis.set_ylim(0, 106)
    axis.yaxis.set_major_formatter(FuncFormatter(lambda y, _pos: f"{y:g}%"))
    axis.set_title(title_prefix, fontsize=12, fontweight="bold", color="#1e293b", pad=10)
    axis.set_xlabel("Distància acumulada (km)", fontsize=9.5, color="#334155", labelpad=6)
    axis.set_ylabel("Bateria (% SoC)", fontsize=9.5, color="#334155", labelpad=6)
    axis.tick_params(axis="both", colors="#475569", labelsize=8.5)
    for spine in axis.spines.values():
        spine.set_color("#b8c0c8")
        spine.set_linewidth(0.8)
    axis.grid(color="#cbd5e1", linestyle="--", linewidth=0.55, alpha=0.8, zorder=0)

    right_axis = axis.twinx()
    right_axis.set_ylim(0, 1.06 * capacity)
    right_axis.set_ylabel("Energia (kWh)", fontsize=9, color="#64748b", labelpad=6)
    right_axis.tick_params(axis="y", colors="#64748b", labelsize=8.5)
    for spine in right_axis.spines.values():
        spine.set_color("#b8c0c8")
        spine.set_linewidth(0.8)

    handles = [
        Line2D([0], [0], color="#087eaf", linewidth=2.3, label="Conducció"),
        Line2D([0], [0], color="#f28e2b", marker="D", markersize=6, linewidth=2.4, label="Recàrrega"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#16803c", markersize=7, label="Origen"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#d62828", markersize=7, label="Destinació"),
        Line2D([0], [0], color="#dc2626", linestyle="--", linewidth=1.2,
               label=f"Reserva ({reserve_pct:.0f}% · {reserve_kwh:.1f} kWh)"),
    ]
    if dest_min_kwh > reserve_kwh + 1e-5:
        dest_min_pct = dest_min_kwh / capacity * 100.0
        handles.append(Line2D([0], [0], color="#7c3aed", linestyle=":", linewidth=1.3,
                              label=f"Mín. arribada ({dest_min_pct:.0f}% · {dest_min_kwh:.1f} kWh)"))
    axis.legend(handles=handles, loc="best", fontsize=8, framealpha=0.92)

    figure.tight_layout()
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=160, bbox_inches="tight")
    plt.close(figure)
    return output_path


def next_available_path(path):
    path = Path(path)
    if not path.exists():
        return path
    index = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--result", type=Path, required=True, help="JSON de sortida de 10_solve_milp.py.")
    cli.add_argument("--graph-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid",
                     help="Directori que conté nodes.json.")
    cli.add_argument("--boundaries", type=Path,
                     default=ROOT / "results/maps/NUTS_RG_01M_2024_4326_LEVL_2.geojson",
                     help="GeoJSON NUTS-2; si no existeix, es descarrega de GISCO.")
    cli.add_argument("--output", type=Path,
                     help="Imatge PNG de sortida; per defecte s'escull un nom lliure a results/maps.")
    cli.add_argument("--cache-dir", type=Path, default=ROOT / "results/osrm/cache",
                     help="Cau de geometries de ruta OSRM.")
    cli.add_argument("--base-url", default="https://router.project-osrm.org")
    cli.add_argument("--timeout", type=float, default=60)
    cli.add_argument("--offline", action="store_true", help="No consulta xarxa; requereix dades a la cau.")
    cli.add_argument("--show", action="store_true", help="Mostra també la imatge en una finestra.")
    return cli


def run(args):
    result, nodes = load_route_data(args.result, args.graph_dir)
    if args.boundaries.exists():
        boundary_data = read_json(args.boundaries, "límits")
    elif args.offline:
        raise FileNotFoundError(f"No existeix el GeoJSON de límits en mode offline: {args.boundaries}")
    else:
        boundary_data = fetch_boundaries(args.boundaries)
    regions = mainland_regions(boundary_data)
    geometries, requests = fetch_route_geometries(
        result["route"],
        nodes,
        args.cache_dir,
        base_url=args.base_url,
        timeout=args.timeout,
        offline=args.offline,
    )
    output_path = args.output or next_available_path(ROOT / "results/maps/best_route.png")
    output = plot_route(regions, result, nodes, geometries, output_path, show=args.show)
    print(f"Imatge desada: {output}")
    print(f"Trams per carretera: {len(geometries)}; peticions OSRM noves: {requests}.")
    return output


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        run(args)
    except (FileNotFoundError, OSError, ValueError, KeyError, TypeError, OSRMError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
