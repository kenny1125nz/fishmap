# Fishmap Architecture

This document describes the intended component structure and boundaries for the
Fishmap simulator. It is a working design note for a hobby project, not a formal
specification. `idea.md` remains the source for the domain concept and modelling
chain.

## Purpose

Fishmap is a forecast-driven predictive simulator for fishing conditions. It
produces a **likelihood of fish presence** for a species, area, and time window,
with confidence and no-data masks.

- Current simulation (`hydro`) is an independent component. Its outputs are
  inputs to physical feature derivation and then to the fish model.
- Forecast runs use official weather and tide sources through provider adapters.
  Replay runs use archived inputs for backtesting. Synthetic runs exist only for
  tests, demos, and UI work.
- The first viewer is a minimal 2D inspection UI. Solver and renderer stay
  decoupled, and the data contract keeps vertical layers and structure geometry
  so a 3D viewer can be added later without changing the compute components.

## Component relations

```text
external sources: official tide/weather · bathymetry · structures · logs/observations
                              │
                              ▼
                        ┌───────────┐
                        │ providers │   the only place that touches external networks
                        └─────┬─────┘
                              ▼
                        ┌───────────┐
                        │  ingest   │──▶ normalized artifacts (COG / Zarr / Parquet)
                        └───────────┘
                              │
              ┌───────────────┼────────────────┐
              ▼               ▼                ▼
       ┌────────────┐  ┌─────────────┐   ┌──────────────┐
       │   hydro    │  │ environment │   │ observations │
       │ macro→micro│  │   forcing   │   │   (logs)     │
       └─────┬──────┘  └──────┬──────┘   └──────┬───────┘
             └────────┬───────┘                 │
                      ▼                         │
               ┌────────────┐                   │
               │  features  │                   │
               └─────┬──────┘                   │
                     ▼                          │
               ┌────────────┐                   │
               │    fish    │──▶ presence field │
               └─────┬──────┘                   │
                     │                          ▼
                     │                  ┌──────────────┐
                     └─────────────────▶│  evaluation  │
                                        │   (offline)  │
                                        └──────────────┘

  pipeline/run ──▶ query/api ──▶ web viewer (2D now, 3D later)
                        ▲
       safety/access ───┘   hard constraint, applied before showing a recommendation
```

### Responsibilities

| Component | Responsibility | Reads | Produces |
|---|---|---|---|
| `contracts` | Shared grid, field, run, scenario, and prediction types; units and metadata | Nothing internal | Types and metadata conventions |
| `providers` | Adapters for official weather, tide, bathymetry, structures, and observations | External APIs/files | Raw snapshots with source metadata |
| `ingest` | Normalize, validate, and cache into standard artifacts | Provider output | Static grids, forcing datasets, observation tables |
| `hydro` | Simulate currents. `macro` and optional `micro` patches | Static data, forcing, scenario | Current/water-level fields and uncertainty |
| `features` | Derive fish-relevant physical/environmental quantities: speed, shear, vorticity, bottom stress, depth, light at depth, temperature, season | Hydro fields, forcing, static data | Feature bundle |
| `fish` | Presence likelihood for a species/time/area | Feature bundle, species config | Presence field, confidence, no-data mask |
| `evaluation` | Backtests, calibration, and ranking metrics | Predictions, observations | Evaluation reports |
| `pipeline` | Build and publish a run: hydro → features → fish | Compute components | Immutable run artifacts and manifest |
| `query/api` | Serve slices, profiles, point queries, and run metadata | Run artifacts | API responses |
| `constraints` (planned) | Safety, access, and legal gates | Official forecasts, access rules | Hard no-go/access masks |
| `web` | Minimal 2D map, time/species controls, point profile; future 3D | API | User feedback |

### Dependency rules

1. **`hydro` is standalone.** It runs from a scenario and static data without
   importing `fish`, `api`, or `web`.
2. **`fish` does not import `hydro` internals.** It consumes a feature bundle and
   species configuration, so it can be tested against synthetic fields and the
   hydrodynamics can be replaced without touching fish logic.
3. **Macro and micro are one-way.** `micro` reads `macro` fields and local
   geometry, then publishes a refinement using the same field contract. `macro`
   does not read `micro` back in v0. Fish and viewers see one resolved field and
   do not need to know whether a patch exists. A micro patch declares its
   vertical support; a 2D LBM patch must not claim full 3D flow.
4. **`features` is the bridge.** Fish code must not re-implement physics. Feature
   derivation depends only on contracts, hydro outputs, forcing, and static data.
5. **Scenario mode travels with every run.** `forecast`, `replay`, and `synthetic`
   are part of the contract, never an implicit flag. Every artifact records
   `mode`, `run_time`, `valid_time`, and source versions.
6. **Offline compute is separate from online serving.** Forecast cycles publish
   immutable runs. The API and viewer read those runs; the viewer never executes
   physics inside a request.
7. **`evaluation` is a sidecar.** Production components do not import it. It
   evaluates the same contracts and pipeline that produce forecasts.
8. **Safety/access is separate from fish suitability.** For Makara especially, a
   safety gate is applied after presence scoring and before showing a
   recommendation. A fish score never overrides a no-go condition.
9. **3D readiness belongs in contracts and the query API.** Vertical layers and
   `point` / `profile` / `slice` operations exist from the start. A future 3D
   viewer reuses them.

## Target repository layout

```text
fishmap/
├── idea.md
├── README.md
├── pyproject.toml
├── configs/
│   └── sites/
├── docs/
│   └── architecture.md
├── src/fishmap/
│   ├── contracts/        # grid, fields, structures, scenarios, runs, predictions
│   ├── providers/        # external adapters (planned)
│   ├── ingest/           # normalize + cache provider data (planned)
│   ├── hydro/
│   │   ├── macro/        # macro solver (planned)
│   │   ├── micro/        # local patches (planned)
│   │   └── synthetic.py  # demo field for Step 0
│   ├── features/
│   ├── fish/
│   ├── evaluation/       # planned
│   ├── constraints/      # safety/access gates (planned; required for Makara)
│   ├── pipeline/
│   ├── publish/          # static export for Pages hosting
│   ├── query/
│   └── api/
├── web/                  # minimal 2D viewer; future 3D lives here
├── data/                 # gitignored artifacts; see data/README.md
├── tests/                # small smoke checks only
└── scripts/
```

Components are added when their boundary is exercised. Do not create empty
placeholder packages far ahead of the first working slice.

## Step 0 vertical slice

The current implementation is a synthetic demo that exercises the contracts and
the component path without real data or a hydrodynamic solver:

```text
configs/sites/wellington-harbour-demo.yaml
        │
        ▼
 hydro/ (tide model)  ──▶ features/derive.py ──▶ fish/demo.py
   (barotropic u,v)       (speed, vorticity)     (presence + confidence/mask)
        │
        ▼
 pipeline/demo.py ──▶ query/service.py ──▶ api/app.py ──▶ web/ (Leaflet viewer)
```

Currents come from a 2D depth-averaged barotropic tide model (`hydro/barotropic.py`
+ `hydro/tides.py`), forced by official LINZ Wellington tide predictions on the
interpolated depth grid; the synthetic field remains as a fallback. Fish
presence/foraging rules are still synthetic demo data. The viewer also uses
real map context and static layers: LINZ Aerial basemap, a water mask from LINZ
Topographic vector coastline / Chart NZ 4633, and an interpolated depth grid
from GWRC/LINZ bathymetry. Not for navigation, forecasts, or fishing advice.

## Data contracts (v0)

- **Horizontal CRS:** NZTM2000 (`EPSG:2193`); display layers may convert to
  WGS84.
- **Vertical datum:** water depth/tide use Chart Datum; land elevation uses
  NZVD2016. Every dataset must declare its datum; do not mix undeclared datums.
- **Field storage (target):** Zarr with dimensions `(time, sigma, y, x)`.
  `sigma` is terrain-following; a layer's position is determined by
  `bed_elevation` and free surface `zeta`. The Step 0 demo carries the same
  sigma concept in memory.
- **Variable metadata:** unit, label, value range, and uncertainty/confidence
  where available.
- **Run metadata:** `mode` (`forecast` / `replay` / `synthetic`), `run_time`,
  `valid_time`, source, and version.
- **Structure attachments:** Parquet/GeoParquet records with type, footprint or
  geometry, bottom/top elevation, roughness/material, source, confidence, and a
  stable `id`.
- **Sampling API:** `slice(t, sigma)`, `profile(t, x, y)`, `point(t, x, y)`.
  Renderers only read these outputs and structure attachments.

## Testing and verification

Fishmap is a hobby project without a formal specification. Do not build a broad
unit-test suite or chase coverage. Tests are diagnostics: add one only when it
protects against an error that would likely cost a future coding agent time.

Rules of thumb:

- **Prefer smoke checks over exhaustive unit tests.** A small end-to-end check
  of a contract or API shape catches schema drift and integration breaks.
- **Test things that are expensive to rediscover:** coordinate/index mapping,
  no-data masking, scenario metadata propagation, slice/profile shapes, API
  wiring, and data-format compatibility.
- **Do not test** trivial getters, plotting/colors, synthetic field formulas, or
  every validation branch. Do not add coverage targets.
- If a test does not protect a known failure mode, skip it.

The Step 0 smoke tests cover only:

1. the synthetic run's slice/point contract and masking behaviour;
2. the HTTP API wiring for run metadata, slice, and point queries.

## Near-term roadmap

0. **Step 0 (current):** repo skeleton, contracts, synthetic vertical slice,
   minimal 2D viewer.
1. **Step 1:** provider adapters and a real baseline for Wellington Harbour:
   public bathymetry, official tide/weather, a simple current baseline, fish
   presence baseline, and replay evaluation.
2. **Step 2:** add local flow patches around representative structures and
   compare ranking gain against the baseline.
3. **Step 3:** point profile linkage, real/feedback-driven observation loop, and
   removal of features that add no measurable value. Makara gets its safety gate
   before any recommendation is shown.
