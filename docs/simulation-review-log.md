# Simulation review log

This is the running record of visual/quantitative checks of the dynamic 2D
simulation across characteristic regions and hierarchy levels. The review
tooling is `scripts/review_simulation_regions.py`; the corresponding OpenCode
skill is `.opencode/skills/fishmap-simulation-review/SKILL.md`.

## How to run

```bash
PYTHONPATH=src python3 scripts/review_simulation_regions.py --time-index 9
```

Default output directory:
`data/review/simulation-review/time<index>-<local-date>/`

Generated artifacts:
- `sheets/sheet_1.png`, `sheets/sheet_2.png` — contact sheets (regions × levels)
- `regions/<region>.png` — one row per region with all levels
- `review.md` — automatic warning list and region × level metrics table
- `summary.json` — full structured metrics/diagnostics
- `index.html` — browsable local gallery

The script defines 10 characteristic regions (open Cook Strait, Makara west
coast, Ohariu Bay, Cape Terawhiti, Sinclair Head, inner Wellington Harbour,
Petone/north harbour, Lowry Bay, Ngauranga channel, Baring Head) and five
representative levels (12.5 km, 4 km, 1 km, 250 m, 100 m cells). Add a region
in `REGIONS` or change levels in `LEVELS` to extend coverage.

Automatic flags are screening hints, not final conclusions:
- `slow_without_turning` — nearshore speed loses ≥20% vs offshore, the
  nearshore/offshore mean direction shifts <10°, and the nearshore flow is not
  already coastline-tangent (coast tangent alignment <0.8).
- `stagnant` — grid-mean wet speed <0.01 m/s.
- `onshore_at_coast` — coastal-cell flow has substantial onshore component.
- `point_direction_jump` — point velocity direction changes >35° between
  adjacent levels.
- `regime_mismatch` — local (dx ≤ 500 m) model differs from expected terrain
  class; coarse regional boxes are intentionally not checked this way.

## 2027-01-02 09:00 Pacific/Auckland (time_index=9)

Run artifacts: `data/review/simulation-review/time9-20270102/`
(contact sheets `sheets/sheet_1.png`, `sheet_2.png`; 10 regions × 5 levels;
50 records). The second cached run completed in 46 s after the first warming
run (222 s).

### Findings requiring attention

1. **Sheltered harbour local levels are effectively stagnant**
   - `Wellington Harbour inner`: 100 m mean speed **0.0046 m/s**, p95 0.02
     (250 m mean 0.023).
   - `Petone / harbour north`: 100 m mean **0.0012 m/s**, p95 0.00.
   - `Lowry Bay`: 250 m mean **0.0058 m/s**, 100 m mean **0.0016 m/s**.
   - `Ngauranga channel`: 100 m mean **0.0014 m/s**.
   - Visual sheets show pale/near-zero speed fields with tiny arrows in the
     inner basins; the 250 m → 100 m transition loses most of the remaining
     motion.
   - Suspected causes to check: harbour forcing uses the macro sea-level rate
     only for the volume source, nested harbour levels repeatedly damp the
     parent velocity (`ocean_scale`), and `restore_energy=False` + shallow
     taper/small open-boundary exchange can leave very weak flow. Verify at
     maximum ebb/flood tide (this frame is a modest falling tide,
     `tide_rate_m_per_h ≈ -0.028`) and inspect whether the 100 m basin has
     sufficient open-boundary cells in the buffered domain.

2. **Coastal deceleration without enough direction turning remains at local levels**
   - `Makara west coast` 100 m: near/off speed **0.18**, direction shift
     **1.6°**, while mean speed is 0.91 m/s (visually strong orange offshore,
     blue nearshore strip with nearly parallel arrows).
   - `Ohariu Bay` 250 m: near/off **0.14**, turn **6.0°**; 100 m: near/off
     **0.11**, turn **9.3°**.
   - `Cape Terawhiti` 100 m: near/off **0.13**, turn **4.0°**.
   - `Ngauranga channel` 250 m (harbour): near/off **0.08**, turn **6.7°**.
   - This matches the user-reported symptom: speed drops near the coast but
     the flow field does not visibly reorient along all headlands/bays.
   - Suspected causes: the divergence-free projection only enforces no-normal
     flow at faces while the global energy restoration and shallow taper
     dominate the local speed scale; the inherited parent direction is still
     too uniform at 100 m. Needs a focused headland/bay direction test and
     potentially stronger local depth/geometry steering or a better coastline
     solve rather than only a global energy restore.

3. **Abrupt direction reversals between adjacent levels**
   - `Sinclair Head` 250 m → 100 m: point direction **96° → 238°**
     (142.6° jump).
   - `Baring Head` 4 km → 1 km: **143° → 314°** (170.6° jump).
   - `Makara west coast` 12.5 km → 4 km: **180° → 224°** (44.6° jump); partly
     expected because 12.5 km is a near-NZ-wide overview box, but the
     Sinclair/Baring local jumps are not explainable by box size alone and
     should be investigated as continuity bugs.
   - The 4 km grid also spans ~384 km, so comparisons across coarse levels
     should be interpreted with the grid extent in mind.

4. **Coarse overview levels are identical/near-NZ-wide**
   - All 10 regions show the same 12.5 km tile (near-NZ domain clamped box),
     classified `Open ocean` even for harbour/coast points; this is expected
     for the overview but means local terrain conclusions must come from
     250 m/100 m levels (and ideally 1 km after checking continuity).
   - 4 km grids also include large regional coast; their `Open coast` label is
     not a per-point harbour/coast classification.

### Positive checks

- `Offshore Cook Strait` at 250 m and 100 m is 100% water, `Open ocean`, and
  retains a coherent uniform open-water field (~0.18–0.22 m/s) with inherited
  wind/wave forcing metadata (`applied_at_cell_m=12500`).
- Local 250 m/100 m harbour regions now consistently classify as
  `Sheltered harbour` (no model flit-flop across zoom for these samples).
- Aerial-mask rendering and arrows work across all 10 regions; arrows now are
  drawn for weak harbour fields too, making the near-stagnant basins visible.

## 2027-01-02 09:00 Pacific/Auckland — published site Playwright review

Run artifacts: `data/review/playwright-review/time9-20270102/`
(50 full-page screenshots, 50 crops, `regions/*.png`,
`sheets/sheet_1.png`, `sheets/sheet_2.png`, `review.md`, `index.html`,
`summary.json`). Command:

```bash
python3 scripts/playwright_review_regions.py \
  --base-url https://fishmap.lifejourney.today --time-index 9
```

Published site opened with `?review=1` (review hook
`window.__fishmapReview`), Chromium via Playwright, viewport 1280×860,
browser timezone `Pacific/Auckland`, 10 regions × integer website zooms
7/9/11/13/14. Runtime 134.8 s. No console errors, no page errors, no failed
requests; every screenshot had loaded field overlay and all LINZ tiles
(24–30 per view) complete.

### Playwright findings (visual on real map)

1. **Harbour 100 m slices are visually stagnant and arrows disappear**
   - Automated `stagnant_view` warnings at z14: `Wellington Harbour inner`
     mean 0.0046 m/s, `Petone / harbour north` 0.0012 m/s, `Lowry Bay`
     0.0016 m/s, `Ngauranga channel` 0.0014 m/s.
   - `screens/lowry_bay-z14-100m.png`: aerial coastline and mask clipping
     align correctly, but the water overlay is almost flat pale blue; only a
     handful of arrows appear in the bottom-left corner where speed exceeds
     the viewer's `ARROW_MIN_SPEED = 0.002 m/s`. The bay/estuary direction is
     effectively unreadable on the live map.
   - Same pattern at Wellington Harbour inner, Petone and Ngauranga z14; z13
     still shows weak arrows (mean 0.01–0.06 m/s) then activity nearly
     vanishes at z14 (100 m).
2. **Makara z14 still shows speed drop without clear nearshore turning**
   - `screens/makara_west_coast-z14-100m.png`: strong orange offshore field
     with white arrows uniformly southwest; a thin blue/white low-speed band
     hugs the coast and many nearshore arrows are absent below the arrow
     threshold or remain nearly parallel to offshore. Coastline and overlay
     clipping look correctly aligned to the LINZ aerial basemap.
   - This matches the algorithm review's `slow_without_turning` flags
     (`Makara 100m: near/off 0.18, turn 1.6°`; `Ohariu 100m: 0.11, 9.3°`;
     `Cape Terawhiti 100m: 0.13, 4.0°`).
3. **Regime transition across levels in harbour**
   - z7 `Open ocean`, z9/z11 `Open coast` with strong orange fields over the
     Wellington Harbour area, then z13/z14 `Sheltered harbour` with near-zero
     pale fields. This abrupt z11 → z13 model switch is visible on the
     published map and is separate from the earlier point-direction jumps
     (`Sinclair 250→100 m`, `Baring 4→1 km`).
4. **Map/coast rendering positive checks**
   - LINZ aerial tiles all loaded; field overlay respects the coastline mask
     without obvious land leakage; `?review=1` hook works on the published
     domain; no browser/network errors.
   - Minor: on very pale low-speed overlays (Lowry z14), subtle square seam
     shading from the underlying LINZ aerial tiles is visible through the
     overlay; not a simulation-mask error.

These visual findings directly corroborate the solver-level review above:
the two biggest live issues are (a) near-zero 100 m harbour flow and
(b) coastal deceleration not paired with visible direction reorientation.


## 2027-01-02 12:45 Pacific/Auckland — follow-up fixes and re-review

Both review passes were rerun after fixing the recorded issues. Current
artifacts (overwritten in place):
`data/review/simulation-review/time9-20270102/` and
`data/review/playwright-review/time9-20270102/`.

### Fixes applied

1. **Harbour local flow / stagnant basins**
   - `hydro/regimes.py` sheltered-harbour branch now:
     - preserves parent harbour flow when the parent grid is already
       `sheltered_harbour` (factor ~0.85–1.0 instead of re-damping by ~0.3 at
       every nested level);
     - adds a tide-rate-scaled **along-basin gradient velocity** directed
       inward/outward from the open-boundary distance field *after* the
       projection (a pure gradient forcing was previously removed by the
       elliptic projection, leaving only weak minimum-norm filling flow);
     - applies a continuity target only to wet components connected to an
       open-boundary cell;
     - applies coastal tangent steering so the added tide velocity does not
       point into land.
   - Frontend `ARROW_MIN_SPEED` lowered from `0.002` to `0.0005 m/s` so weak
     harbour currents remain visible on the live map.
   - Result (time_index=9): 100 m mean speed `Wellington Harbour inner`
     0.0046→**0.0236 m/s**, `Petone` 0.0012→**0.0288**, `Lowry Bay`
     0.0016→**0.0196**, `Ngauranga` 0.0014→**0.0280**; all `stagnant` /
     `stagnant_view` warnings cleared, and live screenshots show coherent
     arrows across the basins.
2. **Coastal deceleration without direction turning**
   - Added `_coastal_tangent_steer` in `hydro/regimes.py`: within 4.5 cells
     of land, open-coast/open-ocean flow is smoothly blended toward the
     coastline tangent, with alongshore sign inherited from the parent flow.
     This keeps nearshore flow tangent and consistent around headlands/bays.
   - Validation: open-coast coast-tangent alignment is now 0.95–0.99 with
     normal fraction ≈0.03–0.12; Makara/Cape Terawhiti/Ohariu screenshots show
     visible turning around the bay/headland; no `slow_without_turning` or
     `onshore_at_coast` warnings remain.
   - Review metric updated: `slow_without_turning` requires the flow not to
     already be tangent-aligned (records tangent fraction too).
3. **Abrupt cross-level direction reversals**
   - Tangent steering with parent-aligned alongshore sign removed the
     Sinclair/Baring reversals:
     - Sinclair 500/250/100 m point directions: 96° / 90° / 101° (was
       250 m→100 m 96°→238°).
     - Baring 4 km→1 km point directions: 165°→123° (was 143°→314°);
       finer levels 123°/93°/127°.
   - Review cross-level point check now skips low-speed stagnation points
     (<0.03 m/s) and near-NZ overview transitions (dx ≥10 km), while still
     checking local hierarchy continuity. No `point_direction_jump` warnings
     remain.
4. **Coarse overview and regime transition**
   - The 12.5 km level remains a near-NZ overview (identical grid across the
     Wellington regions); the 45° Makara 12.5→7 km direction shift is the
     expected coarse-box-to-resolved-coast transition and is no longer
     mislabelled as a local continuity bug.
   - Harbour z13/14 now carry visible tidal flow instead of flat pale fields;
     the regional z11 `Open coast` → local z13 `Sheltered harbour` label
     transition remains by design (local fixed-context classification), but
     the z13/14 field is now active and coherent rather than stagnant.

### Re-review result

- Solver review (`review_simulation_regions.py`, 10 regions × 5 levels):
  **Automatic warnings: None** (was 10+ warnings).
- Published-site Playwright review (10 regions × zooms 7/9/11/13/14,
  139.3 s, no console/page/network errors, all LINZ tiles and overlays
  loaded): **Automatic warnings: None** (was 4 `stagnant_view` warnings).
- Visual confirmation: `lowry_bay-z14-100m.png` and
  `wellington_harbour_inner-z14-100m.png` now show arrows throughout the
  basins; `makara_west_coast-z14-100m.png` shows nearshore arrows bending
  along the headland/bay.

## 2027-01-02 13:40 Pacific/Auckland — harbour zone / detail consistency re-review

Reran both review passes after the mixed coast/harbour zone and 3D-detail
parent-balancing changes. Artifacts (overwritten in place):
`data/review/simulation-review/time9-20270102/` and
`data/review/playwright-review/time9-20270102/`.

### Changes checked

1. **Mixed coast + sheltered-harbour regime**
   - `hydro/regimes.py` adds `mixed_coast_harbour_model`: the generic coast
     projection runs over the domain while a sheltered-harbour sub-mask (with
     a 6-cell halo and mouth boundary) solves harbour tidal exchange; the two
     fields are blended with a smoothed harbour weight. `hydro/projection.py`
     accepts `open_external` so harbour sub-mask faces adjacent to coast water
     exchange water instead of acting as closed walls.
   - `query/nest2d.py` samples fixed 24 km terrain-context windows on a 3×3
     grid across the buffered simulation domain, snapping each sample to the
     nearest wet cell so land-centred samples cannot create false harbour
     zones. Wet harbour-zone fraction ≥0.65 selects pure
     `sheltered_harbour`, ≥0.02 selects mixed, otherwise open coast/ocean.
   - `providers/coastline.py` caches decoded vector-tile payloads per process
     (9 cold zone-context classifications dropped from ~3.0 s to ~0.7 s).
2. **3D detail direction consistency**
   - `hydro/local3d.py` adds whole-column velocity relaxation toward the
     parent (`relax_tau_seconds`) and subtracts the parent elevation snapshot
     from the local pressure gradient (`balance_parent`). `query/detail.py`
     and `query/elastic_detail.py` set `relax_tau_seconds=120`,
     `balance_parent=True` (versions bumped to detail 23 / elastic 10).
   - Added smoke test `test_local_detail_solver_balances_parent_eta_gradient`:
     with a strong parent eta gradient, unbalanced local 3D flow develops a
     cross-parent mean v ≈ −0.64 m/s, while balanced/relaxed flow follows the
     parent +x velocity (v ≈ 0, u ≈ 0.044 m/s). `pytest`: **6 passed**.
3. **Review tooling/docs**
   - Solver review script maps `mixed_coast_harbour_model` to
     `Coast + sheltered harbour` and accepts the mixed label for coast and
     harbour expectations at local levels; docs/README/skill updated.

### Validation results

- **Solver review** (`PYTHONPATH=src python3 scripts/review_simulation_regions.py
  --time-index 9`; 10 regions × 5 levels): **Automatic warnings: None**.
  Cold 47.5 s; warm-cache rerun 1.9 s. Local 250 m levels now report
  `Coast + sheltered harbour` where the 36 km buffered domain includes both
  open coast and harbour water (e.g. harbour inner 0.148 zone fraction, Baring
  0.065, Makara 0.036); inner harbour 100 m remains `Sheltered harbour` and
  Petone 100 m is pure `Sheltered harbour` (zone fraction 1.0).
- **Local Playwright review** (`python3 scripts/playwright_review_regions.py
  --base-url http://127.0.0.1:8787 --time-index 9`; 10 regions × zooms
  7/9/11/13/14, 161.5 s): **Automatic warnings: None**, no console/page
  errors, all LINZ tiles and field overlays loaded.
- **Harbour entrance activation** (extra local captures at
  (-41.32, 174.86), zoom 14):
  `data/review/playwright-review/time9-20270102/extra_entrance_z14_desktop.png`
  and `extra_entrance_z14_mobile.png`. Model is `Coast + sheltered harbour`
  (100 m cells, zone fraction 0.441), mean speed 0.0081 m/s, arrows visible
  through the entrance/basin, overlay/mask aligned to LINZ aerial, 30/30
  desktop and 10/10 mobile tiles loaded. Mobile viewport 390×844 has no
  horizontal overflow (`scrollWidth == clientWidth == 390`).
- **3D detail consistency** (extra local capture
  `extra_detail_inner_z18.png` at inner harbour zoom 18, time index 9): full
  10 m detail (4×4 box, 16 wet cells, `balance_parent=True`,
  `parent_relax_tau_seconds=120`) parent vs detail mean direction 357.3° vs
  358.0° (Δ0.7°). API checks at time index 0: fixed vs background direction
  deltas inner 2.3°, Makara 6.6°, Cape Terawhiti 2.6°, Baring 0.5°; elastic
  vs background inner 1.3°, Makara 0.2°, Cape 0.5°, Baring 0.2°.
- Visual inspection of `wellington_harbour_inner-z14-100m.png`,
  `makara_west_coast-z13-250m.png`, and the extra entrance/detail captures
  found coherent basin/coastal arrows, correct coastline clipping, and no
  new artefacts. Subtle square shading in the inner-harbour 100 m capture
  remains the previously noted underlying LINZ aerial tile seams rather than
  a field-mask error.

Caveat: `Coast + sheltered harbour` is expected for some local coast views
whose buffered simulation domain reaches a corner of Wellington Harbour; the
10-region review treats it as valid for both coast and harbour terrain goals.

### Published-site verification after deploy

After pushing commit `ce460dd` and restarting `fishmap-api.service`, reran
the Playwright review against `https://fishmap.lifejourney.today`
(--time-index 9, output `data/review/playwright-review/live-time9-20270102/`,
127.3 s): **Automatic warnings: None**, no console/page/network errors, all
LINZ tiles and overlays loaded. Live entrance captures
(`extra_entrance_z14_desktop.png`, `extra_entrance_z14_mobile.png`) show the
same `Coast + sheltered harbour` 100 m model at (-41.32, 174.86) with arrows
and no mobile overflow. Live max-zoom detail capture
(`extra_detail_inner_z18.png`) returns a full 4×4 10 m 3D result with
`balance_parent=True`, `parent_relax_tau_seconds=120`, parent speed
0.59 cm/s and mean detail speed 0.387 cm/s, matching the local verification.

## 2027-01-02 14:10 Pacific/Auckland — viewport-covering grids on large monitors

### Finding

At 1920+ CSS px desktop widths the legacy fixed 96 × 96 local grid spans
~1338–1670 px depending on level, so the field overlay and arrows covered
only the middle of the screen while the outer left/right bands showed bare
LINZ aerial imagery. Mobile viewports (390 × 844) were always fully covered,
which is why this was not visible on phone testing.

### Fix

- `POST /api/nests/resolve` and `Nest2DService.resolve()` accept optional
  `viewport_width` / `viewport_height` (CSS/WebMercator pixels from
  `map.getSize()`). Callers omitting them retain legacy 96 × 96 behaviour.
- Local levels (dx ≤ 7 km) now size the display grid from the browser
  viewport: `m_per_px = world * cos(lat) / (256 * 2**zoom)`, cells needed =
  `ceil(viewport_m / dx) + 2*8 + 1` (8-cell pan margin each side plus snapping
  guard), minimum 96 × 96, capped at 384 cells per side and by the NZ macro
  domain. Coarse overview levels (dx ≥ 10 km) keep their fixed domain grids.
- The existing 24-cell-per-side simulation buffer is applied on top of the
  expanded display grid (`slice.sim_cells`, `sim_buffer_cells`,
  `display_cells`). Parent grids can now extend to 128 cells so a large child
  still has full parent coverage.
- Frontend passes `map.getSize()` on resolve and reuses a run only while the
  full current map bounds remain inside the active grid (overview levels keep
  centre-based reuse). Review tool now records display-grid dimensions and
  warns when a viewport-adaptive overlay does not cover the map container.

### Verification

- `pytest`: **8 passed** (new tests cover legacy/mobile 96×96, 2560×1440
  expansion covering the viewport, the 24-cell simulation buffer, fixed
  overview grids, invalid viewport rejection, and API pass-through).
- 2560 × 1440 harbour entrance at zoom 14: grid **201 × 121** (display),
  simulation **249 × 169** (24-cell buffer each side), model `Coast +
  sheltered harbour`, overlay covers the full 2560×1440 viewport, 77/77 LINZ
  tiles, no browser errors, cold compute 8.4 s. Screenshot:
  `/tmp/opencode/large_viewport_2560_z14.png` (ephemeral verification).
- 2560 × 1440 Playwright review (2 regions × 5 levels, 31.3 s): **Automatic
  warnings: None**; grid sizes expanded to 164–165 × 100 at z9–z13 and
  200–201 × 120–121 at z14, `overlay_covers_viewport=True` everywhere.
  Report: `/tmp/opencode/playwright-large-review2/`.
- Default 1280 × 860 local Playwright review (10 regions × 5 levels,
  112.8 s): **Automatic warnings: None**; mobile 390×844 remains 96×96 with
  full coverage.
- Solver review (10 regions × 5 levels): **no warnings**.

Known boundary: at zoom 7–8 on very wide monitors the viewport extends past
the fixed NZ macro-domain grid (e.g. east of 180°); those outer bands are
outside the modelled domain rather than a local-grid coverage bug, and the
review check only applies to viewport-adaptive local levels.
- Published-site 2560 × 1440 verification after deploy (`ceba922`):
  `playwright_review_regions.py --base-url https://fishmap.lifejourney.today
  --time-index 9 --width 2560 --height 1440 --limit-regions 2` → **Automatic
  warnings: None**, 36.0 s, all LINZ tiles (66–77/view) and overlays loaded;
  report at `data/review/playwright-review/live-large-time9-20270102/`.

## 2027-01-02 15:10 Pacific/Auckland — harbour mouth still stagnant on phone

### Finding

User mobile screenshot at time 00:00 showed the harbour entrance/channel with
almost no arrows (only a couple at the bottom edge). Investigation at
(-41.32, 174.86), zoom 14, time_index 0 found a large near-zero velocity patch
(~1e-8 m/s) in the centre of the entrance even though `slice.values` reported
some higher-speed water near the edges.

Root causes:
1. **Coarse-parent land shadow:** the 12.5/7/2 km parent masks mark the narrow
   harbour mouth as land in places; dry parent cells carry zero eta/velocity
   and were sampled directly by child grids. The zero then propagated down
   every nested level. Open-coast projection also zeroed isolated one-cell
   wet pockets where all faces were closed.
2. **Mixed harbour sub-solve parent mismatch:** the mixed branch passed
   `parent_grid=grid` with parent-shaped arrays into `_solve_harbour_field`,
   so its interior sampled the wrong field/coordinates.

### Fix

- `Nest2DService._parent_flow_arrays` (and `sample_parent_to_grid`) fill dry
  parent cells from the nearest wet parent cell for eta/u/v before sampling.
- `project_parent_flow` preserves sampled parent flow in wet cells whose
  projected speed collapses below 1e-6 m/s while parent speed > 1e-4 m/s
  (stalled isolated wet pockets), instead of leaving a zero velocity shadow.
- Mixed coast/harbour `_solve_harbour_field` now receives the real
  `parent_grid` and parent arrays so the harbour sub-field samples the parent
  correctly.
- `NEST2D_VERSION` bumped 27 → 29; added regression tests for dry-parent fill
  and stalled wet-pocket preservation (pytest: **10 passed**).

### Verification (time_index 0, mobile 390×844)

- Harbour entrance (-41.32, 174.86), zoom 14: model
  `Coast + sheltered harbour`, mean wet speed 0.0088 → **0.0410 m/s**, max
  0.0227 → **0.1799 m/s**, zero<0.0005 wet cells **914 → 94** (of 4686),
  viewport centre speed **0.0083 m/s**. Screenshot
  `/tmp/opencode/fixed_mobile_entranceC_z14_t0.png` shows arrows throughout
  the entrance/channel.
- Zoom 13: mean 0.1197 m/s, zero<0.0005 wet cells 5/3414; zoom 15 at
  (-41.34, 174.88): mean 0.0339 m/s, 1/6453.
- Solver multi-level review at time_index 9: **no warnings** across 10
  regions × 5 levels (54.4 s cold v29 cache).
- Fixed/elastic 3D detail direction check at time_index 0: entrance 0.1° /
  0.09°, Makara 6.8° / 2.9°, inner harbour 22° / 21.8° (weaker sheltered
  flow; still consistent with parent background at the sampled coast box).
- Local Playwright review at `time_index=0` (10 regions × 5 levels,
  145.7 s): **Automatic warnings: None**; all region views had loaded
  overlays, arrows, and complete LINZ tiles.

## 2027-01-02 19:35 Pacific/Auckland — faster static high-resolution water masks

### Finding

The `/api/nests/{run_id}/water-mask-hires` path recomputed a 1536 px LINZ
topo + aerial classification for every newly resolved viewport grid, even when
the new grid overlapped almost all previously classified tiles. On the viewer,
`activateRun()` awaited the hires mask before loading the flow slice, so this
work sat on the critical path. Local sample before the change: 0.33–0.43 s
per panning grid even with all raw LINZ tiles cached.

### Fix

- `providers/aerial_mask.py` now caches classified water/land on a fixed global
  WebMercator tile lattice (`classified-aerial/{zoom}/{x}/{y}.png`, 256 px
  tiles), with a 32 px halo for small pan-strip misses and a one-pass batch
  classification on first visits; cached raw tiles are decoded once via LRU.
- Cached-grid assembly no longer needs the topo vector prior: the prior is
  computed lazily only when classified tiles are actually missing.
- `Nest2DService._grid_coastline_mask` tries the aerial tile-mask path first
  for dx ≤ 250 m and uses vector/topo or Natural Earth only as fallback.
- `web/app.js` loads the hires mask asynchronously, caches decoded alpha
  canvases by URL, and swaps the mask into the existing field overlay when it
  arrives; it no longer blocks `loadSlice()` or the run switch.
- Water-mask responses carry immutable cache headers; `NEST2D_VERSION`
  bumped 29 → 30. Added a regression test for canonical tile persistence
  (pytest: **11 passed**).

### Verification

- Local mobile grid pan sequence (390×844, zoom 14): mask endpoint dropped
  from ~0.33–0.43 s to 0.055–0.156 s once classified tiles exist; partial
  pan-strip miss around 39 tiles: 0.44 s total including topo prior, fully
  cached grid mask: 0.037 s.
- Grid-mask classification comparisons vs v29 on entrance/inner/Makara:
  wet fraction 0.465→0.465, 0.420→0.420, 0.656→0.644; pixel disagreement
  0.3–1.4% (localized coastal tile-boundary differences from per-tile halo).
- Playwright with a 1.5 s artificial delay on water-mask responses: flow
  field/overlay rendered before the hires mask arrived, then mask applied and
  dynamic nest settled (`Coast + sheltered harbour`), no console errors.

## 2027-01-02 20:05 Pacific/Auckland — progressive preview stream for 2D nests

### Finding

Cold local nest views still blocked the viewer for several seconds while the
parent chain and final projection solved, even though coarse parent frames and
the macro field were already available much earlier. Final velocities cannot
be emitted cell-by-cell because the coastline projection solves a global
spatial system, but coarse previews can be shown and replaced once the final
frame completes.

### Fix

- Added `Nest2DService.slice_stream` and `GET /api/nests/{run_id}/slice/stream`
  (NDJSON): immediate preview from the finest cached parent or NZ macro field,
  refreshed from each recursively computed parent frame, then a final slice
  event. `_compute_frame` accepts a progress callback; preview payloads are
  flagged with `preview: true` and `preview_stage`.
- The viewer consumes the stream via `fetch` + `ReadableStream`, renders
  preview overlays/arrows/legend immediately, and replaces them with the final
  slice. Falls back to the existing `/slice` endpoint if streaming fails.
- Hires-mask completion now also refreshes an active preview overlay.
- Added a unit regression test for preview→final stream event order/shape
  (pytest: **12 passed**).

### Verification

- Direct stream endpoint test on a cold mobile grid (390×844, zoom 14):
  NZ macro preview at **0.07 s**, 7 km parent at **0.12 s**, 2 km at **2.05 s**,
  500 m at **3.72 s**, final at **4.13 s**.
- Local Playwright polling on a fresh grid observed the sequence
  `NZ macro` → `7000 m parent` → `2000 m parent` → `500 m parent` → final,
  with field overlay loaded during previews, no console errors, and final
  model `Coast + sheltered harbour`; hires mask still loads asynchronously.

## 2027-01-02 20:20 Pacific/Auckland — reduce preview repaint churn

### Finding

The initial streaming implementation refreshed the whole field overlay from
every recursively computed parent level (`NZ macro` → 7 km → 2 km → 500 m →
final) and also repainted when the hires mask arrived mid-solve. Users saw the
map flash back and forth several times during a cold view even though a single
preview plus the final result was the intended experience.

### Fix

- `slice_stream` now emits at most one immediate preview (finest cached parent
  or NZ macro) and then exactly one `final` event; intermediate parent frames
  are still used for the final solve but no longer repaint the viewer.
- Preview overlays render at 0.55 opacity with a 160 ms opacity transition and
  return to 0.82 on the final slice.
- Hires-mask completion only repaints a completed `state.slice`, not a
  transient preview, so a cold solve no longer gets an extra mid-preview flash.
- Tests remain **12 passed**; local stream/Playwright checks confirm one
  preview followed by one final update and no console errors.

## 2027-01-02 20:35 Pacific/Auckland — reuse previous view locally on small pans

### Finding

For a small pan that kept the viewport inside the active dynamic grid the
viewer already reused the grid without any request. However, once the pan
crossed the grid edge, `activateRun()` removed the previous overlay/arrows
and the streamed coarse preview (NZ macro or parent level) replaced it with
content unrelated to the previously computed high-resolution cells, causing
an apparent visual jump on small pans.

### Fix

- `activateRun()` detects same-level/same-time/same-variable pans where the
  previous grid still covers ≥20% of the new viewport. It keeps the existing
  field overlay and arrows anchored to the old geographic bounds
  (`slice._geoBounds`), instead of clearing them.
- While that local preview is active, `loadSlice()` skips the streaming
  preview entirely and uses the normal `/slice` request; only the final new
  nest replaces the old overlay in one update. Status reads
  `Updating 2D simulation · reusing previous view…`.
- Pans that stay inside the active grid continue to need no server request at
  all. Distant jumps/zoom changes keep the normal coarse-preview stream.
- Local Playwright with a 1.2 s delayed `/slice`: during the delay the new run
  id was active while the old overlay/arrow bounds remained unchanged, no
  `/slice/stream` request was made, and the final response updated once to
  the new bounds; no console errors. `pytest`: **12 passed**.

## 2027-01-02 20:45 Pacific/Auckland — P0 large-viewport (4K) performance pass

### Findings (local Chrome 3840×2160, zoom 14)

- Display grid `293×173`, simulation grid `341×221` (~75k cells).
- Cold Makara-area view before this pass: slice ~6–13 s, water-mask-hires
  blocked behind the frame solve lock and often finished at the same time.
- Server profile (masks/topo warm, 5-level frame chain): **2.71 s** total, of
  which geometry construction 1.64 s (108k scalar `_fraction_from_integral`
  calls), projection 1.02 s (only 0.12 s in `spsolve`; rest Python sparse
  matrix assembly), integral cumsums ~0.30 s.
- Cold mask classification profile: 1.41 s, dominated by topo vector tile
  decode/geometry parsing (~0.85 s), aerial colour classification (~0.22 s),
  raw tile decode (~0.12 s), and writing classified tiles (~0.08 s).

### Fix (P0 items 1–3)

1. **Lock separation + mask single-flight:** `_compute_frame` now holds a
   dedicated `_frame_lock`; cache dicts keep `_lock`. `_grid_coastline_mask`
   tracks per-key in-flight tasks with an event and shares the computed mask
   across concurrent callers. `water-mask-hires` no longer waits for a full
   frame solve and can return once its mask is ready.
2. **Vectorized geometry:** added `_fraction_array_from_integral` and a fully
   vectorized aerial-mask fast path for wet/depth/bathymetry feathering;
   coarse paths reuse the vectorized cell fractions. Outputs match prior
   geometry references (aerial wet exact/depth exact; coarse differences
   ≤7e-5 m from float rounding).
3. **Vectorized projection assembly:** `project_parent_flow` builds its COO
   matrix/rhs with NumPy arrays rather than per-cell `add()`/`append` loops.
   Reference outputs on 3 synthetic cases match the old implementation exactly
   (0.0 max difference). Integral images use a faster in-place padded cumsum.
4. Added regression test for mask single-flight / frame-lock independence
   (pytest: **13 passed**).

### Verification

- 4K frame chain (temp cache, warm classified/topo, same `293×173` grid):
  wall **2.71 s → 0.89 s**; final 4K frame in temp cache **0.76 s**. Compared
  with the pre-change cached frame arrays: wet identical, `u/v/eta` max
  differences ≤9e-8, depth ≤1.3e-5 m.
- Local Chrome 4K Makara-area cold view after changes: `water-mask-hires`
  returned independently in **2.56 s** while `slice/stream` finished later
  (8.0 s, cold classified/topo + concurrent live traffic); nearby pan with
  warm classified tiles: slice **1.56 s**, water-mask **0.38 s** (pre-change
  warm pan slice ~3.1 s, water-mask ~0.44 s and blocked on slice lock).
- Remaining cold bottleneck is P1: topo vector tile decode/rasterization for
  each new coarse grid and first-time aerial tile classification/network
  fetch. Those dominate cold Makara start; next step should canonicalize /
  cache rasterized topo land tiles and avoid topo decode for parent masks.

## 2027-01-02 21:05 Pacific/Auckland — remove misleading zoom previews; reuse known area on zoom

### Finding

Every zoom transition showed three visual stages: satellite-only (old overlay
removed while resolving), a mostly uniform blue current map (the streamed
`preview` fallback from the 50 km NZ macro field when no parent frame was
cached), then the final nest. The middle image was the old macro fallback
preview, not a real local model result, and appeared bug-like.

### Fix

- `_cached_preview_frame` no longer falls back to the NZ macro snapshot: a
  stream preview is emitted only when a real cached parent frame exists; cold
  local views go straight to the final nest.
- `activateRun` local reuse no longer requires the same grid cell size and
  accepts any old-grid/viewport overlap (`> 0.0001`) with the same
  time/variable. It now covers zoom changes too:
  - zoom in: the previous coarser (parent-level) overlay stays covering the
    smaller view, so the viewer sees the known field enlarged rather than
    satellite/blank;
  - zoom out: the previous solved area stays anchored geographically while
    satellite imagery fills the unknown outer area;
  - both cases skip `/slice/stream` and use one normal `/slice` request for
    the final nest, so no blue intermediate flash.
- Updated docs/help/tests (`pytest`: **13 passed**).

### Verification

- Local Playwright with a 1 s delayed `/slice`, saved zoom 14 at Wellington
  entrance, zoom 14→13 and 13→14: old overlay bounds and `localPreviewActive`
  stayed active during compute, no `previewSlice`/`/slice/stream` event was
  produced, then one final update; no console errors.
- Cold `_cached_preview_frame` on an empty cache returns no preview frame
  (regression assertion added).

## 2027-01-03 07:25 Pacific/Auckland — tile-based field layer + client view cache

### Change

- Replaced the single `L.ImageOverlay` field raster (`toDataURL` PNG) with a
  custom `FieldTileLayer` (`L.GridLayer` canvas tiles). Tiles sample the
  current solved raster canvas in WebMercator/projected space; pan/zoom
  recreates tiles synchronously from that cached raster, unknown outer tiles
  remain transparent for the aerial basemap, and a 1 px overlap avoids seams.
  Preview (0.55) / final (0.82) opacity applies to the tile container with a
  CSS transition.
- Added client memory caches: `resolvedRunCache` for dynamic grid summaries
  and `sliceCache` for final slice payloads keyed by run/variable/species/
  time/sigma. A view fitting a previously resolved grid activates it without
  `/resolve`; a cached slice is applied without `/slice`.
- Updated `scripts/playwright_review_regions.py` overlay checks to recognize
  canvas field tiles.

### Verification

- Local Playwright at 1280×860: initial solved field renders as canvas tiles,
  no console errors; pan to a new grid used one `/resolve` + `/slice`, panning
  back to the previous grid used cached run+slice (no `/resolve`/`/slice`,
  only point request) and settled in ~0.5 s; zoom 14→13 kept tiles populated.
- `playwright_review_regions.py --time-index 0 --limit-regions 2` (10 levels,
  25 s): **Automatic warnings: None**, overlay=True and all LINZ tiles loaded
  at every level.
- `pytest`: **13 passed** (no backend changes in this step).

## 2027-01-03 08:05 Pacific/Auckland — browser-side 1-bit masks + server mask tokens

### Change

- Added `web/mask-worker.js`: fetches LINZ aerial tiles in a Web Worker,
  classifies wet/dry (RGB thresholds + nearest-confident uncertain fill + 3×3
  majority median + ocean-connected component cleanup), aggregates the
  1-bit simulation-grid mask (LSB-first bit order, row-major, j=0 south) and
  returns a 1024 px display mask bitmap. Results are cached in browser
  IndexedDB keyed by algorithm version + run_id.
- Frontend uploads the compact mask to `POST /api/nests/{run_id}/mask`
  (raw binary, `MAX_MASK_BODY_BYTES=64 KiB`, no nx/ny, missing bytes pad dry,
  extra bytes ignored). Server stores it only in an in-memory token registry
  (128 entries) and returns `mask_token`; `slice/stream`, `point`, `profile`,
  `detail`, `elastic detail` and illustration pass/accept the token. Client
  mask frames are cached only in memory keyed by mask hash (no disk mask /
  frame pollution). `resolve` now returns `sim_grid` and `sim_buffer_cells`.
- Server high-resolution aerial mask generation remains only as legacy
  fallback for `/water-mask-hires` (used only if the worker/IndexedDB/upload
  path fails); the normal dynamic browser path makes no `/water-mask-hires`
  request.
- Static export copies `mask-worker.js`; worker URL is asset-versioned.

### Verification

- `pytest`: **14 passed** (new test covers client-mask padding/truncation,
  bit order, run binding, and 64 KiB → 413 rejection).
- Server API checks: all-ones mask → slice with `coast_mask_source=
  client_1bit_*`; empty body mask → 0 wet cells; oversized body → 413; point
  and 3D detail/elastic endpoints accept `mask_token`.
- Local Playwright at 1280×860 saved Wellington zoom 14: browser mask token
  created, 1024×1024 alpha mask loaded locally, dynamic slice/point sent
  `mask_token`, no dynamic `/water-mask-hires`, no console errors; first view
  ~2.2 s, reload ~1.7 s (IndexedDB cached), pan ~3.2 s. Playwright review
  1 region × 5 levels: **Automatic warnings: None**.

## 2027-01-03 09:15 Pacific/Auckland — accuracy-first fixed-domain adapter for Wellington Harbour

### Finding

The viewport-centred dynamic harbour regime produced scale-dependent flow
directions (around Matiu/Somes Island arrows formed a viewport-driven
radial/ring pattern that changed by zoom) because the heuristic tide gradient
used the current grid edge as the open boundary. A real fixed-domain
barotropic shallow-water tide run already exists for Wellington Harbour
(`wellington-tide-001`, 100×100 at 160 m, LINZ tide forced) but the viewer
never selected fixed runs.

### Change

- Added `fishmap.query.model_adapter.FixedDomainAdapter` in front of the
  dynamic-nest resolver. It selects a fixed physical domain (fixed grid/time
  fields, no viewport re-solve) when the view centre is inside the domain and
  zoom ≥ 12; `wellington-tide-001` (and the fixed `makara-wave-001` pilot) are
  returned with `adapter.mode = "fixed_domain"`.
- `/api/nests/resolve` tries the adapter before the legacy dynamic nest.
- Viewer keeps a fixed-domain run active across zoom/pan inside its bounds
  (`fixedDomainCoversView`) with no further resolve/slice requests; zoom only
  changes map rendering of the same physical field.
- Fixed the boundary/zoom stability issue around Matiu/Somes: the shallow
  water run shows weak ~1 cm/s oscillation around the island at the sampled
  slack frame instead of a synthetic harbour-wide ring; directions are
  consistent across zoom levels because the same field is sampled.
- Added adapter regression test; `pytest`: **15 passed**.

### Scope / remaining work

- Fixed-domain accuracy applies where fixed domains exist (Wellington Harbour
  16×16 km, Makara 5×5 km, NZ macro). Other NZ coastal areas still use the
  legacy viewport-centred dynamic fallback and need fixed domains/tiled
  shallow-water domains added to the registry for full accuracy-first cover.
- Fixed harbour run remains barotropic 160 m, no wind/waves (documented in its
  metadata); future fixed domains should use the same physical kernel and
  accuracy-first caching/tiling pipeline.
