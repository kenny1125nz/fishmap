"""POC shoreline bed-elevation fusion for a selected detail box.

POC shoreline bathymetry pipeline:

* chart/GWRC depth is the offshore base and fallback;
* a dense neural U-Net predicts shallow depth per LINZ aerial pixel (fallback:
  the older cell CNN, then colour regression, then chart-only);
* the dense neural field is blended with chart depth mainly where chart
  confidence is low near shore;
* rock obstacles / estimated rock rises are applied on top;
* every 10 m simulation cell carries bed depth, confidence and source, and a
  dense per-aerial-pixel bed-depth image is returned for the 3D structure view.

This is an estimated POC for relative nearshore structure, not a survey-grade
navigation depth model.
"""

from __future__ import annotations

import base64
import math
from io import BytesIO
from typing import Any

import numpy as np
from PIL import Image

from fishmap.query import rocks


def _cell_aerial_stats(
    run,
    *,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    chosen: dict[str, Any],
    hires_water: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    nx = gx1 - gx0
    ny = gy1 - gy0
    brightness = np.full((ny, nx), np.nan, dtype=np.float64)
    redness = np.full((ny, nx), np.nan, dtype=np.float64)
    water_fraction = np.zeros((ny, nx), dtype=np.float64)
    arr = chosen["arr"]
    crop_x0, crop_y0, crop_x1, crop_y1 = chosen["crop_world"]
    bx0, by0, bx1, by1 = chosen["box_world"]
    zoom = int(chosen["zoom"])
    height, width = arr.shape[:2]
    sx0, syn, sx1, sys_ = rocks._site_world_bounds(run, zoom)
    px = np.arange(width, dtype=np.float64) + crop_x0 + 0.5
    py = np.arange(height, dtype=np.float64) + crop_y0 + 0.5
    fx = (px - sx0) / (sx1 - sx0)
    fy = (py - syn) / (sys_ - syn)
    inside_x = (fx >= 0.0) & (fx < 1.0)
    inside_y = (fy >= 0.0) & (fy < 1.0)
    h_mask, w_mask = hires_water.shape
    iw = np.clip((fx * w_mask).astype(np.int32), 0, w_mask - 1)
    ih = np.clip((fy * h_mask).astype(np.int32), 0, h_mask - 1)
    chart_water = hires_water[np.ix_(ih, iw)] & np.outer(inside_y, inside_x)
    span_x = bx1 - bx0
    span_y = by1 - by0
    for j in range(ny):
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
            water_block = chart_water[row0:row1, col0:col1]
            total = water_block.size
            if total <= 0:
                continue
            water_fraction[j, i] = float(water_block.mean())
            if water_block.sum() < 4:
                continue
            pixels = arr[row0:row1, col0:col1][water_block]
            median = np.median(pixels, axis=0)
            r, g, b = float(median[0]), float(median[1]), float(median[2])
            brightness[j, i] = (r + g + b) / 3.0
            redness[j, i] = r - (g + b) / 2.0
    return brightness, redness, water_fraction, chart_water


def _encode_bed_depth_image(
    depth_px: np.ndarray, wet_px: np.ndarray, scale_m: float = 40.0
) -> str | None:
    if depth_px.size == 0 or not wet_px.any():
        return None
    gray = np.clip(depth_px / scale_m, 0.0, 1.0)
    gray = np.where(wet_px, gray, 0.0)
    rgba = np.zeros((*depth_px.shape, 4), dtype=np.uint8)
    value = np.round(gray * 255.0).astype(np.uint8)
    rgba[..., 0] = value
    rgba[..., 1] = value
    rgba[..., 2] = value
    rgba[..., 3] = np.where(wet_px, 255, 0).astype(np.uint8)
    buffer = BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode(
        "ascii"
    )


def estimate_shoreline_bed_poc(
    run,
    *,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    chart_depth: np.ndarray,
    chart_water: np.ndarray,
    rock_fraction: np.ndarray,
    rock_blocked: np.ndarray,
    rock_rise: np.ndarray,
    hires_water: np.ndarray | None,
    enable_fetch: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    nx = gx1 - gx0
    ny = gy1 - gy0
    chart_depth = np.asarray(chart_depth, dtype=np.float64)
    chart_water = np.asarray(chart_water, dtype=bool)
    rock_fraction = np.asarray(rock_fraction, dtype=np.float64)
    rock_blocked = np.asarray(rock_blocked, dtype=bool)
    rock_rise = np.asarray(rock_rise, dtype=np.float64)
    land = ~chart_water
    depth_est = np.where(chart_water, np.maximum(chart_depth, 0.2), np.nan)
    confidence = np.zeros((ny, nx), dtype=np.float64)
    source = np.where(chart_water, "chart", "land").astype(object)
    diagnostics: dict[str, Any] = {
        "model": "POC shoreline bed: chart depth + aerial shallow-depth model + rock mask",
        "method": "chart_only",
        "aerial_source": "unavailable",
    }
    bed_depth_image: str | None = None
    bed_depth_scale_m = 40.0
    bed_image_width: int | None = None
    bed_image_height: int | None = None

    chart_conf = np.zeros((ny, nx), dtype=np.float64)
    if chart_water.any():
        depth_est_norm = np.clip(depth_est / 8.0, 0.0, 1.0)
        chart_conf = 0.35 + 0.65 * depth_est_norm
        rock_penalty = 1.0 - 0.75 * np.clip(rock_fraction / 0.2, 0.0, 1.0)
        chart_conf = chart_conf * rock_penalty

    optical_depth = np.full((ny, nx), np.nan, dtype=np.float64)
    optical_conf = np.zeros((ny, nx), dtype=np.float64)
    blend_weight = np.zeros((ny, nx), dtype=np.float64)
    calibration: dict[str, Any] = {"n_samples": 0}
    used_method = "chart_only"
    dense_image_method = "none"

    chosen = None
    if hires_water is not None:
        chosen = rocks.load_box_aerial(
            run,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            enable_fetch=enable_fetch,
        )

    if chosen is not None and hires_water is not None:
        diagnostics["aerial_source"] = (
            f"LINZ aerial z{int(chosen['zoom'])}"
            + ("" if chosen["online"] else " (local cache)")
        )
        try:
            from fishmap.query import shoreline_nn
        except Exception:
            shoreline_nn = None

        dense_done = False
        if shoreline_nn is not None:
            dense_bundle = shoreline_nn.load_dense_model()
            if dense_bundle is not None:
                try:
                    mx0, my0, mx1, my1 = rocks.box_pixel_bounds(chosen)
                    image_box = chosen["arr"][my0:my1, mx0:mx1, :]
                    prediction = shoreline_nn.predict_dense_depth(
                        image_box, dense_bundle, mc_samples=4, tile_size=512, overlap=48
                    )
                    if prediction is not None:
                        dense_depth_px, dense_std_px = prediction
                        brightness, redness, water_fraction, chart_water_px = (
                            _cell_aerial_stats(
                                run,
                                gx0=gx0,
                                gy0=gy0,
                                gx1=gx1,
                                gy1=gy1,
                                chosen=chosen,
                                hires_water=hires_water,
                            )
                        )
                        chart_water_box = chart_water_px[my0:my1, mx0:mx1]
                        height, width = dense_depth_px.shape[:2]
                        col = np.clip(
                            np.floor((np.arange(width) + 0.5) / width * nx).astype(
                                np.int32
                            ),
                            0,
                            nx - 1,
                        )
                        row = np.clip(
                            np.floor((np.arange(height) + 0.5) / height * ny).astype(
                                np.int32
                            ),
                            0,
                            ny - 1,
                        )
                        cell_i, cell_row = np.meshgrid(col, row)
                        cell_j = ny - 1 - cell_row
                        nn_depth_cell = np.full((ny, nx), np.nan, dtype=np.float64)
                        nn_std_cell = np.full((ny, nx), np.nan, dtype=np.float64)
                        for j in range(ny):
                            for i in range(nx):
                                if not chart_water[j, i]:
                                    continue
                                mask = (
                                    chart_water_box
                                    & (cell_j == j)
                                    & (cell_i == i)
                                )
                                if mask.any():
                                    nn_depth_cell[j, i] = float(
                                        np.nanmean(dense_depth_px[mask])
                                    )
                                    nn_std_cell[j, i] = float(
                                        np.nanmean(dense_std_px[mask])
                                    )
                        metrics = dense_bundle.get("metrics") or {}
                        val = metrics.get("metrics_val_cell_aggregated") or {}
                        val_r2 = float(val.get("r2", 0.0) or 0.0)
                        base_conf = float(
                            np.clip(0.25 + 0.45 * max(0.0, val_r2), 0.25, 0.75)
                        )
                        optical_depth = nn_depth_cell
                        optical_conf = (
                            base_conf
                            * np.exp(
                                -np.clip(
                                    np.nan_to_num(nn_std_cell, nan=1.0), 0.0, 2.0
                                )
                            )
                            * chart_water
                        )
                        blend_weight = np.clip(
                            (1.0 - chart_conf) * optical_conf * 1.6, 0.0, 0.8
                        )
                        blend_weight = np.where(
                            chart_water
                            & ~rock_blocked
                            & np.isfinite(optical_depth),
                            blend_weight,
                            0.0,
                        )
                        use_optical = blend_weight > 0.08
                        depth_est = np.where(
                            use_optical & chart_water,
                            chart_depth * (1.0 - blend_weight)
                            + optical_depth * blend_weight,
                            chart_depth,
                        )
                        depth_est = np.where(
                            chart_water, np.maximum(depth_est, 0.2), np.nan
                        )
                        calibration = {
                            "model": "DenseDepthUNet",
                            "n_val": val.get("n"),
                            "val_metrics_cell_aggregated": val,
                            "val_shallow_lt5m": metrics.get(
                                "metrics_val_shallow_lt5m"
                            ),
                        }
                        diagnostics["method"] = "neural_dense_unet"
                        used_method = "neural_dense"
                        dense_done = True

                        # Dense per-aerial-pixel bed depth image for 3D display.
                        chart_px = chart_depth[cell_j, cell_i]
                        w_px = blend_weight[cell_j, cell_i]
                        rise_px = rock_rise[cell_j, cell_i]
                        blocked_px = rock_blocked[cell_j, cell_i]
                        wet0_px = chart_water[cell_j, cell_i]
                        wet_px = chart_water_box & wet0_px & ~blocked_px
                        dense_px = np.where(
                            np.isfinite(dense_depth_px), dense_depth_px, chart_px
                        )
                        pix_depth = dense_px * w_px + chart_px * (1.0 - w_px)
                        rise_mask = (rise_px > 0.01) & wet_px
                        pix_depth = np.where(
                            rise_mask,
                            np.maximum(pix_depth - rise_px, 0.8),
                            pix_depth,
                        )
                        pix_depth = np.where(
                            wet_px, np.clip(pix_depth, 0.2, 40.0), np.nan
                        )
                        bed_depth_image = _encode_bed_depth_image(
                            pix_depth, wet_px, bed_depth_scale_m
                        )
                        if bed_depth_image is not None:
                            bed_image_width = int(width)
                            bed_image_height = int(height)
                            dense_image_method = "dense_unet"
                except Exception:
                    dense_done = False

        if not dense_done and shoreline_nn is not None:
            # Fallback: earlier cell-level CNN (if checkpoint is present).
            try:
                bundle = shoreline_nn.load_model()
            except Exception:
                bundle = None
            if bundle is not None:
                try:
                    patches = shoreline_nn.extract_cell_patches(
                        chosen,
                        gx0=gx0,
                        gy0=gy0,
                        gx1=gx1,
                        gy1=gy1,
                        patch_size=bundle["patch_size"],
                    )
                    flat = patches.reshape((-1,) + patches.shape[-3:])
                    prediction = shoreline_nn.predict_depth(
                        flat, bundle, mc_samples=8
                    )
                    if prediction is not None:
                        pred_depth_flat, pred_std_flat = prediction
                        pred_depth = pred_depth_flat.reshape(ny, nx)
                        pred_std = pred_std_flat.reshape(ny, nx)
                        metrics = bundle.get("metrics") or {}
                        val = metrics.get("metrics_val") or {}
                        val_r2 = float(val.get("r2", 0.0) or 0.0)
                        base_conf = float(
                            np.clip(0.25 + 0.45 * max(0.0, val_r2), 0.25, 0.75)
                        )
                        optical_depth = np.where(chart_water, pred_depth, np.nan)
                        optical_conf = (
                            base_conf
                            * np.exp(-np.clip(pred_std, 0.0, 2.0))
                            * chart_water
                        )
                        blend_weight = np.clip(
                            (1.0 - chart_conf) * optical_conf * 1.6, 0.0, 0.8
                        )
                        blend_weight = np.where(
                            chart_water
                            & ~rock_blocked
                            & np.isfinite(optical_depth),
                            blend_weight,
                            0.0,
                        )
                        use_optical = blend_weight > 0.08
                        depth_est = np.where(
                            use_optical & chart_water,
                            chart_depth * (1.0 - blend_weight)
                            + optical_depth * blend_weight,
                            chart_depth,
                        )
                        depth_est = np.where(
                            chart_water, np.maximum(depth_est, 0.2), np.nan
                        )
                        calibration = {
                            "model": "ShorelineDepthCNN",
                            "patch_size": bundle["patch_size"],
                            "n_val": metrics.get("n_val"),
                            "val_metrics": val,
                            "val_shallow_lt5m": metrics.get(
                                "metrics_val_shallow_lt5m"
                            ),
                        }
                        diagnostics["method"] = "neural_cell_cnn"
                        used_method = "neural_cell"
                        dense_done = True
                except Exception:
                    dense_done = False

        if not dense_done:
            # Fallback: original colour/brightness regression.
            brightness, redness, water_fraction, chart_water_px = (
                _cell_aerial_stats(
                    run,
                    gx0=gx0,
                    gy0=gy0,
                    gx1=gx1,
                    gy1=gy1,
                    chosen=chosen,
                    hires_water=hires_water,
                )
            )
            calibration_mask = (
                chart_water
                & ~rock_blocked
                & (rock_fraction < 0.05)
                & np.isfinite(brightness)
                & np.isfinite(redness)
                & (chart_depth > 0.2)
            )
            n_samples = int(calibration_mask.sum())
            calibration["n_samples"] = n_samples
            usable = calibration_mask & (chart_depth > 0.2)
            if n_samples >= 8:
                y_log = np.log(np.maximum(chart_depth[usable], 0.2))
                if float(np.std(y_log)) > 0.01:
                    features = np.column_stack(
                        [
                            np.ones(n_samples),
                            brightness[usable],
                            redness[usable],
                        ]
                    )
                    target = y_log
                    coeff, *_ = np.linalg.lstsq(features, target, rcond=None)
                    predicted_log = features @ coeff
                    residual = float(np.sum((target - predicted_log) ** 2))
                    total = float(np.sum((target - target.mean()) ** 2))
                    r2 = 1.0 - residual / total if total > 0 else 0.0
                    calibration["r2_log_depth"] = round(float(r2), 3)
                    calibration["coefficients"] = {
                        "intercept": round(float(coeff[0]), 4),
                        "brightness": round(float(coeff[1]), 6),
                        "redness": round(float(coeff[2]), 6),
                    }
                    feature_ok = np.isfinite(brightness) & np.isfinite(redness)
                    optical_depth[feature_ok] = np.clip(
                        np.exp(
                            coeff[0]
                            + coeff[1] * brightness[feature_ok]
                            + coeff[2] * redness[feature_ok]
                        ),
                        0.2,
                        30.0,
                    )
                    r2_pos = max(0.0, min(1.0, r2))
                    optical_conf = (
                        (0.25 + 0.45 * r2_pos)
                        * np.clip(water_fraction / 0.5, 0.0, 1.0)
                        * feature_ok
                    )
                    blend_weight = np.clip(
                        (1.0 - chart_conf) * optical_conf * 1.2,
                        0.0,
                        0.65,
                    )
                    blend_weight = np.where(
                        chart_water
                        & ~rock_blocked
                        & np.isfinite(optical_depth),
                        blend_weight,
                        0.0,
                    )
                    blend_weight = np.where(
                        optical_depth > 0.0, blend_weight, 0.0
                    )
                    use_optical = blend_weight > 0.08
                    depth_est = np.where(
                        use_optical & chart_water,
                        chart_depth * (1.0 - blend_weight)
                        + optical_depth * blend_weight,
                        chart_depth,
                    )
                    depth_est = np.where(
                        chart_water, np.maximum(depth_est, 0.2), np.nan
                    )
                    diagnostics["method"] = "colour_regression_fallback"
                    used_method = "colour"

    blended_cells = int((blend_weight > 0.08).sum())
    # Apply rock rise/obstacles on top of the blended water depth.
    raised = chart_water & ~rock_blocked & (rock_rise > 0.01)
    depth_est = np.where(
        raised,
        np.maximum(depth_est - rock_rise, 0.8),
        depth_est,
    )
    depth_est = np.where(rock_blocked, 0.0, depth_est)
    depth_est = np.where(chart_water, depth_est, np.nan)

    confidence = chart_conf * (1.0 - blend_weight) + optical_conf * blend_weight
    if raised.any():
        confidence = np.where(
            raised,
            confidence * (1.0 - 0.5 * np.clip(rock_fraction / 0.25, 0.0, 1.0)),
            confidence,
        )
    confidence = np.where(rock_blocked, 0.65, confidence)
    confidence = np.where(chart_water, np.clip(confidence, 0.0, 1.0), np.nan)

    blend_label = (
        "chart+nn" if used_method.startswith("neural") else "chart+optical"
    )
    source = np.where(chart_water, "chart", "land").astype(object)
    source = np.where(chart_water & (blend_weight > 0.08), blend_label, source)
    source = np.where(raised, "rock_raised", source)
    source = np.where(rock_blocked, "rock_obstacle", source)
    source = np.where(
        chart_water & ~rock_blocked & (chart_depth <= 0.2), "chart", source
    )

    if bed_depth_image is None and chart_water.any():
        # Fallback dense image from cell-level estimates (blocky, but keeps the
        # pixel display path working when the dense model is unavailable).
        chosen_fallback = chosen
        if chosen_fallback is not None:
            try:
                mx0, my0, mx1, my1 = rocks.box_pixel_bounds(chosen_fallback)
                _, _, _, cw_px = _cell_aerial_stats(
                    run,
                    gx0=gx0,
                    gy0=gy0,
                    gx1=gx1,
                    gy1=gy1,
                    chosen=chosen_fallback,
                    hires_water=hires_water,
                )
                cw_box = cw_px[my0:my1, mx0:mx1]
                height, width = cw_box.shape
                col = np.clip(
                    np.floor((np.arange(width) + 0.5) / width * nx).astype(
                        np.int32
                    ),
                    0,
                    nx - 1,
                )
                row = np.clip(
                    np.floor((np.arange(height) + 0.5) / height * ny).astype(
                        np.int32
                    ),
                    0,
                    ny - 1,
                )
                cell_i, cell_row = np.meshgrid(col, row)
                cell_j = ny - 1 - cell_row
                depth_cell_px = depth_est[cell_j, cell_i]
                wet_cell_px = (chart_water & ~rock_blocked)[cell_j, cell_i]
                pix_depth = np.where(
                    wet_cell_px,
                    np.clip(depth_cell_px, 0.2, 40.0),
                    np.nan,
                )
                bed_depth_image = _encode_bed_depth_image(
                    pix_depth, cw_box & wet_cell_px, bed_depth_scale_m
                )
                if bed_depth_image is not None:
                    bed_image_width = int(width)
                    bed_image_height = int(height)
                    dense_image_method = "cell_upsampled_fallback"
            except Exception:
                bed_depth_image = None

    if used_method == "neural_dense":
        diagnostics["model"] = (
            "POC shoreline bed: chart depth + dense neural U-Net aerial depth + rock mask"
        )
    elif used_method == "neural_cell":
        diagnostics["model"] = (
            "POC shoreline bed: chart depth + cell neural CNN aerial depth + rock mask"
        )
    elif used_method == "colour":
        diagnostics["model"] = (
            "POC shoreline bed fallback: chart depth + colour/brightness shallow-depth regression + rock mask"
        )

    bed_elevation = np.where(chart_water, -depth_est, np.nan)
    parts: dict[str, Any] = {
        "bed_depth": depth_est,
        "bed_elevation": bed_elevation,
        "confidence": confidence,
        "source": source,
        "bed_depth_image": bed_depth_image,
        "bed_depth_image_scale_m": bed_depth_scale_m,
        "bed_depth_image_width": bed_image_width,
        "bed_depth_image_height": bed_image_height,
    }
    diagnostics.update(
        {
            "method": used_method,
            "calibration": calibration,
            "optical_available": used_method != "chart_only",
            "blended_cells": blended_cells,
            "chart_only_cells": int(
                (
                    chart_water
                    & ~rock_blocked
                    & (blend_weight <= 0.08)
                    & ~raised
                ).sum()
            ),
            "rock_raised_cells": int(raised.sum()),
            "rock_obstacle_cells": int((chart_water & rock_blocked).sum()),
            "land_cells": int(land.sum()),
            "dense_bed_image": {
                "source": dense_image_method,
                "width": bed_image_width,
                "height": bed_image_height,
                "scale_m": bed_depth_scale_m,
            },
            "mean_confidence": (
                round(float(np.nanmean(confidence[chart_water])), 3)
                if chart_water.any()
                else 0.0
            ),
            "limitations": [
                (
                    "POC dense neural shoreline depth U-Net trained on 10 m GWRC chart-depth labels + LINZ aerial patches; per-pixel shape is learned from imagery and sub-10 m depths are estimates, not survey data"
                    if used_method == "neural_dense"
                    else (
                        "POC shoreline depth model is a fallback (dense model unavailable); results are estimated"
                        if used_method in {"neural_cell", "colour"}
                        else "Chart depth only; shallow shoreline depth is unreliable"
                    )
                ),
                "chart depth is a navigation-derived grid and is unreliable close to shore",
                "rock rise and obstacle height are estimated, not surveyed",
                "bed elevation is relative to Chart Datum in this POC; tide/datum conversion must be handled explicitly by the consuming model",
                "not for navigation or survey use",
            ],
        }
    )
    return parts, diagnostics
