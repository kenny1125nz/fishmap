"""POC shoreline bed-elevation fusion for a selected detail box.

This is the first shoreline-bathymetry proof of concept:

* chart/GWRC depth is the offshore base and fallback;
* aerial water colour is used as a conservative shallow-water optical depth
  proxy, calibrated against chart depths in the same box (log-depth linear
  regression) and only blended in where chart confidence is low (shallow /
  rocky shoreline);
* rock obstacles and estimated rock rises are applied on top;
* every cell carries a simple confidence and source label.

This is explicitly an estimate for relative nearshore structure, not a
survey-grade navigation depth model.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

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
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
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
    source = np.full((ny, nx), "land", dtype=object)
    diagnostics: dict[str, Any] = {
        "model": "POC shoreline bed: chart depth + aerial shallow-depth model + rock mask",
        "aerial_source": "unavailable",
    }

    chart_conf = np.zeros((ny, nx), dtype=np.float64)
    if chart_water.any():
        depth_norm = np.clip(depth_est / 8.0, 0.0, 1.0)
        chart_conf = 0.35 + 0.65 * depth_norm
        rock_penalty = 1.0 - 0.75 * np.clip(
            rock_fraction / 0.2, 0.0, 1.0
        )
        chart_conf = chart_conf * rock_penalty

    optical_depth = np.full((ny, nx), np.nan, dtype=np.float64)
    optical_conf = np.zeros((ny, nx), dtype=np.float64)
    blend_weight = np.zeros((ny, nx), dtype=np.float64)
    calibration: dict[str, Any] = {"n_samples": 0}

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
    used_method = "chart_only"
    if chosen is not None and hires_water is not None:
        diagnostics["aerial_source"] = (
            f"LINZ aerial z{int(chosen['zoom'])}"
            + ("" if chosen["online"] else " (local cache)")
        )
        neural_used = False
        try:
            from fishmap.query import shoreline_nn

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
                        (1.0 - chart_conf) * optical_conf * 1.6,
                        0.0,
                        0.8,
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
                    diagnostics["method"] = "neural_shallow_depth_cnn"
                    used_method = "neural"
                    neural_used = True
            except Exception:
                neural_used = False

        if not neural_used:
            brightness, redness, water_fraction, chart_water_px = _cell_aerial_stats(
                run,
                gx0=gx0,
                gy0=gy0,
                gx1=gx1,
                gy1=gy1,
                chosen=chosen,
                hires_water=hires_water,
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
                        chart_water & ~rock_blocked & np.isfinite(optical_depth),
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
    if (raised).any():
        confidence = np.where(
            raised,
            confidence
            * (
                1.0
                - 0.5 * np.clip(rock_fraction / 0.25, 0.0, 1.0)
            ),
            confidence,
        )
    confidence = np.where(rock_blocked, 0.65, confidence)
    confidence = np.where(chart_water, np.clip(confidence, 0.0, 1.0), np.nan)

    blend_label = "chart+nn" if used_method == "neural" else "chart+optical"
    source = np.where(chart_water, "chart", "land")
    source = np.where(
        chart_water & (blend_weight > 0.08), blend_label, source
    )
    source = np.where(raised, "rock_raised", source)
    source = np.where(rock_blocked, "rock_obstacle", source)
    source = np.where(
        chart_water & ~rock_blocked & (chart_depth <= 0.2), "chart", source
    )

    bed_elevation = np.where(chart_water, -depth_est, np.nan)
    parts = {
        "bed_depth": depth_est,
        "bed_elevation": bed_elevation,
        "confidence": confidence,
        "source": source,
    }
    if used_method == "neural":
        diagnostics["model"] = (
            "POC shoreline bed: chart depth + neural CNN aerial shallow-depth model + rock mask"
        )
    elif used_method == "colour":
        diagnostics["model"] = (
            "POC shoreline bed fallback: chart depth + colour/brightness shallow-depth regression + rock mask"
        )
    diagnostics.update(
        {
            "method": used_method,
            "calibration": calibration,
            "optical_available": used_method in {"neural", "colour"},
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
            "mean_confidence": (
                round(float(np.nanmean(confidence[chart_water])), 3)
                if chart_water.any()
                else 0.0
            ),
            "limitations": [
                (
                    "POC shoreline depth CNN trained on GWRC chart-depth labels + LINZ aerial patches; chart labels are weak/sparse near shore and model predictions are estimates"
                    if used_method == "neural"
                    else "POC shallow optical colour regression is a fallback because the neural model/checkpoint was unavailable; may be weak in turbid water or glint"
                ),
                "chart depth is a navigation-derived grid and is unreliable close to shore",
                "rock rise and obstacle height are estimated, not surveyed",
                "bed elevation is relative to Chart Datum in this POC; tide/datum conversion must be handled explicitly by the consuming model",
                "not for navigation or survey use",
            ],
        }
    )
    return parts, diagnostics
