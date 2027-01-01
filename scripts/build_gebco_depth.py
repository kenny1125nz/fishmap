#!/usr/bin/env python3
"""Build a pilot site depth grid from GEBCO 2020 via the OpenTopoData API.

Intended as a coarse public-data fallback for areas outside the GWRC harbour
depth raster (e.g. Makara Beach). Values are clamped below a minimum water
depth on wet cells; resolution is 15 arc-seconds (~450 m), so nearshore and
reef-scale accuracy is low and must be treated as a pilot estimate.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.contracts.grid import nztm2000_to_wgs84  # noqa: E402
from fishmap.masks import load_water_mask  # noqa: E402


def _fetch_batch(
    endpoint: str, locations: list[tuple[float, float]], attempts: int = 4
) -> list[dict]:
    query = "|".join(f"{lat:.6f},{lon:.6f}" for lat, lon in locations)
    url = f"{endpoint}?locations={query}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "fishmap-hobby/0.1 (Makara GEBCO pilot)"}
    )
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("status") != "OK":
                raise RuntimeError(f"OpenTopoData error: {payload.get('error')}")
            return payload["results"]
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            if attempt == attempts:
                raise
            wait = 2.0 * attempt
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                wait = 10.0
            time.sleep(wait)
    raise RuntimeError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "configs" / "sources" / "bathymetry-makara.yaml",
    )
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    site_config = load_site_config(REPO_ROOT / config["site_config"])
    site = site_config.site
    water = load_water_mask(site_config.water_mask, site)
    if water is None:
        raise RuntimeError(f"Water mask not found: {site_config.water_mask}")
    raw_dir = REPO_ROOT / config["raw_dir"]
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / config["raw_name"]
    records: list[dict] = []
    if raw_path.exists() and not args.refresh:
        records = json.loads(raw_path.read_text(encoding="utf-8")).get("records", [])
    completed = len(records)
    water_cells = [
        (j, i)
        for j in range(site.ny)
        for i in range(site.nx)
        if bool(water[j, i])
    ]
    if completed < len(water_cells):
        batch_size = int(config.get("batch_size", 100))
        interval = 1.0 / max(float(config.get("requests_per_second", 1.0)), 0.1)
        endpoint = config["endpoint"]
        # Query in site-cell order so an interrupted run can resume by count.
        pending = water_cells[completed:]
        for start in range(0, len(pending), batch_size):
            batch = pending[start : start + batch_size]
            lat_lons = []
            for j, i in batch:
                x = site.x0 + (i + 0.5) * site.dx
                y = site.y0 + (j + 0.5) * site.dy
                lat, lon = nztm2000_to_wgs84(x, y)
                lat_lons.append((lat, lon))
            results = _fetch_batch(endpoint, lat_lons)
            if len(results) != len(batch):
                raise RuntimeError("OpenTopoData returned an unexpected result count")
            for (j, i), result in zip(batch, results):
                records.append(
                    {
                        "j": int(j),
                        "i": int(i),
                        "lat": float(result["location"]["lat"]),
                        "lon": float(result["location"]["lng"]),
                        "elevation_m": float(result["elevation"]),
                    }
                )
            raw_path.write_text(
                json.dumps(
                    {
                        "dataset": config["dataset"],
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "attribution": config.get("attribution", ""),
                        "source_url": config.get("source_url", ""),
                        "records": records,
                    },
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            print(
                f"GEBCO cells {len(records)}/{len(water_cells)}",
                flush=True,
            )
            if start + batch_size < len(pending):
                time.sleep(interval)
    depth = np.full((site.ny, site.nx), np.nan, dtype=np.float32)
    min_depth = float(config.get("min_depth_m", 1.0))
    raw_elevations = np.full((site.ny, site.nx), np.nan, dtype=np.float32)
    for record in records:
        j, i = int(record["j"]), int(record["i"])
        if not (0 <= j < site.ny and 0 <= i < site.nx):
            continue
        raw_elevations[j, i] = float(record["elevation_m"])
        # GEBCO is elevation above MSL; negative = sea depth. Coarse land/
        # intertidal cells sampled as positive are clamped to a minimum wet depth.
        depth[j, i] = max(-float(record["elevation_m"]), min_depth) if water[j, i] else np.nan
    depth = np.where(water & np.isfinite(depth), depth, np.nan).astype(np.float32)
    output_dir = REPO_ROOT / config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    name = config["output_name"]
    npz_path = output_dir / f"{name}.npz"
    np.savez_compressed(
        npz_path,
        depth=depth,
        source=(depth == min_depth).astype(np.uint8) * 0,
        nx=np.int32(site.nx),
        ny=np.int32(site.ny),
        nztm_bounds=np.asarray(site.bounds, dtype=np.float64),
    )
    metadata = {
        "area_id": config["area_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "site_id": site.site_id,
        "method": (
            "Pilot fallback bathymetry from GEBCO 2020 15-arc-second subset via "
            "OpenTopoData, sampled at wet site-cell centres; coarse and clamped "
            "to a minimum wet depth. Not for navigation or reef-scale depth."
        ),
        "dataset": config["dataset"],
        "attribution": config.get("attribution", ""),
        "source_url": config.get("source_url", ""),
        "grid": {"nx": site.nx, "ny": site.ny, "nztm_bounds": list(site.bounds)},
        "counts": {
            "water_cells": int(water.sum()),
            "sampled_cells": len(records),
            "clamped_min_depth_cells": int(np.sum(depth == min_depth)),
            "depth_min_m": round(float(np.nanmin(depth)), 2),
            "depth_max_m": round(float(np.nanmax(depth)), 2),
        },
        "file": str(npz_path.relative_to(REPO_ROOT)),
    }
    (output_dir / f"{name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"Saved depth grid {npz_path}: {metadata['counts']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
