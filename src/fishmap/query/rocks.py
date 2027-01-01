"""Detect likely rocks/reef obstacles in a selected detail area from LINZ aerial tiles.

This is a prototype colour-heuristic detector using high-resolution LINZ aerial
imagery (zoom 19 by default, cached locally; offline fallback to the existing
zoom 17 aerial cache). It separates two classes:

* exposed/emergent rock just outside the chart water mask near the shoreline:
  low-saturation, mineral/bright, locally textured pixels;
* submerged/awash rock inside the chart water mask: bright, low-saturation
  mineral pixels with local texture.

Dark green/brown underwater kelp, smooth sand and white foam are rejected where
possible. Results remain advisory and can still confuse foam, boats, shadows and
shallow sediment.
"""

from __future__ import annotations

import base64
import math
import secrets
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage, signal

from fishmap.config import REPO_ROOT

PRIMARY_ZOOM = 19
FALLBACK_ZOOM = 17
MARGIN_M = 25.0
CELL_SIZE_M = 10.0

EXPOSED_NEAR_WATER_M = 10.0
MINERAL_SATURATION_MAX = 0.20
MINERAL_REDNESS_MIN = -16.0
MINERAL_BRIGHTNESS_MIN = 72.0
MINERAL_GREEN_EXCESS_MAX = 22.0
EXPOSED_TEXTURE_STD_MIN = 6.0
SUBMERGED_SATURATION_MAX = 0.14
SUBMERGED_REDNESS_MIN = -12.0
SUBMERGED_BRIGHTNESS_MIN = 105.0
SUBMERGED_BRIGHTNESS_MAX = 175.0
SUBMERGED_TEXTURE_STD_MIN = 9.0
DARK_ROCK_STRONG_SATURATION_MAX = 0.13
DARK_ROCK_STRONG_GREEN_EXCESS_MAX = 7.0
DARK_ROCK_STRONG_REDNESS_MIN = -11.0
DARK_ROCK_STRONG_TEXTURE_STD_MIN = 5.0
DARK_ROCK_HALO_BRIGHTNESS_MIN = 145.0
DARK_ROCK_HALO_SATURATION_MAX = 0.20
DARK_ROCK_HALO_REDNESS_MIN = -30.0
DARK_ROCK_HALO_RADIUS_M = 5.0
DARK_ROCK_HALO_DENSITY_MIN = 0.10
DARK_ROCK_SATURATION_MAX = 0.24
DARK_ROCK_GREEN_EXCESS_MAX = 15.0
DARK_ROCK_REDNESS_MIN = -17.0
DARK_ROCK_TEXTURE_STD_MIN = 3.0
DARK_ROCK_MIN_AREA_M2 = 1.5
WHITE_OBJECT_BRIGHTNESS = 165.0
WHITE_OBJECT_SATURATION = 0.18
WHITE_OBJECT_REDNESS = -10.0
WHITE_OBJECT_FRACTION = 0.45
MIN_COMPONENT_AREA_M2 = 1.0
REEF_FOAM_CLUSTER_RADIUS_M = 2.0
REEF_FOAM_CONTEXT_RADIUS_M = 8.0
REEF_FOAM_CLUSTER_DENSITY_MIN = 0.12
REEF_FOAM_ROCK_CONTEXT_MIN = 0.015
EXPOSED_ROCK_RGBA = [245, 158, 11, 230]
SUBMERGED_ROCK_RGBA = [219, 39, 119, 210]

AERIAL_CACHE_ROOT = REPO_ROOT / "data" / "cache" / "detail-aerial"
LOCAL_AERIAL_ROOT = REPO_ROOT / "data" / "raw" / "linz" / "aerial"

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _disk_kernel(radius_px: int) -> np.ndarray:
    radius = max(1, int(radius_px))
    yy, xx = np.ogrid[-radius : radius + 1, -radius : radius + 1]
    kernel = ((xx * xx + yy * yy) <= radius * radius).astype(np.float64)
    total = float(kernel.sum())
    return kernel / total if total > 0 else kernel


def _convolution_density(mask: np.ndarray, radius_px: int) -> np.ndarray:
    """Local density of ``mask`` using a normalised circular convolution kernel."""
    data = np.asarray(mask, dtype=np.float64)
    kernel = _disk_kernel(radius_px)
    return signal.fftconvolve(data, kernel, mode="same")


def _new_standard_api_key() -> str:
    """Client-generated LINZ Basemaps Standard Access dynamic key."""
    timestamp_ms = int(time.time() * 1000)
    time_part = []
    for _ in range(10):
        time_part.append(_CROCKFORD[timestamp_ms % 32])
        timestamp_ms //= 32
    random_part = "".join(secrets.choice(_CROCKFORD) for _ in range(16))
    return ("c" + "".join(reversed(time_part)) + random_part).lower()


def _world_px(lon: float, lat: float, zoom: int) -> tuple[float, float]:
    n = 256.0 * (2**zoom)
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def _meters_per_pixel(lat: float, zoom: int) -> float:
    return 40075016.686 * math.cos(math.radians(lat)) / (256.0 * (2**zoom))


def _load_tile(
    zoom: int,
    tx: int,
    ty: int,
    *,
    cache_root: Path,
    online: bool,
    api_key: str | None,
    timeout: float = 15.0,
) -> tuple[Image.Image | None, bool]:
    """Return (image, fetched_live)."""
    path = cache_root / str(zoom) / str(tx) / f"{ty}.webp"
    if path.exists() and path.stat().st_size > 12:
        try:
            return Image.open(path).convert("RGB"), False
        except Exception:
            pass
    if not online or not api_key:
        return None, False
    url = (
        "https://basemaps.linz.govt.nz/v1/tiles/aerial/WebMercatorQuad/"
        f"{zoom}/{tx}/{ty}.webp?api={api_key}"
    )
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "fishmap-hobby/0.1 (local rock detection)"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
        if len(data) <= 12:
            return None, False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return Image.open(BytesIO(data)).convert("RGB"), True
    except Exception:
        return None, False


def _stitch_crop(
    world_bounds: tuple[float, float, float, float],
    zoom: int,
    margin_px: int,
    *,
    cache_root: Path,
    online: bool,
    api_key: str | None,
) -> tuple[np.ndarray, tuple[int, int, int, int], int] | None:
    x0, y_north, x1, y_south = world_bounds
    crop_x0 = math.floor(x0 - margin_px)
    crop_x1 = math.ceil(x1 + margin_px)
    crop_y0 = math.floor(y_north - margin_px)
    crop_y1 = math.ceil(y_south + margin_px)
    width = crop_x1 - crop_x0
    height = crop_y1 - crop_y0
    if width <= 0 or height <= 0 or width * height > 12_000_000:
        return None
    tile_x0 = math.floor(crop_x0 / 256)
    tile_x1 = math.floor((crop_x1 - 1) / 256)
    tile_y0 = math.floor(crop_y0 / 256)
    tile_y1 = math.floor((crop_y1 - 1) / 256)
    canvas = Image.new("RGB", (width, height), (0, 0, 0))
    tiles = [
        (tx, ty)
        for tx in range(tile_x0, tile_x1 + 1)
        for ty in range(tile_y0, tile_y1 + 1)
    ]

    def load(item: tuple[int, int]):
        tx, ty = item
        return tx, ty, *_load_tile(
            zoom,
            tx,
            ty,
            cache_root=cache_root,
            online=online,
            api_key=api_key,
        )

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(tiles)))) as pool:
        results = list(pool.map(load, tiles))
    fetched = 0
    for tx, ty, image, live in results:
        if image is None:
            return None
        if live:
            fetched += 1
        canvas.paste(image, (int(tx * 256 - crop_x0), int(ty * 256 - crop_y0)))
    return np.asarray(canvas).astype(np.float32), (
        crop_x0,
        crop_y0,
        crop_x1,
        crop_y1,
    ), fetched


def _site_world_bounds(run, zoom: int) -> tuple[float, float, float, float]:
    wb = run.site.wgs84_bounds
    xw, yn = _world_px(wb["west"], wb["north"], zoom)
    xe, ys = _world_px(wb["east"], wb["south"], zoom)
    return xw, yn, xe, ys


def _box_world_bounds(
    run,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    zoom: int,
) -> tuple[float, float, float, float]:
    site = run.site
    sx0, syn, sx1, sys_ = _site_world_bounds(run, zoom)
    total_m_x = site.nx * site.dx
    total_m_y = site.ny * site.dy
    local_x0 = site.x0 + gx0 * CELL_SIZE_M
    local_x1 = site.x0 + gx1 * CELL_SIZE_M
    local_y0 = site.y0 + gy0 * CELL_SIZE_M
    local_y1 = site.y0 + gy1 * CELL_SIZE_M
    fx0 = (local_x0 - site.x0) / total_m_x
    fx1 = (local_x1 - site.x0) / total_m_x
    fy0 = (local_y0 - site.y0) / total_m_y
    fy1 = (local_y1 - site.y0) / total_m_y
    x0 = sx0 + fx0 * (sx1 - sx0)
    x1 = sx0 + fx1 * (sx1 - sx0)
    y_south = syn + (1.0 - fy0) * (sys_ - syn)
    y_north = syn + (1.0 - fy1) * (sys_ - syn)
    return x0, y_north, x1, y_south


def load_box_aerial(
    run,
    *,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    enable_fetch: bool = True,
) -> dict[str, Any] | None:
    """Fetch/stitch a zoom-19 (or local fallback) aerial crop for a detail box."""
    site = run.site
    lat_center = 0.5 * (site.wgs84_bounds["north"] + site.wgs84_bounds["south"])
    attempts: list[tuple[int, bool, Path]] = []
    if enable_fetch:
        attempts.append((PRIMARY_ZOOM, True, AERIAL_CACHE_ROOT))
    attempts.append((FALLBACK_ZOOM, False, LOCAL_AERIAL_ROOT))
    for zoom, online, cache_root in attempts:
        mpp = _meters_per_pixel(lat_center, zoom)
        margin_px = max(4, int(math.ceil(MARGIN_M / mpp)))
        box_world = _box_world_bounds(run, gx0, gy0, gx1, gy1, zoom)
        api_key = _new_standard_api_key() if online else None
        stitched = _stitch_crop(
            box_world,
            zoom,
            margin_px,
            cache_root=cache_root,
            online=online,
            api_key=api_key,
        )
        if stitched is not None:
            arr, crop_world, fetched = stitched
            return {
                "zoom": zoom,
                "online": online,
                "cache_root": cache_root,
                "arr": arr,
                "crop_world": crop_world,
                "box_world": box_world,
                "fetched_tiles": fetched,
                "margin_m": round(MARGIN_M, 1),
                "pixel_size_m": round(mpp, 3),
            }
    return None


def box_pixel_bounds(chosen: dict[str, Any]) -> tuple[int, int, int, int]:
    """Pixel slice of the selected box inside a stitched aerial crop."""
    arr = chosen["arr"]
    height, width = arr.shape[:2]
    crop_x0, crop_y0, _crop_x1, _crop_y1 = chosen["crop_world"]
    bx0, by0, bx1, by1 = chosen["box_world"]
    mask_x0 = max(0, int(math.floor(bx0)) - crop_x0)
    mask_x1 = min(width, int(math.ceil(bx1)) - crop_x0)
    mask_y0 = max(0, int(math.floor(by0)) - crop_y0)
    mask_y1 = min(height, int(math.ceil(by1)) - crop_y0)
    return mask_x0, mask_y0, mask_x1, mask_y1


def detect_rocks(
    run,
    *,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    hires_water: np.ndarray | None,
    enable_fetch: bool = True,
) -> tuple[np.ndarray, str | None, dict[str, Any]]:
    nx = gx1 - gx0
    ny = gy1 - gy0
    empty = np.zeros((ny, nx), dtype=np.float32)
    if hires_water is None:
        return empty, None, {
            "source": "unavailable",
            "reason": "no high-resolution chart mask",
        }

    chosen = load_box_aerial(
        run,
        gx0=gx0,
        gy0=gy0,
        gx1=gx1,
        gy1=gy1,
        enable_fetch=enable_fetch,
    )
    if chosen is None:
        return empty, None, {
            "source": "unavailable",
            "reason": "no aerial tiles available",
        }

    zoom = int(chosen["zoom"])
    arr = chosen["arr"]
    crop_x0, crop_y0, crop_x1, crop_y1 = chosen["crop_world"]
    bx0, by0, bx1, by1 = chosen["box_world"]
    height, width = arr.shape[:2]
    sx0, syn, sx1, sys_ = _site_world_bounds(run, zoom)

    px = np.arange(width, dtype=np.float64) + crop_x0 + 0.5
    py = np.arange(height, dtype=np.float64) + crop_y0 + 0.5
    fx = (px - sx0) / (sx1 - sx0)
    fy = (py - syn) / (sys_ - syn)
    inside_x = (fx >= 0.0) & (fx < 1.0)
    inside_y = (fy >= 0.0) & (fy < 1.0)
    h_mask, w_mask = hires_water.shape
    iw = np.clip((fx * w_mask).astype(np.int32), 0, w_mask - 1)
    ih = np.clip((fy * h_mask).astype(np.int32), 0, h_mask - 1)
    chart_water = hires_water[np.ix_(ih, iw)]
    chart_water &= np.outer(inside_y, inside_x)

    red = arr[..., 0]
    green = arr[..., 1]
    blue = arr[..., 2]
    brightness = (red + green + blue) / 3.0
    redness = red - (green + blue) / 2.0
    max_channel = np.maximum(np.maximum(red, green), blue)
    min_channel = np.minimum(np.minimum(red, green), blue)
    saturation = (max_channel - min_channel) / (max_channel + 1e-3)

    # Local texture (5x5 luminance standard deviation) suppresses smooth beach
    # sand and flat shallow sediment while retaining rough rock/reef surfaces.
    mean_lum = ndimage.uniform_filter(brightness, size=5)
    mean_sq = ndimage.uniform_filter(brightness * brightness, size=5)
    texture = np.sqrt(np.maximum(mean_sq - mean_lum * mean_lum, 0.0))
    green_excess = 2.0 * green - red - blue

    # Exposed rock: mineral/bright, low-saturation textured land pixels close to
    # the chart waterline. Kelp is submerged and dark green/brown, so it fails
    # the mineral colour tests.
    inside = np.outer(inside_y, inside_x)
    land = inside & ~chart_water
    pixel_size_m = float(chosen["pixel_size_m"])
    distance_to_water_m = (
        ndimage.distance_transform_edt(~chart_water) * pixel_size_m
    )
    exposed_candidate = (
        land
        & (distance_to_water_m <= EXPOSED_NEAR_WATER_M)
        & (saturation < MINERAL_SATURATION_MAX)
        & (redness > MINERAL_REDNESS_MIN)
        & (brightness > MINERAL_BRIGHTNESS_MIN)
        & (green_excess < MINERAL_GREEN_EXCESS_MAX)
        & (texture >= EXPOSED_TEXTURE_STD_MIN)
    )

    # Submerged/awash rock: only bright, low-saturation mineral pixels inside the
    # water mask. Dark green/brown kelp beds are deliberately excluded.
    submerged_candidate = (
        chart_water
        & (saturation < SUBMERGED_SATURATION_MAX)
        & (redness > SUBMERGED_REDNESS_MIN)
        & (brightness > SUBMERGED_BRIGHTNESS_MIN)
        & (brightness < SUBMERGED_BRIGHTNESS_MAX)
        & (texture >= SUBMERGED_TEXTURE_STD_MIN)
    )
    candidate = exposed_candidate | submerged_candidate
    white_pixels = (
        chart_water
        & (brightness > WHITE_OBJECT_BRIGHTNESS)
        & (saturation < WHITE_OBJECT_SATURATION)
        & (redness > WHITE_OBJECT_REDNESS)
    )
    min_pixels = max(6, int(round(MIN_COMPONENT_AREA_M2 / (pixel_size_m**2))))
    labels, component_count = ndimage.label(candidate)
    if component_count:
        sizes = np.bincount(labels.ravel())
        white_counts = np.bincount(
            labels.ravel(), weights=white_pixels.reshape(-1).astype(np.float64)
        )
        white_fraction = white_counts / np.maximum(sizes, 1)
        keep = (sizes >= min_pixels) & (
            white_fraction < WHITE_OBJECT_FRACTION
        )
        keep[0] = False
        filtered = keep[labels]
        kept_components = int(np.count_nonzero(keep))
        white_objects_removed = int(
            np.count_nonzero(
                (sizes >= min_pixels)
                & (white_fraction >= WHITE_OBJECT_FRACTION)
            )
        )
    else:
        filtered = candidate
        kept_components = 0
        white_objects_removed = 0
    exposed = filtered & exposed_candidate
    submerged = filtered & submerged_candidate

    # Dark emergent/awash rock (volcanic rock heads, reef stacks) is often too
    # dark for the bright mineral test. Accept only either a very neutral dark
    # mineral core or a dark neutral core surrounded by a whitewater foam halo
    # (circular convolution kernel), which distinguishes it from open kelp.
    foam_halo_mask = (
        chart_water
        & (brightness > DARK_ROCK_HALO_BRIGHTNESS_MIN)
        & (saturation < DARK_ROCK_HALO_SATURATION_MAX)
        & (redness > DARK_ROCK_HALO_REDNESS_MIN)
    )
    halo_radius_px = max(
        2, int(round(DARK_ROCK_HALO_RADIUS_M / pixel_size_m))
    )
    foam_halo_density = _convolution_density(foam_halo_mask, halo_radius_px)
    dark_strong_candidate = (
        chart_water
        & (brightness >= 35.0)
        & (brightness <= 130.0)
        & (saturation < DARK_ROCK_STRONG_SATURATION_MAX)
        & (green_excess < DARK_ROCK_STRONG_GREEN_EXCESS_MAX)
        & (redness > DARK_ROCK_STRONG_REDNESS_MIN)
        & (texture >= DARK_ROCK_STRONG_TEXTURE_STD_MIN)
    )
    dark_halo_candidate = (
        chart_water
        & (brightness >= 35.0)
        & (brightness <= 145.0)
        & (saturation < DARK_ROCK_SATURATION_MAX)
        & (green_excess < DARK_ROCK_GREEN_EXCESS_MAX)
        & (redness > DARK_ROCK_REDNESS_MIN)
        & (texture >= DARK_ROCK_TEXTURE_STD_MIN)
        & (foam_halo_density >= DARK_ROCK_HALO_DENSITY_MIN)
    )
    dark_candidate = dark_strong_candidate | dark_halo_candidate
    dark_labels, dark_component_count = ndimage.label(dark_candidate)
    if dark_component_count:
        dark_sizes = np.bincount(dark_labels.ravel())
        dark_min_pixels = max(
            6, int(round(DARK_ROCK_MIN_AREA_M2 / (pixel_size_m**2)))
        )
        dark_keep = dark_sizes >= dark_min_pixels
        dark_keep[0] = False
        dark_rock = dark_keep[dark_labels]
    else:
        dark_rock = dark_candidate

    # Convolutional context stage: whitewater is a reef/depth signal only when
    # it forms a dense foam cluster near rock/shallow-reef context. Isolated
    # sun glints over open water have neither and are rejected.
    rock_context_mask = exposed | submerged | dark_rock
    cluster_radius_px = max(
        2, int(round(REEF_FOAM_CLUSTER_RADIUS_M / pixel_size_m))
    )
    context_radius_px = max(
        2, int(round(REEF_FOAM_CONTEXT_RADIUS_M / pixel_size_m))
    )
    foam_cluster_density = _convolution_density(
        white_pixels, cluster_radius_px
    )
    rock_context_density = _convolution_density(
        rock_context_mask, context_radius_px
    )
    reef_foam = (
        white_pixels
        & (foam_cluster_density >= REEF_FOAM_CLUSTER_DENSITY_MIN)
        & (rock_context_density >= REEF_FOAM_ROCK_CONTEXT_MIN)
    )
    unqualified_white = white_pixels & ~reef_foam
    combined_rock = filtered | dark_rock | reef_foam

    # Pixel-level mask cropped to the selected box for crisp display on the map.
    mask_x0, mask_y0, mask_x1, mask_y1 = box_pixel_bounds(chosen)
    box_pixels = combined_rock[mask_y0:mask_y1, mask_x0:mask_x1]
    box_exposed = (exposed | dark_rock)[mask_y0:mask_y1, mask_x0:mask_x1]
    box_submerged = (submerged | reef_foam)[mask_y0:mask_y1, mask_x0:mask_x1]
    mask_height, mask_width = box_pixels.shape
    rock_image: str | None = None
    if box_pixels.any():
        rgba = np.zeros((mask_height, mask_width, 4), dtype=np.uint8)
        rgba[box_submerged] = SUBMERGED_ROCK_RGBA
        rgba[box_exposed] = EXPOSED_ROCK_RGBA
        buffer = BytesIO()
        Image.fromarray(rgba, mode="RGBA").save(
            buffer, format="PNG", optimize=True
        )
        rock_image = (
            "data:image/png;base64,"
            + base64.b64encode(buffer.getvalue()).decode("ascii")
        )

    rock_fraction = np.zeros((ny, nx), dtype=np.float32)
    span_x = bx1 - bx0
    span_y = by1 - by0
    for j in range(ny):
        # Model j=0 is south, image/world y increases south.
        y_top = by0 + (1.0 - (j + 1) / ny) * span_y
        y_bottom = by0 + (1.0 - j / ny) * span_y
        row0 = max(0, int(math.floor(y_top)) - crop_y0)
        row1 = min(height, int(math.ceil(y_bottom)) - crop_y0)
        for i in range(nx):
            x_left = bx0 + (i / nx) * span_x
            x_right = bx0 + ((i + 1) / nx) * span_x
            col0 = max(0, int(math.floor(x_left)) - crop_x0)
            col1 = min(width, int(math.ceil(x_right)) - crop_x0)
            if row1 <= row0 or col1 <= col0:
                continue
            block = combined_rock[row0:row1, col0:col1]
            if block.size:
                rock_fraction[j, i] = float(block.mean())

    diagnostics = {
        "source": f"LINZ aerial z{zoom}" + ("" if chosen["online"] else " (local cache)"),
        "zoom": zoom,
        "fetch_zoom": PRIMARY_ZOOM if enable_fetch else None,
        "fetched_tiles_live": int(chosen["fetched_tiles"]),
        "margin_m": chosen["margin_m"],
        "pixel_size_m": chosen["pixel_size_m"],
        "exposed_near_water_m": EXPOSED_NEAR_WATER_M,
        "mineral_saturation_max": MINERAL_SATURATION_MAX,
        "mineral_redness_min": MINERAL_REDNESS_MIN,
        "mineral_brightness_min": MINERAL_BRIGHTNESS_MIN,
        "mineral_green_excess_max": MINERAL_GREEN_EXCESS_MAX,
        "exposed_texture_std_min": EXPOSED_TEXTURE_STD_MIN,
        "submerged_saturation_max": SUBMERGED_SATURATION_MAX,
        "submerged_redness_min": SUBMERGED_REDNESS_MIN,
        "submerged_brightness_min": SUBMERGED_BRIGHTNESS_MIN,
        "submerged_brightness_max": SUBMERGED_BRIGHTNESS_MAX,
        "submerged_texture_std_min": SUBMERGED_TEXTURE_STD_MIN,
        "white_object_fraction": WHITE_OBJECT_FRACTION,
        "white_objects_removed": white_objects_removed,
        "reef_foam_cluster_radius_m": REEF_FOAM_CLUSTER_RADIUS_M,
        "reef_foam_context_radius_m": REEF_FOAM_CONTEXT_RADIUS_M,
        "reef_foam_cluster_density_min": REEF_FOAM_CLUSTER_DENSITY_MIN,
        "reef_foam_rock_context_min": REEF_FOAM_ROCK_CONTEXT_MIN,
        "dark_rock_halo_radius_m": DARK_ROCK_HALO_RADIUS_M,
        "dark_rock_halo_density_min": DARK_ROCK_HALO_DENSITY_MIN,
        "min_component_area_m2": MIN_COMPONENT_AREA_M2,
        "min_component_pixels": min_pixels,
        "candidate_pixels": int(combined_rock.sum()),
        "exposed_rock_pixels": int(exposed.sum()),
        "dark_rock_pixels": int(dark_rock.sum()),
        "submerged_rock_pixels": int(submerged.sum()),
        "reef_foam_pixels": int(reef_foam.sum()),
        "unqualified_white_rejected_pixels": int(unqualified_white.sum()),
        "exposed_rock_area_m2": round(
            float((exposed | dark_rock).sum()) * (pixel_size_m**2), 2
        ),
        "dark_rock_area_m2": round(
            float(dark_rock.sum()) * (pixel_size_m**2), 2
        ),
        "submerged_rock_area_m2": round(
            float(submerged.sum()) * (pixel_size_m**2), 2
        ),
        "reef_foam_area_m2": round(
            float(reef_foam.sum()) * (pixel_size_m**2), 2
        ),
        "box_detected_pixels": int(box_pixels.sum()),
        "box_detected_area_m2": round(
            float(box_pixels.sum()) * (pixel_size_m**2), 2
        ),
        "pixel_mask_width": mask_width,
        "pixel_mask_height": mask_height,
        "kept_components": kept_components,
        "method": (
            "Separate exposed and submerged rock from kelp: exposed rock is "
            "low-saturation, bright mineral-coloured textured land within 10 m "
            "of chart water; submerged rock is bright, low-saturation mineral "
            "texture inside chart water, rejecting dark green/brown kelp. "
            "Also detect dark emergent/awash rock heads using a very neutral "
            "mineral core or a dark neutral core surrounded by a 5 m whitewater "
            "halo convolution kernel, which rejects open kelp. Then apply "
            "circular convolution context kernels: clustered whitewater is "
            "accepted as reef foam only when it lies near rock/shallow-reef "
            "context, while isolated/open-water sun glint is rejected. Remove "
            "isolated specks and mostly white foam/boat-like components; return "
            "the pixel-level mask (orange = exposed/dark emergent rock, magenta "
            "= submerged/reef foam) and aggregate coverage per 10 m simulation "
            "cell."
        ),
        "limitations": [
            "colour/texture + convolution heuristic, not a trained rock classifier",
            "dark kelp is rejected by mineral-colour tests; dark foam-haloed rock can still pick up kelp close to shorebreak foam, and bright foam clusters near shallow sand can still produce false positives",
            "exposed rocks are flagged only within 10 m of chart water; inland rock is not classified",
            "zoom 19 tiles fetched on demand and cached; offline fallback is lower-resolution zoom 17",
            "not a survey-grade navigation hazard layer",
        ],
    }
    return rock_fraction, rock_image, diagnostics
