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
