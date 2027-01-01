"""Deterministic physical features derived from hydro output."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fishmap.contracts import GridSpec
from fishmap.hydro.synthetic import HydroState


@dataclass(frozen=True)
class FeatureState:
    """Feature bundle consumed by the fish model.

    Shapes are ``(n_sigma, ny, nx)``.
    """

    speed: np.ndarray
    vorticity: np.ndarray


def derive_features(hydro: HydroState, grid: GridSpec) -> FeatureState:
    speed = np.hypot(hydro.u, hydro.v)
    dudy, dudx = np.gradient(hydro.u, grid.dy, grid.dx, axis=(1, 2))
    _dvdy, dvdx = np.gradient(hydro.v, grid.dy, grid.dx, axis=(1, 2))
    vorticity = dvdx - dudy
    return FeatureState(speed=speed, vorticity=vorticity)
