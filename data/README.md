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
