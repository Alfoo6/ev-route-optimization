# EV Route Optimization

Projecte d'**Enginyeria de Dades i Optimització** centrat en la planificació òptima de rutes per a vehicles elèctrics.

## Links dades
http://energia.serviciosmin.gob.es/Ripree/ExportarInstalaciones/Export#

## Objectiu

Desenvolupar un model d'optimització de rutes entre un origen i una destinació, considerant l'autonomia del vehicle i les possibles parades de recàrrega.

El problema es planteja com una variant del **Resource Constrained Shortest Path (RCSP)**, amb l'objectiu de minimitzar el temps total del viatge i el cost econòmic de les recàrregues.

El model considerarà:

- Distància i temps de conducció.
- Capacitat, autonomia i consum del vehicle.
- Ubicació i potència de les estacions de recàrrega.
- Temps, quantitat d'energia i cost de cada recàrrega.
- Desviaments necessaris per arribar als carregadors.

L'àmbit principal serà **Espanya peninsular**, utilitzant Catalunya com a primera zona de proves.

## Dades

### Infraestructura de recàrrega

**Font:** Ministerio para la Transición Ecológica y el Reto Demográfico (MITECO).

Dataset oficial de punts de recàrrega de vehicles elèctrics a Espanya, descarregat en format CSV.

**Resultats de la inspecció inicial:**

| Característica | Resultat |
|---|---:|
| Registres totals (connectors) | 43.262 |
| Instal·lacions úniques | 12.150 |
| Punts de recàrrega únics | 36.052 |
| Columnes | 29 |
| Connectors CCS Combo 2 | 10.520 |
| Connectors DC | 14.678 |
| Instal·lacions a Catalunya | 2.408 |

**Variables principals:**

- `LATITUD`, `LONGITUD`: coordenades geogràfiques.
- `POTENCIA MAXIMA`: potència màxima del connector (kW).
- `TIPO CONECTOR`: tipus de connector.
- `TIPO DE CARGA`: càrrega AC o DC.
- `COD.INSTALACION`: identificador de la instal·lació.
- `ID. PUNTO DE RECARGA`: identificador del punt de recàrrega.
- `ACCESIBILIDAD`: informació d'accés.
- `FECHA DE ULTIMA MODIFICACION`: última modificació registrada.

### Qualitat i limitacions

La inspecció inicial ha confirmat:

- Els 43.262 registres es poden llegir sense perdre files.
- Les coordenades i potències es poden convertir a valors numèrics.
- No s'han detectat coordenades fora dels rangs geogràfics aproximats establerts.
- El 90,05% dels connectors no tenen informació d'accessibilitat disponible.
- No disposem de tarifes de recàrrega ni de dades fiables sobre la disponibilitat en temps real.

Les dades són registres d'infraestructura i no garanteixen que tots els carregadors estiguin operatius.

### Altres fonts previstes

- **Open Charge Map:** API JSON amb punts de recàrrega d'Espanya (`maxresults=5000`).
  Cal una clau gratuïta: inicia sessió i registra una aplicació a
  [Open Charge Map](https://openchargemap.org/profile). Copia `.env.example` a
  `.env` i posa-hi la clau:

  ```powershell
  if (-not (Test-Path .env)) { Copy-Item .env.example .env }
  # Edita .env i substitueix el valor buit per la teva clau
  python scripts/04_download_openchargemap.py
  ```

  La petició envia la clau com a capçalera `X-API-Key`. `.env` està exclòs de Git;
  la clau definida a l'entorn té prioritat. La resposta es desa a `data/raw/openchargemap_es.json`.
  El fitxer queda exclòs del control de versions perquè `data/raw/` ja és a `.gitignore`.
- **OpenStreetMap / OSRM:** distàncies i temps estimats per carretera.
- **Natural Resources Canada:** consum i autonomia dels vehicles elèctrics.
- **Tarifes de recàrrega:** dades verificades o escenaris simulats.

## Metodologia

El projecte es divideix en les fases següents:

1. Exploració i validació de les dades.
2. Selecció i preparació dels carregadors candidats.
3. Definició del model matemàtic RCSP.
4. Obtenció de distàncies i temps mitjançant OSRM.
5. Implementació del model en Python.
6. Experimentació i comparació de resultats.

## Estructura del projecte

```text
ev-route-optimization/
├── data/
│   ├── raw/
│   │   └── chargers_spain.csv      # Dataset original de carregadors
│   └── processed/
│       └── chargers_candidates.csv # Connectors candidats per al model
├── results/                       # Resultats de les anàlisis i experiments
├── scripts/
│   ├── 01_inspect_data.py         # Inspecció inicial del CSV
│   ├── 02_analyze_chargers.py     # Anàlisi de carregadors i anomalies
│   ├── 03_prepare_chargers.py     # Selecció i exportació de candidats
│   ├── 04_download_openchargemap.py # Descàrrega dels punts d'Open Charge Map
│   └── charger_data.py            # Lectura i conversions compartides
├── src/                           # Codi del model d'optimització (pendent)
├── tests/
│   ├── test_analyze_chargers.py   # Proves de conversió i validació
│   ├── test_prepare_chargers.py   # Proves de filtres i recomptes
│   └── test_download_openchargemap.py # Proves de la descàrrega JSON
├── .gitignore
├── README.md
└── requirements.txt               # Dependències de Python
```

Les carpetes `data/raw/`, `data/processed/` i `results/` estan excloses del control de versions. Les carpetes `src/` i `results/` estan buides actualment. L'entorn virtual local (`.venv/`) i les memòries cau de Python s'ometen de l'estructura i també estan exclosos del control de versions.

## Preparació de candidats

```bash
python scripts/03_prepare_chargers.py
python -m unittest discover -s tests -v
```

El script valida coordenades i potències, selecciona territoris peninsulars i comprova que les coordenades siguin compatibles amb una caixa peninsular aproximada, excloent la caixa de Balears. Els territoris desconeguts o incomplets i totes les exclusions es comptabilitzen al terminal; no s'utilitza una frontera GIS.

El resultat inclou connectors **DC + CCS2 de 50 kW o més**, amb accessibilitat diferent de `NO`. `NODISPONIBLE`, els valors absents i altres valors d'accessibilitat desconeguts es conserven i es marquen amb `accessibilitat_desconeguda=True`. Aquesta marca no acredita que una estació sigui pública. El llindar de 150 kW només es mostra com a subconjunt informatiu.

El CSV `data/processed/chargers_candidates.csv` es desa en UTF-8 amb separador de comes. Conserva els identificadors i les metadades originals, afegeix `latitud_num`, `longitud_num`, `potencia_kw` i `data_modificacio`, i manté una fila per registre candidat. En rellegir-lo, cal tractar els identificadors com a text per conservar possibles zeros inicials. No s'aplica cap filtre per antiguitat, no s'agreguen ni dedupliquen files i no es modifica el CSV original.

## Estat actual

**Fase de preparació de dades.**

S'ha completat la inspecció inicial del dataset espanyol, l'anàlisi dels carregadors i la preparació dels candidats peninsulars, amb tests unitaris de conversió, filtres i recomptes.

El següent pas és definir el model RCSP i preparar les distàncies i els temps de conducció. OSRM i l'algorisme RCSP encara no estan implementats.
