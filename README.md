# EV Route Optimization

Projecte universitari per planificar rutes de vehicles elèctrics a l'Espanya
peninsular: decideix el recorregut, on parar i quanta energia recarregar,
respectant la capacitat i la reserva de bateria. Compara dos mètodes: **RCSP i MILP**.

## Instal·lació

Cal Python amb **Tkinter** per a la demo (l'entorn del projecte usa Python 3.13).
Executa les ordres des de l'arrel del repositori. En Windows / PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Si PowerShell bloqueja l'activació, pots substituir `python` per
`.\.venv\Scripts\python.exe` a les ordres següents i instal·lar les dependències
amb aquest mateix intèrpret.

## Demo interactiva

```powershell
python -B scripts/13_interactive_route.py
```

1. Tria origen i destinació (per exemple, Barcelona–Madrid) i vehicle.
2. Ajusta la capacitat, la potència DC màxima, la reserva i els percentatges de
   bateria de sortida i d'arribada mínima.
3. Ajusta **λ** i prem **Calcular RCSP i MILP**.

Mostra primer l'RCSP i després el MILP, amb mapa, perfil de bateria, itinerari,
temps, cost i comparativa. Les ciutats disponibles es carreguen de
`data/processed/cities.csv`; també permet afegir vehicles manuals, desats a
`data/processed/custom_e_cars.csv`.

**Les dades ja són al repositori; no cal cap clau API.** Cal Internet per obtenir
rutes OSRM i límits GISCO quan falten a la memòria cau. Cada execució es desa a
`results/interactive/`; els mapes i perfils, a `results/maps/interactive/`.

## Funcionament i model

```text
Carregadors OCM + catàleg de vehicles
  → ruta base OSRM → carregadors dins del corredor → graf de distàncies i temps
  → consum energètic per tram → RCSP / MILP → ruta, recàrregues, JSON i mapes
```

Per defecte se seleccionen fins a **18 estacions** dins d'un corredor de **20 km**
a cada costat de la ruta base. Han de ser peninsulars, públiques, operatives,
amb CCS2, DC i potència ≥50 kW. El consum es calcula com
`distància × consum del vehicle / 100`.

Tots dos mètodes minimitzen:

```text
J = temps de conducció + temps de recàrrega + temps fix de parades + λ × cost (€)
```

Els temps són en minuts i **λ s'expressa en min/€**: `λ = 0` prioritza el temps;
un valor més alt dona més pes a l'estalvi econòmic.

| Mètode | Funcionament |
|---|---|
| **RCSP** | Dijkstra sobre estats de node i bateria discretitzada (pas d'1 kWh per defecte). Els arrodoniments són conservadors; pot perdre solucions factibles en continu. |
| **MILP** | Programació lineal entera mixta amb `scipy.optimize.milp` / HiGHS. Decideix arcs i parades amb variables binàries, i energia amb variables contínues; usa balanç energètic, big-M i MTZ per evitar subcicles. |

El MILP resol el model continu sobre **el graf seleccionat**; el corredor i la
selecció de candidats són heurístics i no garanteixen l'òptim de tota la xarxa.
Les solucions es reprodueixen amb consums sense arrodonir per validar la bateria.
La formulació detallada és a [Model matemàtic.pdf](Model%20matem%C3%A0tic.pdf).

## Execució per terminal

Exemple complet Barcelona–Madrid, amb el Tesla Model 3 Premium-I 2026 per defecte:

```powershell
# 1. Construir el graf (consulta OSRM si les respostes no són a la cau)
python -B scripts/07_build_route_graph.py

# 2. Resoldre el mateix graf amb els dos mètodes (sense xarxa)
python -B scripts/08_optimize_rcsp.py --case real --lambdas 0 10
python -B scripts/10_solve_milp.py --case real --lambdas 0 10

# 3. Generar el mapa d'una solució MILP
python -B scripts/11_plot_best_route.py --result results/milp/barcelona_madrid/known/lambda_0.json
```

Sortides: graf a `results/osrm/barcelona_madrid/`, solucions a
`results/{rcsp,milp}/barcelona_madrid/known/` i mapa a `results/maps/best_route.png`
(amb nom numerat si ja existeix).

Opcions útils (consulta `--help` de cada script):

- **Ruta:** `--origin LON LAT`, `--destination LON LAT`, `--corridor-km` i
  `--max-candidates` al constructor del graf. `--graph-dir` selecciona el graf
  dels solucionadors i del mapa.
- **Bateria:** `--capacity-kwh`, `--initial-kwh`, `--reserve-kwh` i
  `--vehicle-max-dc-kw` als solucionadors. RCSP: `--energy-step-kwh 0.5` per afinar.
- **Preus:** `--price-mode known` (per defecte) exclou tarifes desconegudes.
  `--price-mode simulated --simulated-price-eur-kwh 0.60` les substitueix per 0,60 €/kWh.
- **Sense xarxa:** `--case synthetic` als solucionadors funciona sense graf previ.
  `--offline` al graf i als mapes requereix totes les dades a la cau.

Extres: `python -B scripts/09_analyze_rcsp.py` analitza λ i el pas d'energia després
de generar els RCSP anteriors; el MILP compara amb `sensitivity/step_1/` si existeix.
`python -B scripts/12_plot_corridor.py` dibuixa el corredor i els candidats.

## Dades i estructura

| Ruta | Contingut |
|---|---|
| `src/ev_route/` | Client OSRM, selecció de candidats, graf, vehicles i solucionadors. |
| `scripts/` | Dades, experiments i demo; `01`–`03` són del pipeline històric MITECO. |
| `data/processed/chargers.csv` | Dades normalitzades d'Open Charge Map; una fila per entrada de connexió d'un POI. |
| `data/processed/e_cars.csv` | Catàleg BEV/PHEV; l'optimització usa BEV. |
| `results/` | Grafs, memòria cau, solucions JSON i mapes generats; ignorats per Git. |
| `tests/` | Proves amb dades sintètiques, fitxers temporals i serveis simulats. |

**Actualització opcional:** `python -B scripts/04_download_openchargemap.py`
requereix `OPENCHARGEMAP_API_KEY` a l'entorn o a `.env` (vegeu `.env.example`).
Desa els originals a `data/raw/openchargemap_es/`; si ja existeixen, indica un
directori nou amb `--output-dir`. Després:

```powershell
python -B scripts/05_inspect_openchargemap.py --no-miteco
python -B scripts/06_prepare_openchargemap.py --overwrite
python -B scripts/07_prepare_and_download_e-cars.py --overwrite
```

`05` i `06` accepten `--data-dir` per llegir una altra descàrrega OCM.
L'script de vehicles reutilitza els originals existents.

## Hipòtesis i fonts

El model assumeix consum i potència de càrrega constants, eficiència del 100% i
5 minuts fixos per parada. La potència efectiva és el mínim entre vehicle i
carregador. La bateria del catàleg s'aproxima amb `autonomia × consum combinat / 100`
si no s'indica explícitament; el límit DC del vehicle és de 150 kW per defecte.
El cost només inclou l'energia comprada durant el viatge. Preus, accés i estat
són dades declarades; no hi ha trànsit, cues ni disponibilitat en temps real.

Carregadors: adaptació tabular d'[Open Charge Map](https://openchargemap.org/),
instantània del 30/11/2026. Atribució: Open Charge Map Contributors
([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); Chargia Mobility SL,
PowerGo i Gaia Green Tech SLU (CC0 segons les metadades de la descàrrega).
Es conserven la procedència i els proveïdors al CSV; mantén els crèdits i la
indicació de l'adaptació en redistribuir-lo ([condicions d'OCM](https://openchargemap.org/about/terms)).
Vehicles: Transport Canada (`source_url` al CSV). Rutes: OSRM / OpenStreetMap
contributors (ODbL). Límits administratius: GISCO, NUTS-2 2024.

## Tests

```powershell
python -B -m unittest discover -s tests -v
```
