"""Client OSRM limitat, amb memòria cau i sense estimar arcs inaccessibles."""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


class OSRMError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def write_json(path, value):
    """Publica JSON UTF-8 atòmicament, sense NaN no estàndard."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def coordinate_text(points):
    """El contracte públic és sempre (longitud, latitud), també al GeoJSON."""
    coordinates = []
    for point in points:
        if len(point) != 2:
            raise ValueError("Cada punt ha de tenir longitud i latitud.")
        lon, lat = map(float, point)
        if not math.isfinite(lon) or not math.isfinite(lat) or not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValueError("Coordenades fora de rang o no finites.")
        coordinates.append(f"{lon:.7f},{lat:.7f}")
    return ";".join(coordinates)


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise OSRMError("OSRM ha retornat una distància o durada invàlida.")
    return float(value)


def parse_table(payload, rows, columns):
    result = {}
    for key, output, divisor in (("distances", "distances_km", 1000),
                                  ("durations", "durations_min", 60)):
        matrix = payload.get(key)
        if not isinstance(matrix, list) or len(matrix) != rows:
            raise OSRMError(f"Matriu {key} absent o amb dimensions incorrectes.")
        converted = []
        for row in matrix:
            if not isinstance(row, list) or len(row) != columns:
                raise OSRMError(f"Matriu {key} amb dimensions incorrectes.")
            converted.append([None if cell is None else _number(cell) / divisor for cell in row])
        result[output] = converted
    if payload.get("fallback_speed_cells"):
        raise OSRMError("OSRM ha retornat estimacions fallback no sol·licitades.")
    # Un null en qualsevol recurs impedeix utilitzar l'arc. Cada valor es conserva.
    result["sources"] = payload.get("sources")
    result["destinations"] = payload.get("destinations")
    return result


class OSRMClient:
    def __init__(self, cache_dir, base_url="https://router.project-osrm.org", *,
                 timeout=60, max_requests=12, interval=1.0, offline=False):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("URL base OSRM invàlida.")
        if not math.isfinite(timeout) or timeout <= 0 or not math.isfinite(interval) or interval < 1:
            raise ValueError("Timeout positiu i interval mínim d'1 segon obligatoris.")
        if not isinstance(max_requests, int) or max_requests < 1:
            raise ValueError("El pressupost de peticions ha de ser positiu.")
        self.base_url = base_url.rstrip("/")
        self.cache_dir = Path(cache_dir)
        self.timeout, self.max_requests, self.interval = timeout, max_requests, interval
        self.offline = offline
        self.requests = 0
        self.cache_hits = 0
        self._last_request = None
        self.incidents = []
        self.provenance = []

    def _get(self, service, points, parameters):
        url = f"{self.base_url}/{service}/v1/driving/{coordinate_text(points)}?{urlencode(parameters, safe=',;')}"
        key = hashlib.sha256(url.encode()).hexdigest()
        path = self.cache_dir / f"{key}.json"
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if cached["url"] != url or cached["response"]["code"] not in {"Ok", "TooBig"}:
                    raise ValueError
                self.cache_hits += 1
                self.provenance.append({"url": url, "fetched_utc": cached["fetched_utc"], "cache_hit": True,
                                        "data_version": cached["response"].get("data_version")})
                if cached["response"]["code"] == "TooBig":
                    message = "OSRM TooBig (rebuig de mida conservat a la cau)."
                    self.incidents.append(message)
                    raise OSRMError(message, "TooBig")
                return cached["response"]
            except (ValueError, KeyError, TypeError) as error:
                raise OSRMError(f"Cau invàlida: {path}; elimina només aquesta entrada i repeteix.") from error
        if self.offline:
            raise OSRMError(f"Falta una resposta a la cau en mode --offline ({service}).")
        if self.requests >= self.max_requests:
            raise OSRMError(f"Límit de {self.max_requests} peticions assolit; no es fan més consultes.")
        if self._last_request is not None:
            time.sleep(max(0, self.interval - (time.monotonic() - self._last_request)))
        request = Request(url, headers={"User-Agent": "ev-route-optimization/1.0 (academic route graph experiment)",
                                        "Accept": "application/json"})
        self._last_request = time.monotonic()
        self.requests += 1
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            try:
                body = json.loads(error.read())
                code = body.get("code") if isinstance(body, dict) else None
            except (ValueError, UnicodeError):
                code = None
            if error.code == 414:
                code = "TooBig"
            if code == "TooBig":
                write_json(path, {"url": url, "fetched_utc": datetime.now(timezone.utc).isoformat(),
                                  "response": {"code": "TooBig"}})
            retry = error.headers.get("Retry-After") if error.headers else None
            message = f"OSRM HTTP {error.code} ({code or 'sense codi'})."
            if retry:
                message += f" Retry-After: {retry}; torna-ho a provar més tard."
            self.incidents.append(message)
            raise OSRMError(message, code) from error
        except (URLError, OSError, ValueError, UnicodeError) as error:
            message = f"Error de xarxa, timeout o JSON OSRM: {error}"
            self.incidents.append(message)
            raise OSRMError(message) from error
        if not isinstance(payload, dict) or payload.get("code") != "Ok":
            code = payload.get("code") if isinstance(payload, dict) else None
            message = f"OSRM {code or 'resposta invàlida'}: {payload.get('message', '') if isinstance(payload, dict) else ''}"
            self.incidents.append(message)
            if code == "TooBig":
                write_json(path, {"url": url, "fetched_utc": datetime.now(timezone.utc).isoformat(),
                                  "response": {"code": "TooBig"}})
            raise OSRMError(message, code)
        fetched = datetime.now(timezone.utc).isoformat()
        write_json(path, {"url": url, "fetched_utc": fetched, "response": payload})
        self.provenance.append({"url": url, "fetched_utc": fetched, "cache_hit": False,
                                "data_version": payload.get("data_version")})
        return payload

    def route(self, origin, destination):
        payload = self._get("route", [origin, destination], {"geometries": "geojson", "overview": "full"})
        try:
            route = payload["routes"][0]
            geometry = route["geometry"]
            if geometry["type"] != "LineString" or len(geometry["coordinates"]) < 2:
                raise ValueError
            coordinate_text(geometry["coordinates"])
            return {"distance_km": _number(route["distance"]) / 1000,
                    "duration_min": _number(route["duration"]) / 60,
                    "geometry": geometry, "waypoints": payload.get("waypoints")}
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise OSRMError("Geometria de ruta OSRM absent o invàlida.") from error

    def _table_block(self, points, sources=None, destinations=None):
        params = {"annotations": "distance,duration"}
        if sources is not None:
            params["sources"] = ";".join(map(str, sources))
            params["destinations"] = ";".join(map(str, destinations))
        payload = self._get("table", points, params)
        return parse_table(payload, len(points) if sources is None else len(sources),
                           len(points) if destinations is None else len(destinations))

    def table(self, points, *, block_size=10):
        if len(points) < 2 or block_size < 1:
            raise ValueError("Table necessita almenys dos punts i blocs positius.")
        try:
            return self._table_block(points)
        except OSRMError as error:
            if error.code != "TooBig":
                raise
        self.incidents.append("Table rebutjada per mida; divisió controlada en blocs.")
        n = len(points)
        size = min(block_size, max(1, n // 2))
        groups = [list(range(start, min(start + size, n))) for start in range(0, n, size)]
        if len(groups) ** 2 > self.max_requests - self.requests and not self.offline:
            raise OSRMError("La divisió Table superaria el pressupost; redueix els candidats o usa un servidor propi.")
        result = {"distances_km": [[None] * n for _ in points],
                  "durations_min": [[None] * n for _ in points],
                  "sources": [None] * n, "destinations": [None] * n}
        for source_group in groups:
            for destination_group in groups:
                indices = list(dict.fromkeys(source_group + destination_group))
                local = {global_index: index for index, global_index in enumerate(indices)}
                block = self._table_block([points[i] for i in indices],
                                          [local[i] for i in source_group], [local[i] for i in destination_group])
                for i, source in enumerate(source_group):
                    for j, destination in enumerate(destination_group):
                        for key in ("distances_km", "durations_min"):
                            result[key][source][destination] = block[key][i][j]
                    if block["sources"]:
                        result["sources"][source] = block["sources"][i]
                if block["destinations"]:
                    for j, destination in enumerate(destination_group):
                        result["destinations"][destination] = block["destinations"][j]
        return result
