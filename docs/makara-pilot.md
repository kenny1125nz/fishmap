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
    (`wellington-coast-001`, itself rebuilt from the macro-driven dynamic 2D
    nest chain) is sampled as parent elevation/velocity and drives a one-way
    nested 2D depth-averaged shallow-water solve on the 100 m Makara grid;
  - stability/correspondence: the solve uses balanced-parent continuity
    (prescribed parent transport divergence treated as background source/sink)
    plus parent restoring (600 s velocity, 30 s elevation). This keeps the
    Makara field spatially structured around headlands/bays without the
    blow-up caused by forcing raw uniform parent drift into continuity;
  - shallow surf-zone taper: depth-averaged currents are smoothly tapered to
    zero below 2 m and reach full strength by 12 m, suppressing the
    unrealistic high-speed orange band that the prototype otherwise produced
    in 1–5 m cells without wave-breaking/friction physics;
  - hourly outputs for 7 local days. Makara-local wave/wind arrays are still
    stored as auxiliary forecast context, but do not alter the parent-forced
    currents until nearshore wave physics is implemented;
  - limitation: this is a 2D nested reformulation of the parent field, not
    calibrated 100 m hydrodynamics; local reef-scale dynamics remain in the
    user-selected 10 m 3D detail model.
- Viewer: there is no area-selector button anymore. The active dataset follows
  map zoom and pan: NZ macro at low zoom, Wellington Coast from zoom 8 inside
  its bounds, Wellington Harbour from zoom 10, and Makara Beach from zoom 11
  where it is the finer grid. Static export writes `/data/runs.json`, the
  harbour run under `/data`, and pilot runs under `/data/runs/<run_id>/`.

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
- Current model: rebuilt with `scripts/run_nested2d_model.py` from the same
  macro-driven dynamic 2D shallow-water nest chain used by the viewer (instead
  of a uniform macro point + wind/Stokes drift field); hourly 7-day outputs
  with spatially varying currents around the coast. Still a pilot without SWAN
  breaking/refraction/radiation stress/rip currents.
- Build/run:
  - `python3 scripts/fetch_wave_forecast.py --config configs/sources/wellington-coast-forecast.yaml`
  - `python3 scripts/build_coastal_mask.py --config configs/sources/linz-topo-wellington-coast.yaml`
  - `python3 scripts/build_gebco_depth.py --config configs/sources/bathymetry-wellington-coast.yaml`
  - `python3 scripts/run_nested2d_model.py --site-config configs/sites/wellington-coast.yaml --run-id wellington-coast-001 --interval-minutes 60`

The regional run is now rebuilt from the dynamic nested 2D shallow-water
chain. It is a 500 m pilot: 10 m local detail still works on demand inside
selected boxes using the same detail + aerial/rock pipeline, but the parent
bathymetry is coarse (GEBCO) and the macro forcing is still coarse; the next
step is a Cook Strait regional nest between the NZ macro and these coast
grids.

Makara parent-aligned rebuild command:

`python3 scripts/run_makara_model.py --site-config configs/sites/makara-beach.yaml --forecast data/raw/forecast/makara-open-meteo.json --run-id makara-wave-001 --interval-minutes 60 --parent-run wellington-coast-001`

The on-demand 2D viewport nests also run the same balanced nested solver when
a fixed local run covers their grid (e.g. the 500 m / 250 m dynamic layers
above Makara use `wellington-coast-001` as parent), so zooming across
Wellington Coast → dynamic nest → Makara Beach remains consistent while still
showing local spatial structure.
