# EV Route Optimization

Projecte universitari de planificació de rutes per a vehicles elèctrics, plantejat
com un **Resource Constrained Shortest Path (RCSP)**. Es volen estudiar temps de
conducció, parades, energia recarregada i cost econòmic. L'àmbit inicial és Espanya
peninsular, amb Catalunya com a primera zona de proves.

**Open Charge Map (OCM) és l'única font activa de carregadors.** El dataset per
als futurs scripts és **`data/processed/chargers.csv`**. No es combina amb MITECO
ni es generen CSV intermedis. OSRM i el model RCSP encara no estan implementats.

## Pipeline actiu

```text
04_download_openchargemap.py     [només quan cal una nova descàrrega]
        ↓
data/raw/openchargemap_es/       [lots JSON originals + manifest, ignorats per Git]
        ↓
05_inspect_openchargemap.py --no-miteco  [auditoria de només lectura]
        ↓
06_prepare_openchargemap.py      [reutilitza lectura, validació, geografia i preus de 05]
        ↓
data/processed/chargers.csv      [únic CSV normalitzat actiu]
```

Amb els JSON ja disponibles, executa des de l'arrel del repositori:

```powershell
python -B scripts/05_inspect_openchargemap.py --no-miteco
python -B scripts/06_prepare_openchargemap.py
python -B -m unittest discover -s tests -v
```

`06` no llegeix MITECO ni executa els scripts històrics. Mostra al terminal
comptatges de files i POI, anomalies, absents, territori i comparacions amb les
funcions d'inspecció OCM de `05`. Valida els hashes i la paginació abans d'exportar.
La publicació del CSV és atòmica. Si ja existeix, cal autoritzar-ne la regeneració:

```powershell
python -B scripts/06_prepare_openchargemap.py --overwrite
```

`--data-dir` permet indicar un altre directori de lots OCM. La sortida continua
sent `chargers.csv`: no es creen variants processades ni s'alteren els originals.
Els tests utilitzen dades sintètiques i fitxers temporals; no fan peticions a l'API.

## Dataset normalitzat

Una fila correspon a **una entrada de `Connections` d'un POI**. `quantity` pot
representar diversos connectors físics: no s'expandeix ni se suma com si acredités
carregadors independents. Es conserven AC, DC, baixa potència, ubicacions insulars,
accessos privats i preus desconeguts. Els candidats es marquen amb columnes.

Resultats de la descàrrega del **30/11/2026**, comprovats en generar el CSV:

| Selecció | Files / entrades de connexió | POI únics |
|---|---:|---:|
| Dataset complet | 32.140 | 20.761 |
| CCS2 + DC + ≥50 kW, tota Espanya | 8.234 | 7.521 |
| Candidats tècnics peninsulars | 7.764 | 7.074 |
| Candidats públics i operatius | 6.816 | 6.249 |
| Candidats tècnics amb tarifa DC €/kWh interpretable | 5.727 | 5.315 |
| Anteriors amb preu utilitzable, incloent gratuïtat explícita | 5.803 | 5.391 |
| Públics i operatius amb tarifa DC €/kWh interpretable | 5.156 | 4.822 |

Els recomptes equivalents de POI i connexions coincideixen amb `05`. El CSV té
**61 columnes**, UTF-8 i separador de comes; no inclou l'índex de pandas.

| Grup | Columnes |
|---|---|
| Identificació i ubicació | `poi_id`, `connection_id`, `station_name`, `operator_id`, `operator`, `country_code`, `region_raw`, `region`, `region_source`, `city`, `latitude`, `longitude` |
| Característiques | `connector_type_id`, `connector_type`, `current_type_id`, `current_type`, `power_kw`, `quantity` |
| Preus | `usage_cost_raw`, `price_text_state`, `tariff_type`, `price_eur_per_kwh`, `price_eur_per_kwh_dc`, `price_scope`, `price_applicable_dc`, `price_usable`, `is_free`, `has_usable_dc_kwh_price` |
| Accés i estat | `usage_type_id`, `usage_type`, `access_type`, `membership_required`, `notice_required`, `poi_status_id`, `poi_status`, `connection_status_id`, `connection_status`, `last_verified`, `last_verified_raw`, `access_comments`, `opening_hours` |
| Filtres | `is_mainland`, `is_ccs2`, `is_dc`, `power_ge_50kw`, `power_ge_150kw`, `is_public`, `is_operational`, `is_rcsp_candidate`, `is_public_operational_candidate` |
| Qualitat | `coordinates_valid`, `power_valid`, `has_anomaly`, `validation_issues` |
| Procedència | `source`, `source_url`, `provider_id`, `provider_name`, `provider_license`, `provider_open_data`, `snapshot_utc` |

Els identificadors s'han de rellegir amb `dtype="string"` per preservar zeros
inicials. Els indicadors són booleans anul·lables: **`True`, `False` o buit
(desconegut)**. En pandas cal llegir-los amb `dtype="boolean"`; no s'ha d'aplicar
`astype(bool)` a textos CSV ni substituir absents per `False` indiscriminadament.

`region` reutilitza els àlies de `05` i, quan cal, infereix la comunitat a partir
d'un codi postal de cinc dígits. `region_raw` i `region_source` permeten revisar
aquesta inferència. `is_mainland` és una aproximació amb caixes de coordenades i
territoris exclosos, no una frontera GIS; és desconegut si les coordenades no són
vàlides. Hi ha 1.230 POI candidats sense comunitat identificada.

`is_rcsp_candidate` exigeix, en la mateixa fila: península, CCS2, DC i ≥50 kW.
`is_public` inclou accés públic amb membresia o avís previ. Per reproduir el
subconjunt conservador de `05`, `is_public_operational_candidate` exigeix també
estatus 50 (Operational) al POI i a la connexió i exclou avís previ. La membresia
no s'exclou: cal comprovar que el vehicle/usuari la pot utilitzar. Estats parcials
o desconeguts no acrediten operativitat completa; l'estat declarat no és ocupació
ni disponibilitat en temps real.

## Interpretació dels preus

`usage_cost_raw` conserva el text original del **POI**, repetit a les seves
connexions. `price_scope="poi"` recorda que no és una tarifa específica del
connector ni una tarifa comprovada amb l'operador. `price_text_state` diferencia
camp absent, nul, buit i informat, fins i tot després d'exportar-los a CSV.

L'extracció de `05` és conservadora: accepta imports explícits 0..5 €/kWh,
tarifes simples AC/DC i parelles exactes DC-AC. No corregeix unitats ni inventa
imports per a textos sense unitats, franges, recàrrecs o subscripcions.

- `price_eur_per_kwh`: tarifa interpretada per al tipus de corrent de la fila;
  si el text no diferencia AC/DC, correspon a la tarifa general declarada al POI.
- `price_eur_per_kwh_dc`: component DC interpretable del POI, també conservat
  en files AC; per seleccionar carregadors DC cal combinar-lo amb `is_dc`.
- `price_applicable_dc`: `True` quan el text interpretable permet DC o declara
  gratuïtat sense condicions, `False` per una tarifa explícitament només AC,
  desconegut quan no es pot decidir.
- `has_usable_dc_kwh_price`: hi ha un import DC €/kWh interpretable. No implica
  que la fila sigui DC, operativa o pública. Un preu absent es manté desconegut.
- `price_usable`: el text permet una tarifa d'energia per al corrent de la fila
  o declara gratuïtat sense condicions. No valida accés, recàrrecs externs o vigència.
- `is_free`: gratuïtat explícita sense condicions al text. Un text `free` no
  inventa un import €/kWh: l'import resta buit. `0 €/kWh`, en canvi, és un import
  explícit; el text `0` sense unitats continua sent desconegut.

`tariff_type` diferencia `eur_kwh`, `gratuit`, `per_minut`, `per_sessio`,
`multiples_components`, `informacio_generica`, `desconegut` i `altres`. Una parella
AC/DC pot ser interpretable tot i classificar-se com a múltiples components.
La gratuïtat condicionada no és un cost zero utilitzable automàticament.

Les dates `last_verified` i `snapshot_utc` corresponen al POI i a la descàrrega,
**no a la vigència de la tarifa**. Els preus són declarats i poden estar desactualitzats.

## Anomalies i informació incompleta

No s'ha omès cap entrada de la descàrrega actual. Les 145 files amb anomalies
es conserven: 21 CCS2 fora de DC, 119 files amb conflicte regió/codi postal,
4 quantitats no positives i una potència de 1.500 kW. Els avisos poden solapar-se.
Els 119 conflictes corresponen a files de connexió; l'auditoria anterior en
comptava 75 POI. No s'eliminen duplicats: es marquen a `validation_issues`.

Els absents i les anomalies es compten separadament al terminal. Es conserven
valors numèrics anòmals i el detall original dels valors que no es poden convertir.
Les entrades que no siguin objectes JSON o siguin explícitament d'un altre país
es comptabilitzen com a omissions. Una discrepància amb `05` impedeix publicar
el CSV fins que es revisi.

No hi ha un camp estructurat d'horaris als JSON actuals: `opening_hours` queda
buit. `access_comments` conserva els comentaris originals, inclosos alguns horaris
en text lliure. No s'assumeix obertura 24/7 per defecte.

## Procedència, llicències i atribució

Font: [Open Charge Map](https://openchargemap.org/), consulta d'Espanya finalitzada
el **30/11/2026 a les 16:54:45 UTC**, sense filtres de potència, accés o preu.
El CSV és una **adaptació tabular**: s'han separat entrades de connexió,
normalitzat camps i afegit interpretacions i indicadors; no és una exportació
original ni té l'aval dels proveïdors.

Les metadades d'aquesta descàrrega identifiquen:

| Atribució original | POI | Llicència declarada |
|---|---:|---|
| Open Charge Map Contributors | 20.726 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Chargia Mobility SL | 22 | CC0 per acord de compartició |
| PowerGo, proveïdors 54 i 38 | 12 | CC0 per acord de compartició |
| Gaia Green Tech SLU | 1 | CC0 per acord de compartició |

Tots estan marcats `IsOpenDataLicensed=true`. Es permet versionar aquest CSV
amb les atribucions anteriors i les columnes `source*` i `provider_*`, que en
conserven la procedència per fila. En redistribuir-lo cal mantenir els crèdits,
els enllaços a les llicències i la indicació de les transformacions. Les aplicacions
que el mostrin han de fer visible l'atribució als proveïdors, segons les
[condicions d'OCM](https://openchargemap.org/about/terms). Una nova descàrrega
requereix tornar a revisar les seves metadades de llicència; no s'estén aquesta
conclusió automàticament a qualsevol dada OCM. No es garanteix exactitud comercial.

## Descàrrega, només quan sigui necessària

La descàrrega requereix una clau registrada a [Open Charge Map](https://openchargemap.org/profile).
No cal cap clau per auditar o preparar dades ja descarregades.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edita .env localment i configura OPENCHARGEMAP_API_KEY
python -B scripts/04_download_openchargemap.py
```

La clau de l'entorn té prioritat sobre `.env`; s'envia com a capçalera `X-API-Key`
i no apareix a URLs ni manifests. El descarregador pagina per ID fins a un lot
buit, conserva respostes originals i comprova duplicats i ordre. Usa 1.000 POI
per lot, mínim d'1 s entre peticions, timeout de 60 s, 3 intents per lot i un
límit global de 100 peticions, amb `Retry-After`. No publica resultats parcials
ni sobreescriu destinacions; `--output-dir` permet triar un directori nou.
Els paràmetres i la [política d'ús](https://openchargemap.org/develop/api) no
garanteixen un cens complet ni una instantània estable de tots els carregadors.

## Estructura i material històric

```text
data/raw/openchargemap_es/          # Font OCM original, ignorada per Git
data/processed/chargers.csv         # Únic dataset actiu normalitzat
scripts/04_download_openchargemap.py
scripts/05_inspect_openchargemap.py
scripts/06_prepare_openchargemap.py
tests/test_*openchargemap.py
src/                               # Model pendent
results/                           # Experiments pendents, ignorats per Git

data/raw/chargers_spain.csv         # MITECO històric, sense modificar
data/processed/chargers_candidates.csv # Processat històric, sense modificar
scripts/01_inspect_data.py          # Històric
scripts/02_analyze_chargers.py       # Històric
scripts/03_prepare_chargers.py       # Històric
scripts/charger_data.py             # Utilitats del pipeline històric
```

El material MITECO es conserva per traçabilitat i no participa al pipeline actiu.
La comparació opcional antiga de `05` continua disponible sense `--no-miteco`.
`data/raw/`, credencials, `.venv/`, memòries cau i `results/` estan ignorats.
Els dos CSV expressament permesos a Git són `chargers.csv` (actiu) i
`chargers_candidates.csv` (històric); no es creen altres CSV nous.

## Dades de vehicles elèctrics i híbrids

El catàleg d'EV Database de l'enllaç sol·licitat no proporciona una exportació
CSV pública i reutilitzable, així que el script usa el fallback obert de
Transport Canada: els recursos de vehicles elèctrics de bateria (BEV) i
híbrids endollables (PHEV). Els CSV originals es desen o es reutilitzen a
`data/raw/` i no se sobreescriuen; el resultat normalitzat es desa a
`data/processed/e_cars.csv`.

```powershell
python -B scripts/07_prepare_and_download_e-cars.py
```

El script baixa només els recursos absents, valida les columnes i combina els
dos tipus en un esquema comú sense descartar registres. Si cal regenerar la
sortida, cal autoritzar-ho explícitament:

```powershell
python -B scripts/07_prepare_and_download_e-cars.py --overwrite
```

## Proper desenvolupament

Definir un vehicle i un RCSP petit, validar una mostra de tarifes i accessos,
i obtenir distàncies i temps amb OSRM. No hi ha encara algorisme d'optimització,
consum del vehicle, corbes de recàrrega ni connexió amb serveis de rutes.
