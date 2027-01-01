#!/usr/bin/env python3
"""Build a depth grid for the Wellington Harbour simulation grid.

Primary source: GWRC Rule 202A Harbour depth raster layer (ArcGIS MapServer
layer 111), sampled at water-cell centres using the MapServer identify
operation. This is a detailed harbour bathymetry raster (roughly 10 m pixels).

Fallback / gap fill: depth contour polylines (0..100 m) from the GWRC-hosted
Wellington Harbour and Coast depth contours, originating from LINZ Data
Service. Contours are densified and linearly interpolated onto the grid, with
nearest-neighbour fill outside the contour hull.

Depth is positive metres below chart datum. Non-water cells are NaN.
The output grid uses the same orientation as the model: j=0 south, i=0 west.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import yaml
from PIL import Image
from scipy.interpolate import griddata

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.contracts import GridSpec  # noqa: E402
from fishmap.masks import load_water_mask  # noqa: E402

DEFAULT_CONFIG = REPO_ROOT / "configs" / "sources" / "bathymetry-wellington-harbour.yaml"
USER_AGENT = "fishmap-hobby/0.1 (local bathymetry research)"
SOURCE_CONTOUR = 1
SOURCE_RASTER = 2


class RateLimiter:
    def __init__(self, requests_per_second: float):
        self._interval = 1.0 / requests_per_second
        self._lock = threading.Lock()
        self._next_start = time.monotonic()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            sleep_for = max(0.0, self._next_start - now)
            self._next_start = max(now, self._next_start) + self._interval
        if sleep_for > 0:
            time.sleep(sleep_for)


def fetch_contours(config: dict[str, Any], grid: GridSpec, *, refresh: bool) -> dict[str, Any]:
    raw_dir = REPO_ROOT / config["raw_dir"]
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / "wellington-harbour-depth-contours.json"
    if path.exists() and not refresh:
        print(f"Using cached contours: {path}", flush=True)
        return json.loads(path.read_text(encoding="utf-8"))

    contours = config["depth_contours"]
    margin = float(contours.get("margin_m", 5000))
    min_x, min_y, max_x, max_y = grid.bounds
    bbox = {
        "xmin": min_x - margin,
        "ymin": min_y - margin,
        "xmax": max_x + margin,
        "ymax": max_y + margin,
        "spatialReference": {"wkid": 2193},
    }
    params = {
        "f": "json",
        "where": "1=1",
        "geometry": json.dumps(bbox),
        "geometryType": "esriGeometryEnvelope",
        "inSR": 2193,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "valdco,scamin,verdat,inform",
        "returnGeometry": "true",
        "outSR": 2193,
        "resultRecordCount": 2000,
    }
    print(f"Querying depth contours: {contours['query_url']}", flush=True)
    response = httpx.get(
        contours["query_url"],
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    if "error" in payload:
        raise RuntimeError(f"Contour query failed: {payload['error']}")
    if payload.get("exceededTransferLimit"):
        raise RuntimeError("Contour query exceeded transfer limit; reduce margin or paginate")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {len(payload.get('features', []))} contours -> {path}", flush=True)
    return payload


def contour_depth_grid(
    contours: dict[str, Any], grid: GridSpec, spacing_m: float
) -> tuple[np.ndarray, int]:
    points_x: list[np.ndarray] = []
    points_y: list[np.ndarray] = []
    values: list[np.ndarray] = []
    for feature in contours.get("features", []):
        attributes = feature.get("attributes") or {}
        depth = attributes.get("valdco")
        if depth is None:
            continue
        depth = float(depth)
        geometry = feature.get("geometry") or {}
        for path in geometry.get("paths", []):
            if len(path) < 2:
                continue
            arr = np.asarray(path, dtype=np.float64)
            for start, end in zip(arr[:-1], arr[1:]):
                length = float(np.hypot(*(end - start)))
                count = max(1, int(math.ceil(length / spacing_m)))
                t = np.linspace(0.0, 1.0, count, endpoint=False)
                points_x.append(start[0] + t * (end[0] - start[0]))
                points_y.append(start[1] + t * (end[1] - start[1]))
                values.append(np.full(count, depth))
            points_x.append(np.array([arr[-1, 0]]))
            points_y.append(np.array([arr[-1, 1]]))
            values.append(np.array([depth]))

    if not points_x:
        raise RuntimeError("No contour geometry found")
    px = np.concatenate(points_x)
    py = np.concatenate(points_y)
    pz = np.concatenate(values)

    # Cell centres in NZTM, j=0 south.
    x_centres = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
    y_centres = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dy
    gx, gy = np.meshgrid(x_centres, y_centres)

    linear = griddata((px, py), pz, (gx, gy), method="linear")
    nearest = griddata((px, py), pz, (gx, gy), method="nearest")
    depth = np.where(np.isfinite(linear), linear, nearest)
    depth = np.maximum(depth, 0.0).astype(np.float32)
    print(
        f"Contour interpolation: {len(pz):,} samples from {len(contours.get('features', []))} "
        f"contours, depth {float(depth.min()):.1f}..{float(depth.max()):.1f} m",
        flush=True,
    )
    return depth, len(pz)


def sampling_cells(
    grid: GridSpec, water: np.ndarray | None, extent: dict[str, float]
) -> list[tuple[int, int, float, float]]:
    cells: list[tuple[int, int, float, float]] = []
    for j in range(grid.ny):
        y = grid.y0 + (j + 0.5) * grid.dy
        if not (extent["ymin"] < y < extent["ymax"]):
            continue
        for i in range(grid.nx):
            if water is not None and not bool(water[j, i]):
                continue
            x = grid.x0 + (i + 0.5) * grid.dx
            if extent["xmin"] < x < extent["xmax"]:
                cells.append((i, j, x, y))
    return cells


def sample_raster_depth(
    config: dict[str, Any],
    grid: GridSpec,
    water: np.ndarray | None,
    *,
    refresh: bool,
) -> dict[str, float | None]:
    raw_dir = REPO_ROOT / config["raw_dir"]
    raw_dir.mkdir(parents=True, exist_ok=True)
    cache_path = raw_dir / "gwrc-harbour-depth-identify-samples.json"
    cache: dict[str, float | None] = {}
    if cache_path.exists() and not refresh:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    raster = config["depth_raster"]
    extent = raster["extent"]
    cells = sampling_cells(grid, water, extent)
    todo = [cell for cell in cells if f"{cell[0]},{cell[1]}" not in cache]
    print(
        f"Depth raster sampling (GWRC layer {raster['layer_id']}): "
        f"{len(cells)} water cells in extent, {len(cache)} cached, {len(todo)} to query",
        flush=True,
    )

    sampling = config.get("sampling", {})
    rate = float(sampling.get("requests_per_second", 10))
    concurrency = int(sampling.get("concurrency", 6))
    timeout = float(sampling.get("timeout_seconds", 30))
    max_attempts = int(sampling.get("max_attempts", 4))
    limiter = RateLimiter(rate)
    map_extent = (
        f"{extent['xmin']},{extent['ymin']},{extent['xmax']},{extent['ymax']}"
    )
    image_display = raster["image_display"]

    def worker(cell: tuple[int, int, float, float]) -> tuple[str, float | None]:
        i, j, x, y = cell
        key = f"{i},{j}"
        params = {
            "f": "json",
            "geometry": f"{x:.2f},{y:.2f}",
            "geometryType": "esriGeometryPoint",
            "sr": 2193,
            "layers": f"all:{raster['layer_id']}",
            "tolerance": 1,
            "mapExtent": map_extent,
            "imageDisplay": image_display,
            "returnGeometry": "false",
        }
        last_error = ""
        for attempt in range(1, max_attempts + 1):
            limiter.wait()
            try:
                with httpx.Client(
                    timeout=timeout, headers={"User-Agent": USER_AGENT}
                ) as client:
                    response = client.get(raster["identify_url"], params=params)
                if response.status_code == 429 or response.status_code >= 500:
                    last_error = f"HTTP {response.status_code}"
                    time.sleep(min(2**attempt, 20))
                    continue
                response.raise_for_status()
                results = response.json().get("results", [])
                if not results:
                    return key, None
                attributes = results[0].get("attributes", {})
                pixel_value = attributes.get("Pixel Value")
                if pixel_value in (None, "", "NoData"):
                    return key, None
                return key, float(str(pixel_value).replace(",", ""))
            except (httpx.HTTPError, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(min(2**attempt, 20))
        raise RuntimeError(f"identify failed for cell {key}: {last_error}")

    if todo:
        done = 0
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [executor.submit(worker, cell) for cell in todo]
            for future in as_completed(futures):
                key, value = future.result()
                cache[key] = value
                done += 1
                if done % 100 == 0 or done == len(todo):
                    elapsed = max(time.monotonic() - started, 0.001)
                    print(
                        f"  identify {done}/{len(todo)} | {done / elapsed:.1f} req/s",
                        flush=True,
                    )
                    cache_path.write_text(
                        json.dumps(cache, indent=0, sort_keys=True), encoding="utf-8"
                    )
    cache_path.write_text(
        json.dumps(cache, indent=0, sort_keys=True), encoding="utf-8"
    )
    print(f"Saved depth samples -> {cache_path}", flush=True)
    return cache


def build_depth_grid(config: dict[str, Any], *, refresh: bool = False) -> Path:
    site_config = load_site_config(REPO_ROOT / config["site_config"])
    grid = site_config.site
    water = load_water_mask(site_config.water_mask, grid)
    if water is None:
        raise RuntimeError("Water mask not found; build the water mask first")

    contours = fetch_contours(config, grid, refresh=refresh)
    contour_depth, _ = contour_depth_grid(
        contours, grid, float(config["depth_contours"].get("sample_spacing_m", 50))
    )
    samples = sample_raster_depth(config, grid, water, refresh=refresh)

    depth = contour_depth.copy()
    source = np.zeros((grid.ny, grid.nx), dtype=np.uint8)
    source[water] = SOURCE_CONTOUR

    raster_filled = 0
    raster_missing = 0
    raster_outside = int(water.sum())
    for key, value in samples.items():
        i_str, j_str = key.split(",")
        i, j = int(i_str), int(j_str)
        if not water[j, i]:
            continue
        if value is None:
            raster_missing += 1
            continue
        depth[j, i] = max(float(value), 0.0)
        source[j, i] = SOURCE_RASTER
        raster_filled += 1
        raster_outside -= 1
    raster_outside = int(water.sum()) - raster_filled - raster_missing
    depth[~water] = np.nan

    output_dir = REPO_ROOT / config["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    name = config["output_name"]
    wb = grid.wgs84_bounds
    water_depth = depth[water]

    npz_path = output_dir / f"{name}.npz"
    np.savez_compressed(
        npz_path,
        depth=depth,
        depth_source=source,
        water=water,
        nx=np.int32(grid.nx),
        ny=np.int32(grid.ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
        wgs84_bounds=np.asarray(
            [wb["south"], wb["west"], wb["north"], wb["east"]], dtype=np.float64
        ),
    )

    # North-up preview: shallow = light, deep = dark blue; land = transparent/white.
    def color_ramp(values: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
        t = np.clip((values - vmin) / max(vmax - vmin, 1e-6), 0.0, 1.0)
        # light warm -> teal -> navy
        stops = np.array(
            [
                [255, 245, 200],
                [170, 230, 220],
                [80, 180, 220],
                [30, 100, 180],
                [8, 30, 80],
            ],
            dtype=np.float64,
        )
        positions = np.linspace(0.0, 1.0, len(stops))
        rgb = np.zeros((*values.shape, 3), dtype=np.float64)
        for channel in range(3):
            rgb[..., channel] = np.interp(t, positions, stops[:, channel])
        return rgb.astype(np.uint8)

    vmin = float(np.nanmin(water_depth)) if water_depth.size else 0.0
    vmax = float(np.nanmax(water_depth)) if water_depth.size else 1.0
    north_up_depth = depth[::-1]
    north_up_water = water[::-1]
    rgb = np.full((grid.ny, grid.nx, 3), 245, dtype=np.uint8)
    rgb[north_up_water] = color_ramp(north_up_depth[north_up_water], vmin, vmax)
    image = Image.fromarray(rgb, mode="RGB")
    # Upscale for readability, nearest neighbour keeps model cells visible.
    image.resize((600, 600), Image.Resampling.NEAREST).save(
        output_dir / f"{name}.png"
    )
    image.resize((900, 900), Image.Resampling.NEAREST).save(
        output_dir / f"{name}-preview.jpg", quality=90
    )

    counts = {
        "water_cells": int(water.sum()),
        "land_cells": int((~water).sum()),
        "raster_sampled_cells": raster_filled,
        "raster_nodata_cells": raster_missing,
        "raster_outside_extent_cells": int(raster_outside),
        "contour_filled_water_cells": int(water.sum()) - raster_filled,
    }
    metadata = {
        "area_id": config["area_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "site_id": grid.site_id,
        "units": "metres below chart datum (positive down); NaN on non-water cells",
        "method": (
            "GWRC Rule 202A Harbour depth raster sampled at water-cell centres via "
            "ArcGIS identify. Gaps and cells outside the raster extent are filled by "
            "linear interpolation of depth contour polylines (nearest outside the "
            "contour hull)."
        ),
        "grid": {
            "nx": grid.nx,
            "ny": grid.ny,
            "nztm_bounds": list(grid.bounds),
            "wgs84_bounds": wb,
            "orientation": "array[j, i] with j=0 south, i=0 west; PNG is north-up",
        },
        "sources": {
            "depth_raster": config["depth_raster"],
            "depth_contours": config["depth_contours"],
        },
        "depth_source_codes": {
            "0": "non-water / no data",
            "1": "contour interpolation",
            "2": "GWRC Rule 202A Harbour depth raster (identify sample)",
        },
        "counts": counts,
        "statistics_water_metres": {
            "min": round(float(np.nanmin(water_depth)), 3),
            "max": round(float(np.nanmax(water_depth)), 3),
            "mean": round(float(np.nanmean(water_depth)), 3),
            "median": round(float(np.nanmedian(water_depth)), 3),
        },
        "files": {
            "npz": str(npz_path.relative_to(REPO_ROOT)),
            "png": str((output_dir / f"{name}.png").relative_to(REPO_ROOT)),
            "preview": str((output_dir / f"{name}-preview.jpg").relative_to(REPO_ROOT)),
            "metadata": str((output_dir / f"{name}.json").relative_to(REPO_ROOT)),
        },
    }
    (output_dir / f"{name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return npz_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--refresh", action="store_true", help="Re-query contours and re-sample raster"
    )
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    npz_path = build_depth_grid(config, refresh=args.refresh)
    data = np.load(npz_path)
    depth = data["depth"]
    water = data["water"]
    source = data["depth_source"]
    print(
        f"Depth grid: water cells {int(water.sum())} | "
        f"raster samples {int((source == SOURCE_RASTER).sum())} | "
        f"contour fill {int((source == SOURCE_CONTOUR).sum())} | "
        f"depth {float(np.nanmin(depth[water])):.1f}..{float(np.nanmax(depth[water])):.1f} m | "
        f"-> {npz_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
