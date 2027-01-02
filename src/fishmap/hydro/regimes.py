"""Generic local hydrodynamic regimes applied to any coastline geometry.

The dynamic 2D hierarchy does not have per-site models.  Instead each local
grid is classified from its water/open-boundary geometry into one of three
generic regimes:

* ``open_ocean``  - offshore/shelf water inherits the parent field directly
  (or receives only a weak shelf projection where a little land enters);
* ``open_coast``  - the Makara-style coastline-aware, depth-weighted
  divergence-free projection of the parent flow;
* ``sheltered_harbour`` - damped ocean exchange plus a volume-conserving tidal
  filling/emptying source forced by the parent sea-level rate at the open
  boundary.

Wind/wave drift is intentionally not part of these regimes; it is applied as
a separate generic surface-forcing layer after the local regime solve.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import ndimage

from fishmap.contracts import GridSpec
from fishmap.hydro.projection import ProjectionResult, project_parent_flow

OCEAN_MODEL = "open_ocean_shelf_model"
COAST_MODEL = "open_coast_projection_model"
HARBOUR_MODEL = "sheltered_harbour_tide_model"
MIXED_MODEL = "mixed_coast_harbour_model"

MODEL_LABELS = {
    OCEAN_MODEL: "Open ocean",
    COAST_MODEL: "Open coast",
    HARBOUR_MODEL: "Sheltered harbour",
    MIXED_MODEL: "Coast + sheltered harbour",
}


@dataclass(frozen=True)
class RegimeClassification:
    dominant: str
    metrics: dict[str, Any]


def classify_regime(wet: np.ndarray) -> RegimeClassification:
    """Classify local water geometry using openness and enclosure metrics."""
    wet = np.asarray(wet, dtype=bool)
    if wet.size == 0 or not wet.any():
        return RegimeClassification(
            "land",
            {
                "water_fraction": 0.0,
                "open_boundary_fraction": 0.0,
                "enclosed_fraction": 0.0,
                "water_components": 0,
            },
        )
    ny, nx = wet.shape
    water_fraction = float(wet.mean())
    boundary = np.zeros_like(wet, dtype=bool)
    boundary[0, :] = True
    boundary[-1, :] = True
    boundary[:, 0] = True
    boundary[:, -1] = True
    open_boundary_fraction = float(
        (wet & boundary).sum() / max(int(boundary.sum()), 1)
    )
    labels, count = ndimage.label(wet)
    enclosed_cells = 0
    if count:
        touches = np.unique(labels[wet & boundary])
        touches_set = {int(value) for value in touches if value != 0}
        for component in range(1, int(count) + 1):
            if component not in touches_set:
                enclosed_cells += int((labels == component).sum())
    enclosed_fraction = float(enclosed_cells / max(int(wet.sum()), 1))
    metrics = {
        "water_fraction": round(water_fraction, 3),
        "open_boundary_fraction": round(open_boundary_fraction, 3),
        "enclosed_fraction": round(enclosed_fraction, 3),
        "water_components": int(count),
    }
    if water_fraction >= 0.85 and open_boundary_fraction >= 0.55:
        dominant = "open_ocean"
    elif (
        open_boundary_fraction <= 0.24
        or water_fraction <= 0.34
    ):
        dominant = "sheltered_harbour"
    else:
        dominant = "open_coast"
    return RegimeClassification(dominant, metrics)


def _sample_parent_centers(
    grid: GridSpec,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    x = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
    y = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dy
    xx, yy = np.meshgrid(x, y)
    fx = (xx - parent_grid.x0) / parent_grid.dx - 0.5
    fy = (yy - parent_grid.y0) / parent_grid.dy - 0.5
    coords = np.array([fy, fx])
    eta = ndimage.map_coordinates(
        np.asarray(parent_eta, dtype=np.float64), coords, order=1, mode="nearest"
    )
    u = ndimage.map_coordinates(
        np.asarray(parent_u, dtype=np.float64), coords, order=1, mode="nearest"
    )
    v = ndimage.map_coordinates(
        np.asarray(parent_v, dtype=np.float64), coords, order=1, mode="nearest"
    )
    return (
        np.asarray(eta, dtype=np.float64),
        np.asarray(u, dtype=np.float64),
        np.asarray(v, dtype=np.float64),
    )


def _solve_ocean(
    *,
    grid: GridSpec,
    wet: np.ndarray,
    depth: np.ndarray,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    extra_u: np.ndarray | None = None,
    extra_v: np.ndarray | None = None,
) -> ProjectionResult:
    if not bool((~wet).any()):
        eta, u, v = _sample_parent_centers(
            grid, parent_grid, parent_eta, parent_u, parent_v
        )
        if extra_u is not None and extra_v is not None:
            u = u + np.asarray(extra_u, dtype=np.float64)
            v = v + np.asarray(extra_v, dtype=np.float64)
        return ProjectionResult(
            eta=np.where(wet, eta, 0.0),
            u=np.where(wet, u, 0.0),
            v=np.where(wet, v, 0.0),
            diagnostics={
                "model": "ocean parent inheritance",
                "wet_cells": int(wet.sum()),
                "shelf_projection": False,
            },
        )
    # As soon as any coast enters the local grid/context, apply the same full
    # coastline-aware steering used by the open-coast regime.  A weaker shelf
    # tweak used to leave a straight parent direction near headlands at
    # intermediate levels while only slowing the flow down.
    result = project_parent_flow(
        grid=grid,
        wet=wet,
        depth=depth,
        parent_grid=parent_grid,
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        depth_floor_m=5.0,
        taper_zero_m=1.0,
        taper_full_m=5.0,
        pad_cells=4,
        max_speed_factor=1.6,
        extra_u=extra_u,
        extra_v=extra_v,
    )
    result.diagnostics["shelf_projection"] = True
    result.diagnostics["coastline_steered"] = True
    return result


def _coastal_tangent_steer(
    grid: GridSpec,
    wet: np.ndarray,
    u: np.ndarray,
    v: np.ndarray,
    ref_u: np.ndarray,
    ref_v: np.ndarray,
    *,
    radius_cells: float = 4.5,
    strength: float = 0.85,
) -> tuple[np.ndarray, np.ndarray]:
    """Blend nearshore flow toward the coastline tangent direction.

    The elliptic projection enforces zero normal transport on faces, but after
    face-to-cell averaging diagonal coasts still retain a normal component and
    low-speed coastal cells can flip direction between nested resolutions.  A
    smooth tangent blend near land (with the alongshore sign inherited from
    the parent flow) keeps direction coherent along headlands/bays while
    preserving the local speed magnitude.
    """
    wet = np.asarray(wet, dtype=bool)
    if not wet.any() or not (~wet).any():
        return u, v
    dist = ndimage.distance_transform_edt(wet)
    gy, gx = np.gradient(dist)
    mag = np.hypot(gx, gy)
    valid = wet & (mag > 1e-9) & (dist > 0.0) & (dist < radius_cells)
    if not valid.any():
        return u, v
    nx = np.divide(gx, mag, out=np.zeros_like(gx), where=mag > 1e-9)
    ny = np.divide(gy, mag, out=np.zeros_like(gy), where=mag > 1e-9)
    # Offshore normal (nx, ny); one tangent orientation is (-ny, nx).
    tx = -ny
    ty = nx
    ref_parallel = np.asarray(ref_u, dtype=np.float64) * tx + np.asarray(ref_v, dtype=np.float64) * ty
    proj_parallel = np.asarray(u, dtype=np.float64) * tx + np.asarray(v, dtype=np.float64) * ty
    sign_source = np.where(
        np.abs(ref_parallel) > 1e-6,
        ref_parallel,
        proj_parallel,
    )
    sign = np.where(sign_source >= 0.0, 1.0, -1.0)
    tx = tx * sign
    ty = ty * sign
    t = np.clip((radius_cells - dist) / max(radius_cells - 1.0, 1e-6), 0.0, 1.0)
    weight = (t * t * (3.0 - 2.0 * t)) * float(strength)
    weight = np.where(valid, weight, 0.0)
    speed = np.hypot(u, v)
    u_t = tx * speed
    v_t = ty * speed
    u_new = (1.0 - weight) * np.asarray(u, dtype=np.float64) + weight * u_t
    v_new = (1.0 - weight) * np.asarray(v, dtype=np.float64) + weight * v_t
    return (
        np.where(wet, u_new, 0.0),
        np.where(wet, v_new, 0.0),
    )


def _solve_harbour_field(
    *,
    grid: GridSpec,
    wet: np.ndarray,
    depth: np.ndarray,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    tide_rate_m_per_s: float,
    extra_u: np.ndarray | None = None,
    extra_v: np.ndarray | None = None,
    parent_is_harbour: bool = False,
    open_cells_override: np.ndarray | None = None,
    open_external: np.ndarray | None = None,
) -> tuple[ProjectionResult, dict[str, Any]]:
    wet_arr = np.asarray(wet, dtype=bool)
    eta_s, u_s, v_s = _sample_parent_centers(
        grid, parent_grid, parent_eta, parent_u, parent_v
    )
    if extra_u is not None and extra_v is not None:
        u_s = u_s + np.asarray(extra_u, dtype=np.float64)
        v_s = v_s + np.asarray(extra_v, dtype=np.float64)
    ny, nx = wet_arr.shape
    if open_cells_override is not None:
        open_cells = np.asarray(open_cells_override, dtype=bool) & wet_arr
    else:
        open_cells = np.zeros_like(wet_arr, dtype=bool)
        open_cells[0, :] = wet_arr[0, :]
        open_cells[-1, :] = wet_arr[-1, :]
        open_cells[:, 0] = wet_arr[:, 0]
        open_cells[:, -1] = wet_arr[:, -1]
    if not open_cells.any():
        open_cells = wet_arr.copy()
    dist_open = ndimage.distance_transform_edt(~open_cells)
    shelter_scale = max(4.0, 0.15 * min(nx, ny))
    shelter = np.clip(dist_open / shelter_scale, 0.0, 1.0)
    if parent_is_harbour:
        ocean_scale = 0.85 + 0.15 * (1.0 - shelter)
    else:
        ocean_scale = 0.35 + 0.35 * (1.0 - shelter)
    # Keep the damped parent velocity on the full grid so open-boundary faces
    # of a mixed harbour sub-mask sample a continuous exterior flow.
    u_parent_field = u_s * ocean_scale
    v_parent_field = v_s * ocean_scale
    gy, gx = np.gradient(dist_open)
    grad_mag = np.hypot(gx, gy)
    gx_unit = np.divide(gx, grad_mag, out=np.zeros_like(gx), where=grad_mag > 1e-9)
    gy_unit = np.divide(gy, grad_mag, out=np.zeros_like(gy), where=grad_mag > 1e-9)
    tide_speed_base = 0.22 * min(1.5, abs(float(tide_rate_m_per_s)) / 8.0e-5)
    tide_speed_field = tide_speed_base * (0.45 + 0.55 * shelter)
    sign = 1.0 if float(tide_rate_m_per_s) >= 0.0 else -1.0
    u_tide = np.where(wet_arr, sign * tide_speed_field * gx_unit, 0.0)
    v_tide = np.where(wet_arr, sign * tide_speed_field * gy_unit, 0.0)
    divergence_target = np.where(wet_arr, -float(tide_rate_m_per_s), 0.0)
    labels, count = ndimage.label(wet_arr)
    if count > 1:
        open_components = set(
            int(v) for v in np.unique(labels[open_cells]) if v != 0
        )
        for component in range(1, int(count) + 1):
            if component not in open_components:
                divergence_target = np.where(
                    labels == component, 0.0, divergence_target
                )
    projection = project_parent_flow(
        grid=grid,
        wet=wet_arr,
        depth=depth,
        parent_grid=grid,
        parent_eta=eta_s,
        parent_u=u_parent_field,
        parent_v=v_parent_field,
        depth_floor_m=8.0,
        taper_zero_m=0.5,
        taper_full_m=6.0,
        pad_cells=4,
        max_speed_factor=1.2,
        divergence_target=divergence_target,
        restore_energy=False,
        open_external=open_external,
    )
    t = np.clip((np.asarray(depth, dtype=np.float64) - 0.5) / 5.5, 0.0, 1.0)
    taper = t * t * (3.0 - 2.0 * t)
    projection.u = np.where(wet_arr, projection.u + u_tide * taper, 0.0)
    projection.v = np.where(wet_arr, projection.v + v_tide * taper, 0.0)
    projection.u, projection.v = _coastal_tangent_steer(
        grid,
        wet_arr,
        projection.u,
        projection.v,
        u_parent_field,
        v_parent_field,
        strength=0.88,
    )
    projection.diagnostics["tide_gradient_velocity_added"] = True
    extra = {
        "tide_rate_m_per_h": round(float(tide_rate_m_per_s) * 3600.0, 3),
        "harbour_shelter_mean": (
            round(float(shelter[wet_arr].mean()), 3) if wet_arr.any() else 0.0
        ),
        "harbour_volume_conserving": True,
        "tide_gradient_speed_m_s": (
            round(float(tide_speed_field[wet_arr].mean()), 4)
            if wet_arr.any()
            else 0.0
        ),
        "parent_preserved": bool(parent_is_harbour),
    }
    return projection, extra


def _solve_coast_field(
    *,
    grid: GridSpec,
    wet: np.ndarray,
    depth: np.ndarray,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    extra_u: np.ndarray | None = None,
    extra_v: np.ndarray | None = None,
) -> ProjectionResult:
    projection = project_parent_flow(
        grid=grid,
        wet=wet,
        depth=depth,
        parent_grid=parent_grid,
        parent_eta=parent_eta,
        parent_u=parent_u,
        parent_v=parent_v,
        depth_floor_m=5.0,
        taper_zero_m=1.0,
        taper_full_m=5.0,
        pad_cells=4,
        max_speed_factor=1.6,
        extra_u=extra_u,
        extra_v=extra_v,
    )
    if (~np.asarray(wet, dtype=bool)).any():
        _, ref_u, ref_v = _sample_parent_centers(
            grid, parent_grid, parent_eta, parent_u, parent_v
        )
        projection.u, projection.v = _coastal_tangent_steer(
            grid, wet, projection.u, projection.v, ref_u, ref_v
        )
    return projection


def solve_regime_flow(
    *,
    grid: GridSpec,
    wet: np.ndarray,
    depth: np.ndarray,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    classification: RegimeClassification,
    tide_rate_m_per_s: float = 0.0,
    extra_u: np.ndarray | None = None,
    extra_v: np.ndarray | None = None,
    parent_is_harbour: bool = False,
    harbour_mask: np.ndarray | None = None,
) -> tuple[ProjectionResult, str, dict[str, Any]]:
    """Apply the generic regime chosen for this local grid."""
    regime = classification.dominant
    extra: dict[str, Any] = {}
    if regime == "sheltered_harbour":
        projection, extra = _solve_harbour_field(
            grid=grid,
            wet=wet,
            depth=depth,
            parent_grid=parent_grid,
            parent_eta=parent_eta,
            parent_u=parent_u,
            parent_v=parent_v,
            tide_rate_m_per_s=tide_rate_m_per_s,
            extra_u=extra_u,
            extra_v=extra_v,
            parent_is_harbour=parent_is_harbour,
        )
        model_name = HARBOUR_MODEL
    elif regime == "mixed_coast_harbour" and harbour_mask is not None and (
        np.asarray(harbour_mask, dtype=bool) & np.asarray(wet, dtype=bool)
    ).any():
        wet_arr = np.asarray(wet, dtype=bool)
        core = wet_arr & np.asarray(harbour_mask, dtype=bool)
        coast_proj = _solve_coast_field(
            grid=grid,
            wet=wet_arr,
            depth=depth,
            parent_grid=parent_grid,
            parent_eta=parent_eta,
            parent_u=parent_u,
            parent_v=parent_v,
            extra_u=extra_u,
            extra_v=extra_v,
        )
        structure = np.ones((3, 3), dtype=bool)
        wet_h = wet_arr & ndimage.binary_dilation(
            core, structure=structure, iterations=6
        )
        outside = wet_arr & ~wet_h
        if outside.any():
            mouth = wet_h & ndimage.binary_dilation(outside, structure=structure)
        else:
            mouth = None
        if mouth is not None and not mouth.any():
            mouth = None
        harbour_proj, h_extra = _solve_harbour_field(
            grid=grid,
            wet=wet_h,
            depth=depth,
            parent_grid=parent_grid,
            parent_eta=parent_eta,
            parent_u=parent_u,
            parent_v=parent_v,
            tide_rate_m_per_s=tide_rate_m_per_s,
            extra_u=extra_u,
            extra_v=extra_v,
            parent_is_harbour=parent_is_harbour,
            open_cells_override=mouth,
            open_external=outside if outside.any() else None,
        )
        weight = ndimage.gaussian_filter(core.astype(np.float64), sigma=2.0)
        weight = np.clip(weight * 1.15, 0.0, 1.0)
        weight = np.where(wet_h, weight, 0.0)
        u = (1.0 - weight) * coast_proj.u + weight * harbour_proj.u
        v = (1.0 - weight) * coast_proj.v + weight * harbour_proj.v
        eta = (1.0 - weight) * coast_proj.eta + weight * harbour_proj.eta
        u, v = _coastal_tangent_steer(
            grid,
            wet_arr,
            u,
            v,
            coast_proj.u,
            coast_proj.v,
            strength=0.85,
        )
        diagnostics = {
            **coast_proj.diagnostics,
            **h_extra,
            "model": "mixed coast + sheltered harbour zone",
            "mixed_harbour_cells": int(core.sum()),
            "mixed_harbour_fraction": (
                round(float(core.sum() / max(int(wet_arr.sum()), 1)), 3)
            ),
            "mixed_harbour_halo_cells": int(wet_h.sum()),
            "mixed_harbour_mouth_cells": int(mouth.sum()) if mouth is not None else 0,
        }
        projection = ProjectionResult(
            eta=np.where(wet_arr, eta, 0.0),
            u=np.where(wet_arr, u, 0.0),
            v=np.where(wet_arr, v, 0.0),
            diagnostics=diagnostics,
        )
        extra = h_extra
        model_name = MIXED_MODEL
    elif regime == "open_ocean":
        projection = _solve_ocean(
            grid=grid,
            wet=wet,
            depth=depth,
            parent_grid=parent_grid,
            parent_eta=parent_eta,
            parent_u=parent_u,
            parent_v=parent_v,
            extra_u=extra_u,
            extra_v=extra_v,
        )
        if (~wet).any():
            _, ref_u, ref_v = _sample_parent_centers(
                grid, parent_grid, parent_eta, parent_u, parent_v
            )
            projection.u, projection.v = _coastal_tangent_steer(
                grid, wet, projection.u, projection.v, ref_u, ref_v
            )
        model_name = OCEAN_MODEL
    else:
        projection = _solve_coast_field(
            grid=grid,
            wet=wet,
            depth=depth,
            parent_grid=parent_grid,
            parent_eta=parent_eta,
            parent_u=parent_u,
            parent_v=parent_v,
            extra_u=extra_u,
            extra_v=extra_v,
        )
        model_name = COAST_MODEL
    return projection, model_name, extra
