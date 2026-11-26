"""Descarrega en JSON els punts de recàrrega d'Espanya des d'Open Charge Map.

Executa: python scripts/04_download_openchargemap.py
Sortida: data/raw/openchargemap_es.json
"""

import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


API_URL = (
    "https://api.openchargemap.io/v3/poi/"
    "?output=json&countrycode=ES&maxresults=5000"
)
OUTPUT_PATH = Path(__file__).resolve().parents[1] / "data/raw/openchargemap_es.json"
ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
TIMEOUT_SECONDS = 30


def _read_api_key() -> str | None:
    key = os.environ.get("OPENCHARGEMAP_API_KEY")
    if key:
        return key

    if not ENV_PATH.is_file():
        return None

    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if separator and name.strip() == "OPENCHARGEMAP_API_KEY":
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            return value or None
    return None


def download_pois(
    output_path: Path = OUTPUT_PATH,
    *,
    api_key: str | None = None,
    timeout: int = TIMEOUT_SECONDS,
) -> int:
    """Desa la resposta JSON de l'API i retorna el nombre de punts."""
    key = api_key or _read_api_key()
    if not key:
        raise RuntimeError(
            "Falta OPENCHARGEMAP_API_KEY. Registra una aplicació a "
            "https://openchargemap.org/profile i configura la variable d'entorn."
        )

    request = Request(
        API_URL,
        headers={
            "X-API-Key": key,
            "User-Agent": "ev-route-optimization/1.0",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()

    pois = json.loads(payload)
    if not isinstance(pois, list):
        raise ValueError("La resposta d'Open Charge Map no és una llista JSON.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(payload)
    return len(pois)


def main() -> None:
    count = download_pois()
    print(f"{count:,} punts desats a {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
