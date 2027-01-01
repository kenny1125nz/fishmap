"""Illustrative underwater-structure image generation POC (local RTX only).

Uses local SDXL-Turbo on the RTX 3060 with a scientific 3D-cutaway reference
prompt. No external image API/token is called by the public site. Falls back to
a deterministic schematic if torch/diffusers/model are unavailable.
The output is explicitly illustrative/synthetic and is not used by the
simulation.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from fishmap.config import REPO_ROOT

HF_HOME = REPO_ROOT / "data" / "cache" / "huggingface"
os.environ.setdefault("HF_HOME", str(HF_HOME))

MODEL_ID = "stabilityai/sdxl-turbo"
ILLUSTRATION_VERSION = 7
IMAGE_SIZE = 512
CACHE_DIR = REPO_ROOT / "data" / "cache" / "illustrations"

# Scientific cutaway prompt adapted from the reference image-generation brief,
# trimmed to fit the CLIP 77-token window (depth is substituted per detail box).
_PROMPT_TEMPLATE = (
    "Scientific 3D cutaway of shallow underwater seabed under choppy foamy "
    "ocean, {depth} m deep, rocky outcrops, rocky sandy seabed, transparent "
    "water column, colour-coded current streamlines and eddies, whitewater "
    "over rocks, plan-view inset, cross-section inset, north arrow, scale "
    "bar, marine engineering infographic, labels"
)

_PIPELINE = None
_PIPELINE_LOCK = threading.Lock()


def _get_pipeline():
    global _PIPELINE
    if _PIPELINE is not None:
        return _PIPELINE
    with _PIPELINE_LOCK:
        if _PIPELINE is not None:
            return _PIPELINE
        import torch
        from diffusers import AutoPipelineForText2Image

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        pipe = AutoPipelineForText2Image.from_pretrained(
            MODEL_ID,
            torch_dtype=torch.float16,
            variant="fp16",
        )
        device = "cuda" if torch.cuda.is_available() else "cpu"
        pipe.to(device)
        pipe.set_progress_bar_config(disable=True)
        _PIPELINE = pipe
        return pipe


def _build_schematic(
    detail: dict[str, Any],
    *,
    cell_i: int | None = None,
    cell_j: int | None = None,
    size: int = IMAGE_SIZE,
) -> Image.Image:
    nx = int(detail["nx"])
    ny = int(detail["ny"])
    depth = detail.get("depth") or []
    chart_depth = detail.get("chart_depth") or []
    mask = detail.get("mask") or []
    rock_blocked = detail.get("rock_blocked") or []
    rock_fraction = detail.get("rock_fraction") or []
    # Choose a cross-section line through the selected cell (or box centre).
    if nx >= ny:
        j = cell_j if cell_j is not None and 0 <= cell_j < ny else ny // 2
        indices = [j * nx + i for i in range(nx)]
        xs = [(i + 0.5) / nx for i in range(nx)]
    else:
        i = cell_i if cell_i is not None and 0 <= cell_i < nx else nx // 2
        indices = [jj * nx + i for jj in range(ny)]
        xs = [(jj + 0.5) / ny for jj in range(ny)]

    def cell_depth(idx: int) -> float | None:
        value = depth[idx]
        if value is not None:
            return float(value)
        value = chart_depth[idx]
        if value is not None:
            return float(value)
        return None

    depths = [cell_depth(idx) for idx in indices]
    finite = [d for d in depths if d is not None and np.isfinite(d)]
    max_depth = max(finite) if finite else 10.0
    max_depth = max(4.0, min(35.0, max_depth))

    img = Image.new("RGB", (size, size), (18, 110, 145))
    draw = ImageDraw.Draw(img)
    surface_y = int(size * 0.13)
    bottom_y = int(size * 0.93)

    # Water gradient.
    for y in range(size):
        if y < surface_y:
            t = max(0.0, min(1.0, y / max(surface_y, 1)))
            color = (
                int(175 - 55 * t),
                int(218 - 35 * t),
                int(230 - 15 * t),
            )
        else:
            t = min(1.0, (y - surface_y) / max(bottom_y - surface_y, 1))
            color = (
                int(24 + 16 * t),
                int(128 - 35 * t),
                int(165 - 25 * t),
            )
        draw.line([(0, y), (size, y)], fill=color)
    # Simple sky/cloud band above water.
    draw.rectangle([0, 0, size, surface_y], fill=(196, 228, 240))
    draw.rectangle([0, surface_y - 4, size, surface_y + 2], fill=(235, 250, 255))

    def y_for_depth(value: float) -> int:
        t = max(0.0, min(1.0, value / max_depth))
        return int(surface_y + t * (bottom_y - surface_y))

    # Bed profile points across the transect.
    bed_points: list[tuple[int, int]] = []
    for x_frac, idx, d in zip(xs, indices, depths):
        x = int(x_frac * size)
        is_wet = bool(mask[idx])
        is_rock = bool(rock_blocked[idx])
        if is_rock and d is None:
            d = float(chart_depth[idx] or 6.0)
        if d is None:
            # Chart land/dry: top near surface.
            y = surface_y + int(size * 0.02)
        else:
            y = y_for_depth(d)
        bed_points.append((x, y))

    # Fill the seabed/land body below the profile.
    bed_poly = bed_points + [(size, bottom_y + 20), (0, bottom_y + 20)]
    draw.polygon(bed_poly, fill=(128, 111, 82))
    # Darker lower sediment band.
    draw.polygon(
        [(0, int(size * 0.82)), (size, int(size * 0.80)), (size, size), (0, size)],
        fill=(96, 82, 62),
    )

    # Draw rock pinnacles/outcrops at cells with rock.
    for x_frac, idx, d in zip(xs, indices, depths):
        x = int(x_frac * size)
        rf = float(rock_fraction[idx] or 0.0)
        is_rock = bool(rock_blocked[idx]) or rf > 0.08
        if not is_rock:
            continue
        base_depth = d if d is not None else float(chart_depth[idx] or 6.0)
        base_y = y_for_depth(max(base_depth, 0.5))
        if rock_blocked[idx]:
            top_depth = 0.15
        else:
            top_depth = max(0.35, base_depth - min(3.0, base_depth * 0.35))
        top_y = y_for_depth(top_depth)
        half_w = max(4, int(size * 0.015 * (0.6 + min(1.0, rf + 0.3))))
        # Irregular rock polygon, slightly brighter on one side.
        points = [
            (x - half_w, base_y),
            (x - half_w * 0.7, base_y - (base_y - top_y) * 0.55),
            (x - half_w * 0.2, top_y + int((base_y - top_y) * 0.15)),
            (x + half_w * 0.25, top_y),
            (x + half_w * 0.7, top_y + int((base_y - top_y) * 0.35)),
            (x + half_w, base_y),
        ]
        shade = (92 + int(18 * min(1, rf)), 82 + int(15 * min(1, rf)), 68)
        draw.polygon(points, fill=shade)
        draw.line(points[2:5], fill=(58, 52, 45), width=1)
        # Small rock lumps around the base.
        if rf > 0.25:
            drew = 0
            for k in range(3):
                rx = x + (k - 1) * half_w
                ry = base_y - 2
                r = max(2, half_w // 4)
                draw.ellipse([rx - r, ry - r, rx + r, ry + r], fill=(84, 76, 64))
                drew += 1

    # A few simple fish silhouettes; diffusion will stylise them.
    rng = np.random.default_rng(7)
    for _ in range(5):
        fx = int(rng.uniform(size * 0.18, size * 0.82))
        fy = int(rng.uniform(surface_y + 35, bottom_y - 80))
        length = int(rng.uniform(6, 13))
        color = (28, 66, 82)
        draw.ellipse([fx - length, fy - length // 3, fx + length, fy + length // 3], fill=color)
        draw.polygon(
            [
                (fx - length, fy),
                (fx - length - 6, fy - 5),
                (fx - length - 6, fy + 5),
            ],
            fill=color,
        )

    return img


def _compass_direction(u: float, v: float) -> str:
    if abs(u) < 1e-9 and abs(v) < 1e-9:
        return "calm"
    angle = math.degrees(math.atan2(u, v)) % 360
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int((angle + 22.5) // 45) % 8]


def illustration_summary(detail: dict[str, Any]) -> dict[str, Any]:
    stats = detail.get("stats") or {}
    mask = detail.get("mask") or []
    u = (detail.get("vectors") or {}).get("u") or []
    v = (detail.get("vectors") or {}).get("v") or []
    us = [float(u[i]) for i in range(len(mask)) if mask[i] and u[i] is not None]
    vs = [float(v[i]) for i in range(len(mask)) if mask[i] and v[i] is not None]
    mean_u = float(np.mean(us)) if us else 0.0
    mean_v = float(np.mean(vs)) if vs else 0.0
    mean_speed_cm = math.hypot(mean_u, mean_v) * 100.0
    rock_cells = int(stats.get("rock_cells") or 0)
    wet_cells = int(stats.get("wet_cells") or 0)
    total = int(stats.get("grid_cells") or max(1, len(mask)))
    return {
        "depth_min_m": stats.get("depth_min_m"),
        "depth_max_m": stats.get("depth_max_m"),
        "depth_mean_m": (
            round(
                0.5
                * (
                    float(stats.get("depth_min_m") or 0)
                    + float(stats.get("depth_max_m") or 0)
                ),
                1,
            )
            if stats.get("depth_min_m") is not None
            and stats.get("depth_max_m") is not None
            else None
        ),
        "current_speed_cm_s": round(mean_speed_cm, 2),
        "current_direction": _compass_direction(mean_u, mean_v),
        "surface_speed_cm_s": stats.get("speed_surface_mean_cm_s"),
        "bottom_speed_cm_s": stats.get("speed_bottom_mean_cm_s"),
        "rock_cells": rock_cells,
        "wet_cells": wet_cells,
        "rock_cover_pct": round(100.0 * rock_cells / max(wet_cells, 1), 1),
        "area_pct_wet": round(100.0 * wet_cells / max(total, 1), 1),
    }


class IllustrationService:
    def __init__(self, cache_dir: Path | None = None):
        self._cache_dir = cache_dir or CACHE_DIR
        self._lock = threading.Lock()

    def _key(
        self,
        run_id: str,
        detail: dict[str, Any],
        cell_i: int | None,
        cell_j: int | None,
        seed: int,
    ) -> str:
        base = (
            f"{run_id}:v{ILLUSTRATION_VERSION}:"
            f"{detail.get('gx0')}-{detail.get('gx1')}:"
            f"{detail.get('gy0')}-{detail.get('gy1')}:"
            f"t{detail.get('time_index')}:"
            f"c{cell_i}-{cell_j}:s{seed}"
        )
        return hashlib.sha1(base.encode("utf-8")).hexdigest()[:20]

    def generate(
        self,
        run_id: str,
        detail: dict[str, Any],
        *,
        cell_i: int | None = None,
        cell_j: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        summary = illustration_summary(detail)
        if seed is None:
            seed = int(
                hashlib.sha1(
                    f"{detail.get('gx0')}-{detail.get('gy0')}-{detail.get('time_index')}".encode()
                ).hexdigest()[:8],
                16,
            ) % 2_000_000_000
        key = self._key(run_id, detail, cell_i, cell_j, int(seed))
        directory = self._cache_dir / run_id
        path = directory / f"{key}.png"
        model_used = "schematic_only"
        conditioning = "schematic_only"
        width = IMAGE_SIZE
        height = IMAGE_SIZE
        cached = False
        with self._lock:
            if path.exists() and path.stat().st_size > 100:
                data = path.read_bytes()
                cached = True
                meta_path = path.with_suffix(".json")
                if meta_path.exists():
                    import json

                    try:
                        meta = json.loads(meta_path.read_text())
                        model_used = meta.get("model", model_used)
                        conditioning = meta.get("conditioning", conditioning)
                        width = int(meta.get("width", width))
                        height = int(meta.get("height", height))
                    except Exception:
                        pass
            else:
                directory.mkdir(parents=True, exist_ok=True)
                schematic = _build_schematic(
                    detail, cell_i=cell_i, cell_j=cell_j
                )
                image = schematic
                prompt = None
                try:
                    import torch

                    pipe = _get_pipeline()
                    depth_value = summary.get("depth_mean_m")
                    depth_text = (
                        f"{float(depth_value):.0f}"
                        if depth_value is not None
                        else "5"
                    )
                    prompt = _PROMPT_TEMPLATE.format(depth=depth_text)
                    generator = torch.Generator(
                        device="cuda" if torch.cuda.is_available() else "cpu"
                    ).manual_seed(int(seed))
                    image = pipe(
                        prompt=prompt,
                        num_inference_steps=2,
                        guidance_scale=0.0,
                        width=IMAGE_SIZE,
                        height=IMAGE_SIZE,
                        generator=generator,
                    ).images[0]
                    model_used = "sdxl-turbo-scientific-cutaway"
                    conditioning = "local_rtx_reference_prompt_text2img"
                    width, height = image.size
                except Exception:
                    image = schematic
                    model_used = "schematic_only"
                    conditioning = "schematic_fallback"
                    prompt = "deterministic schematic fallback"
                    width, height = image.size
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                data = buffer.getvalue()
                path.write_bytes(data)
                meta_path = path.with_suffix(".json")
                import json

                meta_path.write_text(
                    json.dumps(
                        {
                            "model": model_used,
                            "conditioning": conditioning,
                            "width": width,
                            "height": height,
                            "seed": int(seed),
                            "prompt": prompt,
                            "summary": summary,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        return {
            "run_id": run_id,
            "image_data_url": "data:image/png;base64,"
            + base64.b64encode(data).decode("ascii"),
            "width": width,
            "height": height,
            "model": model_used,
            "conditioning": conditioning,
            "seed": int(seed),
            "cached": cached,
            "illustrative": True,
            "disclaimer": "Illustrative AI/schematic image; not survey, navigation or fishing truth.",
            "summary": summary,
            "duration_seconds": None,
        }
