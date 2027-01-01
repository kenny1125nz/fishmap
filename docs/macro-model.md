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
- Zoom/pan auto-selection: below zoom 8 the NZ macro run is active. From
  zoom 8 down to zoom 14 the viewer resolves an **on-demand nested 2D grid**
  centred on the current view (see "On-demand nested 2D grids" below). At
  zoom 14+ inside a configured local site it switches to the finest fixed
  local run that covers the view (Wellington Coast 500 m, Wellington Harbour
  160 m, Makara Beach 100 m); outside those sites the dynamic 100 m 2D level
  continues. The 10 m 3D detail simulation is never auto-run: it only runs
  when the user selects a box with 🔍 at maximum zoom on a fixed local run.

## On-demand nested 2D grids (zoom 8+)

To downscale from the macro layer as the user zooms, the API now builds
dynamic 2D grids centred on the current view and caches each frame on disk:

| Level | Cell size | Viewer zoom |
|---|---:|---:|
| 1 | 10 km | 8–9 |
| 2 | 5 km | 9–10 |
| 3 | 2 km | 10–11 |
| 4 | 1 km | 11–12 |
| 5 | 500 m | 12–13 |
| 6 | 250 m | 13–14 |
| 7 | 100 m | 14+ (outside fixed local runs) |

- Each grid is 48 × 48 cells, snapped to its cell-size lattice and centred on
  the map view. Small pans within the inner half of the active grid keep the
  same cached grid; crossing a zoom level or panning near an edge resolves a
  new one.
- Forcing is one-way from the parent: Level 1 samples the NZ macro snapshot at
  the target time; each finer level is driven by a parent dynamic box that
  covers it with a two-parent-cell margin.
- Each level runs the 2D depth-averaged shallow-water solver
  (`hydro/local.py::simulate_local_tide`) with parent elevation/velocity on
  open boundaries. Because global macro currents are not mass-balanced with
  finer local bathymetry, the dynamic nest uses a parent restoring term
  (600 s velocity, 30 s elevation) to keep the adjustment bounded and stable.
- Geometry/depth are sampled from the finest static site source covering each
  cell (Makara 100 m, Harbour 160 m, Coast 500 m, otherwise macro), falling
  back to the parent nest. This is deliberately a bridge: arbitrary-region
  shoreline/bathymetry ingestion is still coarse outside existing sites.
- When a fixed local run covers at least 40% of a dynamic grid (e.g. the
  500 m/250 m dynamic layers around Makara over `wellington-coast-001`), the
  dynamic frame runs the nested shallow-water solver with that fixed run as
  parent, using balanced-parent continuity + restoring plus a 2–12 m
  shallow-water current taper (suppressing unresolved surf-zone artifacts) so
  the child field stays structured and consistent with the parent instead of
  copying a uniform drift field. `wellington-coast-001` itself is rebuilt from the
  macro-driven dynamic nest chain (`scripts/run_nested2d_model.py`), and
  `makara-wave-001` is built as its nested child (`run_makara_model.py
  --parent-run wellington-coast-001`).
- Times are 169 hourly frames (7 local days, `Pacific/Auckland`) matching the
  other forecast runs; each frame is solved on demand and cached under
  `data/cache/nest2d/` keyed by grid and target time. Switching time or
  panning to a new grid computes only the newly required parent/frame chain.
- API: `POST /api/nests/resolve` (`{lat, lon, zoom}`) returns a run summary
  with `dynamic: true` and `nest` metadata; `GET /api/nests/{run_id}/slice`,
  `/point`, and `/profile` serve the same query contract as static runs.
- 3D 10 m detail stays explicit: it is only available at maximum zoom on a
  fixed local run selected with 🔍. The viewer does not prefetch 3D detail.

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
`wellington-coast-001` is now rebuilt from the macro-driven dynamic 2D nest
chain, and `makara-wave-001` is its balanced nested 2D shallow-water child
(forced by the parent run, not an independent macro point + uniform drift), so
the local layers correspond while retaining spatially varied currents.

## Level 3 — 10 m detail

On-demand local 3D sigma-layer detail + LINZ aerial rock/foam detection +
3D structure view, using the Level 2 fields as parent forcing.

## Practical notes

- `src/fishmap/providers/macro.py` loads the macro NPZ and bilinearly
  interpolates macro current/sea-level/wave series to any point and time.
- Keep the macro layer large-cell and infrequent (1°, 6-hourly); increase
  resolution only as we step down.
- `docs/makara-pilot.md` documents the provisional local pilot data/scripts
  and limitations (no SWAN breaking/refraction/radiation-stress/rip currents).
