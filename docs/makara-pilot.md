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
- Model pilot (`scripts/run_makara_model.py`, run id `makara-wave-001`):
  - tide: the existing barotropic shallow-water solver using LINZ Wellington
    port tide predictions as a Makara open-coast proxy;
  - wind: 10 m wind converted to a depth-uniform 1.5% wind-drift vector;
  - waves: deep-water Stokes drift `U_s = omega * k * (Hs/2)^2` directed
    toward wave direction + 180°, linearly attenuated in <10 m water;
  - hourly outputs for 7 local days, summed into the run's `u`/`v`/`speed`
    fields. The NPZ also stores tide/wind/wave components and forcing arrays.
- Viewer: a 🗺️ area button in the left toolbar switches between Wellington
  Harbour and Makara Beach (`?run=makara-wave-001`); static export writes
  `/data/runs.json` plus `/data/runs/makara-wave-001/`.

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
- Current model: barotropic tide (LINZ Wellington proxy) + 1.5% wind drift +
  deep-water Stokes drift, hourly 7-day outputs; same pilot limitations as
  Makara (no SWAN breaking/refraction/radiation stress/rip currents yet).
- Build/run:
  - `python3 scripts/fetch_wave_forecast.py --config configs/sources/wellington-coast-forecast.yaml`
  - `python3 scripts/build_coastal_mask.py --config configs/sources/linz-topo-wellington-coast.yaml`
  - `python3 scripts/build_gebco_depth.py --config configs/sources/bathymetry-wellington-coast.yaml`
  - `python3 scripts/run_makara_model.py --site-config configs/sites/wellington-coast.yaml --forecast data/raw/forecast/wellington-coast-open-meteo.json --run-id wellington-coast-001 --spinup-hours 12 --interval-minutes 60 --dt-seconds 6`

The viewer's 🗺️ area selector lists Wellington Harbour, Makara Beach and
Wellington Coast; selecting an area reloads the page with `?run=<run_id>`.
The regional run is a 500 m pilot: 10 m local detail still works on demand
inside selected boxes using the same detail + aerial/rock pipeline, but the
parent bathymetry/currents are coarse and the wave forcing is spatially uniform.
