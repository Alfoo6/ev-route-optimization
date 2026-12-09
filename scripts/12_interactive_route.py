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
from ev_route.vehicles import (
    DEFAULT_VEHICLE_KEY,
    DEFAULT_VEHICLE_MAX_DC_KW,
    add_custom_vehicle,
    load_experiment_for_vehicle,
    load_vehicle_catalog,
    vehicle_key,
)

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
DEFAULT_STOP_MINUTES = 5
CATALOG_VEHICLES_REL = Path("data/processed/e_cars.csv")
CUSTOM_VEHICLES_REL = Path("data/processed/custom_e_cars.csv")


def load_plotter():
    path = ROOT / "scripts/11_plot_best_route.py"
    spec = importlib.util.spec_from_file_location("plot_best_route", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No s'ha pogut carregar el mòdul de mapes: {path}")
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


def validate_battery_parameters(capacity_kwh, max_dc_kw, start_pct, end_pct, reserve_kwh=DEFAULT_RESERVE_KWH):
    """Valida capacitat, potència DC i percentatges de bateria de sortida i d'arribada."""
    try:
        capacity = float(str(capacity_kwh).replace(",", "."))
        dc_kw = float(str(max_dc_kw).replace(",", "."))
        initial_pct = float(start_pct)
        arrival_pct = float(end_pct)
    except (TypeError, ValueError) as error:
        raise ValueError("La capacitat, la potència DC i els percentatges han de ser numèrics.") from error

    if not math.isfinite(capacity) or capacity <= reserve_kwh:
        raise ValueError(f"La capacitat útil ha de ser superior a la reserva de seguretat ({reserve_kwh:g} kWh).")
    if not math.isfinite(dc_kw) or dc_kw <= 0:
        raise ValueError("La potència màxima DC ha de ser un nombre positiu.")
    if not math.isfinite(initial_pct) or not 0 <= initial_pct <= 100:
        raise ValueError("El percentatge de sortida ha d'estar entre 0% i 100%.")
    if not math.isfinite(arrival_pct) or not 0 <= arrival_pct <= 100:
        raise ValueError("El percentatge mínim d'arribada ha d'estar entre 0% i 100%.")

    initial_kwh = capacity * initial_pct / 100.0
    if initial_kwh < reserve_kwh - 1e-9:
        min_start_pct = reserve_kwh / capacity * 100.0
        raise ValueError(
            f"La bateria de sortida ({initial_kwh:.1f} kWh) és inferior a la reserva ({reserve_kwh:g} kWh). "
            f"Cal sortir com a mínim amb un {min_start_pct:.1f}%."
        )
    initial_kwh = min(capacity, max(float(reserve_kwh), initial_kwh))
    destination_min_kwh = min(capacity, max(float(reserve_kwh), capacity * arrival_pct / 100.0))
    return {
        "capacity_kwh": capacity,
        "max_dc_kw": dc_kw,
        "start_pct": initial_pct,
        "end_pct": arrival_pct,
        "initial_kwh": initial_kwh,
        "destination_min_kwh": destination_min_kwh,
    }


def slugify(value):
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = "".join(character.lower() if character.isalnum() else "_" for character in normalized)
    return "_".join(part for part in slug.split("_") if part)


def format_duration(minutes):
    if minutes is None or not math.isfinite(minutes):
        return "n/d"
    if minutes < 60:
        return f"{minutes:.1f} min"
    total_rounded = round(minutes)
    hours, mins = divmod(total_rounded, 60)
    return f"{hours} h {mins:02d} min ({minutes:.1f} min)"


def format_percent(energy_kwh, capacity_kwh):
    if capacity_kwh <= 0:
        return 0.0
    return energy_kwh / capacity_kwh * 100.0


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
        ROOT / CATALOG_VEHICLES_REL,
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


def compute_route_metrics(result, metadata=None):
    """Calcula mètriques resumides de temps, distància, diners i energia."""
    if not result.get("feasible"):
        return {"feasible": False}
    cfg = result.get("config", {})
    capacity = float(cfg.get("capacity_kwh") or (metadata or {}).get("graph_battery_kwh") or 1.0)
    initial_kwh = float(cfg.get("initial_kwh", capacity))
    final_kwh = float(result.get("final_energy_kwh", 0.0))
    min_kwh = float(result.get("validation", {}).get("minimum_energy_kwh", final_kwh))
    distance = float(result.get("distance_km", 0.0))
    charged = float(result.get("charged_kwh", 0.0))
    cost = float(result.get("cost_eur", 0.0))
    total_min = float(result.get("total_minutes", 0.0))
    base_dist = (metadata or {}).get("base_route_distance_km")
    base_dur = (metadata or {}).get("base_route_duration_min")
    return {
        "feasible": True,
        "capacity_kwh": capacity,
        "distance_km": distance,
        "base_distance_km": base_dist,
        "detour_km": None if base_dist is None else max(0.0, distance - float(base_dist)),
        "total_minutes": total_min,
        "base_duration_min": base_dur,
        "detour_minutes": None if base_dur is None else max(0.0, total_min - float(base_dur)),
        "driving_minutes": float(result.get("driving_minutes", 0.0)),
        "charging_minutes": float(result.get("charging_minutes", 0.0)),
        "fixed_stop_minutes": float(result.get("fixed_stop_minutes", 0.0)),
        "cost_eur": cost,
        "cost_per_100km": (cost / distance * 100.0) if distance > 0 else 0.0,
        "avg_eur_per_kwh": (cost / charged) if charged > 1e-9 else None,
        "consumed_kwh": float(result.get("consumed_kwh", 0.0)),
        "charged_kwh": charged,
        "initial_kwh": initial_kwh,
        "initial_pct": format_percent(initial_kwh, capacity),
        "final_kwh": final_kwh,
        "final_pct": format_percent(final_kwh, capacity),
        "min_kwh": min_kwh,
        "min_pct": format_percent(min_kwh, capacity),
        "stop_count": len(result.get("stops", [])),
        "objective_min": float(result.get("objective_min", 0.0)),
        "computation_seconds": float(result.get("computation_seconds", 0.0)),
    }


def build_itinerary_rows(result, arcs_by_pair=None):
    """Genera les files d'itinerari i parades per a la taula detallada."""
    if not result.get("feasible"):
        return []
    cfg = result.get("config", {})
    capacity = float(cfg.get("capacity_kwh") or 1.0)
    visits = result.get("visits", [])
    stops_by_node = {stop["node_id"]: stop for stop in result.get("stops", [])}
    rows = []
    for index, visit in enumerate(visits):
        node_id = visit["node_id"]
        stop = stops_by_node.get(node_id)
        if index == 0:
            role = "Origen"
            leg_text = "—"
        elif index == len(visits) - 1:
            role = "Destinació"
            arc = (arcs_by_pair or {}).get((visits[index - 1]["node_id"], node_id))
            leg_text = f"{arc.distance_km:.1f} km" if arc else "—"
        else:
            role = "Recàrrega" if stop else "Pas"
            arc = (arcs_by_pair or {}).get((visits[index - 1]["node_id"], node_id))
            leg_text = f"{arc.distance_km:.1f} km" if arc else "—"

        arr_kwh = float(visit["arrival_energy_kwh"])
        dep_kwh = float(visit["departure_energy_kwh"])
        arr_text = f"{format_percent(arr_kwh, capacity):.0f}% ({arr_kwh:.1f} kWh)"
        dep_text = "—" if index == len(visits) - 1 else f"{format_percent(dep_kwh, capacity):.0f}% ({dep_kwh:.1f} kWh)"

        if stop:
            charged = float(stop["charged_kwh"])
            charge_text = f"+{charged:.1f} kWh (+{format_percent(charged, capacity):.0f}%)"
            power_text = f"{stop['effective_power_kw']:.0f} kW"
            price = float(stop["price_eur_kwh"])
            tariff_text = "Gratuït" if price == 0 else f"{price:.3f} €/kWh"
            stop_total_min = float(stop["charging_minutes"]) + float(stop["fixed_minutes"])
            stop_time_text = f"{stop_total_min:.1f} min"
            cost_text = f"{stop['cost_eur']:.2f} €"
        else:
            charge_text = "—"
            power_text = "—"
            tariff_text = "—"
            stop_time_text = "—"
            cost_text = "—"

        rows.append({
            "step": str(index + 1),
            "role": role,
            "name": visit["name"],
            "leg_distance": leg_text,
            "arrival": arr_text,
            "charge": charge_text,
            "departure": dep_text,
            "power": power_text,
            "tariff": tariff_text,
            "stop_time": stop_time_text,
            "cost": cost_text,
        })
    return rows


def result_description(model_name, result, *, metadata=None):
    if not result.get("feasible"):
        diagnosis = result.get("diagnosis", {}).get("message", "No s'ha trobat una ruta factible.")
        return f"{model_name}: sense ruta factible.\n{diagnosis}"

    metrics = compute_route_metrics(result, metadata)
    names = {visit["node_id"]: visit["name"] for visit in result.get("visits", [])}
    route = " → ".join(names.get(node_id, node_id) for node_id in result["route"])
    detour_dist = (
        f" (+{metrics['detour_km']:.1f} km vs directa)"
        if metrics["detour_km"] is not None else ""
    )
    avg_tariff = (
        f"{metrics['avg_eur_per_kwh']:.3f} €/kWh"
        if metrics["avg_eur_per_kwh"] is not None else "sense recàrrega"
    )
    details = [
        f"Ruta ({metrics['stop_count']} parades): {route}",
        f"Distància: {metrics['distance_km']:.1f} km{detour_dist}",
        (
            f"Temps total: {format_duration(metrics['total_minutes'])} | "
            f"Conducció: {metrics['driving_minutes']:.1f} min | "
            f"Recàrrega: {metrics['charging_minutes']:.1f} min | "
            f"Parades fixes: {metrics['fixed_stop_minutes']:.1f} min"
        ),
        (
            f"Cost: {metrics['cost_eur']:.2f} € ({metrics['cost_per_100km']:.2f} €/100 km · mitjana {avg_tariff}) | "
            f"Energia: {metrics['consumed_kwh']:.1f} kWh consumits, +{metrics['charged_kwh']:.1f} kWh carregats"
        ),
        (
            f"Bateria: sortida {metrics['initial_pct']:.0f}% ({metrics['initial_kwh']:.1f} kWh) → "
            f"arribada {metrics['final_pct']:.0f}% ({metrics['final_kwh']:.1f} kWh) · "
            f"mínim en ruta {metrics['min_pct']:.0f}% ({metrics['min_kwh']:.1f} kWh)"
        ),
        f"Objectiu: {metrics['objective_min']:.2f} min equivalents · Càlcul: {metrics['computation_seconds']:.2f} s",
    ]
    if model_name == "RCSP":
        details.append(f"Estats explorats: {result.get('states_explored', 'n/d')}")
    else:
        details.append(
            f"Nodes explorats per HiGHS: {result.get('mip_node_count', 'n/d')} · "
            f"Gap MIP: {result.get('mip_gap', 'n/d')}"
        )
    return "\n".join(details)


class AddVehicleDialog(tk.Toplevel):
    """Diàleg modal per afegir un vehicle elèctric manual i desar-lo al CSV personalitzat."""

    def __init__(self, parent, catalog_path, custom_path, on_created):
        super().__init__(parent)
        self.catalog_path = catalog_path
        self.custom_path = custom_path
        self.on_created = on_created

        self.title("Afegir vehicle elèctric manual")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)

        self.vars = {
            "year": tk.StringVar(value="2026"),
            "make": tk.StringVar(),
            "model": tk.StringVar(),
            "usable_battery_kwh": tk.StringVar(),
            "highway_consumption_kwh_100km": tk.StringVar(),
            "max_dc_kw": tk.StringVar(value="150"),
            "combined_consumption_kwh_100km": tk.StringVar(),
            "city_consumption_kwh_100km": tk.StringVar(),
            "electric_range_km": tk.StringVar(),
        }

        fields = [
            ("year", "Any *"),
            ("make", "Marca *"),
            ("model", "Model *"),
            ("usable_battery_kwh", "Capacitat útil de bateria (kWh) *"),
            ("highway_consumption_kwh_100km", "Consum en autopista (kWh/100 km) *"),
            ("max_dc_kw", "Potència màxima de càrrega DC (kW) *"),
            ("combined_consumption_kwh_100km", "Consum combinat (kWh/100 km, opcional)"),
            ("city_consumption_kwh_100km", "Consum urbà (kWh/100 km, opcional)"),
            ("electric_range_km", "Autonomia estimada (km, opcional)"),
        ]

        for row_idx, (key, label) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row_idx, column=0, sticky="w", padx=(0, 12), pady=4)
            entry = ttk.Entry(frame, textvariable=self.vars[key], width=28)
            entry.grid(row=row_idx, column=1, sticky="ew", pady=4)
            if row_idx == 1:
                entry.focus_set()

        note = ttk.Label(
            frame,
            text=f"Es desarà a {CUSTOM_VEHICLES_REL.as_posix()} sense modificar e_cars.csv.",
            foreground="#475569",
        )
        note.grid(row=len(fields), column=0, columnspan=2, sticky="w", pady=(8, 10))

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="Cancel·lar", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Desar vehicle", command=self.save).pack(side="right")

        self.bind("<Return>", lambda _event: self.save())
        self.bind("<Escape>", lambda _event: self.destroy())

    def save(self):
        try:
            created = add_custom_vehicle(
                self.custom_path,
                year=self.vars["year"].get(),
                make=self.vars["make"].get(),
                model=self.vars["model"].get(),
                usable_battery_kwh=self.vars["usable_battery_kwh"].get(),
                highway_consumption_kwh_100km=self.vars["highway_consumption_kwh_100km"].get(),
                max_dc_kw=self.vars["max_dc_kw"].get(),
                combined_consumption_kwh_100km=self.vars["combined_consumption_kwh_100km"].get(),
                city_consumption_kwh_100km=self.vars["city_consumption_kwh_100km"].get(),
                electric_range_km=self.vars["electric_range_km"].get(),
                catalog_path=self.catalog_path,
            )
        except ValueError as error:
            messagebox.showerror("Dades del vehicle no vàlides", str(error), parent=self)
            return
        self.on_created(created)
        self.destroy()


class InteractiveRouteApp:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.catalog_path = ROOT / CATALOG_VEHICLES_REL
        self.custom_path = ROOT / CUSTOM_VEHICLES_REL
        self.all_vehicles = []
        self.filtered_vehicles = []
        self.vehicle_by_label = {}

        self.root.title("Comparador de rutes EV: RCSP i MILP")
        self.root.geometry("1280x940")
        self.root.minsize(980, 720)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        controls = ttk.LabelFrame(root, text="Configuració de la ruta, vehicle i bateria", padding=10)
        controls.pack(fill="x", padx=10, pady=(10, 6))
        controls.columnconfigure(0, weight=1)
        controls.columnconfigure(1, weight=1)
        controls.columnconfigure(2, weight=2)
        controls.columnconfigure(3, weight=1)

        self.origin_var = tk.StringVar(value="Barcelona")
        self.destination_var = tk.StringVar(value="Madrid")
        self.lambda_var = tk.DoubleVar(value=0)
        self.vehicle_filter_var = tk.StringVar()
        self.vehicle_label_var = tk.StringVar()
        self.capacity_var = tk.StringVar()
        self.max_dc_var = tk.StringVar()
        self.vehicle_info_var = tk.StringVar()
        self.start_pct_var = tk.IntVar(value=100)
        self.end_pct_var = tk.IntVar(value=10)
        self.start_kwh_var = tk.StringVar()
        self.end_kwh_var = tk.StringVar()

        # Fila 0-1: Origen, Destinació, Lambda, Botó calcular
        ttk.Label(controls, text="Origen").grid(row=0, column=0, sticky="w", padx=5)
        self.origin_box = ttk.Combobox(
            controls, textvariable=self.origin_var, values=tuple(CITY_COORDINATES),
            state="readonly", width=24,
        )
        self.origin_box.grid(row=1, column=0, sticky="ew", padx=5, pady=(0, 6))

        ttk.Label(controls, text="Destinació").grid(row=0, column=1, sticky="w", padx=5)
        self.destination_box = ttk.Combobox(
            controls, textvariable=self.destination_var, values=tuple(CITY_COORDINATES),
            state="readonly", width=24,
        )
        self.destination_box.grid(row=1, column=1, sticky="ew", padx=5, pady=(0, 6))

        self.lambda_scale = tk.Scale(
            controls, label="Lambda (min/€)", variable=self.lambda_var,
            from_=0, to=20, resolution=0.5, orient="horizontal",
            length=300, showvalue=True,
        )
        self.lambda_scale.grid(row=0, column=2, rowspan=2, sticky="ew", padx=10, pady=(0, 6))

        self.run_button = ttk.Button(controls, text="Calcular RCSP i MILP", command=self.start)
        self.run_button.grid(row=1, column=3, sticky="ew", padx=5, pady=(0, 6))

        # Fila 2-3: Filtre de vehicle, Selector de vehicle, Afegir cotxe, Capacitat i Potència DC
        ttk.Label(controls, text="Cercar vehicle (marca, model o any)").grid(row=2, column=0, sticky="w", padx=5)
        self.vehicle_filter_entry = ttk.Entry(controls, textvariable=self.vehicle_filter_var, width=24)
        self.vehicle_filter_entry.grid(row=3, column=0, sticky="ew", padx=5, pady=(0, 6))
        self.vehicle_filter_var.trace_add("write", lambda *_args: self.apply_vehicle_filter())

        ttk.Label(controls, text="Vehicle elèctric").grid(row=2, column=1, columnspan=2, sticky="w", padx=5)
        self.vehicle_box = ttk.Combobox(
            controls, textvariable=self.vehicle_label_var, state="readonly", width=48,
        )
        self.vehicle_box.grid(row=3, column=1, columnspan=2, sticky="ew", padx=5, pady=(0, 6))
        self.vehicle_box.bind("<<ComboboxSelected>>", lambda _event: self.on_vehicle_selected())

        self.add_vehicle_button = ttk.Button(
            controls, text="+ Afegir cotxe manual...", command=self.open_add_vehicle_dialog
        )
        self.add_vehicle_button.grid(row=3, column=3, sticky="ew", padx=5, pady=(0, 6))

        # Fila 4: Paràmetres del vehicle i percentatges de bateria
        battery_frame = ttk.Frame(controls)
        battery_frame.grid(row=4, column=0, columnspan=4, sticky="ew", padx=5, pady=(2, 0))
        for col in (5, 7):
            battery_frame.columnconfigure(col, weight=1)

        ttk.Label(battery_frame, text="Capacitat útil (kWh):").grid(row=0, column=0, sticky="w")
        self.capacity_entry = ttk.Entry(battery_frame, textvariable=self.capacity_var, width=8)
        self.capacity_entry.grid(row=0, column=1, sticky="w", padx=(4, 12))
        self.capacity_var.trace_add("write", lambda *_args: self.update_battery_labels())

        ttk.Label(battery_frame, text="Potència DC màx. (kW):").grid(row=0, column=2, sticky="w")
        self.max_dc_entry = ttk.Entry(battery_frame, textvariable=self.max_dc_var, width=7)
        self.max_dc_entry.grid(row=0, column=3, sticky="w", padx=(4, 14))

        ttk.Label(battery_frame, text="Sortida (%):").grid(row=0, column=4, sticky="w")
        self.start_pct_scale = tk.Scale(
            battery_frame, variable=self.start_pct_var, from_=10, to=100, resolution=1,
            orient="horizontal", length=160, showvalue=False, command=lambda _v: self.update_battery_labels(),
        )
        self.start_pct_scale.grid(row=0, column=5, sticky="ew", padx=(4, 4))
        ttk.Label(battery_frame, textvariable=self.start_kwh_var, width=16).grid(row=0, column=6, sticky="w", padx=(0, 12))

        ttk.Label(battery_frame, text="Arribada mín. (%):").grid(row=0, column=7, sticky="w")
        self.end_pct_scale = tk.Scale(
            battery_frame, variable=self.end_pct_var, from_=0, to=100, resolution=1,
            orient="horizontal", length=160, showvalue=False, command=lambda _v: self.update_battery_labels(),
        )
        self.end_pct_scale.grid(row=0, column=8, sticky="ew", padx=(4, 4))
        ttk.Label(battery_frame, textvariable=self.end_kwh_var, width=22).grid(row=0, column=9, sticky="w")

        self.vehicle_info_label = ttk.Label(controls, textvariable=self.vehicle_info_var, foreground="#334155")
        self.vehicle_info_label.grid(row=5, column=0, columnspan=4, sticky="w", padx=5, pady=(6, 0))

        self.status_var = tk.StringVar(value="Selecciona origen, destinació, vehicle i bateria.")
        self.status_label = ttk.Label(root, textvariable=self.status_var, padding=(12, 2))
        self.status_label.pack(fill="x")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.tabs = {}
        self.kpi_vars = {}
        self.itinerary_trees = {}
        self.image_labels = {}

        for model_name in ("RCSP", "MILP"):
            frame = ttk.Frame(self.notebook, padding=8)
            self.notebook.add(frame, text=model_name)

            # Targetes KPI: Temps, Distància, Diners i Energia, Model
            kpi_bar = ttk.Frame(frame)
            kpi_bar.pack(fill="x", pady=(0, 6))
            for col in range(4):
                kpi_bar.columnconfigure(col, weight=1, uniform="kpi")

            card_defs = [
                ("temps", "Temps"),
                ("distancia", "Distància i parades"),
                ("diners", "Cost i energia"),
                ("model", f"Detalls {model_name}"),
            ]
            self.kpi_vars[model_name] = {}
            for col_idx, (card_key, card_title) in enumerate(card_defs):
                card = ttk.LabelFrame(kpi_bar, text=card_title, padding=6)
                card.grid(row=0, column=col_idx, sticky="nsew", padx=(0 if col_idx == 0 else 4, 0))
                var = tk.StringVar(value="Encara no s'ha calculat cap ruta.")
                self.kpi_vars[model_name][card_key] = var
                ttk.Label(card, textvariable=var, justify="left").pack(anchor="w", fill="x")

            # Cos dividit: taula d'itinerari a dalt + mapa a sota
            paned = ttk.PanedWindow(frame, orient="vertical")
            paned.pack(fill="both", expand=True)

            table_frame = ttk.LabelFrame(paned, text="Itinerari i parades de recàrrega", padding=4)
            columns = (
                "step", "role", "name", "leg_distance", "arrival",
                "charge", "departure", "power", "tariff", "stop_time", "cost",
            )
            headings = {
                "step": "#",
                "role": "Tipus",
                "name": "Ciutat / Estació",
                "leg_distance": "Tram",
                "arrival": "Arribada",
                "charge": "Recàrrega",
                "departure": "Sortida",
                "power": "Potència",
                "tariff": "Tarifa",
                "stop_time": "Temps parada",
                "cost": "Cost",
            }
            widths = {
                "step": 34, "role": 82, "name": 230, "leg_distance": 76,
                "arrival": 122, "charge": 128, "departure": 122,
                "power": 72, "tariff": 92, "stop_time": 92, "cost": 72,
            }
            tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=5)
            for col_id in columns:
                tree.heading(col_id, text=headings[col_id])
                anchor = "w" if col_id in {"role", "name"} else "center"
                tree.column(col_id, width=widths[col_id], minwidth=34, anchor=anchor)
            scroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            tree.pack(side="left", fill="both", expand=True)
            scroll.pack(side="right", fill="y")
            paned.add(table_frame, weight=1)

            map_frame = ttk.Frame(paned, padding=(0, 4, 0, 0))
            image = ttk.Label(map_frame, anchor="center")
            image.pack(fill="both", expand=True)
            paned.add(map_frame, weight=3)

            self.tabs[model_name] = frame
            self.itinerary_trees[model_name] = tree
            self.image_labels[model_name] = image

        self.reload_vehicles(select_key=DEFAULT_VEHICLE_KEY)

    def reload_vehicles(self, select_key=None):
        self.all_vehicles = load_vehicle_catalog(
            self.catalog_path,
            self.custom_path,
            default_max_dc_kw=DEFAULT_VEHICLE_MAX_DC_KW,
        )
        if not self.all_vehicles:
            raise RuntimeError("No s'ha trobat cap vehicle elèctric BEV vàlid al catàleg.")
        self.vehicle_by_label = {vehicle["label"]: vehicle for vehicle in self.all_vehicles}
        self.apply_vehicle_filter(preferred_key=select_key)

    def apply_vehicle_filter(self, preferred_key=None):
        query = self.vehicle_filter_var.get().strip().casefold()
        if query:
            tokens = query.split()
            matches = [
                vehicle for vehicle in self.all_vehicles
                if all(token in vehicle["label"].casefold() for token in tokens)
            ]
        else:
            matches = list(self.all_vehicles)

        self.filtered_vehicles = matches
        labels = [vehicle["label"] for vehicle in matches]
        self.vehicle_box.configure(values=labels)

        if not labels:
            self.vehicle_label_var.set("")
            self.vehicle_info_var.set("Cap vehicle coincideix amb el filtre.")
            return

        chosen = None
        if preferred_key is not None:
            normalized_preferred = (
                int(preferred_key[0]),
                str(preferred_key[1]).strip().casefold(),
                str(preferred_key[2]).strip().casefold(),
            )
            for vehicle in matches:
                if vehicle_key(vehicle) == normalized_preferred:
                    chosen = vehicle
                    break
        if chosen is None:
            current = self.vehicle_by_label.get(self.vehicle_label_var.get())
            if current and current["label"] in labels:
                chosen = current
        if chosen is None:
            chosen = matches[0]

        self.vehicle_label_var.set(chosen["label"])
        self.on_vehicle_selected()

    def selected_vehicle(self):
        vehicle = self.vehicle_by_label.get(self.vehicle_label_var.get())
        if vehicle is None:
            raise ValueError("Selecciona un vehicle elèctric vàlid de la llista.")
        return vehicle

    def on_vehicle_selected(self):
        vehicle = self.vehicle_by_label.get(self.vehicle_label_var.get())
        if vehicle is None:
            return
        self.capacity_var.set(f"{vehicle['usable_battery_kwh']:.1f}")
        self.max_dc_var.set(f"{vehicle['max_dc_kw']:g}")
        origin_text = "CSV personalitzat" if vehicle["is_custom"] else "Catàleg e_cars.csv"
        bat_note = "explícita" if vehicle["battery_source"] == "manual_explicit" else "estimada"
        self.vehicle_info_var.set(
            f"Consum autopista: {vehicle['consumption_kwh_100km']:.1f} kWh/100 km · "
            f"Bateria {bat_note}: {vehicle['usable_battery_kwh']:.1f} kWh · "
            f"Font: {origin_text} · Reserva de seguretat: {DEFAULT_RESERVE_KWH:g} kWh"
        )
        self.update_battery_labels()

    def update_battery_labels(self):
        start_pct = self.start_pct_var.get()
        end_pct = self.end_pct_var.get()
        try:
            capacity = float(self.capacity_var.get().replace(",", "."))
            if not math.isfinite(capacity) or capacity <= 0:
                raise ValueError
        except ValueError:
            self.start_kwh_var.set(f"{start_pct}% (— kWh)")
            self.end_kwh_var.set(f"{end_pct}% (— kWh)")
            return

        start_kwh = capacity * start_pct / 100.0
        end_kwh = capacity * end_pct / 100.0
        self.start_kwh_var.set(f"{start_pct}% ({start_kwh:.1f} kWh)")
        if end_kwh < DEFAULT_RESERVE_KWH:
            reserve_pct = DEFAULT_RESERVE_KWH / capacity * 100.0
            self.end_kwh_var.set(f"{end_pct}% → mín. {DEFAULT_RESERVE_KWH:g} kWh ({reserve_pct:.0f}%)")
        else:
            self.end_kwh_var.set(f"{end_pct}% ({end_kwh:.1f} kWh)")

    def open_add_vehicle_dialog(self):
        def handle_created(created):
            self.vehicle_filter_var.set("")
            self.reload_vehicles(select_key=vehicle_key(created))
            self.status_var.set(f"Vehicle afegit i desat a {CUSTOM_VEHICLES_REL.as_posix()}: {created['label']}.")

        AddVehicleDialog(self.root, self.catalog_path, self.custom_path, handle_created)

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        readonly_state = "disabled" if busy else "readonly"
        self.run_button.configure(state=state)
        self.origin_box.configure(state=readonly_state)
        self.destination_box.configure(state=readonly_state)
        self.lambda_scale.configure(state=state)
        self.vehicle_filter_entry.configure(state=state)
        self.vehicle_box.configure(state=readonly_state)
        self.add_vehicle_button.configure(state=state)
        self.capacity_entry.configure(state=state)
        self.max_dc_entry.configure(state=state)
        self.start_pct_scale.configure(state=state)
        self.end_pct_scale.configure(state=state)

    def start(self):
        try:
            origin, destination, weight = validate_selection(
                self.origin_var.get(), self.destination_var.get(), self.lambda_var.get()
            )
            vehicle = dict(self.selected_vehicle())
            battery_params = validate_battery_parameters(
                self.capacity_var.get(),
                self.max_dc_var.get(),
                self.start_pct_var.get(),
                self.end_pct_var.get(),
                reserve_kwh=DEFAULT_RESERVE_KWH,
            )
        except ValueError as error:
            messagebox.showerror("Selecció no vàlida", str(error), parent=self.root)
            return

        vehicle["usable_battery_kwh"] = battery_params["capacity_kwh"]
        vehicle["max_dc_kw"] = battery_params["max_dc_kw"]

        origin_name, destination_name = self.origin_var.get(), self.destination_var.get()
        route_slug = f"{slugify(origin_name)}_to_{slugify(destination_name)}"
        lambda_slug = f"{weight:g}".replace(".", "p")
        run_id = f"{route_slug}_lambda_{lambda_slug}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
        self.set_busy(True)
        self.status_var.set("Iniciant el càlcul...")
        self.notebook.select(self.tabs["RCSP"])
        threading.Thread(
            target=self.run_pipeline,
            args=(origin_name, destination_name, origin, destination, weight, vehicle, battery_params, route_slug, run_id),
            daemon=True,
        ).start()
        self.root.after(100, self.poll_events)

    def run_pipeline(self, origin_name, destination_name, origin, destination, weight, vehicle, battery_params, route_slug, run_id):
        try:
            graph_dir = ROOT / "results/osrm/interactive" / route_slug
            if graph_cache_is_current(graph_dir, origin_name, destination_name, origin, destination):
                self.events.put(("status", "Reutilitzant el graf OSRM en memòria cau."))
            else:
                self.events.put(("status", "Construint el graf de carretera amb OSRM..."))
                build_graph(graph_dir, origin_name, destination_name, origin, destination)

            nodes, arcs, metadata = load_experiment_for_vehicle(
                graph_dir,
                vehicle,
                connector_ids=("33",),
                price_mode="known",
            )
            arcs_by_pair = {(arc.source, arc.target): arc for arc in arcs}
            config = Config(
                capacity_kwh=battery_params["capacity_kwh"],
                initial_kwh=battery_params["initial_kwh"],
                reserve_kwh=metadata["graph_reserve_kwh"],
                energy_step_kwh=1,
                charge_step_kwh=1,
                vehicle_max_dc_kw=battery_params["max_dc_kw"],
                stop_minutes=DEFAULT_STOP_MINUTES,
                lambda_min_eur=weight,
                destination_min_kwh=battery_params["destination_min_kwh"],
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

            self.events.put(("status", "Resolent primer l'RCSP..."))
            rcsp_result = solve_rcsp(nodes, arcs, "origin", "destination", config)
            rcsp_result.update({"case": route_slug, "metadata": metadata})
            rcsp_path = run_dir / "rcsp.json"
            write_json(rcsp_path, rcsp_result)
            rcsp_image, rcsp_map_error = save_map("rcsp", rcsp_result, rcsp_path)
            self.events.put(("result", "RCSP", rcsp_result, metadata, arcs_by_pair, rcsp_image, rcsp_map_error))

            self.events.put(("status", "RCSP mostrat; resolent ara el MILP..."))
            milp_result = solve_milp(nodes, arcs, "origin", "destination", config)
            milp_result.update({"case": route_slug, "metadata": metadata})
            milp_path = run_dir / "milp.json"
            write_json(milp_path, milp_result)
            milp_image, milp_map_error = save_map("milp", milp_result, milp_path)
            self.events.put(("result", "MILP", milp_result, metadata, arcs_by_pair, milp_image, milp_map_error))
        except Exception as error:
            self.events.put(("error", f"{type(error).__name__}: {error}"))

    def update_result_tab(self, model_name, result, metadata, arcs_by_pair, image_path, map_error):
        cards = self.kpi_vars[model_name]
        tree = self.itinerary_trees[model_name]
        for item_id in tree.get_children():
            tree.delete(item_id)

        if not result.get("feasible"):
            diagnosis = result.get("diagnosis", {}).get("message", "No s'ha trobat una ruta factible.")
            cards["temps"].set("Sense solució factible.")
            cards["distancia"].set("0 parades")
            cards["diners"].set(diagnosis)
            cards["model"].set(f"Càlcul: {result.get('computation_seconds', 0):.2f} s")
            self.image_labels[model_name].configure(image="", text="No hi ha mapa perquè la ruta és infactible.")
            self.image_labels[model_name].image = None
            return

        m = compute_route_metrics(result, metadata)
        detour_time = f"\nDesviament: +{m['detour_minutes']:.1f} min" if m["detour_minutes"] is not None else ""
        cards["temps"].set(
            f"Total: {format_duration(m['total_minutes'])}\n"
            f"Conducció: {m['driving_minutes']:.1f} min · Càrrega: {m['charging_minutes']:.1f} min\n"
            f"Parades fixes: {m['fixed_stop_minutes']:.1f} min{detour_time}"
        )

        detour_km = f"\nExtra vs directa: +{m['detour_km']:.1f} km" if m["detour_km"] is not None else ""
        base_km = f" (directa: {m['base_distance_km']:.1f} km)" if m["base_distance_km"] is not None else ""
        cards["distancia"].set(
            f"Distància total: {m['distance_km']:.1f} km{base_km}{detour_km}\n"
            f"Parades de recàrrega: {m['stop_count']}"
        )

        avg_tariff = f"{m['avg_eur_per_kwh']:.3f} €/kWh" if m["avg_eur_per_kwh"] is not None else "sense recàrrega"
        cards["diners"].set(
            f"Cost total: {m['cost_eur']:.2f} € ({m['cost_per_100km']:.2f} €/100 km · {avg_tariff})\n"
            f"Energia: -{m['consumed_kwh']:.1f} kWh · +{m['charged_kwh']:.1f} kWh\n"
            f"Bateria: {m['initial_pct']:.0f}% → {m['final_pct']:.0f}% ({m['final_kwh']:.1f} kWh · mín. {m['min_pct']:.0f}%)"
        )

        solver_detail = (
            f"Estats explorats: {result.get('states_explored', 'n/d')}"
            if model_name == "RCSP"
            else f"Nodes HiGHS: {result.get('mip_node_count', 'n/d')} · Gap MIP: {result.get('mip_gap', 'n/d')}"
        )
        map_note = f"\nAvís mapa: {map_error}" if map_error else ""
        cards["model"].set(
            f"Objectiu: {m['objective_min']:.2f} min eq.\n"
            f"Temps de càlcul: {m['computation_seconds']:.2f} s\n"
            f"{solver_detail}{map_note}"
        )

        for row in build_itinerary_rows(result, arcs_by_pair):
            tree.insert(
                "",
                "end",
                values=(
                    row["step"], row["role"], row["name"], row["leg_distance"],
                    row["arrival"], row["charge"], row["departure"],
                    row["power"], row["tariff"], row["stop_time"], row["cost"],
                ),
            )

        if image_path is not None:
            with Image.open(image_path) as source:
                image = source.copy()
            image.thumbnail((1040, 520), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(image)
            self.image_labels[model_name].configure(image=photo, text="")
            self.image_labels[model_name].image = photo
        elif map_error:
            self.image_labels[model_name].configure(image="", text=f"No s'ha pogut generar el mapa: {map_error}")
            self.image_labels[model_name].image = None

    def poll_events(self):
        try:
            event = self.events.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll_events)
            return

        if event[0] == "status":
            self.status_var.set(event[1])
        elif event[0] == "result":
            _, model_name, result, metadata, arcs_by_pair, image_path, map_error = event
            self.update_result_tab(model_name, result, metadata, arcs_by_pair, image_path, map_error)
            self.notebook.select(self.tabs[model_name])
            if model_name == "RCSP":
                self.status_var.set("RCSP llest i visible; el MILP s'està calculant.")
            else:
                self.status_var.set("RCSP i MILP completats.")
                self.set_busy(False)
        elif event[0] == "error":
            self.status_var.set("El càlcul ha fallat.")
            self.set_busy(False)
            messagebox.showerror("Error en calcular la ruta", event[1], parent=self.root)

        if self.busy:
            self.root.after(100, self.poll_events)

    def close(self):
        if self.busy:
            messagebox.showwarning(
                "Càlcul en curs",
                "Espera que acabi el càlcul abans de tancar la finestra.",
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
