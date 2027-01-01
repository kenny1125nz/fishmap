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
  - the fixed `makara-wave-001` dataset is retained. It was previously rebuilt
    from the now-removed Wellington Coast regional pilot via `--parent-run
    wellington-coast-001`, projected onto the 100 m Makara grid with
    coastline-aware divergence-free correction (`hydro/projection.py`);
  - Makara-local wave/wind arrays are stored as auxiliary forecast context;
  - limitation: this is a 2D reformulation, not calibrated 100 m
    hydrodynamics; local reef-scale dynamics remain in the user-selected 3D
    detail model;
  - future Makara re-generation parent handling (macro vs unified dynamic 2D
    chain) will be decided separately; the removed Wellington Coast pilot is
    no longer available as a parent.
- Viewer: there is no area-selector button anymore. Below zoom 7 the NZ macro
  run is active; from zoom 7 to 17.5 the active dataset is the on-demand 2D
  grid for the current view. At zoom 14+ all coasts use the same on-demand
  100 m local grid (96 × 96, local tide curve, cached frames) as the Makara
  pilot mechanism. The fixed Makara/Harbour runs are only auto-selected at
  maximum zoom (>=17.5) inside their bounds to provide the parent run for the
  user-selected full 10 m 3D detail. Dynamic 2D grids no longer switch to a
  fixed local run as parent; they use the macro background directly (a unified
  dynamic parent chain will be designed later). Static export writes
  `/data/runs.json`, the harbour run under `/data`, and the Makara/Macro runs
  under `/data/runs/<run_id>/`.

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

## Wellington Coast regional pilot (removed)

The former `wellington-coast-001` 500 m regional pilot (26 km × 25 km
covering Makara/Cape Terawhiti/south coast/Baring Head) has been removed. It
was initially inaccurate and its use as a runtime parent caused flow-direction
discontinuities between adjacent dynamic zoom levels. Its configs were removed
from `configs/sites/` and `configs/sources/`, and it is no longer loaded,
exported or selectable. The existing `makara-wave-001` dataset is retained;
its future re-generation parent will be specified separately.
