"""Adapter between the map viewport and fixed-domain physical models.

The legacy on-demand 2D nests are viewport-centred and therefore not
scale-consistent.  Accuracy-first rendering uses fixed physical domains whose
fields are precomputed once on a fixed grid (for example the Wellington
Harbour barotropic shallow-water tide run).  Zooming/panning inside such a
domain only changes how the same fixed field is displayed; it never re-solves
the physics for the new viewport.

Views outside every fixed domain fall back to the legacy dynamic nests until
more fixed domains are added to the registry.
"""

from __future__ import annotations

import math
from typing import Any

from fishmap.pipeline.demo import DemoRun, get_available_runs
from fishmap.query.service import QueryService


class FixedDomainAdapter:
    """Select a fixed physical model domain covering the current viewport."""

    def __init__(self) -> None:
        self._runs: list[DemoRun] | None = None
        self._query = QueryService()

    def _fixed_runs(self) -> list[DemoRun]:
        if self._runs is None:
            runs: list[DemoRun] = []
            for run in get_available_runs():
                if getattr(run, "dynamic", False):
                    continue
                if run.run_id == "nz-macro-001":
                    continue
                if run.depth is None or run.water_mask is None:
                    continue
                runs.append(run)
            runs.sort(key=lambda item: item.site.dx)
            self._runs = runs
        return self._runs

    @staticmethod
    def _view_bounds(
        lat: float,
        lon: float,
        zoom: float,
        viewport_width: float,
        viewport_height: float,
    ) -> dict[str, float]:
        lat_clamped = max(-85.05, min(85.05, float(lat)))
        m_per_px = (
            40075016.686
            * math.cos(math.radians(lat_clamped))
            / (256.0 * (2.0 ** float(zoom)))
        )
        half_h = 0.5 * float(viewport_height) * m_per_px
        half_w = 0.5 * float(viewport_width) * m_per_px
        dlat = half_h / 111320.0
        dlon = half_w / max(111320.0 * math.cos(math.radians(lat_clamped)), 1.0)
        return {
            "north": float(lat) + dlat,
            "south": float(lat) - dlat,
            "west": float(lon) - dlon,
            "east": float(lon) + dlon,
        }

    def resolve(self, *, lat: float, lon: float, zoom: float, viewport_width: float | None, viewport_height: float | None) -> dict[str, Any] | None:
        if viewport_width is None or viewport_height is None:
            # Legacy callers without viewport dimensions still get fixed-domain
            # coverage for the centre point with a small default view.
            vw, vh = 800.0, 600.0
        else:
            vw, vh = float(viewport_width), float(viewport_height)
        min_zoom = 12.0
        if float(zoom) < min_zoom:
            return None
        # Keep one fixed physical field active while the view centre remains
        # inside the domain.  Outside the domain footprint the overlay simply
        # has no data; falling back to a viewport-dependent nest mid-harbour
        # would reintroduce scale-dependent flow directions.
        for run in self._fixed_runs():
            bounds = run.site.wgs84_bounds
            if (
                bounds["south"] <= lat <= bounds["north"]
                and bounds["west"] <= lon <= bounds["east"]
            ):
                summary = self._query._summary(run).model_dump(mode="json")
                summary["adapter"] = {
                    "mode": "fixed_domain",
                    "domain_run_id": run.run_id,
                    "fixed_cell_size_m": run.site.dx,
                    "fixed_cells": [run.site.nx, run.site.ny],
                    "min_zoom": min_zoom,
                    "source": "fixed_domain_physics",
                    "resampled_for_view": False,
                    "note": (
                        "Fixed-domain physical model; zoom/pan samples the same "
                        "precomputed field and does not re-solve for the viewport."
                    ),
                }
                return summary
        return None
