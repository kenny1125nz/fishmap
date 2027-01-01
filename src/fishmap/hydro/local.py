"""Nested 10 x 10 detail simulation inside one parent model cell.

The local solver is the same depth-averaged barotropic shallow-water physics as
the harbour-wide model, but it is run on a much finer grid (16 m cells inside a
160 m parent cell).  The parent run supplies open-boundary elevation and
velocity forcing, sampled at the local cells/faces from the parent cell-centred
fields.  It is one-way nesting: the local box does not feed back into the
harbour model.

This is a prototype for shore-scale relative patterns, not a calibrated
nearshore forecast.  The fixed wet/dry mask comes from the high-resolution
coastline raster and the depth grid can be sampled from the GWRC harbour depth
raster.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from scipy import ndimage

from fishmap.contracts import GridSpec


@dataclass(frozen=True)
class LocalTideParameters:
    dx: float
    dy: float
    warmup_seconds: float = 1800.0
    gravity: float = 9.81
    drag_coefficient: float = 0.0025
    obstacle_drag_multiplier: float = 6.0
    horizontal_viscosity: float = 2.0
    min_depth_m: float = 1.0
    include_advection: bool = True
    max_dt_seconds: float = 0.5
    cfl_target: float = 0.7
    relax_tau_seconds: float = 0.0
    relax_eta_tau_seconds: float = 0.0
    balance_parent: bool = False
    n_sigma: int = 8
    vertical_viscosity: float = 0.005
    boundary_velocity_relax_seconds: float = 30.0


@dataclass
class LocalTideResult:
    eta: np.ndarray
    u: np.ndarray
    v: np.ndarray
    speed: np.ndarray
    wet: np.ndarray
    depth: np.ndarray
    diagnostics: dict


def _sample_parent(
    field: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    parent_grid: GridSpec,
) -> np.ndarray:
    """Bilinearly sample a parent cell-centred field at local coordinates."""
    fx = (x - parent_grid.x0) / parent_grid.dx - 0.5
    fy = (y - parent_grid.y0) / parent_grid.dy - 0.5
    coords = np.array([fy, fx])
    return ndimage.map_coordinates(field, coords, order=1, mode="nearest")


def _local_parent_snapshot(
    eta_parent: np.ndarray,
    u_parent: np.ndarray,
    v_parent: np.ndarray,
    parent_grid: GridSpec,
    local_x0: float,
    local_y0: float,
    local_dx: float,
    local_dy: float,
    ny: int,
    nx: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    cell_x = local_x0 + (np.arange(nx) + 0.5) * local_dx
    cell_y = local_y0 + (np.arange(ny) + 0.5) * local_dy
    cx, cy = np.meshgrid(cell_x, cell_y)
    eta = _sample_parent(eta_parent, cx, cy, parent_grid)
    u_cell = _sample_parent(u_parent, cx, cy, parent_grid)
    v_cell = _sample_parent(v_parent, cx, cy, parent_grid)

    ux = local_x0 + np.arange(nx + 1) * local_dx
    ux_grid, uy_grid = np.meshgrid(ux, cell_y)
    u_face = _sample_parent(u_parent, ux_grid, uy_grid, parent_grid)

    vy = local_y0 + np.arange(ny + 1) * local_dy
    vx_grid, vy_grid = np.meshgrid(cell_x, vy)
    v_face = _sample_parent(v_parent, vx_grid, vy_grid, parent_grid)
    return eta, u_cell, v_cell, u_face, v_face


def taper_shallow_currents(
    u: np.ndarray,
    v: np.ndarray,
    depth: np.ndarray,
    wet: np.ndarray | None = None,
    *,
    zero_depth_m: float = 2.0,
    full_depth_m: float = 12.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Smoothly damp depth-averaged currents in unresolved very shallow water.

    Without wave breaking/runup physics the shallow-water prototype can
    generate unrealistically strong currents in 1-5 m surf-zone cells. Taper
    currents from zero depth to full depth with a smoothstep so deeper flows
    and shelf patterns remain unchanged.
    """
    h = np.asarray(depth, dtype=np.float64)
    t = np.clip((h - zero_depth_m) / max(full_depth_m - zero_depth_m, 1e-6), 0.0, 1.0)
    factor = t * t * (3.0 - 2.0 * t)
    if wet is not None:
        factor = np.where(np.asarray(wet, dtype=bool), factor, 0.0)
    return np.asarray(u) * factor, np.asarray(v) * factor


def simulate_local_tide(
    *,
    wet: np.ndarray,
    depth: np.ndarray,
    params: LocalTideParameters,
    parent_eta: np.ndarray,
    parent_u: np.ndarray,
    parent_v: np.ndarray,
    parent_times: list[datetime],
    parent_grid: GridSpec,
    local_x0: float,
    local_y0: float,
    target_time_index: int,
    roughness: np.ndarray | None = None,
) -> LocalTideResult:
    """Integrate one small local box ending at the selected parent time.

    ``parent_eta``/``parent_u``/``parent_v`` are cell-centred parent fields with
    shape ``(nt, parent_ny, parent_nx)``.  Boundary wet cells get the parent
    elevation and boundary-adjacent active faces get parent velocities.  The
    interior starts from the parent state and evolves freely for
    ``warmup_seconds`` before the final snapshot.
    """
    wet = np.asarray(wet, dtype=bool).copy()
    depth = np.asarray(depth, dtype=np.float64)
    if wet.ndim != 2 or wet.shape != depth.shape:
        raise ValueError("wet and depth must be matching 2D arrays")
    ny, nx = wet.shape
    if nx < 1 or ny < 1:
        raise ValueError("Local grid must contain at least one cell")

    parent_eta = np.asarray(parent_eta, dtype=np.float64)
    parent_u = np.asarray(parent_u, dtype=np.float64)
    parent_v = np.asarray(parent_v, dtype=np.float64)
    if parent_eta.ndim != 3:
        raise ValueError("parent_eta must have shape (nt, ny, nx)")
    if parent_u.shape != parent_eta.shape or parent_v.shape != parent_eta.shape:
        raise ValueError("parent velocity arrays must match parent_eta shape")
    if len(parent_times) != parent_eta.shape[0]:
        raise ValueError("parent_times length must match parent field time axis")
    if not 0 <= target_time_index < len(parent_times):
        raise ValueError("target_time_index is outside parent_times")

    dx, dy = float(params.dx), float(params.dy)
    if dx <= 0 or dy <= 0:
        raise ValueError("Local grid spacing must be positive")

    # Keep only wet components connected to an open-boundary edge cell.
    labels, _ = ndimage.label(wet)
    edge_labels = (
        set(np.unique(labels[0, :]))
        | set(np.unique(labels[-1, :]))
        | set(np.unique(labels[:, 0]))
        | set(np.unique(labels[:, -1]))
    )
    edge_labels.discard(0)
    wet = np.isin(labels, list(edge_labels))
    if not wet.any():
        raise ValueError("No open water in the local box")

    depth = np.where(wet, np.maximum(depth, params.min_depth_m), 0.0)
    h = depth.astype(np.float64)

    jj, ii = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
    forced = wet & ((jj == 0) | (jj == ny - 1) | (ii == 0) | (ii == nx - 1))
    if not forced.any():
        raise ValueError("No open-boundary wet cells in the local box")

    u_active = np.zeros((ny, nx + 1), dtype=bool)
    u_active[:, 1:nx] = wet[:, :-1] & wet[:, 1:]
    v_active = np.zeros((ny + 1, nx), dtype=bool)
    v_active[1:ny, :] = wet[:-1, :] & wet[1:, :]
    forced_u = np.zeros_like(u_active)
    forced_u[:, 1:nx] = (forced[:, :-1] | forced[:, 1:]) & u_active[:, 1:nx]
    forced_v = np.zeros_like(v_active)
    forced_v[1:ny, :] = (forced[:-1, :] | forced[1:, :]) & v_active[1:ny, :]

    h_left = np.zeros((ny, nx + 1))
    h_left[:, 1:] = h
    h_right = np.zeros((ny, nx + 1))
    h_right[:, :-1] = h
    h_u = 0.5 * (h_left + h_right)
    h_south = np.zeros((ny + 1, nx))
    h_south[1:, :] = h
    h_north = np.zeros((ny + 1, nx))
    h_north[:-1, :] = h
    h_v = 0.5 * (h_south + h_north)

    if roughness is not None:
        rough = np.clip(np.asarray(roughness, dtype=np.float64), 0.0, 1.0)
        if rough.shape != wet.shape:
            raise ValueError("roughness must match wet/depth shape")
        rough = np.where(wet, rough, 0.0)
        rough_u = np.zeros((ny, nx + 1), dtype=np.float64)
        rough_u[:, 1:nx] = 0.5 * (rough[:, :-1] + rough[:, 1:])
        rough_v = np.zeros((ny + 1, nx), dtype=np.float64)
        rough_v[1:ny, :] = 0.5 * (rough[:-1, :] + rough[1:, :])
        drag_u = 1.0 + float(params.obstacle_drag_multiplier) * rough_u
        drag_v = 1.0 + float(params.obstacle_drag_multiplier) * rough_v
    else:
        drag_u = 1.0
        drag_v = 1.0

    g = float(params.gravity)
    inv_dx, inv_dy = 1.0 / dx, 1.0 / dy
    cfl_coeff = math.sqrt(g * (float(h.max()) + 1.0)) * math.sqrt(
        inv_dx**2 + inv_dy**2
    )
    dt_target = min(float(params.max_dt_seconds), float(params.cfl_target) / cfl_coeff)
    warmup = float(params.warmup_seconds)
    if warmup <= 0 or dt_target <= 0:
        raise ValueError("warmup_seconds and local timestep must be positive")
    n_steps = max(1, int(round(warmup / dt_target)))
    dt = warmup / n_steps
    cfl = cfl_coeff * dt
    if cfl >= 0.95:
        raise ValueError(
            f"Local CFL {cfl:.2f} too high; reduce max_dt_seconds or cfl_target"
        )

    local_x0 = float(local_x0)
    local_y0 = float(local_y0)

    snapshots: dict[int, tuple[np.ndarray, ...]] = {}

    def snapshot(index: int) -> tuple[np.ndarray, ...]:
        if index not in snapshots:
            snapshots[index] = _local_parent_snapshot(
                parent_eta[index],
                parent_u[index],
                parent_v[index],
                parent_grid,
                local_x0,
                local_y0,
                dx,
                dy,
                ny,
                nx,
            )
        return snapshots[index]

    def forcing(t: datetime) -> tuple[np.ndarray, ...]:
        if t <= parent_times[0]:
            return snapshot(0)
        if t >= parent_times[-1]:
            return snapshot(len(parent_times) - 1)
        hi = bisect.bisect_right(parent_times, t)
        if hi <= 0:
            return snapshot(0)
        if hi >= len(parent_times):
            return snapshot(len(parent_times) - 1)
        lo = hi - 1
        span = (parent_times[hi] - parent_times[lo]).total_seconds()
        fraction = (
            (t - parent_times[lo]).total_seconds() / span if span > 0 else 0.0
        )
        if lo not in snapshots:
            snapshots[lo] = snapshot(lo)
        if hi not in snapshots:
            snapshots[hi] = snapshot(hi)
        a = snapshots[lo]
        b = snapshots[hi]
        return tuple((1.0 - fraction) * x + fraction * y for x, y in zip(a, b))

    target_time = parent_times[target_time_index]
    start = target_time - timedelta(seconds=warmup)
    eta0, _uc0, _vc0, uf0, vf0 = forcing(start)
    eta = np.where(wet, eta0, 0.0)
    u = np.where(u_active, uf0, 0.0)
    v = np.where(v_active, vf0, 0.0)
    u[forced_u] = uf0[forced_u]
    v[forced_v] = vf0[forced_v]
    eta[forced] = eta0[forced]

    relax_tau = float(params.relax_tau_seconds)
    relax_eta_tau = float(params.relax_eta_tau_seconds) or relax_tau
    balance_parent = bool(params.balance_parent)
    if relax_tau > 0.0 or relax_eta_tau > 0.0 or balance_parent:
        eta_target, _uc_target, _vc_target, uf_target, vf_target = snapshot(0)
    else:
        eta_target = uf_target = vf_target = None

    drag = float(params.drag_coefficient)
    viscosity = float(params.horizontal_viscosity)
    include_advection = bool(params.include_advection)

    for step in range(1, n_steps + 1):
        t = start + timedelta(seconds=step * dt)
        eta_b, _uc_b, _vc_b, uf_b, vf_b = forcing(t)

        eta_for_pressure = eta - eta_target if balance_parent else eta
        eta_left = np.zeros((ny, nx + 1))
        eta_left[:, 1:] = eta_for_pressure
        eta_right = np.zeros((ny, nx + 1))
        eta_right[:, :-1] = eta_for_pressure
        deta_dx = (eta_right - eta_left) * inv_dx
        h_face_u = np.maximum(h_u + 0.5 * (eta_left + eta_right), 0.05)

        eta_south = np.zeros((ny + 1, nx))
        eta_south[1:, :] = eta_for_pressure
        eta_north = np.zeros((ny + 1, nx))
        eta_north[:-1, :] = eta_for_pressure
        deta_dy = (eta_north - eta_south) * inv_dy
        h_face_v = np.maximum(h_v + 0.5 * (eta_south + eta_north), 0.05)

        u_cell = 0.5 * (u[:, :-1] + u[:, 1:])
        v_cell = 0.5 * (v[:-1, :] + v[1:, :])
        v_at_u = np.zeros_like(u)
        v_at_u[:, 1:nx] = 0.5 * (v_cell[:, :-1] + v_cell[:, 1:])
        u_at_v = np.zeros_like(v)
        u_at_v[1:ny, :] = 0.5 * (u_cell[:-1, :] + u_cell[1:, :])

        if viscosity:
            up = np.pad(u, ((1, 1), (1, 1)), mode="constant")
            lap_u = (
                (up[1:-1, 2:] - 2.0 * up[1:-1, 1:-1] + up[1:-1, :-2])
                * inv_dx**2
                + (up[2:, 1:-1] - 2.0 * up[1:-1, 1:-1] + up[:-2, 1:-1])
                * inv_dy**2
            )
            vp = np.pad(v, ((1, 1), (1, 1)), mode="constant")
            lap_v = (
                (vp[1:-1, 2:] - 2.0 * vp[1:-1, 1:-1] + vp[1:-1, :-2])
                * inv_dx**2
                + (vp[2:, 1:-1] - 2.0 * vp[1:-1, 1:-1] + vp[:-2, 1:-1])
                * inv_dy**2
            )
        else:
            lap_u = 0.0
            lap_v = 0.0

        if include_advection:
            u_west = np.zeros_like(u)
            u_west[:, 1:] = u[:, :-1]
            u_east = np.zeros_like(u)
            u_east[:, :-1] = u[:, 1:]
            up_y = np.pad(u, ((1, 1), (0, 0)), mode="edge")
            u_south = up_y[:-2, :]
            u_north = up_y[2:, :]
            dudx = np.where(u >= 0.0, (u - u_west) * inv_dx, (u_east - u) * inv_dx)
            dudy = np.where(
                v_at_u >= 0.0, (u - u_south) * inv_dy, (u_north - u) * inv_dy
            )
            adv_u = u * dudx + v_at_u * dudy

            vp_x = np.pad(v, ((0, 0), (1, 1)), mode="edge")
            v_west = vp_x[:, :-2]
            v_east = vp_x[:, 2:]
            v_south = np.zeros_like(v)
            v_south[1:, :] = v[:-1, :]
            v_north = np.zeros_like(v)
            v_north[:-1, :] = v[1:, :]
            dvdx = np.where(
                u_at_v >= 0.0, (v - v_west) * inv_dx, (v_east - v) * inv_dx
            )
            dvdy = np.where(v >= 0.0, (v - v_south) * inv_dy, (v_north - v) * inv_dy)
            adv_v = u_at_v * dvdx + v * dvdy
        else:
            adv_u = 0.0
            adv_v = 0.0

        speed_u = np.hypot(u, v_at_u)
        speed_v = np.hypot(v, u_at_v)
        u_star = u + dt * (-g * deta_dx - adv_u + viscosity * lap_u)
        v_star = v + dt * (-g * deta_dy - adv_v + viscosity * lap_v)
        u_new = u_star / (1.0 + dt * drag * drag_u * speed_u / h_face_u)
        v_new = v_star / (1.0 + dt * drag * drag_v * speed_v / h_face_v)
        u_new *= u_active
        v_new *= v_active
        u_new[forced_u] = uf_b[forced_u]
        v_new[forced_v] = vf_b[forced_v]
        if relax_tau > 0.0:
            alpha = min(1.0, dt / relax_tau)
            u_new += alpha * (uf_target - u_new) * u_active
            v_new += alpha * (vf_target - v_new) * v_active
            u_new *= u_active
            v_new *= v_active
            u_new[forced_u] = uf_b[forced_u]
            v_new[forced_v] = vf_b[forced_v]

        flux_u = u_new * h_face_u * u_active
        flux_v = v_new * h_face_v * v_active
        if balance_parent:
            # Prescribed parent transport imbalance is treated as a background
            # source/sink; continuity only integrates the child perturbation.
            flux_u = flux_u - uf_target * h_face_u * u_active
            flux_v = flux_v - vf_target * h_face_v * v_active
        divergence = (flux_u[:, 1:] - flux_u[:, :-1]) * inv_dx + (
            flux_v[1:, :] - flux_v[:-1, :]
        ) * inv_dy
        eta_new = eta - dt * divergence
        if relax_eta_tau > 0.0:
            alpha = min(1.0, dt / relax_eta_tau)
            eta_new += alpha * (eta_target - eta_new)
        eta_new[forced] = eta_b[forced]
        eta_new[~wet] = 0.0
        eta, u, v = eta_new, u_new, v_new

    # Reconstruct cell-centred velocities from active faces only. Averaging in
    # inactive zero faces (land or domain edge) would halve speeds in coastal
    # and detail-border cells and create an artificial low-speed strip.
    u_left_active = u_active[:, :-1]
    u_right_active = u_active[:, 1:]
    u_weight = u_left_active.astype(np.float64) + u_right_active.astype(np.float64)
    u_sum = np.where(u_left_active, u[:, :-1], 0.0) + np.where(
        u_right_active, u[:, 1:], 0.0
    )
    u_cell = np.where(
        wet & (u_weight > 0), u_sum / np.maximum(u_weight, 1.0), 0.0
    )
    v_south_active = v_active[:-1, :]
    v_north_active = v_active[1:, :]
    v_weight = v_south_active.astype(np.float64) + v_north_active.astype(np.float64)
    v_sum = np.where(v_south_active, v[:-1, :], 0.0) + np.where(
        v_north_active, v[1:, :], 0.0
    )
    v_cell = np.where(
        wet & (v_weight > 0), v_sum / np.maximum(v_weight, 1.0), 0.0
    )
    speed = np.where(wet, np.hypot(u_cell, v_cell), 0.0)
    wet_speed = speed[wet]
    diagnostics = {
        "n_steps": int(n_steps),
        "dt_seconds": round(dt, 6),
        "warmup_seconds": round(warmup, 1),
        "cfl_gravity_wave": round(cfl, 3),
        "grid_cells": int(ny * nx),
        "wet_cells": int(wet.sum()),
        "open_boundary_cells": int(forced.sum()),
        "open_boundary_faces": int(forced_u.sum() + forced_v.sum()),
        "max_speed_m_s": round(float(wet_speed.max()), 5) if wet_speed.size else 0.0,
        "mean_speed_m_s": round(float(wet_speed.mean()), 5) if wet_speed.size else 0.0,
        "max_abs_eta_m": round(float(np.abs(eta[wet]).max()), 5) if wet.any() else 0.0,
    }
    return LocalTideResult(
        eta=eta,
        u=u_cell,
        v=v_cell,
        speed=speed,
        wet=wet,
        depth=depth,
        diagnostics=diagnostics,
    )
