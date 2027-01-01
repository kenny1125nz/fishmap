# Makara Beach pilot

This directory contains a first Makara Beach pilot run alongside the Wellington
Harbour run. It is intentionally labelled as a pilot: the wind/wave data
pipeline and site/UI plumbing are in place, while the nearshore wave-breaking /
radiation-stress / rip-current physics is still the next step.

## Pilot site

- Grid: 5 km × 5 km around Makara Beach / Ohariu Bay, NZTM2000, 100 m cells
  (50 × 50), 8 sigma layers, matching the existing vertical contract.
- Water mask: LINZ Topographic `coastline` vector tiles (CC BY 4.0), zoom 14.
  `scripts/build_coastal_mask.py --config configs/sources/linz-topo-makara.yaml`
- Pilot bathymetry: GEBCO 2020 15-arc-second subset via the public OpenTopoData
  API (`configs/sources/bathymetry-makara.yaml`,
  `scripts/build_gebco_depth.py`). This is a coarse public fallback because the
  GWRC Rule 202A harbour raster and Wellington contour layer do not cover
  Makara; nearshore/reef-scale depths are not accurate.
- Wave/wind forecast: Open-Meteo public Marine + Weather APIs, cached by
  `scripts/fetch_wave_forecast.py` at
  `data/raw/forecast/makara-open-meteo.json` (hourly Hs, wave/swell/wind-wave
  height/period/direction, 10 m wind, gusts, pressure; timezone
  `Pacific/Auckland`). Attribution: Open-Meteo.com (CC BY 4.0; underlying wave
  models include ECMWF/NOAA WW3). No API key is required for the public
  endpoint; check Open-Meteo terms before heavier/commercial use.
- Model pilot (`scripts/run_makara_model.py`, run id `makara-wave-001`), now
  regenerated with `--parent-run wellington-coast-001`:
  - parent input: the immediate parent Wellington Coast 500 m simulation
    (`wellington-coast-001`, itself rebuilt from the NZ macro 2D flow by
    coastline-aware projection) is sampled onto the 100 m Makara grid and
    projected to be divergence-free with zero normal transport at the Makara
    coastline (`hydro/projection.py`);
  - coastline steering: a sparse elliptic potential correction adjusts the
    parent flow around bays/headlands and along the shore; projected
    direction is retained while a capped energy restoration keeps speed close
    to the sampled parent field (max 1.6× local parent speed);
  - shallow surf-zone treatment: 5 m effective depth floor plus a 1–5 m
    smoothstep taper suppress unresolved surf-zone artifacts without giving
    the coast a uniform straight-through offshore vector;
  - hourly outputs for 7 local days. Makara-local wave/wind arrays are still
    stored as auxiliary forecast context, but do not alter the parent-forced
    currents until nearshore wave physics is implemented;
  - limitation: this is a 2D nested reformulation of the parent field, not
    calibrated 100 m hydrodynamics; local reef-scale dynamics remain in the
    user-selected 10 m 3D detail model.
- Viewer: there is no area-selector button anymore. Below zoom 7 the NZ macro
  run is active; from zoom 7 to 17.5 the active dataset is the on-demand 2D
  grid for the current view. At zoom 14+ all coasts use the same on-demand
  100 m local grid (96 × 96, local tide curve, cached frames) as the Makara
  pilot mechanism. The fixed Makara/Harbour/Coast runs are only auto-selected
  at maximum zoom (>=17.5) inside their bounds to provide the parent run for
  the user-selected 10 m 3D detail. Static export writes `/data/runs.json`,
  the harbour run under `/data`, and pilot runs under `/data/runs/<run_id>/`.

## Not yet implemented

- Nearshore SWAN/WaveWatch-style wave transformation over the Makara grid
  (refraction, shoaling, depth-limited breaking, radiation stress, wave setup,
  longshore/rip currents);
- wind/wave-coupled bottom stress and surface-layer shear in the local 3D
  detail model;
- validation against Baring Head wave buoy, Cape Terawhiti ADCP, or WAMOS
  Makara observations;
- accurate nearshore/reef bathymetry (replace GEBCO fallback when a suitable
  LINZ/NIWA/GWRC source is available).

References for the next physics step are summarised in the conversation and
linked from the NIWA Cook Strait literature: Hadfield & Stevens (2020) regional
baroclinic nesting, Rapizo et al. (2015) Makara WAMOS + SWAN wave-current
modulation, and NIWA NZWAVE-HR/Baring Head wave validation.

## Wellington Coast regional pilot

The same pipeline is also run as `wellington-coast-001` on a 26 km × 25 km
regional grid (52 × 50 cells at 500 m, 8 sigma layers) covering Makara/Cape
Terawhiti, the south coast, Wellington Harbour entrance and east to Baring Head.

- Water mask: LINZ Topographic coastline (`configs/sources/linz-topo-wellington-coast.yaml`).
- Depth fallback: GEBCO 2020 via OpenTopoData (`configs/sources/bathymetry-wellington-coast.yaml`).
- Wave/wind: Open-Meteo Marine + weather at offshore Cook Strait point
  (-41.27, 174.72), cached as `data/raw/forecast/wellington-coast-open-meteo.json`.
- Current model: rebuilt with `scripts/run_nested2d_model.py` using the same
  macro-forced, coastline-aware divergence-free projection used by the viewer
  (instead of a uniform macro point + wind/Stokes drift field); hourly 7-day
  outputs with spatially varying currents turning around the coast. Still a
  pilot without SWAN breaking/refraction/radiation stress/rip currents.
- Build/run:
  - `python3 scripts/fetch_wave_forecast.py --config configs/sources/wellington-coast-forecast.yaml`
  - `python3 scripts/build_coastal_mask.py --config configs/sources/linz-topo-wellington-coast.yaml`
  - `python3 scripts/build_gebco_depth.py --config configs/sources/bathymetry-wellington-coast.yaml`
  - `python3 scripts/run_nested2d_model.py --site-config configs/sites/wellington-coast.yaml --run-id wellington-coast-001 --interval-minutes 60`

The regional run is now rebuilt from the macro 2D flow using coastline-aware
projection. It is a 500 m pilot: 10 m local detail still works on demand
inside selected boxes using the same detail + aerial/rock pipeline, but the
parent bathymetry is coarse (GEBCO) and the macro forcing is still coarse;
the next step is a Cook Strait regional nest between the NZ macro and these
coast grids.

Makara parent-aligned rebuild command:

`python3 scripts/run_makara_model.py --site-config configs/sites/makara-beach.yaml --forecast data/raw/forecast/makara-open-meteo.json --run-id makara-wave-001 --interval-minutes 60 --parent-run wellington-coast-001`

The on-demand 2D viewport grids also run the same coastline-aware projection
when a fixed local run covers their grid (e.g. the 500 m / 250 m dynamic
layers above Makara use `wellington-coast-001` as parent), so zooming across
Wellington Coast → dynamic grid → Makara Beach remains consistent while flow
still turns around the local coastline.
