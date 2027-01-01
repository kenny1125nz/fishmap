#!/usr/bin/env python3
"""Assemble viewer run `nz-macro-001` from the NZ surrounding-seas macro grid."""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.contracts.grid import nztm2000_to_wgs84  # noqa: E402
from fishmap.masks import load_depth_grid, load_water_mask  # noqa: E402
from fishmap.providers.macro import load_macro_grid, sample_macro_series  # noqa: E402

SITE_CONFIG = REPO_ROOT / "configs" / "sites" / "nz-macro.yaml"
OUTPUT_DIR = REPO_ROOT / "data" / "processed" / "hydro"
RUN_ID = "nz-macro-001"


def main() -> None:
    site_config = load_site_config(SITE_CONFIG)
    grid = site_config.site
    wet = load_water_mask(site_config.water_mask, grid)
    depth = load_depth_grid(site_config.depth_grid, grid)
    if wet is None or depth is None:
        raise RuntimeError("NZ macro water mask and depth required")
    macro = load_macro_grid()
    times = [datetime.fromisoformat(str(value)) for value in macro["times"]]
    nt = len(times)
    ny, nx = grid.ny, grid.nx
    lat_grid = np.full((ny, nx), np.nan, dtype=np.float64)
    lon_grid = np.full((ny, nx), np.nan, dtype=np.float64)
    water_cells: list[tuple[int, int]] = []
    for j in range(ny):
        for i in range(nx):
            if not wet[j, i]:
                continue
            x = grid.x0 + (i + 0.5) * grid.dx
            y = grid.y0 + (j + 0.5) * grid.dy
            lat, lon = nztm2000_to_wgs84(x, y)
            lat_grid[j, i] = lat
            lon_grid[j, i] = lon
            water_cells.append((j, i))
    print(f"Sampling macro grid at {len(water_cells)} ocean cells × {nt} times", flush=True)

    u = np.zeros((nt, ny, nx), dtype=np.float32)
    v = np.zeros((nt, ny, nx), dtype=np.float32)
    eta = np.zeros((nt, ny, nx), dtype=np.float32)
    wave_height = np.zeros((nt, ny, nx), dtype=np.float32)
    wave_period = np.zeros((nt, ny, nx), dtype=np.float32)
    wave_direction = np.zeros((nt, ny, nx), dtype=np.float32)
    sst = np.zeros((nt, ny, nx), dtype=np.float32)
    for j, i in water_cells:
        series = sample_macro_series(
            macro,
            lat=float(lat_grid[j, i]),
            lon=float(lon_grid[j, i]),
            target_times=times,
            variables=(
                "u_m_s",
                "v_m_s",
                "sea_level_m",
                "sst_c",
                "wave_height_m",
                "wave_period_s",
                "wave_direction_deg",
            ),
        )
        for t in range(nt):
            u[t, j, i] = np.nan_to_num(series["u_m_s"][t], nan=0.0)
            v[t, j, i] = np.nan_to_num(series["v_m_s"][t], nan=0.0)
            eta[t, j, i] = np.nan_to_num(series["sea_level_m"][t], nan=0.0)
            wave_height[t, j, i] = np.nan_to_num(series["wave_height_m"][t], nan=np.nan)
            wave_period[t, j, i] = np.nan_to_num(series["wave_period_s"][t], nan=np.nan)
            wave_direction[t, j, i] = np.nan_to_num(series["wave_direction_deg"][t], nan=np.nan)
            sst[t, j, i] = np.nan_to_num(series["sst_c"][t], nan=np.nan)
    speed = np.hypot(u, v).astype(np.float32)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    npz_path = OUTPUT_DIR / f"{RUN_ID}.npz"
    np.savez_compressed(
        npz_path,
        times=np.array([t.isoformat() for t in times], dtype=str),
        eta=eta,
        u=u,
        v=v,
        speed=speed,
        wave_height_m=wave_height,
        wave_period_s=wave_period,
        wave_direction_deg=wave_direction,
        sst_c=sst,
        nx=np.int32(nx),
        ny=np.int32(ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
    )
    metadata = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(),
        "scenario": {
            "mode": "forecast",
            "run_time": times[0].isoformat(),
            "source": "NZ macro pilot: Open-Meteo Marine ocean currents/sea level/waves sampled on 50 km NZ grid",
        },
        "model": {
            "type": "NZ surrounding-seas macro grid (level 0)",
            "limitations": [
                "coarse 50 km viewer grid resampled from 1 degree Open-Meteo marine points",
                "global marine model currents/sea level are a background, not a local tide/shelf model",
                "no Cook Strait / Wellington regional nest or nearshore wave transformation yet",
                "not for navigation or fishing advice",
            ],
        },
        "tide": {
            "port": "Open-Meteo sea_level_height_msl",
            "mean_sea_level_m": 1.1559,
            "attribution": macro.get("metadata", {}).get("source", {}).get("attribution", ""),
            "proxy_note": "eta is sea_level_height_msl anomaly; chart-datum tide heights approximate with Wellington Z0",
        },
        "macro_source": macro.get("metadata", {}).get("source", {}),
        "grid": {
            "site_id": grid.site_id,
            "nx": nx,
            "ny": ny,
            "dx": grid.dx,
            "dy": grid.dy,
            "nztm_bounds": list(grid.bounds),
        },
        "diagnostics": {
            "frames": nt,
            "water_cells": len(water_cells),
            "current_speed_min_m_s": round(float(np.min(speed[:, wet])), 4),
            "current_speed_max_m_s": round(float(np.max(speed[:, wet])), 4),
        },
    }
    json_path = OUTPUT_DIR / f"{RUN_ID}.json"
    json_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Saved NZ macro run: {npz_path} | {json_path}", flush=True)


if __name__ == "__main__":
    main()
