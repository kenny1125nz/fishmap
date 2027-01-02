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
from functools import lru_cache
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
CLASSIFIED_TILE_SIZE = 256
CLASSIFIED_HALO_PX = 32
INDIVIDUAL_TILE_LIMIT = 20
# Neutral bright grey is classified as uncertain by classify_aerial_water, so
# an unavailable raw neighbour falls back to the vector-coastline prior instead
# of corrupting the halo with invented water or land.
_UNCERTAIN_RGB = 210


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


def _ensure_raw_tile_coords(
    zoom: int, coords: set[tuple[int, int]]
) -> list[Path] | None:
    missing = [(x, y) for x, y in coords if _find_tile(zoom, x, y) is None]
    if missing:
        api_key = _standard_api_key()

        def worker(xy: tuple[int, int]) -> Path | None:
            return _fetch_tile(zoom, xy[0], xy[1], api_key)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(worker, missing))
    paths = [_find_tile(zoom, x, y) for x, y in sorted(coords)]
    if any(path is None for path in paths):
        return None
    return [path for path in paths if path is not None]


def ensure_tiles(grid: GridSpec, zoom: int) -> list[Path] | None:
    x0, x1, y0, y1 = _tile_bounds(grid, zoom)
    coords = {(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}
    return _ensure_raw_tile_coords(zoom, coords)


@lru_cache(maxsize=256)
def _decode_raw_tile(path_str: str) -> np.ndarray:
    """Decode a cached LINZ aerial tile once per process."""
    image = np.asarray(Image.open(path_str).convert("RGB"))
    image.setflags(write=False)
    return image


def _classified_tile_path(
    zoom: int, x: int, y: int, cache_version: str
) -> Path:
    return (
        REPO_ROOT
        / "data"
        / "cache"
        / "nest2d"
        / cache_version
        / "classified-aerial"
        / str(zoom)
        / str(x)
        / f"{y}.png"
    )


def _write_mask_png(path: Path, mask: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f"{path.name}.{threading.get_ident()}.{time.time_ns()}.tmp"
    )
    Image.fromarray((np.asarray(mask, dtype=bool) * 255).astype(np.uint8), mode="L").save(
        tmp, format="PNG"
    )
    tmp.replace(path)


@lru_cache(maxsize=512)
def _decode_classified_tile(path_str: str) -> np.ndarray:
    image = np.asarray(Image.open(path_str).convert("L")) > 127
    if image.shape != (CLASSIFIED_TILE_SIZE, CLASSIFIED_TILE_SIZE):
        raise ValueError("invalid classified aerial tile size")
    image.setflags(write=False)
    return image


def _read_classified_tile(
    zoom: int, x: int, y: int, cache_version: str
) -> np.ndarray | None:
    path = _classified_tile_path(zoom, x, y, cache_version)
    if not path.exists():
        return None
    try:
        return _decode_classified_tile(str(path))
    except Exception:
        return None


def _write_classified_tile(
    zoom: int, x: int, y: int, mask: np.ndarray, cache_version: str
) -> None:
    _write_mask_png(_classified_tile_path(zoom, x, y, cache_version), mask)


def _raw_window(
    zoom: int,
    x0_px: int,
    y0_px: int,
    width: int,
    height: int,
    *,
    allow_missing: bool,
) -> np.ndarray | None:
    """Assemble a global WebMercator pixel window from cached raw tiles."""
    canvas = np.full((height, width, 3), _UNCERTAIN_RGB, dtype=np.uint8)
    tx0 = x0_px // CLASSIFIED_TILE_SIZE
    ty0 = y0_px // CLASSIFIED_TILE_SIZE
    tx1 = (x0_px + width - 1) // CLASSIFIED_TILE_SIZE
    ty1 = (y0_px + height - 1) // CLASSIFIED_TILE_SIZE
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            path = _find_tile(zoom, tx, ty)
            if path is None:
                if allow_missing:
                    continue
                return None
            tile = _decode_raw_tile(str(path))
            gx0 = max(x0_px, tx * CLASSIFIED_TILE_SIZE)
            gx1 = min(x0_px + width, (tx + 1) * CLASSIFIED_TILE_SIZE)
            gy0 = max(y0_px, ty * CLASSIFIED_TILE_SIZE)
            gy1 = min(y0_px + height, (ty + 1) * CLASSIFIED_TILE_SIZE)
            if gx1 <= gx0 or gy1 <= gy0:
                continue
            sx0 = gx0 - tx * CLASSIFIED_TILE_SIZE
            sy0 = gy0 - ty * CLASSIFIED_TILE_SIZE
            canvas[
                gy0 - y0_px : gy1 - y0_px, gx0 - x0_px : gx1 - x0_px, :
            ] = tile[sy0 : sy0 + (gy1 - gy0), sx0 : sx0 + (gx1 - gx0), :]
    return canvas


def _sample_prior_canvas(
    prior_water: np.ndarray,
    x0_px: int,
    y0_px: int,
    width: int,
    height: int,
    xw: float,
    yn: float,
    xe: float,
    ys: float,
) -> np.ndarray:
    prior = np.asarray(prior_water, dtype=bool)
    prior_h, prior_w = prior.shape
    gx = x0_px + np.arange(width, dtype=np.float64) + 0.5
    gy = y0_px + np.arange(height, dtype=np.float64) + 0.5
    cols = np.floor((gx - xw) / max(xe - xw, 1e-9) * prior_w).astype(np.int64)
    rows = np.floor((gy - yn) / max(ys - yn, 1e-9) * prior_h).astype(np.int64)
    cols = np.clip(cols, 0, prior_w - 1)
    rows = np.clip(rows, 0, prior_h - 1)
    return prior[np.ix_(rows, cols)]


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
    prior_water: np.ndarray | None,
    size: int = 1024,
    cache_version: str = "v1",
) -> tuple[np.ndarray, dict] | None:
    """Return (north-up water mask, metadata) from on-demand LINZ aerial tiles.

    Classified water/land tiles are cached on a fixed global WebMercator tile
    lattice, independent of the requested grid.  A new pan only classifies raw
    tiles that have never been seen before; fully cached views are assembled
    from disk/memory tiles without repeating the colour classification.
    """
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
    x_min_tile, x_max_tile, y_min_tile, y_max_tile = _tile_bounds(grid, zoom)
    tiles = [
        (tx, ty)
        for tx in range(x_min_tile, x_max_tile + 1)
        for ty in range(y_min_tile, y_max_tile + 1)
    ]
    if not _ensure_raw_tile_coords(zoom, set(tiles)):
        return None
    wb = grid.wgs84_bounds
    xw, yn = _world_xy(float(wb["west"]), float(wb["north"]), zoom)
    xe, ys = _world_xy(float(wb["east"]), float(wb["south"]), zoom)
    crop_x0 = x_min_tile * CLASSIFIED_TILE_SIZE
    crop_y0 = y_min_tile * CLASSIFIED_TILE_SIZE
    width = (x_max_tile - x_min_tile + 1) * CLASSIFIED_TILE_SIZE
    height = (y_max_tile - y_min_tile + 1) * CLASSIFIED_TILE_SIZE

    cached_tiles: dict[tuple[int, int], np.ndarray] = {}
    missing: list[tuple[int, int]] = []
    for tx, ty in tiles:
        mask = _read_classified_tile(zoom, tx, ty, cache_version)
        if mask is None:
            missing.append((tx, ty))
        else:
            cached_tiles[(tx, ty)] = mask

    if missing and prior_water is None:
        from fishmap.providers.coastline import rasterize_grid_land

        land = rasterize_grid_land(
            grid, size=size, cache_version=cache_version
        )
        if land is None:
            return None
        prior_water = ~land

    computed_count = 0
    batch = len(missing) > INDIVIDUAL_TILE_LIMIT or (
        missing and len(missing) * 2 > len(tiles)
    )
    if missing and batch:
        # Many new tiles: classify the whole stitched crop once (same
        # ocean-connected context as the original whole-grid classifier), then
        # persist every missing canonical tile for future views.
        rgb = _raw_window(
            zoom, crop_x0, crop_y0, width, height, allow_missing=False
        )
        if rgb is None:
            return None
        assert prior_water is not None
        prior = _sample_prior_canvas(
            prior_water, crop_x0, crop_y0, width, height, xw, yn, xe, ys
        )
        water_canvas = classify_aerial_water(rgb, prior)
        for tx, ty in missing:
            px = (tx - x_min_tile) * CLASSIFIED_TILE_SIZE
            py = (ty - y_min_tile) * CLASSIFIED_TILE_SIZE
            tile_mask = water_canvas[
                py : py + CLASSIFIED_TILE_SIZE,
                px : px + CLASSIFIED_TILE_SIZE,
            ]
            _write_classified_tile(zoom, tx, ty, tile_mask, cache_version)
            cached_tiles[(tx, ty)] = tile_mask
        computed_count = len(missing)
    elif missing:
        # A small new pan strip: fetch only halo-neighbour raw tiles and
        # classify each missing canonical tile with a 32 px context halo.
        needed: set[tuple[int, int]] = set()
        halo = CLASSIFIED_HALO_PX
        for tx, ty in missing:
            gx0 = tx * CLASSIFIED_TILE_SIZE - halo
            gy0 = ty * CLASSIFIED_TILE_SIZE - halo
            gx1 = gx0 + CLASSIFIED_TILE_SIZE + 2 * halo - 1
            gy1 = gy0 + CLASSIFIED_TILE_SIZE + 2 * halo - 1
            for hx in range(gx0 // CLASSIFIED_TILE_SIZE, gx1 // CLASSIFIED_TILE_SIZE + 1):
                for hy in range(gy0 // CLASSIFIED_TILE_SIZE, gy1 // CLASSIFIED_TILE_SIZE + 1):
                    needed.add((hx, hy))
        _ensure_raw_tile_coords(zoom, needed)
        win = CLASSIFIED_TILE_SIZE + 2 * halo
        for tx, ty in missing:
            gx0 = tx * CLASSIFIED_TILE_SIZE - halo
            gy0 = ty * CLASSIFIED_TILE_SIZE - halo
            rgb = _raw_window(
                zoom,
                gx0,
                gy0,
                win,
                win,
                allow_missing=True,
            )
            if rgb is None:
                return None
            assert prior_water is not None
            prior = _sample_prior_canvas(
                prior_water, gx0, gy0, win, win, xw, yn, xe, ys
            )
            halo_mask = classify_aerial_water(rgb, prior)
            tile_mask = halo_mask[
                halo : halo + CLASSIFIED_TILE_SIZE,
                halo : halo + CLASSIFIED_TILE_SIZE,
            ]
            _write_classified_tile(zoom, tx, ty, tile_mask, cache_version)
            cached_tiles[(tx, ty)] = tile_mask
        computed_count = len(missing)
    elif not cached_tiles:
        return None

    canvas = np.empty((height, width), dtype=bool)
    for tx, ty in tiles:
        px = (tx - x_min_tile) * CLASSIFIED_TILE_SIZE
        py = (ty - y_min_tile) * CLASSIFIED_TILE_SIZE
        canvas[
            py : py + CLASSIFIED_TILE_SIZE,
            px : px + CLASSIFIED_TILE_SIZE,
        ] = cached_tiles[(tx, ty)]

    # Sample the stitched classified WebMercator crop at the target north-up
    # grid pixels.
    target_x = xw + (np.arange(size, dtype=np.float64) + 0.5) / size * (xe - xw)
    target_y = yn + (np.arange(size, dtype=np.float64) + 0.5) / size * (ys - yn)
    px = np.clip((target_x - crop_x0).astype(np.int32), 0, width - 1)
    py = np.clip((target_y - crop_y0).astype(np.int32), 0, height - 1)
    water = canvas[np.ix_(py, px)]
    _write_mask_png(cache_path, water)
    return water, {
        "source": "linz_aerial_classified",
        "zoom": zoom,
        "tiles": len(tiles),
        "classified_tile_cache_hits": len(tiles) - len(missing),
        "classified_tile_cache_misses": computed_count,
        "pixel_size_m": round(
            40075016.686
            * math.cos(math.radians(0.5 * (float(wb["north"]) + float(wb["south"]))))
            / (256.0 * (2**zoom)),
            2,
        ),
    }
