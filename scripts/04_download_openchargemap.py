"""Descarrega els POI d'Espanya en lots JSON originals, sense sobreescriure dades.

Paginació documentada: sortby=id_asc i greaterthanid; continuem fins a un lot buit.
Cada resposta es conserva byte a byte, amb un manifest separat de procedència.
"""

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import IncompleteRead
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API_URL = "https://api.openchargemap.io/v3/poi/"
OUTPUT_PATH = Path(__file__).resolve().parents[1] / "data/raw/openchargemap_es"
ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
TIMEOUT_SECONDS = 60
PAGE_SIZE = 1000
MAX_REQUESTS = 100
MAX_ATTEMPTS = 3
REQUEST_INTERVAL = 1.0
MAX_RETRY_WAIT = 60
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class DownloadError(RuntimeError):
    """Error segur per mostrar al terminal, sense clau ni cos de resposta."""


def _read_api_key() -> str | None:
    key = os.environ.get("OPENCHARGEMAP_API_KEY", "").strip()
    if key:
        return key
    if not ENV_PATH.is_file():
        return None
    try:
        lines = ENV_PATH.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeError:
        raise DownloadError("El fitxer .env ha d'estar codificat en UTF-8.") from None
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if separator and name.strip() == "OPENCHARGEMAP_API_KEY":
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1].strip()
            return value or None
    return None


def _retry_delay(header: str | None, attempt: int) -> float:
    delay = float(2 ** attempt)
    if header:
        try:
            requested = float(header)
        except ValueError:
            try:
                date = parsedate_to_datetime(header)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                requested = (date - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                requested = 0
        if math.isfinite(requested):
            delay = max(delay, requested)
    if delay > MAX_RETRY_WAIT:
        raise DownloadError("Retry-After supera 60 s; torna-ho a provar més tard.")
    return delay


class _Client:
    def __init__(self, key, timeout, max_attempts, max_requests, interval):
        self.key = key
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.max_requests = max_requests
        self.interval = interval
        self.requests = 0

    def fetch(self, url: str) -> bytes:
        delay = self.interval
        for attempt in range(self.max_attempts):
            if self.requests >= self.max_requests:
                raise DownloadError("Límit de peticions assolit abans del lot buit; cobertura no verificada.")
            if self.requests:
                time.sleep(max(self.interval, delay))
            self.requests += 1
            request = Request(url, headers={
                "X-API-Key": self.key,
                "User-Agent": "ev-route-optimization/1.0",
                "Accept": "application/json",
            })
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return response.read()
            except HTTPError as error:
                code = error.code
                retry_after = error.headers.get("Retry-After") if error.headers else None
                error.close()
                if code not in RETRYABLE_STATUS or attempt + 1 == self.max_attempts:
                    raise DownloadError(f"Error HTTP {code}; descàrrega cancel·lada.") from None
                delay = _retry_delay(retry_after, attempt)
            except (OSError, IncompleteRead):
                if attempt + 1 == self.max_attempts:
                    raise DownloadError("Error de xarxa o timeout; intents esgotats.") from None
                delay = _retry_delay(None, attempt)
        raise AssertionError("Nombre d'intents invàlid")


def _validate_page(payload: bytes, cursor: int, seen: set[int]) -> list[int]:
    try:
        pois = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        raise DownloadError("Resposta JSON invàlida; no es publica cap dataset.") from None
    if not isinstance(pois, list):
        raise DownloadError("La resposta d'Open Charge Map no és una llista JSON.")
    ids = []
    page_ids = set()
    for poi in pois:
        identifier = poi.get("ID") if isinstance(poi, dict) else None
        if type(identifier) is not int or identifier <= 0:
            raise DownloadError("POI sense un ID enter positiu; no es pot verificar la paginació.")
        if identifier in seen or identifier in page_ids:
            raise DownloadError("ID duplicat dins d'un lot o entre lots; no es publica cap dataset.")
        if identifier <= (ids[-1] if ids else cursor):
            raise DownloadError("IDs fora d'ordre o cursor sense avançar; paginació no fiable.")
        address = poi.get("AddressInfo") or {}
        country = (address.get("Country") or {}) if isinstance(address, dict) else {}
        if isinstance(country, dict) and country.get("ISOCode") not in (None, "ES"):
            raise DownloadError("La resposta conté un país diferent d'ES.")
        ids.append(identifier)
        page_ids.add(identifier)
    return ids


def _check_destination(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise FileExistsError("La destinació ja existeix; tria un altre --output-dir.")


def download_pois(
    output_path: Path | None = None,
    *,
    api_key: str | None = None,
    timeout: float = TIMEOUT_SECONDS,
    page_size: int = PAGE_SIZE,
    max_requests: int = MAX_REQUESTS,
    max_attempts: int = MAX_ATTEMPTS,
    request_interval: float = REQUEST_INTERVAL,
) -> int:
    """Publica un directori nou amb lots originals i manifest; retorna POI únics.

    No confon un lot curt amb el final. El lot buit terminal també es conserva.
    En cas d'error es neteja l'àrea temporal i no es publica la destinació.
    L'esgotament del cursor no garanteix un cens complet ni una instantània estable.
    """
    output_path = Path(output_path) if output_path is not None else OUTPUT_PATH
    _check_destination(output_path)
    if any(type(value) is not int or value <= 0 for value in (page_size, max_requests, max_attempts)):
        raise DownloadError("page_size, max_requests i max_attempts han de ser enters positius.")
    if max_attempts > 5:
        raise DownloadError("Com a màxim es permeten 5 intents per lot.")
    if not math.isfinite(timeout) or timeout <= 0:
        raise DownloadError("El timeout ha de ser finit i positiu.")
    if not math.isfinite(request_interval) or request_interval < REQUEST_INTERVAL:
        raise DownloadError("L'interval entre peticions ha de ser almenys d'1 segon.")
    key = api_key or _read_api_key()
    if not key:
        raise DownloadError("Falta OPENCHARGEMAP_API_KEY a .env o a l'entorn.")
    if "\r" in key or "\n" in key:
        raise DownloadError("Format de clau API invàlid.")

    client = _Client(key, timeout, max_attempts, max_requests, request_interval)
    started = datetime.now(timezone.utc).isoformat()
    cursor = 0
    seen: set[int] = set()
    pages = []
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output_path.name}-", dir=output_path.parent) as directory:
        staging = Path(directory)
        while True:
            params = {
                "output": "json", "countrycode": "ES", "maxresults": page_size,
                "sortby": "id_asc", "greaterthanid": cursor,
                "compact": "false", "verbose": "true",
            }
            url = f"{API_URL}?{urlencode(params)}"
            payload = client.fetch(url)
            ids = _validate_page(payload, cursor, seen)
            if len(ids) > page_size:
                raise DownloadError("L'API no respecta maxresults; cobertura no verificable.")
            if not ids and not seen:
                raise DownloadError("Espanya ha retornat zero POI; resposta sospitosa, no es publica.")
            name = f"page_{len(pages) + 1:04d}.json"
            (staging / name).write_bytes(payload)
            pages.append({
                "file": name, "url": url, "records": len(ids),
                "first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None,
                "sha256": hashlib.sha256(payload).hexdigest(),
            })
            if not ids:
                break
            seen.update(ids)
            cursor = ids[-1]

        manifest = {
            "source": "Open Charge Map", "countrycode": "ES",
            "started_at_utc": started, "finished_at_utc": datetime.now(timezone.utc).isoformat(),
            "pagination": "id_asc / greaterthanid", "terminal_empty_page": True,
            "total_unique_pois": len(seen), "http_requests": client.requests,
            "page_size": page_size, "pages": pages,
            "coverage_note": "Cursor exhausted; not a census or a transactional snapshot. Country fields may be missing.",
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _check_destination(output_path)
        staging.rename(output_path)
    return len(seen)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_PATH, help="Directori nou; mai se sobreescriu.")
    parser.add_argument("--page-size", type=int, default=PAGE_SIZE)
    parser.add_argument("--max-requests", type=int, default=MAX_REQUESTS, help="Inclou reintents i lot buit final.")
    parser.add_argument("--max-attempts", type=int, default=MAX_ATTEMPTS)
    parser.add_argument("--timeout", type=float, default=TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    try:
        count = download_pois(
            args.output_dir, timeout=args.timeout, page_size=args.page_size,
            max_requests=args.max_requests, max_attempts=args.max_attempts,
        )
    except DownloadError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except OSError:
        print("Error de fitxers: destinació existent, inaccessible o sense espai; no se sobreescriu.", file=sys.stderr)
        return 1
    print(f"{count:,} POI únics desats a {args.output_dir} (lots originals i manifest).")
    print("Cursor esgotat; això no garanteix tots els carregadors existents a Espanya.")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
