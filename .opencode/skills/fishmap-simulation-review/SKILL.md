---
name: fishmap-simulation-review
description: Review Fishmap dynamic 2D simulation fields across characteristic regions and zoom levels, inspect rendered contact sheets, and record problems in docs/simulation-review-log.md.
---

# Fishmap simulation review

Use this skill when asked to check whether flow direction, speed, coastline
steering or harbour/coast regimes look physically reasonable across the
dynamic 2D hierarchy.

## Two complementary review passes

### A. Solver-level multi-level review (fast numerical inspection)

Run from the repository root:

```bash
PYTHONPATH=src python3 scripts/review_simulation_regions.py --time-index 9
```

It prints the output directory (default
`data/review/simulation-review/time<index>-<date>/`). A warm cache usually
takes under a minute; a cold run can take several minutes. To test a
different tide phase, rerun with another `--time-index` (0..168). To change
coverage, edit `REGIONS`/`LEVELS` in
`scripts/review_simulation_regions.py`.

Outputs: `review.md`, `summary.json`, `index.html`,
`sheets/sheet_1.png`, `sheets/sheet_2.png`, `regions/<region>.png`.
Use this to inspect vectors/colours/Speed-neardirection metrics across
fractional/solver levels (12.5 km, 4 km, 1 km, 250 m, 100 m).

### B. Published-site visual review (Playwright on the real map)

The public viewer exposes a review hook only when opened with `?review=1`;
`scripts/playwright_review_regions.py` uses it to move the real Leaflet map
to each region at integer website zooms (7/9/11/13/14), wait for dynamic
slice/overlay/arrows/LINZ tiles, and capture full-page screenshots.

```bash
python3 scripts/playwright_review_regions.py   --base-url https://fishmap.lifejourney.today --time-index 9
```

Default output: `data/review/playwright-review/time<index>-<date>/`
(`screens/`, `crops/`, `regions/`, `sheets/`, `review.md`, `summary.json`,
`index.html`). Use `--base-url http://127.0.0.1:8787` for local. It checks
browser console/page errors, failed requests, LINZ tile completeness, overlay
load, arrow path presence, dynamic nest/cell size, and browser slice stats.
This is the pass to catch real-map issues such as coastline-mask clipping,
aerial/LINZ seams, arrow visibility thresholds, how hills/bays look on the
published UI, and whether the field overlay actually covers the full browser
viewport (especially on large/ultrawide monitors where a fixed grid would
only fill the middle of the screen). The review tool checks
`overlay_covers_viewport` and reports display-grid dimensions; use
`--width`/`--height` to test a large desktop viewport.

## Review procedure

1. Run pass A for numerical/vector-level metrics and pass B against the
   published URL for real map/coastline rendering.
2. Read the auto outputs:
   - both `review.md` and `summary.json`
   - contact sheets (`sheets/sheet_1.png`, `sheet_2.png`) with the image read
     tool
   - flagged individual `screens/*.png` and `regions/*.png`
3. Visually inspect for:
   - near-stagnant harbour/estuary basins (speed ~0.00, tiny/missing arrows,
     absent arrows below viewer `ARROW_MIN_SPEED`)
   - coastal speed drop with parallel offshore/nearshore arrows
     (deceleration without coastline turning)
   - flow pointing into dry land, or ignoring headlands/bays
   - abrupt direction or speed jumps between adjacent zoom levels at the same
     point, including regime/model transitions (e.g. Open coast → Sheltered
     harbour)
   - wrong regime labels at local levels (expected ocean/coast/harbour)
   - coastline mask/overlay misalignment against LINZ aerial imagery,
     fragmented/implausible wet masks, missing tiles, console errors
   - missing wind/wave metadata or browser slice/DOM inconsistencies
4. Record a dated entry in `docs/simulation-review-log.md` for the combined
   pass with:
   - commands/time_index, base URL and output directories
   - summary of automatic warnings and which ones survived visual review
   - exact region, zoom/level, coordinates and metrics/visual evidence
   - screenshot paths for the visual evidence
   - suspected cause and a concrete follow-up check
   - false positives or expected coarse-level behaviour explicitly noted
5. Do not change hydro model code as part of a review unless the user asks;
   this skill only diagnoses and records. If fixing is requested, make a
   separate focused change and rerun both reviews before/after.

## Notes

- Coarse levels (12.5 km, 4 km) cover near-NZ/regional boxes and intentionally
  are not expected to match a point's local harbour/coast class. Focus regime
  mismatch checks on local dx ≤ 500 m grids.
- Automatic flags are heuristics; always corroborate with contact-sheet
  arrows/colours before recording an issue.
- Local grids (dx ≤ 500 m) may legitimately report `Coast + sheltered harbour`
  when the buffered simulation domain contains both coast and harbour water
  (for example entrance/headland views). Check that the harbour zone actually
  corresponds to basin water, not merely a stray land-centred context sample.
- For 3D detail checks, compare the detail vector mean against the parent 2D
  background in the same cells; fixed and elastic runs should use parent
  velocity relaxation and `balance_parent` so direction differences stay
  small even when the 2D parent elevation has a kinematic gradient.
