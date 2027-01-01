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
- `slow_without_turning` — nearshore speed loses ≥20% vs offshore while the
  nearshore/offshore mean direction shifts <10°.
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
