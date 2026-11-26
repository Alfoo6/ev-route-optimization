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
│   └── raw/
│       └── chargers_spain.csv      # Dataset original de carregadors
├── results/                       # Resultats de les anàlisis i experiments
├── scripts/
│   ├── 01_inspect_data.py         # Inspecció inicial del CSV
│   ├── 02_analyze_chargers.py     # Anàlisi de carregadors i anomalies
│   └── charger_data.py            # Lectura compartida del dataset
├── src/                           # Codi del model d'optimització (pendent)
├── tests/
│   └── test_analyze_chargers.py   # Proves de conversió i validació
├── .gitignore
├── README.md
└── requirements.txt               # Dependències de Python
```

Les carpetes `data/raw/` i `results/` estan excloses del control de versions. Les carpetes `src/` i `results/` estan buides actualment. L'entorn virtual local (`.venv/`) i les memòries cau de Python s'ometen de l'estructura i també estan exclosos del control de versions.

## Estat actual

**Fase d'exploració de dades.**

S'ha completat la inspecció inicial del dataset espanyol, l'anàlisi de les característiques dels carregadors i la validació de la lectura amb tests unitaris.

El següent pas és seleccionar els carregadors adequats per a trajectes de llarga distància i preparar les dades que utilitzarà el model d'optimització.
