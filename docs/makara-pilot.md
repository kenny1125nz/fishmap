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
