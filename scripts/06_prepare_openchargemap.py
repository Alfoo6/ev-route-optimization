"""Normalitza exclusivament OCM: un únic CSV, una fila per entrada Connections.

Reutilitza 05 per validar els lots, interpretar tarifes i classificar territoris.
No llegeix MITECO, no accedeix a la xarxa i no transforma els JSON originals.
"""

import argparse
from collections import Counter
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "data/raw/openchargemap_es"
OUTPUT_PATH = ROOT / "data/processed/chargers.csv"
spec = importlib.util.spec_from_file_location("ocm_inspection", ROOT / "scripts/05_inspect_openchargemap.py")
inspection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspection)

COLUMNS = [
    "poi_id", "connection_id", "station_name", "operator_id", "operator",
    "country_code", "region_raw", "region", "region_source", "city", "latitude", "longitude",
    "connector_type_id", "connector_type", "current_type_id", "current_type", "power_kw", "quantity",
    "usage_cost_raw", "price_text_state", "tariff_type", "price_eur_per_kwh", "price_eur_per_kwh_dc",
    "price_scope", "price_applicable_dc", "price_usable", "is_free", "has_usable_dc_kwh_price",
    "usage_type_id", "usage_type", "access_type", "membership_required", "notice_required",
    "poi_status_id", "poi_status", "connection_status_id", "connection_status",
    "last_verified", "last_verified_raw", "access_comments", "opening_hours",
    "is_mainland", "is_ccs2", "is_dc", "power_ge_50kw", "power_ge_150kw",
    "is_public", "is_operational", "is_rcsp_candidate", "is_public_operational_candidate",
    "coordinates_valid", "power_valid", "has_anomaly", "validation_issues",
    "source", "source_url", "provider_id", "provider_name", "provider_license", "provider_open_data",
    "snapshot_utc",
]
BOOLEAN_COLUMNS = [
    "price_applicable_dc", "price_usable", "is_free", "has_usable_dc_kwh_price",
    "membership_required", "notice_required", "is_mainland", "is_ccs2", "is_dc",
    "power_ge_50kw", "power_ge_150kw", "is_public", "is_operational", "is_rcsp_candidate",
    "is_public_operational_candidate", "coordinates_valid", "power_valid", "has_anomaly", "provider_open_data",
]
NUMERIC_COLUMNS = ["latitude", "longitude", "power_kw", "quantity", "price_eur_per_kwh", "price_eur_per_kwh_dc"]
ID_COLUMNS = ["poi_id", "connection_id", "operator_id", "connector_type_id", "current_type_id",
              "usage_type_id", "poi_status_id", "connection_status_id", "provider_id"]


def tri_and(*values):
    """Conjunció de tres valors: un desconegut no es transforma en False."""
    return False if any(v is False for v in values) else None if any(v is None for v in values) else True


def code(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value)
    return None


def identifier(value):
    return None if value is None or value == "" else str(value)


def number(value, field, issues, *, power=False):
    if value is None or value == "":
        return None
    original = value
    if isinstance(value, str):
        value = value.strip()
        if power:
            value = re.sub(r"\s*kW$", "", value, flags=re.IGNORECASE).strip()
        value = value.replace(",", ".")
    try:
        if isinstance(value, bool):
            raise ValueError
        result = float(value)
        if not math.isfinite(result):
            raise ValueError
        return result
    except (ValueError, TypeError, OverflowError):
        issues.append(f"{field}:invalid:{original!r}")
        return None


def operational(status):
    if status == 50:
        return True
    if status in (30, 100, 150, 200):
        return False
    # Unknown, absent i Partly Operational no acrediten operativitat completa.
    return None


def _object(value):
    return value if isinstance(value, dict) else {}


def _text_state(poi):
    if "UsageCost" not in poi:
        return "missing"
    if poi["UsageCost"] is None:
        return "null"
    return "blank" if isinstance(poi["UsageCost"], str) and not poi["UsageCost"].strip() else "value"


def normalise_pois(pois, snapshot_utc=None):
    """Conserva entrades dict, incloent anomalies; no expandeix Quantity.

    Els imports corresponen al text del POI, aplicat per AC/DC quan és explícit.
    price_usable avalua només interpretabilitat, no accés, operativitat o vigència.
    """
    rows, skipped = [], Counter()
    for poi in pois:
        if not isinstance(poi, dict):
            skipped["poi_no_objecte"] += 1
            continue
        address = _object(poi.get("AddressInfo"))
        country = _object(address.get("Country")).get("ISOCode")
        connections = poi.get("Connections")
        if connections is None:
            skipped["poi_sense_connections"] += 1
            continue
        if not isinstance(connections, list):
            skipped["connections_no_llista"] += 1
            continue
        if country not in (None, "", "ES"):
            skipped["connexions_pais_no_es"] += len(connections)
            continue
        operator = _object(poi.get("OperatorInfo"))
        provider = _object(poi.get("DataProvider"))
        usage = _object(poi.get("UsageType"))
        poi_status = _object(poi.get("StatusType"))
        raw_cost = poi.get("UsageCost")
        price = inspection.classify_price(raw_cost)
        usage_id = code(poi.get("UsageTypeID"))
        public = True if usage_id in (1, 4, 5, 7) else False if usage_id in (2, 3, 6) else None
        notice = None if usage_id in (None, 0) else usage_id in (3, 7)
        membership = usage.get("IsMembershipRequired")
        membership = membership if isinstance(membership, bool) else True if usage_id == 4 else None
        date = inspection.parse_date(poi.get("DateLastVerified"))
        opening = poi.get("OpeningHours") or address.get("OpeningHours") or None
        for connection in connections:
            if not isinstance(connection, dict):
                skipped["connexio_no_objecte"] += 1
                continue
            issues = []
            for label, value in (("poi_id", poi.get("ID")), ("connection_id", connection.get("ID"))):
                if code(value) in (None, 0):
                    issues.append(f"{label}:missing_or_invalid:{value!r}")
            lat = number(address.get("Latitude"), "latitude", issues)
            lon = number(address.get("Longitude"), "longitude", issues)
            power = number(connection.get("PowerKW"), "power_kw", issues, power=True)
            quantity = number(connection.get("Quantity"), "quantity", issues)
            coords_valid = lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180
            if lat is not None and lon is not None and not coords_valid:
                issues.append("coordinates:out_of_range")
            power_valid = power is not None and power > 0
            if power is not None and power <= 0:
                issues.append("power_kw:non_positive")
            if power is not None and power > 1000:
                issues.append("power_kw:above_1000_review")
            if quantity is not None and (quantity <= 0 or not quantity.is_integer()):
                issues.append("quantity:non_positive_or_fractional")
            connector_id = code(connection.get("ConnectionTypeID"))
            current_id = code(connection.get("CurrentTypeID"))
            ccs2 = None if connector_id in (None, 0) else connector_id == 33
            dc = True if current_id == 30 else False if current_id in (10, 20) else None
            if ccs2 is True and dc is False:
                issues.append("ccs2:current_not_dc")
            if current_id not in (None, 0, 10, 20, 30):
                issues.append("current_type:unknown_code")
            geo_poi = {**poi, "AddressInfo": {**address, "Latitude": lat, "Longitude": lon}}
            geo = inspection.geography(geo_poi)
            if geo["conflicte_regio_postal"]:
                issues.append("region:postcode_conflict")
            if coords_valid and not geo["caixa_espanya"]:
                issues.append("coordinates:outside_spain_boxes_review")
            mainland = geo["peninsular_aproximat"] if coords_valid else None
            if poi.get("DateLastVerified") and date is None:
                issues.append(f"last_verified:invalid:{poi['DateLastVerified']!r}")
            dc_rate, ac_rate = price["tarifa_dc_eur_kwh"], price["tarifa_ac_eur_kwh"]
            free = price["gratuit_sense_condicions_al_text"]
            selected_rate = dc_rate if dc is True else ac_rate if dc is False else price["tarifa_plana_eur_kwh"]
            price_known = price["categoria"] != "desconegut"
            price_usable = True if selected_rate is not None or free else False if price_known else None
            dc_applicable = True if dc_rate is not None or free else False if ac_rate is not None else None
            dc_kwh_usable = True if dc_rate is not None else False if price_known else None
            poi_status_id = code(poi.get("StatusTypeID"))
            connection_status_id = code(connection.get("StatusTypeID"))
            operative = tri_and(operational(poi_status_id), operational(connection_status_id))
            p50 = power >= 50 if power_valid else None
            p150 = power >= 150 if power_valid else None
            candidate = tri_and(mainland, ccs2, dc, p50)
            public_operational = tri_and(candidate, public, operative, None if notice is None else not notice)
            rows.append({
                "poi_id": identifier(poi.get("ID")), "connection_id": identifier(connection.get("ID")),
                "station_name": address.get("Title"), "operator_id": identifier(poi.get("OperatorID")),
                "operator": operator.get("Title"), "country_code": country,
                "region_raw": address.get("StateOrProvince"), "region": geo["regio"], "region_source": geo["font_regio"],
                "city": address.get("Town"), "latitude": lat, "longitude": lon,
                "connector_type_id": identifier(connection.get("ConnectionTypeID")),
                "connector_type": _object(connection.get("ConnectionType")).get("Title"),
                "current_type_id": identifier(connection.get("CurrentTypeID")),
                "current_type": _object(connection.get("CurrentType")).get("Title"), "power_kw": power, "quantity": quantity,
                "usage_cost_raw": raw_cost, "price_text_state": _text_state(poi), "tariff_type": price["categoria"],
                "price_eur_per_kwh": selected_rate, "price_eur_per_kwh_dc": dc_rate, "price_scope": "poi",
                "price_applicable_dc": dc_applicable, "price_usable": price_usable,
                "is_free": True if free or selected_rate == 0 else False if price_known else None,
                "has_usable_dc_kwh_price": dc_kwh_usable,
                "usage_type_id": identifier(poi.get("UsageTypeID")), "usage_type": usage.get("Title"),
                "access_type": "public" if public is True else "private" if public is False else "unknown",
                "membership_required": membership, "notice_required": notice,
                "poi_status_id": identifier(poi.get("StatusTypeID")), "poi_status": poi_status.get("Title"),
                "connection_status_id": identifier(connection.get("StatusTypeID")),
                "connection_status": _object(connection.get("StatusType")).get("Title"),
                "last_verified": date.isoformat() if date else None, "last_verified_raw": poi.get("DateLastVerified"),
                "access_comments": address.get("AccessComments"), "opening_hours": opening,
                "is_mainland": mainland, "is_ccs2": ccs2, "is_dc": dc, "power_ge_50kw": p50, "power_ge_150kw": p150,
                "is_public": public, "is_operational": operative, "is_rcsp_candidate": candidate,
                "is_public_operational_candidate": public_operational,
                "coordinates_valid": coords_valid if lat is not None and lon is not None else None,
                "power_valid": power_valid if power is not None else None,
                "has_anomaly": bool(issues), "validation_issues": json.dumps(issues, ensure_ascii=False),
                "source": "Open Charge Map", "source_url": f"https://openchargemap.org/site/poi/details/{poi.get('ID')}",
                "provider_id": identifier(poi.get("DataProviderID")), "provider_name": provider.get("Title"),
                "provider_license": provider.get("License"),
                "provider_open_data": provider.get("IsOpenDataLicensed") if isinstance(provider.get("IsOpenDataLicensed"), bool) else None,
                "snapshot_utc": snapshot_utc,
            })
    frame = pd.DataFrame(rows, columns=COLUMNS)
    # Cap deduplicació: es conserven totes les files i es marquen les repeticions.
    for column in ID_COLUMNS:
        frame[column] = frame[column].astype("string")
    identifiable = frame.poi_id.notna() & frame.connection_id.notna()
    duplicate_keys = identifiable & frame.duplicated(["poi_id", "connection_id"], keep=False)
    duplicate_rows = frame.duplicated(keep=False)
    duplicate_ids = frame.connection_id.notna() & frame.duplicated(["connection_id"], keep=False)
    for index in frame.index[duplicate_keys | duplicate_rows | duplicate_ids]:
        issues = json.loads(frame.at[index, "validation_issues"])
        if duplicate_keys.at[index]:
            issues.append("duplicate:poi_connection_key")
        if duplicate_ids.at[index]:
            issues.append("duplicate:connection_id")
        if duplicate_rows.at[index]:
            issues.append("duplicate:record")
        frame.at[index, "validation_issues"] = json.dumps(issues)
        frame.at[index, "has_anomaly"] = True
    for column in BOOLEAN_COLUMNS:
        frame[column] = frame[column].astype("boolean")
    for column in NUMERIC_COLUMNS:
        frame[column] = frame[column].astype("Float64")
    return frame, dict(skipped)


def summarise(frame, pois, skipped):
    def selected(flag):
        return frame.loc[frame[flag].fillna(False)]
    def counts(subset):
        return {"files": len(subset), "poi": int(subset.poi_id.nunique())}
    candidates = selected("is_rcsp_candidate")
    eligible = selected("is_public_operational_candidate")
    numeric_price = candidates.loc[candidates.has_usable_dc_kwh_price.fillna(False)]
    usable_price = candidates.loc[candidates.price_usable.fillna(False)]
    all_ccs_dc50 = frame.loc[(frame.is_ccs2 & frame.is_dc & frame.power_ge_50kw).fillna(False)]
    issues = Counter(issue.split(":invalid:")[0] for cell in frame.validation_issues for issue in json.loads(cell))
    return {
        "poi_llegits": len(pois), "entrades_connections_llegides": sum(len(p.get("Connections") or []) for p in pois if isinstance(p.get("Connections"), list)),
        "files_exportades": len(frame), "columnes": len(frame.columns), "poi_representats": int(frame.poi_id.nunique()),
        "omissions_estructura_o_pais": skipped,
        "ccs2_dc_50_espanya": counts(all_ccs_dc50), "candidats_tecnics_peninsulars": counts(candidates),
        "candidats_publics_operatius": counts(eligible),
        "candidats_amb_eur_kwh_dc": counts(numeric_price), "candidats_amb_preu_utilitzable_inclou_free": counts(usable_price),
        "publics_operatius_amb_eur_kwh_dc": counts(eligible.loc[eligible.has_usable_dc_kwh_price.fillna(False)]),
        "publics_operatius_amb_preu_utilitzable_inclou_free": counts(eligible.loc[eligible.price_usable.fillna(False)]),
        "files_amb_anomalia": int(frame.has_anomaly.sum()), "anomalies": dict(issues),
        "absents": {column: int(frame[column].isna().sum()) for column in COLUMNS if frame[column].isna().any()},
        "tarifes_per_fila_no_per_poi": frame.tariff_type.value_counts().to_dict(),
        "territori_candidats": {region: counts(group) for region, group in candidates.groupby("region", dropna=False)},
        "redistribucio_metadades_completes": bool(
            not frame.empty and frame.provider_open_data.fillna(False).all()
            and frame.provider_license.fillna("").str.strip().ne("").all()
            and frame.provider_name.fillna("").str.strip().ne("").all()),
    }


def crosscheck(report, reference):
    """Compara unitats equivalents: entrades amb entrades i POI amb POI."""
    rcsp = reference["rcsp"]
    pairs = {
        "files": (report["files_exportades"], reference["estructura"]["entrades_connections"]),
        "poi": (report["poi_representats"], reference["estructura"]["poi"]),
        "connexions_candidates": (report["candidats_tecnics_peninsulars"]["files"], rcsp["connexions_ccs2_dc_50_peninsulars"]),
        "poi_candidats": (report["candidats_tecnics_peninsulars"]["poi"], rcsp["candidats_tecnics"]["poi"]),
        "connexions_publics_operatius": (report["candidats_publics_operatius"]["files"], rcsp["connexions_candidates_publics_operatius"]),
        "poi_publics_operatius": (report["candidats_publics_operatius"]["poi"], rcsp["candidats_publics_operatius"]["poi"]),
        "poi_amb_eur_kwh_dc": (report["candidats_amb_eur_kwh_dc"]["poi"], rcsp["candidats_tecnics"]["eur_kwh_dc_fiable"]),
        "poi_amb_cost_dc_inclou_free": (report["candidats_amb_preu_utilitzable_inclou_free"]["poi"], rcsp["candidats_tecnics"]["cost_dc_simple_inclou_free"]),
        "poi_publics_amb_eur_kwh_dc": (report["publics_operatius_amb_eur_kwh_dc"]["poi"], rcsp["candidats_publics_operatius"]["eur_kwh_dc_fiable"]),
        "poi_publics_amb_cost_dc_inclou_free": (report["publics_operatius_amb_preu_utilitzable_inclou_free"]["poi"], rcsp["candidats_publics_operatius"]["cost_dc_simple_inclou_free"]),
    }
    return {"coincident": all(a == b for a, b in pairs.values()),
            "comparacions": {key: {"normalitzat": a, "inspeccio_05": b} for key, (a, b) in pairs.items()},
            "nota": "Quantity no s'expandeix. Preus del POI repetits a les seves connexions; per això els recomptes de files i POI difereixen."}


def save_chargers(frame, path, *, overwrite=False):
    """Publicació atòmica d'un únic CSV; cap sobreescriptura implícita."""
    path = Path(path).resolve()
    if path.name != "chargers.csv" or path.is_relative_to((ROOT / "data/raw").resolve()):
        raise ValueError("La sortida ha de ser chargers.csv fora de data/raw/.")
    if path.exists() and not overwrite:
        raise FileExistsError("chargers.csv ja existeix; usa --overwrite per regenerar-lo explícitament.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", suffix=".tmp", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            frame.to_csv(stream, index=False, lineterminator="\n")
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_PATH)
    parser.add_argument("--overwrite", action="store_true", help="Regenera només data/processed/chargers.csv.")
    args = parser.parse_args(argv)
    try:
        pois, manifest, integrity = inspection.load_download(args.data_dir)
        frame, skipped = normalise_pois(pois, manifest.get("finished_at_utc"))
        report = summarise(frame, pois, skipped)
        reference = inspection.inspect_pois(pois, inspection.parse_date(manifest["finished_at_utc"]))
        report["coherencia_05"] = crosscheck(report, reference)
        if not report["coherencia_05"]["coincident"]:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            raise ValueError("Recomptes diferents de 05; revisa les anomalies abans d'exportar.")
        save_chargers(frame, OUTPUT_PATH, overwrite=args.overwrite)
        report["integritat_lots"] = integrity
        report["csv"] = str(OUTPUT_PATH)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as error:
        print(f"Error de preparació: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
