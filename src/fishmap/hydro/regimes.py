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

MODEL_LABELS = {
    OCEAN_MODEL: "Open ocean",
    COAST_MODEL: "Open coast",
    HARBOUR_MODEL: "Sheltered harbour",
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
) -> tuple[ProjectionResult, str, dict[str, Any]]:
    """Apply the generic regime chosen for this local grid."""
    regime = classification.dominant
    extra: dict[str, Any] = {}
    if regime == "sheltered_harbour":
        eta_s, u_s, v_s = _sample_parent_centers(
            grid, parent_grid, parent_eta, parent_u, parent_v
        )
        if extra_u is not None and extra_v is not None:
            u_s = u_s + np.asarray(extra_u, dtype=np.float64)
            v_s = v_s + np.asarray(extra_v, dtype=np.float64)
        ny, nx = wet.shape
        open_cells = np.zeros_like(wet, dtype=bool)
        open_cells[0, :] = wet[0, :]
        open_cells[-1, :] = wet[-1, :]
        open_cells[:, 0] = wet[:, 0]
        open_cells[:, -1] = wet[:, -1]
        if not open_cells.any():
            open_cells = wet.copy()
        dist_open = ndimage.distance_transform_edt(~open_cells)
        shelter_scale = max(4.0, 0.15 * min(nx, ny))
        shelter = np.clip(dist_open / shelter_scale, 0.0, 1.0)
        ocean_scale = 0.25 + 0.35 * (1.0 - shelter)
        u_damped = np.where(wet, u_s * ocean_scale, 0.0)
        v_damped = np.where(wet, v_s * ocean_scale, 0.0)
        # Continuity: rising tide (deta/dt > 0) needs convergence, i.e.
        # target divergence = -deta/dt. The open boundary cells exchange water
        # with the parent outside the grid, while land faces stay no-normal.
        divergence_target = np.where(wet, -float(tide_rate_m_per_s), 0.0)
        projection = project_parent_flow(
            grid=grid,
            wet=wet,
            depth=depth,
            parent_grid=grid,
            parent_eta=eta_s,
            parent_u=u_damped,
            parent_v=v_damped,
            depth_floor_m=8.0,
            taper_zero_m=0.5,
            taper_full_m=6.0,
            pad_cells=4,
            max_speed_factor=1.2,
            divergence_target=divergence_target,
            restore_energy=False,
        )
        extra = {
            "tide_rate_m_per_h": round(float(tide_rate_m_per_s) * 3600.0, 3),
            "harbour_shelter_mean": (
                round(float(shelter[wet].mean()), 3) if wet.any() else 0.0
            ),
            "harbour_volume_conserving": True,
        }
        model_name = HARBOUR_MODEL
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
        model_name = OCEAN_MODEL
    else:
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
        model_name = COAST_MODEL
    return projection, model_name, extra
