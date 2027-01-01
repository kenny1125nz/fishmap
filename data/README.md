# Data directory

Large or downloaded data is not committed. This directory is gitignored except
for this README.

Intended layout:

- `raw/` — immutable snapshots from providers (official weather/tide, bathymetry,
  structures, observations)
- `cache/` — provider/ingest caches
- `processed/` — normalized static layers
- `runs/<run_id>/` — immutable run artifacts and manifests

The Step 0 demo generates synthetic fields in memory and does not write here yet.

## LINZ aerial tiles

The viewer uses LINZ Basemaps tiles directly from the browser (Standard Access,
browser-generated dynamic key). The local cache below is kept as an offline
fallback.

Wellington Harbour aerial tiles are fetched from LINZ Basemaps (the same
official layer Sea Map uses) into:

```text
data/raw/linz/aerial/
├── {z}/{x}/{y}.webp
├── manifest.json
└── ATTRIBUTION.txt
```

Fetch or resume:

```bash
python scripts/fetch_linz_aerial.py
```

Configuration: `configs/sources/linz-aerial-wellington-harbour.yaml`.

Attribution: © LINZ CC BY 4.0; Imagery Basemap contributors. Imagery dates vary
by tile. Not for navigation.

## Chart and water mask

The refined water mask uses LINZ Basemaps Topographic vector tiles (`coastline`
land polygons) as its primary source, with Chart NZ 4633 Wellington Harbour
(LINZ Data Service layer 51305, the chart layer Sea Map loads) retained for
intertidal fractions and comparison. Both are fetched at Web Mercator zoom 14:

```text
data/raw/linz/charts/nz4633/{z}/{x}/{y}.png
data/raw/linz/charts/nz4633/manifest.json
data/raw/linz/charts/nz4633/ATTRIBUTION.txt

data/raw/linz/topographic/wellington-harbour/{z}/{x}/{y}.pbf
data/raw/linz/topographic/wellington-harbour/manifest.json
data/raw/linz/topographic/wellington-harbour/ATTRIBUTION.txt

data/processed/masks/
├── wellington-harbour-water-mask.npz      # grid-aligned arrays
├── wellington-harbour-water-mask.png      # north-up binary mask for inspection
├── wellington-harbour-water-mask-hires.png # zoom-14 coastline mask, clips the UI overlay
├── wellington-harbour-water-mask.json     # metadata / thresholds / attribution
└── wellington-harbour-water-mask-preview.jpg
```

Build or rebuild:

```bash
python scripts/build_water_mask.py
```

Chart attribution: © LINZ CC BY 4.0. Chart data does not replace official
nautical charts and must not be used for navigation.

## Depth grid

First-pass depth on the 100 × 100 site grid:

```text
data/raw/bathymetry/wellington-harbour-depth-contours.json
data/raw/bathymetry/gwrc-harbour-depth-identify-samples.json

data/processed/depth/
├── wellington-harbour-depth.npz      # depth (m, positive down), depth_source, water, grid metadata
├── wellington-harbour-depth.png      # north-up colour preview
├── wellington-harbour-depth-preview.jpg
└── wellington-harbour-depth.json     # sources, attribution, counts, statistics
```

Build or rebuild:

```bash
python scripts/build_depth_grid.py
```

Primary source is the GWRC Rule 202A Harbour depth raster (ArcGIS MapServer layer
111) sampled at water-cell centres; gaps use linearly interpolated LINZ/GWRC
depth contours. Depth is positive metres below chart datum; non-water cells are
NaN. Not for navigation. Verify terms before redistribution.

## Tide current model

Official LINZ Wellington daily tide prediction tables (2026–2027) are cached
under `data/raw/tides/`. Running `python scripts/run_tide_model.py` produces:

```text
data/processed/hydro/
├── wellington-tide-001.npz          # times, eta, u, v, speed (nt, ny, nx)
├── wellington-tide-001.json         # scenario, model params, diagnostics, limitations
└── wellington-tide-001-max-speed.png
```

The run currently covers a week: 2027-01-01 00:00 to 2027-01-08 00:00 NZDT,
after a 48 h spin-up. Output times are 15-minute steps for 1 Jan (96 frames),
then 3-hourly for the remaining days (49 frames) — 145 output times total. The
site config `hydro_run` points at the JSON metadata; the pipeline loads the
companion `.npz` and uses the modelled barotropic currents instead of the
synthetic field. Fields are 2D depth-averaged and broadcast to all sigma layers;
the static export stores them once per time step (`uniform_sigma: true`) to keep
the page light. Tide predictions: © LINZ CC BY 4.0. Not for navigation.
