"""On-demand 10 m local detail simulation for a user-selected area.

The local box is aligned to a global 10 m lattice over the parent site grid.
For any selected rectangle the service runs the 3D sigma-layer barotropic
shallow-water solver at 10 m resolution, using:

* high-resolution wet/dry geometry from the LINZ Topographic hires mask;
* local bathymetry sampled on demand from the GWRC Rule 202A depth raster
  (cached globally per 10 m cell), falling back to interpolated parent depth;
* open-boundary elevation forcing and nudged parent velocity forcing
  interpolated from the parent harbour run.

Results are cached in memory and on disk (``data/cache/detail``), keyed by run,
area (global 10 m cell indices), time index and detail model version.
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
from fishmap.hydro.local import LocalTideParameters
from fishmap.hydro.local3d import simulate_local_tide_3d
from fishmap.pipeline.demo import DemoRun, get_available_runs, get_demo_run
from fishmap.query.rocks import detect_rocks
from fishmap.query.service import InvalidQueryError, NotFoundError
from fishmap.query.shoreline import estimate_shoreline_bed_poc

DETAIL_CELL_SIZE_M = 10.0
DETAIL_VERSION = 15
MAX_DETAIL_CELLS = 900
ROCK_BLOCK_THRESHOLD = 0.25
ROCK_ROUGHNESS_MIN = 0.015
DEFAULT_DEPTH_CONFIG = REPO_ROOT / "configs" / "sources" / "bathymetry-wellington-harbour.yaml"


def _round_or_none(value: float, digits: int, valid: bool) -> float | None:
    if not valid or not np.isfinite(value):
        return None
    return round(float(value), digits)


def _sample_parent_scalar(
    field: np.ndarray, x: float, y: float, run: DemoRun
) -> float:
    grid = run.site
    fx = (x - grid.x0) / grid.dx - 0.5
    fy = (y - grid.y0) / grid.dy - 0.5
    value = ndimage.map_coordinates(
        field, np.array([[fy], [fx]]), order=1, mode="nearest"
    )
    return float(value[0])


class DetailService:
    def __init__(
        self,
        run: DemoRun | None = None,
        *,
        cache_dir: Path | None = None,
        depth_cache_dir: Path | None = None,
        depth_config_path: Path | None = DEFAULT_DEPTH_CONFIG,
        enable_depth_fetch: bool = True,
        enable_aerial_fetch: bool = True,
    ):
        self._run = run
        self._lock = threading.Lock()
        self._prefetch_cond = threading.Condition()
        self._prefetch_latest: tuple[str, int, int, int, int, int] | None = None
        self._prefetch_thread: threading.Thread | None = None
        self._memory_cache: dict[str, dict[str, Any]] = {}
        self._parent_cache: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._hires_cache: dict[str, np.ndarray | None] = {}
        self._parent_depth_cache: dict[str, np.ndarray | None] = {}
        self._depth_caches: dict[str, dict[str, float | None]] = {}
        self._cache_dir = cache_dir or (REPO_ROOT / "data" / "cache" / "detail")
        self._depth_cache_dir = depth_cache_dir or (
            REPO_ROOT / "data" / "cache" / "detail-depth"
        )
        self._enable_depth_fetch = enable_depth_fetch
        self._enable_aerial_fetch = enable_aerial_fetch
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
        runs = (self._run,) if self._run is not None else get_available_runs()
        for run in runs:
            if run.run_id == run_id:
                return run
        raise NotFoundError(f"Unknown run: {run_id}")

    @staticmethod
    def _detail_grid_shape(run: DemoRun) -> tuple[int, int]:
        total_nx = int(round(run.site.nx * run.site.dx / DETAIL_CELL_SIZE_M))
        total_ny = int(round(run.site.ny * run.site.dy / DETAIL_CELL_SIZE_M))
        if total_nx < 1 or total_ny < 1:
            raise InvalidQueryError("Site grid is too small for 10 m detail cells")
        return total_nx, total_ny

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
        wet_mask = (
            np.asarray(run.water_mask, dtype=bool)
            if run.water_mask is not None
            else None
        )
        if (
            wet_mask is not None
            and wet_mask.shape == parent_eta.shape[1:]
            and wet_mask.any()
            and not wet_mask.all()
        ):
            indices = ndimage.distance_transform_edt(
                ~wet_mask, return_distances=False, return_indices=True
            )
            parent_eta = parent_eta[:, indices[0], indices[1]]
            parent_u = parent_u[:, indices[0], indices[1]]
            parent_v = parent_v[:, indices[0], indices[1]]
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

    def _parent_local_depth(self, run: DemoRun, *, x0: float, y0: float, dx: float, dy: float, nx: int, ny: int) -> np.ndarray:
        filled = self._parent_depth_filled(run)
        if filled is None:
            return np.full((ny, nx), 1.0, dtype=np.float64)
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

    def _local_wet_mask(
        self, run: DemoRun, gx0: int, gy0: int, nx: int, ny: int
    ) -> np.ndarray:
        hires = self._hires_water_mask(run)
        if hires is None:
            if run.water_mask is None:
                return np.ones((ny, nx), dtype=bool)
            wet = np.zeros((ny, nx), dtype=bool)
            for jj in range(ny):
                global_j = gy0 + jj
                parent_j = min(
                    run.site.ny - 1,
                    int(global_j * DETAIL_CELL_SIZE_M / run.site.dy),
                )
                for ii in range(nx):
                    global_i = gx0 + ii
                    parent_i = min(
                        run.site.nx - 1,
                        int(global_i * DETAIL_CELL_SIZE_M / run.site.dx),
                    )
                    wet[jj, ii] = bool(run.water_mask[parent_j, parent_i])
            return wet

        height, width = hires.shape
        total_nx, total_ny = self._detail_grid_shape(run)
        wet = np.zeros((ny, nx), dtype=bool)
        for jj in range(ny):
            global_j = gy0 + jj
            r0 = min(
                height,
                max(0, int(round((total_ny - 1 - global_j) / total_ny * height))),
            )
            r1 = min(
                height,
                max(0, int(round((total_ny - global_j) / total_ny * height))),
            )
            for ii in range(nx):
                global_i = gx0 + ii
                c0 = min(width, max(0, int(round(global_i / total_nx * width))))
                c1 = min(
                    width, max(0, int(round((global_i + 1) / total_nx * width)))
                )
                block = hires[r0:r1, c0:c1]
                wet[jj, ii] = bool(block.mean() >= 0.5) if block.size else False
        return wet

    # ------------------------------------------------------------ local depth
    def _depth_cache_path(self, run: DemoRun) -> Path:
        return (
            self._depth_cache_dir
            / f"{run.site.site_id}-{int(DETAIL_CELL_SIZE_M)}m.json"
        )

    def _load_depth_cache(self, run: DemoRun) -> dict[str, float | None]:
        site_id = run.site.site_id
        cached = self._depth_caches.get(site_id)
        if cached is not None:
            return cached
        path = self._depth_cache_path(run)
        values: dict[str, float | None] = {}
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload.get("values"), dict):
                    values = {
                        str(key): (None if value is None else float(value))
                        for key, value in payload["values"].items()
                    }
            except (OSError, ValueError, TypeError):
                values = {}
        self._depth_caches[site_id] = values
        return values

    def _save_depth_cache(self, run: DemoRun) -> None:
        values = self._depth_caches.get(run.site.site_id, {})
        path = self._depth_cache_path(run)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "site_id": run.site.site_id,
                    "cell_size_m": DETAIL_CELL_SIZE_M,
                    "values": values,
                },
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )

    def _query_raster_point(
        self,
        identify_url: str,
        map_extent: str,
        image_display: str,
        layer_id: int,
        timeout: float,
        item: tuple[int, int, float, float],
    ) -> tuple[str, float | None, bool]:
        gx, gy, x, y = item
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
        key = f"{gx},{gy}"
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            results = payload.get("results", [])
            if not results:
                return key, None, True
            raw = results[0].get("attributes", {}).get("Pixel Value")
            if raw in (None, "", "NoData"):
                return key, None, True
            return key, max(float(str(raw).replace(",", "")), 0.0), True
        except Exception:
            return key, None, False

    def _sample_gwrc_depth(
        self,
        run: DemoRun,
        gx0: int,
        gy0: int,
        nx: int,
        ny: int,
        wet: np.ndarray,
    ) -> tuple[np.ndarray | None, dict[str, Any]]:
        cache = self._load_depth_cache(run)
        depth = np.full((ny, nx), np.nan, dtype=np.float64)
        missing_points: list[tuple[int, int, float, float]] = []
        cache_hits = 0
        for jj in range(ny):
            for ii in range(nx):
                if not wet[jj, ii]:
                    continue
                gx = gx0 + ii
                gy = gy0 + jj
                key = f"{gx},{gy}"
                if key in cache:
                    value = cache[key]
                    if value is not None:
                        depth[jj, ii] = value
                        cache_hits += 1
                    continue
                missing_points.append(
                    (
                        gx,
                        gy,
                        run.site.x0 + (gx + 0.5) * DETAIL_CELL_SIZE_M,
                        run.site.y0 + (gy + 0.5) * DETAIL_CELL_SIZE_M,
                    )
                )

        live_samples = 0
        fetched = 0
        if (
            missing_points
            and self._enable_depth_fetch
            and self._depth_config is not None
        ):
            raster = self._depth_config.get("depth_raster") or {}
            identify_url = raster.get("identify_url")
            if identify_url and "extent" in raster:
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
                            missing_points,
                        )
                    )
                added_any = False
                for key, value, ok in results:
                    if not ok:
                        continue
                    cache[key] = value
                    added_any = True
                    fetched += 1
                    if value is not None:
                        live_samples += 1
                if added_any:
                    self._save_depth_cache(run)
                for jj in range(ny):
                    for ii in range(nx):
                        if not wet[jj, ii] or np.isfinite(depth[jj, ii]):
                            continue
                        value = cache.get(f"{gx0 + ii},{gy0 + jj}")
                        if value is not None:
                            depth[jj, ii] = value

        if not cache and fetched == 0:
            return None, {
                "source": "unavailable",
                "cache_hits": 0,
                "live_samples": 0,
            }
        sampled = int((np.isfinite(depth) & wet).sum())
        return depth, {
            "source": "gwrc_depth_raster",
            "cache_hits": cache_hits,
            "live_samples": live_samples,
            "sampled_cells": sampled,
        }

    def _local_depth(
        self,
        run: DemoRun,
        gx0: int,
        gy0: int,
        nx: int,
        ny: int,
        wet: np.ndarray,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        x0 = run.site.x0 + gx0 * DETAIL_CELL_SIZE_M
        y0 = run.site.y0 + gy0 * DETAIL_CELL_SIZE_M
        parent_local = self._parent_local_depth(
            run,
            x0=x0,
            y0=y0,
            dx=DETAIL_CELL_SIZE_M,
            dy=DETAIL_CELL_SIZE_M,
            nx=nx,
            ny=ny,
        )
        raster_depth, raster_meta = self._sample_gwrc_depth(
            run, gx0, gy0, nx, ny, wet
        )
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
                source = "gwrc_depth_raster"
            else:
                source = "gwrc_depth_raster+parent_fallback"
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return depth, {
            "source": source,
            "raster_cache_hits": int(raster_meta.get("cache_hits", 0)),
            "raster_live_samples": int(raster_meta.get("live_samples", 0)),
            "raster_sampled_cells": sampled_cells,
            "parent_filled_cells": missing_cells,
        }

    # ------------------------------------------------------------------ main
    def _validate_detail_request(
        self,
        run: DemoRun,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int,
    ) -> tuple[int, int, int]:
        total_nx, total_ny = self._detail_grid_shape(run)
        if not (
            0 <= gx0 < gx1 <= total_nx and 0 <= gy0 < gy1 <= total_ny
        ):
            raise InvalidQueryError(
                f"Detail area must be within the 10 m grid 0..{total_nx} x 0..{total_ny}"
            )
        if not 0 <= time_index < len(run.times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(run.times) - 1}"
            )
        nx = gx1 - gx0
        ny = gy1 - gy0
        cell_count = nx * ny
        if cell_count > MAX_DETAIL_CELLS:
            raise InvalidQueryError(
                f"Detail area too large: {nx} x {ny} = {cell_count} cells "
                f"(max {MAX_DETAIL_CELLS})"
            )
        return nx, ny, cell_count

    @staticmethod
    def _detail_cache_key(
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int,
    ) -> str:
        return (
            f"{run_id}:v{DETAIL_VERSION}:"
            f"gx{gx0}-{gx1}:gy{gy0}-{gy1}:t{time_index}"
        )

    def _detail_cache_path(
        self,
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int,
    ) -> Path:
        return (
            self._cache_dir
            / run_id
            / f"gx{gx0}-{gx1}-gy{gy0}-{gy1}-t{time_index}-v{DETAIL_VERSION}.json"
        )

    def _prefetch_worker(self) -> None:
        while True:
            with self._prefetch_cond:
                while self._prefetch_latest is None:
                    self._prefetch_cond.wait()
                request = self._prefetch_latest
                self._prefetch_latest = None
            if request is None:
                continue
            run_id, gx0, gy0, gx1, gy1, time_index = request
            try:
                self.run(
                    run_id,
                    gx0=gx0,
                    gy0=gy0,
                    gx1=gx1,
                    gy1=gy1,
                    time_index=time_index,
                )
            except Exception:
                # Prefetch is opportunistic: dry/rock areas and fetch failures
                # are retried only if the user explicitly requests detail later.
                pass

    def prefetch(
        self,
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int = 0,
    ) -> dict[str, Any]:
        """Queue a background 10 m detail run for the current viewport area.

        The same in-memory/disk cache as :meth:`run` is used. Only the latest
        queued request is kept so panning quickly does not build a backlog.
        """
        run = self._get_run(run_id)
        self._validate_detail_request(
            run,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
        )
        cache_key = self._detail_cache_key(
            run_id,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
        )
        cache_path = self._detail_cache_path(
            run_id,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
        )
        if cache_key in self._memory_cache or cache_path.exists():
            return {"status": "cached", "key": cache_key}
        with self._prefetch_cond:
            self._prefetch_latest = (run_id, gx0, gy0, gx1, gy1, time_index)
            if self._prefetch_thread is None or not self._prefetch_thread.is_alive():
                self._prefetch_thread = threading.Thread(
                    target=self._prefetch_worker,
                    name="fishmap-detail-prefetch",
                    daemon=True,
                )
                self._prefetch_thread.start()
            self._prefetch_cond.notify()
        return {"status": "queued", "key": cache_key}

    def run(
        self,
        run_id: str,
        *,
        gx0: int,
        gy0: int,
        gx1: int,
        gy1: int,
        time_index: int = 0,
    ) -> dict[str, Any]:
        run = self._get_run(run_id)
        grid = run.site
        nx, ny, cell_count = self._validate_detail_request(
            run,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
        )

        cache_key = self._detail_cache_key(
            run_id,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
        )
        cached = self._memory_cache.get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

        cache_path = self._detail_cache_path(
            run_id,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            time_index=time_index,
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
            wet0 = self._local_wet_mask(run, gx0, gy0, nx, ny)
            if not wet0.any():
                raise InvalidQueryError(
                    "Selected area contains no open water at 10 m resolution"
                )
            depth0, depth_meta = self._local_depth(
                run, gx0, gy0, nx, ny, wet0
            )
            hires_water = self._hires_water_mask(run)
            rock_fraction, rock_image, rock_meta = detect_rocks(
                run,
                gx0=gx0,
                gy0=gy0,
                gx1=gx1,
                gy1=gy1,
                hires_water=hires_water,
                enable_fetch=self._enable_aerial_fetch,
            )
            rock_fraction = np.asarray(rock_fraction, dtype=np.float64)
            rock_blocked = wet0 & (rock_fraction >= ROCK_BLOCK_THRESHOLD)
            wet_for_sim = wet0 & ~rock_blocked
            if not wet_for_sim.any():
                raise InvalidQueryError(
                    "All open water in the selected area was classified as rock/obstacle; try another area"
                )
            roughness = np.zeros_like(rock_fraction)
            rough_mask = wet_for_sim & (rock_fraction >= ROCK_ROUGHNESS_MIN)
            roughness[rough_mask] = np.minimum(
                1.0,
                np.sqrt(np.clip(rock_fraction[rough_mask] / ROCK_BLOCK_THRESHOLD, 0.0, 1.0)),
            )
            # Estimated local bed: chart depth with a conservative rock rise in
            # partially rocky cells; blocked rock cells are emergent obstacles.
            rock_rise = np.zeros_like(depth0)
            rock_rise[rough_mask] = np.minimum(
                3.0,
                depth0[rough_mask] * 0.25 * roughness[rough_mask],
            )
            rock_rise[rock_blocked] = depth0[rock_blocked]
            shoreline_parts, shoreline_meta = estimate_shoreline_bed_poc(
                run,
                gx0=gx0,
                gy0=gy0,
                gx1=gx1,
                gy1=gy1,
                chart_depth=depth0,
                chart_water=wet0,
                rock_fraction=rock_fraction,
                rock_blocked=rock_blocked,
                rock_rise=rock_rise,
                hires_water=hires_water,
                enable_fetch=self._enable_aerial_fetch,
            )
            bed_depth_poc = shoreline_parts["bed_depth"]
            sim_depth = np.where(
                wet_for_sim,
                np.maximum(np.nan_to_num(bed_depth_poc, nan=1.0), 1.0),
                0.0,
            )
            parent_eta, parent_u, parent_v = self._parent_arrays(run)
            local_x0 = grid.x0 + gx0 * DETAIL_CELL_SIZE_M
            local_y0 = grid.y0 + gy0 * DETAIL_CELL_SIZE_M
            params = LocalTideParameters(
                dx=DETAIL_CELL_SIZE_M, dy=DETAIL_CELL_SIZE_M
            )
            try:
                sim = simulate_local_tide_3d(
                    wet=wet_for_sim,
                    depth=sim_depth,
                    params=params,
                    parent_eta=parent_eta,
                    parent_u=parent_u,
                    parent_v=parent_v,
                    parent_times=run.times,
                    parent_grid=grid,
                    local_x0=local_x0,
                    local_y0=local_y0,
                    target_time_index=time_index,
                    roughness=roughness,
                )
            except ValueError as exc:
                raise InvalidQueryError(str(exc)) from exc

            wet = sim.wet
            wet_flat = wet.reshape(-1)
            rock_flat = rock_fraction.reshape(-1)
            rock_values = [round(float(value), 3) for value in rock_flat]
            rock_blocked_values = [bool(value) for value in rock_blocked.reshape(-1)]
            rock_rough_values = [
                bool(wet_flat[index] and roughness.reshape(-1)[index] > 0.0)
                for index in range(cell_count)
            ]
            chart_depth_flat = depth0.reshape(-1)
            wet0_flat = wet0.reshape(-1)
            chart_depth_values = [
                _round_or_none(
                    chart_depth_flat[index], 2, bool(wet0_flat[index])
                )
                for index in range(cell_count)
            ]
            rock_rise_values = [
                round(float(value), 2) for value in rock_rise.reshape(-1)
            ]
            bed_depth_flat = shoreline_parts["bed_depth"].reshape(-1)
            bed_elev_flat = shoreline_parts["bed_elevation"].reshape(-1)
            bed_conf_flat = shoreline_parts["confidence"].reshape(-1)
            bed_source_flat = shoreline_parts["source"].reshape(-1)
            bed_depth_values = [
                _round_or_none(bed_depth_flat[index], 2, bool(wet0_flat[index]))
                for index in range(cell_count)
            ]
            bed_elevation_values = [
                _round_or_none(bed_elev_flat[index], 2, bool(wet0_flat[index]))
                for index in range(cell_count)
            ]
            bed_confidence_values = [
                _round_or_none(bed_conf_flat[index], 3, bool(wet0_flat[index]))
                for index in range(cell_count)
            ]
            bed_source_values = [
                str(bed_source_flat[index]) if bool(wet0_flat[index]) else None
                for index in range(cell_count)
            ]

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
                    [
                        _round_or_none(ku[index], 6, bool(wet_flat[index]))
                        for index in range(cell_count)
                    ]
                )
                layer_v.append(
                    [
                        _round_or_none(kv[index], 6, bool(wet_flat[index]))
                        for index in range(cell_count)
                    ]
                )
                layer_speed.append(
                    [
                        _round_or_none(ks[index], 6, bool(wet_flat[index]))
                        for index in range(cell_count)
                    ]
                )

            u_mean = np.mean(sim.u, axis=0)
            v_mean = np.mean(sim.v, axis=0)
            depth_avg_speed = np.where(wet, np.hypot(u_mean, v_mean), 0.0)
            speed_flat = depth_avg_speed.reshape(-1)
            u_flat = u_mean.reshape(-1)
            v_flat = v_mean.reshape(-1)
            depth_flat = sim.depth.reshape(-1)
            speed_values = [
                _round_or_none(speed_flat[index], 6, bool(wet_flat[index]))
                for index in range(cell_count)
            ]
            values_depth = [
                _round_or_none(depth_flat[index], 2, bool(wet_flat[index]))
                for index in range(cell_count)
            ]
            u_values = [
                _round_or_none(u_flat[index], 6, bool(wet_flat[index]))
                for index in range(cell_count)
            ]
            v_values = [
                _round_or_none(v_flat[index], 6, bool(wet_flat[index]))
                for index in range(cell_count)
            ]
            wet_speed = depth_avg_speed[wet]
            wet_depth = sim.depth[wet]
            surface_speed = sim.speed[0][wet]
            bottom_speed = sim.speed[-1][wet]
            shear = np.hypot(sim.u[0] - sim.u[-1], sim.v[0] - sim.v[-1])
            max_shear = shear[wet]
            center_x = local_x0 + 0.5 * nx * DETAIL_CELL_SIZE_M
            center_y = local_y0 + 0.5 * ny * DETAIL_CELL_SIZE_M
            parent_u_at_center = _sample_parent_scalar(
                parent_u[time_index], center_x, center_y, run
            )
            parent_v_at_center = _sample_parent_scalar(
                parent_v[time_index], center_x, center_y, run
            )
            runtime = time.perf_counter() - started

            payload: dict[str, Any] = {
                "run_id": run.run_id,
                "site_id": grid.site_id,
                "mode": run.scenario.mode,
                "detail": True,
                "detail_version": DETAIL_VERSION,
                "variable": "current_speed",
                "label": "10 m detail depth-avg current speed",
                "unit": "m/s",
                "value_range": [0.0, 0.5],
                "time": run.times[time_index].isoformat(),
                "time_index": time_index,
                "gx0": gx0,
                "gy0": gy0,
                "gx1": gx1,
                "gy1": gy1,
                "nx": nx,
                "ny": ny,
                "dx": DETAIL_CELL_SIZE_M,
                "dy": DETAIL_CELL_SIZE_M,
                "x0": local_x0,
                "y0": local_y0,
                "nztm_bounds": [
                    local_x0,
                    local_y0,
                    local_x0 + nx * DETAIL_CELL_SIZE_M,
                    local_y0 + ny * DETAIL_CELL_SIZE_M,
                ],
                "values": speed_values,
                "mask": [bool(item) for item in wet_flat],
                "depth": values_depth,
                "chart_depth": chart_depth_values,
                "bed_depth": bed_depth_values,
                "bed_elevation_m": bed_elevation_values,
                "bed_confidence": bed_confidence_values,
                "bed_source": bed_source_values,
                "bed_depth_image": shoreline_parts.get("bed_depth_image"),
                "bed_depth_image_scale_m": shoreline_parts.get(
                    "bed_depth_image_scale_m", 40.0
                ),
                "rock_rise": rock_rise_values,
                "vectors": {"u": u_values, "v": v_values},
                "layers": {
                    "n_sigma": nz,
                    "sigma": layer_sigma,
                    "u": layer_u,
                    "v": layer_v,
                    "speed": layer_speed,
                },
                "rock_fraction": rock_values,
                "rock_blocked": rock_blocked_values,
                "rock_rough": rock_rough_values,
                "rock_image": rock_image,
                "stats": {
                    "grid_cells": cell_count,
                    "wet_cells": int(wet.sum()),
                    "dry_cells": int((~wet).sum()),
                    "n_sigma": nz,
                    "rock_cells": int(
                        (wet0 & (rock_fraction >= 0.02)).sum()
                    ),
                    "rock_blocked_cells": int(rock_blocked.sum()),
                    "rock_rough_cells": int(
                        (wet & (roughness > 0.0)).sum()
                    ),
                    "rock_max_fraction": (
                        round(float(rock_fraction[wet0].max()), 3)
                        if wet0.any()
                        else 0.0
                    ),
                    "rock_rise_max_m": (
                        round(float(rock_rise[wet0].max()), 2)
                        if wet0.any()
                        else 0.0
                    ),
                    "bed_confidence_mean": shoreline_meta.get(
                        "mean_confidence", 0.0
                    ),
                    "bed_optical_cells": shoreline_meta.get(
                        "blended_cells", 0
                    ),
                    "bed_chart_cells": shoreline_meta.get(
                        "chart_only_cells", 0
                    ),
                    "bed_rock_raised_cells": shoreline_meta.get(
                        "rock_raised_cells", 0
                    ),
                    "bed_rock_obstacle_cells": shoreline_meta.get(
                        "rock_obstacle_cells", 0
                    ),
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
                    "speed_surface_mean_cm_s": (
                        round(float(surface_speed.mean()) * 100.0, 3)
                        if surface_speed.size
                        else 0.0
                    ),
                    "speed_bottom_mean_cm_s": (
                        round(float(bottom_speed.mean()) * 100.0, 3)
                        if bottom_speed.size
                        else 0.0
                    ),
                    "max_shear_cm_s": (
                        round(float(max_shear.max()) * 100.0, 3)
                        if max_shear.size
                        else 0.0
                    ),
                    "depth_min_m": (
                        round(float(wet_depth.min()), 2) if wet_depth.size else 0.0
                    ),
                    "depth_max_m": (
                        round(float(wet_depth.max()), 2) if wet_depth.size else 0.0
                    ),
                    "parent_speed_cm_s": round(
                        math.hypot(parent_u_at_center, parent_v_at_center) * 100.0,
                        3,
                    ),
                    "parent_u_cm_s": round(parent_u_at_center * 100.0, 3),
                    "parent_v_cm_s": round(parent_v_at_center * 100.0, 3),
                },
                "diagnostics": {
                    **sim.diagnostics,
                    "runtime_seconds": round(runtime, 3),
                    "cell_size_m": DETAIL_CELL_SIZE_M,
                    "mask_source": (
                        "LINZ Topographic hires coastline"
                        if self._hires_water_mask(run) is not None
                        else "parent grid mask"
                    ),
                    "bed_model": (
                        "POC shoreline bed: chart/GWRC depth + aerial optical shallow "
                        "depth proxy (locally calibrated log-depth regression blended "
                        "only where chart confidence is low) + rock rise/obstacles"
                    ),
                    "shoreline_bed": shoreline_meta,
                    "depth": depth_meta,
                    "rocks": rock_meta,
                    "rock_block_threshold": ROCK_BLOCK_THRESHOLD,
                    "rock_roughness_min": ROCK_ROUGHNESS_MIN,
                    "parent_forcing": (
                        "parent elevation on boundary cells + nudged parent velocity on "
                        "boundary-adjacent faces (same across sigma layers, 30 s relax); "
                        "dry parent cells filled from nearest wet cell; linear "
                        "interpolation between parent output times"
                    ),
                    "limitations": [
                        "one-way nested prototype: local box does not feed back to parent",
                        "3D is hydrostatic barotropic sigma-layer flow; no wind, waves, stratification, wetting/drying or structures",
                        "vertical mixing is simple constant eddy viscosity; not calibrated",
                        "shoreline bed POC: chart depth is unreliable close to shore; optical depth blend is local/weak and rock rise is estimated, not surveyed",
                        "rock/reef obstacles are a colour/texture heuristic from LINZ aerial imagery; may confuse foam, kelp, boats, shadows or shallow sediment",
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
