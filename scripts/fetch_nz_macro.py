#!/usr/bin/env python3
"""Fetch a coarse New Zealand surrounding-seas macro ocean/current/wave grid.

This is the top level of the coastal hierarchy: large ~1 degree cells around
New Zealand sampled every 6 hours from the public Open-Meteo Marine API.
Downscaled Cook Strait / Wellington coastal models should take their background
current/sea-level/wave conditions from this macro layer before adding local
tide, wind, wave transformation and 10 m reef detail.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT  # noqa: E402

DEFAULT_CONFIG = REPO_ROOT / "configs" / "sources" / "nz-macro-forecast.yaml"


def _fetch_points(
    config: dict[str, Any],
    points: list[tuple[float, float]],
) -> list[dict[str, Any]]:
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in points),
        "longitude": ",".join(f"{lon:.4f}" for _, lon in points),
        "hourly": ",".join(config["variables"]),
        "forecast_days": str(int(config.get("forecast_days", 7))),
        "timezone": config.get("timezone", "Pacific/Auckland"),
    }
    url = f"{config['marine_url']}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "fishmap-hobby/0.1 (NZ macro ocean grid)"}
    )
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict):
                payload = [payload]
            if len(payload) != len(points):
                raise RuntimeError(
                    f"Open-Meteo returned {len(payload)} points for {len(points)} requests"
                )
            return payload
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            if attempt == 5:
                raise
            wait = 2.0 * attempt
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                wait = 10.0
            time.sleep(wait)
    raise RuntimeError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))

    lats = np.arange(
        float(config["latitude_min"]),
        float(config["latitude_max"]) + 0.5 * float(config["latitude_step"]),
        float(config["latitude_step"]),
    )
    lons = np.arange(
        float(config["longitude_min"]),
        float(config["longitude_max"]) + 0.5 * float(config["longitude_step"]),
        float(config["longitude_step"]),
    )
    ny, nx = len(lats), len(lons)
    points = [(float(lat), float(lon)) for lat in lats for lon in lons]
    batch_size = int(config.get("batch_size", 40))
    print(
        f"NZ macro grid {config['macro_id']}: {ny}×{nx}={len(points)} points | "
        f"lat {lats[0]:.2f}..{lats[-1]:.2f}, lon {lons[0]:.2f}..{lons[-1]:.2f}",
        flush=True,
    )

    results: list[dict[str, Any] | None] = [None] * len(points)
    for start in range(0, len(points), batch_size):
        batch = points[start : start + batch_size]
        batch_result = _fetch_points(config, batch)
        for offset, item in enumerate(batch_result):
            results[start + offset] = item
        print(f"  fetched {min(start + batch_size, len(points))}/{len(points)}", flush=True)
        if start + batch_size < len(points):
            time.sleep(0.35)

    first = results[0]
    if first is None:
        raise RuntimeError("No macro points returned")
    hourly_units = first.get("hourly_units", {})
    hourly_time = first["hourly"]["time"]
    interval_hours = int(config.get("sample_interval_hours", 6))
    step = max(1, interval_hours)
    if step % 1 != 0:
        raise ValueError("sample_interval_hours must be an integer")
    # API is hourly; sample at the requested cadence.
    sample_indices = list(range(0, len(hourly_time), step))
    times = [hourly_time[index] for index in sample_indices]
    nt = len(times)

    def empty(shape: tuple[int, ...]) -> np.ndarray:
        return np.full(shape, np.nan, dtype=np.float32)

    arrays: dict[str, np.ndarray] = {
        "current_speed_m_s": empty((nt, ny, nx)),
        "current_direction_deg": empty((nt, ny, nx)),
        "u_m_s": empty((nt, ny, nx)),
        "v_m_s": empty((nt, ny, nx)),
        "sea_level_m": empty((nt, ny, nx)),
        "sst_c": empty((nt, ny, nx)),
        "wave_height_m": empty((nt, ny, nx)),
        "wave_period_s": empty((nt, ny, nx)),
        "wave_direction_deg": empty((nt, ny, nx)),
    }
    speed_scale = 1.0 / 3.6 if "km/h" in str(hourly_units.get("ocean_current_velocity", "")) else 1.0
    for point_index, result in enumerate(results):
        if result is None:
            continue
        row, col = divmod(point_index, nx)
        hourly = result.get("hourly", {})
        for t_index, source_index in enumerate(sample_indices):
            def value(key: str) -> float:
                raw = hourly.get(key, [None] * len(hourly_time))[source_index]
                return float(raw) if raw is not None else float("nan")

            speed_kmh = value("ocean_current_velocity")
            direction = value("ocean_current_direction")
            speed = speed_kmh * speed_scale
            arrays["current_speed_m_s"][t_index, row, col] = speed
            arrays["current_direction_deg"][t_index, row, col] = direction
            if np.isfinite(speed) and np.isfinite(direction):
                # Open-Meteo direction convention: clockwise from north. Treat
                # as "toward" for the pilot macro vector components.
                radians = math.radians(direction)
                arrays["u_m_s"][t_index, row, col] = speed * math.sin(radians)
                arrays["v_m_s"][t_index, row, col] = speed * math.cos(radians)
            arrays["sea_level_m"][t_index, row, col] = value("sea_level_height_msl")
            arrays["sst_c"][t_index, row, col] = value("sea_surface_temperature")
            arrays["wave_height_m"][t_index, row, col] = value("wave_height")
            arrays["wave_period_s"][t_index, row, col] = value("wave_period")
            arrays["wave_direction_deg"][t_index, row, col] = value("wave_direction")

    output_dir = REPO_ROOT / config.get("output_dir", "data/processed/macro")
    output_dir.mkdir(parents=True, exist_ok=True)
    name = config.get("output_name", config["macro_id"])
    npz_path = output_dir / f"{name}.npz"
    np.savez_compressed(
        npz_path,
        lat=lats.astype(np.float32),
        lon=lons.astype(np.float32),
        times=np.array(times, dtype=str),
        **arrays,
    )
    valid_current = np.isfinite(arrays["current_speed_m_s"])
    metadata = {
        "macro_id": config["macro_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "grid": {
            "lat_min": float(lats[0]),
            "lat_max": float(lats[-1]),
            "lat_step": float(config["latitude_step"]),
            "lon_min": float(lons[0]),
            "lon_max": float(lons[-1]),
            "lon_step": float(config["longitude_step"]),
            "ny": ny,
            "nx": nx,
            "cell_spacing_km": "~85-110 km (1 degree)",
        },
        "time": {
            "count": nt,
            "first": times[0],
            "last": times[-1],
            "interval_hours": interval_hours,
            "timezone": config.get("timezone", "Pacific/Auckland"),
        },
        "variables": {
            "current_speed_m_s": "ocean_current_velocity converted from km/h to m/s",
            "current_direction_deg": "raw Open-Meteo direction (clockwise from north, treated as toward in u/v)",
            "u_m_s": "eastward macro current = speed * sin(direction)",
            "v_m_s": "northward macro current = speed * cos(direction)",
            "sea_level_m": "sea_level_height_msl",
            "sst_c": "sea_surface_temperature",
            "wave_height_m": "wave_height",
            "wave_period_s": "wave_period",
            "wave_direction_deg": "wave_direction",
        },
        "counts": {
            "points_total": len(points),
            "points_valid_first_time": int(valid_current[0].sum()),
            "points_valid_any_time": int(valid_current.any(axis=0).sum()),
            "current_min_m_s": round(float(np.nanmin(arrays["current_speed_m_s"])), 4),
            "current_max_m_s": round(float(np.nanmax(arrays["current_speed_m_s"])), 4),
        },
        "source": {
            "provider": "Open-Meteo Marine API",
            "url": config["marine_url"],
            "attribution": config.get("attribution", ""),
            "source_url": config.get("source_url", ""),
            "horiz_resolution_note": "Global marine model sampled at 1 degree grid points; not a 1 degree native model",
            "sampled_at": datetime.now(timezone.utc).isoformat(),
        },
        "limitations": [
            "coarse macro background only; not for navigation",
            "current direction convention should be validated against Cook Strait observations",
            "downscaled regional models must add local tide, shelf/coast geometry and wave-current transformations",
            "6-hourly sampling is intentionally coarse for the macro layer",
        ],
        "file": str(npz_path.relative_to(REPO_ROOT)),
    }
    json_path = output_dir / f"{name}.json"
    json_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Saved NZ macro grid: {npz_path} | {json_path}")
    print(f"Counts: {metadata['counts']}")


if __name__ == "__main__":
    main()
