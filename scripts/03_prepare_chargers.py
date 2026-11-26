"""Prepara connectors candidats per al model RCSP, sense alterar el CSV original.

Executa: python scripts/03_prepare_chargers.py
Sortida: data/processed/chargers_candidates.csv (UTF-8, separat per comes).
Una fila de sortida per cada registre candidat; no s'agreguen instal·lacions.
"""

from pathlib import Path
import sys

import numpy as np
import pandas as pd

from charger_data import (
    DATA_PATH, DATE_COLUMN, INSTALLATION, load_chargers, prepare_data, text_values,
)


OUTPUT_PATH = DATA_PATH.parents[1] / "processed/chargers_candidates.csv"
POINT = "ID. PUNTO DE RECARGA"
POINT_CODE = "COD. PUNTO DE RECARGA"
COMMUNITY = "COMUNIDAD AUTONOMA"
PROVINCE = "PROVINCIA"

# Noms normalitzats dels camps territorials de l'export. Els desconeguts
# no s'assumeixen peninsulars. També s'accepten els noms curts habituals.
MAINLAND_COMMUNITIES = {
    "andalucia", "aragon", "asturias, principado de", "asturias", "cantabria",
    "castilla - la mancha", "castilla-la mancha", "castilla y leon",
    "cataluna", "catalunya", "comunitat valenciana", "comunidad valenciana",
    "extremadura", "galicia", "madrid, comunidad de", "madrid",
    "murcia, region de", "murcia", "navarra, comunidad foral de", "navarra",
    "pais vasco", "rioja, la", "la rioja",
}
EXCLUDED_TERRITORIES = {
    "balears, illes", "balears", "illes balears", "baleares", "islas baleares",
    "canarias", "palmas, las", "las palmas", "palmas", "santa cruz de tenerife",
    "ceuta", "melilla", "ceuta y melilla",
}

OUTPUT_COLUMNS = [
    INSTALLATION, POINT, POINT_CODE, "ID. CONECTOR", "COD.OPERADOR",
    "NOMBRE INSTALACION", COMMUNITY, PROVINCE, "MUNICIPIO",
    "latitud_num", "longitud_num", "potencia_kw", "POTENCIA MAXIMA",
    "TIPO CONECTOR", "TIPO DE CARGA", "ACCESIBILIDAD", "accessibilitat_desconeguda",
    "TIPO HORARIO APERTURA", "HORARIO APERTURA", DATE_COLUMN, "data_modificacio",
]


def territory_values(values: pd.Series) -> pd.Series:
    return (text_values(values).str.normalize("NFKD")
            .str.encode("ascii", errors="ignore").str.decode("ascii")
            .str.casefold().str.replace(r"\s+", " ", regex=True))


def selection_masks(df: pd.DataFrame) -> dict[str, pd.Series]:
    lat, lon, power = df["latitud_num"], df["longitud_num"], df["potencia_kw"]
    valid_coords = (np.isfinite(lat) & np.isfinite(lon)
                    & lat.between(-90, 90) & lon.between(-180, 180))
    valid_power = np.isfinite(power) & power.gt(0)
    community = territory_values(df[COMMUNITY])
    province = territory_values(df[PROVINCE])
    territory = (community.isin(MAINLAND_COMMUNITIES) & province.notna()
                 & ~province.isin(EXCLUDED_TERRITORIES))
    # Comprovació aproximada, no una frontera GIS. La caixa de Balears
    # evita acceptar coordenades insulars etiquetades amb un territori peninsular.
    balearic_coords = lat.between(38.5, 40.2) & lon.between(1.0, 4.4)
    mainland_coords = (lat.between(36.0, 43.9) & lon.between(-9.6, 3.4)
                       & ~balearic_coords)
    return {name: mask.fillna(False) for name, mask in {
        "valid_coordinates": valid_coords,
        "valid_power": valid_power,
        "territory": territory,
        "mainland_coordinates": mainland_coords,
        "dc": text_values(df["TIPO DE CARGA"]).str.upper().eq("DC"),
        "ccs2": text_values(df["TIPO CONECTOR"]).str.upper().eq("IEC_62196_T2_COMBO"),
        "at_least_50": power.ge(50),
        "at_least_150": power.ge(150),
        "access_no": text_values(df["ACCESIBILIDAD"]).str.upper().eq("NO"),
    }.items()}


def identifier_counts(df: pd.DataFrame) -> dict[str, int]:
    return {
        "Connectors (files)": len(df),
        "Punts únics (ID)": int(text_values(df[POINT]).nunique()),
        "Instal·lacions úniques": int(text_values(df[INSTALLATION]).nunique()),
    }


def prepare_candidates(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    """Retorna candidats, etapes acumulatives i exclusions disjuntes.

    Rep el resultat de prepare_data(). Les dates no intervenen en la selecció.
    Els identificadors i els altres
    camps originals es conserven; els valors numèrics són columnes afegides.
    """
    masks = selection_masks(df)
    valid = masks["valid_coordinates"] & masks["valid_power"]
    territorial = valid & masks["territory"]
    mainland = territorial & masks["mainland_coordinates"]
    dc = mainland & masks["dc"]
    ccs2 = dc & masks["ccs2"]
    ccs50 = ccs2 & masks["at_least_50"]
    ccs150 = ccs50 & masks["at_least_150"]
    final = ccs50 & ~masks["access_no"]

    stages = pd.DataFrame.from_dict({
        "Original": identifier_counts(df),
        "Coordenades i potències vàlides": identifier_counts(df.loc[valid]),
        "Vàlids peninsulars": identifier_counts(df.loc[mainland]),
        "DC": identifier_counts(df.loc[dc]),
        "DC + CCS2": identifier_counts(df.loc[ccs2]),
        "DC + CCS2 >= 50 kW": identifier_counts(df.loc[ccs50]),
        "DC + CCS2 >= 150 kW": identifier_counts(df.loc[ccs150]),
        "Final: >= 50 kW i accés != NO": identifier_counts(df.loc[final]),
    }, orient="index")
    exclusions = pd.Series({
        "Coordenades o potències invàlides (unió)": int((~valid).sum()),
        "Territori exclòs, desconegut o incomplet (dels vàlids)": int((valid & ~territorial).sum()),
        "Coordenades no peninsulars (després del territori)": int((territorial & ~mainland).sum()),
        "No DC (dels peninsulars vàlids)": int((mainland & ~dc).sum()),
        "No CCS2 (dels DC)": int((dc & ~ccs2).sum()),
        "Potència < 50 kW (dels DC + CCS2)": int((ccs2 & ~ccs50).sum()),
        "Accessibilitat NO (dels DC + CCS2 >= 50 kW)": int((ccs50 & ~final).sum()),
    }, dtype="int64")
    if int(exclusions.sum()) + int(final.sum()) != len(df):
        raise RuntimeError("Els candidats i les exclusions no quadren amb l'entrada.")

    candidates = df.loc[final].copy()
    access = text_values(candidates["ACCESIBILIDAD"]).str.upper()
    candidates["accessibilitat_desconeguda"] = access.ne("SI").fillna(True)
    return candidates.loc[:, OUTPUT_COLUMNS], stages, exclusions


def installation_details(candidates: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Compta instal·lacions, no connectors; no altera les files candidates."""
    keys = candidates[[INSTALLATION, POINT, POINT_CODE, "ID. CONECTOR"]].copy()
    for column in keys:
        keys[column] = text_values(keys[column])
    # ID. CONECTOR només és únic dins d'un punt. Les files duplicades no
    # s'eliminen del CSV; es compta la clau composta per a aquesta estadística.
    connector_counts = keys.drop_duplicates().groupby(INSTALLATION).size()
    coordinates = candidates[["latitud_num", "longitud_num"]].copy()
    coordinates[INSTALLATION] = keys[INSTALLATION]
    coordinate_counts = coordinates.drop_duplicates().groupby(INSTALLATION).size()
    geography = pd.DataFrame({
        INSTALLATION: keys[INSTALLATION], COMMUNITY: text_values(candidates[COMMUNITY]),
    })
    distribution = geography.groupby(COMMUNITY, dropna=False)[INSTALLATION].nunique()
    details = pd.Series({
        "Instal·lacions amb múltiples connectors (clau punt + connector)": int(connector_counts.gt(1).sum()),
        "Instal·lacions amb coordenades diferents (parelles exactes)": int(coordinate_counts.gt(1).sum()),
    })
    return distribution.sort_values(ascending=False), details


def save_candidates(candidates: pd.DataFrame, path: Path = OUTPUT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    candidates.to_csv(path, index=False, encoding="utf-8", date_format="%Y-%m-%d %H:%M:%S")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raw = load_chargers()
    prepared = prepare_data(raw)
    candidates, stages, exclusions = prepare_candidates(prepared)
    # Informar de totes dues causes, que poden coincidir en una mateixa fila.
    masks = selection_masks(prepared)
    print("PREPARACIÓ DE CARREGADORS CANDIDATS — RCSP")
    print(f"Entrada: {DATA_PATH}")
    print("\nVALIDACIÓ (causes que poden solapar-se)")
    print(f"  Coordenades absents, no finites o fora de rang: {(~masks['valid_coordinates']).sum():,}")
    print(f"  Potències absents, no finites o <= 0: {(~masks['valid_power']).sum():,}")
    print("  Territori: comunitat peninsular reconeguda i província informada no exclosa.")
    print("  Coordenades: latitud [36, 43.9], longitud [-9.6, 3.4], fora de la caixa de Balears.")
    print("  Comprovació geogràfica aproximada; no és una validació de fronteres GIS.")
    print("\nETAPES ACUMULATIVES (150 kW és un subconjunt; el final parteix de 50 kW)")
    print(stages.to_string())
    print("\nEXCLUSIONS DEL CSV FINAL (causes disjuntes, en ordre)")
    print(exclusions.to_string())
    print(f"  Balanç: {int(exclusions.sum()):,} exclosos + {len(candidates):,} candidats = {len(raw):,} originals.")

    distribution, details = installation_details(candidates)
    print("\nINSTAL·LACIONS CANDIDATES PER COMUNITAT AUTÒNOMA")
    print(distribution.to_string())
    print("\nDETALLS DELS CANDIDATS")
    print(details.to_string())
    for column in [INSTALLATION, POINT, POINT_CODE, "ID. CONECTOR"]:
        print(f"  Registres amb {column} absent: {text_values(candidates[column]).isna().sum():,}")
    unknown = int(candidates["accessibilitat_desconeguda"].sum())
    print(f"  Accessibilitat desconeguda conservada: {unknown:,} connectors.")
    print("  NODISPONIBLE es conserva; no s'assumeix que cap estació sigui pública.")
    print(f"  Dates absents o invàlides conservades: {candidates['data_modificacio'].isna().sum():,}.")
    print("  No s'aplica cap filtre per antiguitat ni s'agreguen o dedupliquen registres.")
    save_candidates(candidates)
    print(f"\nCSV desat: {OUTPUT_PATH} ({len(candidates):,} files, {len(candidates.columns)} columnes).")


if __name__ == "__main__":
    main()
