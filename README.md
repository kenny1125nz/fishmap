# Fishmap

Hobby prototype of a forecast-driven fishing simulator for Wellington Harbour and
Makara Beach. The product output is a **likelihood of fish presence** for a
species, area, and time window, with confidence and no-data masks.

Current simulation is an independent component; its outputs feed derived
physical features and then the fish model. The first viewer is a minimal 2D
inspection UI, and the data contracts keep vertical layers so a 3D viewer can be
added later.

See [docs/architecture.md](docs/architecture.md) for component relations and
boundaries, and [idea.md](idea.md) for the concept and modelling plan.

## Status

Early prototype.

- Tide-driven 2D depth-averaged (barotropic) shallow-water current model forced
  by official LINZ Wellington tide predictions, on the interpolated harbour
  depth grid. True 2D currents replace the earlier synthetic field.
- Derived speed/vorticity → demo presence likelihood (fish response still
  synthetic/uncalibrated).
- Real map context: LINZ Aerial basemap loaded directly in the browser; water
  mask from LINZ Topographic vector coastline / Chart NZ 4633; interpolated
  depth from GWRC/LINZ bathymetry.
- Thin FastAPI query layer and a Leaflet viewer.
- Not for navigation, forecasts, or fishing advice.

## Tide current model

```bash
python scripts/run_tide_model.py
```

Config: `configs/runs/wellington-tide.yaml`.

- **Model:** depth-averaged barotropic shallow water on the 100 × 100 grid
  (160 m cells). Arakawa C-grid, forward-backward stepping, first-order upwind
  advection, quadratic bottom friction, small horizontal viscosity, and a
  nudging sponge near the open boundary.
- **Forcing:** open-boundary wet cells (south/west ocean edge) have sea level
  forced by official LINZ Wellington tide predictions (daily high/low CSV,
  cosine-interpolated, anomaly relative to mean sea level; Z0 = 1.1559 m).
- **Choke:** the real coastline and bathymetry resolve the ~2.4 km harbour
  entrance; tidal flow accelerates there and reverses between flood and ebb.
- **Outputs:** 673 times across a week at 15-minute steps throughout, anchored
  to today's local date in `Pacific/Auckland` (7 days from local midnight) so
  current slack water stays aligned with modelled high/low tide. The model
  starts 48 h earlier for spin-up and runs 194,400 steps at dt = 4 s.
  Stats/diagnostics are stored in the run JSON.
- **Stored run:** `data/processed/hydro/wellington-tide-001.{npz,json}` and
  `wellington-tide-001-max-speed.png`.
- **NZ macro layer:** `scripts/fetch_nz_macro.py` builds
  `data/processed/macro/nz-macro-001.{npz,json}`: a 1° surrounding-seas grid
  around New Zealand (lat -48..-33, lon 164..180), 6-hourly for 7 days, with
  ocean current speed/direction/u/v, sea level, SST and wave height/period/
  direction. This is the coarse Level 0 background for downscaling Cook Strait
  and Wellington coast models; see `docs/macro-model.md`. It is also the
  top-level viewer run (`nz-macro-001`) on a 24 × 36 cell / 50 km NZ grid;
  map zoom now goes down to 4 so the whole macro region fits on screen. The
  viewer has no area-selector button: zoom/pan automatically switches from
  the NZ macro layer to on-demand 2D simulation grids at **every zoom level**
  from 4 to 17+ (20 km → 10 m cells; coarse overview levels cover the NZ
  domain with 60×90 / 80×120 / 120×180 grids, the 12.5 km level is 96 × 96,
  and finer levels (dx ≤ 7 km) use viewport-adaptive grids (minimum 96 × 96,
  expanding to cover large monitors)
  view-centred grids clamped to the NZ domain; the current view is
  partitioned into the active grid and simulated/cached per grid/time).
  Each grid draws forcing from a **deterministic dynamic parent chain**
  (overview ← macro; 7 km ← 12.5 km; 4 km ← 12.5 km; 2 km ← 7 km; 1 km ← 4 km;
  500 m ← 2 km; 250 m ← 1 km; 100 m ← 500 m; 50 m ← 250 m; 25 m ← 100 m;
  10 m ← 50 m), never from fixed site runs or overlap switching. Each
  non-overview grid is solved on a domain expanded by up to 24 cells per side
  and cropped to its viewport-covering display grid so nearby structures
  outside the view influence the flow. At zoom 14+ every coast gets the same on-demand local
  grid (100 → 50 → 25 → 10 m at successive zoom levels) including a local
  tide-height curve and **aerial-derived local coastline masks** (validated
  around Wellington with `scripts/validate_wellington_coast_aerial_masks.py`:
  12 coastal points × zoom 13–17, 60/60 aerial masks). Fixed Harbour/Makara
  runs remain legacy/reference datasets and are not auto-selected by the
  viewer. Each grid is classified by geometry into open ocean, open coast,
  sheltered harbour or a mixed coast + sheltered-harbour zone (local
  dx ≤ 500 m grids sample fixed 24 km context windows on a 3×3 grid across
  the simulation domain, snapped to nearest wet cells, so the regime stays
  stable across zoom and the harbour solver still activates at entrance views)
  and uses its generic regime: pure-ocean inheritance, Makara-style coastline
  projection at every level where coast enters the domain, or
  volume-conserving harbour tidal exchange; mixed grids run the coast
  projection everywhere plus the harbour solver inside the harbour sub-mask.
  An **independent generic wind/wave forcing layer** (macro wave field +
  cached Open-Meteo point wind) is introduced once at the top dynamic level of
  each parent chain before coastline projection; finer levels inherit and
  re-project the steered total flow, so direction steering applies at every
  hierarchy level without double-counting the drift. 3D detail is never
  auto-run; the user selects it explicitly with 🔍 from zoom 10+: elastic
  local slices adapt cell size to the chosen box (≤5 km, max 10 × 10 cells) on
  any dynamic/static run below maximum zoom; at maximum zoom the full fixed
  10 m detail path (rock/aerial detection, dense shoreline bed POC and
  illustration) runs directly on the active dynamic grid. Local 3D runs relax
  toward the parent velocity and balance the parent elevation snapshot so
  detail flow direction stays consistent with the displayed 2D background.
  The tide-height wave is drawn only on local-scale runs (Wellington Harbour,
  Makara Beach); NZ macro and regional coast views use a neutral timeline
  marker because a single tide curve is not meaningful across those scales.
- **Makara Beach pilot:** `makara-wave-001` (5 km × 5 km, 100 m) is retained
  as a legacy/reference dataset alongside the harbour/macro runs and is no
  longer a runtime parent or auto-selected display run. The former
  `wellington-coast-001` 500 m regional pilot was removed (inaccurate from the
  start; using it as a runtime parent also caused discontinuities between zoom
  levels). Makara's on-demand views now use the same generic coast regime and
  deterministic dynamic parent chain as every other coast. It remains an
  explicit pilot without SWAN breaking/refraction/radiation-stress/rip-current
  physics yet and uses coarse GEBCO bathymetry. Build/run steps and
  limitations are documented in `docs/makara-pilot.md`.
- **Limitations:** barotropic (no vertical shear/stratification), no wind,
  waves, rainfall or Coriolis, fixed wet/dry mask, 160 m grid, bathymetry is
  interpolated, tide curve from high/low tables, not calibrated against
  current observations.
- When the modelled run is present, the site config's `hydro_run` makes the
  pipeline use it for currents; otherwise the synthetic field is used as a
  fallback.
- Viewer note: forecast time is a large floating, time-proportional slider at
  the bottom of the page covering the full week, with the modelled tide height
  drawn as a wave behind the slider and the short `HH:MM` time below the
  play/pause button. On mobile, the timeline displays a 48-hour tide window
  with a compact date ruler, and dragging slides that window across the full
  week. Forecast times use New Zealand local time (`Pacific/Auckland`) and the
  initial frame defaults to 09:00 on the current local day. Tick marks use
  15-minute steps throughout. Day labels are clickable, and the play/pause
  button advances every 0.5 s for the long timeline. Current speed
  uses a smooth square-root colour scale from 0 to 0.50 m/s (labelled
  `√ scale`), so weak basin currents and strong choke currents share one
  continuous gradient without clipping. The viewer displays current speeds in
  **cm/s** (legend 0–50 cm/s, point statistics and profile axis in cm/s), while
  the model and API keep SI units (m/s). Current arrows are simple SVG line
  arrows (shaft plus open V arrowhead) with fixed screen-space sizing: 10 px
  minimum for weak currents and up to 36 px at 50 cm/s. Sampling density adapts
  to zoom, and arrows are hidden during zoom animation and redrawn crisply
  afterward. The left toolbar includes an icon button that expands the
  vertical depth slider; the right side has an always-visible vertical map
  zoom slider. At local zoom (10+), a 3D detail-simulation icon appears in the left
  toolbar: click it, drag an area on the map, and the 10 m simulation runs
  directly.

## Run the demo

```bash
pip install -e .
uvicorn fishmap.api.app:app --reload
```

Then open <http://127.0.0.1:8000>. If you do not want to install the package:

```bash
PYTHONPATH=src uvicorn fishmap.api.app:app --reload
```

API endpoints:

- `GET /api/runs`
- `GET /api/runs/{run_id}`
- `GET /api/runs/{run_id}/slice?variable=presence&species=kahawai&time_index=0&sigma_index=0&include_vectors=true`
- `GET /api/runs/{run_id}/point?x=...&y=...&species=kahawai&time_index=0`
- `GET /api/runs/{run_id}/profile?variable=presence&species=kahawai&x=...&y=...&time_index=0`
- `POST /api/runs/{run_id}/detail` with JSON
  `{"gx0": 835, "gy0": 803, "gx1": 845, "gy1": 813, "time_index": 36}`
  (global 10 m cell indices)
- `POST /api/nests/resolve` with `{"lat": -41.29, "lon": 174.78, "zoom": 10}`
  resolves an on-demand nested 2D grid for the current view; then
  `GET /api/nests/{run_id}/slice`, `/point`, and `/profile` serve it like a
  regular run, and `GET /api/nests/{run_id}/water-mask-hires` returns the
  high-resolution coastline-clipped overlay mask. Results cache frame-by-frame
  under `data/cache/nest2d/`. Coastline masking uses LINZ Topographic hires
  masks inside configured sites, on-demand LINZ Topographic coastline vector
  tiles (cached under `data/raw/linz/topographic/dynamic`) for arbitrary
  viewports, and Natural Earth 1:10m NZ land
  (`scripts/fetch_nz_coastline.py`, public domain) as an offline fallback.

### On-demand 10 m detail

At the maximum map zoom (18), the 🔍 detail button enters area-selection mode.
Drag any rectangle on the map and the 10 m simulation runs automatically when
released; drag again to replace it. The default selection is a 100 m × 100 m
box (10 × 10 cells at 10 m) centred inside the currently selected 160 m harbour
cell. The selection is snapped outward to the global 10 m grid and limited to
900 cells.

The local API runs a one-way nested **3D hydrostatic sigma-layer barotropic
shallow-water box** at 10 m horizontal cells and 8 vertical layers:

- wet/dry geometry sampled from the LINZ Topographic hires coastline mask;
- **aerial rock detection:** for the selected area, LINZ aerial imagery at zoom
  19 is fetched on demand and cached under `data/cache/detail-aerial/`
  (offline fallback: local zoom 17 cache). A colour/texture heuristic separates
  **exposed rock** (low-saturation bright mineral-coloured textured land within
  4 m of the chart waterline) from **submerged/awash rock** (bright,
  low-saturation mineral texture inside chart water), while rejecting dark
  green/brown underwater kelp/seaweed. Dark emergent/awash rock heads are also
  detected from a very neutral mineral core or a dark neutral core surrounded
  by a 5 m whitewater halo convolution kernel. A **convolutional context
  stage** then uses circular neighbourhood kernels: clustered whitewater (2 m
  density kernel) is accepted as reef foam only where an 8 m context kernel
  finds nearby rock/shallow reef; isolated open-water sun glint is rejected.
  It removes isolated specks by connected-component area and mostly white
  foam/boat-like components (≥45% bright/low-saturation pixels). The detector
  returns a **pixel-level PNG mask** (orange = exposed, magenta =
  submerged/reef foam; shown at aerial zoom-19 resolution, ~0.22 m/px) and
  aggregates coverage per 10 m cell for the simulation. Detected rock cells
  with >=25% coverage become dry obstacles;
  partial coverage raises the estimated local bed by
  `min(3 m, 25% depth × roughness)` and adds bottom drag. Rock rise is an
  estimate, not surveyed bathymetry;
- **shoreline bed POC:** chart/GWRC depth (sampled on demand from the Rule
  202A raster at 10 m cell centres, cached under `data/cache/detail-depth/`,
  parent-depth fallback) is fused with a dense **U-Net shoreline-depth model**
  (`src/fishmap/query/shoreline_nn.py`) that predicts bed depth **per LINZ
  aerial pixel** from zoom-19 RGB imagery. The dense pixel field is blended
  with chart depth mainly where chart confidence is low near shore, then
  aggregated to 10 m cells for the 10 m × 10 m × 8-layer simulation. Fallbacks:
  older cell-CNN checkpoint → colour regression → chart-only. Per-cell bed
  depth/elevation, confidence and source (`chart`, `chart+nn`, `rock_raised`,
  `rock_obstacle`) are returned plus a per-pixel bed-depth PNG for the 3D
  structure view. Training script: `scripts/train_shoreline_dense.py`;
  checkpoint is a local gitignored artifact under `data/models/`. See
  `docs/shoreline-bathymetry.md` for model metrics, roadmap and limitations;
- open-boundary elevation forcing and nudged boundary-face parent velocities
  interpolated from the parent 2D run (same horizontal velocity across
  layers, 30 s boundary relaxation so rock-enclosed dead-end cells cannot
  pump up), plus a gentle whole-column relaxation toward the parent velocity
  (120 s) and parent-elevation-gradient balancing so detail arrows stay
  directionally consistent with the background field; dry parent cells are
  filled from the nearest wet cell, with a 30-minute local warm-up ending at
  the selected time;
- each layer evolves with horizontal momentum/advection/viscosity, vertical
  eddy viscosity (0.005 m²/s) and bottom-layer quadratic drag over the local
  bed/roughness; continuity integrates layer transports to update the free
  surface;
- results cached per run/area/time under `data/cache/detail/`.

The result is drawn inside the selected area with a high-contrast double border
(dark casing + amber line); the pixel-level detected rock mask is shown as a
crisp magenta overlay. A cube icon button appears next to the selected area;
clicking it opens the **Simulated 3D underwater structure** view, which renders
the **per-aerial-pixel** POC bed-depth field and pixel-level rock mask as a
dense WebGL heightfield (depth-coloured bed, raised magenta rock pixels), with
the selected 10 m cell’s layer-by-layer current arrows drawn on top. Only the
flow simulation remains 10 m × 10 m × 8 sigma layers.

Below the dense view, an optional **Illustrative underwater structure** button
generates a 512×512 scientific-cutaway-style scene locally on the **RTX 3060**
with **SDXL-Turbo** and a compressed reference prompt (mean depth substituted).
No external image API/token is called by the public site, avoiding visitor
usage of the owner's AI tokens. The image is prompt-driven/hallucinated rather
than conditioned on the selected aerial pixels; real selected-area rock
structure remains in the dense 3D view and deterministic overlay. Images are
cached per box/time/cell/seed; if torch/diffusers/model are unavailable it
falls back to a deterministic schematic. Real depth range, rock cover and
current direction/speed (surface and bed) are overlaid deterministically; the
image is explicitly labelled AI-generated/not to scale and is not fed back into
the simulation. Both the dense 3D structure view and the illustration have ⤢
expand buttons that open large modal views (click illustration / Escape /
backdrop closes). See `docs/illustration.md`; install the optional `ml` extra
for local model support. (Stronger external APIs such as OpenAI GPT Image or
Gemini Nano Banana could be added later behind a private/rate-limited
server-side setup, not on the public default path.)
Clicking any small 10 m cell selects it for local point inspection
(depth-avg speed, POC water depth, rock cover, cell state, bed confidence/
source) plus a real vertical current-speed profile from the 8 sigma layers. The static Cloudflare Pages
viewer calls the same endpoint on `https://fishmap-api.lifejourney.today`,
which is tunneled to the local API (`127.0.0.1:8787`). The local tunnel config
is `~/.cloudflared/fishmap-api.yml`; backend CORS allows the Pages and local
origins. This is a tide-only barotropic prototype without wind, waves,
stratification or wetting/drying, and does not feed back into the harbour
model.

## Static site (Cloudflare Pages)

The viewer can run without the Python backend by reading precomputed data.
This follows the offline-compute / online-serving split in the architecture.

```bash
python scripts/export_static.py
python -m http.server 8766 --directory dist   # preview at http://127.0.0.1:8766
```

Auto-deploy uses a local git hook, not GitHub Actions, so no Cloudflare
secrets are stored in GitHub. Enable it once per clone:

```bash
git config core.hooksPath .githooks
```

After that, pushing `main` runs `.githooks/pre-push`, which exports the static
site and deploys it to the `fishmap` Cloudflare Pages project using your local
`wrangler` login. Deploys only happen from a clone where the hook is enabled. If
a deploy fails, the push is aborted; use `git push --no-verify` to bypass it.

To deploy manually:

```bash
./scripts/deploy_pages.sh
```

The static export writes compact JSON bundles under `dist/data/` (time + species
bundles are loaded lazily) and copies the same viewer files. `dist/` is
gitignored.

## Map data

The viewer loads the LINZ Aerial basemap directly in the browser from LINZ
Basemaps Web Mercator tiles using Standard Access (the same official layer Sea
Map uses). The Standard Access dynamic key is generated in the browser and
stored in `localStorage`; no secret or proxy is needed. The viewer requires
visible attribution:

> Aerial imagery: © LINZ CC BY 4.0 · Imagery Basemap contributors

Leaflet 1.9.4 is vendored under `web/vendor/leaflet/` (BSD-2-Clause).

A local tile cache for Wellington Harbour (Web Mercator, zooms 10–17) is being
kept as an offline fallback and can be fetched or resumed with:

```bash
python scripts/fetch_linz_aerial.py
```

It uses LINZ Basemaps Standard Access and stores tiles under
`data/raw/linz/aerial/`. See `configs/sources/linz-aerial-wellington-harbour.yaml`
and `data/README.md`. Imagery dates vary by tile; not for navigation.

## Depth grid

A first-pass depth layer is built on the same 100 × 100 site grid:

```bash
python scripts/build_depth_grid.py
```

- **Primary:** GWRC **Rule 202A Harbour depth** raster (ArcGIS MapServer layer
  111, ~10 m bathymetry model), sampled at water-cell centres via identify
  (2,810 cells).
- **Gap fill:** depth contour polylines (0–100 m, from the GWRC-hosted LINZ
  contours) densified and linearly interpolated, nearest outside the hull
  (1,168 water cells, including the southern entrance/ocean outside the raster
  extent and 197 raster NoData cells).
- Depth is positive metres below chart datum; non-water cells are `NaN`.
  Current range is 0–40 m, mean ~15.6 m.

Outputs in `data/processed/depth/`:

- `wellington-harbour-depth.npz` — `depth`, `depth_source`, `water`, grid metadata
- `wellington-harbour-depth.png` / `-preview.jpg` — north-up preview
- `wellington-harbour-depth.json` — sources, attribution, counts, statistics

The viewer exposes this layer as **Depth** in the left-side map variable button
bar; clicking a water cell and opening point inspection shows its depth. Raw
contour and identify-sample caches are kept under `data/raw/bathymetry/`.
Contour data: Greater Wellington Regional Council / LINZ Data Service. Depth
raster: Greater Wellington Regional Council. This is not a navigation product;
not for navigation.

## Water mask

The current and fish-presence overlays are limited to water using a refined mask
built from LINZ map data:

- **Primary:** LINZ Basemaps Topographic vector tiles, `coastline` land
  polygons, rasterised at zoom 14. A 100 × 100 cell is water when most of its
  area is outside the land polygons.
- **Diagnostics/fallback:** **Chart NZ 4633 Wellington Harbour** (LINZ Data
  Service layer 51305, the same chart tile layer Sea Map loads), used for
  intertidal fractions and comparison. On the current grid the two agree on
  98.3% of cells.

Build or rebuild with:

```bash
pip install -e ".[dev]"   # includes mapbox-vector-tile for the script
python scripts/build_water_mask.py
```

It downloads the chart tiles into `data/raw/linz/charts/nz4633/`, LINZ
topographic vector tiles into `data/raw/linz/topographic/wellington-harbour/`,
and writes `data/processed/masks/wellington-harbour-water-mask.{npz,png,hires.png,json}`
plus a preview image. The `npz` contains `water` (boolean, aligned to the
100 × 100 site grid), topographic water fractions, chart intertidal fractions,
and grid metadata. The site config points at it via `water_mask`; if absent,
the demo falls back to unmasked fields. LINZ data attribution: © LINZ CC BY 4.0.
The chart is not for navigation.

The simulation fields remain on the 100 × 100 grid (160 m cells), but the viewer
clips the rendered overlay with `wellington-harbour-water-mask-hires.png`
(~7 m/px from the zoom-14 vector coastline) so coastlines stay sharp without
inflating the data. The static export copies it to `dist/data/water-mask-hires.png`;
the API serves it at `/api/runs/{run_id}/water-mask-hires`. Without it, the
viewer falls back to the cell mask.

## Tests

The project deliberately keeps tests minimal; see the testing section in
`docs/architecture.md`.

```bash
pytest
```

## Layout

- `src/fishmap/contracts/` — shared grid, field, scenario, and run types
- `src/fishmap/config.py` — site config loader
- `src/fishmap/hydro/` — synthetic current field for Step 0
- `src/fishmap/features/` — derived physical features
- `src/fishmap/fish/` — demo presence model
- `src/fishmap/pipeline/` — demo run assembly
- `src/fishmap/publish/` — static site export for hosting
- `src/fishmap/query/` — slice/profile/point resolution
- `src/fishmap/api/` — HTTP service
- `configs/sites/` — site configuration
- `web/` — minimal 2D viewer
- `tests/` — smoke checks only
- `data/` — local artifacts (gitignored)
