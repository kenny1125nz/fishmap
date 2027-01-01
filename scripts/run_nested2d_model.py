#!/usr/bin/env python3
"""Build a fixed site 2D run with coast-aware projection of the NZ macro flow.

Generic builder for a fixed site run from the same macro-forced,
coastline-aware divergence-free projection that the viewer uses for on-demand
2D grids. The Wellington Coast regional pilot was removed; Makara Beach data
is retained separately.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.masks import load_depth_grid, load_water_mask  # noqa: E402
from fishmap.query.nest2d import Nest2DService  # noqa: E402

FORECAST_DAYS = 7


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-config", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "data" / "processed" / "hydro",
    )
    parser.add_argument("--interval-minutes", type=float, default=60.0)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=REPO_ROOT / "data" / "cache" / "nest2d-build",
    )
    args = parser.parse_args()
    site_config = load_site_config(args.site_config)
    grid = site_config.site
    site_wet = load_water_mask(site_config.water_mask, grid)
    depth = load_depth_grid(site_config.depth_grid, grid)
    if site_wet is None or depth is None:
        raise RuntimeError("Site water mask and depth grid are required")

    timezone = ZoneInfo("Pacific/Auckland")
    forecast_start = datetime.combine(
        datetime.now(timezone).date(), dt_time.min, tzinfo=timezone
    )
    interval_minutes = float(args.interval_minutes)
    n_times = int(round(FORECAST_DAYS * 24 * 60 / interval_minutes)) + 1
    output_times = [
        forecast_start + timedelta(minutes=index * interval_minutes)
        for index in range(n_times)
    ]
    service = Nest2DService(cache_dir=args.cache_dir)
    ny, nx = grid.ny, grid.nx
    eta = np.zeros((n_times, ny, nx), dtype=np.float32)
    u = np.zeros((n_times, ny, nx), dtype=np.float32)
    v = np.zeros((n_times, ny, nx), dtype=np.float32)
    started = time.time()
    for t, target_time in enumerate(output_times):
        frame = service._compute_frame(
            grid, target_time, allow_static_parent=False
        )
        # Respect the site's published water mask.
        active = frame.wet & site_wet
        eta[t] = np.where(active, frame.eta, 0.0).astype(np.float32)
        u[t] = np.where(active, frame.u, 0.0).astype(np.float32)
        v[t] = np.where(active, frame.v, 0.0).astype(np.float32)
        if (t + 1) % 24 == 0 or t == n_times - 1:
            print(
                f"  nested frame {t + 1}/{n_times} ({time.time() - started:.1f} s)",
                flush=True,
            )
    speed = np.hypot(u, v).astype(np.float32)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    npz_path = output_dir / f"{args.run_id}.npz"
    np.savez_compressed(
        npz_path,
        times=np.array([value.isoformat() for value in output_times], dtype=str),
        eta=eta,
        u=u,
        v=v,
        speed=speed,
        base_u=u,
        base_v=v,
        nx=np.int32(nx),
        ny=np.int32(ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
    )
    wet = site_wet
    metadata = {
        "run_id": args.run_id,
        "generated_at": datetime.now(timezone).isoformat(),
        "scenario": {
            "mode": "forecast",
            "run_time": output_times[0].isoformat(),
            "source": "Macro-forced coast-aware divergence-free 2D projection",
        },
        "anchor": {
            "mode": "local_today",
            "timezone": "Pacific/Auckland",
            "output_start": output_times[0].isoformat(),
            "output_end": output_times[-1].isoformat(),
        },
        "model": {
            "type": "coast-aware depth-weighted divergence-free projection of macro 2D flow",
            "method": {
                "solver": "depth-weighted potential projection (no-normal coastline transport, open-boundary potential)",
                "depth_floor_m": 5.0,
                "taper_zero_m": 1.0,
                "taper_full_m": 5.0,
                "pad_cells": 4,
                "energy_restore_cap_factor": 1.6,
            },
            "limitations": [
                "not calibrated or validated against current measurements",
                "macro forcing is coarse Open-Meteo global marine sampled grid; no nearshore wave breaking/radiation-stress/rip physics",
                "pilot bathymetry uses GEBCO/Wellington coarse grids outside local site sources",
                "currents use a 5 m effective depth floor and a 1-5 m shallow taper to avoid unresolved surf-zone artifacts",
                "not for navigation or fishing advice",
            ],
        },
        "tide": {
            "port": "Open-Meteo sea_level_height_msl",
            "mean_sea_level_m": 1.1559,
            "proxy_note": "eta is nested dynamic sea-level anomaly; chart-datum heights approximate with Wellington Z0",
        },
        "grid": {
            "site_id": grid.site_id,
            "nx": nx,
            "ny": ny,
            "dx": grid.dx,
            "dy": grid.dy,
            "nztm_bounds": list(grid.bounds),
        },
        "diagnostics": {
            "frames": n_times,
            "wet_cells": int(wet.sum()),
            "speed_min_m_s": round(float(np.min(speed[:, wet])), 4),
            "speed_max_m_s": round(float(np.max(speed[:, wet])), 4),
        },
    }
    json_path = output_dir / f"{args.run_id}.json"
    json_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Saved nested 2D run: {npz_path} | {json_path}", flush=True)


if __name__ == "__main__":
    main()
