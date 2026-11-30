"""Auditoria local d'Open Charge Map i comparació amb MITECO, sense xarxa.

Executa: python -B scripts/05_inspect_openchargemap.py
Emet l'informe JSON per stdout; no escriu ni transforma cap dataset.
La referència temporal per defecte és la fi de la descàrrega del manifest.
Els preus extrets són declaracions del dataset, no tarifes verificades a l'operador.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import statistics
import sys
import unicodedata
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "data/raw/openchargemap_es"
MITECO_PATH = ROOT / "data/raw/chargers_spain.csv"
PRICE_CATEGORIES = (
    "eur_kwh", "per_minut", "per_sessio", "multiples_components",
    "gratuit", "informacio_generica", "desconegut", "altres",
)
NUMBER = r"\d+(?:[.,]\d+)?"
MONEY = rf"(?:€|eur(?:os?)?)\s*({NUMBER})|({NUMBER})\s*(?:€|eur(?:os?)?)"
ENERGY = re.compile(rf"(?<![\w.,'])(?:{MONEY})\s*(?:/|per\s+|por\s+)\s*kwh\b")
MINUTE = re.compile(rf"(?<![\w.,'])(?:{MONEY})\s*(?:/|per\s+|por\s+)\s*(?:min(?:ute|uto)?s?)\b")
SESSION = re.compile(rf"(?<![\w.,'])(?:{MONEY})\s*(?:/|per\s+|por\s+)\s*(?:session|sesion|charge|recarga)\b")
FREE_WORD = re.compile(r"\b(?:free|gratis|gratuit[oa]?|gratuita)\b")
PURE_FREE = re.compile(r"(?:free(?: of charge| charging)?|gratis|gratuit[oa]?|gratis\s*[-/]\s*free|free\s*[-/]\s*gratis|0\s*€|€\s*0)")
UNKNOWN = {"", "?", "unknown", "desconocido", "desconegut", "n/a", "na", "0", "-", "not known"}
EXCLUDED_REGIONS = {"Balears", "Canàries", "Ceuta", "Melilla"}


class AuditError(ValueError):
    pass


def normalise(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", value)
                            if not unicodedata.combining(c)).casefold().split())


def positive_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def parse_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except ValueError:
        return None


def load_download(directory: Path):
    """Verifica hashes, inventari, comptatges i cursor abans d'analitzar dades."""
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest.get("countrycode") != "ES":
        raise AuditError("El manifest no correspon a Espanya.")
    entries = manifest.get("pages") or []
    names = [entry.get("file", "") for entry in entries]
    if not entries or len(set(names)) != len(names) or any(not re.fullmatch(r"page_\d+\.json", n) for n in names):
        raise AuditError("Inventari de lots invàlid.")
    if set(names) != {p.name for p in directory.glob("page_*.json")}:
        raise AuditError("Els lots presents no coincideixen amb el manifest.")
    pois, seen, cursor, modes = [], set(), 0, set()
    for index, entry in enumerate(entries):
        body = (directory / entry["file"]).read_bytes()
        if hashlib.sha256(body).hexdigest() != entry.get("sha256"):
            raise AuditError(f"SHA-256 incorrecte: {entry['file']}")
        page = json.loads(body)
        if not isinstance(page, list) or any(not isinstance(p, dict) for p in page):
            raise AuditError("Un lot no és una llista d'objectes.")
        ids = [p.get("ID") for p in page]
        if any(type(i) is not int or i <= 0 for i in ids):
            raise AuditError("ID de POI invàlid.")
        if len(set(ids)) != len(ids) or seen.intersection(ids):
            raise AuditError("IDs duplicats dins o entre lots.")
        if ids and (ids[0] <= cursor or ids != sorted(ids)):
            raise AuditError("El cursor no avança ordenadament.")
        if (len(page), ids[0] if ids else None, ids[-1] if ids else None) != (
            entry.get("records"), entry.get("first_id"), entry.get("last_id")
        ):
            raise AuditError("Recomptes o extrems del lot diferents del manifest.")
        url = urlsplit(entry.get("url", ""))
        query = parse_qs(url.query)
        if (url.hostname != "api.openchargemap.io" or query.get("countrycode") != ["ES"]
                or query.get("sortby") != ["id_asc"] or query.get("greaterthanid") != [str(cursor)]):
            raise AuditError("Consulta del lot inconsistent amb la paginació d'Espanya.")
        if query.get("maxresults") != [str(manifest.get("page_size"))] or len(page) > manifest["page_size"]:
            raise AuditError("Mida del lot inconsistent amb maxresults.")
        modes.add((query.get("compact", ["<no especificat>"])[0], query.get("verbose", ["<no especificat>"])[0]))
        if not ids and index != len(entries) - 1:
            raise AuditError("Lot buit abans del final.")
        seen.update(ids)
        pois.extend(page)
        if ids:
            cursor = ids[-1]
    if entries[-1]["records"] != 0 or manifest.get("terminal_empty_page") is not True:
        raise AuditError("No hi ha lot buit terminal verificable.")
    if len(seen) != manifest.get("total_unique_pois") or not seen:
        raise AuditError("Total de POI inconsistent o buit.")
    if type(manifest.get("http_requests")) is not int or manifest["http_requests"] < len(entries):
        raise AuditError("Recompte de peticions impossible.")
    return pois, manifest, {
        "lots": len(entries), "lots_no_buits": len(entries) - 1,
        "poi_unics": len(seen), "duplicats_id": 0, "hashes_correctes": len(entries),
        "lot_buit_final": True, "modes_compact_verbose": sorted(modes),
        "inici_utc": manifest.get("started_at_utc"), "fi_utc": manifest.get("finished_at_utc"),
        "manifest_sha256": hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest(),
    }


def _amount(match):
    return float((match.group(1) or match.group(2)).replace(",", "."))


def classify_price(value):
    """Classificació disjunta i extracció conservadora; mai corregeix unitats.

    Només s'accepten tarifes completes simples, simples amb etiqueta AC/DC, o
    el patró exacte tarifa DC - tarifa AC. No s'infereixen unitats, cèntims,
    potències, subscripcions ni recàrrecs. Guarda de plausibilitat: 0..5 €/kWh.
    """
    text = normalise(value)
    energy = list(ENERGY.finditer(text))
    minute, session = list(MINUTE.finditer(text)), list(SESSION.finditer(text))
    rates = [_amount(m) for m in energy]
    flat = dc = ac = None
    if len(energy) == 1:
        match = energy[0]
        before, after = text[:match.start()].strip(), text[match.end():].strip()
        if not before and after in {"", "dc", "ac"} and 0 <= rates[0] <= 5:
            if not after:
                flat = dc = ac = rates[0]
            elif after == "dc":
                dc = rates[0]
            else:
                ac = rates[0]
    elif len(energy) == 2 and all(0 <= r <= 5 for r in rates):
        first, second = energy
        left = text[:first.start()].strip()
        middle = text[first.end():second.start()].strip()
        right = text[second.end():].strip()
        if not left and re.fullmatch(r"dc\s*[-;/]\s*", middle) and right == "ac":
            dc, ac = rates
        elif not left and re.fullmatch(r"ac\s*[-;/]\s*", middle) and right == "dc":
            ac, dc = rates
    free_unconditional = bool(PURE_FREE.fullmatch(text))
    numeric_kinds = sum(bool(x) for x in (energy, minute, session))
    extras = bool(re.search(r"parking|aparcamiento|estacionamiento|subscription|suscrip|minimum|after|despues|\+", text))
    if text in UNKNOWN:
        category = "desconegut"
    elif (len(energy) > 1 or numeric_kinds > 1 or (extras and (energy or minute or session or FREE_WORD.search(text)))):
        category = "multiples_components"
    elif free_unconditional or (flat == 0):
        category = "gratuit"
    elif energy:
        category = "eur_kwh"
    elif minute:
        category = "per_minut"
    elif session:
        category = "per_sessio"
    elif FREE_WORD.search(text) and not re.search(r"free\s+parking|aparcamiento gratis", text):
        category = "gratuit"
    elif re.search(r"app|tarif|price|cost|fee|pay|pago|consult|informacion|variable|segun|call|http", text):
        category = "informacio_generica"
    else:
        category = "altres"
    return {
        "categoria": category, "imports_eur_kwh_detectats": rates,
        "tarifa_plana_eur_kwh": flat, "tarifa_dc_eur_kwh": dc, "tarifa_ac_eur_kwh": ac,
        "gratuit_sense_condicions_al_text": free_unconditional,
        "eur_kwh_extret_fiable": any(x is not None for x in (flat, dc, ac)),
        "cost_dc_simple_utilitzable": dc is not None or free_unconditional,
    }


REGION_ALIASES = {
    "Catalunya": "catalunya|catalonia|cataluna|barcelona|girona|gerona|lleida|lerida|tarragona",
    "Aragó": "aragon|arago|zaragoza|huesca|teruel",
    "Madrid": "madrid|comunidad de madrid|madrid, comunidad de|community of madrid",
    "Comunitat Valenciana": "comunitat valenciana|comunidad valenciana|valencian community|valencia|valencia/valencia|alicante|alacant|alicante/alacant|castellon|castello|castellon/castello",
    "Andalusia": "andalucia|andalusia|almeria|cadiz|cordoba|granada|huelva|jaen|malaga|sevilla",
    "Castella i Lleó": "castilla y leon|castile and leon|avila|burgos|leon|palencia|salamanca|segovia|soria|valladolid|zamora",
    "Castella-la Manxa": "castilla-la mancha|castilla - la mancha|castile-la mancha|albacete|ciudad real|cuenca|guadalajara|toledo",
    "Galícia": "galicia|a coruna|coruna, a|la coruna|lugo|ourense|orense|pontevedra",
    "País Basc": "pais vasco|euskadi|basque country|araba|alava|araba/alava|bizkaia|vizcaya|gipuzkoa|guipuzcoa|guipuzkoa",
    "Astúries": "asturias|asturias / asturies|principality of asturias|asturias, principado de",
    "Cantàbria": "cantabria", "Extremadura": "extremadura|badajoz|caceres",
    "Múrcia": "murcia|region de murcia|murcia, region de|region of murcia",
    "Navarra": "navarra|navarre|comunidad foral de navarra|navarra, comunidad foral de|navarra - nafarroa|navarra / nafarroa",
    "La Rioja": "la rioja|rioja|rioja, la",
    "Balears": "illes balears|balears, illes|balearic islands|baleares|islas baleares|mallorca|menorca|eivissa|palma|pla de mallorca",
    "Canàries": "canarias|canary islands|las palmas|palmas, las|santa cruz de tenerife|tenerife|gran canaria|lanzarote",
    "Ceuta": "ceuta", "Melilla": "melilla",
}
REGION_MAP = {normalise(alias): region for region, aliases in REGION_ALIASES.items() for alias in aliases.split("|")}
POSTCODE_PREFIXES = {
    "Catalunya": ["08", "17", "25", "43"], "Aragó": ["22", "44", "50"], "Madrid": ["28"],
    "Comunitat Valenciana": ["03", "12", "46"], "Andalusia": ["04", "11", "14", "18", "21", "23", "29", "41"],
    "Castella i Lleó": ["05", "09", "24", "34", "37", "40", "42", "47", "49"],
    "Castella-la Manxa": ["02", "13", "16", "19", "45"], "Galícia": ["15", "27", "32", "36"],
    "País Basc": ["01", "20", "48"], "Astúries": ["33"], "Cantàbria": ["39"],
    "Extremadura": ["06", "10"], "Múrcia": ["30"], "Navarra": ["31"], "La Rioja": ["26"],
    "Balears": ["07"], "Canàries": ["35", "38"], "Ceuta": ["51"], "Melilla": ["52"],
}
POSTCODE_MAP = {prefix: region for region, prefixes in POSTCODE_PREFIXES.items() for prefix in prefixes}


def geography(poi):
    address = poi.get("AddressInfo") or {}
    region = REGION_MAP.get(normalise(address.get("StateOrProvince")))
    postcode = str(address.get("Postcode") or "").strip()
    postal_region = POSTCODE_MAP.get(postcode[:2]) if re.fullmatch(r"\d{5}", postcode) else None
    source = "StateOrProvince" if region else ("codi_postal_inferit" if postal_region else "desconegut")
    conflict = bool(region and postal_region and region != postal_region)
    region = region or postal_region or "Desconegut"
    lat, lon = address.get("Latitude"), address.get("Longitude")
    valid = (type(lat) in (int, float) and type(lon) in (int, float)
             and math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180)
    mainland = bool(valid and 36 <= lat <= 43.9 and -9.6 <= lon <= 3.4
                    and not (38.5 <= lat <= 40.2 and 1 <= lon <= 4.4)
                    and region not in EXCLUDED_REGIONS)
    spain_box = bool(valid and ((35.8 <= lat <= 43.9 and -9.6 <= lon <= 3.4)
        or (38.5 <= lat <= 40.2 and 1 <= lon <= 4.4) or (27.5 <= lat <= 29.6 and -18.3 <= lon <= -13.3)
        or (35.1 <= lat <= 36 and -5.5 <= lon <= -2.8)))
    return {"regio": region, "font_regio": source, "conflicte_regio_postal": conflict,
            "coordenades_valides": valid, "peninsular_aproximat": mainland, "caixa_espanya": spain_box}


def connection_candidate(connection):
    return (connection.get("ConnectionTypeID") == 33 and connection.get("CurrentTypeID") == 30
            and positive_number(connection.get("PowerKW")) and connection["PowerKW"] >= 50)


def date_summary(values, reference):
    values = list(values)
    dates = [parse_date(v) for v in values]
    valid = [d for d in dates if d is not None]
    return {"absents": sum(v is None or v == "" for v in values),
            "invalides": sum(v not in (None, "") and d is None for v, d in zip(values, dates)),
            "min": min(valid).isoformat() if valid else None, "max": max(valid).isoformat() if valid else None,
            "futures": sum(d > reference for d in valid),
            "mes_365_dies": sum(d < reference - timedelta(days=365) for d in valid)}


def frequencies(values):
    return dict(Counter(str(v) if v is not None else "<absent>" for v in values).most_common())


def inspect_pois(pois, reference):
    connections = [c for p in pois for c in (p.get("Connections") or [])]
    prices = {p["ID"]: classify_price(p.get("UsageCost")) for p in pois}
    geos = {p["ID"]: geography(p) for p in pois}
    powers = [c["PowerKW"] for c in connections if positive_number(c.get("PowerKW"))]
    technical = lambda c: (positive_number(c.get("PowerKW")) and c.get("ConnectionTypeID") not in (None, 0)
                           and c.get("CurrentTypeID") in (10, 20, 30))
    counted_prices = Counter(p["UsageCost"] for p in pois if isinstance(p.get("UsageCost"), str) and p["UsageCost"].strip())
    category_counts = Counter(v["categoria"] for v in prices.values())
    samples = {}
    for category in PRICE_CATEGORIES:
        examples, texts = [], set()
        for p in pois:
            value = p.get("UsageCost")
            if prices[p["ID"]]["categoria"] == category and value not in texts:
                texts.add(value)
                examples.append({"poi_id": p["ID"], "UsageCost": value,
                                 "operador": (p.get("OperatorInfo") or {}).get("Title"),
                                 "DateLastVerified": p.get("DateLastVerified"), "extraccio": prices[p["ID"]]})
                if len(examples) == 3:
                    break
        samples[category] = examples
    candidates, usable = [], []
    territory = defaultdict(Counter)
    candidate_connections = operational_connections = 0
    for p in pois:
        geo, price = geos[p["ID"]], prices[p["ID"]]
        regional = territory[geo["regio"]]
        regional["poi_totals"] += 1
        if not geo["peninsular_aproximat"]:
            continue
        regional["poi_peninsulars"] += 1
        selected = [c for c in (p.get("Connections") or []) if connection_candidate(c)]
        if not selected:
            continue
        candidates.append(p)
        candidate_connections += len(selected)
        regional["poi_candidats_tecnics"] += 1
        regional["connexions_candidates"] += len(selected)
        regional["candidats_amb_eur_kwh_dc"] += price["tarifa_dc_eur_kwh"] is not None
        regional["candidats_amb_cost_dc_simple_inclou_free"] += price["cost_dc_simple_utilitzable"]
        oper = [c for c in selected if c.get("StatusTypeID") == 50]
        if p.get("StatusTypeID") == 50 and p.get("UsageTypeID") in (1, 4, 5) and oper:
            usable.append(p)
            operational_connections += len(oper)
            regional["poi_publics_operatius"] += 1
            regional["publics_operatius_amb_eur_kwh_dc"] += price["tarifa_dc_eur_kwh"] is not None
            regional["publics_operatius_amb_cost_dc_simple_inclou_free"] += price["cost_dc_simple_utilitzable"]
    def price_subset(subset):
        n = len(subset)
        simple = sum(prices[p["ID"]]["tarifa_dc_eur_kwh"] is not None for p in subset)
        with_free = sum(prices[p["ID"]]["cost_dc_simple_utilitzable"] for p in subset)
        return {"poi": n, "eur_kwh_dc_fiable": simple, "percent_eur_kwh_dc": round(100 * simple / n, 2) if n else 0,
                "eur_kwh_dc_amb_poi_verificat_365_dies": sum(
                    prices[p["ID"]]["tarifa_dc_eur_kwh"] is not None
                    and parse_date(p.get("DateLastVerified")) is not None
                    and reference - timedelta(days=365) <= parse_date(p["DateLastVerified"]) <= reference for p in subset),
                "cost_dc_simple_inclou_free": with_free, "percent_cost_dc_inclou_free": round(100 * with_free / n, 2) if n else 0}
    coordinate_pairs = Counter(((p.get("AddressInfo") or {}).get("Latitude"), (p.get("AddressInfo") or {}).get("Longitude"))
                               for p in pois if geos[p["ID"]]["coordenades_valides"])
    all_ids = [c.get("ID") for c in connections]
    providers = Counter((p.get("DataProviderID"), (p.get("DataProvider") or {}).get("Title"),
        (p.get("DataProvider") or {}).get("License"), (p.get("DataProvider") or {}).get("IsOpenDataLicensed")) for p in pois)
    reliable_pois = [p for p in pois if prices[p["ID"]]["eur_kwh_extret_fiable"]]
    return {
        "estructura": {
            "poi": len(pois), "entrades_connections": len(connections), "poi_sense_connexions": sum(not p.get("Connections") for p in pois),
            "suma_quantity_informada_no_equival_a_carregadors": sum(c["Quantity"] for c in connections if positive_number(c.get("Quantity"))),
            "quantity_absent": sum(c.get("Quantity") is None for c in connections),
            "quantity_no_positiva_o_invalida": sum(c.get("Quantity") is not None and not positive_number(c["Quantity"]) for c in connections),
            "suma_numberofpoints_declarada": sum(p["NumberOfPoints"] for p in pois if positive_number(p.get("NumberOfPoints"))),
            "numberofpoints_absent": sum(p.get("NumberOfPoints") is None for p in pois),
            "numberofpoints_no_positiu_o_invalid": sum(p.get("NumberOfPoints") is not None and not positive_number(p["NumberOfPoints"]) for p in pois),
            "connexions_amb_info_tecnica": sum(technical(c) for c in connections),
            "poi_amb_info_tecnica": sum(any(technical(c) for c in p.get("Connections") or []) for p in pois),
            "connection_id_absent": all_ids.count(None),
            "connection_id_repeticions": len([i for i in all_ids if i is not None]) - len({i for i in all_ids if i is not None}),
            "uuid_repeticions": len([p for p in pois if p.get("UUID")]) - len({p["UUID"] for p in pois if p.get("UUID")}),
            "camps_poi": sorted(set().union(*(p.keys() for p in pois))),
            "camps_connection": sorted(set().union(*(c.keys() for c in connections))),
        },
        "qualitat": {
            "coordenades_invalides": sum(not g["coordenades_valides"] for g in geos.values()),
            "fora_caixes_espanya": sum(g["coordenades_valides"] and not g["caixa_espanya"] for g in geos.values()),
            "parelles_coordenades_compartides": sum(n > 1 for n in coordinate_pairs.values()),
            "poi_en_coordenades_compartides": sum(n for n in coordinate_pairs.values() if n > 1),
            "potencia_absent": sum(c.get("PowerKW") is None for c in connections),
            "potencia_invalida_no_absent": sum(c.get("PowerKW") is not None and not positive_number(c["PowerKW"]) for c in connections),
            "potencia_min_mediana_max": [min(powers), statistics.median(powers), max(powers)] if powers else [],
            "potencia_mes_1000": sum(v > 1000 for v in powers),
            "ccs2_no_dc": sum(c.get("ConnectionTypeID") == 33 and c.get("CurrentTypeID") != 30 for c in connections),
            "connector": frequencies((c.get("ConnectionType") or {}).get("Title") for c in connections),
            "tipus_corrent": frequencies((c.get("CurrentType") or {}).get("Title") for c in connections),
            "estat_poi": frequencies((p.get("StatusType") or {}).get("Title") for p in pois),
            "estat_connexions": frequencies((c.get("StatusType") or {}).get("Title") for c in connections),
            "accessibilitat": frequencies((p.get("UsageType") or {}).get("Title") for p in pois),
            "operadors": frequencies((p.get("OperatorInfo") or {}).get("Title") for p in pois),
            "dates": {key: date_summary((p.get(key) for p in pois), reference) for key in
                      ("DateCreated", "DateLastVerified", "DateLastStatusUpdate", "DateLastConfirmed")},
            "is_recently_verified": frequencies(p.get("IsRecentlyVerified") for p in pois),
            "regio_absent_o_buida": sum(not normalise((p.get("AddressInfo") or {}).get("StateOrProvince")) for p in pois),
            "font_regio": frequencies(g["font_regio"] for g in geos.values()),
            "conflictes_regio_postal": sum(g["conflicte_regio_postal"] for g in geos.values()),
            "pais": frequencies(((p.get("AddressInfo") or {}).get("Country") or {}).get("ISOCode") for p in pois),
        },
        "preus": {
            "UsageCost_present": sum("UsageCost" in p for p in pois),
            "UsageCost_no_nul": sum(p.get("UsageCost") is not None for p in pois),
            "UsageCost_no_buit": sum(counted_prices.values()),
            "UsageCost_nul": sum(p.get("UsageCost") is None for p in pois),
            "UsageCost_buit_o_espais": sum(isinstance(p.get("UsageCost"), str) and not p["UsageCost"].strip() for p in pois),
            "top_20_textos_exactes_no_buits": [{"text": text, "poi": count} for text, count in counted_prices.most_common(20)],
            "categories": {k: category_counts[k] for k in PRICE_CATEGORIES},
            "eur_kwh_extret_fiable_poi": len(reliable_pois),
            "percent_eur_kwh_fiable_sobre_tots": round(100 * len(reliable_pois) / len(pois), 2),
            "tarifa_plana_sense_etiquetes": sum(v["tarifa_plana_eur_kwh"] is not None for v in prices.values()),
            "tarifa_parella_exacta_dc_ac": sum(v["eur_kwh_extret_fiable"] and len(v["imports_eur_kwh_detectats"]) == 2 for v in prices.values()),
            "gratis_explicit_sense_condicions": sum(v["gratuit_sense_condicions_al_text"] for v in prices.values()),
            "tarifes_amb_import_mes_5_eur_kwh": sum(any(v > 5 for v in p["imports_eur_kwh_detectats"]) for p in prices.values()),
            "dates_poi_amb_preu_extret": date_summary((p.get("DateLastVerified") for p in reliable_pois), reference),
            "proveidors_amb_preu_extret": frequencies((p.get("DataProvider") or {}).get("Title") for p in reliable_pois),
            "UsageCost_present_a_connections": sum("UsageCost" in c for c in connections),
            "mostres_per_categoria": samples,
            "criteri": "Import explícit 0..5 EUR/kWh: tarifa sola, etiqueta AC/DC o parella exacta DC-AC. Exclosos recàrrecs, franges i condicions; free separat. Fiabilitat sintàctica, no vigència comercial.",
        },
        "rcsp": {
            "criteri_geografic": "Caixa lat [36,43.9], lon [-9.6,3.4], exclou caixa Balears i territoris insulars coneguts; no frontera GIS.",
            "peninsulars_aproximats": sum(g["peninsular_aproximat"] for g in geos.values()),
            "connexions_ccs2_dc_50_peninsulars": candidate_connections,
            "candidats_tecnics": price_subset(candidates),
            "connexions_candidates_publics_operatius": operational_connections,
            "candidats_publics_operatius": price_subset(usable),
            "publics_operatius_amb_registre": sum(p.get("UsageTypeID") == 4 for p in usable),
            "criteri_public_operatiu": "POI i connexió StatusTypeID=50; UsageTypeID 1,4,5. Membresia pot ser necessària; no és disponibilitat en temps real.",
            "territori": {k: dict(v) for k, v in sorted(territory.items())},
        },
        "procedencia": {
            "proveidors": [{"id": key[0], "nom": key[1], "llicencia_declarada": key[2],
                             "open_data_declarat": key[3], "poi": n} for key, n in providers.most_common()],
            "data_proveidor_importacio": date_summary(((p.get("DataProvider") or {}).get("DateLastImported") for p in pois), reference),
            "referencia_proveidor_present": sum(bool(p.get("DataProvidersReference")) for p in pois),
            "comentari_general_present": sum(bool(p.get("GeneralComments")) for p in pois),
            "data_especifica_tarifa": "No hi ha camp estructurat de data o font de UsageCost. Dates POI/proveïdor no certifiquen el preu.",
        },
    }


def inspect_miteco(path):
    """Recompta el CSV present; només crida funcions de preparació en memòria."""
    from charger_data import load_chargers, prepare_data, text_values
    spec = importlib.util.spec_from_file_location("prepare_miteco_audit", ROOT / "scripts/03_prepare_chargers.py")
    preparation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preparation)
    raw = load_chargers(path)
    prepared = prepare_data(raw)
    candidates, stages, _ = preparation.prepare_candidates(prepared)
    return {
        "files_connectors": len(raw), "installacions": int(raw["COD.INSTALACION"].nunique()),
        "punts": int(raw["ID. PUNTO DE RECARGA"].nunique()), "duplicats_fila": int(raw.duplicated().sum()),
        "ccs2_connectors": int(text_values(raw["TIPO CONECTOR"]).eq("IEC_62196_T2_COMBO").sum()),
        "dc_connectors": int(text_values(raw["TIPO DE CARGA"]).eq("DC").sum()),
        "potencia_informada_valida": int(prepared.potencia_kw.gt(0).sum()),
        "potencia_min_mediana_max": [float(prepared.potencia_kw.min()), float(prepared.potencia_kw.median()), float(prepared.potencia_kw.max())],
        "accessibilitat_connectors": text_values(raw["ACCESIBILIDAD"]).value_counts(dropna=False).to_dict(),
        "estat_informat_connectors": int(text_values(raw["ESTATUS"]).notna().sum()),
        "camp_tarifa": False, "tarifes_eur_kwh_estructurades": 0,
        "candidats_connectors": len(candidates), "candidats_installacions": int(candidates["COD.INSTALACION"].nunique()),
        "etapes": {label: {k: int(v) for k, v in row.items()} for label, row in stages.iterrows()},
        "territori_candidats_installacions": candidates.groupby("COMUNIDAD AUTONOMA")["COD.INSTALACION"].nunique().to_dict(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "nota": "Unitat fila=connector. IDs no equivalents a OCM; sense encreuament no es mesura cobertura compartida. Llicència no acreditada per metadades locals.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_PATH)
    parser.add_argument("--as-of", help="Data ISO de referència; per defecte, fi de descàrrega.")
    parser.add_argument("--miteco", type=Path, default=MITECO_PATH)
    parser.add_argument("--no-miteco", action="store_true")
    args = parser.parse_args(argv)
    try:
        pois, manifest, integrity = load_download(args.data_dir)
        reference = parse_date(args.as_of or manifest.get("finished_at_utc"))
        if reference is None:
            raise AuditError("Data de referència invàlida.")
        report = {"referencia_utc": reference.isoformat(), "integritat": integrity, **inspect_pois(pois, reference)}
        if not args.no_miteco:
            report["miteco"] = inspect_miteco(args.miteco) if args.miteco.is_file() else {"disponible": False}
    except (AuditError, OSError, json.JSONDecodeError) as error:
        print(f"Error d'auditoria: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
