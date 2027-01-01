---
name: fishmap-simulation-review
description: Review Fishmap dynamic 2D simulation fields across characteristic regions and zoom levels, inspect rendered contact sheets, and record problems in docs/simulation-review-log.md.
---

# Fishmap simulation review

Use this skill when asked to check whether flow direction, speed, coastline
steering or harbour/coast regimes look physically reasonable across the
dynamic 2D hierarchy.

## Steps

1. Run the review renderer from the repository root:

   ```bash
   PYTHONPATH=src python3 scripts/review_simulation_regions.py --time-index 9
   ```

   It prints the output directory (default
   `data/review/simulation-review/time<index>-<date>/`). A warm cache usually
   takes under a minute; a cold run can take several minutes. To test a
   different tide phase, rerun with another `--time-index` (0..168). To change
   coverage, edit `REGIONS`/`LEVELS` in
   `scripts/review_simulation_regions.py`.

2. Read the automatic outputs:
   - `review.md` (warning list + metrics table)
   - `summary.json` (full diagnostics/metadata)
   - `sheets/sheet_1.png`, `sheets/sheet_2.png` using the image read tool
   - any flagged `regions/<region>.png`

3. Visually inspect for:
   - near-stagnant harbour/estuary basins (speed ~0.00, tiny/missing arrows)
   - coastal speed drop with parallel offshore/nearshore arrows
     (deceleration without coastline turning)
   - flow pointing into dry land, or ignoring headlands/bays
   - abrupt direction or speed jumps between adjacent zoom levels at the same
     point
   - wrong regime labels at local levels (expected ocean/coast/harbour)
   - fragmented/implausible wet masks or missing wind/wave metadata

4. Record a dated entry in `docs/simulation-review-log.md` with:
   - command/time_index and output directory
   - summary of automatic warnings and which ones survived visual review
   - exact region, zoom/level, coordinates and metrics/visual evidence
   - suspected cause and a concrete follow-up check
   - false positives or expected coarse-level behaviour explicitly noted

5. Do not change hydro model code as part of a review unless the user asks;
   this skill only diagnoses and records. If fixing is requested, make a
   separate focused change and rerun this review before/after.

## Notes

- Coarse levels (12.5 km, 4 km) cover near-NZ/regional boxes and intentionally
  are not expected to match a point's local harbour/coast class. Focus regime
  mismatch checks on local dx ≤ 500 m grids.
- Automatic flags are heuristics; always corroborate with contact-sheet
  arrows/colours before recording an issue.
