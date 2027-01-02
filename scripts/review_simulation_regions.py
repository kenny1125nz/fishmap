#!/usr/bin/env python3
"""Render and audit dynamic 2D simulation fields across characteristic regions.

For a configurable list of 5-10 representative coastal/harbour/offshore
regions, this script computes the active on-demand 2D grid at several zoom
levels and produces:

* per-region and contact-sheet PNGs with current-speed colours + direction
  arrows (north up, same palette scale as the viewer);
* a structured JSON record of speeds, direction turning, nearshore speed
  ratios, onshore-flow leakage and cross-level jumps;
* an automatic markdown issue table and an HTML index for visual review.

The review is deliberately diagnostic only: it never edits hydro model code.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

from fishmap.config import REPO_ROOT
from fishmap.contracts.grid import wgs84_to_nztm2000
from fishmap.query.nest2d import Nest2DService

REGIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "offshore_cook_strait",
        "name": "Offshore Cook Strait",
        "lat": -41.65,
        "lon": 174.60,
        "expect": "ocean",
        "note": "Open water background west of Wellington",
    },
    {
        "id": "makara_west_coast",
        "name": "Makara west coast",
        "lat": -41.2450,
        "lon": 174.6380,
        "expect": "coast",
        "note": "Exposed west coast / open bay",
    },
    {
        "id": "ohariu_bay",
        "name": "Ohariu Bay",
        "lat": -41.1988,
        "lon": 174.7203,
        "expect": "coast",
        "note": "Open embayment north of Makara",
    },
    {
        "id": "cape_terawhiti",
        "name": "Cape Terawhiti",
        "lat": -41.3216,
        "lon": 174.6340,
        "expect": "coast",
        "note": "Exposed headland into Cook Strait",
    },
    {
        "id": "sinclair_head",
        "name": "Sinclair Head",
        "lat": -41.3654,
        "lon": 174.7187,
        "expect": "coast",
        "note": "South coast headland",
    },
    {
        "id": "wellington_harbour_inner",
        "name": "Wellington Harbour inner",
        "lat": -41.2850,
        "lon": 174.8300,
        "expect": "harbour",
        "note": "Enclosed harbour basin",
    },
    {
        "id": "petone_harbour_north",
        "name": "Petone / harbour north",
        "lat": -41.2323,
        "lon": 174.8823,
        "expect": "harbour",
        "note": "Shallow northern harbour basin",
    },
    {
        "id": "lowry_bay",
        "name": "Lowry Bay",
        "lat": -41.2862,
        "lon": 174.8898,
        "expect": "harbour",
        "note": "Eastern harbour bay",
    },
    {
        "id": "ngauranga_channel",
        "name": "Ngauranga channel",
        "lat": -41.2653,
        "lon": 174.7877,
        "expect": "harbour",
        "note": "Western harbour channel / constriction",
    },
    {
        "id": "baring_head",
        "name": "Baring Head",
        "lat": -41.4167,
        "lon": 174.8936,
        "expect": "coast",
        "note": "Exposed south coast",
    },
)

LEVELS: tuple[dict[str, Any], ...] = (
    {"key": "12.5km", "zoom": 7.5, "label": "12.5 km cells"},
    {"key": "4km", "zoom": 9.5, "label": "4 km cells"},
    {"key": "1km", "zoom": 11.5, "label": "1 km cells"},
    {"key": "250m", "zoom": 13.5, "label": "250 m cells"},
    {"key": "100m", "zoom": 14.5, "label": "100 m cells"},
)

SPEED_SCALE_MAX = 0.5
SPEED_PALETTE = (
    (236, 245, 249),
    (180, 220, 235),
    (105, 180, 215),
    (45, 125, 180),
    (235, 185, 95),
    (210, 95, 50),
)
LAND_COLOR = (46, 68, 50)
EXPECT_LABEL = {
    "ocean": {"Open ocean", "Open coast"},
    "coast": {"Open coast", "Coast + sheltered harbour"},
    "harbour": {"Sheltered harbour", "Coast + sheltered harbour"},
}


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _sample_palette(value: float) -> tuple[int, int, int]:
    normalized = max(0.0, min(1.0, math.sqrt(max(value, 0.0) / SPEED_SCALE_MAX)))
    scaled = normalized * (len(SPEED_PALETTE) - 1)
    lower = min(len(SPEED_PALETTE) - 2, int(math.floor(scaled)))
    mix = scaled - lower
    a = SPEED_PALETTE[lower]
    b = SPEED_PALETTE[lower + 1]
    return tuple(int(round(a[k] + (b[k] - a[k]) * mix)) for k in range(3))


def _circular_mean_deg(u: np.ndarray, v: np.ndarray, mask: np.ndarray) -> float | None:
    if not mask.any():
        return None
    uu = float(np.mean(u[mask]))
    vv = float(np.mean(v[mask]))
    if math.hypot(uu, vv) < 1e-12:
        return None
    return (math.degrees(math.atan2(uu, vv)) + 360.0) % 360.0


def _circular_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _direction_std_deg(u: np.ndarray, v: np.ndarray, mask: np.ndarray) -> float | None:
    if mask.sum() < 2:
        return None
    mean = _circular_mean_deg(u, v, mask)
    if mean is None:
        return None
    angles = (np.degrees(np.arctan2(u[mask], v[mask])) + 360.0) % 360.0
    diff = (angles - mean + 180.0) % 360.0 - 180.0
    return float(np.sqrt(np.mean(diff * diff)))


def _nearest_wet_point(
    grid, wet: np.ndarray, lat: float, lon: float
) -> tuple[int, int]:
    cx, cy = wgs84_to_nztm2000(lat, lon)
    i = int(np.clip((cx - grid.x0) / grid.dx, 0, grid.nx - 1))
    j = int(np.clip((cy - grid.y0) / grid.dy, 0, grid.ny - 1))
    if wet[j, i]:
        return j, i
    idx = ndimage.distance_transform_edt(
        ~wet, return_distances=False, return_indices=True
    )
    return int(idx[0][j, i]), int(idx[1][j, i])


def analyze_frame(
    service: Nest2DService,
    frame,
    region: dict[str, Any],
    level: dict[str, Any],
    target_time,
) -> dict[str, Any]:
    grid = frame.grid
    wet = np.asarray(frame.wet, dtype=bool)
    u = np.asarray(frame.u, dtype=np.float64)
    v = np.asarray(frame.v, dtype=np.float64)
    speed = np.where(wet, np.hypot(u, v), 0.0)
    diag = frame.diagnostics
    wet_count = int(wet.sum())
    speed_mean = float(speed[wet].mean()) if wet_count else 0.0
    speed_p95 = float(np.percentile(speed[wet], 95)) if wet_count else 0.0
    speed_max = float(speed[wet].max()) if wet_count else 0.0
    direction_mean = _circular_mean_deg(u, v, wet)
    direction_std = _direction_std_deg(u, v, wet)

    near_mask = np.zeros_like(wet, dtype=bool)
    off_mask = np.zeros_like(wet, dtype=bool)
    near_speed_ratio = None
    near_dir_shift = None
    onshore_ratio = None
    coast_tangent_fraction = None
    coast_normal_fraction = None
    if wet.any() and (~wet).any():
        dist = ndimage.distance_transform_edt(wet)
        max_dist = float(dist[wet].max())
        near_mask = wet & (dist > 0.0) & (dist <= 2.5)
        off_mask = wet & (dist >= max(4.0, 0.35 * max_dist))
        if off_mask.sum() < 16:
            off_mask = wet & (dist > max(2.5, 0.1 * max_dist)) & ~near_mask
        if near_mask.sum() >= 20 and off_mask.sum() >= 20:
            near_speed = float(speed[near_mask].mean())
            off_speed = float(speed[off_mask].mean())
            if off_speed > 1e-9:
                near_speed_ratio = near_speed / off_speed
            near_dir = _circular_mean_deg(u, v, near_mask)
            off_dir = _circular_mean_deg(u, v, off_mask)
            if near_dir is not None and off_dir is not None:
                near_dir_shift = _circular_diff(near_dir, off_dir)
        gy, gx = np.gradient(dist)
        mag = np.hypot(gx, gy)
        coast = wet & (dist > 0.0) & (dist <= 2.5) & (mag > 1e-9)
        if coast.any():
            # gradient of distance-to-land points offshore; negative dot is
            # flow toward the coast.
            ux = gx[coast] / mag[coast]
            uy = gy[coast] / mag[coast]
            cspeed = speed[coast]
            onshore = -(u[coast] * ux + v[coast] * uy)
            coast_speed = float(cspeed.mean())
            if coast_speed > 1e-9:
                onshore_ratio = float(np.maximum(onshore, 0.0).mean() / coast_speed)
                valid_speed = cspeed > 1e-9
                if valid_speed.any():
                    tangent_component = -u[coast] * uy + v[coast] * ux
                    normal_component = u[coast] * ux + v[coast] * uy
                    coast_tangent_fraction = float(
                        np.mean(
                            np.abs(tangent_component[valid_speed])
                            / cspeed[valid_speed]
                        )
                    )
                    coast_normal_fraction = float(
                        np.mean(
                            np.abs(normal_component[valid_speed])
                            / cspeed[valid_speed]
                        )
                    )

    pj, pi = _nearest_wet_point(grid, wet, region["lat"], region["lon"])
    point_speed = float(speed[pj, pi]) if wet.any() else 0.0
    point_direction = (
        (math.degrees(math.atan2(u[pj, pi], v[pj, pi])) + 360.0) % 360.0
        if wet.any() and point_speed > 1e-9
        else None
    )
    wind_wave = diag.get("wind_wave") or {}
    model_label = diag.get("coast_model", "")
    labels = {
        "open_ocean_shelf_model": "Open ocean",
        "open_coast_projection_model": "Open coast",
        "sheltered_harbour_tide_model": "Sheltered harbour",
        "mixed_coast_harbour_model": "Coast + sheltered harbour",
    }
    model_name = labels.get(model_label, model_label or "Unknown")

    flags: list[dict[str, str]] = []
    if not wet.any():
        flags.append({"severity": "warning", "code": "all_dry", "detail": "grid has no wet cells"})
    # Coarse regional/overview boxes intentionally span both coast and ocean;
    # only local grids (dx <= 500 m, fixed-context regime scale) are expected
    # to match the point's terrain class.
    if grid.dx <= 500.0 and model_name not in EXPECT_LABEL.get(region["expect"], set()):
        flags.append(
            {
                "severity": "warning",
                "code": "regime_mismatch",
                "detail": f"expected {region['expect']} but got {model_name}",
            }
        )
    if (
        speed_mean >= 0.05
        and near_speed_ratio is not None
        and near_dir_shift is not None
        and near_speed_ratio < 0.8
        and near_dir_shift < 10.0
        and (coast_tangent_fraction is None or coast_tangent_fraction < 0.8)
    ):
        flags.append(
            {
                "severity": "warning",
                "code": "slow_without_turning",
                "detail": (
                    f"near/off speed={near_speed_ratio:.2f}, direction shift={near_dir_shift:.1f}°, "
                    f"coast-tangent alignment={coast_tangent_fraction}"
                ),
            }
        )
    if onshore_ratio is not None and onshore_ratio > 0.2:
        flags.append(
            {
                "severity": "warning",
                "code": "onshore_at_coast",
                "detail": f"mean onshore component / coast speed={onshore_ratio:.2f}",
            }
        )
    if wet_count and speed_mean < 0.01:
        flags.append(
            {"severity": "warning", "code": "stagnant", "detail": f"mean speed={speed_mean:.4f} m/s"}
        )
    if wet.any() and (~wet).any() and direction_std is not None and direction_std < 5.0:
        flags.append(
            {
                "severity": "info",
                "code": "uniform_direction",
                "detail": f"direction std={direction_std:.1f}° with coast present",
            }
        )
    if not wind_wave:
        flags.append(
            {"severity": "warning", "code": "missing_wind_wave_meta", "detail": "no wind_wave diagnostics"}
        )
    if diag.get("parent_dx") is None:
        flags.append(
            {"severity": "warning", "code": "missing_parent", "detail": "no parent_dx in diagnostics"}
        )

    return {
        "region_id": region["id"],
        "region_name": region["name"],
        "level_key": level["key"],
        "level_label": level["label"],
        "zoom": level["zoom"],
        "time": target_time.isoformat(),
        "grid": {
            "site_id": grid.site_id,
            "dx": grid.dx,
            "nx": grid.nx,
            "ny": grid.ny,
            "x0": grid.x0,
            "y0": grid.y0,
        },
        "diagnostics": {
            "model": model_name,
            "coast_model_key": model_label,
            "coastline_class": diag.get("coastline_class"),
            "coastline_metrics": diag.get("coastline_metrics"),
            "parent_type": diag.get("parent_type"),
            "parent_dx": diag.get("parent_dx"),
            "parent_model": diag.get("parent_model"),
            "coast_mask_source": diag.get("coast_mask_source"),
            "wind_wave": wind_wave,
            "shelf_projection": diag.get("shelf_projection"),
            "coastline_steered": diag.get("coastline_steered"),
            "energy_scale": diag.get("energy_scale"),
        },
        "metrics": {
            "wet_cells": wet_count,
            "wet_fraction": round(float(wet.mean()), 4) if wet.size else 0.0,
            "speed_mean": round(speed_mean, 4),
            "speed_p95": round(speed_p95, 4),
            "speed_max": round(speed_max, 4),
            "direction_mean_deg": None if direction_mean is None else round(direction_mean, 2),
            "direction_std_deg": None if direction_std is None else round(direction_std, 2),
            "near_speed_ratio": None if near_speed_ratio is None else round(near_speed_ratio, 3),
            "near_dir_shift_deg": None if near_dir_shift is None else round(near_dir_shift, 2),
            "onshore_ratio": None if onshore_ratio is None else round(onshore_ratio, 3),
            "coast_tangent_fraction": None
            if coast_tangent_fraction is None
            else round(coast_tangent_fraction, 3),
            "coast_normal_fraction": None
            if coast_normal_fraction is None
            else round(coast_normal_fraction, 3),
            "point_speed": round(point_speed, 4),
            "point_direction_deg": None if point_direction is None else round(point_direction, 2),
            "point_cell": [pi, pj],
        },
        "image": f"regions/{region['id']}.png",
        "flags": flags,
    }


def render_tile(
    frame,
    record: dict[str, Any],
    *,
    size: int = 320,
    header: bool = True,
) -> Image.Image:
    grid = frame.grid
    wet = np.asarray(frame.wet, dtype=bool)
    speed = np.where(wet, np.hypot(frame.u, frame.v), 0.0)
    u = np.asarray(frame.u, dtype=np.float64)
    v = np.asarray(frame.v, dtype=np.float64)
    header_h = 68 if header else 0
    footer_h = 22 if header else 0
    map_size = size - 16
    img = Image.new("RGB", (size, map_size + header_h + footer_h), (18, 24, 30))
    draw = ImageDraw.Draw(img)

    # Map area north-up; speed colours only on wet cells.
    rgb = np.zeros((grid.ny, grid.nx, 3), dtype=np.uint8)
    rgb[:, :] = LAND_COLOR
    wet_y, wet_x = np.where(wet)
    for j, i in zip(wet_y.tolist(), wet_x.tolist()):
        rgb[j, i] = _sample_palette(float(speed[j, i]))
    rgb_img = Image.fromarray(np.flipud(rgb), mode="RGB").resize(
        (map_size, map_size), Image.Resampling.NEAREST
    )
    offset_y = header_h + 8
    img.paste(rgb_img, (8, offset_y))

    # Quiver arrows (roughly 8-12 across).  Weak basin/harbour fields still
    # get arrows so direction errors are visible even when speed is near zero.
    step = max(5, min(16, grid.nx // 10))
    cell_px = map_size / grid.nx
    arrow_min_speed = 0.001 if float(speed[wet].max()) < 0.08 else 0.02
    for j in range(step // 2, grid.ny, step):
        for i in range(step // 2, grid.nx, step):
            if not wet[j, i]:
                continue
            sp = float(speed[j, i])
            if sp < arrow_min_speed:
                continue
            ang = math.atan2(u[j, i], v[j, i])
            # pixel vector: +x east, -y north
            x = 8 + (i + 0.5) * cell_px
            y = offset_y + (grid.ny - 1 - j + 0.5) * cell_px
            length = min(cell_px * 3.2, max(4.0, cell_px * 1.2 + 7.0 * math.sqrt(sp / SPEED_SCALE_MAX)))
            dx = math.sin(ang) * length
            dy = -math.cos(ang) * length
            x0, y0 = x - 0.5 * dx, y - 0.5 * dy
            x1, y1 = x + 0.5 * dx, y + 0.5 * dy
            # dark casing then light arrow
            draw.line((x0, y0, x1, y1), fill=(15, 23, 42), width=4)
            draw.line((x0, y0, x1, y1), fill=(255, 255, 255), width=2)
            # arrowhead
            head = max(4.0, min(8.0, length * 0.38))
            left = ang - math.pi * 0.78
            right = ang + math.pi * 0.78
            hx1 = x1 + math.sin(left) * head
            hy1 = y1 - math.cos(left) * head
            hx2 = x1 + math.sin(right) * head
            hy2 = y1 - math.cos(right) * head
            draw.polygon(
                [(x1, y1), (hx1, hy1), (hx2, hy2)],
                fill=(255, 255, 255),
                outline=(15, 23, 42),
            )

    # Marker at the exact region coordinate.
    cx, cy = wgs84_to_nztm2000(
        record["_region_lat"], record["_region_lon"]
    )
    fx = (cx - grid.x0) / (grid.nx * grid.dx)
    fy = (cy - grid.y0) / (grid.ny * grid.dy)
    mx = 8 + fx * map_size
    my = offset_y + (1.0 - fy) * map_size
    if 8 <= mx <= size - 8 and offset_y <= my <= offset_y + map_size:
        draw.ellipse((mx - 5, my - 5, mx + 5, my + 5), outline=(255, 255, 255), width=2)
        draw.ellipse((mx - 2, my - 2, mx + 2, my + 2), fill=(250, 204, 21))

    if header:
        title_font = _font(15, bold=True)
        small_font = _font(11)
        diag = record["diagnostics"]
        metrics = record["metrics"]
        draw.rectangle((0, 0, size, header_h), fill=(15, 23, 42))
        draw.text((8, 5), f"{record['region_name']} · {record['level_key']}",
                  fill=(248, 250, 252), font=title_font)
        draw.text(
            (8, 24),
            f"{diag['model']} · parent {diag['parent_dx'] and int(round(diag['parent_dx']))} m",
            fill=(186, 230, 253),
            font=small_font,
        )
        near = metrics["near_speed_ratio"]
        turn = metrics["near_dir_shift_deg"]
        extra = (
            f"v̄ {metrics['speed_mean']:.2f} m/s · near/off {near:.2f} · turn {turn:.0f}°"
            if near is not None and turn is not None
            else f"v̄ {metrics['speed_mean']:.2f} m/s · no coast"
        )
        draw.text((8, 40), extra, fill=(203, 213, 225), font=small_font)
        flag_codes = sorted({f["code"] for f in record["flags"] if f["severity"] == "warning"})
        if flag_codes:
            draw.text((8, 53), "⚠ " + ", ".join(flag_codes), fill=(252, 165, 165), font=small_font)
        else:
            draw.text((8, 53), "no automatic warning", fill=(134, 239, 172), font=small_font)
        draw.text(
            (8, header_h + map_size + 11),
            "current speed 0 → 0.5 m/s (sqrt colour scale)",
            fill=(148, 163, 184),
            font=_font(10),
        )
    return img


def render_region_sheet(
    tiles: list[Image.Image],
    region: dict[str, Any],
    records: list[dict[str, Any]],
) -> Image.Image:
    tile_w, tile_h = tiles[0].size
    margin = 12
    title_h = 54
    width = margin + len(tiles) * (tile_w + margin)
    height = title_h + tile_h + margin * 2
    sheet = Image.new("RGB", (width, height), (10, 15, 22))
    draw = ImageDraw.Draw(sheet)
    draw.text(
        (margin, 8),
        f"{region['name']} ({region['lat']:.4f}, {region['lon']:.4f}) · {region['note']}",
        fill=(248, 250, 252),
        font=_font(18, bold=True),
    )
    for idx, tile in enumerate(tiles):
        sheet.paste(tile, (margin + idx * (tile_w + margin), title_h))
    return sheet


def render_contact_sheet(
    sheet_title: str,
    regions: list[dict[str, Any]],
    level_tiles: dict[tuple[str, str], Image.Image],
    *,
    tile_size: int = 300,
) -> Image.Image:
    margin = 10
    title_h = 50
    footer_h = 34
    rows = len(regions)
    cols = len(LEVELS)
    width = margin + cols * (tile_size + margin)
    height = title_h + rows * (tile_size + margin) + footer_h
    sheet = Image.new("RGB", (width, height), (10, 15, 22))
    draw = ImageDraw.Draw(sheet)
    draw.text((margin, 10), sheet_title, fill=(248, 250, 252), font=_font(22, bold=True))
    # Column headings
    for ci, level in enumerate(LEVELS):
        x = margin + ci * (tile_size + margin)
        draw.text((x + 8, 32), level["label"], fill=(147, 197, 253), font=_font(13, bold=True))
    for ri, region in enumerate(regions):
        y = title_h + ri * (tile_size + margin)
        for ci, level in enumerate(LEVELS):
            x = margin + ci * (tile_size + margin)
            tile = level_tiles[(region["id"], level["key"])]
            sheet.paste(tile.resize((tile_size, tile_size), Image.Resampling.LANCZOS), (x, y))
    # Speed legend footer
    legend_x = margin
    legend_y = height - 24
    bar_w = 220
    for k in range(bar_w):
        color = _sample_palette(SPEED_SCALE_MAX * (k / max(bar_w - 1, 1)) ** 2)
        draw.rectangle((legend_x + k, legend_y, legend_x + k + 1, legend_y + 12), fill=color)
    draw.text((legend_x + bar_w + 12, legend_y - 1),
              "current speed (m/s): 0 → 0.1 → 0.25 → 0.5",
              fill=(203, 213, 225), font=_font(12))
    return sheet


def render_issue_markdown(
    metadata: dict[str, Any],
    records: list[dict[str, Any]],
    region_findings: list[dict[str, Any]],
) -> str:
    lines = [
        "# Simulation region review (auto-generated)",
        "",
        f"- Generated: {metadata['generated_at']}",
        f"- Time frame: `{metadata['target_time']}` (time_index={metadata['time_index']})",
        f"- Levels: {', '.join(metadata['levels'])}",
        f"- Regions: {len(metadata['regions'])}",
        "",
        "## Automatic warnings",
        "",
    ]
    warnings: list[str] = []
    for rec in records:
        for flag in rec["flags"]:
            if flag["severity"] == "warning":
                warnings.append(
                    f"- **{rec['region_name']} · {rec['level_key']}**: `{flag['code']}` — {flag['detail']}"
                )
    for finding in region_findings:
        if finding["severity"] == "warning":
            warnings.append(
                f"- **{finding['region_name']}**: `{finding['code']}` — {finding['detail']}"
            )
    lines.extend(warnings or ["- None"])
    lines += [
        "",
        "## Region × level summary",
        "",
        "| Region | Level | Model | Parent | wet% | speed mean/p95 | near/off | turn° | onshore | flags |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for rec in records:
        m = rec["metrics"]
        d = rec["diagnostics"]
        flags = ", ".join(sorted({f["code"] for f in rec["flags"]})) or "—"
        parent = f"{int(round(d['parent_dx']))}m" if d.get("parent_dx") else "—"
        near = "—" if m["near_speed_ratio"] is None else f"{m['near_speed_ratio']:.2f}"
        turn = "—" if m["near_dir_shift_deg"] is None else f"{m['near_dir_shift_deg']:.1f}"
        onshore = "—" if m["onshore_ratio"] is None else f"{m['onshore_ratio']:.2f}"
        lines.append(
            f"| {rec['region_name']} | {rec['level_key']} | {d['model']} | {parent} | "
            f"{100*m['wet_fraction']:.0f} | {m['speed_mean']:.2f}/{m['speed_p95']:.2f} | "
            f"{near} | {turn} | {onshore} | {flags} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_index_html(
    metadata: dict[str, Any],
    records: list[dict[str, Any]],
    region_findings: list[dict[str, Any]],
    sheet_files: list[str],
) -> str:
    rows = []
    for rec in records:
        flags = ", ".join(sorted({f["code"] for f in rec["flags"]})) or "—"
        near = rec["metrics"]["near_speed_ratio"]
        turn = rec["metrics"]["near_dir_shift_deg"]
        near_txt = "" if near is None else f"{near:.2f}"
        turn_txt = "" if turn is None else f"{turn:.1f}°"
        rows.append(
            "<tr>"
            f"<td>{html.escape(rec['region_name'])}</td>"
            f"<td>{html.escape(rec['level_key'])}</td>"
            f"<td>{html.escape(rec['diagnostics']['model'])}</td>"
            f"<td>{rec['metrics']['speed_mean']:.2f}</td>"
            f"<td>{near_txt}</td>"
            f"<td>{turn_txt}</td>"
            f"<td>{html.escape(flags)}</td>"
            "</tr>"
        )
    sheets = "".join(
        f"<h2>{html.escape(Path(name).stem)}</h2><img src=\"{html.escape(name)}\" style=\"max-width:100%;border:1px solid #334155\">"
        for name in sheet_files
    )
    warning_html = "".join(
        f"<li><strong>{html.escape(f['region_name'])}</strong>: "
        f"<code>{html.escape(f['code'])}</code> — {html.escape(f['detail'])}</li>"
        for f in region_findings
        if f["severity"] == "warning"
    ) or "<li>None</li>"
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Fishmap simulation review</title>
<style>
body {{ background:#0b1220; color:#e2e8f0; font-family:system-ui,sans-serif; margin:24px; }}
table {{ border-collapse:collapse; width:100%; font-size:13px; }}
td,th {{ border:1px solid #334155; padding:5px 7px; text-align:left; }}
th {{ background:#1e293b; }}
code {{ color:#fca5a5; }}
</style></head><body>
<h1>Simulation region review</h1>
<p>Generated {html.escape(metadata['generated_at'])} · time <code>{html.escape(metadata['target_time'])}</code> ·
levels {html.escape(', '.join(metadata['levels']))}</p>
<h2>Automatic region warnings</h2><ul>{warning_html}</ul>
<h2>Contact sheets</h2>{sheets}
<h2>Per-region sheets</h2><ul>
{''.join(f'<li><a href="regions/{r["id"]}.png">{html.escape(r["name"])}</a></li>' for r in metadata['regions'])}
</ul>
<h2>All records</h2>
<table><thead><tr><th>Region</th><th>Level</th><th>Model</th><th>v mean m/s</th><th>near/off</th><th>turn</th><th>flags</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--time-index", type=int, default=9)
    parser.add_argument("--tile-size", type=int, default=320)
    parser.add_argument("--contact-tile-size", type=int, default=300)
    parser.add_argument("--limit-regions", type=int, default=None)
    args = parser.parse_args()

    service = Nest2DService()
    times = service._times_list()
    if not 0 <= args.time_index < len(times):
        raise SystemExit(f"--time-index must be 0..{len(times)-1}")
    target_time = times[args.time_index]
    stamp = target_time.astimezone().strftime("%Y%m%d")
    out = args.output_dir or (
        REPO_ROOT / "data" / "review" / "simulation-review" / f"time{args.time_index}-{stamp}"
    )
    (out / "regions").mkdir(parents=True, exist_ok=True)
    (out / "sheets").mkdir(parents=True, exist_ok=True)
    regions = list(REGIONS[: args.limit_regions] if args.limit_regions else REGIONS)
    records: list[dict[str, Any]] = []
    tiles: dict[tuple[str, str], Image.Image] = {}
    started = time.time()

    for ri, region in enumerate(regions, start=1):
        region_records: list[dict[str, Any]] = []
        region_tiles: list[Image.Image] = []
        for level in LEVELS:
            t0 = time.time()
            grid, _level_meta = service._grid_for_view(
                region["lat"], region["lon"], level["zoom"]
            )
            frame = service._compute_frame(grid, target_time)
            record = analyze_frame(service, frame, region, level, target_time)
            record["runtime_seconds"] = round(time.time() - t0, 2)
            record["_region_lat"] = region["lat"]
            record["_region_lon"] = region["lon"]
            record["image"] = f"regions/{region['id']}.png"
            records.append(record)
            region_records.append(record)
            tile = render_tile(
                frame, record, size=args.tile_size, header=True
            )
            tiles[(region["id"], level["key"])] = tile
            region_tiles.append(tile)
            print(
                f"[{ri}/{len(regions)}] {region['name']:24s} {level['key']:6s} "
                f"model={record['diagnostics']['model']:18s} "
                f"v={record['metrics']['speed_mean']:.2f} "
                f"flags={','.join(f['code'] for f in record['flags']) or '-'} "
                f"({record['runtime_seconds']:.1f}s)",
                flush=True,
            )
        sheet = render_region_sheet(region_tiles, region, region_records)
        sheet.save(out / "regions" / f"{region['id']}.png")

    # Cross-level checks per region.
    region_findings: list[dict[str, Any]] = []
    for region in regions:
        recs = [r for r in records if r["region_id"] == region["id"]]
        models = [r["diagnostics"]["model"] for r in recs]
        if len(set(models)) > 1:
            region_findings.append(
                {
                    "severity": "info",
                    "region_id": region["id"],
                    "region_name": region["name"],
                    "code": "regime_sequence",
                    "detail": " → ".join(f"{r['level_key']}:{r['diagnostics']['model']}" for r in recs),
                }
            )
        for prev, cur in zip(recs, recs[1:]):
            pm = prev["metrics"]
            cm = cur["metrics"]
            if (
                prev["grid"]["dx"] < 10000.0
                and cur["grid"]["dx"] < 10000.0
                and pm["point_direction_deg"] is not None
                and cm["point_direction_deg"] is not None
                and pm["point_speed"] > 0.03
                and cm["point_speed"] > 0.03
            ):
                jump = _circular_diff(pm["point_direction_deg"], cm["point_direction_deg"])
                if jump > 35.0:
                    region_findings.append(
                        {
                            "severity": "warning",
                            "region_id": region["id"],
                            "region_name": region["name"],
                            "code": "point_direction_jump",
                            "detail": (
                                f"{prev['level_key']}→{cur['level_key']}: "
                                f"{jump:.1f}° at point "
                                f"({pm['point_direction_deg']:.0f}°→{cm['point_direction_deg']:.0f}°)"
                            ),
                        }
                    )
            if pm["point_speed"] > 0.01 and cm["point_speed"] > 0.01:
                ratio = cm["point_speed"] / pm["point_speed"]
                if ratio > 2.0 or ratio < 0.5:
                    region_findings.append(
                        {
                            "severity": "info",
                            "region_id": region["id"],
                            "region_name": region["name"],
                            "code": "point_speed_jump",
                            "detail": f"{prev['level_key']}→{cur['level_key']}: speed ×{ratio:.2f}",
                        }
                    )

    # Contact sheets: five regions per sheet so each sheet stays readable.
    sheet_files: list[str] = []
    group_size = 5
    for gi in range(0, len(regions), group_size):
        group = regions[gi : gi + group_size]
        sheet_name = f"sheets/sheet_{gi // group_size + 1}.png"
        sheet_img = render_contact_sheet(
            f"Simulation review · regions {gi + 1}-{gi + len(group)} · {target_time.strftime('%Y-%m-%d %H:%M')}",
            group,
            tiles,
            tile_size=args.contact_tile_size,
        )
        sheet_img.save(out / sheet_name)
        sheet_files.append(sheet_name)

    metadata = {
        "generated_at": target_time.astimezone().isoformat(),
        "target_time": target_time.isoformat(),
        "time_index": args.time_index,
        "levels": [level["label"] for level in LEVELS],
        "regions": [
            {k: v for k, v in region.items()} for region in regions
        ],
        "elapsed_seconds": round(time.time() - started, 2),
    }
    for rec in records:
        rec.pop("_region_lat", None)
        rec.pop("_region_lon", None)
    (out / "summary.json").write_text(
        json.dumps(
            {
                "metadata": metadata,
                "records": records,
                "region_findings": region_findings,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (out / "review.md").write_text(
        render_issue_markdown(metadata, records, region_findings),
        encoding="utf-8",
    )
    (out / "index.html").write_text(
        render_index_html(metadata, records, region_findings, sheet_files),
        encoding="utf-8",
    )
    print(f"Wrote review: {out} ({metadata['elapsed_seconds']:.1f}s)")
    print(f"  {out / 'review.md'}")
    print(f"  {out / 'index.html'}")
    for name in sheet_files:
        print(f"  {out / name}")


if __name__ == "__main__":
    main()
