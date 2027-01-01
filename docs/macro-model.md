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
- Zoom/pan auto-selection: below zoom 8 the NZ macro run is active; at zoom 8+
  inside the Wellington Coast grid it switches to the 500 m coast pilot; at
  zoom 10+ inside Wellington Harbour it switches to the 160 m harbour run; at
  zoom 11+ inside Makara Beach it switches to the 100 m Makara run. When
  multiple regions overlap, the finer grid wins. When panning out of a local
  region, it falls back to the macro run.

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
`makara-wave-001` / `wellington-coast-001` runs are provisional local pilots
built before Level 0 existed; they are useful for UI/data plumbing tests but
should be replaced by nests driven from Level 1 + Level 0.

## Level 3 — 10 m detail

On-demand local 3D sigma-layer detail + LINZ aerial rock/foam detection +
3D structure view, using the Level 2 fields as parent forcing.

To smooth the zoom-down path from macro to detail, the viewer calls
`POST /api/runs/{run_id}/detail/prefetch` once the active local run is at zoom
14+ (debounced ~0.8 s after zoom/pan/time changes). It queues the current
view-centre default 10 × 10 box at 10 m for the current time; the API
background worker computes it into the same `data/cache/detail/` cache, so
the interactive 🔍 request later hits cache. Only the latest queued box is
kept and duplicate keys are skipped client-side.

## Practical notes

- `src/fishmap/providers/macro.py` loads the macro NPZ and bilinearly
  interpolates macro current/sea-level/wave series to any point and time.
- Keep the macro layer large-cell and infrequent (1°, 6-hourly); increase
  resolution only as we step down.
- `docs/makara-pilot.md` documents the provisional local pilot data/scripts
  and limitations (no SWAN breaking/refraction/radiation-stress/rip currents).
