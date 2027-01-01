"""Load optional static masks aligned to a site grid."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from fishmap.config import REPO_ROOT
from fishmap.contracts import GridSpec


def load_water_mask(relative_path: str | None, grid: GridSpec) -> np.ndarray | None:
    """Return a boolean ``(ny, nx)`` water mask, or ``None`` when unavailable.

    The array layout matches the site grid: ``j = 0`` is the southernmost row
    and ``i = 0`` is the westernmost column.
    """
    if not relative_path:
        return None
    path = Path(relative_path)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.exists():
        return None

    with np.load(path) as data:
        water = data["water"].astype(bool)
        stored_nx = int(data["nx"]) if "nx" in data else grid.nx
        stored_ny = int(data["ny"]) if "ny" in data else grid.ny

    if (stored_nx, stored_ny) != (grid.nx, grid.ny):
        raise ValueError(
            f"Water mask grid {(stored_nx, stored_ny)} does not match site grid "
            f"{(grid.nx, grid.ny)}"
        )
    if water.shape != (grid.ny, grid.nx):
        raise ValueError(
            f"Water mask shape {water.shape} does not match expected {(grid.ny, grid.nx)}"
        )
    return water
