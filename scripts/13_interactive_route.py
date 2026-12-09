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

from ev_route.cities import add_custom_city, load_city_coordinates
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
DEFAULT_RESERVE_PCT = 5
DEFAULT_STOP_MINUTES = 5
CATALOG_VEHICLES_REL = Path("data/processed/e_cars.csv")
CUSTOM_VEHICLES_REL = Path("data/processed/custom_e_cars.csv")
CUSTOM_CITIES_REL = Path("data/processed/custom_cities.csv")


def load_plotter():
    path = ROOT / "scripts/11_plot_best_route.py"
    spec = importlib.util.spec_from_file_location("plot_best_route", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No s'ha pogut carregar el mòdul de mapes: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plotter = load_plotter()


def validate_selection(origin_name, destination_name, lambda_value, cities=None):
    city_map = cities if cities is not None else CITY_COORDINATES
    if origin_name not in city_map or destination_name not in city_map:
        raise ValueError("Selecciona dues ciutats de la llista.")
    if origin_name == destination_name:
        raise ValueError("L'origen i la destinació han de ser diferents.")
    try:
        weight = float(lambda_value)
    except (TypeError, ValueError) as error:
        raise ValueError("Lambda ha de ser un nombre finit i no negatiu.") from error
    if not math.isfinite(weight) or weight < 0:
        raise ValueError("Lambda ha de ser un nombre finit i no negatiu.")
    return city_map[origin_name], city_map[destination_name], weight


def validate_battery_parameters(
    capacity_kwh,
    max_dc_kw,
    start_pct,
    end_pct,
    *,
    reserve_pct=DEFAULT_RESERVE_PCT,
    reserve_kwh=None,
):
    """Valida capacitat, potència DC, reserva i percentatges de bateria de sortida i arribada."""
    try:
        capacity = float(str(capacity_kwh).replace(",", "."))
        dc_kw = float(str(max_dc_kw).replace(",", "."))
        initial_pct = float(start_pct)
        arrival_pct = float(end_pct)
        res_pct = float(reserve_pct)
    except (TypeError, ValueError) as error:
        raise ValueError("La capacitat, la potència DC, la reserva i els percentatges han de ser numèrics.") from error

    if not math.isfinite(capacity) or capacity <= 0:
        raise ValueError("La capacitat útil ha de ser un nombre positiu.")
    if not math.isfinite(dc_kw) or dc_kw <= 0:
        raise ValueError("La potència màxima DC ha de ser un nombre positiu.")
    if not math.isfinite(res_pct) or not 0 <= res_pct < 100:
        raise ValueError("La reserva ha d'estar entre 0% i 99%.")
    if not math.isfinite(initial_pct) or not 0 <= initial_pct <= 100:
        raise ValueError("El percentatge de sortida ha d'estar entre 0% i 100%.")
    if not math.isfinite(arrival_pct) or not 0 <= arrival_pct <= 100:
        raise ValueError("El percentatge mínim d'arribada ha d'estar entre 0% i 100%.")

    effective_reserve = float(reserve_kwh) if reserve_kwh is not None else (capacity * res_pct / 100.0)
    if not math.isfinite(effective_reserve) or effective_reserve < 0 or capacity <= effective_reserve:
        raise ValueError(f"La capacitat útil ({capacity:.1f} kWh) ha de ser superior a la reserva ({effective_reserve:.1f} kWh).")

    initial_kwh = capacity * initial_pct / 100.0
    if initial_kwh < effective_reserve - 1e-9:
        min_start_pct = effective_reserve / capacity * 100.0
        raise ValueError(
            f"La bateria de sortida ({initial_kwh:.1f} kWh) és inferior a la reserva ({effective_reserve:.1f} kWh). "
            f"Cal sortir com a mínim amb un {min_start_pct:.1f}%."
        )
    initial_kwh = min(capacity, max(effective_reserve, initial_kwh))
    destination_min_kwh = min(capacity, max(effective_reserve, capacity * arrival_pct / 100.0))
    return {
        "capacity_kwh": capacity,
        "max_dc_kw": dc_kw,
        "reserve_pct": res_pct,
        "reserve_kwh": effective_reserve,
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


def build_comparison_data(rcsp_result, milp_result, metadata=None):
    """Genera el resum i la taula comparativa RCSP vs MILP (diferència = RCSP - MILP)."""
    rcsp_ok = bool(rcsp_result and rcsp_result.get("feasible"))
    milp_ok = bool(milp_result and milp_result.get("feasible"))

    if not rcsp_ok and not milp_ok:
        summary = "Cap dels dos models (RCSP ni MILP) ha trobat una ruta factible amb aquesta configuració."
        rows = [
            ("Estat", "Infactible", "Infactible", "—"),
            ("Temps de càlcul",
             f"{rcsp_result.get('computation_seconds', 0):.3f} s",
             f"{milp_result.get('computation_seconds', 0):.3f} s",
             f"{rcsp_result.get('computation_seconds', 0) - milp_result.get('computation_seconds', 0):+.3f} s"),
        ]
        return summary, rows

    if rcsp_ok != milp_ok:
        winner = "MILP" if milp_ok else "RCSP"
        loser = "RCSP" if milp_ok else "MILP"
        summary = (
            f"El model {winner} ha trobat ruta factible, mentre que el model {loser} l'ha declarada infactible "
            "(habitualment per l'arrodoniment conservador d'1 kWh en l'RCSP)."
        )
        mr = compute_route_metrics(rcsp_result, metadata) if rcsp_ok else None
        mm = compute_route_metrics(milp_result, metadata) if milp_ok else None
        rows = [
            ("Estat", "Factible" if rcsp_ok else "Infactible", "Factible" if milp_ok else "Infactible", "Asimetria"),
            ("Temps total", format_duration(mr["total_minutes"]) if mr else "—",
             format_duration(mm["total_minutes"]) if mm else "—", "—"),
            ("Distància total", f"{mr['distance_km']:.1f} km" if mr else "—",
             f"{mm['distance_km']:.1f} km" if mm else "—", "—"),
            ("Cost econòmic", f"{mr['cost_eur']:.2f} €" if mr else "—",
             f"{mm['cost_eur']:.2f} €" if mm else "—", "—"),
            ("Temps de càlcul", f"{rcsp_result.get('computation_seconds', 0):.3f} s",
             f"{milp_result.get('computation_seconds', 0):.3f} s", "—"),
        ]
        return summary, rows

    mr = compute_route_metrics(rcsp_result, metadata)
    mm = compute_route_metrics(milp_result, metadata)
    same_route = rcsp_result.get("route") == milp_result.get("route")
    d_obj = mr["objective_min"] - mm["objective_min"]
    d_time = mr["total_minutes"] - mm["total_minutes"]
    d_cost = mr["cost_eur"] - mm["cost_eur"]
    d_dist = mr["distance_km"] - mm["distance_km"]
    d_comp = mr["computation_seconds"] - mm["computation_seconds"]

    route_match_txt = "Coincideixen en les mateixes estacions" if same_route else "Segueixen parades diferents"
    summary = (
        f"{route_match_txt}. Diferència d'objectiu (RCSP − MILP): {d_obj:+.2f} min eq. "
        f"(temps {d_time:+.1f} min, cost {d_cost:+.2f} €, distància {d_dist:+.1f} km)."
    )

    r_names = " → ".join(v["name"] for v in rcsp_result.get("visits", []))
    m_names = " → ".join(v["name"] for v in milp_result.get("visits", []))

    rows = [
        ("Estat", "Factible", "Factible", "Tots dos factibles"),
        ("Ruta", r_names, m_names, "Mateixa ruta" if same_route else "Ruta diferent"),
        ("Parades de recàrrega", str(mr["stop_count"]), str(mm["stop_count"]), f"{mr['stop_count'] - mm['stop_count']:+d}"),
        ("Distància total", f"{mr['distance_km']:.1f} km", f"{mm['distance_km']:.1f} km", f"{d_dist:+.1f} km"),
        ("Temps total", format_duration(mr["total_minutes"]), format_duration(mm["total_minutes"]), f"{d_time:+.1f} min"),
        ("Temps de conducció", f"{mr['driving_minutes']:.1f} min", f"{mm['driving_minutes']:.1f} min",
         f"{mr['driving_minutes'] - mm['driving_minutes']:+.1f} min"),
        ("Temps de recàrrega", f"{mr['charging_minutes']:.1f} min", f"{mm['charging_minutes']:.1f} min",
         f"{mr['charging_minutes'] - mm['charging_minutes']:+.1f} min"),
        ("Parades fixes", f"{mr['fixed_stop_minutes']:.1f} min", f"{mm['fixed_stop_minutes']:.1f} min",
         f"{mr['fixed_stop_minutes'] - mm['fixed_stop_minutes']:+.1f} min"),
        ("Cost econòmic", f"{mr['cost_eur']:.2f} €", f"{mm['cost_eur']:.2f} €", f"{d_cost:+.2f} €"),
        ("Energia carregada", f"{mr['charged_kwh']:.1f} kWh", f"{mm['charged_kwh']:.1f} kWh",
         f"{mr['charged_kwh'] - mm['charged_kwh']:+.1f} kWh"),
        ("Bateria d'arribada", f"{mr['final_pct']:.0f}% ({mr['final_kwh']:.1f} kWh)",
         f"{mm['final_pct']:.0f}% ({mm['final_kwh']:.1f} kWh)", f"{mr['final_kwh'] - mm['final_kwh']:+.1f} kWh"),
        ("Objectiu J", f"{mr['objective_min']:.2f} min eq.", f"{mm['objective_min']:.2f} min eq.", f"{d_obj:+.2f} min eq."),
        ("Temps de càlcul", f"{mr['computation_seconds']:.3f} s", f"{mm['computation_seconds']:.3f} s", f"{d_comp:+.3f} s"),
    ]
    return summary, rows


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
            text=f"Recorda: el consum és en kWh/100 km (p. ex. 17.5). Es desarà a {CUSTOM_VEHICLES_REL.as_posix()}.",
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
            hw_raw = float(self.vars["highway_consumption_kwh_100km"].get().strip().replace(",", "."))
        except ValueError:
            hw_raw = 0.0
        if hw_raw > 45:
            proceed = messagebox.askyesno(
                "Consum inusualment alt",
                f"Has introduït un consum en autopista de {hw_raw:g} kWh/100 km "
                "(un turisme elèctric sol estar entre 12 i 28 kWh/100 km).\n\n"
                "Vols desar aquest valor igualment?",
                parent=self,
            )
            if not proceed:
                return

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


class AddCityDialog(tk.Toplevel):
    """Diàleg modal per afegir una ciutat personalitzada i desar-la a custom_cities.csv."""

    def __init__(self, parent, custom_cities_path, base_cities, on_created):
        super().__init__(parent)
        self.custom_cities_path = custom_cities_path
        self.base_cities = base_cities
        self.on_created = on_created

        self.title("Afegir ciutat personalitzada")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)

        self.name_var = tk.StringVar()
        self.lat_var = tk.StringVar()
        self.lon_var = tk.StringVar()

        rows = [
            ("Nom de la ciutat *", self.name_var),
            ("Latitud * (ex: 41.5433)", self.lat_var),
            ("Longitud * (ex: 2.1094)", self.lon_var),
        ]
        for idx, (label, var) in enumerate(rows):
            ttk.Label(frame, text=label).grid(row=idx, column=0, sticky="w", padx=(0, 12), pady=4)
            entry = ttk.Entry(frame, textvariable=var, width=26)
            entry.grid(row=idx, column=1, sticky="ew", pady=4)
            if idx == 0:
                entry.focus_set()

        note = ttk.Label(
            frame,
            text=f"Es desarà a {CUSTOM_CITIES_REL.as_posix()}.",
            foreground="#475569",
        )
        note.grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(8, 10))

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(rows) + 1, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="Cancel·lar", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Desar ciutat", command=self.save).pack(side="right")

        self.bind("<Return>", lambda _event: self.save())
        self.bind("<Escape>", lambda _event: self.destroy())

    def save(self):
        try:
            name, coords = add_custom_city(
                self.custom_cities_path,
                name=self.name_var.get(),
                latitude=self.lat_var.get(),
                longitude=self.lon_var.get(),
                base_cities=self.base_cities,
            )
        except ValueError as error:
            messagebox.showerror("Dades de la ciutat no vàlides", str(error), parent=self)
            return
        self.on_created(name, coords)
        self.destroy()


class InteractiveRouteApp:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.busy = False
        self.catalog_path = ROOT / CATALOG_VEHICLES_REL
        self.custom_path = ROOT / CUSTOM_VEHICLES_REL
        self.custom_cities_path = ROOT / CUSTOM_CITIES_REL
        self.cities = {}
        self.all_vehicles = []
        self.filtered_vehicles = []
        self.vehicle_by_label = {}
        self.latest_results = {}
        self.latest_metadata = None

        self.root.title("Comparador de rutes EV: RCSP i MILP")
        self.root.geometry("1340x960")
        self.root.minsize(1020, 740)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        controls = ttk.LabelFrame(root, text="Configuració de la ruta, vehicle i bateria", padding=10)
        controls.pack(fill="x", padx=10, pady=(8, 4))
        controls.columnconfigure(0, weight=1)
        controls.columnconfigure(2, weight=1)
        controls.columnconfigure(4, weight=2)

        self.origin_var = tk.StringVar(value="Barcelona")
        self.destination_var = tk.StringVar(value="Madrid")
        self.lambda_var = tk.DoubleVar(value=0)
        self.vehicle_filter_var = tk.StringVar()
        self.vehicle_label_var = tk.StringVar()
        self.capacity_var = tk.StringVar()
        self.max_dc_var = tk.StringVar()
        self.vehicle_info_var = tk.StringVar()
        self.reserve_pct_var = tk.IntVar(value=DEFAULT_RESERVE_PCT)
        self.start_pct_var = tk.IntVar(value=100)
        self.end_pct_var = tk.IntVar(value=DEFAULT_RESERVE_PCT)
        self.start_kwh_var = tk.StringVar()
        self.end_kwh_var = tk.StringVar()

        # Fila 0-1: Origen, Botó invertir, Destinació, + Ciutat, Lambda, Botó calcular
        ttk.Label(controls, text="Origen").grid(row=0, column=0, sticky="w", padx=4)
        self.origin_box = ttk.Combobox(controls, textvariable=self.origin_var, state="readonly", width=22)
        self.origin_box.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 6))

        self.swap_button = ttk.Button(controls, text="⇄", width=3, command=self.swap_origin_destination)
        self.swap_button.grid(row=1, column=1, padx=2, pady=(0, 6))

        ttk.Label(controls, text="Destinació").grid(row=0, column=2, sticky="w", padx=4)
        self.destination_box = ttk.Combobox(controls, textvariable=self.destination_var, state="readonly", width=22)
        self.destination_box.grid(row=1, column=2, sticky="ew", padx=4, pady=(0, 6))

        self.add_city_button = ttk.Button(controls, text="+ Ciutat...", command=self.open_add_city_dialog)
        self.add_city_button.grid(row=1, column=3, sticky="ew", padx=4, pady=(0, 6))

        self.lambda_scale = tk.Scale(
            controls, label="Lambda (min/€)", variable=self.lambda_var,
            from_=0, to=20, resolution=0.5, orient="horizontal",
            length=260, showvalue=True,
        )
        self.lambda_scale.grid(row=0, column=4, rowspan=2, sticky="ew", padx=8, pady=(0, 6))

        self.run_button = ttk.Button(controls, text="Calcular RCSP i MILP", command=self.start)
        self.run_button.grid(row=1, column=5, sticky="ew", padx=4, pady=(0, 6))

        # Fila 2-3: Filtre de vehicle, Selector de vehicle, Afegir cotxe
        ttk.Label(controls, text="Cercar vehicle (marca, model o any)").grid(row=2, column=0, sticky="w", padx=4)
        self.vehicle_filter_entry = ttk.Entry(controls, textvariable=self.vehicle_filter_var, width=22)
        self.vehicle_filter_entry.grid(row=3, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 6))
        self.vehicle_filter_var.trace_add("write", lambda *_args: self.apply_vehicle_filter())

        ttk.Label(controls, text="Vehicle elèctric").grid(row=2, column=2, columnspan=3, sticky="w", padx=4)
        self.vehicle_box = ttk.Combobox(controls, textvariable=self.vehicle_label_var, state="readonly", width=48)
        self.vehicle_box.grid(row=3, column=2, columnspan=3, sticky="ew", padx=4, pady=(0, 6))
        self.vehicle_box.bind("<<ComboboxSelected>>", lambda _event: self.on_vehicle_selected())

        self.add_vehicle_button = ttk.Button(
            controls, text="+ Afegir cotxe manual...", command=self.open_add_vehicle_dialog
        )
        self.add_vehicle_button.grid(row=3, column=5, sticky="ew", padx=4, pady=(0, 6))

        # Fila 4: Paràmetres del vehicle, reserva i percentatges de bateria (fins al 5%)
        battery_frame = ttk.Frame(controls)
        battery_frame.grid(row=4, column=0, columnspan=6, sticky="ew", padx=4, pady=(2, 0))
        for col in (7, 10):
            battery_frame.columnconfigure(col, weight=1)

        ttk.Label(battery_frame, text="Capacitat (kWh):").grid(row=0, column=0, sticky="w")
        self.capacity_entry = ttk.Entry(battery_frame, textvariable=self.capacity_var, width=7)
        self.capacity_entry.grid(row=0, column=1, sticky="w", padx=(4, 10))
        self.capacity_var.trace_add("write", lambda *_args: self.update_battery_labels())

        ttk.Label(battery_frame, text="DC màx. (kW):").grid(row=0, column=2, sticky="w")
        self.max_dc_entry = ttk.Entry(battery_frame, textvariable=self.max_dc_var, width=6)
        self.max_dc_entry.grid(row=0, column=3, sticky="w", padx=(4, 10))

        ttk.Label(battery_frame, text="Reserva (%):").grid(row=0, column=4, sticky="w")
        self.reserve_spin = ttk.Spinbox(
            battery_frame, textvariable=self.reserve_pct_var, from_=0, to=30, increment=1,
            width=4, command=self.update_battery_labels,
        )
        self.reserve_spin.grid(row=0, column=5, sticky="w", padx=(4, 12))
        self.reserve_pct_var.trace_add("write", lambda *_args: self.update_battery_labels())

        ttk.Label(battery_frame, text="Sortida (%):").grid(row=0, column=6, sticky="w")
        self.start_pct_scale = tk.Scale(
            battery_frame, variable=self.start_pct_var, from_=5, to=100, resolution=1,
            orient="horizontal", length=140, showvalue=False, command=lambda _v: self.update_battery_labels(),
        )
        self.start_pct_scale.grid(row=0, column=7, sticky="ew", padx=(4, 4))
        ttk.Label(battery_frame, textvariable=self.start_kwh_var, width=15).grid(row=0, column=8, sticky="w", padx=(0, 10))

        ttk.Label(battery_frame, text="Arribada mín. (%):").grid(row=0, column=9, sticky="w")
        self.end_pct_scale = tk.Scale(
            battery_frame, variable=self.end_pct_var, from_=5, to=100, resolution=1,
            orient="horizontal", length=140, showvalue=False, command=lambda _v: self.update_battery_labels(),
        )
        self.end_pct_scale.grid(row=0, column=10, sticky="ew", padx=(4, 4))
        ttk.Label(battery_frame, textvariable=self.end_kwh_var, width=21).grid(row=0, column=11, sticky="w")

        self.vehicle_info_label = ttk.Label(controls, textvariable=self.vehicle_info_var, foreground="#334155")
        self.vehicle_info_label.grid(row=5, column=0, columnspan=6, sticky="w", padx=4, pady=(6, 0))

        self.status_var = tk.StringVar(value="Selecciona origen, destinació, vehicle i bateria.")
        self.status_label = ttk.Label(root, textvariable=self.status_var, padding=(12, 2))
        self.status_label.pack(fill="x")

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.tabs = {}
        self.kpi_vars = {}
        self.itinerary_trees = {}
        self.itinerary_containers = {}
        self.itinerary_buttons = {}
        self.itinerary_visible = {}
        self.itinerary_counts = {}
        self.image_labels = {}
        self.profile_labels = {}

        for model_name in ("RCSP", "MILP"):
            frame = ttk.Frame(self.notebook, padding=8)
            self.notebook.add(frame, text=model_name)

            # 1. PRIMER: Mapa de ruta a l'esquerra + Gràfic de perfil de bateria a la dreta
            visuals = ttk.Frame(frame)
            visuals.pack(fill="both", expand=True, pady=(0, 6))
            visuals.columnconfigure(0, weight=3)
            visuals.columnconfigure(1, weight=2)
            visuals.rowconfigure(0, weight=1)

            map_box = ttk.LabelFrame(visuals, text="Mapa de la ruta", padding=4)
            map_box.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
            map_label = ttk.Label(map_box, anchor="center", text="Encara no s'ha calculat cap ruta.")
            map_label.pack(fill="both", expand=True)

            profile_box = ttk.LabelFrame(visuals, text="Perfil de bateria (% SoC i kWh)", padding=4)
            profile_box.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
            profile_label = ttk.Label(profile_box, anchor="center", text="Encara no s'ha calculat cap ruta.")
            profile_label.pack(fill="both", expand=True)

            # 2. A SOTA: Dades principals de la ruta (targetes KPI)
            kpi_bar = ttk.Frame(frame)
            kpi_bar.pack(fill="x", pady=(0, 6))
            for col in range(4):
                kpi_bar.columnconfigure(col, weight=1, uniform=f"kpi_{model_name}")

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

            # 3. DESPLEGABLE: Botó per mostrar/amagar l'itinerari detallat
            toggle_btn = ttk.Button(
                frame,
                text="▶ Mostrar itinerari i parades (0 etapes)",
                command=lambda m=model_name: self.toggle_itinerary(m),
            )
            toggle_btn.pack(anchor="w")

            table_frame = ttk.LabelFrame(frame, text="Itinerari i parades de recàrrega", padding=4)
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
                "step": 34, "role": 82, "name": 220, "leg_distance": 74,
                "arrival": 118, "charge": 124, "departure": 118,
                "power": 70, "tariff": 90, "stop_time": 90, "cost": 70,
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

            self.tabs[model_name] = frame
            self.image_labels[model_name] = map_label
            self.profile_labels[model_name] = profile_label
            self.itinerary_trees[model_name] = tree
            self.itinerary_containers[model_name] = table_frame
            self.itinerary_buttons[model_name] = toggle_btn
            self.itinerary_visible[model_name] = False
            self.itinerary_counts[model_name] = 0

        # 3a pestanya: Comparativa RCSP vs MILP
        comp_frame = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(comp_frame, text="Comparativa RCSP vs MILP")
        self.tabs["Comparativa"] = comp_frame

        summary_card = ttk.LabelFrame(comp_frame, text="Resum comparatiu", padding=10)
        summary_card.pack(fill="x", pady=(0, 10))
        self.comparison_summary_var = tk.StringVar(
            value="Calcula una ruta per comparar els resultats de l'RCSP discret i el MILP continu exacte."
        )
        ttk.Label(summary_card, textvariable=self.comparison_summary_var, wraplength=1180, justify="left").pack(anchor="w")

        comp_table_card = ttk.LabelFrame(comp_frame, text="Comparació mètrica a mètrica (diferència = RCSP − MILP)", padding=6)
        comp_table_card.pack(fill="both", expand=True)
        comp_cols = ("metric", "rcsp", "milp", "diff")
        self.comparison_tree = ttk.Treeview(comp_table_card, columns=comp_cols, show="headings", height=14)
        comp_headings = {
            "metric": "Mètrica",
            "rcsp": "RCSP (discret)",
            "milp": "MILP (continu exacte)",
            "diff": "Diferència (RCSP − MILP)",
        }
        comp_widths = {"metric": 200, "rcsp": 360, "milp": 360, "diff": 220}
        for col_id in comp_cols:
            self.comparison_tree.heading(col_id, text=comp_headings[col_id])
            self.comparison_tree.column(col_id, width=comp_widths[col_id], anchor="w" if col_id != "diff" else "center")
        comp_scroll = ttk.Scrollbar(comp_table_card, orient="vertical", command=self.comparison_tree.yview)
        self.comparison_tree.configure(yscrollcommand=comp_scroll.set)
        self.comparison_tree.pack(side="left", fill="both", expand=True)
        comp_scroll.pack(side="right", fill="y")

        self.reload_cities()
        self.reload_vehicles(select_key=DEFAULT_VEHICLE_KEY)

    def reload_cities(self, select_origin=None, select_destination=None):
        self.cities = load_city_coordinates(CITY_COORDINATES, self.custom_cities_path)
        names = tuple(self.cities.keys())
        self.origin_box.configure(values=names)
        self.destination_box.configure(values=names)
        if select_origin and select_origin in self.cities:
            self.origin_var.set(select_origin)
        elif self.origin_var.get() not in self.cities and names:
            self.origin_var.set(names[0])
        if select_destination and select_destination in self.cities:
            self.destination_var.set(select_destination)
        elif self.destination_var.get() not in self.cities and len(names) > 1:
            self.destination_var.set(names[1])

    def swap_origin_destination(self):
        origin = self.origin_var.get()
        destination = self.destination_var.get()
        self.origin_var.set(destination)
        self.destination_var.set(origin)
        self.status_var.set(f"Origen i destinació invertits: {destination} → {origin}.")

    def open_add_city_dialog(self):
        def handle_created(name, _coords):
            self.reload_cities()
            self.destination_var.set(name)
            self.status_var.set(f"Ciutat afegida a {CUSTOM_CITIES_REL.as_posix()} i seleccionada com a destinació: {name}.")

        AddCityDialog(self.root, self.custom_cities_path, CITY_COORDINATES, handle_created)

    def toggle_itinerary(self, model_name):
        visible = not self.itinerary_visible[model_name]
        self.itinerary_visible[model_name] = visible
        count = self.itinerary_counts[model_name]
        if visible:
            self.itinerary_containers[model_name].pack(fill="x", pady=(4, 0))
            self.itinerary_buttons[model_name].configure(text=f"▼ Amagar itinerari i parades ({count} etapes)")
        else:
            self.itinerary_containers[model_name].pack_forget()
            self.itinerary_buttons[model_name].configure(text=f"▶ Mostrar itinerari i parades ({count} etapes)")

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
            f"Font: {origin_text}"
        )
        self.update_battery_labels()

    def update_battery_labels(self):
        start_pct = self.start_pct_var.get()
        end_pct = self.end_pct_var.get()
        try:
            capacity = float(self.capacity_var.get().replace(",", "."))
            res_pct = float(self.reserve_pct_var.get())
            if not math.isfinite(capacity) or capacity <= 0 or not math.isfinite(res_pct):
                raise ValueError
        except (ValueError, tk.TclError):
            self.start_kwh_var.set(f"{start_pct}% (— kWh)")
            self.end_kwh_var.set(f"{end_pct}% (— kWh)")
            return

        reserve_kwh = capacity * res_pct / 100.0
        start_kwh = capacity * start_pct / 100.0
        end_kwh = capacity * end_pct / 100.0
        self.start_kwh_var.set(f"{start_pct}% ({start_kwh:.1f} kWh)")
        if end_kwh < reserve_kwh:
            self.end_kwh_var.set(f"{end_pct}% → mín. {reserve_kwh:.1f} kWh ({res_pct:.0f}%)")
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
        self.swap_button.configure(state=state)
        self.add_city_button.configure(state=state)
        self.lambda_scale.configure(state=state)
        self.vehicle_filter_entry.configure(state=state)
        self.vehicle_box.configure(state=readonly_state)
        self.add_vehicle_button.configure(state=state)
        self.capacity_entry.configure(state=state)
        self.max_dc_entry.configure(state=state)
        self.reserve_spin.configure(state=state)
        self.start_pct_scale.configure(state=state)
        self.end_pct_scale.configure(state=state)

    def start(self):
        try:
            origin, destination, weight = validate_selection(
                self.origin_var.get(), self.destination_var.get(), self.lambda_var.get(), cities=self.cities
            )
            vehicle = dict(self.selected_vehicle())
            battery_params = validate_battery_parameters(
                self.capacity_var.get(),
                self.max_dc_var.get(),
                self.start_pct_var.get(),
                self.end_pct_var.get(),
                reserve_pct=self.reserve_pct_var.get(),
            )
        except (ValueError, tk.TclError) as error:
            messagebox.showerror("Selecció no vàlida", str(error), parent=self.root)
            return

        vehicle["usable_battery_kwh"] = battery_params["capacity_kwh"]
        vehicle["max_dc_kw"] = battery_params["max_dc_kw"]

        self.latest_results = {}
        self.latest_metadata = None
        self.comparison_summary_var.set("Calculant RCSP i MILP per generar la comparativa...")
        for item_id in self.comparison_tree.get_children():
            self.comparison_tree.delete(item_id)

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
                reserve_kwh=battery_params["reserve_kwh"],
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

            def save_visuals(model_name, result, result_path):
                nonlocal boundary_data
                if not result.get("feasible"):
                    return None, None, None
                map_path, profile_path, map_error = None, None, None
                try:
                    profile_path = plotter.plot_battery_profile(
                        result,
                        arcs_by_pair,
                        map_dir / f"{model_name.lower()}_profile.png",
                        title_prefix=f"Perfil de bateria — {model_name.upper()}",
                    )
                except (OSError, ValueError, KeyError, TypeError) as error:
                    map_error = str(error)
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
                    map_path = plotter.plot_route(
                        regions, route_result, route_nodes, geometries, map_dir / f"{model_name.lower()}.png",
                    )
                except (OSError, ValueError, KeyError, TypeError, plotter.OSRMError) as error:
                    map_error = str(error)
                return map_path, profile_path, map_error

            self.events.put(("status", "Resolent primer l'RCSP..."))
            rcsp_result = solve_rcsp(nodes, arcs, "origin", "destination", config)
            rcsp_result.update({"case": route_slug, "metadata": metadata})
            rcsp_path = run_dir / "rcsp.json"
            write_json(rcsp_path, rcsp_result)
            rcsp_image, rcsp_profile, rcsp_map_error = save_visuals("rcsp", rcsp_result, rcsp_path)
            self.events.put(("result", "RCSP", rcsp_result, metadata, arcs_by_pair, rcsp_image, rcsp_profile, rcsp_map_error))

            self.events.put(("status", "RCSP mostrat; resolent ara el MILP..."))
            milp_result = solve_milp(nodes, arcs, "origin", "destination", config)
            milp_result.update({"case": route_slug, "metadata": metadata})
            milp_path = run_dir / "milp.json"
            write_json(milp_path, milp_result)
            milp_image, milp_profile, milp_map_error = save_visuals("milp", milp_result, milp_path)
            self.events.put(("result", "MILP", milp_result, metadata, arcs_by_pair, milp_image, milp_profile, milp_map_error))
        except Exception as error:
            self.events.put(("error", f"{type(error).__name__}: {error}"))

    def _display_image(self, label_widget, path, max_size, fallback_text):
        if path is not None:
            with Image.open(path) as source:
                image = source.copy()
            image.thumbnail(max_size, Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(image)
            label_widget.configure(image=photo, text="")
            label_widget.image = photo
        else:
            label_widget.configure(image="", text=fallback_text)
            label_widget.image = None

    def update_result_tab(self, model_name, result, metadata, arcs_by_pair, image_path, profile_path, map_error):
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
            self.itinerary_counts[model_name] = 0
            label_prefix = "▼ Amagar" if self.itinerary_visible[model_name] else "▶ Mostrar"
            self.itinerary_buttons[model_name].configure(text=f"{label_prefix} itinerari i parades (0 etapes)")
            self._display_image(self.image_labels[model_name], None, (640, 440), "No hi ha mapa perquè la ruta és infactible.")
            self._display_image(self.profile_labels[model_name], None, (480, 440), "No hi ha perfil de bateria.")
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
        map_note = f"\nAvís gràfic: {map_error}" if map_error else ""
        cards["model"].set(
            f"Objectiu: {m['objective_min']:.2f} min eq.\n"
            f"Temps de càlcul: {m['computation_seconds']:.2f} s\n"
            f"{solver_detail}{map_note}"
        )

        rows = build_itinerary_rows(result, arcs_by_pair)
        self.itinerary_counts[model_name] = len(rows)
        label_prefix = "▼ Amagar" if self.itinerary_visible[model_name] else "▶ Mostrar"
        self.itinerary_buttons[model_name].configure(text=f"{label_prefix} itinerari i parades ({len(rows)} etapes)")
        for row in rows:
            tree.insert(
                "",
                "end",
                values=(
                    row["step"], row["role"], row["name"], row["leg_distance"],
                    row["arrival"], row["charge"], row["departure"],
                    row["power"], row["tariff"], row["stop_time"], row["cost"],
                ),
            )

        map_fallback = f"No s'ha pogut generar el mapa: {map_error}" if map_error else "Mapa no disponible."
        self._display_image(self.image_labels[model_name], image_path, (660, 450), map_fallback)
        self._display_image(self.profile_labels[model_name], profile_path, (490, 450), "Perfil no disponible.")

    def update_comparison_tab(self):
        rcsp_res = self.latest_results.get("RCSP")
        milp_res = self.latest_results.get("MILP")
        if rcsp_res is None or milp_res is None:
            return
        summary, rows = build_comparison_data(rcsp_res, milp_res, self.latest_metadata)
        self.comparison_summary_var.set(summary)
        for item_id in self.comparison_tree.get_children():
            self.comparison_tree.delete(item_id)
        for row in rows:
            self.comparison_tree.insert("", "end", values=row)

    def poll_events(self):
        try:
            event = self.events.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll_events)
            return

        if event[0] == "status":
            self.status_var.set(event[1])
        elif event[0] == "result":
            _, model_name, result, metadata, arcs_by_pair, image_path, profile_path, map_error = event
            self.latest_results[model_name] = result
            self.latest_metadata = metadata
            self.update_result_tab(model_name, result, metadata, arcs_by_pair, image_path, profile_path, map_error)
            self.notebook.select(self.tabs[model_name])
            if model_name == "RCSP":
                self.status_var.set("RCSP llest i visible; el MILP s'està calculant.")
            else:
                self.update_comparison_tab()
                self.status_var.set("RCSP, MILP i comparativa completats.")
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
