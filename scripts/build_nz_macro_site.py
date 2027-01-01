#!/usr/bin/env python3
"""Build NZ macro site water mask + coarse depth grid from GEBCO 2020."""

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
from PIL import Image

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.contracts.grid import nztm2000_to_wgs84  # noqa: E402


def _fetch(endpoint: str, points: list[tuple[float, float]], attempts: int = 5) -> list[dict]:
    query = "|".join(f"{lat:.5f},{lon:.5f}" for lat, lon in points)
    request = urllib.request.Request(
        f"{endpoint}?locations={query}",
        headers={"User-Agent": "fishmap-hobby/0.1 (NZ macro bathymetry)"},
    )
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("status") != "OK":
                raise RuntimeError(payload.get("error"))
            return payload["results"]
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            if attempt == attempts:
                raise
            wait = 10.0 if isinstance(exc, urllib.error.HTTPError) and exc.code == 429 else 2.0 * attempt
            time.sleep(wait)
    raise RuntimeError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "configs" / "sources" / "bathymetry-nz-macro.yaml",
    )
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    site = load_site_config(REPO_ROOT / config["site_config"]).site
    raw_dir = REPO_ROOT / config["raw_dir"]
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / config["raw_name"]
    records: list[dict] = []
    if raw_path.exists() and not args.refresh:
        records = json.loads(raw_path.read_text(encoding="utf-8")).get("records", [])
    cells = [(j, i) for j in range(site.ny) for i in range(site.nx)]
    completed = len(records)
    if completed < len(cells):
        batch_size = int(config.get("batch_size", 100))
        interval = 1.0 / max(float(config.get("requests_per_second", 1.0)), 0.1)
        pending = cells[completed:]
        for start in range(0, len(pending), batch_size):
            batch = pending[start : start + batch_size]
            points = []
            for j, i in batch:
                x = site.x0 + (i + 0.5) * site.dx
                y = site.y0 + (j + 0.5) * site.dy
                lat, lon = nztm2000_to_wgs84(x, y)
                points.append((lat, lon))
            results = _fetch(config["endpoint"], points)
            for (j, i), item in zip(batch, results):
                records.append(
                    {
                        "j": int(j),
                        "i": int(i),
                        "lat": float(item["location"]["lat"]),
                        "lon": float(item["location"]["lng"]),
                        "elevation_m": float(item["elevation"]),
                    }
                )
            raw_path.write_text(
                json.dumps(
                    {
                        "dataset": config["dataset"],
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "attribution": config.get("attribution", ""),
                        "records": records,
                    },
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            print(f"NZ macro GEBCO cells {len(records)}/{len(cells)}", flush=True)
            if start + batch_size < len(pending):
                time.sleep(interval)

    elevations = np.full((site.ny, site.nx), np.nan, dtype=np.float32)
    for record in records:
        j, i = int(record["j"]), int(record["i"])
        elevations[j, i] = float(record["elevation_m"])
    water = np.isfinite(elevations) & (elevations < 0.0)
    min_depth = float(config.get("min_depth_m", 10.0))
    depth = np.where(water, np.maximum(-elevations, min_depth), np.nan).astype(np.float32)

    mask_dir = REPO_ROOT / config["mask_output_dir"]
    mask_dir.mkdir(parents=True, exist_ok=True)
    mask_name = config["mask_name"]
    wb = site.wgs84_bounds
    np.savez_compressed(
        mask_dir / f"{mask_name}.npz",
        water=water,
        nx=np.int32(site.nx),
        ny=np.int32(site.ny),
        nztm_bounds=np.asarray(site.bounds, dtype=np.float64),
        wgs84_bounds=np.asarray(
            [wb["south"], wb["west"], wb["north"], wb["east"]], dtype=np.float64
        ),
    )
    Image.fromarray((water[::-1] * 255).astype(np.uint8), mode="L").save(
        mask_dir / f"{mask_name}.png"
    )
    Image.fromarray((water[::-1] * 255).astype(np.uint8), mode="L").save(
        mask_dir / f"{mask_name}-hires.png"
    )
    output_dir = REPO_ROOT / config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    depth_name = config["output_name"]
    np.savez_compressed(
        output_dir / f"{depth_name}.npz",
        depth=depth,
        nx=np.int32(site.nx),
        ny=np.int32(site.ny),
        nztm_bounds=np.asarray(site.bounds, dtype=np.float64),
    )
    metadata = {
        "area_id": config["area_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "site_id": site.site_id,
        "method": "Coarse NZ macro site mask/depth from GEBCO 2020 via OpenTopoData (50 km cells)",
        "attribution": config.get("attribution", ""),
        "grid": {"nx": site.nx, "ny": site.ny, "nztm_bounds": list(site.bounds), "wgs84_bounds": wb},
        "counts": {
            "cells_total": int(water.size),
            "water_cells": int(water.sum()),
            "land_cells": int((~water).sum()),
            "clamped_min_depth_cells": int(np.sum(water & (depth == min_depth))),
            "depth_max_m": round(float(np.nanmax(depth)), 1),
        },
    }
    (mask_dir / f"{mask_name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output_dir / f"{depth_name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"NZ macro site: {metadata['counts']} -> {mask_dir / mask_name}.npz")


if __name__ == "__main__":
    main()
