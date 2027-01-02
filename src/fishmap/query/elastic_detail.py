"""Elastic user-selected 3D detail slices at any local zoom level.

Unlike the original fixed 10 m × 10 m detail box, this service accepts any
user-selected rectangle on the active static or dynamic 2D grid and chooses an
adaptive cell size so the local 3D sigma-layer solve stays within a bounded
cell budget (12 × 12 max, ~144 cells). Larger selections automatically get
coarser cells; smaller selections get finer cells, keeping response time
predictable. The parent 2D current/sea-level field and high-resolution
coastline mask (aerial-derived on local dynamic grids) drive the 3D solve.
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

from fishmap.config import REPO_ROOT
from fishmap.hydro.local import LocalTideParameters
from fishmap.hydro.local3d import simulate_local_tide_3d
from fishmap.pipeline.demo import DemoRun, get_available_runs
from fishmap.query.service import InvalidQueryError, NotFoundError
from fishmap.query.shoreline import _encode_bed_depth_image

ELASTIC_DETAIL_VERSION = 10
ELASTIC_MAX_SIDE = 10
ELASTIC_MAX_CELLS = ELASTIC_MAX_SIDE * ELASTIC_MAX_SIDE
ELASTIC_MAX_SELECTION_M = 5000.0
BASE_CELL_M = 10.0


def _round_or_none(value: float, digits: int, valid: bool) -> float | None:
    if not valid or not np.isfinite(value):
        return None
    return round(float(value), digits)


def _fraction_from_integral(
    integral: np.ndarray,
    grid_x0: float,
    grid_y0: float,
    grid_x1: float,
    grid_y1: float,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
) -> float:
    height, width = integral.shape[0] - 1, integral.shape[1] - 1
    c0 = (x0 - grid_x0) / max(grid_x1 - grid_x0, 1e-9) * width
    c1 = (x1 - grid_x0) / max(grid_x1 - grid_x0, 1e-9) * width
    r0 = (grid_y1 - y1) / max(grid_y1 - grid_y0, 1e-9) * height
    r1 = (grid_y1 - y0) / max(grid_y1 - grid_y0, 1e-9) * height
    ia0 = max(0, min(width, int(math.floor(c0 + 1e-9))))
    ia1 = max(ia0 + 1, min(width, int(math.ceil(c1 - 1e-9))))
    ja0 = max(0, min(height, int(math.floor(r0 + 1e-9))))
    ja1 = max(ja0 + 1, min(height, int(math.ceil(r1 - 1e-9))))
    total = (ia1 - ia0) * (ja1 - ja0)
    if total <= 0:
        return 0.0
    s = (
        int(integral[ja1, ia1])
        - int(integral[ja0, ia1])
        - int(integral[ja1, ia0])
        + int(integral[ja0, ia0])
    )
    return s / total


def _integral(mask: np.ndarray) -> np.ndarray:
    return np.pad(
        mask.astype(np.int64).cumsum(axis=0).cumsum(axis=1),
        ((1, 0), (1, 0)),
        mode="constant",
    )


class ElasticDetailService:
    def __init__(
        self,
        nest_service=None,
        *,
        cache_dir: Path | None = None,
    ):
        self._nest = nest_service
        self._lock = threading.Lock()
        self._memory_cache: dict[str, dict[str, Any]] = {}
        self._run_cache: dict[str, DemoRun] = {}
        self._mask_cache: dict[str, np.ndarray] = {}
        self._cache_dir = cache_dir or (
            REPO_ROOT / "data" / "cache" / "detail-elastic"
        )

    def _get_static_run(self, run_id: str) -> DemoRun | None:
        if run_id in self._run_cache:
            return self._run_cache[run_id]
        for run in get_available_runs():
            if run.run_id == run_id:
                self._run_cache[run_id] = run
                return run
        return None

    def _water_mask_and_grid(
        self, run_id: str, mask_token: str | None = None
    ) -> tuple[Any, np.ndarray, np.ndarray, str]:
        """Return (parent_grid, parent_times, water_integral, hires_mask_path)."""
        static_run = self._get_static_run(run_id)
        if static_run is not None:
            path = static_run.water_mask_hires_path
            if path is not None and path.exists():
                key = f"{run_id}:hires"
                if key not in self._mask_cache:
                    img = Image.open(path).convert("L")
                    self._mask_cache[key] = np.asarray(img) > 127
                water = self._mask_cache[key]
            else:
                if static_run.water_mask is None:
                    water = np.ones(
                        (static_run.site.ny, static_run.site.nx), dtype=bool
                    )
                else:
                    water = np.asarray(static_run.water_mask, dtype=bool)
            return (
                static_run,
                list(static_run.times),
                _integral(water),
                str(path) if path is not None else "coarse_mask",
            )
        if self._nest is None:
            raise NotFoundError(f"Unknown run: {run_id}")
        try:
            grid, _level, _meta = self._nest._grid_from_run_id(run_id)
        except Exception as exc:
            raise NotFoundError(f"Unknown run: {run_id}") from exc
        client_display = self._nest.client_display_mask(run_id, mask_token)
        if client_display is not None:
            return (
                grid,
                list(self._nest._times_list()),
                _integral(client_display),
                "client_1bit",
            )
        mask_path = self._nest.water_mask_png(run_id)
        key = f"{run_id}:nest_mask"
        if key not in self._mask_cache:
            image = Image.open(mask_path).convert("L")
            self._mask_cache[key] = np.asarray(image) > 127
        water = self._mask_cache[key]
        return (
            grid,
            list(self._nest._times_list()),
            _integral(water),
            str(mask_path),
        )

    def _parent_data(
        self,
        run_id: str,
        time_index: int,
        mask_token: str | None = None,
    ) -> tuple[Any, list, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, float]:
        """Return parent grid, times, eta/u/v arrays, target index, chart datum."""
        static_run = self._get_static_run(run_id)
        if static_run is not None:
            if not 0 <= time_index < len(static_run.times):
                raise InvalidQueryError(
                    f"time_index must be between 0 and {len(static_run.times) - 1}"
                )
            grid = static_run.site
            parent_eta = np.stack(
                [state.zeta for state in static_run.hydro]
            ).astype(np.float64)
            parent_u = np.stack(
                [np.mean(state.u, axis=0) for state in static_run.hydro]
            ).astype(np.float64)
            parent_v = np.stack(
                [np.mean(state.v, axis=0) for state in static_run.hydro]
            ).astype(np.float64)
            wet = (
                np.asarray(static_run.water_mask, dtype=bool)
                if static_run.water_mask is not None
                else None
            )
            if wet is not None and wet.any() and not wet.all():
                idx = ndimage.distance_transform_edt(
                    ~wet, return_distances=False, return_indices=True
                )
                parent_eta = parent_eta[:, idx[0], idx[1]]
                parent_u = parent_u[:, idx[0], idx[1]]
                parent_v = parent_v[:, idx[0], idx[1]]
            return (
                static_run,
                list(static_run.times),
                parent_eta,
                parent_u,
                parent_v,
                wet,
                time_index,
                1.1559,
            )
        if self._nest is None:
            raise NotFoundError(f"Unknown run: {run_id}")
        grid, _level, _meta = self._nest._grid_from_run_id(run_id)
        times = list(self._nest._times_list())
        if not 0 <= time_index < len(times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(times) - 1}"
            )
        target_time = times[time_index]
        resolved = self._nest.resolve_client_mask(run_id, mask_token)
        if resolved is not None:
            mask, mask_hash = resolved
            frame = self._nest._compute_frame(
                grid, target_time, client_mask=mask, mask_hash=mask_hash
            )
        else:
            frame = self._nest._compute_frame(grid, target_time)
        wet = np.asarray(frame.wet, dtype=bool)
        eta = frame.eta[None, :, :].astype(np.float64)
        u = frame.u[None, :, :].astype(np.float64)
        v = frame.v[None, :, :].astype(np.float64)
        if wet.any() and not wet.all():
            idx = ndimage.distance_transform_edt(
                ~wet, return_distances=False, return_indices=True
            )
            eta = eta[:, idx[0], idx[1]]
            u = u[:, idx[0], idx[1]]
            v = v[:, idx[0], idx[1]]
        return grid, [target_time], eta, u, v, wet, 0, 1.1559

    @staticmethod
    def _dynamic_runtime_speed_stats(
        wet: np.ndarray,
        sim,
    ) -> dict[str, Any]:
        return {}

    def run(
        self,
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int = 0,
        mask_token: str | None = None,
    ) -> dict[str, Any]:
        mask_tag = f":m{mask_token}" if mask_token else ""
        cache_key = (
            f"{run_id}:v{ELASTIC_DETAIL_VERSION}:"
            f"gx{gx0}-{gx1}:gy{gy0}-{gy1}:t{time_index}{mask_tag}"
        )
        cached = self._memory_cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}
        mask_suffix = f"-m{mask_token}" if mask_token else ""
        cache_path = (
            self._cache_dir
            / run_id
            / f"gx{gx0}-{gx1}-gy{gy0}-{gy1}-t{time_index}{mask_suffix}-v{ELASTIC_DETAIL_VERSION}.json"
        )
        if cache_path.exists():
            try:
                payload = json.loads(cache_path.read_text(encoding="utf-8"))
                self._memory_cache[cache_key] = payload
                return {**payload, "cached": True}
            except Exception:
                pass
        with self._lock:
            if cache_key in self._memory_cache:
                return {**self._memory_cache[cache_key], "cached": True}
            if cache_path.exists():
                try:
                    payload = json.loads(cache_path.read_text(encoding="utf-8"))
                    self._memory_cache[cache_key] = payload
                    return {**payload, "cached": True}
                except Exception:
                    pass
            payload = self._compute(
                run_id,
                gx0=gx0,
                gy0=gy0,
                gx1=gx1,
                gy1=gy1,
                time_index=time_index,
                mask_token=mask_token,
            )
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                encoding="utf-8",
            )
            self._memory_cache[cache_key] = payload
            return payload

    def _compute(
        self,
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int,
        mask_token: str | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        parent_grid, times, eta, u_parent, v_parent, wet_parent, target_index, datum = (
            self._parent_data(run_id, time_index, mask_token)
        )
        grid = parent_grid.site if isinstance(parent_grid, DemoRun) else parent_grid
        site_x0, site_y0, site_x1, site_y1 = grid.bounds
        total_nx = int(round(grid.nx * grid.dx / BASE_CELL_M))
        total_ny = int(round(grid.ny * grid.dy / BASE_CELL_M))
        if not (
            0 <= gx0 < gx1 <= total_nx and 0 <= gy0 < gy1 <= total_ny
        ):
            raise InvalidQueryError(
                f"Selection must be within the 10 m index grid 0..{total_nx} x 0..{total_ny}"
            )
        local_x0 = grid.x0 + gx0 * BASE_CELL_M
        local_x1 = grid.x0 + gx1 * BASE_CELL_M
        local_y0 = grid.y0 + gy0 * BASE_CELL_M
        local_y1 = grid.y0 + gy1 * BASE_CELL_M
        width = local_x1 - local_x0
        height = local_y1 - local_y0
        if max(width, height) > ELASTIC_MAX_SELECTION_M:
            raise InvalidQueryError(
                f"Selected area too large ({max(width, height):.0f} m > "
                f"{ELASTIC_MAX_SELECTION_M:.0f} m); choose a tighter box"
            )
        max_dim = max(width, height)
        scale = max_dim / ELASTIC_MAX_SIDE
        nx = max(1, min(ELASTIC_MAX_SIDE, int(round(width / scale))))
        ny = max(1, min(ELASTIC_MAX_SIDE, int(round(height / scale))))
        dx = width / nx
        dy = height / ny
        if dx < 1.0 or dy < 1.0:
            raise InvalidQueryError("Selected area is too small")
        if nx * ny > ELASTIC_MAX_CELLS:
            raise InvalidQueryError("Elastic detail cell budget exceeded")

        # Coastline mask for the parent grid (hires for static sites, aerial
        # classified mask for dynamic local grids).
        _mask_run, _mask_times, water_integral, mask_path = self._water_mask_and_grid(
            run_id, mask_token
        )
        wet0 = np.zeros((ny, nx), dtype=bool)
        for j in range(ny):
            y0 = local_y0 + j * dy
            y1 = y0 + dy
            for i in range(nx):
                x0 = local_x0 + i * dx
                x1 = x0 + dx
                frac = _fraction_from_integral(
                    water_integral,
                    site_x0,
                    site_y0,
                    site_x1,
                    site_y1,
                    x0,
                    x1,
                    y0,
                    y1,
                )
                wet0[j, i] = frac >= 0.5
        if not wet0.any():
            raise InvalidQueryError(
                "Selected area contains no open water at the elastic detail resolution"
            )

        # Parent depth field sampled at local cell centres (continuous parent
        # background; no hard default-depth steps).
        if isinstance(parent_grid, DemoRun):
            run_obj = parent_grid
            depth_arr = (
                np.asarray(run_obj.depth, dtype=np.float64)
                if run_obj.depth is not None
                else np.full((grid.ny, grid.nx), 20.0)
            )
            wet_for_fill = (
                np.asarray(run_obj.water_mask, dtype=bool)
                if run_obj.water_mask is not None
                else np.isfinite(depth_arr)
            )
        else:
            depth_arr = None
            wet_for_fill = None
        if isinstance(parent_grid, DemoRun):
            valid = wet_for_fill & np.isfinite(depth_arr) & (depth_arr > 0.0)
            if valid.any() and not valid.all():
                idx = ndimage.distance_transform_edt(
                    ~valid, return_distances=False, return_indices=True
                )
                depth_arr = depth_arr[idx[0], idx[1]]
            elif not valid.any():
                depth_arr = np.full_like(depth_arr, 20.0)
        else:
            # Dynamic parent: obtain frame depth from its cached frame.
            target_time = times[time_index]
            resolved = self._nest.resolve_client_mask(run_id, mask_token)
            if resolved is not None:
                mask, mask_hash = resolved
                frame = self._nest._compute_frame(
                    grid, target_time, client_mask=mask, mask_hash=mask_hash
                )
            else:
                frame = self._nest._compute_frame(grid, target_time)
            depth_arr = np.asarray(frame.depth, dtype=np.float64).copy()
            wet_for_fill = np.asarray(frame.wet, dtype=bool)
            valid = wet_for_fill & np.isfinite(depth_arr) & (depth_arr > 0.0)
            if valid.any() and not valid.all():
                idx = ndimage.distance_transform_edt(
                    ~valid, return_distances=False, return_indices=True
                )
                depth_arr = depth_arr[idx[0], idx[1]]
            elif not valid.any():
                depth_arr = np.full_like(depth_arr, 20.0)
        x = local_x0 + (np.arange(nx) + 0.5) * dx
        y = local_y0 + (np.arange(ny) + 0.5) * dy
        xx, yy = np.meshgrid(x, y)
        fx = (xx - site_x0) / grid.dx - 0.5
        fy = (yy - site_y0) / grid.dy - 0.5
        chart_depth = ndimage.map_coordinates(
            depth_arr, np.array([fy, fx]), order=1, mode="nearest"
        )
        chart_depth = np.where(
            np.isfinite(chart_depth) & (chart_depth > 0.0), chart_depth, 20.0
        )
        chart_depth = np.where(wet0, np.maximum(chart_depth, 1.0), 0.0)

        roughness = np.zeros((ny, nx), dtype=np.float64)
        params = LocalTideParameters(
            dx=dx,
            dy=dy,
            warmup_seconds=1800.0,
            max_dt_seconds=max(0.5, min(1.5, max_dim / 600.0)),
            relax_tau_seconds=120.0,
            balance_parent=True,
            n_sigma=8,
        )
        try:
            sim = simulate_local_tide_3d(
                wet=wet0,
                depth=chart_depth,
                params=params,
                parent_eta=eta,
                parent_u=u_parent,
                parent_v=v_parent,
                parent_times=times,
                parent_grid=grid,
                local_x0=local_x0,
                local_y0=local_y0,
                target_time_index=target_index,
                roughness=roughness,
            )
        except ValueError as exc:
            raise InvalidQueryError(str(exc)) from exc

        wet = sim.wet
        wet_flat = wet.reshape(-1)
        wet0_flat = wet0.reshape(-1)
        depth_flat = sim.depth.reshape(-1)
        chart_depth_flat = chart_depth.reshape(-1)
        u_mean = np.mean(sim.u, axis=0)
        v_mean = np.mean(sim.v, axis=0)
        speed_mean = np.where(wet, np.hypot(u_mean, v_mean), 0.0)
        speed_flat = speed_mean.reshape(-1)
        u_flat = u_mean.reshape(-1)
        v_flat = v_mean.reshape(-1)
        cell_count = int(nx * ny)

        nz = int(sim.u.shape[0])
        layer_sigma = [round((k + 0.5) / nz, 4) for k in range(nz)]
        layer_u: list[list[float | None]] = []
        layer_v: list[list[float | None]] = []
        layer_speed: list[list[float | None]] = []
        for k in range(nz):
            ku = sim.u[k].reshape(-1)
            kv = sim.v[k].reshape(-1)
            ks = sim.speed[k].reshape(-1)
            layer_u.append(
                [_round_or_none(ku[i], 6, bool(wet_flat[i])) for i in range(cell_count)]
            )
            layer_v.append(
                [_round_or_none(kv[i], 6, bool(wet_flat[i])) for i in range(cell_count)]
            )
            layer_speed.append(
                [_round_or_none(ks[i], 6, bool(wet_flat[i])) for i in range(cell_count)]
            )

        speed_values = [
            _round_or_none(speed_flat[i], 6, bool(wet_flat[i]))
            for i in range(cell_count)
        ]
        depth_values = [
            _round_or_none(depth_flat[i], 2, bool(wet_flat[i]))
            for i in range(cell_count)
        ]
        chart_values = [
            _round_or_none(chart_depth_flat[i], 2, bool(wet0_flat[i]))
            for i in range(cell_count)
        ]
        bed_elevation_values = [
            _round_or_none(-depth_flat[i], 2, bool(wet_flat[i]))
            for i in range(cell_count)
        ]
        bed_confidence_values = [
            0.45 if bool(wet_flat[i]) else 0.0 for i in range(cell_count)
        ]
        bed_source_values = [
            "parent_depth_background" if bool(wet_flat[i]) else None
            for i in range(cell_count)
        ]
        wet_speed = speed_mean[wet]
        wet_depth = sim.depth[wet]
        surface_speed = sim.speed[0][wet]
        bottom_speed = sim.speed[-1][wet]
        shear = np.hypot(sim.u[0] - sim.u[-1], sim.v[0] - sim.v[-1])
        max_shear = shear[wet]

        # Simple bed-depth image for the 3D structure modal (coarse grid
        # upsampled to a crisp display image; no rock classifier for elastic).
        scale_px = max(1, 192 // max(nx, ny))
        depth_img = np.kron(np.flipud(np.where(wet, sim.depth, np.nan)), np.ones((scale_px, scale_px)))
        wet_img = np.kron(np.flipud(wet), np.ones((scale_px, scale_px), dtype=bool))
        bed_depth_image = _encode_bed_depth_image(
            np.nan_to_num(depth_img, nan=0.0), wet_img, 40.0
        )
        center_x = local_x0 + 0.5 * width
        center_y = local_y0 + 0.5 * height
        parent_u_center = float(
            ndimage.map_coordinates(
                u_parent[target_index],
                np.array([[(center_y - site_y0) / grid.dy - 0.5], [(center_x - site_x0) / grid.dx - 0.5]]),
                order=1,
                mode="nearest",
            )[0]
        )
        parent_v_center = float(
            ndimage.map_coordinates(
                v_parent[target_index],
                np.array([[(center_y - site_y0) / grid.dy - 0.5], [(center_x - site_x0) / grid.dx - 0.5]]),
                order=1,
                mode="nearest",
            )[0]
        )
        runtime = time.perf_counter() - started
        target_time = times[target_index]
        parent_kind = "static_run" if isinstance(parent_grid, DemoRun) else "dynamic_2d_grid"
        payload: dict[str, Any] = {
            "run_id": run_id,
            "site_id": grid.site_id,
            "mode": "forecast",
            "detail": True,
            "elastic": True,
            "detail_version": ELASTIC_DETAIL_VERSION,
            "variable": "current_speed",
            "label": f"3D detail · {dx:.1f}×{dy:.1f} m cells",
            "unit": "m/s",
            "value_range": [0.0, 0.5],
            "time": target_time.isoformat(),
            "time_index": time_index,
            "gx0": gx0,
            "gy0": gy0,
            "gx1": gx1,
            "gy1": gy1,
            "nx": nx,
            "ny": ny,
            "dx": round(dx, 4),
            "dy": round(dy, 4),
            "x0": local_x0,
            "y0": local_y0,
            "nztm_bounds": [local_x0, local_y0, local_x1, local_y1],
            "values": speed_values,
            "mask": [bool(v) for v in wet_flat],
            "depth": depth_values,
            "chart_depth": chart_values,
            "bed_depth": depth_values,
            "bed_elevation_m": bed_elevation_values,
            "bed_confidence": bed_confidence_values,
            "bed_source": bed_source_values,
            "bed_depth_image": bed_depth_image,
            "bed_depth_image_scale_m": 40.0,
            "rock_rise": [0.0 for _ in range(cell_count)],
            "vectors": {"u": [_round_or_none(u_flat[i], 6, bool(wet_flat[i])) for i in range(cell_count)], "v": [_round_or_none(v_flat[i], 6, bool(wet_flat[i])) for i in range(cell_count)]},
            "layers": {
                "n_sigma": nz,
                "sigma": layer_sigma,
                "u": layer_u,
                "v": layer_v,
                "speed": layer_speed,
            },
            "rock_fraction": [0.0 for _ in range(cell_count)],
            "rock_blocked": [False for _ in range(cell_count)],
            "rock_rough": [False for _ in range(cell_count)],
            "rock_image": None,
            "stats": {
                "grid_cells": cell_count,
                "wet_cells": int(wet.sum()),
                "dry_cells": int((~wet).sum()),
                "n_sigma": nz,
                "rock_cells": 0,
                "rock_blocked_cells": 0,
                "rock_rough_cells": 0,
                "rock_max_fraction": 0.0,
                "rock_rise_max_m": 0.0,
                "bed_confidence_mean": 0.45,
                "bed_optical_cells": 0,
                "bed_chart_cells": int(wet.sum()),
                "bed_rock_raised_cells": 0,
                "bed_rock_obstacle_cells": 0,
                "speed_min_cm_s": round(float(wet_speed.min()) * 100.0, 3) if wet_speed.size else 0.0,
                "speed_mean_cm_s": round(float(wet_speed.mean()) * 100.0, 3) if wet_speed.size else 0.0,
                "speed_max_cm_s": round(float(wet_speed.max()) * 100.0, 3) if wet_speed.size else 0.0,
                "speed_surface_mean_cm_s": round(float(surface_speed.mean()) * 100.0, 3) if surface_speed.size else 0.0,
                "speed_bottom_mean_cm_s": round(float(bottom_speed.mean()) * 100.0, 3) if bottom_speed.size else 0.0,
                "max_shear_cm_s": round(float(max_shear.max()) * 100.0, 3) if max_shear.size else 0.0,
                "depth_min_m": round(float(wet_depth.min()), 2) if wet_depth.size else 0.0,
                "depth_max_m": round(float(wet_depth.max()), 2) if wet_depth.size else 0.0,
                "parent_speed_cm_s": round(math.hypot(parent_u_center, parent_v_center) * 100.0, 3),
                "parent_u_cm_s": round(parent_u_center * 100.0, 3),
                "parent_v_cm_s": round(parent_v_center * 100.0, 3),
            },
            "diagnostics": {
                **sim.diagnostics,
                "model": "elastic user-selected 3D sigma-layer local shallow-water slice",
                "elastic": True,
                "resolution_m": [round(dx, 3), round(dy, 3)],
                "max_side_cells": ELASTIC_MAX_SIDE,
                "cell_size_m": round(dx, 3),
                "parent_kind": parent_kind,
                "coast_mask_source": mask_path,
                "runtime_seconds": round(runtime, 3),
                "limitations": [
                    "elastic cell size adapts to selected box (max 12×12 cells); coarse selections use larger cells",
                    "one-way nested local box; parent 2D forcing; no wave breaking/stratification/wetting-drying",
                    "rock/foam classifier and dense shoreline neural bed image are disabled on elastic slices; use 10 m detail for full rock/optical bed processing",
                    "not calibrated for navigation or fishing advice",
                ],
            },
        }
        return payload
