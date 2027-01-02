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
- Unified zoom/pan simulation: **every zoom level from 4 to 17+** resolves an
  on-demand 2D simulation grid centred on the current view. Local grids are
  viewport-adaptive: minimum 96 × 96 cells, expanding to cover the whole
  browser viewport plus an 8-cell pan margin, then solved on a domain expanded
  by up to 24 cells per side before cropping to the display grid. Fixed
  overview levels keep their NZ-domain grids. This keeps the whole screen
  inside the simulated field even on large monitors while preserving the
  surrounding simulation buffer.
  The NZ macro layer is only the base background, not a bypass layer. At
  zoom 14+ every coast uses the same on-demand local 100 m grid (LINZ
  topo/aerial coastline mask, local tide curve, cached frames). Fixed local
  runs (`makara-wave-001`, `wellington-tide-001`) remain as legacy/reference
  static datasets for direct API/legacy detail use, but the viewer never
  switches to them by overlap or zoom: all display levels use the dynamic
  2D hierarchy. 3D detail is never auto-run; the user selects a box with 🔍
  from zoom 10+. On dynamic runs detail uses **elastic slicing**: the selected
  box (≤5 km) is discretised to at most 10 × 10 local 3D cells with adaptive
  cell size so compute/response time stays bounded, driven by the active 2D
  parent grid and its high-resolution coastline mask.
- **Three generic coastline regimes (no per-site hydro model):** each local
  grid is classified from water fraction, open-boundary fraction, connected
  water components and enclosure into:
  - `open_ocean` — mostly open water: pure open-water grids with no land in
    the simulated domain inherit the parent current/eta field directly; as
    soon as any coast enters the domain, the same full coastline-aware
    steering used by `open_coast` is applied;
  - `open_coast` — the generic **Makara-style** regime: depth-weighted
    divergence-free coastline projection, zero normal flow at land faces,
    headland acceleration cap and 1–5 m shallow taper; a nearshore tangent
    blend (with the alongshore sign inherited from the parent flow) keeps
    direction coherent along headlands and bays across nested levels;
  - `sheltered_harbour` — damps direct ocean inflow once on entering a
    harbour, preserves parent harbour flow on nested levels, and solves a
    **volume-conserving tidal exchange** with target continuity divergence
    from the parent sea-level rate plus a tide-rate-scaled along-basin
    gradient velocity (and coastal tangent steering); open-boundary cells
    exchange water with the parent, land faces remain no-normal. It uses a
    higher effective depth floor and gentler shallow taper.
  - `mixed_coast_harbour` — a coast grid whose simulated domain also contains
    sheltered-harbour water: the generic coast projection runs across the
    whole domain, a sheltered-harbour sub-mask (with a small coastal halo)
    solves the harbour exchange locally using the properly sampled parent
    flow, and the two fields are blended with a smooth weight. This lets the
    harbour solver activate when the map is centred at the harbour entrance or
    an open-coast headland without misclassifying open water as enclosed basin.
  Local/coastal grids (dx ≤ 500 m) classify terrain with fixed 24 km context
  windows sampled on a 3×3 grid across the simulated domain; each sample is
  snapped to the nearest wet cell so land-centred samples cannot create false
  harbour zones. A sheltered fraction ≥ 0.65 selects the pure harbour regime,
  ≥ 0.02 selects the mixed coast/harbour zone model, and the remainder keeps
  open coast/ocean. Harbour terrain therefore stays stable across zoom levels
  and the mixed label appears only when both coast and harbour water share the
  domain. The active regime and label are returned with each slice and shown
  in the viewer status line.
- **Independent generic wind/wave forcing layer:** separate from the three
  hydrodynamic regimes, the top dynamic grid of each parent chain (the grid
  forced directly by the macro field) samples the NZ macro wave field and a
  cached generic Open-Meteo point wind forecast, then adds a 1.5% wind drift
  and shallow-attenuated deep-water Stokes drift **before** the coastline
  projection. Every finer child inherits the already-steered total flow and
  projects it again on its own coastline geometry, so headland/bay direction
  steering applies at every hierarchy level and the drift is not
  double-counted down the chain. The layer reports wind, wave and drift
  metadata with each slice.

## On-demand nested 2D grids (zoom 7+)

To downscale from the macro layer as the user zooms, the API now builds
dynamic 2D grids centred on the current view and caches each frame on disk.
Local levels (dx ≤ 7 km) use viewport-adaptive dimensions (minimum 96 × 96,
expanding to cover the browser viewport plus an 8-cell pan margin, capped at
384 cells per side); overview levels use their fixed NZ-domain dimensions:

| Level | Cell size | Grid cells | Viewer zoom |
|---|---:|---:|---:|
| 8 | 20 km | 60×90 (NZ domain) | 4–5 |
| 9 | 15 km | 80×120 (NZ domain) | 5–6 |
| 10 | 10 km | 120×180 (NZ domain) | 6–7 |
| 0 | 12.5 km | 96×96 (macro-local) | 7–8 |
| 1 | 7 km | ≥96×96 (viewport) | 8–9 |
| 2 | 4 km | ≥96×96 (viewport) | 9–10 |
| 3 | 2 km | ≥96×96 (viewport) | 10–11 |
| 4 | 1 km | ≥96×96 (viewport) | 11–12 |
| 5 | 500 m | ≥96×96 (viewport) | 12–13 |
| 6 | 250 m | ≥96×96 (viewport) | 13–14 |
| 7 | 100 m | ≥96×96 (viewport) | 14–15 |
| 11 | 50 m | ≥96×96 (viewport) | 15–16 |
| 12 | 25 m | ≥96×96 (viewport) | 16–17 |
| 13 | 10 m | ≥96×96 (viewport) | 17+ |

- Coarse overview grids cover the NZ macro domain directly (60×90 / 80×120 /
  120×180 cells at 20/15/10 km); the 12.5 km level is a fixed 96×96
  macro-centred view and finer levels (dx ≤ 7 km) are viewport-adaptive
  (minimum 96 × 96 cells, sized from the browser viewport in CSS/WebMercator
  pixels plus an 8-cell pan margin, capped at 384 cells per side), snapped to their
  cell-size lattice, centred on the map view and clamped inside the NZ macro
  domain so NZTM/longitude bounds stay valid. Small pans that keep the full
  viewport inside the active grid (with a small margin) reuse the cached grid;
  crossing a zoom level, resizing beyond the grid, or panning near an edge
  resolves a new one. The RESOLVE API accepts optional `viewport_width` and
  `viewport_height`; callers omitting them retain legacy 96 × 96 local grids.
- **Performance at large viewports (4K):** geometry construction is
  vectorized (`_fraction_array_from_integral` + array depth/wet handling for
  aerial local masks), projection matrix assembly builds COO arrays with NumPy
  instead of per-cell Python lists, and integral images use a single padded
  in-place cumsum. Frame solves use a dedicated `_frame_lock` rather than the
  shared cache lock, and `_grid_coastline_mask` uses per-key single-flight
  events so concurrent `slice` and `water-mask-hires` requests share one mask
  computation while the water mask can return as soon as its mask is ready
  instead of waiting for the full frame solve.
- **Tile-based canvas field layer:** the viewer renders the 2D field through a
  custom Leaflet `L.GridLayer` (`FieldTileLayer`) instead of one
  `L.ImageOverlay` PNG data URL. Each 256 px map tile samples the current
  solved raster in projected coordinates; pan/zoom immediately rebuilds tiles
  from the cached raster (no server round trip), unknown outer tiles stay
  transparent so LINZ aerial imagery shows through, and a 1 px destination
  overlap hides tile-edge seams. Preview/final opacity transitions use the
  layer container. The resolved dynamic-grid summaries and final slice
  payloads are cached in browser memory (`resolvedRunCache` / `sliceCache`),
  so returning to a previously viewed grid/view avoids both `/resolve` and
  `/slice` requests; only the point query may still run.
- **Unified current-speed scale:** viewer colours, 3D detail overlays,
  legend, 2D arrows and 3D structure arrows all use the same fixed 0–0.5 m/s
  reference with a square-root mapping (`speedFraction`), so colour and arrow
  length are directly comparable between the background nest and a local 3D
  detail box.
- **Fixed-domain physical adapter (accuracy-first path):** `/api/nests/resolve`
  first asks `FixedDomainAdapter` for a fixed, precomputed physical domain
  covering the view. Inside `wellington-tide-001` (Wellington Harbour
  16 km × 16 km, 100×100 at 160 m, LINZ-tide-forced barotropic shallow-water
  run) and `makara-wave-001` (fixed 5 km × 5 km pilot) the viewer returns that
  fixed run for every zoom/pan (while view centre stays inside and zoom ≥ 12)
  and never re-solves the physics for the new viewport. Zooming therefore
  samples the same physical field at all levels instead of changing flow
  direction by level; the field only updates for time. Views outside fixed
  domains fall back to the legacy viewport-centred dynamic nests until more
  fixed domains/tiles are registered. Fixed-domain runs also carry
  `adapter.mode="fixed_domain"` metadata for the viewer.
- **Deterministic dynamic parent chain:** overview levels (20/15/10/12.5 km)
  take forcing from the NZ macro field; every finer level samples its
  configured coarser dynamic parent grid at the same target time
  (7 km ← 12.5 km; 4 km ← 12.5 km; 2 km ← 7 km; 1 km ← 4 km; 500 m ← 2 km;
  250 m ← 1 km; 100 m ← 500 m; 50 m ← 250 m; 25 m ← 100 m; 10 m ← 50 m).
  Parent frames are computed/cached recursively on demand and every level
  with coastline geometry applies the full coastline-aware projection before
  passing flow to its children. Coarse parent land cells are filled from the
  nearest wet parent cell for eta/velocity before interpolation, and stalled
  single-cell wet pockets preserve sampled parent flow instead of being zeroed
  by the zero-normal solve, so a coarse land mask cannot cast a stagnant
  velocity shadow into a finer harbour mouth. Fixed local runs are never
  runtime parents; this replaces the old overlap-based fixed-parent switching
  that caused direction/speed jumps between zoom levels.
- Local-scale dynamic grids (dx ≤ 250 m, zoom 13+) get a local tide-height
  curve by sampling the macro sea-level series at the grid centre (plus
  Wellington datum), and use the same on-demand caching/mask mechanism as the
  Makara pilot across all coastlines.
- **Simulation-domain buffer:** every non-overview grid is solved on an
  expanded domain with up to 24 extra cells on each side (clamped inside the
  NZ macro domain), then cropped to the viewport-covering display grid. Nearby
  headlands, channels and open-water boundaries outside the viewport therefore
  influence the projection before display; boundary-condition artefacts occur
  outside the visible area instead of at the image edge. `slice` reports
  `sim_cells`, `sim_buffer_cells` and `display_cells`.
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
  Classified water/land tiles are cached on a fixed global WebMercator tile
  lattice (`cache/nest2d/v*/classified-aerial/{z}/{x}/{y}.png`), independent
  of the viewport grid and time; cached tiles are assembled directly into new
  grids, and only unseen pan-strip tiles are classified (individually with a
  32 px context halo, or as one batch on first visit). The exact-grid final
  PNG remains a fast path, the water-mask endpoint returns immutable cache
  headers, and the viewer loads the hires mask asynchronously so the flow
  field is never blocked waiting for coastline clipping.
- **Browser-generated 1-bit masks (preferred path):** the viewer now computes
  high-resolution wet/dry masks locally from the same official LINZ aerial
  tiles (CORS-enabled basemap tiles fetched in `web/mask-worker.js`), stores
  the 1024 px display mask and 1-bit simulation-cell mask in browser
  IndexedDB (`fishmap-mask-cache`), and uploads only the compact cell mask to
  `POST /api/nests/{run_id}/mask` (raw `application/octet-stream`, max 64 KiB,
  no nx/ny, missing bytes padded dry, extra bytes ignored, no semantic/content
  validation). The server stores the mask only in a bounded in-memory token
  registry (no disk mask cache for this path); `slice/stream`, `point`,
  `profile`, `detail`, `elastic detail` and illustration accept `mask_token`
  and key derived client-mask frames only in memory by mask hash. Resolution
  responses include `sim_grid` + `sim_buffer_cells` so the browser knows the
  simulation grid to cover. High-resolution aerial classified-tile /
  aerial-mask / masks disk caching remains server-side only as a legacy
  fallback when the browser worker or upload is unavailable.
- **Progressive 2D slice updates:** `GET /api/nests/{run_id}/slice/stream`
  returns NDJSON with at most one immediate `preview` event followed by one
  `final` event. Because the projection is a global spatial solve, final cell
  velocities cannot be emitted one cell at a time; when a finer parent frame
  is already cached the endpoint maps it onto the display grid as a reduced
  opacity preview. A cold local view with no cached parent emits no fabricated
  macro-field preview (the 50 km macro field around a coast is mostly
  land/weak and previously appeared as a misleading blue flash); it waits for
  the final nest. Hires-mask arrival does not repaint a preview, only a
  completed slice. If streaming is unavailable the client falls back to
  `/slice`.
- **Local pan/zoom reuse:** when a pan or zoom stays inside the active dynamic
  grid the viewer does not contact the server at all. When pan or zoom leaves
  the grid but the old grid bounds still overlap the new viewport at the same
  time/variable, the already-rendered old overlay and arrows stay anchored to
  their old geographic bounds (`slice._geoBounds`), the coarse server preview
  stream is skipped, and the normal `/slice` request replaces the overlay once
  with the new final nest. Zooming in keeps the known (parent-level) field
  covering the smaller viewport (effectively interpolated/enlarged); zooming
  out keeps the known solved area and lets satellite imagery fill the unknown
  outer region until the final nest arrives.
- Validation: `scripts/validate_wellington_coast_aerial_masks.py` samples 12
  Wellington coastal points at zoom 13–17 (250 m → 10 m grids). Current run:
  60/60 samples use `linz_aerial_classified_z*` masks, all local detail grids
  are mixed coast (water+land), no failures.
- Each grid then runs the regime selected by `hydro/regimes.py` using the
  projection solver in `hydro/projection.py`: parent velocity is sampled at
  child faces, a sparse elliptic potential correction is solved with zero
  normal flow on coastline faces, and the projected direction is kept with
  energy restored toward the sampled parent speed (headland acceleration
  capped at 1.6× local parent speed). The harbour regime adds a continuity
  source (`div(q) = -dη/dt`) while retaining no-normal land faces so tidal
  filling/emptying is volume-conserving. The independent wind/wave layer is
  applied afterwards and stored separately from the parent base velocity.
- Land/water masking uses the finest **high-resolution LINZ hires mask**
  covering each child cell footprint (majority water >= 50%), compositing the
  Makara 100 m / Harbour 160 m hires rasters. Outside those
  covered sites, the API fetches **LINZ Topographic coastline vector tiles on
  demand** at a tile zoom matched to the grid size (cached under
  `data/raw/linz/topographic/dynamic`, rasterized to a per-grid 1024 px NZTM
  land mask under `data/cache/nest2d/{version}/land-masks`). Natural Earth
  1:10m NZ land (`scripts/fetch_nz_coastline.py`) remains the offline last
  fallback. Depth is sampled from the finest static depth grid covering the
  cell, falling back to the parent field / 20 m default. Each dynamic run also
  publishes a cached 1024 px coastline-clipped `water-mask-hires` PNG that the
  viewer uses to clip the field overlay exactly to the shoreline.
- `wellington-coast-001` (former 500 m regional pilot) has been removed from
  configs, runs, static export and runtime parent selection. The fixed
  `makara-wave-001` dataset is retained as reference/legacy data; Makara's
  dynamic 2D grids now use the generic coast regime and deterministic dynamic
  parent chain like every other coast.
- Times are 169 hourly frames (7 local days, `Pacific/Auckland`) matching the
  other forecast runs; each frame is solved on demand and cached under
  `data/cache/nest2d/` keyed by grid and target time. Switching time or
  panning to a new grid computes only the newly required parent/frame chain.
- API: `POST /api/nests/resolve` (`{lat, lon, zoom}`) returns a run summary
  with `dynamic: true` and `nest` metadata; `GET /api/nests/{run_id}/slice`,
  `/point`, and `/profile` serve the same query contract as static runs.
- 3D detail stays explicit and is available from zoom 10+ with 🔍: elastic
  local slices on dynamic/most static runs (adaptive ≤10×10 cells) below
  maximum zoom. At maximum zoom the full 10 m detail path (rock detection,
  dense shoreline bed POC and illustration) is served directly from the active
  dynamic grid frame as well as legacy static runs. The viewer does not
  prefetch 3D detail.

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
50–500 m on-demand grids forced by the deterministic dynamic parent chain and
generic ocean/coast/harbour regimes. The fixed `makara-wave-001` local dataset
is retained as legacy/reference data only; the former `wellington-coast-001`
500 m regional pilot was removed.

## Level 3 — user-selected 3D detail

On-demand local 3D sigma-layer detail + 3D structure view, using the active
Level 2/2D grid as parent forcing. At zoom 10+ the 🔍 tool allows an adaptive
elastic local slice (≤10 × 10 cells, ≤5 km box) on any static or dynamic run.
At maximum zoom the full fixed 10 m path (rock detection, dense shoreline bed
POC and illustration) is driven directly by the active dynamic 2D frame (or a
legacy static site run where selected via API). Fixed and elastic local 3D
runs relax the water column toward the parent velocity (`relax_tau_seconds =
120`) and subtract the parent elevation snapshot from the local pressure
gradient (`balance_parent = True`), so kinematic parent eta gradients and
coastline steering in the displayed 2D background do not spin up an
independent, differently-directed local 3D pressure flow.

## Practical notes

- `src/fishmap/providers/macro.py` loads the macro NPZ and bilinearly
  interpolates macro current/sea-level/wave series to any point and time.
- Keep the macro layer large-cell and infrequent (1°, 6-hourly); increase
  resolution only as we step down.
- `docs/makara-pilot.md` documents the provisional local pilot data/scripts
  and limitations (no SWAN breaking/refraction/radiation-stress/rip currents).
