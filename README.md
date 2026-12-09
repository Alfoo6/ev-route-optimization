# EV Route Optimization

Projecte universitari de planificació de rutes per a vehicles elèctrics, plantejat
com un **Resource Constrained Shortest Path (RCSP)**. Es volen estudiar temps de
conducció, parades, energia recarregada i cost econòmic. L'àmbit inicial és Espanya
peninsular, amb Catalunya com a primera zona de proves.

**Open Charge Map (OCM) és l'única font activa de carregadors.** El dataset per
als futurs scripts és **`data/processed/chargers.csv`**. No es combina amb MITECO
ni es generen CSV intermedis. Ja es construeix un graf viari amb OSRM i es resol
un primer RCSP amb bateria discretitzada, recàrregues parcials, temps i cost.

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
        ↓
07_build_route_graph.py          [ruta, corredor, POI, Table i energia]
        ↓
results/osrm/barcelona_madrid/   [GeoJSON i JSON del graf]
        ↓
08_optimize_rcsp.py              [Dijkstra amb bateria; només fitxers locals]
        ↓
results/rcsp/                    [solucions i validació contínua]
```

El solucionador MILP també pot generar rutes contínues i exportar-les a JSON.
Per representar una solució amb carreteres i límits de les 15 comunitats
autònomes peninsulars:

```powershell
python -B scripts/07_build_route_graph.py --max-candidates 18 --corridor-km 20 --reserve-kwh 6 --output-dir results/osrm/barcelona_madrid
python -B scripts/10_solve_milp.py --case real --lambdas 0
python -B scripts/11_plot_best_route.py --result results/milp/barcelona_madrid/known/lambda_0.json
```

El mapa PNG es desa a `results/maps/best_route.png`; si ja existeix, s'escull
automàticament `best_route_2.png`, `best_route_3.png`, etc., per no sobreescriure
mapes anteriors. També pots indicar una ruta concreta amb `--output`.
El traç de cada tram es recupera d'OSRM i es desa a la seva cau; el GeoJSON NUTS-2 2024 de GISCO es
descarrega una vegada i es desa a `results/maps/`. `--offline` evita consultes
a OSRM i exigeix que tant les geometries com els límits ja siguin locals.

Per obrir una finestra interactiva amb origen, destinació i lambda ajustables:

```powershell
python -B scripts/12_interactive_route.py
```

La finestra mostra primer el resultat RCSP i, mentre calcula el MILP en segon
pla, manté la ruta RCSP visible. Quan acaba, mostra també el mapa MILP en una
pestanya separada. El primer ús d'una parella de ciutats construeix el graf amb
OSRM; el graf es reutilitza en usos posteriors si les entrades no han canviat,
i cada execució desa els seus JSON i mapes en una carpeta pròpia sota `results/`.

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
scripts/07_build_route_graph.py     # Primer graf viari, sense solucionador
src/ev_route/                      # Client OSRM, candidats, vehicle i graf
tests/test_route_graph.py           # Dades sintètiques i OSRM simulat
results/osrm/                      # Experiments i cau, ignorats per Git
scripts/08_optimize_rcsp.py         # Experiments RCSP fictici i real, sense xarxa
src/ev_route/rcsp.py                # Lògica matemàtica independent de fitxers
src/ev_route/rcsp_io.py             # Adaptació dels JSON i tarifes
src/ev_route/rcsp_example.py        # Graf fictici amb solució manual
tests/test_rcsp.py                 # Reserva, recàrrega, objectiu, cicles i preus
results/rcsp/                      # Solucions RCSP, ignorades per Git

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

## Primer graf de rutes amb OSRM

Des de l'arrel, amb les dependències existents instal·lades (no s'afegeixen
paquets), executa:

```powershell
python -B -m unittest discover -s tests -v
python -B scripts/07_build_route_graph.py --max-candidates 18 --corridor-km 20 --reserve-kwh 6
```

Si utilitzes l'entorn virtual local, substitueix `python` per
`.venv\Scripts\python.exe`. Els dos scripts amb prefix `07` són independents:
el preparador de vehicles conserva el seu nom i no s'executa en construir el graf.
Els tests no consulten OSRM i utilitzen fitxers temporals.

Les coordenades de tots els arguments, GeoJSON i peticions són **longitud,
latitud**. Per canviar el trajecte i el nombre de candidats:

```powershell
python -B scripts/07_build_route_graph.py --origin 2.1734 41.3851 --destination -3.7038 40.4168 --origin-name Barcelona --destination-name Madrid --corridor-km 20 --max-candidates 18 --output-dir results/osrm/barcelona_madrid
```

La selecció reutilitza `is_public_operational_candidate` del CSV OCM i comprova
també `is_mainland`, `is_ccs2`, `is_dc` i `power_kw >= 50` a la mateixa connexió.
Per tant, exigeix operativitat declarada tant del POI com de la connexió, exclou
avís previ i conserva la possible necessitat de membresia. No reinterpreta les
tarifes ni llegeix dades històriques. Els IDs es llegeixen com a text i els
booleans com a anul·lables, sense convertir desconeguts en `False` al dataset.

Cada ubicació és un node identificat per `poi_id`; `compatible_connections`
conserva les connexions elegibles i `connections` conserva totes les connexions
originals del POI, incloses altres potències i AC, amb preus, accés i procedència.
Una tarifa absent continua sent desconeguda: no es filtra ni es converteix en
zero. Les coordenades discrepants entre connexions compatibles del mateix POI
provoquen un error per evitar inventar la seva ubicació.

La distància al corredor es calcula sobre **tots els segments** de la geometria
completa, amb projecció esfèrica sobre arcs menors de cercle màxim i radi mitjà
6.371.008,8 m. No són distàncies en graus ni només als vèrtexs. Aquesta aproximació
terrestre pot diferir aproximadament fins a un 0,6% d'un model el·lipsoïdal. Es
conserven els POI a menys de l'amplada configurada (20 km és la distància màxima
a cada costat). Es projecten sobre el recorregut i s'escullen els més propers a
objectius equidistants al llarg de la ruta, sense repeticions i amb desempat
determinista. `max_selection_gap_km` mesura la separació longitudinal màxima,
incloent origen i destinació, per revisar zones sense cobertura.

El client segueix els serveis [Route i Table d'OSRM](https://project-osrm.org/docs/v5.24.0/api/):
Route demana `geometries=geojson&overview=full`; Table demana
`annotations=distance,duration`. Els metres es converteixen a km i els segons a
minuts. Les matrius són **dirigides**, en ordre `node_ids`: fila origen, columna
destinació. OSRM retorna distàncies dels itineraris més ràpids, que poden diferir
en cada sentit; no són necessàriament els de menor distància.

Un `null` en distància o durada impedeix utilitzar l'arc. No s'envia
`fallback_speed` ni s'inventen distàncies geomètriques per als trajectes
inaccessibles. Es conserven els `n × (n − 1)` arcs potencials, sense bucles, amb
`reachable` per distingir els utilitzables; no s'han d'incorporar els inaccessibles
al futur solucionador. Les diagonals continuen a les matrius.

### Vehicle i energia aproximada

Per defecte se selecciona una fila concreta de `data/processed/e_cars.csv`:
**2026 Tesla Model 3 Premium-I (BEV)**. Es pot canviar amb `--vehicle-year`,
`--vehicle-make`, `--vehicle-model` i `--consumption highway|combined|city`.
Una selecció ambigua, consum absent o esquema inesperat provoca un error abans
de consultar OSRM. El consum d'autopista és el predeterminat: 16,1 kWh/100 km
per a aquesta fila, segons el catàleg canadenc existent.

El catàleg no conté capacitat de bateria. Com a aproximació simple sol·licitada,
s'estima amb l'autonomia i el consum **combinats del mateix registre**:

```text
bateria_util_estimada_kwh = electric_range_km × combined_consumption_kwh_100km / 100
                         = 463 × 15,3 / 100 = 70,839 kWh
energia_arc_kwh = distancia_km × consum_kwh_100km / 100
viable_sortint_ple = energia_arc_kwh <= bateria_util_kwh − reserva_kwh
```

La capacitat resultant no és una especificació ni una mesura real de bateria
útil: el consum homologat pot incorporar pèrdues de recàrrega i el cicle no
representa necessàriament la conducció real. Tampoc s'ha verificat la
compatibilitat física CCS2 de la variant canadenca del vehicle; en aquesta fase
s'utilitzen únicament els seus valors energètics com a escenari.

La reserva és configurable amb `--reserve-kwh` (6 kWh per defecte).
`--usable-battery-kwh` permet substituir l'estimació per una capacitat coneguda
o un escenari explícit. Sense dades per estimar-la, la capacitat i la viabilitat
energètica dels arcs accessibles resten `null`. `feasible_from_full_battery`
suposa sortir de cada node amb la bateria útil plena: no garanteix la viabilitat
d'una seqüència d'arcs, ni decideix quant o on recarregar. Els arcs inviables
energèticament es conserven marcats per facilitar experiments posteriors.

### Memòria cau, errors i resultats

La [política del servidor de demostració](https://github.com/Project-OSRM/osrm-backend/wiki/Demo-server)
limita l'ús a una petició per segon. El client fa peticions seqüencials, separades
almenys un segon, amb timeout de 60 s, User-Agent identificable i pressupost de
12 peticions de xarxa per execució. No executis diverses instàncies simultànies
contra el servidor públic. `--base-url`, `--timeout` i `--max-requests` són
configurables; l'experiment limita els candidats a 50 per evitar consultes massives.
No hi ha reintents automàtics de timeout, 429 ni errors de servei: es mostra la
incidència (incloent `Retry-After`, quan existeix) i es pot repetir més tard.

Table es consulta completa primer. **Només** davant `TooBig` o HTTP 414 es
divideix en blocs d'orígens/destinacions, amb coordenades locals reindexades i
reconstrucció dirigida de la matriu. `--table-block-size` (10 per defecte)
permet ajustar-los; abans de dividir es comprova el pressupost. Un altre rebuig
de mida atura l'experiment amb error, sense fer una cascada de subdivisions.

La cau local `results/osrm/cache/` conserva les respostes, URL exacta i data UTC,
amb clau SHA-256 de la consulta. També conserva rebutjos `TooBig` per reproduir
experiments dividits sense haver de tornar a enviar la consulta rebutjada.
No té caducitat automàtica: per refrescar dades de manera intencionada usa un
altre `--cache-dir`. Per reproduir l'experiment sense xarxa i conservar la
sortida inicial:

```powershell
python -B scripts/07_build_route_graph.py --max-candidates 18 --corridor-km 20 --reserve-kwh 6 --offline --output-dir results/osrm/barcelona_madrid_replay
```

Si manca una consulta, `--offline` s'atura. Un canvi només de vehicle o reserva
reutilitza les respostes OSRM. Amb els mateixos paràmetres, la sortida se
substitueix; `--output-dir` permet guardar experiments separats. Els datasets
originals no es modifiquen.

| Fitxer a `results/osrm/barcelona_madrid/` | Contingut |
|---|---|
| `base_route.geojson` | Feature LineString completa, distància, durada i punts ajustats a la xarxa |
| `candidates.json` | POI escollits, connexions, distància al corredor i progrés al trajecte |
| `matrices.json` | `node_ids`, `distances_km`, `durations_min`, `sources` i `destinations` d'OSRM |
| `nodes.json` | Origen, POI i destinació, amb IDs estables i opcions de càrrega |
| `arcs.json` | Parelles dirigides, POI, distància, durada, accessibilitat, energia i viabilitat |
| `summary.json` | Paràmetres, recomptes, hipòtesis energètiques, consultes, incidències i hashes dels inputs |

Els JSON es publiquen amb substitució atòmica per fitxer i `null` estàndard, sense
`NaN`. Es desen després d'obtenir i validar totes les dades del graf. `results/`
i la cau continuen ignorats per Git. Els punts `sources` i `destinations` permeten
revisar l'ajust d'OSRM a la xarxa: les distàncies viàries es calculen entre aquests
punts ajustats, no incorporen necessàriament l'accés exacte fins al connector.
Les geometries i rutes deriven d'[OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
(ODbL) mitjançant OSRM; les connexions conserven l'atribució OCM i dels proveïdors.

### Resultat real Barcelona–Madrid, 02/12/2026

Prova amb les coordenades dels exemples, corredor de 20 km, màxim de 18 POI i
reserva de 6 kWh. Les consultes van acabar a les 18:06 CET. La cau conserva les
respostes exactes; OSRM no va informar de `data_version`, així que no es coneix
la data del mapa utilitzat.

| Mètrica | Resultat |
|---|---:|
| Ruta base | 617,205 km |
| Temps estimat de conducció | 412,468 min (6 h 52 min) |
| POI inicialment compatibles | 6.249 |
| POI dins del corredor | 1.362 |
| POI seleccionats | 18 |
| Separació longitudinal màxima de la selecció | 46,117 km |
| Nodes | 20 |
| Arcs dirigits potencials / accessibles | 380 / 380 |
| Arcs inaccessibles / incidències OSRM | 0 / 0 |
| Energia estimada de la ruta base | 99,370 kWh |
| Bateria útil aproximada / reserva | 70,839 / 6 kWh |
| Arcs viables sortint amb bateria plena | 309 de 380 |
| Consultes reals | 2 (Route + Table, sense dividir) |

Les 190 parelles de nodes tenen distàncies diferents segons el sentit. Les
connexions consecutives de la selecció són accessibles i viables amb bateria
plena: el tram més llarg és de 63,718 km (10,259 kWh). Això valida una cadena de
trams curts amb possibilitat de recàrrega als POI; encara no valida una política
de recàrrega ni una solució RCSP. S'han conservat dos POI sense preu DC d'energia
utilitzable i l'ajust màxim dels punts d'OSRM a la xarxa és de 134,814 m.

La reproducció `--offline` reutilitza les dues respostes i no fa peticions.
Els tests cobreixen coordenades i unitats, segments, agrupació i preus absents,
distribució longitudinal, matrius asimètriques, `null`, límits de peticions,
divisió Table, construcció del graf, estimació de bateria i consum d'energia.

El graf és una base adequada per implementar un RCSP experimental: ja té nodes
de càrrega amb alternatives i recursos dirigits de distància, temps i energia.
La ruta directa supera l'energia disponible amb la reserva i, per tant, aquest
escenari necessita recàrrega. La selecció geogràfica és una heurística inicial;
el corredor i els 18 POI poden excloure solucions millors i no garanteixen
optimalitat global ni cobertura suficient per a qualsevol vehicle.

## Primer optimitzador RCSP funcional

`scripts/08_optimize_rcsp.py` executa primer un cas fictici verificable a mà i
després resol Barcelona–Madrid llegint els JSON ja generats. **No consulta OSRM**
ni modifica datasets o el graf original. `src/ev_route/rcsp.py` conté únicament
estructures matemàtiques, Dijkstra i reproducció de la solució; `rcsp_io.py`
converteix els fitxers existents en nodes, arcs i opcions de càrrega.

### Model i discretització

L'estat és `(node, unitats_energia_sobre_reserva, connector_actiu)`; el connector
actiu és buit en arribar conduint i identifica una opció durant la recàrrega.
S'acumulen temps de conducció, recàrrega, parades i cost de l'energia comprada:

```text
J = minuts_conducció + minuts_recàrrega + minuts_fixos + lambda × cost_euros
P_efectiva = min(P_DC_vehicle, P_connexió)
minuts_recàrrega = 60 × kWh_comprats / P_efectiva
cost_euros = kWh_comprats × tarifa_eur_kWh
```

`lambda` està en min/€ i ha de ser no negatiu. Es minimitza aquest objectiu
escalar, no la distància ni el nombre de parades. El cost inicial de la bateria
no s'imputa: l'energia inicial és un recurs ja disponible, sense valor residual
al destí. Conduir consumeix l'energia de cada arc dirigit i afegeix el seu temps;
no s'utilitzen arcs inaccessibles. Només es pot carregar als nodes amb connexions
DC compatibles, accés/estat declarats compatibles i una tarifa habilitada.

La bateria es representa amb nivells `reserva + k × pas`, amb pas d'1 kWh per
defecte. Energia inicial i capacitat es redueixen al nivell inferior; el consum
de **cada arc** es divideix pel pas i s'arrodoneix a l'alça. Es fa servir
`Decimal(str(valor))` per evitar arrodoniments cap avall ocults als llindars.
La conducció només és vàlida si el nivell resultant queda sobre la reserva.
El pas de recàrrega és configurable i ha de ser un múltiple positiu del pas
d'energia. La recàrrega no supera el nivell discret inferior a la capacitat.

Cada increment defineix una **consigna d'energia de sortida**, no una compra
obligatòria d'aquells kWh amb independència de la bateria real. Dijkstra calcula
temps i cost amb tot l'increment discret, obtenint una cota conservadora.
Després es reprodueix la ruta des de l'energia inicial real, amb els consums
originals: a cada consigna es compra només `max(0, consigna − energia_real)`.
Això conserva el marge acumulat pels arrodoniments i evita sobreomplir la
bateria. Si una consigna ja està coberta pel marge, no es compra energia en
aquell increment; es conserva el temps fix de la visita planificada.

La bateria contínua queda sempre per sobre del nivell discret: conduir perd
menys energia que la prevista i carregar fins a una consigna no redueix l'energia
existent. Les consignes no superen la capacitat. La validació comprova reserva,
capacitat, continuïtat, connector i balanç
`energia_inicial + recàrregues − consums = energia_final`. Un error impedeix
publicar una solució com a vàlida.

Els resultats distingeixen **`planned_objective_min`**, l'objectiu discret
conservador que s'ha optimitzat, de **`objective_min`**, el J de la reproducció
contínua, calculat amb els kWh efectivament comprats. També es desen les visites,
consignes i càrregues previstes. La solució és òptima per al model discret
conservador; no s'afirma que sigui òptima per al problema continu. Es pot perdre
menys d'un pas a l'inici i per cada arc, i part de la capacitat queda fora de la
graella. Un pas més fi pot canviar parades, compres i viabilitat; un fals negatiu
per discretització és possible i no autoritza relaxar reserva ni capacitat.

Els cinc minuts fixos s'afegeixen només al primer increment de la visita. El
connector queda fixat durant aquesta sessió, de manera que no es combinen
potències ni tarifes de connexions diferents. En sortir conduint, l'estat de
sessió es reinicia; tornar a la mateixa estació és una altra visita amb un altre
cost fix. Es conserven totes les opcions compatibles i Dijkstra escull quina
utilitzar. `quantity` no multiplica la potència.

L'algorisme utilitza una cua de prioritat amb pesos no negatius; cada estat es
tanca una única vegada i es reconstrueix la solució amb predecessors. Desempata
per temps, cost i nombre de parades. El nombre d'estats és finit, com a màxim
`(K + 1) × suma_nodes(1 + nombre_opcions_del_node)`. Els cicles no es prohibeixen:
una desviació per carregar barat podria ser útil, però els cicles de pes zero
no generen relaxacions infinites.

### Preus i paràmetres del vehicle

`--price-mode known` utilitza imports DC €/kWh només amb `price_usable=True` i
`price_applicable_dc=True`, o gratuïtat explícita utilitzable. Un preu nul,
ambigu, condicional o no aplicable mai es converteix en zero. El mode
`--price-mode simulated --simulated-price-eur-kwh 0.60` habilita aquestes opcions
amb un import simulat i `price_source="simulated_unknown_or_ambiguous"`. Les
tarifes conegudes continuen sent les declarades; es preserven també les
exclusions i el motiu. En el graf real hi ha 16 POI amb tarifa habilitada en
mode `known`, i 18 en mode simulat.

El vehicle es rellegeix del catàleg segons l'any, marca, model i columna de consum
guardats al manifest del graf. Es comprova que el consum coincideixi i que cada
arc compleixi `energia = distancia × consum / 100`; una discrepància atura la
lectura. L'indicador anterior `feasible_from_full_battery` no substitueix les
restriccions del solucionador: la capacitat, l'energia inicial i la reserva es
validen de nou per a cada experiment.

Barcelona–Madrid reutilitza 70,839 kWh aproximats, 16,1 kWh/100 km d'autopista i
6 kWh de reserva. Els 463 km homologats i el consum combinat de 15,3 donen la
capacitat aproximada; amb el consum d'autopista equivaldria a uns 440 km abans
de reserva. Són cicles diferents i no especificacions de bateria verificades.
La capacitat real, potència DC màxima i compatibilitat de connector no consten
al catàleg: els **150 kW i CCS2 (ID OCM 33) són hipòtesis experimentals explícites**,
configurables amb `--vehicle-max-dc-kw` i `--connector-id` (repetible).

### Execució i fitxers

```powershell
python -B -m unittest discover -s tests -v
# Primer el fictici, després el graf local; lambda=0 i lambda=10
python -B scripts/08_optimize_rcsp.py
# Només el fictici, sempre amb les dades del cas manual
python -B scripts/08_optimize_rcsp.py --case synthetic
# Només el real, pas de 2 kWh i hipòtesis explícites
python -B scripts/08_optimize_rcsp.py --case real --lambdas 0 10 --energy-step-kwh 2 --vehicle-max-dc-kw 150 --stop-minutes 5
# Habilitar preus simulats sense consultar cap servei
python -B scripts/08_optimize_rcsp.py --case real --price-mode simulated --simulated-price-eur-kwh 0.60
```

També es poden configurar `--capacity-kwh`, `--initial-kwh`, `--reserve-kwh`,
`--charge-step-kwh`, `--graph-dir`, `--vehicles`, `--origin`, `--destination` i
`--output-dir`. Per defecte s'inicia amb bateria plena. Els paràmetres del cas
fictici són fixos per mantenir la verificació manual; els flags de bateria,
potència, pas i temps fix s'apliquen al cas real. `--lambdas` s'aplica als dos.
Les sortides amb els mateixos noms se substitueixen; utilitza un altre directori
per conservar configuracions diferents.

Les solucions es desen com a JSON a `results/rcsp/synthetic/lambda_0.json`,
`lambda_10.json` i `results/rcsp/barcelona_madrid/known/lambda_0.json`,
`lambda_10.json` (o `simulated/`). Inclouen configuració, seqüència, arribades i
sortides, connexions, preus declarats/simulats, càrregues, temps, euros, J discret
i continu, bateria final, validació, estats explorats i temps de càlcul. El cas
real conserva hashes SHA-256 dels inputs i les hipòtesis. Codi de sortida 0:
solucions vàlides; 1: error de dades/configuració; 2: algun cas sense solució,
amb nodes assolits, opcions habilitades i arcs que excedeixen la bateria. No es
canvien restriccions automàticament.

### Validació manual abans del cas real

El cas fictici té origen O, destinació D i quatre estacions F, C, S i X.
Bateria i energia inicial de 10 kWh, reserva de 2 kWh, consum de 20 kWh/100 km,
pas d'1 kWh i temps fix de 5 minuts. O–D directe requereix 12 kWh, més dels
8 disponibles sobre reserva. Via F/C/S, cada arc té 30 km i consumeix 6 kWh,
amb 20 minuts fins a l'estació i 30 fins al destí.

| Estació | Potència | Preu €/kWh | Càrrega mínima | Temps total | Cost | J amb λ=10 |
|---|---:|---:|---:|---:|---:|---:|
| F, ràpida | 120 kW | 0,60 | 4 kWh | 57 min | 2,40 € | 81 |
| C, barata | 30 kW | 0,10 | 4 kWh | 63 min | 0,40 € | 67 |
| S, lenta i cara | 20 kW | 0,50 | 4 kWh | 67 min | 2,00 € | 87 |

X requereix 9 kWh al seu arc de sortida a D, inviables amb reserva encara que
es carregui al màxim. Hi ha arcs de retorn a O per comprovar cicles. Arribem a
F/C amb 4 kWh i necessitem sortir amb 8 per acabar amb 2; carregar més de 4 kWh
només empitjora J. Tornar a O afegeix energia, temps i visites sense una tarifa
més barata que la ja disponible, de manera que no millora aquestes solucions.
Per tant, λ=0 escull **O–F–D, 57 min** i λ=10 escull **O–C–D, J=67**. El
solucionador reprodueix exactament aquests valors i el script comprova les dues
solucions abans de continuar amb el cas real. En la prova, va explorar 38 i 33
estats, respectivament, en aproximadament 0,001 s per cas.

Els tests inclouen rutes inviables, reserva exacta, recàrrega parcial, límit DC
del vehicle, alternatives de connexió, preus desconeguts/simulats/gratuïts,
consums arrodonits, capacitat no múltiple del pas, reproducció contínua, costos
fixos, retorn a una estació i cicles de pes zero.

### Resultats RCSP Barcelona–Madrid, 02/12/2026

Graf existent de 20 nodes i 380 arcs, sense noves peticions OSRM; pas d'1 kWh,
energia inicial 70,839 kWh, reserva 6 kWh, vehicle limitat a 150 kW, CCS2 assumit,
5 minuts per visita i **només tarifes DC interpretables**. Tots els consums,
temps i costos següents corresponen a la reproducció contínua validada.

| Mètrica | Temps mínim, λ=0 | Temps/cost, λ=10 |
|---|---:|---:|
| Ruta | Barcelona → Cepsa La Almunia → Madrid | Barcelona → Repsol Casablanca Norte → Ciudad Arcóbriga [Acciona] → Madrid |
| IDs dels POI visitats | 469739 | 301137 → 146720 |
| Distància | 618,239 km | 618,020 km |
| Conducció | 414,918 min | 416,298 min |
| Recàrrega | 14,226 min | 41,827 min |
| Temps fix | 5 min | 10 min |
| Temps total | 434,144 min | 468,125 min |
| Energia comprada | 35,564 kWh | 34,855 kWh |
| Cost | 21,338 € | 13,133 € |
| J continu (min equivalents) | 434,144 | 599,451 |
| J discret conservador optimitzat | 434,718 | 611,598 |
| Bateria final | 6,866 kWh | 6,193 kWh |
| Estats explorats | 2.098 | 1.827 |
| Temps de càlcul observat | 0,247 s | 0,215 s |

| Configuració i parada | Arribada | Sortida | Compra | Potència efectiva | Preu | Temps de càrrega | Cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| λ=0, Cepsa La Almunia (connexió 788548) | 13,436 kWh | 49 kWh | 35,564 kWh | 150 kW | 0,60 €/kWh | 14,226 min | 21,338 € |
| λ=10, Repsol Casablanca Norte (562019) | 23,685 kWh | 29 kWh | 5,315 kWh | 50 kW | 0,47 €/kWh | 6,378 min | 2,498 € |
| λ=10, Ciudad Arcóbriga (204029) | 6,459 kWh | 36 kWh | 29,541 kWh | 50 kW | 0,36 €/kWh | 35,449 min | 10,635 € |

Cada parada afegeix 5 minuts fixos. L'opció equilibrada estalvia aproximadament
**8,21 €** i tarda **33,98 minuts més**. A λ=10, aquest estalvi equival a uns
82 minuts i compensa l'increment de temps. La capacitat i reserva no s'han
relaxat; les dues solucions passen la reproducció contínua i el balanç energètic.
Els temps de càlcul són mesures locals i poden variar. La diferència entre J
discret i reproduït és el marge conservador de l'energia i les compres, no una
garantia d'error màxim respecte a l'òptim continu.

## Proper desenvolupament

El primer model funciona amb potència constant, eficiència de càrrega del 100%,
tarifes estàtiques i consum constant. Els temps OSRM no acrediten trànsit actual;
no s'han modelat cues, horaris ni disponibilitat, i s'assumeix que l'usuari té
les membresies necessàries. Les dades energètiques i CCS2 del vehicle són un
escenari, i els preus OCM són declarats i poden estar desactualitzats.

La següent iteració hauria de validar bateria, connector i potència del vehicle,
tarifes i accés dels POI triats; estudiar la sensibilitat a un pas de bateria més
fi i a la càrrega inicial; i incorporar eficiència, corbes de recàrrega i consum
segons velocitat/relleu. També caldrà ampliar candidats i corredor per estudiar
la dependència del graf. No es garanteix optimalitat global fora dels POI triats,
ni s'han implementat A*, interfície gràfica o optimització multicriteri avançada.

## Auditoria i sensibilitat del primer RCSP, 02/12/2026

S'han reutilitzat el mateix graf local, vehicle, tarifes i les configuracions
guardades a `results/rcsp/barcelona_madrid/known/lambda_0.json` i `lambda_10.json`.
No s'ha modificat el solucionador, cap dataset ni els resultats inicials. El nou
`scripts/09_analyze_rcsp.py` fa 30 configuracions (10 lambdes × 3 passos), amb
tres repeticions per mesurar la mediana de temps, sense xarxa. Verifica
independentment energia, potència, costos, temps i hashes dels inputs, i que
les decisions inicials d'1 kWh es reprodueixen exactament.

```powershell
python -B scripts/09_analyze_rcsp.py --repeats 3
python -B -m unittest discover -s tests -v
```

Els 30 resultats complets són a `results/rcsp/sensitivity/step_1/`, `step_0.5/`
i `step_2/`; `summary.json` inclou totes les mètriques, canvis de ruta, mostres
de temps, comparació entre plans observats i hashes. Els temps següents són
medianes del solucionador amb reproducció, sense lectura/escriptura de fitxers
ni validació independent. Les 90 execucions van ser deterministes i viables.

### Paràmetres auditats

| Paràmetre | Valor actual i unitat | Procedència / naturalesa | On es configura |
|---|---|---|---|
| Vehicle | Tesla Model 3 Premium-I, BEV 2026 | Fila del catàleg canadenc existent; no especificació europea verificada | `e_cars.csv`, selecció del manifest OSRM; `07 --vehicle-*` |
| Autonomia homologada | 463 km | Catàleg, cicle combinat; no autonomia real garantida | `electric_range_km` al catàleg |
| Consum combinat | 15,3 kWh/100 km | Catàleg; només s'usa per estimar la bateria | `combined_consumption_kwh_100km` |
| Consum dels arcs | 16,1 kWh/100 km | Catàleg d'autopista; consum constant assumit | `highway_consumption_kwh_100km`, `07 --consumption`; `08` comprova el manifest |
| Capacitat útil | 70,839 kWh | Aproximació `463 × 15,3 / 100`; no mesura de bateria útil | Manifest del graf / `08 --capacity-kwh`; `Config.capacity_kwh` |
| Energia inicial | 70,839 kWh, 100% | Hipòtesi de bateria plena | `08 --initial-kwh`; per defecte capacitat |
| Reserva mínima | 6 kWh, 8,47% de capacitat | Hipòtesi; s'aplica després de cada arc | Manifest / `08 --reserve-kwh` |
| Objectiu final | Energia ≥6 kWh | Sense càrrega final fixada ni valor residual de l'energia | Restricció de reserva a `rcsp.py` |
| Potència DC del vehicle | 150 kW | Hipòtesi, no consta al catàleg | `08 --vehicle-max-dc-kw`, `Config` |
| Potència de connexió | 50–300 kW declarats; 50–150 kW efectius | OCM; `min(vehicle, connexió)`, sense sumar `quantity` | `nodes.json`, `rcsp_io.charging_options`, `rcsp.solve` |
| Connector | CCS2, ID OCM 33 | Compatibilitat del vehicle assumida; selecció OCM declarada | `08 --connector-id` / metadades inicials |
| Temps fix | 5 min/visita amb recàrrega | Hipòtesi; una vegada, no per increment | `08 --stop-minutes`, connector actiu a l'estat |
| Pas energètic | Inicial 1; assajos 1, 0,5 i 2 kWh | Aproximació numèrica conservadora | `08 --energy-step-kwh`; graella fixa de `09` |
| Pas de càrrega | Inicial 1; segueix el pas energètic als assajos | Consignes numèriques, no nova hipòtesi física | `08 --charge-step-kwh`; `09` varia explícitament els dos passos |
| λ | Inicial 0 i 10; assajos 0,1,2,3,4,5,7,10,15,20 min/€ | Preferència temps/cost | `08 --lambdas`; graella fixa de `09` |
| Tarifa coneguda | Import DC €/kWh interpretable o gratuïtat explícita | Declaració OCM, no preu actual verificat | `price_usable`, `price_applicable_dc`, `price_eur_per_kwh_dc`; mode `known` |
| Tarifa desconeguda | No es permet carregar en aquestes opcions | Regla conservadora; 3 connexions excloses a 2 POI, 16 POI habilitats | `08 --price-mode known` |
| Tarifa simulada | 0,60 €/kWh, **inactiva en aquests assajos** | Hipòtesi opcional; mai zero implícit | `--price-mode simulated --simulated-price-eur-kwh` |
| Model de càrrega | Potència constant, eficiència 100% | Hipòtesi; sense taper, cues ni pèrdues | Fórmules a `rcsp.py`, sense flag d'eficiència |
| Cost inicial / residual | 0 € imputats | Energia inicial disponible; només es paga la compra durant el viatge | Funció objectiu a `rcsp.py` |
| Accés i disponibilitat | Estat públic/operatiu declarat; membresies assumides disponibles | Filtre OCM, no consulta en temps real; sense restricció horària | CSV/JSON normalitzats i `rcsp_io.py` |
| Graf i candidats | 20 nodes, 380 arcs dirigits; 18 POI en corredor de 20 km, CCS2/DC ≥50 kW | Graf OSRM calculat i selecció geogràfica prèvia; no es recalcula | `results/osrm/barcelona_madrid/`, arguments de `07` |
| Distàncies i temps | km i min dels itineraris OSRM més ràpids | Xarxa viària calculada, no trànsit actual; sense geometria nova | `arcs.json`; `09` només llegeix |
| Desempat | J, temps, euros, nombre de parades | Regla algorísmica existent i determinista | Tuples de labels a `rcsp.solve` |

La coherència és aproximada: `70,839 / 15,3 × 100 = 463 km`, mentre que
`70,839 / 16,1 × 100 = 439,994 km` d'autopista sense reserva i
`(70,839 − 6) / 16,1 × 100 = 402,727 km` amb reserva. No es pot utilitzar alhora
463 km com a autonomia d'autopista i 16,1 com a consum sense canviar la capacitat.
El producte autonomia × consum pot incorporar pèrdues de càrrega; no acredita
bateria útil mesurada. Actualment el manifest i el catàleg són consistents;
l'adaptador valida el consum dels arcs, però no una especificació independent
de capacitat, connector o potència del vehicle.

### Les dues solucions inicials i la diferència entre els dos J

λ=0 tria **Cepsa La Almunia (469739)**, connexió 788548 de 300 kW declarats,
limitats a 150 kW pel vehicle, a 0,60 €/kWh. Arriba amb 13,436108 kWh i fixa
49 kWh de sortida: compra `49 − 13,436108 = 35,563892 kWh`, en 14,225557 min.
Arriba a Madrid amb 6,866348 kWh. La potència constant efectiva és la mateixa
que a GALP, no el doble; més avall s'explica per què la graella descarta GALP
com a única parada amb pas d'1 kWh.

λ=10 tria **Repsol Casablanca Norte (301137)**, connexió 562019, 50 kW i
0,47 €/kWh, i **Ciudad Arcóbriga (146720)**, connexió 204029, 50 kW i 0,36 €/kWh.
A Casablanca compra `29 − 23,685143 = 5,314857 kWh` (6,377829 min); a Arcóbriga,
`36 − 6,459436 = 29,540564 kWh` (35,448676 min). Compra el mínim segons les
consignes per arribar a la tarifa més barata i després cobrir el tram final.
Acaba amb 6,193184 kWh. Les dues solucions respecten reserva/capacitat i cobren
5 min per visita. L'avantatge de cada elecció és global dins del model discret,
no només la potència o el preu local de l'estació.

El planificador parteix de 70 kWh representats i arrodoneix cada consum a
l'alça; la reproducció parteix de 70,839 i conserva el marge físic real. A λ=0
planifica 37 kWh però en compra 35,563892; el gap de J és 0,574443 min.
A λ=10 planifica 7+30=37 kWh, però compra 5,314857+29,540564=34,855421 kWh:

```text
J_discret − J_reproduït
= (470,698333 − 468,124838) + 10 × (14,090000 − 13,132586)
= 2,573495 + 9,574143 = 12,147638 minuts equivalents
```

No s'ha canviat cap tarifa ni s'ha recarregat gratuïtament: el segon terme és
l'efecte de λ sobre la compra pessimista del model. El total correcte arrodonit
és **34,855 kWh**; s'ha corregit la taula anterior de 34,856, que sumava les dues
quantitats ja arrodonides a tres decimals. Els JSON originals no s'han alterat.

### Sensibilitat de λ amb pas d'1 kWh

Totes les rutes surten de Barcelona i acaben a Madrid. Abreviatures:
**A** = La Almunia (469739); **G** = GALP Monegros, dir. Zaragoza (297419);
**R** = Casablanca Norte (301137); **C** = Ciudad Arcóbriga (146720).
GALP té dues connexions de 150 kW i 0,60 €/kWh; se n'utilitza una, no se sumen.

| λ min/€ | Parades | N | Temps min | Cost € | Compra kWh | J reproduït | Estats | Mediana s |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | A | 1 | 434,144 | 21,338 | 35,564 | 434,144 | 2.098 | 0,2703 |
| 1 | A | 1 | 434,144 | 21,338 | 35,564 | 455,482 | 2.033 | 0,2475 |
| 2 | A | 1 | 434,144 | 21,338 | 35,564 | 476,821 | 1.995 | 0,2451 |
| 3 | A | 1 | 434,144 | 21,338 | 35,564 | 498,159 | 1.957 | 0,2374 |
| 4 | A | 1 | 434,144 | 21,338 | 35,564 | 519,497 | 1.936 | 0,2258 |
| 5 | G → C | 2 | 464,176 | 13,858 | 34,857 | 533,465 | 1.915 | 0,2230 |
| 7 | R → C | 2 | 468,125 | 13,133 | 34,855 | 560,053 | 1.879 | 0,2133 |
| 10 | R → C | 2 | 468,125 | 13,133 | 34,855 | 599,451 | 1.827 | 0,2055 |
| 15 | R → C | 2 | 468,125 | 13,133 | 34,855 | 665,114 | 1.760 | 0,1970 |
| 20 | R → C | 2 | 468,125 | 13,133 | 34,855 | 730,777 | 1.719 | 0,1900 |

Entre els valors mostrejats, canvia de ruta de 4 a 5 i de 5 a 7. Existeix una
solució intermèdia G→C: combina una compra petita i ràpida a GALP amb càrrega
més barata a Arcóbriga. Els intervals indicats no són llindars continus exactes:
no s'han assajat tots els λ intermedis. De 7 a 20 la ruta i les compres no
canvien; J creix perquè es valora més el mateix cost econòmic.

### Precisió: passos de 0,5, 1 i 2 kWh

S'han resolt tots els λ amb els tres passos. Els dos paràmetres numèrics,
`energy_step_kwh` i `charge_step_kwh`, varien conjuntament; la resta queda
fixada. Per tant, s'estudia la resolució completa d'energia i consignes, no
l'efecte aïllat de variar només un pas. La capacitat i reserva físiques continuen
sent 70,839 i 6 kWh: el màxim representable és 70,5, 70 i 70 kWh, respectivament.

| Pas kWh | λ | Parades | Temps min | Cost € | J reproduït | Gap J discret−reproduït | Estats | Mediana s |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 0,5 | 0 | G | 432,987 | 20,973 | 432,987 | 0,218 | 4.216 | 0,5457 |
| 1 | 0 | A | 434,144 | 21,338 | 434,144 | 0,574 | 2.098 | 0,2703 |
| 2 | 0 | A | 434,544 | 21,938 | 434,544 | 0,574 | 1.052 | 0,1183 |
| 0,5 | 5 | G → C | 464,576 | 13,738 | 533,265 | 2,147 | 3.853 | 0,4802 |
| 1 | 5 | G → C | 464,176 | 13,858 | 533,465 | 7,047 | 1.915 | 0,2230 |
| 2 | 5 | G → C | 463,376 | 14,098 | 533,865 | 10,047 | 961 | 0,1090 |
| 0,5 | 7 | G → C | 464,576 | 13,738 | 560,740 | 2,871 | 3.779 | 0,4742 |
| 1 | 7 | R → C | 468,125 | 13,133 | 560,053 | 9,275 | 1.879 | 0,2133 |
| 2 | 7 | R → C | 468,125 | 13,243 | 560,823 | 12,995 | 943 | 0,1055 |
| 0,5 | 10 | R → C | 468,125 | 13,133 | 599,451 | 6,248 | 3.678 | 0,4806 |
| 1 | 10 | R → C | 468,125 | 13,133 | 599,451 | 12,148 | 1.827 | 0,2055 |
| 2 | 10 | R → C | 468,125 | 13,243 | 600,551 | 16,948 | 918 | 0,1022 |

A 0,5 kWh, G és l'única parada per λ=0,1,2,3,4; G→C per λ=5,7; R→C per
λ=10,15,20. A 2 kWh els canvis de ruta coincideixen amb 1 kWh, però les compres
per estació són diferents. A 0,5 i 1 kWh, els plans continus de R→C a λ≥10 són
iguals: més precisió redueix el pessimisme de J discret, però no millora aquella
solució. Totes les mètriques de les 30 configuracions són a `summary.json`.

Dos efectes expliquen la sensibilitat:

* **Fals negatiu conservador a GALP–Madrid.** L'arc consumeix 64,079304 kWh,
  inferior als 64,839 disponibles físicament sobre reserva. Amb pas 1, s'exigeixen
  65 kWh i només se'n representen 64; amb pas 2, s'exigeixen 66 i també només
  se'n representen 64. Amb pas 0,5 se'n requereixen 64,5, disponibles en la
  graella. El pla validat arriba a GALP amb 35,544725, compra 34,955275 fins a
  70,5 i arriba a Madrid amb 6,420696 kWh. És 1,156780 min més ràpid i 0,365170 €
  més barat que la solució inicial d'1 kWh; per tant aquesta no és òptima contínua
  ni tan sols entre els plans viables observats en el mateix graf.
* **Canviar la resolució no garanteix reduir J reproduït.** A λ=7, el pas 0,5
  tria G→C amb J=560,740, mentre que el pas 1 troba R→C amb J=560,053: el segon
  és millor en 0,687525 min equivalents. Tanmateix, el J discret baixa de
  569,328 a 563,612. No és un error de Dijkstra: els marges de sobreestimació
  varien per ruta i tarifa, i s'optimitza una funció substitutiva conservadora.

El pas 2 és aproximadament el doble de ràpid i explora la meitat d'estats que
el pas 1; el pas 0,5 aproximadament duplica estats i temps. Amb λ=10, el pas 2
compra 1 kWh més a Casablanca i 1 menys a Arcóbriga: la mateixa energia total
costa 0,11 € més i no canvia el temps, ja que tots dos carreguen a 50 kW.
Amb λ=5, una graella més gruixuda compra més a GALP, que és més car però ràpid:
per això pot reduir minuts i incrementar euros alhora.

### Problemes detectats i següent iteració

No s'han detectat vulneracions de reserva/capacitat, errors de preu ni temps fix
duplicat en aquests experiments. Sí que hi ha: capacitat i càrrega del vehicle
no verificades; consum constant i eficiència ideal; preus/accés estàtics; falsos
negatius per discretització; i diferència entre l'objectiu optimitzat i el
reproduït. La bateria final tampoc és igual entre plans i no té valor residual,
cosa que cal tenir present en comparar euros. El gap discret−reproduït no és
una cota de distància a l'òptim continu.

Recomanacions, sense haver-les implementat: (1) validar bateria útil, DC màxima,
connector, membresies i tarifes dels POI utilitzats; (2) conservar 0,5 kWh com a
referència de sensibilitat, sense declarar-lo convergit; (3) comparar els plans
ja viables amb el mateix J reproduït i λ, com fa l'auditoria, sense anomenar-ho
òptim global; (4) en una revisió futura del model, alinear l'objectiu optimitzat
amb el consum/càrrega contínua i estudiar l'efecte de la bateria final; (5) després
incorporar eficiència i corba de càrrega, i ampliar la validació a altres rutes.
