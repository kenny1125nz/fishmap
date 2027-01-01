"""Synthetic current fields for the Step 0 demo.

This is not a hydrodynamic solver. It produces a smooth, deterministic vector
field with a little depth shear and time variation so the data contracts, API,
and viewer can be exercised before real inputs are wired in.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fishmap.contracts import GridSpec


@dataclass(frozen=True)
class HydroState:
    """Current state on the site grid.

    Shapes:
    - ``u``, ``v``: ``(n_sigma, ny, nx)`` in m/s
    - ``zeta``: ``(ny, nx)`` free-surface elevation, synthetic metres
    """

    u: np.ndarray
    v: np.ndarray
    zeta: np.ndarray


def synthetic_hydro(grid: GridSpec, time_index: int, n_times: int) -> HydroState:
    x = np.linspace(0.0, 1.0, grid.nx, dtype=np.float64)
    y = np.linspace(0.0, 1.0, grid.ny, dtype=np.float64)
    xx, yy = np.meshgrid(x, y)
    phase = 2.0 * np.pi * time_index / max(n_times, 1)

    # Broad tidal flow with a gentle cross-channel pattern.
    u_surface = 0.34 * (0.85 + 0.15 * np.cos(phase)) * (0.85 + 0.15 * np.sin(2.0 * np.pi * yy))
    u_surface += 0.05 * np.sin(2.0 * np.pi * yy + phase)
    v_surface = 0.08 * np.sin(2.0 * np.pi * xx + phase) + 0.05 * np.cos(2.0 * np.pi * yy - phase)

    # An oval "structure" signature: slower flow in its lee, a deflected side stream.
    wake = np.exp(-(((xx - 0.63) / 0.10) ** 2 + ((yy - 0.48) / 0.17) ** 2))
    u_surface -= 0.11 * wake
    v_surface += 0.09 * np.exp(-(((xx - 0.57) / 0.06) ** 2 + ((yy - 0.52) / 0.24) ** 2))

    # Bottom layers feel more friction than the surface.
    sigma = np.asarray(grid.sigma_centers, dtype=np.float64)[:, None, None]
    shear = 1.08 - 0.36 * sigma
    u = shear * u_surface[None, :, :]
    v = shear * v_surface[None, :, :]

    zeta = 0.45 * np.cos(phase) + 0.03 * (yy - 0.5)
    return HydroState(u=u, v=v, zeta=zeta)
