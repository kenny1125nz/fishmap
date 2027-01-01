"""Depth-averaged (barotropic) shallow-water tide model on the site grid.

Numerics
--------
* Arakawa C-grid: eta at cell centres, u at west/east faces, v at south/north faces.
* Forward-backward time stepping (momentum then continuity) for gravity waves.
* First-order upwind momentum advection (optional), quadratic bottom friction
  (semi-implicit), and small horizontal eddy viscosity.
* Wet/dry coastline is fixed from the water mask; depth is floored at
  ``min_depth_m`` to avoid zero-depth cells.
* Open boundary: wet cells on the domain edge have sea surface elevation forced
  to the supplied tide anomaly. A nudging sponge of ``sponge_cells`` cells
  absorbs outgoing waves near the open boundary.
* No wind, waves, Coriolis, stratification, or vertical shear (barotropic first pass).

The returned u/v are cell-centred depth-averaged velocities in m/s (east/north).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

import numpy as np
from scipy.ndimage import distance_transform_edt


@dataclass(frozen=True)
class TideModelParameters:
    dx: float
    dy: float
    dt_seconds: float = 4.0
    gravity: float = 9.81
    drag_coefficient: float = 0.0025
    horizontal_viscosity: float = 10.0
    min_depth_m: float = 1.0
    sponge_cells: int = 8
    sponge_tau_seconds: float = 1800.0
    include_advection: bool = True


@dataclass
class TideSimulation:
    times: list[datetime]
    eta: np.ndarray  # (nt, ny, nx) surface elevation anomaly, m
    u: np.ndarray  # (nt, ny, nx) eastward depth-averaged velocity, m/s
    v: np.ndarray  # (nt, ny, nx) northward depth-averaged velocity, m/s
    speed: np.ndarray  # (nt, ny, nx) m/s
    diagnostics: dict


def simulate_tide(
    wet: np.ndarray,
    depth: np.ndarray,
    params: TideModelParameters,
    tide_anomaly: Callable[[datetime], float],
    start: datetime,
    end: datetime,
    output_times: list[datetime],
    progress: Callable[[str], None] | None = None,
) -> TideSimulation:
    wet = np.asarray(wet, dtype=bool)
    depth = np.asarray(depth, dtype=np.float64)
    if wet.shape != depth.shape or wet.ndim != 2:
        raise ValueError("wet and depth must be matching 2D arrays")
    ny, nx = wet.shape
    dt = float(params.dt_seconds)
    dx, dy = float(params.dx), float(params.dy)
    if dt <= 0:
        raise ValueError("dt_seconds must be positive")

    h = np.where(wet, np.maximum(depth, params.min_depth_m), 0.0)
    h_max = float(h.max())
    cfl = math.sqrt(params.gravity * (h_max + 1.0)) * dt * math.sqrt(
        1.0 / dx**2 + 1.0 / dy**2
    )
    if cfl >= 0.95:
        raise ValueError(
            f"CFL {cfl:.2f} too high; reduce dt_seconds or increase grid spacing"
        )

    total_seconds = (end - start).total_seconds()
    if total_seconds <= 0:
        raise ValueError("end must be after start")
    n_steps = int(round(total_seconds / dt))
    if abs(n_steps * dt - total_seconds) > 1e-6:
        raise ValueError("Simulation duration must be a multiple of dt_seconds")

    output_times = list(output_times)
    snapshot_by_step: dict[int, int] = {}
    for index, time in enumerate(output_times):
        offset = (time - start).total_seconds()
        step_index = int(round(offset / dt))
        if step_index < 0 or step_index > n_steps:
            raise ValueError(f"Output time {time.isoformat()} is outside the simulation")
        if abs(step_index * dt - offset) > 1e-3:
            raise ValueError(f"Output time {time.isoformat()} is not on a dt step")
        snapshot_by_step[step_index] = index

    # Boundary cells (wet cells touching any domain edge) are tide-forced.
    jj, ii = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
    forced = wet & ((jj == 0) | (jj == ny - 1) | (ii == 0) | (ii == nx - 1))
    if not forced.any():
        raise ValueError("No open-boundary wet cells found")
    distance = distance_transform_edt(~forced)
    sponge_weight = np.where(
        wet & ~forced & (distance <= params.sponge_cells),
        1.0 - distance / (params.sponge_cells + 1.0),
        0.0,
    )

    # Face masks. Domain-edge faces are inactive because boundary cells are clamped.
    u_active = np.zeros((ny, nx + 1), dtype=bool)
    u_active[:, 1:nx] = wet[:, :-1] & wet[:, 1:]
    v_active = np.zeros((ny + 1, nx), dtype=bool)
    v_active[1:ny, :] = wet[:-1, :] & wet[1:, :]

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

    tide_values = np.array(
        [tide_anomaly(start + timedelta(seconds=index * dt)) for index in range(n_steps + 1)],
        dtype=np.float64,
    )

    u = np.zeros((ny, nx + 1), dtype=np.float64)
    v = np.zeros((ny + 1, nx), dtype=np.float64)
    eta = np.zeros((ny, nx), dtype=np.float64)
    eta[wet] = tide_values[0]
    eta[~wet] = 0.0

    n_out = len(output_times)
    snap_eta = np.zeros((n_out, ny, nx), dtype=np.float32)
    snap_u = np.zeros((n_out, ny, nx), dtype=np.float32)
    snap_v = np.zeros((n_out, ny, nx), dtype=np.float32)
    snap_speed = np.zeros((n_out, ny, nx), dtype=np.float32)

    g = float(params.gravity)
    inv_dx, inv_dy = 1.0 / dx, 1.0 / dy
    cell_area = dx * dy
    wet_area = float(wet.sum()) * cell_area
    max_speed_seen = 0.0
    max_eta_seen = 0.0
    speed_sum = 0.0
    snapshots_taken = 0

    def maybe_snapshot(step_index: int, eta: np.ndarray, u: np.ndarray, v: np.ndarray) -> None:
        nonlocal speed_sum, snapshots_taken
        if step_index not in snapshot_by_step:
            return
        slot = snapshot_by_step[step_index]
        u_c = 0.5 * (u[:, :-1] + u[:, 1:])
        v_c = 0.5 * (v[:-1, :] + v[1:, :])
        speed = np.hypot(u_c, v_c)
        snap_eta[slot] = eta
        snap_u[slot] = np.where(wet, u_c, 0.0)
        snap_v[slot] = np.where(wet, v_c, 0.0)
        snap_speed[slot] = np.where(wet, speed, 0.0)
        speed_sum += float(speed[wet].sum())
        snapshots_taken += 1

    maybe_snapshot(0, eta, u, v)

    report_every = max(1, int(round(6 * 3600 / dt)))
    for step_index in range(1, n_steps + 1):
        # ------------- momentum (u, v) on faces using eta^n -------------
        eta_left = np.zeros((ny, nx + 1))
        eta_left[:, 1:] = eta
        eta_right = np.zeros((ny, nx + 1))
        eta_right[:, :-1] = eta
        deta_dx = (eta_right - eta_left) * inv_dx
        H_u = np.maximum(h_u + 0.5 * (eta_left + eta_right), 0.05)

        eta_south = np.zeros((ny + 1, nx))
        eta_south[1:, :] = eta
        eta_north = np.zeros((ny + 1, nx))
        eta_north[:-1, :] = eta
        deta_dy = (eta_north - eta_south) * inv_dy
        H_v = np.maximum(h_v + 0.5 * (eta_south + eta_north), 0.05)

        u_cell = 0.5 * (u[:, :-1] + u[:, 1:])
        v_cell = 0.5 * (v[:-1, :] + v[1:, :])
        v_at_u = np.zeros_like(u)
        v_at_u[:, 1:nx] = 0.5 * (v_cell[:, :-1] + v_cell[:, 1:])
        u_at_v = np.zeros_like(v)
        u_at_v[1:ny, :] = 0.5 * (u_cell[:-1, :] + u_cell[1:, :])

        up = np.pad(u, ((1, 1), (1, 1)), mode="constant")
        lap_u = (
            (up[1:-1, 2:] - 2.0 * up[1:-1, 1:-1] + up[1:-1, :-2]) * inv_dx**2
            + (up[2:, 1:-1] - 2.0 * up[1:-1, 1:-1] + up[:-2, 1:-1]) * inv_dy**2
        )
        vp = np.pad(v, ((1, 1), (1, 1)), mode="constant")
        lap_v = (
            (vp[1:-1, 2:] - 2.0 * vp[1:-1, 1:-1] + vp[1:-1, :-2]) * inv_dx**2
            + (vp[2:, 1:-1] - 2.0 * vp[1:-1, 1:-1] + vp[:-2, 1:-1]) * inv_dy**2
        )

        if params.include_advection:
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

        speed_u = np.sqrt(u * u + v_at_u * v_at_u)
        speed_v = np.sqrt(v * v + u_at_v * u_at_v)
        u_star = u + dt * (
            -g * deta_dx - adv_u + params.horizontal_viscosity * lap_u
        )
        v_star = v + dt * (
            -g * deta_dy - adv_v + params.horizontal_viscosity * lap_v
        )
        u_new = u_star / (
            1.0 + dt * params.drag_coefficient * speed_u / H_u
        )
        v_new = v_star / (
            1.0 + dt * params.drag_coefficient * speed_v / H_v
        )
        u_new *= u_active
        v_new *= v_active

        # ------------- continuity (eta) using new face velocities ----------
        flux_u = u_new * H_u * u_active
        flux_v = v_new * H_v * v_active
        divergence = (flux_u[:, 1:] - flux_u[:, :-1]) * inv_dx + (
            flux_v[1:, :] - flux_v[:-1, :]
        ) * inv_dy
        eta_new = eta - dt * divergence

        tide_now = tide_values[step_index]
        if np.any(sponge_weight > 0):
            eta_new += (
                dt * sponge_weight * (tide_now - eta_new) / params.sponge_tau_seconds
            )
            cell_damp = (
                1.0 - dt * 0.5 * sponge_weight / params.sponge_tau_seconds
            )
            damp_u = np.zeros_like(u_new)
            damp_u[:, 1:nx] = 0.5 * (cell_damp[:, :-1] + cell_damp[:, 1:])
            damp_v = np.zeros_like(v_new)
            damp_v[1:ny, :] = 0.5 * (cell_damp[:-1, :] + cell_damp[1:, :])
            u_new *= damp_u
            v_new *= damp_v
        eta_new[forced] = tide_now
        eta_new[~wet] = 0.0
        eta, u, v = eta_new, u_new, v_new

        maybe_snapshot(step_index, eta, u, v)

        if progress is not None and (step_index % report_every == 0 or step_index == n_steps):
            speed_now = np.hypot(
                0.5 * (u[:, :-1] + u[:, 1:]), 0.5 * (v[:-1, :] + v[1:, :])
            )
            max_speed = float(speed_now[wet].max())
            max_eta = float(np.abs(eta[wet]).max())
            max_speed_seen = max(max_speed_seen, max_speed)
            max_eta_seen = max(max_eta_seen, max_eta)
            hours = step_index * dt / 3600.0
            progress(
                f"t+{hours:5.1f}h  max speed {max_speed:.3f} m/s  "
                f"max |eta| {max_eta:.3f} m  dt-step {step_index}/{n_steps}"
            )
        elif step_index % report_every == 0:
            speed_now = np.hypot(
                0.5 * (u[:, :-1] + u[:, 1:]), 0.5 * (v[:-1, :] + v[1:, :])
            )
            max_speed_seen = max(max_speed_seen, float(speed_now[wet].max()))
            max_eta_seen = max(max_eta_seen, float(np.abs(eta[wet]).max()))

    if not np.all(np.isfinite(eta)) or not np.all(np.isfinite(u)) or not np.all(np.isfinite(v)):
        raise RuntimeError("Non-finite values in tide simulation output")

    # Ensure at least the requested outputs were stored; snapshot at step 0 is rare.
    if snapshots_taken == 0:
        raise RuntimeError("No output snapshots were captured")

    mean_speed = (
        speed_sum / (snapshots_taken * float(wet.sum())) if snapshots_taken else 0.0
    )
    diagnostics = {
        "n_steps": n_steps,
        "dt_seconds": dt,
        "cfl_gravity_wave": round(cfl, 3),
        "grid_cells": int(ny * nx),
        "wet_cells": int(wet.sum()),
        "open_boundary_cells": int(forced.sum()),
        "sponge_cells": int((sponge_weight > 0).sum()),
        "max_speed_m_s": round(max_speed_seen, 4),
        "max_abs_eta_m": round(max_eta_seen, 4),
        "mean_speed_at_outputs_m_s": round(float(mean_speed), 4),
        "wet_area_km2": round(wet_area / 1e6, 2),
    }
    return TideSimulation(
        times=output_times,
        eta=snap_eta,
        u=snap_u,
        v=snap_v,
        speed=snap_speed,
        diagnostics=diagnostics,
    )
