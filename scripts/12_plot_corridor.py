"""Plot the OSRM base trajectory, search corridor, and candidate charging stations over Spain."""

import argparse
import json
import math
from pathlib import Path
import sys
from urllib.request import Request, urlopen

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Polygon

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

GISCO_URL = (
    "https://gisco-services.ec.europa.eu/distribution/v2/nuts/geojson/"
    "NUTS_RG_01M_2024_4326_LEVL_2.geojson"
)
EXCLUDED_NUTS_IDS = {"ES53", "ES63", "ES64", "ES70"}
EXPECTED_MAINLAND_REGIONS = 15


def read_json(path, description):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"No s'ha trobat el fitxer de {description}: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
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
    return sorted(regions, key=lambda feature: feature["properties"]["NUTS_ID"])


def polygon_rings(feature):
    geometry = feature["geometry"]
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        for ring in polygon:
            if len(ring) >= 4:
                yield ring


def extract_base_coordinates(base_geojson):
    """Extreu les coordenades [lon, lat] de la trajectòria base OSRM."""
    if base_geojson.get("type") == "FeatureCollection":
        features = base_geojson.get("features", [])
        if not features:
            raise ValueError("route_base.geojson no conté cap feature.")
        geometry = features[0].get("geometry", {})
    elif base_geojson.get("type") == "Feature":
        geometry = base_geojson.get("geometry", {})
    else:
        geometry = base_geojson

    if geometry.get("type") != "LineString" or len(geometry.get("coordinates", [])) < 2:
        raise ValueError("La geometria base d'OSRM ha de ser un LineString vàlid.")
    return [(float(pt[0]), float(pt[1])) for pt in geometry["coordinates"]]


def load_corridor_data(graph_dir):
    graph_dir = Path(graph_dir)
    nodes = read_json(graph_dir / "nodes.json", "nodes")
    base_geojson = read_json(graph_dir / "base_route.geojson", "trajectòria base OSRM")    
    summary_path = graph_dir / "summary.json"
    summary = read_json(summary_path, "resum del graf") if summary_path.exists() else {}

    base_coords = extract_base_coordinates(base_geojson)
    corridor_km = float(summary.get("corridor_km", 20.0))

    origin = next((n for n in nodes if n.get("node_id") == "origin"), nodes[0])
    destination = next((n for n in nodes if n.get("node_id") == "destination"), nodes[-1])
    candidates = [n for n in nodes if n.get("node_id") not in {"origin", "destination"}]

    return origin, destination, candidates, base_coords, corridor_km


def plot_corridor(regions, origin, destination, candidates, base_coords, corridor_km, output_path, *, show=False):
    figure, axis = plt.subplots(figsize=(11, 9))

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

    middle_latitude = (min_lat + max_lat) / 2
    axis.set_xlim(min_lon - 0.3, max_lon + 0.3)
    axis.set_ylim(min_lat - 0.2, max_lat + 0.2)
    axis.set_aspect(1 / math.cos(math.radians(middle_latitude)))

    # Dibuixa la franja aproximada del corredor (escala visual segons corridor_km)
    base_lons = [pt[0] for pt in base_coords]
    base_lats = [pt[1] for pt in base_coords]
    # Conversió aproximada: 1 grau de latitud ≈ 111.32 km (amplada total = 2 * corridor_km)
    corridor_deg = (2.0 * corridor_km) / 111.32
    figure.canvas.draw()
    pts_per_deg = axis.transData.transform((0, 1))[1] - axis.transData.transform((0, 0))[1]
    corridor_lw = max(4.0, (corridor_deg * pts_per_deg) * 72.0 / figure.dpi)

    axis.plot(base_lons, base_lats, color="#087eaf", linewidth=corridor_lw,
              alpha=0.18, solid_capstyle="round", zorder=2)
    axis.plot(base_lons, base_lats, color="#087eaf", linestyle="--",
              linewidth=2.0, zorder=3)

    # Estacions candidates del corredor
    enabled_lons, enabled_lats = [], []
    disabled_lons, disabled_lats = [], []
    for node in candidates:
        lon, lat = float(node["longitude"]), float(node["latitude"])
        options = node.get("options") or node.get("connections") or []
        if options:
            enabled_lons.append(lon)
            enabled_lats.append(lat)
        else:
            disabled_lons.append(lon)
            disabled_lats.append(lat)

    if disabled_lons:
        axis.scatter(disabled_lons, disabled_lats, marker="o", color="#8c8c8c",
                     edgecolor="white", s=45, zorder=4)
    if enabled_lons:
        axis.scatter(enabled_lons, enabled_lats, marker="^", color="#f28e2b",
                     edgecolor="white", s=65, zorder=5)

    # Origen i destinació
    orig_pt = (float(origin["longitude"]), float(origin["latitude"]))
    dest_pt = (float(destination["longitude"]), float(destination["latitude"]))
    axis.scatter(*orig_pt, color="#16803c", edgecolor="white", s=90, zorder=6)
    axis.scatter(*dest_pt, color="#d62828", edgecolor="white", s=90, zorder=6)
    axis.annotate(origin.get("name", "Origen"), orig_pt, xytext=(7, 7),
                  textcoords="offset points", fontsize=8.5, fontweight="bold", zorder=7)
    axis.annotate(destination.get("name", "Destinació"), dest_pt, xytext=(7, 7),
                  textcoords="offset points", fontsize=8.5, fontweight="bold", zorder=7)

    title = (f"Trajectòria base OSRM i corredor de cerca ({corridor_km:g} km)\n"
             f"{origin.get('name', 'Origen')} – {destination.get('name', 'Destinació')}")
    axis.set_title(title, fontsize=13, pad=12)
    axis.set_xlabel("Longitud")
    axis.set_ylabel("Latitud")
    axis.grid(color="#cccccc", linewidth=0.4, alpha=0.6, zorder=0)

    handles = [
        Line2D([0], [0], color="#087eaf", linestyle="--", linewidth=2.0, label="Trajectòria base OSRM"),
        Patch(facecolor="#087eaf", alpha=0.22, label=f"Corredor (±{corridor_km:g} km)"),
        Line2D([0], [0], marker="^", color="w", markerfacecolor="#f28e2b",
               markersize=8, label=f"Estacions candidates ({len(enabled_lons)})"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#16803c",
               markersize=8, label="Origen"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#d62828",
               markersize=8, label="Destinació"),
    ]
    if disabled_lons:
        handles.insert(3, Line2D([0], [0], marker="o", color="w", markerfacecolor="#8c8c8c",
                                 markersize=7, label=f"Sense tarifa usable ({len(disabled_lons)})"))

    axis.legend(handles=handles, loc="best", framealpha=0.95)
    figure.text(
        0.5,
        0.02,
        "Límits regionals: Eurostat GISCO, NUTS 2024 (© EuroGeographics). "
        "Trajectòria base: OpenStreetMap via OSRM.",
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


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--graph-dir", type=Path, default=ROOT / "results/osrm/barcelona_madrid",
                     help="Directori del graf OSRM (amb nodes.json i route_base.geojson).")
    cli.add_argument("--boundaries", type=Path,
                     default=ROOT / "results/maps/NUTS_RG_01M_2024_4326_LEVL_2.geojson",
                     help="GeoJSON NUTS-2; reutilitza el descarregat per 11_plot_best_route.py.")
    cli.add_argument("--output", type=Path,
                     help="Imatge PNG de sortida; per defecte results/maps/corridor_<ruta>.png.")
    cli.add_argument("--offline", action="store_true", help="No descarrega límits si falten.")
    cli.add_argument("--show", action="store_true", help="Mostra també la imatge en una finestra.")
    return cli


def run(args):
    origin, destination, candidates, base_coords, corridor_km = load_corridor_data(args.graph_dir)
    if args.boundaries.exists():
        boundary_data = read_json(args.boundaries, "límits")
    elif args.offline:
        raise FileNotFoundError(f"No existeix el GeoJSON de límits en mode offline: {args.boundaries}")
    else:
        boundary_data = fetch_boundaries(args.boundaries)

    regions = mainland_regions(boundary_data)
    default_name = f"corridor_{args.graph_dir.name}.png"
    output_path = args.output or (ROOT / "results/maps" / default_name)
    output = plot_corridor(
        regions, origin, destination, candidates, base_coords, corridor_km, output_path, show=args.show
    )
    print(f"Imatge del corredor desada: {output}")
    print(f"Estacions candidates representades: {len(candidates)} (corredor ±{corridor_km:g} km).")
    return output


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        run(args)
    except (FileNotFoundError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())