#!/usr/bin/env python3
"""Build a refined water mask for the sim grid from LINZ map data.

Primary source: LINZ Basemaps Topographic vector tiles, ``coastline`` layer
(land polygons), rasterised at Web Mercator zoom 14. A cell is water when a
majority of its area is outside the coastline polygons.

Diagnostic / fallback source: Chart NZ 4633 Wellington Harbour (LINZ Data
Service layer 51305), using the same Koordinates tile layer that Sea Map loads.
Chart pixels are classified as:
  - water: tinted water (light blue / shallow cyan) or opaque white deep water
  - intertidal: green drying areas
  - other: land, urban fill, and chart markings over land
  - nodata: transparent areas outside the chart coverage

The output mask is aligned to the site grid (j=0 is south, i=0 is west) and is
also saved as north-up PNGs for inspection. LINZ data: CC BY 4.0. The chart is
not for navigation.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import mapbox_vector_tile
import numpy as np
import yaml
from PIL import Image, ImageDraw

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402
from fishmap.contracts import GridSpec  # noqa: E402

DEFAULT_CONFIG = REPO_ROOT / "configs" / "sources" / "linz-chart-wellington-harbour.yaml"
USER_AGENT = "fishmap-hobby/0.1 (local chart water-mask research)"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _redact(text: str) -> str:
    return re.sub(r"((?:key|api)=)[^/;\s&]+", r"\1<redacted>", text)


def new_standard_api_key() -> str:
    """Generate a LINZ Basemaps Standard Access dynamic key (valid 30 days)."""
    timestamp_ms = int(time.time() * 1000)
    time_part = []
    for _ in range(10):
        time_part.append(_CROCKFORD[timestamp_ms % 32])
        timestamp_ms //= 32
    random_part = "".join(secrets.choice(_CROCKFORD) for _ in range(16))
    return ("c" + "".join(reversed(time_part)) + random_part).lower()


def lon_to_tile_x(lon: float, zoom: int) -> int:
    return math.floor((lon + 180.0) / 360.0 * (2**zoom))


def lat_to_tile_y(lat: float, zoom: int) -> int:
    lat_rad = math.radians(lat)
    return math.floor(
        (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2**zoom)
    )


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


def is_valid_png(path: Path) -> bool:
    try:
        return path.read_bytes()[:8] == PNG_MAGIC
    except OSError:
        return False


def tile_bounds(grid: GridSpec, zoom: int) -> dict[str, int | float]:
    bounds = grid.wgs84_bounds
    x_min = lon_to_tile_x(bounds["west"], zoom)
    x_max = lon_to_tile_x(bounds["east"], zoom)
    y_min = lat_to_tile_y(bounds["north"], zoom)
    y_max = lat_to_tile_y(bounds["south"], zoom)
    return {
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
        "count": (x_max - x_min + 1) * (y_max - y_min + 1),
    }


def fetch_one(
    client: httpx.Client,
    limiter: RateLimiter,
    url: str,
    dest: Path,
    max_attempts: int,
) -> tuple[str, str]:
    last_error = "unknown error"
    for attempt in range(1, max_attempts + 1):
        limiter.wait()
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            last_error = _redact(f"{type(exc).__name__}: {exc}")
            time.sleep(min(2**attempt, 20))
            continue

        if response.status_code == 200 and response.content[:8] == PNG_MAGIC:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(response.content)
            tmp.replace(dest)
            return "ok", ""
        if response.status_code == 404:
            return "missing", "404"
        if response.status_code == 429:
            retry_after = response.headers.get("retry-after")
            time.sleep(float(retry_after) if retry_after else min(15 * attempt, 60))
            last_error = "429 rate limited"
            continue
        if response.status_code >= 500:
            last_error = f"HTTP {response.status_code}"
            time.sleep(min(2**attempt, 20))
            continue
        return "failed", f"HTTP {response.status_code}: {response.text[:160]}"
    return "failed", last_error


def download_chart_tiles(
    config: dict[str, Any], grid: GridSpec, *, force: bool = False
) -> tuple[int, dict[str, int | float], list[str]]:
    source = config["source"]
    zoom = int(source["zoom"])
    output_dir = REPO_ROOT / config["chart_output_dir"]
    download = config.get("download", {})
    rate = float(download.get("requests_per_second", 8))
    concurrency = int(download.get("concurrency", 6))
    timeout = float(download.get("timeout_seconds", 30))
    max_attempts = int(download.get("max_attempts", 4))

    bounds = tile_bounds(grid, zoom)
    x_min, x_max = int(bounds["x_min"]), int(bounds["x_max"])
    y_min, y_max = int(bounds["y_min"]), int(bounds["y_max"])
    pending = []
    existing = 0
    for x in range(x_min, x_max + 1):
        for y in range(y_min, y_max + 1):
            dest = output_dir / str(zoom) / str(x) / f"{y}.{source['format']}"
            if not force and is_valid_png(dest):
                existing += 1
            else:
                pending.append((x, y))

    print(
        f"Chart {source['chart']} (layer {source['layer_id']}, z{zoom}): "
        f"x {x_min}-{x_max}, y {y_min}-{y_max}, {bounds['count']} tiles | "
        f"existing {existing}, to fetch {len(pending)}",
        flush=True,
    )
    if pending:
        limiter = RateLimiter(rate)
        headers = {"User-Agent": USER_AGENT, "Accept": "image/png"}
        url_template = source["url_template"]

        def worker(x: int, y: int) -> tuple[int, int, str, str]:
            url = url_template.format(z=zoom, x=x, y=y)
            dest = output_dir / str(zoom) / str(x) / f"{y}.{source['format']}"
            with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
                status, message = fetch_one(client, limiter, url, dest, max_attempts)
            return x, y, status, message

        failures: list[str] = []
        done = 0
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [executor.submit(worker, x, y) for x, y in pending]
            for future in as_completed(futures):
                x, y, status, message = future.result()
                done += 1
                if status != "ok":
                    failures.append(f"{zoom}/{x}/{y}: {message}")
                if done % 25 == 0 or done == len(pending):
                    print(f"  charts {done}/{len(pending)} fetched", flush=True)
        if failures:
            raise RuntimeError(
                "Some chart tiles failed to download:\n" + "\n".join(failures[:20])
            )

    missing = [
        f"{zoom}/{x}/{y}"
        for x in range(x_min, x_max + 1)
        for y in range(y_min, y_max + 1)
        if not is_valid_png(output_dir / str(zoom) / str(x) / f"{y}.{source['format']}")
    ]
    if missing:
        raise RuntimeError(f"Missing chart tiles after download: {missing[:10]}")

    manifest = {
        "area_id": config["area_id"],
        "source": source,
        "zoom": zoom,
        "tile_bounds": bounds,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "local_dir": config["chart_output_dir"],
        "layout": "{z}/{x}/{y}.png",
        "license": source["license"],
        "attribution": source["attribution"],
        "attribution_urls": source["attribution_urls"],
        "warning": source.get("warning", ""),
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output_dir / "ATTRIBUTION.txt").write_text(
        f"{source['chart']} (LINZ Data Service layer {source['layer_id']})\n"
        f"{source['attribution']}\n"
        + "\n".join(source["attribution_urls"])
        + "\n\n"
        + source.get("warning", "")
        + "\nTiles use the Koordinates layer URL embedded in seamap.co.nz's public "
        "tile layer for Chart NZ 4633.\n",
        encoding="utf-8",
    )
    return zoom, bounds, missing


def fetch_pbf_one(
    client: httpx.Client,
    limiter: RateLimiter,
    url: str,
    dest: Path,
    max_attempts: int,
) -> tuple[str, str]:
    last_error = "unknown error"
    for attempt in range(1, max_attempts + 1):
        limiter.wait()
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            last_error = _redact(f"{type(exc).__name__}: {exc}")
            time.sleep(min(2**attempt, 20))
            continue

        body = response.content
        if (
            response.status_code == 200
            and body
            and not body.startswith(b"{")
            and not body.startswith(b"<")
        ):
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(body)
            tmp.replace(dest)
            return "ok", ""
        if response.status_code == 404:
            return "missing", "404"
        if response.status_code == 429:
            retry_after = response.headers.get("retry-after")
            time.sleep(float(retry_after) if retry_after else min(15 * attempt, 60))
            last_error = "429 rate limited"
            continue
        if response.status_code >= 500:
            last_error = f"HTTP {response.status_code}"
            time.sleep(min(2**attempt, 20))
            continue
        return "failed", _redact(f"HTTP {response.status_code}: {response.text[:160]}")
    return "failed", last_error


def download_topo_tiles(
    config: dict[str, Any],
    grid: GridSpec,
    *,
    api_key: str,
    force: bool = False,
) -> tuple[int, dict[str, Any]]:
    topo = config["topo"]
    zoom = int(topo["zoom"])
    output_dir = REPO_ROOT / topo["output_dir"]
    download = config.get("download", {})
    rate = float(download.get("requests_per_second", 8))
    concurrency = int(download.get("concurrency", 6))
    timeout = float(download.get("timeout_seconds", 30))
    max_attempts = int(download.get("max_attempts", 4))

    bounds = tile_bounds(grid, zoom)
    x_min, x_max = int(bounds["x_min"]), int(bounds["x_max"])
    y_min, y_max = int(bounds["y_min"]), int(bounds["y_max"])
    pending = []
    existing = 0
    for x in range(x_min, x_max + 1):
        for y in range(y_min, y_max + 1):
            dest = output_dir / str(zoom) / str(x) / f"{y}.{topo['format']}"
            if not force and dest.exists() and dest.stat().st_size > 0:
                existing += 1
            else:
                pending.append((x, y))

    print(
        f"LINZ Topographic vector ({topo['layer']}, z{zoom}): "
        f"{bounds['count']} tiles | existing {existing}, to fetch {len(pending)}",
        flush=True,
    )
    if pending:
        limiter = RateLimiter(rate)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/x-protobuf"}
        url_base = topo["base_url"].rstrip("/")

        def worker(x: int, y: int) -> tuple[int, int, str, str]:
            url = f"{url_base}/{zoom}/{x}/{y}.{topo['format']}?api={api_key}"
            dest = output_dir / str(zoom) / str(x) / f"{y}.{topo['format']}"
            with httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client:
                status, message = fetch_pbf_one(client, limiter, url, dest, max_attempts)
            return x, y, status, message

        failures: list[str] = []
        done = 0
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [executor.submit(worker, x, y) for x, y in pending]
            for future in as_completed(futures):
                x, y, status, message = future.result()
                done += 1
                if status != "ok":
                    failures.append(f"{zoom}/{x}/{y}: {message}")
                if done % 25 == 0 or done == len(pending):
                    print(f"  topo {done}/{len(pending)} fetched", flush=True)
        if failures:
            raise RuntimeError(
                "Some topographic tiles failed to download:\n" + "\n".join(failures[:20])
            )

    missing = [
        f"{zoom}/{x}/{y}"
        for x in range(x_min, x_max + 1)
        for y in range(y_min, y_max + 1)
        if not (output_dir / str(zoom) / str(x) / f"{y}.{topo['format']}").exists()
    ]
    if missing:
        raise RuntimeError(f"Missing topographic tiles after download: {missing[:10]}")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "area_id": config["area_id"],
        "source": topo,
        "zoom": zoom,
        "tile_bounds": bounds,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "local_dir": topo["output_dir"],
        "layout": "{z}/{x}/{y}.pbf",
        "attribution": topo["attribution"],
        "attribution_url": topo["attribution_url"],
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output_dir / "ATTRIBUTION.txt").write_text(
        f"{topo['name']} - {topo['layer']} layer\n"
        f"{topo['attribution']}\n{topo['attribution_url']}\n",
        encoding="utf-8",
    )
    return zoom, bounds


def build_topo_land_mask(
    config: dict[str, Any], grid: GridSpec, zoom: int, bounds: dict[str, Any]
) -> np.ndarray:
    """Rasterise LINZ Topographic coastline (land) polygons onto the grid bbox.

    Returns a north-up boolean array where True is land. Polygon coordinates
    are decoded with y increasing downwards (matching MVT screen coordinates).
    """
    topo = config["topo"]
    output_dir = REPO_ROOT / topo["output_dir"]
    wb = grid.wgs84_bounds
    world_px = 256.0 * (2**zoom)
    x_west = (wb["west"] + 180.0) / 360.0 * world_px
    x_east = (wb["east"] + 180.0) / 360.0 * world_px

    def lat_to_world_y(lat: float) -> float:
        lat_rad = math.radians(lat)
        return (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * world_px

    y_north = lat_to_world_y(wb["north"])
    y_south = lat_to_world_y(wb["south"])
    width = max(1, int(round(x_east - x_west)))
    height = max(1, int(round(y_south - y_north)))
    land = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(land)

    for tile_x in range(int(bounds["x_min"]), int(bounds["x_max"]) + 1):
        for tile_y in range(int(bounds["y_min"]), int(bounds["y_max"]) + 1):
            path = output_dir / str(zoom) / str(tile_x) / f"{tile_y}.{topo['format']}"
            data = mapbox_vector_tile.decode(
                path.read_bytes(), default_options={"y_coord_down": True}
            )
            layer = data.get(topo.get("layer", "coastline"))
            if not layer:
                continue
            extent = float(layer.get("extent", 4096))

            def to_raster(ring: list[list[float]]) -> list[tuple[float, float]]:
                points = []
                for px, py in ring:
                    wx = (tile_x + px / extent) * 256.0
                    wy = (tile_y + py / extent) * 256.0
                    points.append(
                        (
                            (wx - x_west) * width / (x_east - x_west),
                            (wy - y_north) * height / (y_south - y_north),
                        )
                    )
                return points

            for feature in layer.get("features", []):
                geometry = feature.get("geometry", {})
                geometry_type = geometry.get("type")
                coordinates = geometry.get("coordinates", [])
                polygons = (
                    [coordinates]
                    if geometry_type == "Polygon"
                    else coordinates
                    if geometry_type == "MultiPolygon"
                    else []
                )
                for rings in polygons:
                    if not rings:
                        continue
                    exterior = to_raster(rings[0])
                    if len(exterior) >= 3:
                        draw.polygon(exterior, fill=255)
                    for hole in rings[1:]:
                        hole_points = to_raster(hole)
                        if len(hole_points) >= 3:
                            draw.polygon(hole_points, fill=0)
    return np.asarray(land) > 127


def topo_water_fractions(land: np.ndarray, grid: GridSpec) -> np.ndarray:
    """Fraction of each site-grid cell that is water, using the high-res land mask."""
    height, width = land.shape
    ny, nx = grid.ny, grid.nx
    fractions = np.zeros((ny, nx), dtype=np.float64)
    for j in range(ny):
        y0 = min(height, max(0, int(round((ny - 1 - j) / ny * height))))
        y1 = min(height, max(0, int(round((ny - j) / ny * height))))
        for i in range(nx):
            x0 = min(width, max(0, int(round(i / nx * width))))
            x1 = min(width, max(0, int(round((i + 1) / nx * width))))
            block = land[y0:y1, x0:x1]
            fractions[j, i] = 1.0 - float(block.mean()) if block.size else 0.0
    return fractions.astype(np.float32)


def build_mosaic(
    config: dict[str, Any], zoom: int, bounds: dict[str, Any]
) -> Image.Image:
    source = config["source"]
    output_dir = REPO_ROOT / config["chart_output_dir"]
    cols = int(bounds["x_max"]) - int(bounds["x_min"]) + 1
    rows = int(bounds["y_max"]) - int(bounds["y_min"]) + 1
    mosaic = Image.new("RGBA", (cols * 256, rows * 256), (0, 0, 0, 0))
    for x in range(int(bounds["x_min"]), int(bounds["x_max"]) + 1):
        for y in range(int(bounds["y_min"]), int(bounds["y_max"]) + 1):
            path = output_dir / str(zoom) / str(x) / f"{y}.{source['format']}"
            tile = Image.open(path).convert("RGBA")
            mosaic.paste(tile, ((x - int(bounds["x_min"])) * 256, (y - int(bounds["y_min"])) * 256))
    return mosaic


def classify_grid(
    config: dict[str, Any],
    grid: GridSpec,
    mosaic: Image.Image,
    zoom: int,
    tile_bounds_: dict[str, Any],
) -> dict[str, np.ndarray]:
    a = np.asarray(mosaic)
    alpha = a[..., 3]
    r = a[..., 0].astype(np.int16)
    g = a[..., 1].astype(np.int16)
    b = a[..., 2].astype(np.int16)

    opaque = alpha > 128
    white = opaque & (r > 245) & (g > 245) & (b > 245)
    tinted_water = opaque & ((b - r) > 20) & (b > 175) & (g > 150) & ((g - r) > 10)
    water_px = white | tinted_water
    intertidal_px = (
        opaque
        & ~water_px
        & ((g - r) > 20)
        & ((g - b) > 10)
        & (g > 100)
        & (g < 230)
    )
    nodata_px = ~opaque

    wb = grid.wgs84_bounds
    world_px = 256.0 * (2**zoom)
    mx0 = int(tile_bounds_["x_min"]) * 256
    my0 = int(tile_bounds_["y_min"]) * 256
    x_west = ((wb["west"] + 180.0) / 360.0 * world_px) - mx0
    x_east = ((wb["east"] + 180.0) / 360.0 * world_px) - mx0

    def lat_to_world_y(lat: float) -> float:
        lat_rad = math.radians(lat)
        return ((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * world_px) - my0

    y_north = lat_to_world_y(wb["north"])
    y_south = lat_to_world_y(wb["south"])

    ny, nx = grid.ny, grid.nx
    total = np.zeros((ny, nx), dtype=np.float64)
    water_count = np.zeros((ny, nx), dtype=np.float64)
    intertidal_count = np.zeros((ny, nx), dtype=np.float64)
    nodata_count = np.zeros((ny, nx), dtype=np.float64)
    max_y, max_x = a.shape[0], a.shape[1]

    for j in range(ny):
        # j=0 is the southernmost row; image y grows southwards from the north edge.
        y_top = y_north + (ny - 1 - j) / ny * (y_south - y_north)
        y_bot = y_north + (ny - j) / ny * (y_south - y_north)
        iy0 = min(max_y, max(0, int(round(y_top))))
        iy1 = min(max_y, max(0, int(round(y_bot))))
        for i in range(nx):
            xl = x_west + i / nx * (x_east - x_west)
            xr = x_west + (i + 1) / nx * (x_east - x_west)
            ix0 = min(max_x, max(0, int(round(xl))))
            ix1 = min(max_x, max(0, int(round(xr))))
            count = (iy1 - iy0) * (ix1 - ix0)
            total[j, i] = count
            if count == 0:
                continue
            water_count[j, i] = int(water_px[iy0:iy1, ix0:ix1].sum())
            intertidal_count[j, i] = int(intertidal_px[iy0:iy1, ix0:ix1].sum())
            nodata_count[j, i] = int(nodata_px[iy0:iy1, ix0:ix1].sum())

    valid = total - nodata_count
    valid_fraction = np.divide(valid, total, out=np.zeros_like(valid), where=total > 0)
    water_fraction = np.divide(
        water_count, total, out=np.zeros_like(water_count), where=total > 0
    )
    intertidal_fraction = np.divide(
        intertidal_count, total, out=np.zeros_like(intertidal_count), where=total > 0
    )
    nodata_fraction = np.divide(
        nodata_count, total, out=np.zeros_like(nodata_count), where=total > 0
    )
    water_share_valid = np.divide(
        water_count, valid, out=np.zeros_like(water_count), where=valid > 0
    )
    intertidal_share_valid = np.divide(
        intertidal_count, valid, out=np.zeros_like(intertidal_count), where=valid > 0
    )
    thresholds = config.get("classify", {})
    min_valid = float(thresholds.get("min_valid_fraction", 0.25))
    min_share = float(thresholds.get("min_water_share", 0.5))
    water = (valid_fraction >= min_valid) & (water_share_valid >= min_share)

    return {
        "water": water,
        "valid_fraction": valid_fraction.astype(np.float32),
        "water_fraction": water_fraction.astype(np.float32),
        "water_share_valid": water_share_valid.astype(np.float32),
        "intertidal_fraction": intertidal_fraction.astype(np.float32),
        "intertidal_share_valid": intertidal_share_valid.astype(np.float32),
        "nodata_fraction": nodata_fraction.astype(np.float32),
        "pixel_classes": {
            "water": water_px,
            "intertidal": intertidal_px,
            "nodata": nodata_px,
        },
    }


def save_outputs(
    config: dict[str, Any],
    grid: GridSpec,
    chart_arrays: dict[str, Any],
    topo_water_fraction: np.ndarray,
    topo_land: np.ndarray,
    mosaic: Image.Image,
    chart_zoom: int,
    chart_bounds: dict[str, Any],
    topo_zoom: int,
    topo_bounds: dict[str, Any],
) -> Path:
    mask_dir = REPO_ROOT / config["mask_output_dir"]
    mask_dir.mkdir(parents=True, exist_ok=True)
    name = config["mask_name"]
    water = topo_water_fraction >= 0.5
    chart_water = chart_arrays["water"]
    wb = grid.wgs84_bounds

    mask_path = mask_dir / f"{name}.npz"
    np.savez_compressed(
        mask_path,
        water=water,
        topo_water_fraction=topo_water_fraction,
        chart_water_fraction=chart_arrays["water_fraction"],
        chart_water_share_valid=chart_arrays["water_share_valid"],
        chart_intertidal_fraction=chart_arrays["intertidal_fraction"],
        chart_intertidal_share_valid=chart_arrays["intertidal_share_valid"],
        chart_nodata_fraction=chart_arrays["nodata_fraction"],
        chart_valid_fraction=chart_arrays["valid_fraction"],
        nx=np.int32(grid.nx),
        ny=np.int32(grid.ny),
        nztm_bounds=np.asarray(grid.bounds, dtype=np.float64),
        wgs84_bounds=np.asarray(
            [wb["south"], wb["west"], wb["north"], wb["east"]], dtype=np.float64
        ),
    )
    # North-up PNGs for inspection (white=water, black=not water).
    Image.fromarray((water[::-1] * 255).astype(np.uint8), mode="L").save(
        mask_dir / f"{name}.png"
    )
    # High-resolution mask from the vector coastline, north-up.
    hires_path = mask_dir / f"{name}-hires.png"
    Image.fromarray(((~topo_land) * 255).astype(np.uint8), mode="L").save(hires_path)

    # Preview: chart crop with mask tint (blue=water, red=not water).
    world_px = 256.0 * (2**chart_zoom)
    mx0 = int(chart_bounds["x_min"]) * 256
    my0 = int(chart_bounds["y_min"]) * 256
    x_west = ((wb["west"] + 180.0) / 360.0 * world_px) - mx0
    x_east = ((wb["east"] + 180.0) / 360.0 * world_px) - mx0

    def lat_to_world_y(lat: float) -> float:
        lat_rad = math.radians(lat)
        return ((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * world_px) - my0

    y_north = lat_to_world_y(wb["north"])
    y_south = lat_to_world_y(wb["south"])
    crop = mosaic.crop(
        (int(round(x_west)), int(round(y_north)), int(round(x_east)), int(round(y_south)))
    )
    base = Image.new("RGBA", crop.size, (255, 255, 255, 255))
    base.alpha_composite(crop)
    preview_size = 1000
    base = base.resize((preview_size, preview_size), Image.Resampling.LANCZOS)
    mask_img = Image.fromarray((water[::-1] * 255).astype(np.uint8)).resize(
        (preview_size, preview_size), Image.Resampling.NEAREST
    )
    mask_up = np.asarray(mask_img) > 127
    tint = np.zeros((preview_size, preview_size, 4), dtype=np.uint8)
    tint[mask_up] = [0, 160, 255, 80]
    tint[~mask_up] = [255, 60, 60, 60]
    preview = Image.alpha_composite(base, Image.fromarray(tint, "RGBA")).convert("RGB")
    preview.save(mask_dir / f"{name}-preview.jpg", quality=90)

    chart_diff = water != chart_water
    counts = {
        "cells_total": int(water.size),
        "water_cells": int(water.sum()),
        "non_water_cells": int((~water).sum()),
        "chart_water_cells": int(chart_water.sum()),
        "chart_agreement_cells": int((~chart_diff).sum()),
        "chart_diff_cells": int(chart_diff.sum()),
        "chart_water_topo_land": int((chart_water & ~water).sum()),
        "chart_nonwater_topo_water": int((~chart_water & water).sum()),
    }
    metadata = {
        "area_id": config["area_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "site_id": grid.site_id,
        "method": (
            "Primary water mask from LINZ Topographic vector coastline polygons "
            "(coastline layer, Web Mercator zoom 14), majority water per grid cell. "
            "Chart NZ 4633 classification is retained for intertidal diagnostics and comparison."
        ),
        "grid": {
            "nx": grid.nx,
            "ny": grid.ny,
            "nztm_bounds": list(grid.bounds),
            "wgs84_bounds": wb,
            "orientation": "array[j, i] with j=0 south, i=0 west; PNGs are north-up",
        },
        "sources": {
            "chart": {
                **config["source"],
                "tile_url_template": config["source"]["url_template"],
                "tiles_dir": config["chart_output_dir"],
                "zoom": chart_zoom,
                "tile_bounds": chart_bounds,
            },
            "topographic": {
                **config["topo"],
                "tiles_dir": config["topo"]["output_dir"],
                "zoom": topo_zoom,
                "tile_bounds": topo_bounds,
            },
        },
        "classification": {
            "primary_rule": "water = topo_water_fraction >= 0.5 (land polygons from LINZ Topographic 'coastline' layer)",
            "water_threshold": 0.5,
            "chart_water_pixels": "opaque white deep water or tinted water (light blue / shallow cyan)",
            "chart_intertidal_pixels": "green drying areas",
            "chart_other_pixels": "land, urban fill, chart markings",
            "chart_nodata_pixels": "transparent areas outside chart coverage",
            "chart_rule": "water = valid_fraction >= min_valid_fraction and water_share_valid >= min_water_share",
            **config.get("classify", {}),
        },
        "counts": counts,
        "files": {
            "npz": str(mask_path.relative_to(REPO_ROOT)),
            "png": str((mask_dir / f"{name}.png").relative_to(REPO_ROOT)),
            "hires_png": str(hires_path.relative_to(REPO_ROOT)),
            "preview": str((mask_dir / f"{name}-preview.jpg").relative_to(REPO_ROOT)),
            "metadata": str((mask_dir / f"{name}.json").relative_to(REPO_ROOT)),
        },
    }
    (mask_dir / f"{name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return mask_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--force", action="store_true", help="Re-download chart and topographic tiles"
    )
    args = parser.parse_args()

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    site_path = REPO_ROOT / config["site_config"]
    site = load_site_config(site_path).site

    chart_zoom, chart_bounds, _ = download_chart_tiles(config, site, force=args.force)
    api_key = os.environ.get("LINZ_API_KEY") or new_standard_api_key()
    topo_zoom, topo_bounds = download_topo_tiles(
        config, site, api_key=api_key, force=args.force
    )

    mosaic = build_mosaic(config, chart_zoom, chart_bounds)
    chart_arrays = classify_grid(config, site, mosaic, chart_zoom, chart_bounds)
    topo_land = build_topo_land_mask(config, site, topo_zoom, topo_bounds)
    topo_water_fraction = topo_water_fractions(topo_land, site)
    mask_path = save_outputs(
        config,
        site,
        chart_arrays,
        topo_water_fraction,
        topo_land,
        mosaic,
        chart_zoom,
        chart_bounds,
        topo_zoom,
        topo_bounds,
    )
    water = topo_water_fraction >= 0.5
    chart_water = chart_arrays["water"]
    diff = water != chart_water
    print(
        f"Water mask (LINZ Topographic coastline): {int(water.sum())}/{water.size} cells "
        f"({100.0 * water.mean():.1f}%) | chart agreement "
        f"{100.0 * (1.0 - diff.mean()):.1f}% | -> {mask_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
