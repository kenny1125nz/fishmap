# Fishmap

Hobby prototype of a forecast-driven fishing simulator for Wellington Harbour and
Makara Beach. The product output is a **likelihood of fish presence** for a
species, area, and time window, with confidence and no-data masks.

Current simulation is an independent component; its outputs feed derived
physical features and then the fish model. The first viewer is a minimal 2D
inspection UI, and the data contracts keep vertical layers so a 3D viewer can be
added later.

See [docs/architecture.md](docs/architecture.md) for component relations and
boundaries, and [idea.md](idea.md) for the concept and modelling plan.

## Status

Step 0: synthetic vertical slice only.

- Synthetic current field → derived speed/vorticity → demo presence likelihood.
- Thin FastAPI query layer and a dependency-free canvas viewer.
- No real bathymetry, weather, tides, or hydrodynamic solver yet.
- Everything in the demo is labelled `synthetic`. It is **not** real bathymetry,
  forecasts, navigation information, or fishing advice.

## Run the demo

```bash
pip install -e .
uvicorn fishmap.api.app:app --reload
```

Then open <http://127.0.0.1:8000>. If you do not want to install the package:

```bash
PYTHONPATH=src uvicorn fishmap.api.app:app --reload
```

API endpoints:

- `GET /api/runs`
- `GET /api/runs/{run_id}`
- `GET /api/runs/{run_id}/slice?variable=presence&species=kahawai&time_index=0&sigma_index=0&include_vectors=true`
- `GET /api/runs/{run_id}/point?x=...&y=...&species=kahawai&time_index=0`
- `GET /api/runs/{run_id}/profile?variable=presence&species=kahawai&x=...&y=...&time_index=0`

## Static site (Cloudflare Pages)

The viewer can run without the Python backend by reading precomputed data.
This follows the offline-compute / online-serving split in the architecture.

```bash
python scripts/export_static.py
python -m http.server 8766 --directory dist   # preview at http://127.0.0.1:8766
```

Auto-deploy uses a local git hook, not GitHub Actions, so no Cloudflare
secrets are stored in GitHub. Enable it once per clone:

```bash
git config core.hooksPath .githooks
```

After that, pushing `main` runs `.githooks/pre-push`, which exports the static
site and deploys it to the `fishmap` Cloudflare Pages project using your local
`wrangler` login. Deploys only happen from a clone where the hook is enabled. If
a deploy fails, the push is aborted; use `git push --no-verify` to bypass it.

To deploy manually:

```bash
./scripts/deploy_pages.sh
```

The static export writes compact JSON bundles under `dist/data/` (time + species
bundles are loaded lazily) and copies the same viewer files. `dist/` is
gitignored.

## Tests

The project deliberately keeps tests minimal; see the testing section in
`docs/architecture.md`.

```bash
pytest
```

## Layout

- `src/fishmap/contracts/` — shared grid, field, scenario, and run types
- `src/fishmap/config.py` — site config loader
- `src/fishmap/hydro/` — synthetic current field for Step 0
- `src/fishmap/features/` — derived physical features
- `src/fishmap/fish/` — demo presence model
- `src/fishmap/pipeline/` — demo run assembly
- `src/fishmap/publish/` — static site export for hosting
- `src/fishmap/query/` — slice/profile/point resolution
- `src/fishmap/api/` — HTTP service
- `configs/sites/` — site configuration
- `web/` — minimal 2D viewer
- `tests/` — smoke checks only
- `data/` — local artifacts (gitignored)
