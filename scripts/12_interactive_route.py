"""Finestra interactiva per comparar rutes RCSP i MILP en ciutats peninsulars."""

import hashlib
import importlib.util
import json
import math
import queue
import subprocess
import sys
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

import matplotlib

matplotlib.use("Agg")

from PIL import Image, ImageTk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ev_route.milp import solve_milp
from ev_route.osrm import write_json
from ev_route.rcsp import Config, solve as solve_rcsp
from ev_route.rcsp_io import load_experiment

CITY_COORDINATES = {
    "A Coruña": (-8.4115, 43.3623),
    "Alicante": (-0.4907, 38.3452),
    "Barcelona": (2.1734, 41.3851),
    "Bilbao": (-2.9350, 43.2630),
    "Cádiz": (-6.2886, 36.5271),
    "Córdoba": (-4.7794, 37.8882),
    "Granada": (-3.5986, 37.1773),
    "Madrid": (-3.7038, 40.4168),
    "Málaga": (-4.4214, 36.7213),
    "Murcia": (-1.1307, 37.9922),
    "Oviedo": (-5.8494, 43.3614),
    "Pamplona": (-1.6440, 42.8125),
    "Salamanca": (-5.6635, 40.9701),
    "San Sebastián": (-1.9812, 43.3183),
    "Santander": (-3.8100, 43.4623),
    "Santiago de Compostela": (-8.5448, 42.8782),
    "Sevilla": (-5.9845, 37.3891),
    "Tarragona": (1.2445, 41.1189),
    "Valencia": (-0.3763, 39.4699),
    "Valladolid": (-4.7245, 41.6523),
    "Vigo": (-8.7207, 42.2406),
    "Zaragoza": (-0.8891, 41.6488),
}

DEFAULT_MAX_CANDIDATES = 18
DEFAULT_CORRIDOR_KM = 20
DEFAULT_RESERVE_KWH = 6
DEFAULT_VEHICLE_MAX_DC_KW = 150
DEFAULT_STOP_MINUTES = 5


def load_plotter():
    path = ROOT / "scripts/11_plot_best_route.py"
    spec = importlib.util.spec_from_file_location("plot_best_route", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No s'ha pogut carregar el plotter: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plotter = load_plotter()


def validate_selection(origin_name, destination_name, lambda_value):
    if origin_name not in CITY_COORDINATES or destination_name not in CITY_COORDINATES:
        raise ValueError("Selecciona dues ciutats de la llista.")
    if origin_name == destination_name:
        raise ValueError("L'origen i la destinació han de ser diferents.")
    try:
        weight = float(lambda_value)
    except (TypeError, ValueError) as error:
        raise ValueError("Lambda ha de ser un nombre finit i no negatiu.") from error
    if not math.isfinite(weight) or weight < 0:
        raise ValueError("Lambda ha de ser un nombre finit i no negatiu.")
    return CITY_COORDINATES[origin_name], CITY_COORDINATES[destination_name], weight


def slugify(value):
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = "".join(character.lower() if character.isalnum() else "_" for character in normalized)
    return "_".join(part for part in slug.split("_") if part)


def graph_cache_is_current(graph_dir, origin_name, destination_name, origin, destination):
    required = ("nodes.json", "arcs.json", "summary.json")
    if not all((graph_dir / name).is_file() for name in required):
        return False

    summary = json.loads((graph_dir / "summary.json").read_text(encoding="utf-8"))
    if (summary.get("origin", {}).get("name") != origin_name
            or summary.get("origin", {}).get("coordinates") != list(origin)
            or summary.get("destination", {}).get("name") != destination_name
            or summary.get("destination", {}).get("coordinates") != list(destination)
            or summary.get("corridor_km") != DEFAULT_CORRIDOR_KM
            or summary.get("max_candidates") != DEFAULT_MAX_CANDIDATES
            or summary.get("reserve_kwh") != DEFAULT_RESERVE_KWH):
        return False

    inputs = {
        ROOT / "data/processed/chargers.csv",
        ROOT / "data/processed/e_cars.csv",
    }
    recorded_hashes = summary.get("input_sha256", {})
    return all(
        recorded_hashes.get(str(path.relative_to(ROOT))) == hashlib.sha256(path.read_bytes()).hexdigest()
        for path in inputs
    )


def build_graph(graph_dir, origin_name, destination_name, origin, destination):
    command = [
        sys.executable,
        "-B",
        str(ROOT / "scripts/07_build_route_graph.py"),
        "--origin", str(origin[0]), str(origin[1]),
        "--destination", str(destination[0]), str(destination[1]),
        "--origin-name", origin_name,
        "--destination-name", destination_name,
        "--corridor-km", str(DEFAULT_CORRIDOR_KM),
        "--max-candidates", str(DEFAULT_MAX_CANDIDATES),
        "--reserve-kwh", str(DEFAULT_RESERVE_KWH),
        "--output-dir", str(graph_dir),
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode:
        output = (completed.stdout + "\n" + completed.stderr).strip()
        raise RuntimeError("No s'ha pogut construir el graf OSRM.\n" + output[-4000:])


def result_description(model_name, result):
    if not result.get("feasible"):
        diagnosis = result.get("diagnosis", {}).get("message", "No s'ha trobat una ruta factible.")
        return f"{model_name}: sense ruta factible.\n{diagnosis}"

    names = {visit["node_id"]: visit["name"] for visit in result.get("visits", [])}
    route = " → ".join(names.get(node_id, node_id) for node_id in result["route"])
    details = [
        f"Ruta: {route}",
        f"Distància: {result['distance_km']:.1f} km",
        f"Temps total: {result['total_minutes']:.1f} min",
        f"Cost: {result['cost_eur']:.2f} €",
        f"Objectiu: {result['objective_min']:.2f} min equivalents",
        f"Càlcul: {result['computation_seconds']:.2f} s",
    ]
    if model_name == "RCSP":
        details.append(f"Estats explorats: {result.get('states_explored', 'n/d')}")
    else:
        details.append(f"Nodos explorats per HiGHS: {result.get('mip_node_count', 'n/d')}")
        details.append(f"Gap MIP: {result.get('mip_gap', 'n/d')}")
    return "\n".join(details)


class InteractiveRouteApp:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.root.title("Comparador de rutes EV: RCSP i MILP")
        self.root.geometry("1220x900")
        self.root.minsize(900, 650)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        controls = ttk.LabelFrame(root, text="Configuració de la ruta", padding=10)
        controls.pack(fill="x", padx=10, pady=10)

        self.origin_var = tk.StringVar(value="Barcelona")
        self.destination_var = tk.StringVar(value="Madrid")
        self.lambda_var = tk.DoubleVar(value=0)

        ttk.Label(controls, text="Origen").grid(row=0, column=0, sticky="w", padx=5)
        self.origin_box = ttk.Combobox(
            controls, textvariable=self.origin_var, values=tuple(CITY_COORDINATES),
            state="readonly", width=24,
        )
        self.origin_box.grid(row=1, column=0, sticky="ew", padx=5)

        ttk.Label(controls, text="Destinació").grid(row=0, column=1, sticky="w", padx=5)
        self.destination_box = ttk.Combobox(
            controls, textvariable=self.destination_var, values=tuple(CITY_COORDINATES),
            state="readonly", width=24,
        )
        self.destination_box.grid(row=1, column=1, sticky="ew", padx=5)

        self.lambda_scale = tk.Scale(
            controls, label="Lambda (min/€)", variable=self.lambda_var,
            from_=0, to=20, resolution=0.5, orient="horizontal",
            length=340, showvalue=True,
        )
        self.lambda_scale.grid(row=0, column=2, rowspan=2, sticky="ew", padx=12)

        self.run_button = ttk.Button(controls, text="Calcular RCSP y MILP", command=self.start)
        self.run_button.grid(row=1, column=3, sticky="ew", padx=5)

        self.status_var = tk.StringVar(value="Selecciona origen, destino y lambda.")
        self.status_label = ttk.Label(root, textvariable=self.status_var, padding=(12, 4))
        self.status_label.pack(fill="x")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.tabs = {}
        self.info_labels = {}
        self.image_labels = {}
        for model_name in ("RCSP", "MILP"):
            frame = ttk.Frame(self.notebook, padding=8)
            self.notebook.add(frame, text=model_name)
            info = ttk.Label(frame, text="Encara no s'ha calculat cap ruta.", justify="left")
            info.pack(fill="x", pady=(0, 8))
            image = ttk.Label(frame, anchor="center")
            image.pack(fill="both", expand=True)
            self.tabs[model_name] = frame
            self.info_labels[model_name] = info
            self.image_labels[model_name] = image

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.run_button.configure(state=state)
        self.origin_box.configure(state="disabled" if busy else "readonly")
        self.destination_box.configure(state="disabled" if busy else "readonly")
        self.lambda_scale.configure(state=state)

    def start(self):
        try:
            origin, destination, weight = validate_selection(
                self.origin_var.get(), self.destination_var.get(), self.lambda_var.get()
            )
        except ValueError as error:
            messagebox.showerror("Selecció no vàlida", str(error), parent=self.root)
            return

        origin_name, destination_name = self.origin_var.get(), self.destination_var.get()
        route_slug = f"{slugify(origin_name)}_to_{slugify(destination_name)}"
        lambda_slug = f"{weight:g}".replace(".", "p")
        run_id = f"{route_slug}_lambda_{lambda_slug}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
        self.set_busy(True)
        self.status_var.set("Iniciant el càlcul...")
        self.notebook.select(self.tabs["RCSP"])
        threading.Thread(
            target=self.run_pipeline,
            args=(origin_name, destination_name, origin, destination, weight, route_slug, run_id),
            daemon=True,
        ).start()
        self.root.after(100, self.poll_events)

    def run_pipeline(self, origin_name, destination_name, origin, destination, weight, route_slug, run_id):
        try:
            graph_dir = ROOT / "results/osrm/interactive" / route_slug
            if graph_cache_is_current(graph_dir, origin_name, destination_name, origin, destination):
                self.events.put(("status", "Reutilitzant el graf OSRM en memòria cau."))
            else:
                self.events.put(("status", "Construint el graf de carretera amb OSRM..."))
                build_graph(graph_dir, origin_name, destination_name, origin, destination)

            nodes, arcs, metadata = load_experiment(
                graph_dir,
                ROOT / "data/processed/e_cars.csv",
                connector_ids=("33",),
                price_mode="known",
            )
            capacity = metadata["graph_battery_kwh"]
            if capacity is None:
                raise ValueError("El graf no conté capacitat de bateria.")
            config = Config(
                capacity, capacity, metadata["graph_reserve_kwh"],
                1, 1, DEFAULT_VEHICLE_MAX_DC_KW, DEFAULT_STOP_MINUTES, weight,
            )
            run_dir = ROOT / "results/interactive" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            map_dir = ROOT / "results/maps/interactive" / run_id
            boundary_path = ROOT / "results/maps/NUTS_RG_01M_2024_4326_LEVL_2.geojson"
            boundary_data = None

            def save_map(model_name, result, result_path):
                nonlocal boundary_data
                if not result.get("feasible"):
                    return None, None
                try:
                    if boundary_data is None:
                        boundary_data = (
                            plotter.read_json(boundary_path, "límits")
                            if boundary_path.exists()
                            else plotter.fetch_boundaries(boundary_path)
                        )
                    route_result, route_nodes = plotter.load_route_data(result_path, graph_dir)
                    regions = plotter.mainland_regions(boundary_data)
                    geometries, _ = plotter.fetch_route_geometries(
                        route_result["route"],
                        route_nodes,
                        ROOT / "results/osrm/cache",
                        base_url="https://router.project-osrm.org",
                        timeout=60,
                        offline=False,
                    )
                    image_path = map_dir / f"{model_name.lower()}.png"
                    return plotter.plot_route(
                        regions, route_result, route_nodes, geometries, image_path,
                    ), None
                except (OSError, ValueError, KeyError, TypeError, plotter.OSRMError) as error:
                    return None, str(error)

            self.events.put(("status", "Resolviendo primero el RCSP..."))
            rcsp_result = solve_rcsp(nodes, arcs, "origin", "destination", config)
            rcsp_result.update({"case": route_slug, "metadata": metadata})
            rcsp_path = run_dir / "rcsp.json"
            write_json(rcsp_path, rcsp_result)
            rcsp_image, rcsp_map_error = save_map("rcsp", rcsp_result, rcsp_path)
            self.events.put(("result", "RCSP", rcsp_result, rcsp_image, rcsp_map_error))

            self.events.put(("status", "RCSP mostrado; resolviendo ahora el MILP..."))
            milp_result = solve_milp(nodes, arcs, "origin", "destination", config)
            milp_result.update({"case": route_slug, "metadata": metadata})
            milp_path = run_dir / "milp.json"
            write_json(milp_path, milp_result)
            milp_image, milp_map_error = save_map("milp", milp_result, milp_path)
            self.events.put(("result", "MILP", milp_result, milp_image, milp_map_error))
        except Exception as error:
            self.events.put(("error", f"{type(error).__name__}: {error}"))

    def poll_events(self):
        try:
            event = self.events.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll_events)
            return

        if event[0] == "status":
            self.status_var.set(event[1])
        elif event[0] == "result":
            _, model_name, result, image_path, map_error = event
            details = result_description(model_name, result)
            if map_error:
                details += f"\nNo s'ha pogut generar el mapa: {map_error}"
            self.info_labels[model_name].configure(text=details)
            if image_path is not None:
                with Image.open(image_path) as source:
                    image = source.copy()
                image.thumbnail((1080, 700), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image)
                self.image_labels[model_name].configure(image=photo)
                self.image_labels[model_name].image = photo
            self.notebook.select(self.tabs[model_name])
            if model_name == "RCSP":
                self.status_var.set("RCSP listo y visible; el MILP se está calculando.")
            else:
                self.status_var.set("RCSP y MILP completados.")
                self.set_busy(False)
        elif event[0] == "error":
            self.status_var.set("El cálculo ha fallado.")
            self.set_busy(False)
            messagebox.showerror("Error al calcular la ruta", event[1], parent=self.root)

        if self.busy:
            self.root.after(100, self.poll_events)

    def close(self):
        if self.busy:
            messagebox.showwarning(
                "Cálculo en curso",
                "Espera a que termine el cálculo antes de cerrar la ventana.",
                parent=self.root,
            )
            return
        self.root.destroy()


def main():
    root = tk.Tk()
    InteractiveRouteApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
