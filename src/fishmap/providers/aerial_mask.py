"""On-demand LINZ Aerial-derived land/water masks for local dynamic grids.

At local detail levels the simplified vector coastline is not authoritative
enough for shore-based fishing. Official LINZ Aerial tiles (Standard Access,
cached locally) are stitched in WebMercator for the grid bounds, classified into
water/land with aerial colour cues, and combined with the vector coastline mask
as a fallback for uncertain pixels (whitewater, deep shadow, ambiguous colours).
The output mask is in the same north-up image frame used by the viewer overlay.
"""

from __future__ import annotations

import math
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import numpy as np
from PIL import Image
from scipy import ndimage

from fishmap.config import REPO_ROOT
from fishmap.contracts import GridSpec

AERIAL_BASE = "https://basemaps.linz.govt.nz/v1/tiles/aerial/WebMercatorQuad"
_UA = "fishmap-hobby/0.1 (dynamic coastal aerial mask)"
_CROCKFORD = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# alias typo-safe alphabet matching LINZ Crockford base32
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RATE_LOCK = threading.Lock()
_NEXT_REQUEST = [0.0]
WATER_MIN_TILES = 100


def _standard_api_key() -> str:
    timestamp_ms = int(time.time() * 1000)
    time_part = []
    for _ in range(10):
        time_part.append(_CROCKFORD[timestamp_ms % 32])
        timestamp_ms //= 32
    random_part = "".join(secrets.choice(_CROCKFORD) for _ in range(16))
    return ("c" + "".join(reversed(time_part)) + random_part).lower()


def _lon_to_tile_x(lon: float, zoom: int) -> int:
    return math.floor((lon + 180.0) / 360.0 * (2**zoom))


def _lat_to_tile_y(lat: float, zoom: int) -> int:
    lat_rad = math.radians(lat)
    return math.floor(
        (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2**zoom)
    )


def _tile_bounds(grid: GridSpec, zoom: int) -> tuple[int, int, int, int]:
    wb = grid.wgs84_bounds
    x_min = _lon_to_tile_x(float(wb["west"]), zoom)
    x_max = _lon_to_tile_x(float(wb["east"]), zoom)
    y_min = _lat_to_tile_y(float(wb["north"]), zoom)
    y_max = _lat_to_tile_y(float(wb["south"]), zoom)
    return x_min, x_max, y_min, y_max


def choose_aerial_zoom(grid: GridSpec, *, max_tiles: int = WATER_MIN_TILES) -> int | None:
    chosen: int | None = None
    for zoom in range(8, 19):
        x0, x1, y0, y1 = _tile_bounds(grid, zoom)
        count = (x1 - x0 + 1) * (y1 - y0 + 1)
        if count <= max_tiles:
            chosen = zoom
        else:
            break
    return chosen


def _tile_dirs() -> list[Path]:
    root = REPO_ROOT / "data" / "raw" / "linz"
    return [root / "aerial-dynamic", root / "aerial"]


def _find_tile(zoom: int, x: int, y: int) -> Path | None:
    for base in _tile_dirs():
        path = base / str(zoom) / str(x) / f"{y}.webp"
        if path.exists() and path.stat().st_size > 12:
            return path
    return None


def _wait_rate_limit(rps: float = 8.0) -> None:
    with _RATE_LOCK:
        now = time.monotonic()
        wait = max(0.0, _NEXT_REQUEST[0] - now)
        _NEXT_REQUEST[0] = max(now, _NEXT_REQUEST[0]) + 1.0 / rps
    if wait > 0:
        time.sleep(wait)


def _fetch_tile(zoom: int, x: int, y: int, api_key: str) -> Path | None:
    existing = _find_tile(zoom, x, y)
    if existing is not None:
        return existing
    dest = (
        REPO_ROOT
        / "data"
        / "raw"
        / "linz"
        / "aerial-dynamic"
        / str(zoom)
        / str(x)
        / f"{y}.webp"
    )
    url = f"{AERIAL_BASE}/{zoom}/{x}/{y}.webp?api={api_key}"
    for attempt in range(1, 4):
        _wait_rate_limit()
        try:
            response = httpx.get(
                url,
                timeout=30,
                headers={"User-Agent": _UA, "Accept": "image/webp,image/*;q=0.8"},
                follow_redirects=True,
            )
        except Exception:
            time.sleep(1.5 * attempt)
            continue
        content_type = response.headers.get("content-type", "")
        if response.status_code == 200 and content_type.startswith("image/") and len(response.content) > 12:
            if response.content[:4] == b"RIFF" and response.content[8:12] == b"WEBP":
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".part")
                tmp.write_bytes(response.content)
                tmp.replace(dest)
                return dest
        if response.status_code in (204, 404):
            return None
        time.sleep(1.5 * attempt)
    return None


def ensure_tiles(grid: GridSpec, zoom: int) -> list[Path] | None:
    x0, x1, y0, y1 = _tile_bounds(grid, zoom)
    tiles = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    missing = [(x, y) for x, y in tiles if _find_tile(zoom, x, y) is None]
    if missing:
        api_key = _standard_api_key()

        def worker(xy: tuple[int, int]) -> Path | None:
            return _fetch_tile(zoom, xy[0], xy[1], api_key)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(worker, missing))
    paths = [_find_tile(zoom, x, y) for x, y in tiles]
    if any(path is None for path in paths):
        return None
    return [path for path in paths if path is not None]


def _world_xy(lon: float, lat: float, zoom: int) -> tuple[float, float]:
    world = 256.0 * (2**zoom)
    x = (lon + 180.0) / 360.0 * world
    lat_rad = math.radians(lat)
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * world
    return x, y


def classify_aerial_water(
    rgb: np.ndarray,
    prior_water: np.ndarray,
) -> np.ndarray:
    """Classify RGB aerial pixels to water with vector-prior uncertainty fallback."""
    arr = np.asarray(rgb, dtype=np.float32)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    br = b - r
    bright = (r + g + b) / 3.0
    maximum = np.maximum(np.maximum(r, g), b)
    minimum = np.minimum(np.minimum(r, g), b)
    sat = (maximum - minimum) / np.maximum(maximum, 1.0)

    # NZ coastal water is strongly blue/green relative to red; vegetation and
    # most land/urban surfaces are greener or redder. Pixels near the boundary
    # (bright foam/whitewater, saturated ambiguity, very dark shadow) fall back
    # to the vector coastline prior instead of creating false land/water blobs.
    high_water = br >= 14.0
    high_land = br <= 4.0
    foam_or_bright = (bright >= 170.0) & (sat <= 0.25)
    dark_shadow = bright <= 35.0
    uncertain = foam_or_bright | dark_shadow | (~high_water & ~high_land)
    water = np.where(uncertain, np.asarray(prior_water, dtype=bool), high_water)
    # Remove isolated single-pixel classification noise without eroding useful
    # rock/shore detail larger than one pixel.
    water = ndimage.median_filter(water.astype(np.uint8), size=3).astype(bool)
    # Keep only ocean-connected water: false inland blobs from bright roofs,
    # roads or pale fields must not turn into simulated water.
    labels, count = ndimage.label(water)
    if count > 0:
        edge_labels = (
            set(np.unique(labels[0, :]))
            | set(np.unique(labels[-1, :]))
            | set(np.unique(labels[:, 0]))
            | set(np.unique(labels[:, -1]))
        )
        edge_labels.discard(0)
        if edge_labels:
            water = np.isin(labels, list(edge_labels))
        else:
            sizes = np.bincount(labels.ravel())
            sizes[0] = 0
            water = labels == int(np.argmax(sizes))
    return water


def rasterize_grid_aerial_mask(
    grid: GridSpec,
    *,
    prior_water: np.ndarray,
    size: int = 1024,
    cache_version: str = "v1",
) -> tuple[np.ndarray, dict] | None:
    """Return (north-up water mask, metadata) from on-demand LINZ aerial tiles."""
    cache_path = (
        REPO_ROOT
        / "data"
        / "cache"
        / "nest2d"
        / cache_version
        / "aerial-masks"
        / (
            f"dx{int(round(grid.dx))}-x{int(round(grid.x0))}-"
            f"y{int(round(grid.y0))}-n{grid.nx}-m{grid.ny}-{size}.png"
        )
    )
    if cache_path.exists():
        try:
            image = Image.open(cache_path).convert("L")
            if image.size == (size, size):
                water = np.asarray(image) > 127
                return water, {
                    "source": "linz_aerial_cached",
                    "zoom": None,
                    "fetched_tiles": 0,
                }
        except Exception:
            pass
    zoom = choose_aerial_zoom(grid)
    if zoom is None:
        return None
    tile_paths = ensure_tiles(grid, zoom)
    if not tile_paths:
        return None
    x_min_tile, x_max_tile, y_min_tile, y_max_tile = _tile_bounds(grid, zoom)
    wb = grid.wgs84_bounds
    xw, yn = _world_xy(float(wb["west"]), float(wb["north"]), zoom)
    xe, ys = _world_xy(float(wb["east"]), float(wb["south"]), zoom)
    crop_x0 = x_min_tile * 256
    crop_y0 = y_min_tile * 256
    width = (x_max_tile - x_min_tile + 1) * 256
    height = (y_max_tile - y_min_tile + 1) * 256
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    for tile_x in range(x_min_tile, x_max_tile + 1):
        for tile_y in range(y_min_tile, y_max_tile + 1):
            path = _find_tile(zoom, tile_x, tile_y)
            if path is None:
                return None
            try:
                tile = np.asarray(Image.open(path).convert("RGB"))
            except Exception:
                return None
            px = (tile_x - x_min_tile) * 256
            py = (tile_y - y_min_tile) * 256
            canvas[py : py + 256, px : px + 256, :] = tile

    # Sample the stitched WebMercator crop at the target north-up grid pixels.
    target_x = xw + (np.arange(size, dtype=np.float64) + 0.5) / size * (xe - xw)
    target_y = yn + (np.arange(size, dtype=np.float64) + 0.5) / size * (ys - yn)
    px = np.clip((target_x - crop_x0).astype(np.int32), 0, width - 1)
    py = np.clip((target_y - crop_y0).astype(np.int32), 0, height - 1)
    rgb = canvas[np.ix_(py, px)]
    water = classify_aerial_water(rgb, prior_water)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp.png")
    Image.fromarray((water * 255).astype(np.uint8), mode="L").save(tmp)
    tmp.replace(cache_path)
    return water, {
        "source": "linz_aerial_classified",
        "zoom": zoom,
        "tiles": len(tile_paths),
        "pixel_size_m": round(
            40075016.686
            * math.cos(math.radians(0.5 * (float(wb["north"]) + float(wb["south"]))))
            / (256.0 * (2**zoom)),
            2,
        ),
    }
