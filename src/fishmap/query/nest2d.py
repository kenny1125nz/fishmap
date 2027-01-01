"""On-demand nested 2D shallow-water simulation for the current map view.

The hierarchy is one-way: the NZ surrounding-seas macro run (Level 0) forces
a dynamic regional/coastal/local 2D box; each finer box is forced by its parent
2D box. Grids are centred on the viewport, snapped to their cell-size lattice,
and cached per grid/time on disk under ``data/cache/nest2d``.

Only 2D depth-averaged flow is produced here. The 10 m 3D sigma-layer detail
solver remains an explicit user-selected box operation.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from scipy import ndimage

from fishmap.config import REPO_ROOT
from fishmap.contracts import (
    REQUIRES_SPECIES,
    VARIABLES,
    GridSpec,
    SpeciesSpec,
    variables_for_run,
)
from fishmap.contracts.grid import nztm2000_to_wgs84, wgs84_to_nztm2000
from fishmap.features import derive_features
from fishmap.fish.demo import demo_presence
from fishmap.hydro.local import LocalTideParameters, simulate_local_tide
from fishmap.hydro.synthetic import HydroState
from fishmap.pipeline.demo import DemoRun, get_available_runs, get_demo_run
from fishmap.query.service import InvalidQueryError, NotFoundError, QueryService

NEST2D_VERSION = 2
NEST_CELLS = 48
NEST_TIMEZONE = "Pacific/Auckland"

# Cell sizes are doubled (or 2.5x) as we step down the hierarchy. The viewer
# picks a level from zoom; panning recentres the same level on the new view.
NEST_LEVELS: tuple[dict[str, float], ...] = (
    {"level": 1, "dx": 10000.0, "zoom_min": 8.0, "zoom_max": 9.0},
    {"level": 2, "dx": 5000.0, "zoom_min": 9.0, "zoom_max": 10.0},
    {"level": 3, "dx": 2000.0, "zoom_min": 10.0, "zoom_max": 11.0},
    {"level": 4, "dx": 1000.0, "zoom_min": 11.0, "zoom_max": 12.0},
    {"level": 5, "dx": 500.0, "zoom_min": 12.0, "zoom_max": 13.0},
    {"level": 6, "dx": 250.0, "zoom_min": 13.0, "zoom_max": 14.0},
    {"level": 7, "dx": 100.0, "zoom_min": 14.0, "zoom_max": 99.0},
)
_PARENT_DX = {
    100.0: 250.0,
    250.0: 500.0,
    500.0: 1000.0,
    1000.0: 2000.0,
    2000.0: 5000.0,
    5000.0: 10000.0,
    10000.0: 50000.0,
}
_RUN_ID_RE = re.compile(
    r"^nest2d-v(?P<version>\d+)-l(?P<level>\d+)-dx(?P<dx>\d+)-"
    r"x(?P<x0>-?\d+)-y(?P<y0>-?\d+)-n(?P<nx>\d+)-m(?P<ny>\d+)$"
)
NEST_DISCLAIMER = (
    "On-demand nested 2D depth-averaged shallow-water simulation forced by the "
    "NZ surrounding-seas macro field and finer parent nests. Background macro "
    "data: Open-Meteo (CC BY 4.0). Fish presence is synthetic and uncalibrated. "
    "Not validated; not for navigation or fishing advice."
)


@dataclass
class NestFrame:
    grid: GridSpec
    eta: np.ndarray
    u: np.ndarray
    v: np.ndarray
    wet: np.ndarray
    depth: np.ndarray
    diagnostics: dict[str, Any]


class Nest2DService:
    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        memory_frames: int = 192,
    ):
        self._cache_dir = cache_dir or (REPO_ROOT / "data" / "cache" / "nest2d")
        self._memory_frames = int(memory_frames)
        self._memory: OrderedDict[str, NestFrame] = OrderedDict()
        self._lock = threading.RLock()
        self._times: list[datetime] | None = None
        self._macro_cache: dict[str, Any] | None = None
        self._sources: list[tuple[GridSpec, np.ndarray | None, np.ndarray | None]] | None = None
        self._species: list[SpeciesSpec] | None = None

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _level_by_dx(dx: float) -> dict[str, float]:
        for level in NEST_LEVELS:
            if abs(level["dx"] - dx) < 1e-6:
                return level
        return NEST_LEVELS[-1]

    @staticmethod
    def _level_for_zoom(zoom: float) -> dict[str, float]:
        for level in NEST_LEVELS:
            if level["zoom_min"] <= zoom < level["zoom_max"]:
                return level
        # Very low zoom is served by the static macro run.
        return NEST_LEVELS[0]

    def _macro_run(self) -> DemoRun:
        if self._macro_cache is not None:
            return self._macro_cache["run"]
        for run in get_available_runs():
            if run.site.site_id == "nz-macro":
                self._macro_cache = {"run": run}
                return run
        raise NotFoundError("NZ macro run is not available")

    def _runs(self) -> list[DemoRun]:
        return list(get_available_runs())

    def _species_list(self) -> list[SpeciesSpec]:
        if self._species is None:
            self._species = list(get_demo_run().species)
        return self._species

    def _times_list(self) -> list[datetime]:
        if self._times is None:
            macro = self._macro_run()
            first = macro.times[0]
            tz = ZoneInfo(NEST_TIMEZONE)
            local_date = first.date()
            start = datetime(
                local_date.year,
                local_date.month,
                local_date.day,
                tzinfo=tz,
            )
            self._times = [start + timedelta(hours=index) for index in range(169)]
        return self._times

    def _static_sources(self) -> list[tuple[GridSpec, np.ndarray | None, np.ndarray | None]]:
        if self._sources is not None:
            return self._sources
        sources: list[tuple[GridSpec, np.ndarray | None, np.ndarray | None]] = []
        for run in get_available_runs():
            if run.water_mask is None and run.depth is None:
                continue
            sources.append((run.site, run.water_mask, run.depth))
        sources.sort(key=lambda item: item[0].dx)
        self._sources = sources
        return sources

    @staticmethod
    def _grid_key(grid: GridSpec) -> str:
        return (
            f"dx{int(round(grid.dx))}-x{int(round(grid.x0))}-"
            f"y{int(round(grid.y0))}-n{grid.nx}-m{grid.ny}"
        )

    @staticmethod
    def _run_id_for_grid(grid: GridSpec, level: int) -> str:
        return (
            f"nest2d-v{NEST2D_VERSION}-l{level}-dx{int(round(grid.dx))}-"
            f"x{int(round(grid.x0))}-y{int(round(grid.y0))}-"
            f"n{grid.nx}-m{grid.ny}"
        )

    @staticmethod
    def _make_grid(
        *,
        level: int,
        dx: float,
        x0: float,
        y0: float,
        nx: int,
        ny: int,
    ) -> GridSpec:
        dx_label = f"{int(dx)} m" if dx >= 1 else f"{dx:.1f} m"
        return GridSpec(
            site_id=f"nest2d-l{level}",
            display_name=f"On-demand 2D nest · {dx_label} cells",
            vertical_datum="Chart Datum",
            x0=float(x0),
            y0=float(y0),
            dx=float(dx),
            dy=float(dx),
            nx=int(nx),
            ny=int(ny),
            n_sigma=8,
        )

    def _grid_for_view(self, lat: float, lon: float, zoom: float) -> tuple[GridSpec, dict[str, float]]:
        level = self._level_for_zoom(zoom)
        dx = float(level["dx"])
        cx, cy = wgs84_to_nztm2000(lat, lon)
        nx = NEST_CELLS
        ny = NEST_CELLS
        x0 = round((cx - 0.5 * nx * dx) / dx) * dx
        y0 = round((cy - 0.5 * ny * dx) / dx) * dx
        grid = self._make_grid(
            level=int(level["level"]),
            dx=dx,
            x0=x0,
            y0=y0,
            nx=nx,
            ny=ny,
        )
        return grid, level

    def _grid_from_run_id(self, run_id: str) -> tuple[GridSpec, int, dict[str, float]]:
        match = _RUN_ID_RE.match(run_id)
        if not match:
            raise NotFoundError(f"Unknown 2D nest run: {run_id}")
        if int(match.group("version")) != NEST2D_VERSION:
            raise NotFoundError(f"Unsupported 2D nest version: {run_id}")
        level = int(match.group("level"))
        dx = float(int(match.group("dx")))
        expected = self._level_by_dx(dx)
        if int(expected["level"]) != level:
            # Allow any cell size that belongs to a known level mapping.
            if abs(dx - float(expected["dx"])) > 1e-6:
                raise NotFoundError(f"Unknown 2D nest level: {run_id}")
        grid = self._make_grid(
            level=level,
            dx=dx,
            x0=float(int(match.group("x0"))),
            y0=float(int(match.group("y0"))),
            nx=int(match.group("nx")),
            ny=int(match.group("ny")),
        )
        return grid, level, expected

    def _parent_grid(self, child: GridSpec) -> tuple[GridSpec | None, float | None]:
        """Return the parent grid to run for this child, or None for macro."""
        parent_dx = _PARENT_DX.get(float(child.dx))
        if parent_dx is None:
            raise InvalidQueryError(f"No parent level configured for dx={child.dx}")
        macro = self._macro_run().site
        if parent_dx >= macro.dx:
            return None, macro.dx
        span_x = child.nx * child.dx
        span_y = child.ny * child.dx
        margin = 2.0 * parent_dx
        extent = max(span_x, span_y) + 2.0 * margin
        n = max(8, int(math.ceil(extent / parent_dx)))
        # Keep parent solve grids modest even if a caller passes a large child.
        n = min(64, n)
        cx = child.x0 + 0.5 * span_x
        cy = child.y0 + 0.5 * span_y
        x0 = round((cx - 0.5 * n * parent_dx) / parent_dx) * parent_dx
        y0 = round((cy - 0.5 * n * parent_dx) / parent_dx) * parent_dx
        level = int(self._level_by_dx(parent_dx)["level"])
        parent_grid = self._make_grid(
            level=level,
            dx=parent_dx,
            x0=x0,
            y0=y0,
            nx=n,
            ny=n,
        )
        return parent_grid, parent_dx

    def _cache_path(self, grid: GridSpec, target_time: datetime) -> Path:
        stamp = target_time.astimezone(ZoneInfo(NEST_TIMEZONE)).strftime("%Y%m%dT%H%M")
        return (
            self._cache_dir
            / f"v{NEST2D_VERSION}"
            / f"dx{int(round(grid.dx))}"
            / (
                f"x{int(round(grid.x0))}-y{int(round(grid.y0))}-"
                f"n{grid.nx}x{grid.ny}"
            )
            / f"t{stamp}.npz"
        )

    @staticmethod
    def _frame_key(grid: GridSpec, target_time: datetime) -> str:
        stamp = target_time.astimezone(ZoneInfo(NEST_TIMEZONE)).strftime("%Y%m%dT%H%M")
        return f"v{NEST2D_VERSION}:{Nest2DService._grid_key(grid)}:{stamp}"

    # ------------------------------------------------------------- macro data
    def _macro_snapshot(self, target_time: datetime) -> NestFrame:
        macro = self._macro_run()
        tz = ZoneInfo(NEST_TIMEZONE)
        target_naive = target_time.astimezone(tz).replace(tzinfo=None)
        times = [
            value.replace(tzinfo=None) if value.tzinfo is not None else value
            for value in macro.times
        ]
        if target_naive <= times[0]:
            lo = hi = 0
            fraction = 0.0
        elif target_naive >= times[-1]:
            lo = hi = len(times) - 1
            fraction = 0.0
        else:
            hi = next(index for index, value in enumerate(times) if value >= target_naive)
            lo = max(0, hi - 1)
            span = (times[hi] - times[lo]).total_seconds()
            fraction = ((target_naive - times[lo]).total_seconds() / span) if span > 0 else 0.0

        def sample(lo_idx: int, hi_idx: int, frac: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            def arrays(index: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
                state = macro.hydro[index]
                eta = np.nan_to_num(np.asarray(state.zeta, dtype=np.float64), nan=0.0)
                u = np.nan_to_num(np.mean(state.u, axis=0), nan=0.0)
                v = np.nan_to_num(np.mean(state.v, axis=0), nan=0.0)
                return eta.astype(np.float64), u.astype(np.float64), v.astype(np.float64)

            if frac <= 0.0 or lo_idx == hi_idx:
                return arrays(lo_idx)
            eta0, u0, v0 = arrays(lo_idx)
            eta1, u1, v1 = arrays(hi_idx)
            return (
                (1.0 - frac) * eta0 + frac * eta1,
                (1.0 - frac) * u0 + frac * u1,
                (1.0 - frac) * v0 + frac * v1,
            )

        eta, u, v = sample(lo, hi, fraction)
        wet = (
            np.asarray(macro.water_mask, dtype=bool).copy()
            if macro.water_mask is not None
            else np.ones(eta.shape, dtype=bool)
        )
        if wet.any() and not wet.all():
            indices = ndimage.distance_transform_edt(
                ~wet, return_distances=False, return_indices=True
            )
            eta = eta[indices[0], indices[1]]
            u = u[indices[0], indices[1]]
            v = v[indices[0], indices[1]]
        depth = (
            np.nan_to_num(np.asarray(macro.depth, dtype=np.float64), nan=20.0)
            if macro.depth is not None
            else np.full(eta.shape, 50.0, dtype=np.float64)
        )
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return NestFrame(
            grid=macro.site,
            eta=eta,
            u=u,
            v=v,
            wet=wet,
            depth=depth,
            diagnostics={"source": "nz-macro-001", "time": target_time.isoformat()},
        )

    def _matching_static_parent(self, grid: GridSpec) -> DemoRun | None:
        """Use a fixed local 2D run as parent when it covers most of this grid."""
        cx0, cy0, cx1, cy1 = grid.bounds
        child_area = max(1.0, (cx1 - cx0) * (cy1 - cy0))
        center_x = 0.5 * (cx0 + cx1)
        center_y = 0.5 * (cy0 + cy1)
        candidates: list[tuple[float, DemoRun]] = []
        for run in get_available_runs():
            if run.site.site_id == "nz-macro":
                continue
            if run.water_mask is None:
                continue
            sx0, sy0, sx1, sy1 = run.site.bounds
            if not (sx0 <= center_x <= sx1 and sy0 <= center_y <= sy1):
                continue
            overlap_x = max(0.0, min(cx1, sx1) - max(cx0, sx0))
            overlap_y = max(0.0, min(cy1, sy1) - max(cy0, sy0))
            overlap = (overlap_x * overlap_y) / child_area
            if overlap >= 0.4:
                candidates.append((run.site.dx, run))
        if not candidates:
            return None
        # Prefer the fixed run that covers the child best; ties go to finer grids.
        def score(item: tuple[float, DemoRun]) -> tuple[float, float]:
            _dx, run = item
            sx0, sy0, sx1, sy1 = run.site.bounds
            overlap_x = max(0.0, min(cx1, sx1) - max(cx0, sx0))
            overlap_y = max(0.0, min(cy1, sy1) - max(cy0, sy0))
            overlap = (overlap_x * overlap_y) / child_area
            return (-overlap, run.site.dx)

        candidates.sort(key=score)
        return candidates[0][1]

    def _static_run_snapshot(self, run: DemoRun, target_time: datetime) -> NestFrame:
        tz = ZoneInfo(NEST_TIMEZONE)
        target = target_time.astimezone(tz)
        times = [
            value.astimezone(tz) if value.tzinfo is not None else value.replace(tzinfo=tz)
            for value in run.times
        ]
        if target <= times[0]:
            lo = hi = 0
            fraction = 0.0
        elif target >= times[-1]:
            lo = hi = len(times) - 1
            fraction = 0.0
        else:
            hi = next(index for index, value in enumerate(times) if value >= target)
            lo = max(0, hi - 1)
            span = (times[hi] - times[lo]).total_seconds()
            fraction = ((target - times[lo]).total_seconds() / span) if span > 0 else 0.0

        def arrays(index: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            state = run.hydro[index]
            eta = np.nan_to_num(np.asarray(state.zeta, dtype=np.float64), nan=0.0)
            u = np.nan_to_num(np.mean(state.u, axis=0), nan=0.0)
            v = np.nan_to_num(np.mean(state.v, axis=0), nan=0.0)
            return eta, u, v

        if fraction <= 0.0 or lo == hi:
            eta, u, v = arrays(lo)
        else:
            eta0, u0, v0 = arrays(lo)
            eta1, u1, v1 = arrays(hi)
            eta = (1.0 - fraction) * eta0 + fraction * eta1
            u = (1.0 - fraction) * u0 + fraction * u1
            v = (1.0 - fraction) * v0 + fraction * v1
        wet = (
            np.asarray(run.water_mask, dtype=bool).copy()
            if run.water_mask is not None
            else np.ones(eta.shape, dtype=bool)
        )
        if wet.any() and not wet.all():
            indices = ndimage.distance_transform_edt(
                ~wet, return_distances=False, return_indices=True
            )
            eta = eta[indices[0], indices[1]]
            u = u[indices[0], indices[1]]
            v = v[indices[0], indices[1]]
        depth = (
            np.nan_to_num(np.asarray(run.depth, dtype=np.float64), nan=20.0)
            if run.depth is not None
            else np.full(eta.shape, 20.0, dtype=np.float64)
        )
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return NestFrame(
            grid=run.site,
            eta=eta,
            u=u,
            v=v,
            wet=wet,
            depth=depth,
            diagnostics={
                "source": run.run_id,
                "model": run.scenario.source,
                "time": target_time.isoformat(),
            },
        )

    @staticmethod
    def sample_parent_to_grid(
        grid: GridSpec,
        parent_frame: NestFrame,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Bilinearly sample a parent snapshot onto child cell centres."""
        parent = parent_frame.grid
        x = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
        y = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dy
        xx, yy = np.meshgrid(x, y)
        fx = (xx - parent.x0) / parent.dx - 0.5
        fy = (yy - parent.y0) / parent.dy - 0.5
        coords = np.array([fy, fx])
        eta = ndimage.map_coordinates(
            parent_frame.eta, coords, order=1, mode="nearest"
        )
        u = ndimage.map_coordinates(
            parent_frame.u, coords, order=1, mode="nearest"
        )
        v = ndimage.map_coordinates(
            parent_frame.v, coords, order=1, mode="nearest"
        )
        return (
            np.asarray(eta, dtype=np.float64),
            np.asarray(u, dtype=np.float64),
            np.asarray(v, dtype=np.float64),
        )

    # ---------------------------------------------------------- geometry/solve
    def _geometry_from_parent(
        self,
        grid: GridSpec,
        parent_frame: NestFrame | None,
    ) -> tuple[np.ndarray, np.ndarray]:
        wet = np.zeros((grid.ny, grid.nx), dtype=bool)
        depth = np.full((grid.ny, grid.nx), np.nan, dtype=np.float64)
        sources = self._static_sources()
        parent_grid = parent_frame.grid if parent_frame is not None else None
        for j in range(grid.ny):
            y = grid.y0 + (j + 0.5) * grid.dy
            for i in range(grid.nx):
                x = grid.x0 + (i + 0.5) * grid.dx
                chosen = False
                for src_grid, src_wet, src_depth in sources:
                    bx0, by0, bx1, by1 = src_grid.bounds
                    if not (bx0 <= x < bx1 and by0 <= y < by1):
                        continue
                    si = int((x - src_grid.x0) / src_grid.dx)
                    sj = int((y - src_grid.y0) / src_grid.dy)
                    if not (0 <= si < src_grid.nx and 0 <= sj < src_grid.ny):
                        continue
                    cell_wet = bool(src_wet[sj, si]) if src_wet is not None else True
                    if cell_wet:
                        depth_value = (
                            float(src_depth[sj, si]) if src_depth is not None else float("nan")
                        )
                        if np.isfinite(depth_value) and depth_value > 0.0:
                            wet[j, i] = True
                            depth[j, i] = depth_value
                            chosen = True
                            break
                        # Wet cell but missing depth: keep looking for a source
                        # with depth, otherwise fall back to parent below.
                        wet[j, i] = True
                        continue
                    # Finest authoritative source says land.
                    wet[j, i] = False
                    depth[j, i] = 0.0
                    chosen = True
                    break
                if chosen:
                    continue
                if parent_frame is not None and parent_grid is not None:
                    if parent_grid.x0 <= x < parent_grid.x0 + parent_grid.nx * parent_grid.dx and parent_grid.y0 <= y < parent_grid.y0 + parent_grid.ny * parent_grid.dy:
                        pi = int((x - parent_grid.x0) / parent_grid.dx)
                        pj = int((y - parent_grid.y0) / parent_grid.dy)
                        pi = max(0, min(parent_grid.nx - 1, pi))
                        pj = max(0, min(parent_grid.ny - 1, pj))
                        if parent_frame.wet[pj, pi]:
                            wet[j, i] = True
                            p_depth = float(parent_frame.depth[pj, pi])
                            depth[j, i] = p_depth if np.isfinite(p_depth) and p_depth > 0 else 5.0
                        else:
                            wet[j, i] = False
                            depth[j, i] = 0.0
        wet = wet & np.isfinite(depth) & (depth > 0.0)
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return wet, depth

    @staticmethod
    def _zero_frame(
        grid: GridSpec,
        wet: np.ndarray,
        depth: np.ndarray,
        diagnostics: dict[str, Any],
    ) -> NestFrame:
        shape = (grid.ny, grid.nx)
        return NestFrame(
            grid=grid,
            eta=np.zeros(shape, dtype=np.float64),
            u=np.zeros(shape, dtype=np.float64),
            v=np.zeros(shape, dtype=np.float64),
            wet=wet,
            depth=depth,
            diagnostics=diagnostics,
        )

    def _load_cached_frame(self, grid: GridSpec, target_time: datetime) -> NestFrame | None:
        key = self._frame_key(grid, target_time)
        with self._lock:
            frame = self._memory.get(key)
            if frame is not None:
                self._memory.move_to_end(key)
                return frame
        path = self._cache_path(grid, target_time)
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as data:
                eta = data["eta"].astype(np.float64)
                u = data["u"].astype(np.float64)
                v = data["v"].astype(np.float64)
                wet = data["wet"].astype(bool)
                depth = data["depth"].astype(np.float64)
                meta_raw = data["meta"] if "meta" in data else None
            diagnostics = json.loads(str(meta_raw)) if meta_raw is not None else {}
            diagnostics["cached"] = True
            frame = NestFrame(
                grid=grid,
                eta=eta,
                u=u,
                v=v,
                wet=wet,
                depth=depth,
                diagnostics=diagnostics,
            )
        except Exception:
            return None
        with self._lock:
            self._memory[key] = frame
            self._memory.move_to_end(key)
            while len(self._memory) > self._memory_frames:
                self._memory.popitem(last=False)
        return frame

    def _store_frame(self, frame: NestFrame, target_time: datetime) -> None:
        key = self._frame_key(frame.grid, target_time)
        with self._lock:
            self._memory[key] = frame
            self._memory.move_to_end(key)
            while len(self._memory) > self._memory_frames:
                self._memory.popitem(last=False)
        path = self._cache_path(frame.grid, target_time)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(
            tmp,
            eta=frame.eta.astype(np.float32),
            u=frame.u.astype(np.float32),
            v=frame.v.astype(np.float32),
            wet=frame.wet.astype(bool),
            depth=frame.depth.astype(np.float32),
            meta=np.array(json.dumps(frame.diagnostics, separators=(",", ":"))),
        )
        tmp.replace(path)

    def _compute_frame(self, grid: GridSpec, target_time: datetime) -> NestFrame:
        cached = self._load_cached_frame(grid, target_time)
        if cached is not None:
            return cached
        with self._lock:
            parent_grid, _parent_dx = self._parent_grid(grid)
            static_parent = (
                self._matching_static_parent(grid)
                if parent_grid is not None
                else None
            )
            if parent_grid is None:
                parent_frame = self._macro_snapshot(target_time)
            elif static_parent is not None:
                parent_frame = self._static_run_snapshot(static_parent, target_time)
            else:
                parent_frame = self._compute_frame(parent_grid, target_time)
            wet, depth = self._geometry_from_parent(grid, parent_frame)
            started = time.perf_counter()
            if static_parent is not None:
                eta_s, u_s, v_s = self.sample_parent_to_grid(grid, parent_frame)
                u_s = np.where(wet, u_s, 0.0)
                v_s = np.where(wet, v_s, 0.0)
                eta_s = np.where(wet, eta_s, 0.0)
                frame = NestFrame(
                    grid=grid,
                    eta=eta_s,
                    u=u_s,
                    v=v_s,
                    wet=wet,
                    depth=depth,
                    diagnostics={
                        "model": "parent-aligned 2D downscale from fixed local run",
                        "parent_run_id": static_parent.run_id,
                        "parent_dx": int(parent_frame.grid.dx),
                        "target_time": target_time.isoformat(),
                        "wet_cells": int(wet.sum()),
                        "runtime_seconds": round(time.perf_counter() - started, 3),
                        "cached": False,
                    },
                )
                self._store_frame(frame, target_time)
                return frame
            if not wet.any() or not (
                wet[0, :].any()
                or wet[-1, :].any()
                or wet[:, 0].any()
                or wet[:, -1].any()
            ):
                diagnostics = {
                    "model": "nested 2D depth-averaged shallow-water (one-way)",
                    "grid_cells": int(grid.nx * grid.ny),
                    "wet_cells": int(wet.sum()),
                    "note": "no open-boundary water in this grid; zero field returned",
                    "runtime_seconds": round(time.perf_counter() - started, 3),
                }
                frame = self._zero_frame(grid, wet, depth, diagnostics)
                self._store_frame(frame, target_time)
                return frame

            max_dt = max(0.5, min(60.0, grid.dx / 50.0))
            params = LocalTideParameters(
                dx=grid.dx,
                dy=grid.dy,
                warmup_seconds=1800.0,
                drag_coefficient=0.0025,
                horizontal_viscosity=10.0 if grid.dx >= 500.0 else 2.0,
                min_depth_m=1.0,
                include_advection=True,
                max_dt_seconds=max_dt,
                cfl_target=0.7,
                relax_tau_seconds=600.0,
                relax_eta_tau_seconds=30.0,
            )
            parent_eta = parent_frame.eta[None, :, :]
            parent_u = parent_frame.u[None, :, :]
            parent_v = parent_frame.v[None, :, :]
            try:
                sim = simulate_local_tide(
                    wet=wet,
                    depth=depth,
                    params=params,
                    parent_eta=parent_eta,
                    parent_u=parent_u,
                    parent_v=parent_v,
                    parent_times=[target_time],
                    parent_grid=parent_frame.grid,
                    local_x0=grid.x0,
                    local_y0=grid.y0,
                    target_time_index=0,
                )
                frame = NestFrame(
                    grid=grid,
                    eta=sim.eta,
                    u=sim.u,
                    v=sim.v,
                    wet=sim.wet,
                    depth=sim.depth,
                    diagnostics={
                        **sim.diagnostics,
                        "model": "nested 2D depth-averaged shallow-water (one-way)",
                        "parent_dx": parent_frame.grid.dx,
                        "parent_model": parent_frame.diagnostics.get("model", "nz-macro-001"),
                        "target_time": target_time.isoformat(),
                        "runtime_seconds": round(time.perf_counter() - started, 3),
                        "cached": False,
                    },
                )
            except ValueError as exc:
                diagnostics = {
                    "model": "nested 2D depth-averaged shallow-water (one-way)",
                    "grid_cells": int(grid.nx * grid.ny),
                    "wet_cells": int(wet.sum()),
                    "note": f"solver fallback to zero field: {exc}",
                    "runtime_seconds": round(time.perf_counter() - started, 3),
                    "cached": False,
                }
                frame = self._zero_frame(grid, wet, depth, diagnostics)
            self._store_frame(frame, target_time)
            return frame

    # ------------------------------------------------------------- run summary
    def _summary(
        self,
        grid: GridSpec,
        level: int,
        level_meta: dict[str, float],
    ) -> dict[str, Any]:
        times = self._times_list()
        species = self._species_list()
        return {
            "run_id": self._run_id_for_grid(grid, level),
            "site": grid.model_dump(mode="json"),
            "scenario": {
                "mode": "forecast",
                "run_time": times[0].isoformat(),
                "source": (
                    f"On-demand nested 2D shallow-water simulation · "
                    f"level {level} · {int(round(grid.dx))} m cells"
                ),
            },
            "times": [value.isoformat() for value in times],
            "species": [item.model_dump(mode="json") for item in species],
            "variables": [
                item.model_dump(mode="json") for item in variables_for_run(True)
            ],
            "disclaimer": NEST_DISCLAIMER,
            "tide_heights_m": [],
            "dynamic": True,
            "nest": {
                "version": NEST2D_VERSION,
                "level": level,
                "cell_size_m": grid.dx,
                "zoom_min": float(level_meta["zoom_min"]),
                "zoom_max": float(level_meta["zoom_max"]),
                "cells": NEST_CELLS,
                "parent_cell_size_m": _PARENT_DX.get(grid.dx),
                "model": "one-way nested 2D depth-averaged shallow-water",
            },
        }

    def resolve(self, *, lat: float, lon: float, zoom: float) -> dict[str, Any]:
        if zoom < 8.0:
            raise InvalidQueryError(
                "Dynamic 2D nests are used at zoom 8 and closer; use the NZ macro run below zoom 8"
            )
        grid, level_meta = self._grid_for_view(lat, lon, zoom)
        # Ensure the view is inside the macro domain; otherwise the macro
        # parent has no data and the nest is not meaningful.
        macro = self._macro_run().site
        mx0, my0, mx1, my1 = macro.bounds
        cx = grid.x0 + 0.5 * grid.nx * grid.dx
        cy = grid.y0 + 0.5 * grid.ny * grid.dx
        if not (mx0 <= cx <= mx1 and my0 <= cy <= my1):
            raise InvalidQueryError("View is outside the NZ macro domain")
        return self._summary(grid, int(level_meta["level"]), level_meta)

    # -------------------------------------------------------------- query data
    def _frame_for_request(
        self, run_id: str, time_index: int
    ) -> tuple[GridSpec, datetime, NestFrame]:
        grid, _level, _level_meta = self._grid_from_run_id(run_id)
        times = self._times_list()
        if not 0 <= time_index < len(times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(times) - 1}"
            )
        target_time = times[time_index]
        frame = self._compute_frame(grid, target_time)
        return grid, target_time, frame

    def _species_for(self, species_id: str | None) -> SpeciesSpec | None:
        if species_id is None:
            return None
        for species in self._species_list():
            if species.id == species_id:
                return species
        valid = ", ".join(item.id for item in self._species_list())
        raise InvalidQueryError(
            f"Unknown species: {species_id}. Expected one of: {valid}"
        )

    @staticmethod
    def _estimate(
        grid: GridSpec,
        frame: NestFrame,
        species_id: str,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, HydroState, Any]:
        u_layer = frame.u[None, :, :]
        v_layer = frame.v[None, :, :]
        eta_layer = frame.eta[None, :, :]
        u = np.repeat(u_layer, grid.n_sigma, axis=0)
        v = np.repeat(v_layer, grid.n_sigma, axis=0)
        zeta = np.repeat(eta_layer, grid.n_sigma, axis=0)
        hydro = HydroState(u=u, v=v, zeta=zeta)
        features = derive_features(hydro, grid)
        estimate = demo_presence(grid, species_id, features)
        valid = estimate.valid_mask & frame.wet[None, :, :]
        probability = np.where(valid, estimate.probability, np.nan)
        confidence = np.where(valid, estimate.confidence, np.nan)
        return probability, confidence, valid, hydro, features

    @staticmethod
    def _flat(values: np.ndarray, valid: np.ndarray) -> list[float | None]:
        return [
            (
                round(float(value), 6)
                if bool(ok) and np.isfinite(value)
                else None
            )
            for value, ok in zip(values.reshape(-1), valid.reshape(-1))
        ]

    def slice(
        self,
        run_id: str,
        *,
        variable: str,
        species: str | None = None,
        time_index: int = 0,
        sigma_index: int = 0,
        include_vectors: bool = False,
    ) -> dict[str, Any]:
        if variable not in VARIABLES:
            valid = ", ".join(VARIABLES)
            raise InvalidQueryError(f"Unknown variable: {variable}. Expected one of: {valid}")
        if variable in REQUIRES_SPECIES and species is None:
            raise InvalidQueryError(f"species is required for variable {variable!r}")
        grid, target_time, frame = self._frame_for_request(run_id, time_index)
        if not 0 <= sigma_index < grid.n_sigma:
            raise InvalidQueryError(
                f"sigma_index must be between 0 and {grid.n_sigma - 1}"
            )
        selected_species = self._species_for(species)
        wet = frame.wet
        if variable == "depth":
            values_2d = np.where(wet, frame.depth, 0.0)
            valid_2d = wet & np.isfinite(frame.depth)
        elif variable == "u":
            values_2d = np.where(wet, frame.u, 0.0)
            valid_2d = wet
        elif variable == "v":
            values_2d = np.where(wet, frame.v, 0.0)
            valid_2d = wet
        elif variable == "current_speed":
            values_2d = np.where(wet, np.hypot(frame.u, frame.v), 0.0)
            valid_2d = wet
        else:
            assert selected_species is not None
            probability, confidence, valid, hydro, features = self._estimate(
                grid, frame, selected_species.id
            )
            if variable == "presence":
                values_2d = probability[0]
                valid_2d = valid[0]
            elif variable == "confidence":
                values_2d = confidence[0]
                valid_2d = valid[0]
            elif variable == "vorticity":
                values_2d = features.vorticity[0]
                valid_2d = wet
            else:
                raise InvalidQueryError(f"Unsupported variable: {variable}")
        meta = VARIABLES[variable]
        result: dict[str, Any] = {
            "run_id": run_id,
            "site_id": grid.site_id,
            "mode": "forecast",
            "variable": variable,
            "label": meta.label,
            "unit": meta.unit,
            "value_range": list(meta.value_range),
            "species": (
                selected_species.model_dump(mode="json")
                if selected_species is not None and variable in REQUIRES_SPECIES
                else None
            ),
            "time": target_time.isoformat(),
            "time_index": time_index,
            "sigma_index": sigma_index,
            "sigma": grid.sigma_centers[sigma_index],
            "nx": grid.nx,
            "ny": grid.ny,
            "x0": grid.x0,
            "y0": grid.y0,
            "dx": grid.dx,
            "dy": grid.dy,
            "values": self._flat(values_2d, valid_2d),
            "mask": valid_2d.reshape(-1).astype(bool).tolist(),
        }
        if include_vectors:
            result["vectors"] = {
                "u": self._flat(np.where(wet, frame.u, 0.0), wet),
                "v": self._flat(np.where(wet, frame.v, 0.0), wet),
            }
        return result

    def point(
        self,
        run_id: str,
        *,
        x: float,
        y: float,
        species: str | None,
        time_index: int = 0,
    ) -> dict[str, Any]:
        grid, target_time, frame = self._frame_for_request(run_id, time_index)
        selected_species = self._species_for(species)
        if selected_species is None:
            raise InvalidQueryError("species is required for point queries")
        index_i = math.floor((x - grid.x0) / grid.dx)
        index_j = math.floor((y - grid.y0) / grid.dy)
        if not (0 <= index_i < grid.nx and 0 <= index_j < grid.ny):
            raise InvalidQueryError("Point is outside the site grid")
        wet = bool(frame.wet[index_j, index_i])
        probability, confidence, valid, hydro, features = self._estimate(
            grid, frame, selected_species.id
        )
        wet_valid = valid[:, index_j, index_i]
        profiles: dict[str, list[float | None]] = {
            "current_speed": [],
            "depth": [],
            "u": [],
            "v": [],
            "vorticity": [],
            "presence": [],
            "confidence": [],
        }
        for sigma_index in range(grid.n_sigma):
            if wet:
                u_val = round(float(frame.u[index_j, index_i]), 6)
                v_val = round(float(frame.v[index_j, index_i]), 6)
                speed_val = round(
                    float(math.hypot(frame.u[index_j, index_i], frame.v[index_j, index_i])),
                    6,
                )
                depth_val = round(float(frame.depth[index_j, index_i]), 6)
                vort_val = round(float(features.vorticity[sigma_index, index_j, index_i]), 6)
            else:
                u_val = v_val = speed_val = depth_val = vort_val = None
            profiles["u"].append(u_val)
            profiles["v"].append(v_val)
            profiles["current_speed"].append(speed_val)
            profiles["depth"].append(depth_val)
            profiles["vorticity"].append(vort_val)
            if bool(wet_valid[sigma_index]):
                profiles["presence"].append(
                    round(float(probability[sigma_index, index_j, index_i]), 6)
                )
                profiles["confidence"].append(
                    round(float(confidence[sigma_index, index_j, index_i]), 6)
                )
            else:
                profiles["presence"].append(None)
                profiles["confidence"].append(None)
        return {
            "run_id": run_id,
            "site_id": grid.site_id,
            "mode": "forecast",
            "x": grid.x0 + (index_i + 0.5) * grid.dx,
            "y": grid.y0 + (index_j + 0.5) * grid.dy,
            "i": index_i,
            "j": index_j,
            "valid": any(value is not None for value in profiles["presence"]),
            "time": target_time.isoformat(),
            "time_index": time_index,
            "species": selected_species.model_dump(mode="json"),
            "sigma_centers": grid.sigma_centers,
            "profiles": profiles,
            "units": {name: VARIABLES[name].unit for name in profiles},
            "labels": {name: VARIABLES[name].label for name in profiles},
        }

    def profile(
        self,
        run_id: str,
        *,
        variable: str,
        x: float,
        y: float,
        species: str | None = None,
        time_index: int = 0,
    ) -> dict[str, Any]:
        point = self.point(
            run_id, x=x, y=y, species=species, time_index=time_index
        )
        if variable not in point["profiles"]:
            raise InvalidQueryError(f"Unknown profile variable: {variable}")
        meta = VARIABLES[variable]
        return {
            "run_id": run_id,
            "site_id": point["site_id"],
            "mode": "forecast",
            "variable": variable,
            "label": meta.label,
            "unit": meta.unit,
            "value_range": list(meta.value_range),
            "species": point["species"] if variable in REQUIRES_SPECIES else None,
            "x": point["x"],
            "y": point["y"],
            "i": point["i"],
            "j": point["j"],
            "time": point["time"],
            "time_index": time_index,
            "sigma_centers": point["sigma_centers"],
            "values": point["profiles"][variable],
            "mask": [value is not None for value in point["profiles"][variable]],
        }
