"""On-demand LINZ Topographic coastline land masks for dynamic viewport grids.

LINZ Basemaps Topographic vector tiles (coastline layer, CC BY 4.0) are
downloaded and cached under ``data/raw/linz/topographic/dynamic``. Each dynamic
grid is rasterized directly in its NZTM pixel frame and cached as a PNG under
``data/cache/nest2d/land-masks``. Existing per-site LINZ tile caches are reused
before downloading.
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
import mapbox_vector_tile
import numpy as np
from PIL import Image, ImageDraw

from fishmap.config import REPO_ROOT
from fishmap.contracts import GridSpec
from fishmap.contracts.grid import wgs84_to_nztm2000

TOPO_BASE = "https://basemaps.linz.govt.nz/v1/tiles/topographic/WebMercatorQuad"
TOPO_LAYER = "coastline"
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_UA = "fishmap-hobby/0.1 (dynamic coastline mask)"
_RATE_LOCK = threading.Lock()
_NEXT_REQUEST = [0.0]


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


def choose_topo_zoom(grid: GridSpec, *, max_tiles: int = 64) -> int | None:
    chosen: int | None = None
    for zoom in range(2, 15):
        x0, x1, y0, y1 = _tile_bounds(grid, zoom)
        count = (x1 - x0 + 1) * (y1 - y0 + 1)
        if count <= max_tiles:
            chosen = zoom
        else:
            break
    return chosen


def _tile_dirs() -> list[Path]:
    root = REPO_ROOT / "data" / "raw" / "linz" / "topographic"
    dirs = [root / "dynamic"]
    if root.exists():
        for child in root.iterdir():
            if child.is_dir() and child.name != "dynamic":
                dirs.append(child)
    return dirs


def _find_tile(zoom: int, x: int, y: int) -> Path | None:
    for base in _tile_dirs():
        path = base / str(zoom) / str(x) / f"{y}.pbf"
        if path.exists():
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
        / "topographic"
        / "dynamic"
        / str(zoom)
        / str(x)
        / f"{y}.pbf"
    )
    url = f"{TOPO_BASE}/{zoom}/{x}/{y}.pbf?api={api_key}"
    for attempt in range(1, 4):
        _wait_rate_limit()
        try:
            response = httpx.get(
                url,
                timeout=30,
                headers={"User-Agent": _UA, "Accept": "application/x-protobuf"},
                follow_redirects=True,
            )
        except Exception:
            time.sleep(1.5 * attempt)
            continue
        if response.status_code in (204, 404):
            # Empty tile (open ocean / outside vector dataset): cache as an
            # empty placeholder so repeated grids do not refetch it.
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"")
            return dest
        if response.status_code == 200 and response.content and not response.content[:1] in (b"{", b"<"):
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(response.content)
            tmp.replace(dest)
            return dest
        time.sleep(1.5 * attempt)
    return None


def ensure_topo_tiles(grid: GridSpec, zoom: int) -> list[Path] | None:
    x0, x1, y0, y1 = _tile_bounds(grid, zoom)
    tiles = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    missing = [(x, y) for x, y in tiles if _find_tile(zoom, x, y) is None]
    api_key = _standard_api_key() if missing else ""
    if missing:
        def worker(xy: tuple[int, int]) -> Path | None:
            return _fetch_tile(zoom, xy[0], xy[1], api_key)

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(worker, missing))
        if any(path is None for path in results):
            return None
    paths = [_find_tile(zoom, x, y) for x, y in tiles]
    if any(path is None for path in paths):
        return None
    return [path for path in paths if path is not None]


@lru_cache(maxsize=256)
def _decode_tile_payload(path: Path) -> dict:
    """Decode a cached LINZ vector tile once per process.

    Adjacent grid/context masks overlap heavily on the same Topographic tiles;
    decoding each tile repeatedly dominates cold zone-classification time.
    """
    return mapbox_vector_tile.decode(
        path.read_bytes(), default_options={"y_coord_down": True}
    )


def rasterize_grid_land(
    grid: GridSpec,
    *,
    size: int = 1024,
    cache_version: str = "v1",
) -> np.ndarray | None:
    """Return north-up land boolean array for grid, or None if fetch failed."""
    cache_path = (
        REPO_ROOT
        / "data"
        / "cache"
        / "nest2d"
        / cache_version
        / "land-masks"
        / (
            f"dx{int(round(grid.dx))}-x{int(round(grid.x0))}-"
            f"y{int(round(grid.y0))}-n{grid.nx}-m{grid.ny}-{size}.png"
        )
    )
    if cache_path.exists():
        try:
            image = Image.open(cache_path).convert("L")
            if image.size == (size, size):
                return np.asarray(image) > 127
        except Exception:
            pass
    zoom = choose_topo_zoom(grid)
    if zoom is None:
        return None
    tile_paths = ensure_topo_tiles(grid, zoom)
    if not tile_paths:
        return None
    x_min_tile, x_max_tile, y_min_tile, y_max_tile = _tile_bounds(grid, zoom)
    x_min, y_min, x_max, y_max = grid.bounds
    image = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(image)
    world_px = 256.0 * (2**zoom)

    def vertex_to_px(tile_x: int, tile_y: int, extent: float, px: float, py: float) -> tuple[float, float]:
        wx = (tile_x + px / extent) * 256.0
        wy = (tile_y + py / extent) * 256.0
        lon = wx / world_px * 360.0 - 180.0
        n = math.pi - 2.0 * math.pi * wy / world_px
        lat = math.degrees(math.atan(math.sinh(n)))
        x, y = wgs84_to_nztm2000(lat, lon)
        return (
            (x - x_min) / max(x_max - x_min, 1e-9) * size,
            (y_max - y) / max(y_max - y_min, 1e-9) * size,
        )

    for tile_x in range(x_min_tile, x_max_tile + 1):
        for tile_y in range(y_min_tile, y_max_tile + 1):
            path = _find_tile(zoom, tile_x, tile_y)
            if path is None:
                return None
            if path.stat().st_size == 0:
                continue
            try:
                payload = _decode_tile_payload(path)
            except Exception:
                continue
            layer = payload.get(TOPO_LAYER)
            if not layer:
                continue
            extent = float(layer.get("extent", 4096))
            for feature in layer.get("features", []):
                geometry = feature.get("geometry", {})
                gtype = geometry.get("type")
                coords = geometry.get("coordinates", [])
                polygons = (
                    [coords]
                    if gtype == "Polygon"
                    else coords
                    if gtype == "MultiPolygon"
                    else []
                )
                for rings in polygons:
                    if not rings:
                        continue
                    exterior = [
                        vertex_to_px(tile_x, tile_y, extent, px, py)
                        for px, py in rings[0]
                    ]
                    if len(exterior) >= 3:
                        draw.polygon(exterior, fill=255)
                    for hole in rings[1:]:
                        hole_px = [
                            vertex_to_px(tile_x, tile_y, extent, px, py)
                            for px, py in hole
                        ]
                        if len(hole_px) >= 3:
                            draw.polygon(hole_px, fill=0)
    land = np.asarray(image) > 127
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp.png")
    Image.fromarray((land * 255).astype(np.uint8), mode="L").save(tmp)
    tmp.replace(cache_path)
    return land
