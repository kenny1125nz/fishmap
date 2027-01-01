"""On-demand 16 m local detail simulation inside one harbour-grid cell.

Runs a 10 x 10 local shallow-water box for the selected parent cell and time,
with:

* high-resolution wet/dry geometry from the LINZ Topographic hires mask;
* local bathymetry sampled on demand from the GWRC Rule 202A depth raster
  (cached per parent cell), falling back to interpolated parent depth;
* open-boundary elevation/velocity forcing interpolated from the parent
  harbour run.

Results are cached in memory and on disk (``data/cache/detail``), keyed by run,
parent cell, time index and detail model version.
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from scipy import ndimage

from fishmap.config import REPO_ROOT
from fishmap.hydro.local import LocalTideParameters, simulate_local_tide
from fishmap.pipeline.demo import DemoRun, get_demo_run
from fishmap.query.service import InvalidQueryError, NotFoundError

DETAIL_DIVISIONS = 10
DETAIL_VERSION = 1
DEFAULT_DEPTH_CONFIG = REPO_ROOT / "configs" / "sources" / "bathymetry-wellington-harbour.yaml"


def _round_or_none(value: float, digits: int, valid: bool) -> float | None:
    if not valid or not np.isfinite(value):
        return None
    return round(float(value), digits)


class DetailService:
    def __init__(
        self,
        run: DemoRun | None = None,
        *,
        cache_dir: Path | None = None,
        depth_cache_dir: Path | None = None,
        depth_config_path: Path | None = DEFAULT_DEPTH_CONFIG,
        enable_depth_fetch: bool = True,
    ):
        self._run = run
        self._lock = threading.Lock()
        self._memory_cache: dict[str, dict[str, Any]] = {}
        self._parent_cache: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._hires_cache: dict[str, np.ndarray | None] = {}
        self._parent_depth_cache: dict[str, np.ndarray | None] = {}
        self._cache_dir = cache_dir or (REPO_ROOT / "data" / "cache" / "detail")
        self._depth_cache_dir = depth_cache_dir or (
            REPO_ROOT / "data" / "cache" / "detail-depth"
        )
        self._enable_depth_fetch = enable_depth_fetch
        self._depth_config = self._load_depth_config(depth_config_path)

    @staticmethod
    def _load_depth_config(path: Path | None) -> dict[str, Any] | None:
        if path is None:
            return None
        try:
            return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return None

    def _get_run(self, run_id: str) -> DemoRun:
        run = self._run if self._run is not None else get_demo_run()
        if run.run_id != run_id:
            raise NotFoundError(f"Unknown run: {run_id}")
        return run

    # ----------------------------------------------------------- parent data
    def _parent_arrays(
        self, run: DemoRun
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        cached = self._parent_cache.get(run.run_id)
        if cached is not None:
            return cached
        parent_eta = np.stack([state.zeta for state in run.hydro]).astype(np.float64)
        parent_u = np.stack(
            [np.mean(state.u, axis=0) for state in run.hydro]
        ).astype(np.float64)
        parent_v = np.stack(
            [np.mean(state.v, axis=0) for state in run.hydro]
        ).astype(np.float64)
        cached = (parent_eta, parent_u, parent_v)
        self._parent_cache[run.run_id] = cached
        return cached

    def _parent_depth_filled(self, run: DemoRun) -> np.ndarray | None:
        if run.run_id in self._parent_depth_cache:
            return self._parent_depth_cache[run.run_id]
        if run.depth is None:
            self._parent_depth_cache[run.run_id] = None
            return None
        depth = np.asarray(run.depth, dtype=np.float64)
        valid = np.isfinite(depth)
        if valid.any() and not valid.all():
            indices = ndimage.distance_transform_edt(
                ~valid, return_distances=False, return_indices=True
            )
            depth = depth[tuple(indices)]
        elif not valid.any():
            depth = None
        self._parent_depth_cache[run.run_id] = depth
        return depth

    def _parent_local_depth(
        self, run: DemoRun, i: int, j: int, nx: int, ny: int
    ) -> np.ndarray:
        filled = self._parent_depth_filled(run)
        fallback_value = float(run.depth[j, i]) if run.depth is not None else 1.0
        if not np.isfinite(fallback_value):
            fallback_value = 1.0
        if filled is None:
            return np.full((ny, nx), fallback_value, dtype=np.float64)
        x0 = run.site.x0 + i * run.site.dx
        y0 = run.site.y0 + j * run.site.dy
        dx = run.site.dx / nx
        dy = run.site.dy / ny
        x = x0 + (np.arange(nx) + 0.5) * dx
        y = y0 + (np.arange(ny) + 0.5) * dy
        xx, yy = np.meshgrid(x, y)
        fx = (xx - run.site.x0) / run.site.dx - 0.5
        fy = (yy - run.site.y0) / run.site.dy - 0.5
        sampled = ndimage.map_coordinates(
            filled, np.array([fy, fx]), order=1, mode="nearest"
        )
        return np.asarray(sampled, dtype=np.float64)

    # ------------------------------------------------------------- local mask
    def _hires_water_mask(self, run: DemoRun) -> np.ndarray | None:
        if run.run_id in self._hires_cache:
            return self._hires_cache[run.run_id]
        mask = None
        path = run.water_mask_hires_path
        if path is not None and path.exists():
            try:
                from PIL import Image

                image = Image.open(path).convert("L")
                mask = np.asarray(image) > 127
            except Exception:
                mask = None
        self._hires_cache[run.run_id] = mask
        return mask

    def _local_wet_mask(self, run: DemoRun, i: int, j: int) -> np.ndarray:
        nx = ny = DETAIL_DIVISIONS
        hires = self._hires_water_mask(run)
        if hires is None:
            if run.water_mask is None:
                return np.ones((ny, nx), dtype=bool)
            return np.full((ny, nx), bool(run.water_mask[j, i]), dtype=bool)

        height, width = hires.shape
        total_nx = run.site.nx * nx
        total_ny = run.site.ny * ny
        wet = np.zeros((ny, nx), dtype=bool)
        for jj in range(ny):
            global_j = j * ny + jj
            r0 = min(
                height,
                max(0, int(round((total_ny - 1 - global_j) / total_ny * height))),
            )
            r1 = min(
                height,
                max(0, int(round((total_ny - global_j) / total_ny * height))),
            )
            for ii in range(nx):
                global_i = i * nx + ii
                c0 = min(width, max(0, int(round(global_i / total_nx * width))))
                c1 = min(
                    width, max(0, int(round((global_i + 1) / total_nx * width)))
                )
                block = hires[r0:r1, c0:c1]
                wet[jj, ii] = bool(block.mean() >= 0.5) if block.size else False
        return wet

    # ------------------------------------------------------------ local depth
    def _depth_cache_path(self, run: DemoRun, i: int, j: int) -> Path:
        return self._depth_cache_dir / run.site.site_id / f"cell-{i}-{j}.json"

    def _query_raster_point(
        self,
        identify_url: str,
        map_extent: str,
        image_display: str,
        layer_id: int,
        timeout: float,
        item: tuple[int, int, float, float],
    ) -> tuple[int, int, float | None, bool]:
        jj, ii, x, y = item
        params = {
            "f": "json",
            "geometry": f"{x:.2f},{y:.2f}",
            "geometryType": "esriGeometryPoint",
            "sr": 2193,
            "layers": f"all:{layer_id}",
            "tolerance": 1,
            "mapExtent": map_extent,
            "imageDisplay": image_display,
            "returnGeometry": "false",
        }
        url = f"{identify_url}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url, headers={"User-Agent": "fishmap-hobby/0.1 (local detail simulation)"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            results = payload.get("results", [])
            if not results:
                return jj, ii, None, True
            raw = results[0].get("attributes", {}).get("Pixel Value")
            if raw in (None, "", "NoData"):
                return jj, ii, None, True
            return jj, ii, float(str(raw).replace(",", "")), True
        except Exception:
            return jj, ii, None, False

    def _sample_gwrc_depth(
        self,
        run: DemoRun,
        i: int,
        j: int,
        wet: np.ndarray,
    ) -> tuple[np.ndarray | None, dict[str, Any]]:
        nx = ny = DETAIL_DIVISIONS
        cache_path = self._depth_cache_path(run, i, j)
        cached_values: list[list[float | None]] | None = None
        cache_hit = False
        if cache_path.exists():
            try:
                payload = json.loads(cache_path.read_text(encoding="utf-8"))
                if payload.get("nx") == nx and payload.get("ny") == ny:
                    cached_values = payload["values"]
                    cache_hit = True
            except (OSError, ValueError, KeyError):
                cached_values = None

        if cached_values is None:
            if not self._enable_depth_fetch or self._depth_config is None:
                return None, {"source": "unavailable", "cache_hit": False}
            raster = self._depth_config.get("depth_raster") or {}
            identify_url = raster.get("identify_url")
            if not identify_url or "extent" not in raster:
                return None, {"source": "unavailable", "cache_hit": False}
            extent = raster["extent"]
            map_extent = (
                f"{extent['xmin']},{extent['ymin']},"
                f"{extent['xmax']},{extent['ymax']}"
            )
            image_display = raster.get("image_display", "1332,1308,96")
            layer_id = int(raster.get("layer_id", 111))
            sampling = self._depth_config.get("sampling", {})
            timeout = float(sampling.get("timeout_seconds", 30))
            workers = max(1, int(sampling.get("concurrency", 6)))
            x0 = run.site.x0 + i * run.site.dx
            y0 = run.site.y0 + j * run.site.dy
            dx = run.site.dx / nx
            dy = run.site.dy / ny
            points = [
                (jj, ii, x0 + (ii + 0.5) * dx, y0 + (jj + 0.5) * dy)
                for jj in range(ny)
                for ii in range(nx)
                if wet[jj, ii]
            ]
            self._depth_cache_dir.mkdir(parents=True, exist_ok=True)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(
                    pool.map(
                        lambda item: self._query_raster_point(
                            identify_url,
                            map_extent,
                            image_display,
                            layer_id,
                            timeout,
                            item,
                        ),
                        points,
                    )
                )
            values: list[list[float | None]] = [[None] * nx for _ in range(ny)]
            had_error = False
            for jj, ii, value, ok in results:
                values[jj][ii] = max(value, 0.0) if value is not None else None
                if not ok:
                    had_error = True
            cached_values = values
            if not had_error:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(
                        {
                            "site_id": run.site.site_id,
                            "i": i,
                            "j": j,
                            "nx": nx,
                            "ny": ny,
                            "values": values,
                        },
                        separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )

        assert cached_values is not None
        depth = np.full((ny, nx), np.nan, dtype=np.float64)
        for jj in range(ny):
            for ii in range(nx):
                value = cached_values[jj][ii]
                if value is not None:
                    depth[jj, ii] = float(value)
        return depth, {
            "source": "gwrc_depth_raster",
            "cache_hit": cache_hit,
        }

    def _local_depth(
        self, run: DemoRun, i: int, j: int, wet: np.ndarray
    ) -> tuple[np.ndarray, dict[str, Any]]:
        parent_local = self._parent_local_depth(
            run, i, j, wet.shape[1], wet.shape[0]
        )
        raster_depth, raster_meta = self._sample_gwrc_depth(run, i, j, wet)
        if raster_depth is None:
            depth = parent_local
            source = "parent_depth_fallback"
            sampled_cells = 0
            missing_cells = int(wet.sum())
        else:
            valid = np.isfinite(raster_depth)
            sampled_cells = int((valid & wet).sum())
            missing_cells = int((~valid & wet).sum())
            depth = np.where(valid, raster_depth, parent_local)
            if missing_cells == 0:
                source = raster_meta.get("source", "gwrc_depth_raster")
            else:
                source = f"{raster_meta.get('source', 'gwrc_depth_raster')}+parent_fallback"
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return depth, {
            "source": source,
            "raster_cache_hit": bool(raster_meta.get("cache_hit")),
            "raster_sampled_cells": sampled_cells,
            "parent_filled_cells": missing_cells,
        }

    # ------------------------------------------------------------------ main
    def run(
        self,
        run_id: str,
        *,
        i: int,
        j: int,
        time_index: int = 0,
    ) -> dict[str, Any]:
        run = self._get_run(run_id)
        grid = run.site
        if not (0 <= i < grid.nx and 0 <= j < grid.ny):
            raise InvalidQueryError(
                f"Cell (i={i}, j={j}) is outside grid {grid.nx} x {grid.ny}"
            )
        if not 0 <= time_index < len(run.times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(run.times) - 1}"
            )
        if run.water_mask is not None and not bool(run.water_mask[j, i]):
            raise InvalidQueryError("Selected cell is land; choose a water cell")

        cache_key = f"{run_id}:v{DETAIL_VERSION}:i{i}:j{j}:t{time_index}"
        cached = self._memory_cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

        cache_path = (
            self._cache_dir
            / run_id
            / f"i{i}-j{j}-t{time_index}-v{DETAIL_VERSION}.json"
        )
        if cache_path.exists():
            try:
                payload = json.loads(cache_path.read_text(encoding="utf-8"))
                self._memory_cache[cache_key] = payload
                return {**payload, "cached": True}
            except (OSError, ValueError):
                pass

        with self._lock:
            cached = self._memory_cache.get(cache_key)
            if cached is not None:
                return {**cached, "cached": True}
            if cache_path.exists():
                try:
                    payload = json.loads(cache_path.read_text(encoding="utf-8"))
                    self._memory_cache[cache_key] = payload
                    return {**payload, "cached": True}
                except (OSError, ValueError):
                    pass

            started = time.perf_counter()
            nx = ny = DETAIL_DIVISIONS
            wet0 = self._local_wet_mask(run, i, j)
            if not wet0.any():
                raise InvalidQueryError(
                    "Selected cell contains no open water at 16 m resolution"
                )
            depth0, depth_meta = self._local_depth(run, i, j, wet0)
            parent_eta, parent_u, parent_v = self._parent_arrays(run)
            local_x0 = grid.x0 + i * grid.dx
            local_y0 = grid.y0 + j * grid.dy
            local_dx = grid.dx / nx
            local_dy = grid.dy / ny
            params = LocalTideParameters(dx=local_dx, dy=local_dy)
            try:
                sim = simulate_local_tide(
                    wet=wet0,
                    depth=depth0,
                    params=params,
                    parent_eta=parent_eta,
                    parent_u=parent_u,
                    parent_v=parent_v,
                    parent_times=run.times,
                    parent_grid=grid,
                    local_x0=local_x0,
                    local_y0=local_y0,
                    target_time_index=time_index,
                )
            except ValueError as exc:
                raise InvalidQueryError(str(exc)) from exc

            wet = sim.wet
            wet_flat = wet.reshape(-1)
            speed_flat = sim.speed.reshape(-1)
            u_flat = sim.u.reshape(-1)
            v_flat = sim.v.reshape(-1)
            depth_flat = sim.depth.reshape(-1)
            speed_values = [
                _round_or_none(speed_flat[index], 6, bool(wet_flat[index]))
                for index in range(nx * ny)
            ]
            values_depth = [
                _round_or_none(depth_flat[index], 2, bool(wet_flat[index]))
                for index in range(nx * ny)
            ]
            u_values = [
                _round_or_none(u_flat[index], 6, bool(wet_flat[index]))
                for index in range(nx * ny)
            ]
            v_values = [
                _round_or_none(v_flat[index], 6, bool(wet_flat[index]))
                for index in range(nx * ny)
            ]
            wet_speed = sim.speed[wet]
            wet_depth = sim.depth[wet]
            parent_u_at_cell = float(parent_u[time_index, j, i])
            parent_v_at_cell = float(parent_v[time_index, j, i])
            runtime = time.perf_counter() - started

            payload: dict[str, Any] = {
                "run_id": run.run_id,
                "site_id": grid.site_id,
                "mode": run.scenario.mode,
                "detail": True,
                "detail_version": DETAIL_VERSION,
                "variable": "current_speed",
                "label": "16 m detail current speed",
                "unit": "m/s",
                "value_range": [0.0, 0.5],
                "time": run.times[time_index].isoformat(),
                "time_index": time_index,
                "parent_i": i,
                "parent_j": j,
                "parent_nx": grid.nx,
                "parent_ny": grid.ny,
                "nx": nx,
                "ny": ny,
                "dx": local_dx,
                "dy": local_dy,
                "x0": local_x0,
                "y0": local_y0,
                "nztm_bounds": [
                    local_x0,
                    local_y0,
                    local_x0 + nx * local_dx,
                    local_y0 + ny * local_dy,
                ],
                "values": speed_values,
                "mask": [bool(item) for item in wet_flat],
                "depth": values_depth,
                "vectors": {"u": u_values, "v": v_values},
                "stats": {
                    "wet_cells": int(wet.sum()),
                    "dry_cells": int((~wet).sum()),
                    "speed_min_cm_s": (
                        round(float(wet_speed.min()) * 100.0, 3)
                        if wet_speed.size
                        else 0.0
                    ),
                    "speed_mean_cm_s": (
                        round(float(wet_speed.mean()) * 100.0, 3)
                        if wet_speed.size
                        else 0.0
                    ),
                    "speed_max_cm_s": (
                        round(float(wet_speed.max()) * 100.0, 3)
                        if wet_speed.size
                        else 0.0
                    ),
                    "depth_min_m": (
                        round(float(wet_depth.min()), 2) if wet_depth.size else 0.0
                    ),
                    "depth_max_m": (
                        round(float(wet_depth.max()), 2) if wet_depth.size else 0.0
                    ),
                    "parent_speed_cm_s": round(
                        math.hypot(parent_u_at_cell, parent_v_at_cell) * 100.0, 3
                    ),
                    "parent_u_cm_s": round(parent_u_at_cell * 100.0, 3),
                    "parent_v_cm_s": round(parent_v_at_cell * 100.0, 3),
                },
                "diagnostics": {
                    **sim.diagnostics,
                    "runtime_seconds": round(runtime, 3),
                    "mask_source": (
                        "LINZ Topographic hires coastline"
                        if self._hires_water_mask(run) is not None
                        else "parent grid mask"
                    ),
                    "depth": depth_meta,
                    "parent_forcing": (
                        "parent elevation on boundary cells + parent velocity on "
                        "boundary-adjacent faces; linear interpolation between parent "
                        "output times"
                    ),
                    "limitations": [
                        "one-way nested prototype: local box does not feed back to parent",
                        "tide-only barotropic physics; no wind, waves, wetting/drying or structures",
                        "high-resolution depth sampled from GWRC 10 m raster where available, "
                        "parent interpolation fallback elsewhere",
                        "not calibrated or validated; not for navigation",
                    ],
                },
                "cached": False,
            }
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                encoding="utf-8",
            )
            self._memory_cache[cache_key] = payload
            return payload
