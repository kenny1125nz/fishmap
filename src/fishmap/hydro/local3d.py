"""Local 3D sigma-layer barotropic shallow-water solver for detail boxes.

This is a one-way nested, hydrostatic, terrain-following (sigma) model. It keeps
the same horizontal C-grid as :mod:`fishmap.hydro.local`, but carries horizontal
velocity on multiple sigma layers with vertical eddy viscosity and bottom drag
applied in the bottom layer. The free surface is depth-integrated continuity of
the layer transports. Density is uniform (barotropic) for now: no wind, waves,
stratification or salinity/temperature yet.

The goal is local vertical structure around rocky detail boxes (vertical shear,
near-bed slower flow, depth-specific currents), not a calibrated coastal ocean
model.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from scipy import ndimage

from fishmap.contracts import GridSpec
from fishmap.hydro.local import LocalTideParameters, _local_parent_snapshot


@dataclass
class LocalTide3DResult:
    eta: np.ndarray  # (ny, nx)
    u: np.ndarray  # (nz, ny, nx) cell-centred eastward velocity
    v: np.ndarray  # (nz, ny, nx) cell-centred northward velocity
    speed: np.ndarray  # (nz, ny, nx)
    wet: np.ndarray  # (ny, nx)
    depth: np.ndarray  # (ny, nx) effective wet depth used by solver
    diagnostics: dict


def simulate_local_tide_3d(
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
) -> LocalTide3DResult:
    wet = np.asarray(wet, dtype=bool).copy()
    depth = np.asarray(depth, dtype=np.float64)
    if wet.ndim != 2 or wet.shape != depth.shape:
        raise ValueError("wet and depth must be matching 2D arrays")
    ny, nx = wet.shape
    if nx < 1 or ny < 1:
        raise ValueError("Local grid must contain at least one cell")
    nz = int(params.n_sigma)
    if nz < 2:
        raise ValueError("3D local solver needs at least 2 sigma layers")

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
        drag_factor_u = 1.0 + float(params.obstacle_drag_multiplier) * rough_u
        drag_factor_v = 1.0 + float(params.obstacle_drag_multiplier) * rough_v
    else:
        drag_factor_u = 1.0
        drag_factor_v = 1.0

    g = float(params.gravity)
    inv_dx, inv_dy = 1.0 / dx, 1.0 / dy
    cfl_coeff = math.sqrt(g * (float(h.max()) + 1.0)) * math.sqrt(
        inv_dx**2 + inv_dy**2
    )
    dt_target = min(float(params.max_dt_seconds), float(params.cfl_target) / cfl_coeff)
    kz = float(params.vertical_viscosity)
    warmup = float(params.warmup_seconds)
    if warmup <= 0 or dt_target <= 0:
        raise ValueError("warmup_seconds and local timestep must be positive")
    if kz > 0:
        h_min = max(float(h[wet].min()), 0.1)
        # Explicit vertical diffusion stability: 2 * dt * kz * nz^2 / h^2 < 1.
        vert_dt_limit = 0.4 * h_min * h_min / (kz * nz * nz)
        dt_target = min(dt_target, vert_dt_limit)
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
    u = np.zeros((nz, ny, nx + 1), dtype=np.float64)
    v = np.zeros((nz, ny + 1, nx), dtype=np.float64)
    u[:] = np.where(u_active, uf0, 0.0)[None, :, :]
    v[:] = np.where(v_active, vf0, 0.0)[None, :, :]
    u[:, forced_u] = uf0[forced_u]
    v[:, forced_v] = vf0[forced_v]
    eta[forced] = eta0[forced]

    drag = float(params.drag_coefficient)
    viscosity = float(params.horizontal_viscosity)
    include_advection = bool(params.include_advection)
    balance_parent = bool(params.balance_parent)
    velocity_relax = float(
        getattr(params, "boundary_velocity_relax_seconds", 30.0)
    )
    boundary_alpha = (
        1.0
        if velocity_relax <= 0.0
        else min(1.0, dt / max(velocity_relax, dt))
    )
    # The parent 2D field is a kinematic/adaptive surface-flow estimate (it can
    # include coastline tangent steering and wave drift) rather than a pressure-
    # balanced shallow-water state.  Gently relax the whole local water column
    # toward the parent velocity as well as the boundary faces so the local 3D
    # detail stays directionally consistent with the displayed background
    # instead of spinning up a pressure-driven interior flow of its own.
    relax_tau = float(getattr(params, "relax_tau_seconds", 0.0))
    interior_alpha = (
        0.0
        if relax_tau <= 0.0
        else min(1.0, dt / max(relax_tau, dt))
    )

    for step in range(1, n_steps + 1):
        t = start + timedelta(seconds=step * dt)
        eta_b, _uc_b, _vc_b, uf_b, vf_b = forcing(t)

        eta_for_pressure = eta - eta_b if balance_parent else eta
        eta_left = np.zeros((ny, nx + 1))
        eta_left[:, 1:] = eta_for_pressure
        eta_right = np.zeros((ny, nx + 1))
        eta_right[:, :-1] = eta_for_pressure
        deta_dx = (eta_right - eta_left) * inv_dx
        h_face_u = np.maximum(h_u + 0.5 * (eta_left + eta_right), 0.05)
        dz_u = h_face_u / nz

        eta_south = np.zeros((ny + 1, nx))
        eta_south[1:, :] = eta_for_pressure
        eta_north = np.zeros((ny + 1, nx))
        eta_north[:-1, :] = eta_for_pressure
        deta_dy = (eta_north - eta_south) * inv_dy
        h_face_v = np.maximum(h_v + 0.5 * (eta_south + eta_north), 0.05)
        dz_v = h_face_v / nz

        u_cell = 0.5 * (u[:, :, :-1] + u[:, :, 1:])
        v_cell = 0.5 * (v[:, :-1, :] + v[:, 1:, :])
        v_at_u = np.zeros_like(u)
        v_at_u[:, :, 1:nx] = 0.5 * (v_cell[:, :, :-1] + v_cell[:, :, 1:])
        u_at_v = np.zeros_like(v)
        u_at_v[:, 1:ny, :] = 0.5 * (u_cell[:, :-1, :] + u_cell[:, 1:, :])

        if viscosity:
            up = np.pad(u, ((0, 0), (1, 1), (1, 1)), mode="constant")
            lap_u = (
                (up[:, 1:-1, 2:] - 2.0 * up[:, 1:-1, 1:-1] + up[:, 1:-1, :-2])
                * inv_dx**2
                + (up[:, 2:, 1:-1] - 2.0 * up[:, 1:-1, 1:-1] + up[:, :-2, 1:-1])
                * inv_dy**2
            )
            vp = np.pad(v, ((0, 0), (1, 1), (1, 1)), mode="constant")
            lap_v = (
                (vp[:, 1:-1, 2:] - 2.0 * vp[:, 1:-1, 1:-1] + vp[:, 1:-1, :-2])
                * inv_dx**2
                + (vp[:, 2:, 1:-1] - 2.0 * vp[:, 1:-1, 1:-1] + vp[:, :-2, 1:-1])
                * inv_dy**2
            )
        else:
            lap_u = 0.0
            lap_v = 0.0

        if include_advection:
            u_west = np.zeros_like(u)
            u_west[:, :, 1:] = u[:, :, :-1]
            u_east = np.zeros_like(u)
            u_east[:, :, :-1] = u[:, :, 1:]
            up_y = np.pad(u, ((0, 0), (1, 1), (0, 0)), mode="edge")
            u_south = up_y[:, :-2, :]
            u_north = up_y[:, 2:, :]
            dudx = np.where(
                u >= 0.0, (u - u_west) * inv_dx, (u_east - u) * inv_dx
            )
            dudy = np.where(
                v_at_u >= 0.0, (u - u_south) * inv_dy, (u_north - u) * inv_dy
            )
            adv_u = u * dudx + v_at_u * dudy

            vp_x = np.pad(v, ((0, 0), (0, 0), (1, 1)), mode="edge")
            v_west = vp_x[:, :, :-2]
            v_east = vp_x[:, :, 2:]
            v_south = np.zeros_like(v)
            v_south[:, 1:, :] = v[:, :-1, :]
            v_north = np.zeros_like(v)
            v_north[:, :-1, :] = v[:, 1:, :]
            dvdx = np.where(
                u_at_v >= 0.0, (v - v_west) * inv_dx, (v_east - v) * inv_dx
            )
            dvdy = np.where(
                v >= 0.0, (v - v_south) * inv_dy, (v_north - v) * inv_dy
            )
            adv_v = u_at_v * dvdx + v * dvdy
        else:
            adv_u = 0.0
            adv_v = 0.0

        if kz > 0.0:
            lap_zu = np.zeros_like(u)
            lap_zu[1:-1, :, :] = u[2:, :, :] - 2.0 * u[1:-1, :, :] + u[:-2, :, :]
            lap_zu[0, :, :] = u[1, :, :] - u[0, :, :]
            lap_zu[-1, :, :] = u[-2, :, :] - u[-1, :, :]
            vert_u = (
                kz
                * (nz * nz)
                / np.maximum(h_face_u, 0.5) ** 2
            )[None, :, :] * lap_zu

            lap_zv = np.zeros_like(v)
            lap_zv[1:-1, :, :] = v[2:, :, :] - 2.0 * v[1:-1, :, :] + v[:-2, :, :]
            lap_zv[0, :, :] = v[1, :, :] - v[0, :, :]
            lap_zv[-1, :, :] = v[-2, :, :] - v[-1, :, :]
            vert_v = (
                kz
                * (nz * nz)
                / np.maximum(h_face_v, 0.5) ** 2
            )[None, :, :] * lap_zv
        else:
            vert_u = 0.0
            vert_v = 0.0

        speed_u_bottom = np.hypot(u[-1], v_at_u[-1])
        speed_v_bottom = np.hypot(v[-1], u_at_v[-1])
        u_star = u + dt * (
            -g * deta_dx[None, :, :]
            - adv_u
            + viscosity * lap_u
            + vert_u
        )
        v_star = v + dt * (
            -g * deta_dy[None, :, :]
            - adv_v
            + viscosity * lap_v
            + vert_v
        )
        u_new = u_star.copy()
        v_new = v_star.copy()
        # Bottom-layer quadratic friction (semi-implicit).
        u_new[-1] = u_star[-1] / (
            1.0 + dt * drag * drag_factor_u * speed_u_bottom / dz_u
        )
        v_new[-1] = v_star[-1] / (
            1.0 + dt * drag * drag_factor_v * speed_v_bottom / dz_v
        )
        u_new *= u_active[None, :, :]
        v_new *= v_active[None, :, :]
        if interior_alpha > 0.0:
            u_new += interior_alpha * (
                uf_b[None, :, :] * u_active[None, :, :] - u_new
            )
            v_new += interior_alpha * (
                vf_b[None, :, :] * v_active[None, :, :] - v_new
            )
        # Nudge boundary-adjacent faces toward the parent instead of hard
        # clamping them. Hard clamping can pump water into rock-enclosed
        # dead-end cells until the free surface grows without bound.
        u_new[:, forced_u] += boundary_alpha * (
            uf_b[forced_u][None, :] - u_new[:, forced_u]
        )
        v_new[:, forced_v] += boundary_alpha * (
            vf_b[forced_v][None, :] - v_new[:, forced_v]
        )

        flux_u = np.mean(u_new, axis=0) * h_face_u * u_active
        flux_v = np.mean(v_new, axis=0) * h_face_v * v_active
        divergence = (flux_u[:, 1:] - flux_u[:, :-1]) * inv_dx + (
            flux_v[1:, :] - flux_v[:-1, :]
        ) * inv_dy
        eta_new = eta - dt * divergence
        eta_new[forced] = eta_b[forced]
        eta_new[~wet] = 0.0
        eta, u, v = eta_new, u_new, v_new

    if not (
        np.all(np.isfinite(eta))
        and np.all(np.isfinite(u))
        and np.all(np.isfinite(v))
    ):
        raise ValueError("Local 3D detail solver became unstable for this area/time")

    # Cell-centred reconstruction using only active faces.
    u_left_active = u_active[:, :-1]
    u_right_active = u_active[:, 1:]
    u_weight = u_left_active.astype(np.float64) + u_right_active.astype(np.float64)
    u_sum = np.where(u_left_active[None, :, :], u[:, :, :-1], 0.0) + np.where(
        u_right_active[None, :, :], u[:, :, 1:], 0.0
    )
    u_cell = np.where(
        wet[None, :, :] & (u_weight[None, :, :] > 0.0),
        u_sum / np.maximum(u_weight[None, :, :], 1.0),
        0.0,
    )
    v_south_active = v_active[:-1, :]
    v_north_active = v_active[1:, :]
    v_weight = v_south_active.astype(np.float64) + v_north_active.astype(np.float64)
    v_sum = np.where(v_south_active[None, :, :], v[:, :-1, :], 0.0) + np.where(
        v_north_active[None, :, :], v[:, 1:, :], 0.0
    )
    v_cell = np.where(
        wet[None, :, :] & (v_weight[None, :, :] > 0.0),
        v_sum / np.maximum(v_weight[None, :, :], 1.0),
        0.0,
    )
    speed = np.where(wet[None, :, :], np.hypot(u_cell, v_cell), 0.0)
    wet_speed = speed[:, wet]
    diagnostics = {
        "model": "3D sigma-layer barotropic shallow water",
        "n_sigma": nz,
        "sigma_centers": [round((index + 0.5) / nz, 4) for index in range(nz)],
        "n_steps": int(n_steps),
        "dt_seconds": round(dt, 6),
        "warmup_seconds": round(warmup, 1),
        "cfl_gravity_wave": round(cfl, 3),
        "vertical_viscosity_m2_s": kz,
        "parent_relax_tau_seconds": relax_tau,
        "boundary_velocity_relax_seconds": velocity_relax,
        "balance_parent": balance_parent,
        "grid_cells": int(ny * nx),
        "wet_cells": int(wet.sum()),
        "open_boundary_cells": int(forced.sum()),
        "open_boundary_faces": int(forced_u.sum() + forced_v.sum()),
        "max_speed_m_s": round(float(wet_speed.max()), 5) if wet_speed.size else 0.0,
        "mean_speed_m_s": round(float(wet_speed.mean()), 5) if wet_speed.size else 0.0,
        "max_abs_eta_m": round(float(np.abs(eta[wet]).max()), 5) if wet.any() else 0.0,
    }
    return LocalTide3DResult(
        eta=eta,
        u=u_cell,
        v=v_cell,
        speed=speed,
        wet=wet,
        depth=depth,
        diagnostics=diagnostics,
    )
