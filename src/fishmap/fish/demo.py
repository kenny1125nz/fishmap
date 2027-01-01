"""Uncalibrated demo presence model for the Step 0 synthetic slice.

The formulas here are deliberately simple placeholders. They show the contract
shape (probability + confidence + no-data mask) and are not an ecological claim.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fishmap.contracts import GridSpec
from fishmap.features.derive import FeatureState

# Relative vorticity magnitude used to normalise the demo field.
_VORTICITY_SCALE = 1.0e-4

# Demo-only response curves. Real species parameters will come from configs,
# literature priors, and backtesting.
SPECIES_PARAMS: dict[str, dict[str, float]] = {
    "kahawai": {
        "speed_center": 0.42,
        "speed_width": 0.24,
        "vort_weight": 0.16,
        "base": 0.08,
    },
    "snapper": {
        "speed_center": 0.20,
        "speed_width": 0.16,
        "vort_weight": 0.22,
        "base": 0.10,
    },
}


@dataclass(frozen=True)
class PresenceEstimate:
    """Presence output on the site grid.

    Shapes are ``(n_sigma, ny, nx)``. ``probability`` contains NaN where the
    cell is outside demo data coverage; ``confidence`` is zero there.
    """

    probability: np.ndarray
    confidence: np.ndarray
    valid_mask: np.ndarray


def demo_presence(grid: GridSpec, species_id: str, features: FeatureState) -> PresenceEstimate:
    params = SPECIES_PARAMS.get(species_id)
    if params is None:
        raise KeyError(f"No demo species parameters for {species_id!r}")

    speed_pref = np.exp(-(((features.speed - params["speed_center"]) / params["speed_width"]) ** 2))
    vort_norm = np.clip(features.vorticity / _VORTICITY_SCALE, -1.0, 1.0)
    raw = (
        params["base"]
        + 0.64 * speed_pref
        + params["vort_weight"] * (0.5 + 0.5 * vort_norm)
    )
    probability = np.clip(raw, 0.0, 0.99)

    valid_2d, confidence_2d = _demo_coverage(grid)
    valid = np.broadcast_to(valid_2d, probability.shape).copy()
    confidence = np.broadcast_to(confidence_2d, probability.shape).copy()
    probability = np.where(valid, probability, np.nan)
    return PresenceEstimate(probability=probability, confidence=confidence, valid_mask=valid)


def _demo_coverage(grid: GridSpec) -> tuple[np.ndarray, np.ndarray]:
    """Make an intentional data gap so the no-data path is always exercised."""
    x = np.linspace(0.0, 1.0, grid.nx, dtype=np.float64)
    y = np.linspace(0.0, 1.0, grid.ny, dtype=np.float64)
    xx, yy = np.meshgrid(x, y)
    r2 = ((xx - 0.80) / 0.13) ** 2 + ((yy - 0.70) / 0.11) ** 2
    valid = r2 > 1.0
    confidence = np.where(
        valid,
        np.clip(0.55 + 0.45 * np.clip(r2 - 1.0, 0.0, 1.0), 0.0, 1.0),
        0.0,
    )
    return valid, confidence
