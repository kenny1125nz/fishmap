# New Zealand macro → Cook Strait → coast → 10 m hierarchy

The right way to model Makara/Wellington is top-down. Local coastal runs must
not be driven as isolated boxes with a port tide proxy; they need a
surrounding-ocean background first.

## Level 0 — New Zealand surrounding-seas macro grid

- Script: `scripts/fetch_nz_macro.py`
- Config: `configs/sources/nz-macro-forecast.yaml`
- Output: `data/processed/macro/nz-macro-001.{npz,json}`
- Grid: 1° latitude/longitude (`16 × 17 = 272` points, ~85–110 km cells),
  lat `-48..-33`, lon `164..180`.
- Time: 6-hourly for 7 days (28 frames), `Pacific/Auckland`.
- Variables: ocean current speed/direction and u/v components (m/s), sea level
  (m MSL), sea surface temperature, wave height/period/direction.
- Source: public Open-Meteo Marine API (global ocean/wave model sampled on the
  coarse grid; attribution Open-Meteo.com CC BY 4.0).
- This is deliberately coarse and low-frequency: it provides the broad ocean
  current/sea-level/wave context around New Zealand, not local reef detail.
- Viewer run: `nz-macro-001` (site grid 24 × 36 cells at 50 km, 28 six-hourly
  frames), used automatically at low zoom (the viewer has no area-selector
  button). Map minimum zoom is 4 (LINZ aerial tiles load down to z4) so the
  whole New Zealand macro region fits on screen; the macro run fits at zoom 5
  on desktop. Site mask/depth are built by `scripts/build_nz_macro_site.py`
  (GEBCO via OpenTopoData) and the viewer run by `scripts/build_nz_macro_run.py`.
- Tide curve: only local-scale runs (Wellington Harbour and Makara Beach)
  draw the single-site tide-height wave. At NZ macro and Wellington Coast
  regional scale the timeline uses a neutral track/marker because one tide
  curve is not representative across a large region.
- Unified zoom/pan simulation: **every zoom level from 4 to 17.5** resolves an
  on-demand 2D simulation grid centred on the current view (96 × 96 cells;
  the viewport is partitioned into this grid and simulated/cached per frame).
  The NZ macro layer is only the parent dataset for the coarsest levels, not a
  bypass layer. At zoom 14+ every coast uses the same on-demand local 100 m
  grid (LINZ topo/hires coastline mask, local tide curve, cached frames); the
  configured Makara/Harbour/Coast fixed runs are **not** auto-selected as the
  default display there. At maximum zoom (>=17.5) inside a configured fixed
  local site the viewer switches to its finest fixed run so the original full
  10 m 3D detail path (rock detection, dense shoreline bed, illustration)
  remains available; outside configured sites the dynamic local grid
  continues. 3D detail is never auto-run; the user selects a box with 🔍 from
  zoom 10+. From zoom 10–17.5 and on dynamic runs the detail uses **elastic
  slicing**: the selected box (≤5 km) is discretised to at most 10 × 10 local
  3D cells with adaptive cell size so compute/response time stays bounded,
  driven by the active 2D parent grid and its high-resolution coastline mask.
- Coastline-adaptive models: each grid is classified from its water fraction
  and open-boundary fraction into `open_ocean` (mostly water with wide open
  boundaries), `sheltered_harbour` (enclosed bay/harbour) or `open_coast`.
  `open_coast` uses the full parent-flow coastline projection with headland
  acceleration cap and shallow taper; `open_ocean` uses a shelf projection with
  a lower acceleration cap; `sheltered_harbour` damps open-ocean parent flow
  with distance-from-entrance sheltering, adds tide-driven filling/emptying
  from the local sea-level rate along the distance-from-open-water gradient,
  and uses a higher effective depth floor / gentler taper. The active model
  label is returned with each slice and shown in the viewer status line.

## On-demand nested 2D grids (zoom 7+)

To downscale from the macro layer as the user zooms, the API now builds
dynamic 2D grids (96 × 96 cells) centred on the current view and caches each
frame on disk:

| Level | Cell size | Grid cells | Viewer zoom |
|---|---:|---:|---:|
| 8 | 20 km | 60×90 (NZ domain) | 4–5 |
| 9 | 15 km | 80×120 (NZ domain) | 5–6 |
| 10 | 10 km | 120×180 (NZ domain) | 6–7 |
| 0 | 12.5 km | 96×96 | 7–8 |
| 1 | 7 km | 96×96 | 8–9 |
| 2 | 4 km | 96×96 | 9–10 |
| 3 | 2 km | 96×96 | 10–11 |
| 4 | 1 km | 96×96 | 11–12 |
| 5 | 500 m | 96×96 | 12–13 |
| 6 | 250 m | 96×96 | 13–14 |
| 7 | 100 m | 96×96 | 14–15 |
| 11 | 50 m | 96×96 | 15–16 |
| 12 | 25 m | 96×96 | 16–17 |
| 13 | 10 m | 96×96 | 17+ (outside fixed 3D detail runs) |

- Coarse overview grids cover the NZ macro domain directly (60×90 / 80×120 /
  120×180 cells at 20/15/10 km); finer grids are 96 × 96 cells snapped to their
  cell-size lattice, centred on the map view and clamped inside the NZ macro
  domain so NZTM/longitude bounds stay valid. Small pans within the inner half
  of the active grid keep the same cached grid; crossing a zoom level or
  panning near an edge resolves a new one.
- Forcing is one-way from the parent: a grid with no covering fixed local run
  samples the NZ macro snapshot at the target time; when a fixed local run
  covers at least 40% of the grid (e.g. the 500 m/250 m layers around Makara
  over `wellington-coast-001`), that fixed run is used as parent instead.
- Local-scale dynamic grids (dx ≤ 250 m, zoom 13+) get a local tide-height
  curve by sampling the macro sea-level series at the grid centre (plus
  Wellington datum), and use the same on-demand caching/mask mechanism as the
  Makara pilot across all coastlines.
- **Simulation-domain buffer:** every non-overview grid is solved on an
  expanded domain with up to 24 extra cells on each side (clamped inside the
  NZ macro domain), then cropped to the 96 × 96 display grid. Nearby headlands,
  channels and open-water boundaries outside the viewport therefore influence
  the projection before display; boundary-condition artefacts occur outside the
  visible area instead of at the image edge. `slice` reports `sim_buffer_cells`.
- **Depth continuity:** child depth starts from the parent field and feathers
  in the finest static local bathymetry over 6 cells near its coverage edge,
  then smooths over the wet mask (σ = 2 cells). This removes artificial
  20 m-vs-100 m depth steps that previously produced false high-speed bands
  at parent-grid boundaries; the projection then redistributes speed smoothly
  between deep water and headlands/shallow surf.
- **Aerial-derived local coastline masks:** for dx ≤ 250 m the land/water mask
  is no longer primarily the simplified vector coastline. Official LINZ Aerial
  tiles are fetched on demand at a zoom matched to the grid (z13–z17),
  stitched in WebMercator, classified with aerial colour cues (water blue/red
  dominance, median denoise, ocean-connected component cleanup), with the
  vector coastline used as fallback only for uncertain pixels (foam, deep
  shadow, ambiguous colour). The same mask drives wet/dry geometry, flow
  projection and viewer overlay clipping so display and simulation agree.
- Validation: `scripts/validate_wellington_coast_aerial_masks.py` samples 12
  Wellington coastal points at zoom 13–17 (250 m → 10 m grids). Current run:
  60/60 samples use `linz_aerial_classified_z*` masks, all local detail grids
  are mixed coast (water+land), no failures.
- Each grid then runs a **coast-aware, depth-weighted divergence-free
  projection** (`hydro/projection.py`): parent velocity is sampled at child
  faces, a sparse elliptic potential correction is solved so depth-integrated
  transport is divergence-free with zero normal flow on coastline faces, and
  the projected direction is kept while overall energy is restored toward the
  sampled parent speed (accelerations capped at 1.6× local parent speed). This
  bends flow around headlands and along bays rather than letting a uniform
  offshore vector point straight through the coast. A 5 m effective depth
  floor and 1–5 m shallow taper suppress unresolved surf-zone artifacts.
- Land/water masking uses the finest **high-resolution LINZ hires mask**
  covering each child cell footprint (majority water >= 50%), compositing the
  Makara 100 m / Harbour 160 m / Coast 500 m hires rasters. Outside those
  covered sites, the API fetches **LINZ Topographic coastline vector tiles on
  demand** at a tile zoom matched to the grid size (cached under
  `data/raw/linz/topographic/dynamic`, rasterized to a per-grid 1024 px NZTM
  land mask under `data/cache/nest2d/{version}/land-masks`). Natural Earth
  1:10m NZ land (`scripts/fetch_nz_coastline.py`) remains the offline last
  fallback. Depth is sampled from the finest static depth grid covering the
  cell, falling back to the parent field / 20 m default. Each dynamic run also
  publishes a cached 1024 px coastline-clipped `water-mask-hires` PNG that the
  viewer uses to clip the field overlay exactly to the shoreline.
- `wellington-coast-001` is rebuilt from the macro projection
  (`scripts/run_nested2d_model.py`), and `makara-wave-001` is built by
  projecting that parent run onto the 100 m Makara mask/depth
  (`run_makara_model.py --parent-run wellington-coast-001`).
- Times are 169 hourly frames (7 local days, `Pacific/Auckland`) matching the
  other forecast runs; each frame is solved on demand and cached under
  `data/cache/nest2d/` keyed by grid and target time. Switching time or
  panning to a new grid computes only the newly required parent/frame chain.
- API: `POST /api/nests/resolve` (`{lat, lon, zoom}`) returns a run summary
  with `dynamic: true` and `nest` metadata; `GET /api/nests/{run_id}/slice`,
  `/point`, and `/profile` serve the same query contract as static runs.
- 3D detail stays explicit and is available from zoom 10+ with 🔍: elastic
  local slices on dynamic/most static runs (adaptive ≤10×10 cells), and full
  fixed 10 m detail at maximum zoom inside configured sites. The viewer does
  not prefetch 3D detail.

## Level 1 — Cook Strait / Wellington regional nest (next)

A regional grid over Greater Cook Strait (including Cape Terawhiti / Makara /
Wellington south and east coasts), around 1–5 km cells, 1–3-hourly outputs,
taking its lateral background from the Level 0 macro field (and, when available,
NIWA/NZROMS/BRAN/Cook Strait observations). It should add:
- shelf/coast geometry and regional tide;
- wind-driven/subtidal flow;
- regional wave transformation/refraction and wave-current interaction.

## Level 2 — Coast / local nests

Makara Beach, Wellington south coast, harbour entrance, east coast:
50–500 m grids forced by the Level 1 regional field. The existing
`makara-wave-001` / `wellington-coast-001` runs are provisional local pilots.
`wellington-coast-001` is rebuilt from the macro 2D flow via coastline-aware
projection, and `makara-wave-001` is the projected child of that parent run
(not an independent macro point + uniform drift), so local layers correspond
while currents turn around coastline geometry.

## Level 3 — user-selected 3D detail

On-demand local 3D sigma-layer detail + 3D structure view, using the active
Level 2/2D grid as parent forcing. At zoom 10+ the 🔍 tool allows an adaptive
elastic local slice (≤10 × 10 cells, ≤5 km box) on any static or dynamic run;
at maximum zoom inside configured fixed sites the original full 10 m path adds
LINZ aerial rock/foam detection, dense shoreline bed POC and illustration.

## Practical notes

- `src/fishmap/providers/macro.py` loads the macro NPZ and bilinearly
  interpolates macro current/sea-level/wave series to any point and time.
- Keep the macro layer large-cell and infrequent (1°, 6-hourly); increase
  resolution only as we step down.
- `docs/makara-pilot.md` documents the provisional local pilot data/scripts
  and limitations (no SWAN breaking/refraction/radiation-stress/rip currents).
