"""Coast-aware divergence-free projection of a parent 2D current field.

Given parent cell-centred velocity/eta and a child mask/depth, sample the
parent flow at child cell centres/faces and solve a depth-weighted potential
correction so the child transport is divergence-free with zero normal flow on
coastline cells. This bends offshore flow around headlands and along bays,
unlike a plain bilinear downscale or a pointwise shallow-current taper.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse.linalg import spsolve

from fishmap.contracts import GridSpec


@dataclass
class ProjectionResult:
    eta: np.ndarray
    u: np.ndarray
    v: np.ndarray
    diagnostics: dict[str, Any]


def _sample(
    field: np.ndarray,
    parent_grid: GridSpec,
    xx: np.ndarray,
    yy: np.ndarray,
) -> np.ndarray:
    fx = (xx - parent_grid.x0) / parent_grid.dx - 0.5
    fy = (yy - parent_grid.y0) / parent_grid.dy - 0.5
    return np.asarray(
        ndimage.map_coordinates(
            np.asarray(field, dtype=np.float64),
            np.array([fy, fx]),
            order=1,
            mode="nearest",
        ),
        dtype=np.float64,
    )


def project_parent_flow(
    *,
    grid: GridSpec,
    wet: np.ndarray,
    depth: np.ndarray,
    parent_grid: GridSpec,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    depth_floor_m: float = 5.0,
    taper_zero_m: float = 1.0,
    taper_full_m: float = 5.0,
    pad_cells: int = 8,
    max_speed_factor: float = 1.6,
    divergence_target: np.ndarray | None = None,
    restore_energy: bool = True,
    extra_u: np.ndarray | None = None,
    extra_v: np.ndarray | None = None,
    open_external: np.ndarray | None = None,
) -> ProjectionResult:
    """Project parent flow to child geometry.

    ``divergence_target`` is an optional target divergence (1/s) for
    non-divergence-free regimes such as harbour tidal filling. In that case a
    positive value means divergence/outflow and a negative value means
    convergence/inflow; the continuity equation is ``div(q) = target``.
    """
    wet_orig = np.asarray(wet, dtype=bool)
    depth_orig = np.where(
        wet_orig, np.maximum(np.asarray(depth, dtype=np.float64), 0.0), 0.0
    )
    source_orig: np.ndarray | None = None
    if divergence_target is not None:
        source_orig = np.asarray(divergence_target, dtype=np.float64)
        if source_orig.shape != wet_orig.shape:
            raise ValueError("divergence_target must match wet mask shape")
    extra_u_orig = None
    extra_v_orig = None
    if extra_u is not None and extra_v is not None:
        extra_u_orig = np.asarray(extra_u, dtype=np.float64)
        extra_v_orig = np.asarray(extra_v, dtype=np.float64)
        if extra_u_orig.shape != wet_orig.shape or extra_v_orig.shape != wet_orig.shape:
            raise ValueError("extra_u/extra_v must match wet mask shape")
    pad = max(0, int(pad_cells))
    if pad > 0:
        wet = np.pad(wet_orig, pad, mode="edge")
        depth = np.pad(depth_orig, pad, mode="edge")
        source = (
            np.pad(source_orig, pad, mode="edge")
            if source_orig is not None
            else None
        )
        extra_u_pad = (
            np.pad(extra_u_orig, pad, mode="edge")
            if extra_u_orig is not None
            else None
        )
        extra_v_pad = (
            np.pad(extra_v_orig, pad, mode="edge")
            if extra_v_orig is not None
            else None
        )
        external_pad = (
            np.pad(
                np.asarray(open_external, dtype=bool),
                pad,
                mode="constant",
                constant_values=False,
            )
            if open_external is not None
            else None
        )
        solve_grid = grid.model_copy(
            update={
                "x0": grid.x0 - pad * grid.dx,
                "y0": grid.y0 - pad * grid.dy,
                "nx": grid.nx + 2 * pad,
                "ny": grid.ny + 2 * pad,
            }
        )
    else:
        wet = wet_orig
        depth = depth_orig
        source = source_orig
        extra_u_pad = extra_u_orig
        extra_v_pad = extra_v_orig
        external_pad = (
            np.asarray(open_external, dtype=bool)
            if open_external is not None
            else None
        )
        solve_grid = grid
    ny, nx = wet.shape
    dx, dy = float(solve_grid.dx), float(solve_grid.dy)

    cx = solve_grid.x0 + (np.arange(nx) + 0.5) * dx
    cy = solve_grid.y0 + (np.arange(ny) + 0.5) * dy
    cxg, cyg = np.meshgrid(cx, cy)
    eta_cell = _sample(parent_eta, parent_grid, cxg, cyg)
    u_parent_cell = _sample(parent_u, parent_grid, cxg, cyg)
    v_parent_cell = _sample(parent_v, parent_grid, cxg, cyg)

    # Parent velocities sampled at child cell faces.
    ux = solve_grid.x0 + np.arange(nx + 1) * dx
    ux_grid, uy_grid = np.meshgrid(ux, cy)
    vx_grid, vy_grid = np.meshgrid(cx, solve_grid.y0 + np.arange(ny + 1) * dy)
    u_parent = _sample(parent_u, parent_grid, ux_grid, uy_grid)
    v_parent = _sample(parent_v, parent_grid, vx_grid, vy_grid)
    if extra_u_pad is not None and extra_v_pad is not None:
        # Include the independent wind/wave surface forcing before the
        # coastline projection so headlands and bays steer it too.
        u_parent_cell = u_parent_cell + extra_u_pad
        v_parent_cell = v_parent_cell + extra_v_pad
        u_extra_face = np.zeros((ny, nx + 1), dtype=np.float64)
        u_extra_face[:, 0] = extra_u_pad[:, 0]
        u_extra_face[:, nx] = extra_u_pad[:, -1]
        u_extra_face[:, 1:nx] = 0.5 * (extra_u_pad[:, :-1] + extra_u_pad[:, 1:])
        v_extra_face = np.zeros((ny + 1, nx), dtype=np.float64)
        v_extra_face[0, :] = extra_v_pad[0, :]
        v_extra_face[ny, :] = extra_v_pad[-1, :]
        v_extra_face[1:ny, :] = 0.5 * (extra_v_pad[:-1, :] + extra_v_pad[1:, :])
        u_parent = u_parent + u_extra_face
        v_parent = v_parent + v_extra_face

    # Effective depth for transport: avoid singular huge velocities in cells
    # where the coarse pilot bathymetry is unrealistically shallow, while
    # preserving the coastline mask for flow steering.
    h_eff = np.where(wet, np.maximum(depth, depth_floor_m), 0.0)

    # Open faces: wet-wet interior faces plus wet outer-domain faces.  For a
    # nested sub-mask (mixed harbour zone), faces adjacent to ``open_external``
    # cells (wet outside the subset) are also open exchange boundaries.
    u_open = np.zeros((ny, nx + 1), dtype=bool)
    u_open[:, 0] = wet[:, 0]
    u_open[:, nx] = wet[:, -1]
    u_open[:, 1:nx] = wet[:, :-1] & wet[:, 1:]
    v_open = np.zeros((ny + 1, nx), dtype=bool)
    v_open[0, :] = wet[0, :]
    v_open[ny, :] = wet[-1, :]
    v_open[1:ny, :] = wet[:-1, :] & wet[1:, :]
    if external_pad is not None:
        if external_pad.shape != wet.shape:
            raise ValueError("open_external must match wet mask shape")
        u_open[:, 1:nx] |= (wet[:, :-1] & external_pad[:, 1:]) | (
            external_pad[:, :-1] & wet[:, 1:]
        )
        v_open[1:ny, :] |= (wet[:-1, :] & external_pad[1:, :]) | (
            external_pad[:-1, :] & wet[1:, :]
        )

    h_u = np.zeros((ny, nx + 1), dtype=np.float64)
    h_u[:, 1:nx] = 0.5 * (h_eff[:, :-1] + h_eff[:, 1:])
    h_u[:, 0] = h_eff[:, 0]
    h_u[:, nx] = h_eff[:, -1]
    h_v = np.zeros((ny + 1, nx), dtype=np.float64)
    h_v[1:ny, :] = 0.5 * (h_eff[:-1, :] + h_eff[1:, :])
    h_v[0, :] = h_eff[0, :]
    h_v[ny, :] = h_eff[-1, :]

    q_u = h_u * u_parent
    q_v = h_v * v_parent

    wet_indices = -np.ones((ny, nx), dtype=np.int64)
    n = int(wet.sum())
    if n == 0:
        if pad > 0:
            sl = (slice(pad, pad + wet_orig.shape[0]), slice(pad, pad + wet_orig.shape[1]))
            eta_cell = eta_cell[sl]
            wet_out = wet_orig
        else:
            wet_out = wet
        return ProjectionResult(
            eta=np.where(wet_out, eta_cell, 0.0),
            u=np.zeros(wet_out.shape, dtype=np.float64),
            v=np.zeros(wet_out.shape, dtype=np.float64),
            diagnostics={
                "wet_cells": 0,
                "projection_calls": 0,
                "pad_cells": pad,
                "energy_scale": 0.0,
                "max_abs_potential": 0.0,
            },
        )
    wet_indices[wet] = np.arange(n, dtype=np.int64)

    # Vectorized finite-volume matrix assembly.  Only wet cells are rows;
    # each open face either couples two wet cells (off-diagonal -c) or is a
    # zero-normal boundary/open_external face (diagonal +2c).  Building the
    # COO arrays with NumPy avoids the old per-cell Python add()/append loop,
    # which dominated 4K-grid projection time; the linear solve is unchanged.
    east_act = wet & u_open[:, 1 : nx + 1]
    west_act = wet & u_open[:, :nx]
    north_act = wet & v_open[1 : ny + 1, :]
    south_act = wet & v_open[:ny, :]

    east_nbr = np.zeros((ny, nx), dtype=bool)
    east_nbr[:, : nx - 1] = wet[:, : nx - 1] & wet[:, 1:]
    west_nbr = np.zeros((ny, nx), dtype=bool)
    west_nbr[:, 1:] = wet[:, 1:] & wet[:, : nx - 1]
    north_nbr = np.zeros((ny, nx), dtype=bool)
    north_nbr[: ny - 1, :] = wet[: ny - 1, :] & wet[1:, :]
    south_nbr = np.zeros((ny, nx), dtype=bool)
    south_nbr[1:, :] = wet[1:, :] & wet[: ny - 1, :]

    east_int = east_act & east_nbr
    west_int = west_act & west_nbr
    north_int = north_act & north_nbr
    south_int = south_act & south_nbr
    east_bnd = east_act & ~east_int
    west_bnd = west_act & ~west_int
    north_bnd = north_act & ~north_int
    south_bnd = south_act & ~south_int

    c_east = np.where(east_act, h_u[:, 1 : nx + 1] / dx, 0.0)
    c_west = np.where(west_act, h_u[:, :nx] / dx, 0.0)
    c_north = np.where(north_act, h_v[1 : ny + 1, :] / dy, 0.0)
    c_south = np.where(south_act, h_v[:ny, :] / dy, 0.0)

    diag = (
        c_east * (east_int.astype(np.float64) + 2.0 * east_bnd)
        + c_west * (west_int.astype(np.float64) + 2.0 * west_bnd)
        + c_north * (north_int.astype(np.float64) + 2.0 * north_bnd)
        + c_south * (south_int.astype(np.float64) + 2.0 * south_bnd)
    )
    rhs_grid = (
        -np.where(east_act, q_u[:, 1 : nx + 1], 0.0)
        + np.where(west_act, q_u[:, :nx], 0.0)
        - np.where(north_act, q_v[1 : ny + 1, :], 0.0)
        + np.where(south_act, q_v[:ny, :], 0.0)
    )
    if source is not None:
        # The sparse operators are written per unit face flux (without the
        # face length); multiplying by the square cell size converts the
        # divergence source (1/s) to the same units as the flux RHS.
        rhs_grid = rhs_grid + np.sqrt(dx * dy) * np.asarray(source, dtype=np.float64)
    isolated = wet & (diag <= 0.0)
    if isolated.any():
        diag = np.where(isolated, 1.0, diag)
        rhs_grid = np.where(isolated, 0.0, rhs_grid)
    rhs = rhs_grid[wet].astype(np.float64).copy()

    rows_parts: list[np.ndarray] = [np.arange(n, dtype=np.int64)]
    cols_parts: list[np.ndarray] = [np.arange(n, dtype=np.int64)]
    vals_parts: list[np.ndarray] = [diag[wet] + 1e-10]

    def add_links(mask: np.ndarray, rows_grid: np.ndarray, cols_grid: np.ndarray, coeff: np.ndarray) -> None:
        if not mask.any():
            return
        rows_parts.append(rows_grid[mask].astype(np.int64, copy=False))
        cols_parts.append(cols_grid[mask].astype(np.int64, copy=False))
        vals_parts.append(-coeff[mask])

    if east_int[:, : nx - 1].any():
        add_links(
            east_int[:, : nx - 1],
            wet_indices[:, : nx - 1],
            wet_indices[:, 1:],
            c_east[:, : nx - 1],
        )
    if west_int[:, 1:].any():
        add_links(
            west_int[:, 1:],
            wet_indices[:, 1:],
            wet_indices[:, : nx - 1],
            c_west[:, 1:],
        )
    if north_int[: ny - 1, :].any():
        add_links(
            north_int[: ny - 1, :],
            wet_indices[: ny - 1, :],
            wet_indices[1:, :],
            c_north[: ny - 1, :],
        )
    if south_int[1:, :].any():
        add_links(
            south_int[1:, :],
            wet_indices[1:, :],
            wet_indices[: ny - 1, :],
            c_south[1:, :],
        )
    rows = np.concatenate(rows_parts)
    cols = np.concatenate(cols_parts)
    vals = np.concatenate(vals_parts)
    matrix = sparse.coo_matrix((vals, (rows, cols)), shape=(n, n)).tocsr()
    try:
        phi_flat = spsolve(matrix, rhs)
    except Exception:
        phi_flat = np.zeros(n, dtype=np.float64)
    phi = np.zeros((ny, nx), dtype=np.float64)
    phi[wet] = np.nan_to_num(phi_flat, nan=0.0)

    u_face = np.zeros((ny, nx + 1), dtype=np.float64)
    u_face[:, 1:nx] = u_parent[:, 1:nx] - (phi[:, 1:nx] - phi[:, :-1]) / dx
    u_face[:, nx] = u_parent[:, nx] + 2.0 * phi[:, nx - 1] / dx
    u_face[:, 0] = u_parent[:, 0] - 2.0 * phi[:, 0] / dx
    u_face = np.where(u_open, u_face, 0.0)

    v_face = np.zeros((ny + 1, nx), dtype=np.float64)
    v_face[1:ny, :] = v_parent[1:ny, :] - (phi[1:ny, :] - phi[:-1, :]) / dy
    v_face[ny, :] = v_parent[ny, :] + 2.0 * phi[ny - 1, :] / dy
    v_face[0, :] = v_parent[0, :] - 2.0 * phi[0, :] / dy
    v_face = np.where(v_open, v_face, 0.0)

    # Face averaging with inactive land faces zero so coastal cells do not show
    # artificial normal flow pointing into the shore.
    u_cell = 0.5 * (u_face[:, :-1] + u_face[:, 1:])
    v_cell = 0.5 * (v_face[:-1, :] + v_face[1:, :])
    u_cell = np.where(wet, u_cell, 0.0)
    v_cell = np.where(wet, v_cell, 0.0)

    # Gentle surf-zone taper below 1-5 m on top of the depth floor.
    t = np.clip((depth - taper_zero_m) / max(taper_full_m - taper_zero_m, 1e-6), 0.0, 1.0)
    taper = t * t * (3.0 - 2.0 * t)

    # Restore overall energy to the sampled parent speed inside the original
    # child mask. Repeated nested projections would otherwise keep losing
    # amplitude near boundaries; a single global scale preserves the projected
    # spatial direction/pattern without position-dependent amplification.
    if pad > 0:
        sl = (slice(pad, pad + wet_orig.shape[0]), slice(pad, pad + wet_orig.shape[1]))
        u_cell_orig = u_cell[sl]
        v_cell_orig = v_cell[sl]
        u_parent_cell_orig = u_parent_cell[sl]
        v_parent_cell_orig = v_parent_cell[sl]
        parent_speed_orig = np.hypot(u_parent_cell_orig, v_parent_cell_orig)
        taper_orig = taper[sl]
        wet_check = wet_orig
    else:
        u_cell_orig = u_cell
        v_cell_orig = v_cell
        u_parent_cell_orig = u_parent_cell
        v_parent_cell_orig = v_parent_cell
        parent_speed_orig = np.hypot(u_parent_cell_orig, v_parent_cell_orig)
        taper_orig = taper
        wet_check = wet
    raw_speed = np.hypot(u_cell_orig, v_cell_orig)
    energy_scale = 1.0
    if restore_energy:
        target_speed = parent_speed_orig * taper_orig
        raw_sum = float(raw_speed[wet_check].sum())
        target_sum = float(target_speed[wet_check].sum())
        if raw_sum > 1e-12 and target_sum > 0.0:
            energy_scale = float(np.clip(target_sum / raw_sum, 0.25, 8.0))
        local_scale = np.full_like(raw_speed, energy_scale)
        # Cap projected acceleration around headlands to a plausible multiple of
        # the local parent speed.
        max_factor = float(max_speed_factor)
        cap_scale = np.where(
            raw_speed > 1e-12,
            max_factor * parent_speed_orig / np.maximum(raw_speed, 1e-12),
            energy_scale,
        )
        local_scale = np.minimum(local_scale, cap_scale)
        u_cell = u_cell_orig * local_scale
        v_cell = v_cell_orig * local_scale
        # A one-cell-wide wet pocket (e.g. a narrow harbour mouth represented
        # by a single coarse-mask cell) has no open projected face and would
        # be set to exactly zero by the zero-normal solve.  Preserve the
        # sampled parent flow in such stalled cells so the zero does not
        # propagate down the nested parent chain as a land shadow.
        stalled = (
            wet_check
            & (raw_speed < 1e-6)
            & (parent_speed_orig > 1e-4)
        )
        if stalled.any():
            u_cell = np.where(
                stalled, u_parent_cell_orig * taper_orig, u_cell
            )
            v_cell = np.where(
                stalled, v_parent_cell_orig * taper_orig, v_cell
            )
    else:
        # Regimes with their own continuity source (harbour tidal exchange)
        # keep the projected velocity instead of rescaling it to the parent
        # speed budget; still apply the local shallow-water taper.
        u_cell = u_cell_orig * taper_orig
        v_cell = v_cell_orig * taper_orig
    if pad > 0:
        eta_cell = eta_cell[pad : pad + wet_orig.shape[0], pad : pad + wet_orig.shape[1]]
        wet_out = wet_orig
    else:
        wet_out = wet
    return ProjectionResult(
        eta=np.where(wet_out, eta_cell, 0.0),
        u=np.where(wet_out, u_cell, 0.0),
        v=np.where(wet_out, v_cell, 0.0),
        diagnostics={
            "model": "coast-aware depth-weighted divergence-free projection",
            "wet_cells": int(wet_out.sum()),
            "depth_floor_m": depth_floor_m,
            "taper_zero_m": taper_zero_m,
            "taper_full_m": taper_full_m,
            "pad_cells": pad,
            "energy_scale": round(energy_scale, 4),
            "max_abs_potential": round(float(np.max(np.abs(phi))), 3) if n else 0.0,
        },
    )
