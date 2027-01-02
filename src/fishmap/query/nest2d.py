"""On-demand nested 2D shallow-water simulation for the current map view.

The hierarchy is one-way: the NZ surrounding-seas macro run (Level 0) forces
a dynamic regional/coastal/local 2D box; each finer box is forced by its parent
2D box. Grids are centred on the viewport, snapped to their cell-size lattice,
and cached per grid/time on disk under ``data/cache/nest2d``.

Only 2D depth-averaged flow is produced here. The 10 m 3D sigma-layer detail
solver remains an explicit user-selected box operation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw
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
from fishmap.hydro.regimes import (
    MODEL_LABELS,
    RegimeClassification,
    classify_regime,
    solve_regime_flow,
)
from fishmap.hydro.windwave import WindWaveForcing
from fishmap.hydro.synthetic import HydroState
from fishmap.pipeline.demo import DemoRun, get_available_runs, get_demo_run
from fishmap.providers.aerial_mask import rasterize_grid_aerial_mask
from fishmap.providers.coastline import rasterize_grid_land
from fishmap.providers.macro import load_macro_grid, sample_macro_series
from fishmap.query.service import InvalidQueryError, NotFoundError, QueryService

NEST2D_VERSION = 30
NEST_CELLS = 96
VIEWPORT_PAN_MARGIN_CELLS = 8
VIEWPORT_MAX_SIDE_CELLS = 384
AERIAL_MASK_MAX_DX = 250.0
SIM_BUFFER_CELLS = 24
SIM_MASK_SIZE = 1536
NEST_TIMEZONE = "Pacific/Auckland"

# Cell sizes are doubled (or 2.5x) as we step down the hierarchy. The viewer
# picks a level from zoom; panning recentres the same level on the new view.
NEST_LEVELS: tuple[dict[str, float], ...] = (
    {"level": 8, "dx": 20000.0, "zoom_min": 4.0, "zoom_max": 5.0, "nx": 60, "ny": 90},
    {"level": 9, "dx": 15000.0, "zoom_min": 5.0, "zoom_max": 6.0, "nx": 80, "ny": 120},
    {"level": 10, "dx": 10000.0, "zoom_min": 6.0, "zoom_max": 7.0, "nx": 120, "ny": 180},
    {"level": 0, "dx": 12500.0, "zoom_min": 7.0, "zoom_max": 8.0},
    {"level": 1, "dx": 7000.0, "zoom_min": 8.0, "zoom_max": 9.0},
    {"level": 2, "dx": 4000.0, "zoom_min": 9.0, "zoom_max": 10.0},
    {"level": 3, "dx": 2000.0, "zoom_min": 10.0, "zoom_max": 11.0},
    {"level": 4, "dx": 1000.0, "zoom_min": 11.0, "zoom_max": 12.0},
    {"level": 5, "dx": 500.0, "zoom_min": 12.0, "zoom_max": 13.0},
    {"level": 6, "dx": 250.0, "zoom_min": 13.0, "zoom_max": 14.0},
    {"level": 7, "dx": 100.0, "zoom_min": 14.0, "zoom_max": 15.0},
    {"level": 11, "dx": 50.0, "zoom_min": 15.0, "zoom_max": 16.0},
    {"level": 12, "dx": 25.0, "zoom_min": 16.0, "zoom_max": 17.0},
    {"level": 13, "dx": 10.0, "zoom_min": 17.0, "zoom_max": 99.0},
)
# Deterministic forcing hierarchy: every finer grid samples a coarser dynamic
# grid from this table, never a fixed site run. Overview sizes (>=10 km) take
# their forcing directly from the NZ macro field.
_PARENT_DX = {
    20000.0: 50000.0,
    15000.0: 50000.0,
    10000.0: 50000.0,
    12500.0: 50000.0,
    7000.0: 12500.0,
    4000.0: 12500.0,
    2000.0: 7000.0,
    1000.0: 4000.0,
    500.0: 2000.0,
    250.0: 1000.0,
    100.0: 500.0,
    50.0: 250.0,
    25.0: 100.0,
    10.0: 50.0,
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
    # Current/eta before the independent wind/wave surface-drift layer.  Child
    # grids sample these fields so drift is added once at each local level,
    # not accumulated through the nested parent chain.
    base_u: np.ndarray | None = None
    base_v: np.ndarray | None = None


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
        self._frame_lock = threading.RLock()
        self._client_masks: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._client_frames: OrderedDict[tuple[str, str, str], NestFrame] = OrderedDict()
        self._mask_inflight: dict[
            str, tuple[threading.Event, dict[str, Any]]
        ] = {}
        self._times: list[datetime] | None = None
        self._macro_cache: dict[str, Any] | None = None
        self._sources: list[dict[str, Any]] | None = None
        self._species: list[SpeciesSpec] | None = None
        self._ne_polygons: list[Any] | None = None
        self._geometry_cache: OrderedDict[str, tuple[np.ndarray, np.ndarray]] = OrderedDict()
        self._grid_mask_cache: OrderedDict[str, tuple[np.ndarray, np.ndarray, str]] = OrderedDict()
        self._tide_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._macro_product: dict[str, Any] | None = None
        self._windwave = WindWaveForcing()
        self._regime_context_cache: OrderedDict[str, RegimeClassification | None] = OrderedDict()
        self._zone_context_cache: OrderedDict[str, RegimeClassification | None] = OrderedDict()
        self._harbour_zone_cache: OrderedDict[str, np.ndarray] = OrderedDict()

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

    def _static_sources(self) -> list[dict[str, Any]]:
        if self._sources is not None:
            return self._sources
        sources: list[dict[str, Any]] = []
        for run in get_available_runs():
            if run.site.site_id == "nz-macro":
                continue
            if run.water_mask is None and run.depth is None:
                continue
            hires_water = None
            hires_integral = None
            hires_path = run.water_mask_hires_path
            if hires_path is not None and hires_path.exists():
                try:
                    image = Image.open(hires_path).convert("L")
                    hires_water = np.asarray(image) > 127  # north-up
                    hires_integral = Nest2DService._integral_image(hires_water)
                except Exception:
                    hires_water = None
                    hires_integral = None
            sources.append(
                {
                    "grid": run.site,
                    "wet": run.water_mask,
                    "depth": run.depth,
                    "hires_water": hires_water,
                    "hires_integral": hires_integral,
                }
            )
        sources.sort(key=lambda item: item["grid"].dx)
        self._sources = sources
        return sources

    def _ne_land_polygons(self) -> list[list[list[tuple[float, float]]]]:
        if self._ne_polygons is not None:
            return self._ne_polygons
        path = REPO_ROOT / "data" / "raw" / "coastline" / "ne_10m_land_nz.geojson"
        polygons: list[list[list[tuple[float, float]]]] = []
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                for feature in payload.get("features", []):
                    geometry = feature.get("geometry", {})
                    gtype = geometry.get("type")
                    coords = geometry.get("coordinates", [])
                    if gtype == "Polygon":
                        polys = [coords]
                    elif gtype == "MultiPolygon":
                        polys = coords
                    else:
                        continue
                    for rings in polys:
                        if not rings:
                            continue
                        converted = []
                        for ring in rings:
                            converted.append(
                                [(float(lon), float(lat)) for lon, lat in ring]
                            )
                        polygons.append(converted)
            except Exception:
                polygons = []
        self._ne_polygons = polygons
        return polygons

    def _render_global_land(
        self,
        grid: GridSpec,
        width: int,
        height: int,
    ) -> np.ndarray:
        """Rasterize Natural Earth NZ land polygons in grid NZTM pixels (north-up)."""
        image = Image.new("L", (width, height), 0)
        polygons = self._ne_land_polygons()
        if not polygons:
            return np.zeros((height, width), dtype=bool)
        x_min, y_min, x_max, y_max = grid.bounds
        draw = ImageDraw.Draw(image)

        def to_px(lon: float, lat: float) -> tuple[float, float]:
            x, y = wgs84_to_nztm2000(lat, lon)
            px = (x - x_min) / max(x_max - x_min, 1e-9) * width
            py = (y_max - y) / max(y_max - y_min, 1e-9) * height
            return px, py

        for rings in polygons:
            if not rings:
                continue
            exterior = [to_px(lon, lat) for lon, lat in rings[0]]
            if len(exterior) >= 3:
                draw.polygon(exterior, fill=255)
            for hole in rings[1:]:
                hole_px = [to_px(lon, lat) for lon, lat in hole]
                if len(hole_px) >= 3:
                    draw.polygon(hole_px, fill=0)
        return np.asarray(image) > 127

    def _global_wet_mask(self, grid: GridSpec, width: int = 512, height: int = 512) -> np.ndarray:
        land_img = self._render_global_land(grid, width, height)
        x_min, y_min, x_max, y_max = grid.bounds
        offsets = (-0.3, 0.0, 0.3) if grid.dx >= 500.0 else (0.0,)
        wet = np.zeros((grid.ny, grid.nx), dtype=bool)
        H, W = land_img.shape
        for j in range(grid.ny):
            y_center = grid.y0 + (j + 0.5) * grid.dy
            for i in range(grid.nx):
                x_center = grid.x0 + (i + 0.5) * grid.dx
                water_hits = 0
                total = 0
                for oy in offsets:
                    y = y_center + oy * grid.dy
                    for ox in offsets:
                        x = x_center + ox * grid.dx
                        px = int(np.clip((x - x_min) / max(x_max - x_min, 1e-9) * W, 0, W - 1))
                        py = int(np.clip((y_max - y) / max(y_max - y_min, 1e-9) * H, 0, H - 1))
                        if not land_img[py, px]:
                            water_hits += 1
                        total += 1
                wet[j, i] = water_hits / max(total, 1) >= 0.5
        return wet

    @staticmethod
    def _hires_water_fraction(
        source: dict[str, Any],
        x0: float,
        x1: float,
        y0: float,
        y1: float,
    ) -> float | None:
        hires = source.get("hires_water")
        integral = source.get("hires_integral")
        if hires is None or integral is None:
            return None
        src_grid = source["grid"]
        sx0, sy0, sx1, sy1 = src_grid.bounds
        # Require the full child cell footprint to be inside this source.
        if x0 < sx0 or x1 > sx1 or y0 < sy0 or y1 > sy1:
            return None
        height, width = hires.shape
        c0 = (x0 - sx0) / (sx1 - sx0) * width
        c1 = (x1 - sx0) / (sx1 - sx0) * width
        # Image rows are north-up: y=sy1 -> row 0.
        r0 = (sy1 - y1) / (sy1 - sy0) * height
        r1 = (sy1 - y0) / (sy1 - sy0) * height
        ia0 = max(0, min(width, int(math.floor(c0 + 1e-9))))
        ia1 = max(ia0 + 1, min(width, int(math.ceil(c1 - 1e-9))))
        ja0 = max(0, min(height, int(math.floor(r0 + 1e-9))))
        ja1 = max(ja0 + 1, min(height, int(math.ceil(r1 - 1e-9))))
        total = (ia1 - ia0) * (ja1 - ja0)
        if total <= 0:
            return None
        s = (
            int(integral[ja1, ia1])
            - int(integral[ja0, ia1])
            - int(integral[ja1, ia0])
            + int(integral[ja0, ia0])
        )
        return s / total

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

    @staticmethod
    def _viewport_grid_cells(
        *,
        lat: float,
        zoom: float,
        dx: float,
        viewport_width: float,
        viewport_height: float,
        max_nx: int,
        max_ny: int,
    ) -> tuple[int, int]:
        """Return display-grid cells needed to cover the browser viewport.

        Leaflet CSS pixels are WebMercator pixels; one pixel spans
        ``world_circumference * cos(lat) / (256 * 2**zoom)`` metres.  The
        grid keeps the legacy 96-cell minimum, expands to cover the whole
        viewport, and adds a pan margin so a short drag does not immediately
        require a new simulation grid.  The simulation-domain buffer (24
        cells per side) is still added separately on top of this display grid.
        """
        lat_clamped = max(-85.05, min(85.05, float(lat)))
        m_per_px = (
            40075016.686
            * math.cos(math.radians(lat_clamped))
            / (256.0 * (2.0 ** float(zoom)))
        )
        pad = 2 * VIEWPORT_PAN_MARGIN_CELLS + 1
        required_nx = int(
            math.ceil(viewport_width * m_per_px / dx - 1e-6)
        ) + pad
        required_ny = int(
            math.ceil(viewport_height * m_per_px / dx - 1e-6)
        ) + pad
        nx = max(NEST_CELLS, required_nx)
        ny = max(NEST_CELLS, required_ny)
        nx = min(nx, VIEWPORT_MAX_SIDE_CELLS, max(NEST_CELLS, int(max_nx)))
        ny = min(ny, VIEWPORT_MAX_SIDE_CELLS, max(NEST_CELLS, int(max_ny)))
        return int(nx), int(ny)

    def _grid_for_view(
        self,
        lat: float,
        lon: float,
        zoom: float,
        *,
        viewport_width: float | None = None,
        viewport_height: float | None = None,
    ) -> tuple[GridSpec, dict[str, float]]:
        level = self._level_for_zoom(zoom)
        dx = float(level["dx"])
        fixed_overview = (
            "nx" in level
            or "ny" in level
            or dx >= 10000.0
        )
        nx = int(level.get("nx", NEST_CELLS))
        ny = int(level.get("ny", NEST_CELLS))
        macro = self._macro_run().site
        mx0, my0, mx1, my1 = macro.bounds
        if (viewport_width is not None) != (viewport_height is not None):
            raise InvalidQueryError(
                "viewport_width and viewport_height must be supplied together"
            )
        if viewport_width is not None and viewport_height is not None:
            if (
                not math.isfinite(float(viewport_width))
                or not math.isfinite(float(viewport_height))
                or float(viewport_width) <= 0.0
                or float(viewport_height) <= 0.0
            ):
                raise InvalidQueryError(
                    "viewport_width and viewport_height must be positive"
                )
            if not fixed_overview:
                nx, ny = self._viewport_grid_cells(
                    lat=lat,
                    zoom=zoom,
                    dx=dx,
                    viewport_width=float(viewport_width),
                    viewport_height=float(viewport_height),
                    max_nx=int(math.floor((mx1 - mx0) / dx + 1e-6)),
                    max_ny=int(math.floor((my1 - my0) / dx + 1e-6)),
                )
        if nx * dx >= (mx1 - mx0) - 1.0 and ny * dx >= (my1 - my0) - 1.0:
            # Coarse overview levels: cover the NZ macro domain directly so
            # the grid stays inside the valid NZTM / longitude range.
            x0 = mx0
            y0 = my0
        else:
            cx, cy = wgs84_to_nztm2000(lat, lon)
            x0 = round((cx - 0.5 * nx * dx) / dx) * dx
            y0 = round((cy - 0.5 * ny * dx) / dx) * dx
            width = nx * dx
            height = ny * dx
            x0 = min(max(x0, mx0), max(mx0, mx1 - width))
            y0 = min(max(y0, my0), max(my0, my1 - height))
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
        # Keep parent solve grids bounded, but allow enough cells to cover a
        # large viewport-adaptive child domain.
        n = min(128, n)
        cx = child.x0 + 0.5 * span_x
        cy = child.y0 + 0.5 * span_y
        x0 = round((cx - 0.5 * n * parent_dx) / parent_dx) * parent_dx
        y0 = round((cy - 0.5 * n * parent_dx) / parent_dx) * parent_dx
        mx0, my0, mx1, my1 = macro.bounds
        width = n * parent_dx
        if width <= (mx1 - mx0):
            x0 = min(max(x0, mx0), mx1 - width)
        if width <= (my1 - my0):
            y0 = min(max(y0, my0), my1 - width)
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
        parent_eta = np.asarray(parent_frame.eta, dtype=np.float64).copy()
        parent_u = np.asarray(
            parent_frame.base_u
            if parent_frame.base_u is not None
            else parent_frame.u,
            dtype=np.float64,
        ).copy()
        parent_v = np.asarray(
            parent_frame.base_v
            if parent_frame.base_v is not None
            else parent_frame.v,
            dtype=np.float64,
        ).copy()
        wet = np.asarray(parent_frame.wet, dtype=bool)
        if wet.any() and not wet.all():
            indices = ndimage.distance_transform_edt(
                ~wet, return_distances=False, return_indices=True
            )
            parent_eta = parent_eta[indices[0], indices[1]]
            parent_u = parent_u[indices[0], indices[1]]
            parent_v = parent_v[indices[0], indices[1]]
        eta = ndimage.map_coordinates(
            parent_eta, coords, order=1, mode="nearest"
        )
        u = ndimage.map_coordinates(
            parent_u, coords, order=1, mode="nearest"
        )
        v = ndimage.map_coordinates(
            parent_v, coords, order=1, mode="nearest"
        )
        return (
            np.asarray(eta, dtype=np.float64),
            np.asarray(u, dtype=np.float64),
            np.asarray(v, dtype=np.float64),
        )

    # ---------------------------------------------------------- geometry/solve
    @staticmethod
    def _integral_image(mask: np.ndarray) -> np.ndarray:
        arr = np.asarray(mask, dtype=bool)
        height, width = arr.shape
        out = np.zeros((height + 1, width + 1), dtype=np.int64)
        np.cumsum(arr, axis=0, dtype=np.int64, out=out[1:, 1:])
        np.cumsum(out[1:, 1:], axis=1, out=out[1:, 1:])
        return out

    @staticmethod
    def _fraction_from_integral(
        integral: np.ndarray,
        grid: GridSpec,
        x0: float,
        x1: float,
        y0: float,
        y1: float,
    ) -> float:
        height, width = integral.shape[0] - 1, integral.shape[1] - 1
        gx0, gy0, gx1, gy1 = grid.bounds
        c0 = (x0 - gx0) / max(gx1 - gx0, 1e-9) * width
        c1 = (x1 - gx0) / max(gx1 - gx0, 1e-9) * width
        # integral/image is north-up: y=gy1 -> row 0.
        r0 = (gy1 - y1) / max(gy1 - gy0, 1e-9) * height
        r1 = (gy1 - y0) / max(gy1 - gy0, 1e-9) * height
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

    @staticmethod
    def _fraction_array_from_integral(
        integral: np.ndarray,
        grid: GridSpec,
    ) -> np.ndarray:
        """Vectorized cell water fraction over the whole grid."""
        height, width = integral.shape[0] - 1, integral.shape[1] - 1
        gx0, gy0, gx1, gy1 = grid.bounds
        span_x = max(gx1 - gx0, 1e-9)
        span_y = max(gy1 - gy0, 1e-9)
        x0 = gx0 + np.arange(grid.nx, dtype=np.float64) * grid.dx
        x1 = x0 + grid.dx
        y0 = gy0 + np.arange(grid.ny, dtype=np.float64) * grid.dy
        y1 = y0 + grid.dy
        c0 = (x0 - gx0) / span_x * width
        c1 = (x1 - gx0) / span_x * width
        r0 = (gy1 - y1) / span_y * height
        r1 = (gy1 - y0) / span_y * height
        ia0 = np.clip(
            np.floor(c0 + 1e-9).astype(np.int64), 0, width
        )
        ia1 = np.maximum(
            ia0 + 1,
            np.clip(np.ceil(c1 - 1e-9).astype(np.int64), 0, width),
        )
        ja0 = np.clip(
            np.floor(r0 + 1e-9).astype(np.int64), 0, height
        )
        ja1 = np.maximum(
            ja0 + 1,
            np.clip(np.ceil(r1 - 1e-9).astype(np.int64), 0, height),
        )
        total = (ia1 - ia0)[None, :] * (ja1 - ja0)[:, None]
        s = (
            integral[ja1[:, None], ia1[None, :]]
            - integral[ja0[:, None], ia1[None, :]]
            - integral[ja1[:, None], ia0[None, :]]
            + integral[ja0[:, None], ia0[None, :]]
        )
        out = np.zeros((grid.ny, grid.nx), dtype=np.float64)
        np.divide(s, total, out=out, where=total > 0)
        return out

    def _grid_coastline_mask(
        self, grid: GridSpec, *, size: int = 1024
    ) -> tuple[np.ndarray, np.ndarray, str]:
        key = f"{self._grid_key(grid)}:{size}"
        with self._lock:
            cached = self._grid_mask_cache.get(key)
            if cached is not None:
                self._grid_mask_cache.move_to_end(key)
                return cached
            task = self._mask_inflight.get(key)
            if task is None:
                event = threading.Event()
                state: dict[str, Any] = {}
                self._mask_inflight[key] = (event, state)
                owner = True
            else:
                event, state = task
                owner = False
        if not owner:
            event.wait()
            with self._lock:
                cached = self._grid_mask_cache.get(key)
                if cached is not None:
                    self._grid_mask_cache.move_to_end(key)
                    return cached
                error = state.get("error")
            if error is not None:
                raise error
            return self._grid_coastline_mask(grid, size=size)

        try:
            water = None
            source = "natural_earth_10m"
            if grid.dx <= AERIAL_MASK_MAX_DX:
                try:
                    aerial = rasterize_grid_aerial_mask(
                        grid,
                        prior_water=None,
                        size=size,
                        cache_version=f"v{NEST2D_VERSION}",
                    )
                except Exception:
                    aerial = None
                if aerial is not None:
                    water, aerial_meta = aerial
                    aerial_source = aerial_meta.get(
                        "source", "linz_aerial_classified"
                    )
                    zoom = aerial_meta.get("zoom")
                    source = (
                        f"{aerial_source}_z{zoom}"
                        if zoom is not None
                        else aerial_source
                    )
            if water is None:
                land = None
                try:
                    land = rasterize_grid_land(
                        grid, size=size, cache_version=f"v{NEST2D_VERSION}"
                    )
                    if land is not None:
                        source = "linz_topo_ondemand"
                except Exception:
                    land = None
                if land is None:
                    land = self._render_global_land(grid, size, size)
                water = ~land
            integral = self._integral_image(water)
            result = (water, integral, source)
            with self._lock:
                self._grid_mask_cache[key] = result
                self._grid_mask_cache.move_to_end(key)
                while len(self._grid_mask_cache) > 32:
                    self._grid_mask_cache.popitem(last=False)
                self._mask_inflight.pop(key, None)
                event.set()
            return result
        except BaseException as exc:
            with self._lock:
                state["error"] = exc
                self._mask_inflight.pop(key, None)
                event.set()
            raise

    @staticmethod
    def _parent_depth_field(
        grid: GridSpec,
        parent_frame: NestFrame | None,
    ) -> np.ndarray:
        if parent_frame is None:
            return np.full((grid.ny, grid.nx), 20.0, dtype=np.float64)
        pgrid = parent_frame.grid
        arr = np.asarray(parent_frame.depth, dtype=np.float64).copy()
        valid = parent_frame.wet & np.isfinite(arr) & (arr > 0.0)
        if valid.any() and not valid.all():
            idx = ndimage.distance_transform_edt(
                ~valid, return_distances=False, return_indices=True
            )
            arr = arr[idx[0], idx[1]]
        elif not valid.any():
            arr = np.full_like(arr, 20.0)
        x = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
        y = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dy
        xx, yy = np.meshgrid(x, y)
        fx = (xx - pgrid.x0) / pgrid.dx - 0.5
        fy = (yy - pgrid.y0) / pgrid.dy - 0.5
        sampled = ndimage.map_coordinates(
            arr, np.array([fy, fx]), order=1, mode="nearest"
        )
        sampled = np.where(np.isfinite(sampled) & (sampled > 0.0), sampled, 20.0)
        return np.asarray(sampled, dtype=np.float64)

    def _geometry_from_parent(
        self,
        grid: GridSpec,
        parent_frame: NestFrame | None,
        *,
        mask_size: int = 1024,
        client_wet: np.ndarray | None = None,
        client_mask_hash: str | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        key = f"{self._grid_key(grid)}:{mask_size}"
        if client_wet is not None:
            key = f"{key}:client:{client_mask_hash or ''}"
        with self._lock:
            cached = self._geometry_cache.get(key)
            if cached is not None:
                self._geometry_cache.move_to_end(key)
                return cached[0].copy(), cached[1].copy()
        wet = np.zeros((grid.ny, grid.nx), dtype=bool)
        depth = np.full((grid.ny, grid.nx), np.nan, dtype=np.float64)
        sources = self._static_sources()
        if client_wet is not None:
            wet = np.asarray(client_wet, dtype=bool)
            use_aerial_mask = True
            grid_fraction = None
        else:
            _grid_water, grid_integral, _mask_source = self._grid_coastline_mask(
                grid, size=mask_size
            )
            use_aerial_mask = _mask_source.startswith("linz_aerial")
            grid_fraction = self._fraction_array_from_integral(
                grid_integral, grid
            )
        parent_grid = parent_frame.grid if parent_frame is not None else None
        parent_depths = self._parent_depth_field(grid, parent_frame)
        if use_aerial_mask:
            # Fast vectorized path for aerial/client masks: wetness is already
            # known, and local bathymetry is feathered in per source.
            if client_wet is None:
                wet = grid_fraction >= 0.5
            valid_parent = np.isfinite(parent_depths) & (parent_depths > 0.0)
            p_depth_grid = np.where(valid_parent, parent_depths, 20.0)
            final_depth = p_depth_grid.copy()
            applied = np.zeros_like(wet, dtype=bool)
            x_centers = grid.x0 + (np.arange(grid.nx, dtype=np.float64) + 0.5) * grid.dx
            y_centers = grid.y0 + (np.arange(grid.ny, dtype=np.float64) + 0.5) * grid.dy
            xx, yy = np.meshgrid(x_centers, y_centers)
            for source in sources:
                if source["depth"] is None:
                    continue
                sg = source["grid"]
                bx0, by0, bx1, by1 = sg.bounds
                inside = (
                    wet
                    & ~applied
                    & (xx >= bx0)
                    & (xx < bx1)
                    & (yy >= by0)
                    & (yy < by1)
                )
                if not inside.any():
                    continue
                si = np.clip(
                    ((xx - sg.x0) / sg.dx).astype(np.int64), 0, sg.nx - 1
                )
                sj = np.clip(
                    ((yy - sg.y0) / sg.dy).astype(np.int64), 0, sg.ny - 1
                )
                vals = np.asarray(source["depth"], dtype=np.float64)[sj, si]
                valid = inside & np.isfinite(vals) & (vals > 0.0)
                if not valid.any():
                    continue
                edge_dist = np.minimum(
                    np.minimum(xx - bx0, bx1 - xx),
                    np.minimum(yy - by0, by1 - yy),
                )
                margin = max(6.0 * grid.dx, 200.0)
                t = np.clip(edge_dist / margin, 0.0, 1.0)
                weight = t * t * (3.0 - 2.0 * t)
                final_depth[valid] = (
                    p_depth_grid[valid] * (1.0 - weight[valid])
                    + vals[valid] * weight[valid]
                )
                applied |= valid
            depth = np.where(wet, final_depth, 0.0)
            wet_out, depth_out = wet, depth
            depth_out = np.where(
                wet_out, np.maximum(depth_out, 1.0), 0.0
            )
            if wet_out.any():
                wf = wet_out.astype(np.float64)
                num = ndimage.gaussian_filter(
                    np.where(wet_out, depth_out, 0.0), 2.0
                )
                den = ndimage.gaussian_filter(wf, 2.0)
                smooth_depth = np.divide(
                    num, den, out=depth_out.copy(), where=den > 1e-6
                )
                depth_out = np.where(
                    wet_out, np.maximum(smooth_depth, 1.0), 0.0
                )
            with self._lock:
                self._geometry_cache[key] = (
                    wet_out.copy(),
                    depth_out.copy(),
                )
                self._geometry_cache.move_to_end(key)
                while len(self._geometry_cache) > 48:
                    self._geometry_cache.popitem(last=False)
            return wet_out, depth_out
        for j in range(grid.ny):
            y0 = grid.y0 + j * grid.dy
            y1 = y0 + grid.dy
            y = y0 + 0.5 * grid.dy
            for i in range(grid.nx):
                x0 = grid.x0 + i * grid.dx
                x1 = x0 + grid.dx
                x = x0 + 0.5 * grid.dx
                cell_wet: bool | None = None
                cell_depth = float("nan")
                # 1) Finest static local source whose bounds fully contain this
                # cell and which has a high-resolution LINZ coastline mask.
                if not use_aerial_mask:
                    for source in sources:
                        frac = self._hires_water_fraction(source, x0, x1, y0, y1)
                        if frac is not None:
                            cell_wet = frac >= 0.5
                            if cell_wet:
                                src_grid = source["grid"]
                                si = int((x - src_grid.x0) / src_grid.dx)
                                sj = int((y - src_grid.y0) / src_grid.dy)
                                si = max(0, min(src_grid.nx - 1, si))
                                sj = max(0, min(src_grid.ny - 1, sj))
                                if source["depth"] is not None:
                                    cell_depth = float(source["depth"][sj, si])
                            break
                # 2) Coarse static mask only when no hires source covers the cell.
                if cell_wet is None and not use_aerial_mask:
                    for source in sources:
                        sg = source["grid"]
                        bx0, by0, bx1, by1 = sg.bounds
                        if not (bx0 <= x0 and x1 <= bx1 and by0 <= y0 and y1 <= by1):
                            continue
                        if source["wet"] is None:
                            continue
                        si = int((x - sg.x0) / sg.dx)
                        sj = int((y - sg.y0) / sg.dy)
                        si = max(0, min(sg.nx - 1, si))
                        sj = max(0, min(sg.ny - 1, sj))
                        cell_wet = bool(source["wet"][sj, si])
                        if cell_wet and source["depth"] is not None:
                            cell_depth = float(source["depth"][sj, si])
                        break
                # 3) Grid-level coastline mask (aerial at local detail levels,
                # else LINZ topo with Natural Earth fallback).
                if cell_wet is None:
                    cell_wet = bool(grid_fraction[j, i] >= 0.5)
                if cell_wet:
                    # Smooth depth: start from the continuous parent depth and
                    # feather in the finest static local bathymetry near its
                    # coverage edge. This avoids hard 20m-vs-100m steps that
                    # otherwise create artificial high-speed bands.
                    p_depth = float(parent_depths[j, i])
                    if not (np.isfinite(p_depth) and p_depth > 0.0):
                        p_depth = 20.0
                    final_depth = p_depth
                    for source in sources:
                        if source["depth"] is None:
                            continue
                        sg = source["grid"]
                        bx0, by0, bx1, by1 = sg.bounds
                        if not (bx0 <= x < bx1 and by0 <= y < by1):
                            continue
                        si = max(0, min(sg.nx - 1, int((x - sg.x0) / sg.dx)))
                        sj = max(0, min(sg.ny - 1, int((y - sg.y0) / sg.dy)))
                        val = float(source["depth"][sj, si])
                        if not (np.isfinite(val) and val > 0.0):
                            continue
                        edge_dist = min(x - bx0, bx1 - x, y - by0, by1 - y)
                        margin = max(6.0 * grid.dx, 200.0)
                        t = float(np.clip(edge_dist / margin, 0.0, 1.0))
                        weight = t * t * (3.0 - 2.0 * t)
                        final_depth = p_depth * (1.0 - weight) + val * weight
                        break
                    wet[j, i] = True
                    depth[j, i] = final_depth
                else:
                    wet[j, i] = False
                    depth[j, i] = 0.0
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        if wet.any():
            wf = wet.astype(np.float64)
            num = ndimage.gaussian_filter(np.where(wet, depth, 0.0), 2.0)
            den = ndimage.gaussian_filter(wf, 2.0)
            smooth_depth = np.divide(num, den, out=depth.copy(), where=den > 1e-6)
            depth = np.where(wet, np.maximum(smooth_depth, 1.0), 0.0)
        with self._lock:
            self._geometry_cache[key] = (wet.copy(), depth.copy())
            self._geometry_cache.move_to_end(key)
            while len(self._geometry_cache) > 48:
                self._geometry_cache.popitem(last=False)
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
                base_u = (
                    data["base_u"].astype(np.float64)
                    if "base_u" in data
                    else None
                )
                base_v = (
                    data["base_v"].astype(np.float64)
                    if "base_v" in data
                    else None
                )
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
                base_u=base_u,
                base_v=base_v,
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
        arrays = {
            "eta": frame.eta.astype(np.float32),
            "u": frame.u.astype(np.float32),
            "v": frame.v.astype(np.float32),
            "wet": frame.wet.astype(bool),
            "depth": frame.depth.astype(np.float32),
            "meta": np.array(json.dumps(frame.diagnostics, separators=(",", ":"))),
        }
        if frame.base_u is not None and frame.base_v is not None:
            arrays["base_u"] = frame.base_u.astype(np.float32)
            arrays["base_v"] = frame.base_v.astype(np.float32)
        np.savez_compressed(tmp, **arrays)
        tmp.replace(path)

    @staticmethod
    def _classify_coast(wet: np.ndarray) -> tuple[str, dict[str, Any]]:
        result = classify_regime(wet)
        return result.dominant, result.metrics

    def _context_regime(self, grid: GridSpec) -> RegimeClassification | None:
        """Classify terrain in a fixed 24 km window independent of zoom.

        A local grid can be entirely inside a harbour at high zoom and include
        the entrance plus open coast at lower zoom, so whole-grid metrics alone
        change regime between zoom levels.  Local/coastal grids (dx <= 500 m)
        therefore use a terrain classification from a fixed-size, fixed-scale
        neighbourhood centred on the view; overview/regional grids keep their
        own broad-scale classification.
        """
        context_dx = 250.0
        context_n = 96
        center_x = grid.x0 + 0.5 * grid.nx * grid.dx
        center_y = grid.y0 + 0.5 * grid.ny * grid.dy
        snapped_x = round(center_x / context_dx) * context_dx
        snapped_y = round(center_y / context_dx) * context_dx
        x0 = snapped_x - 0.5 * context_n * context_dx
        y0 = snapped_y - 0.5 * context_n * context_dx
        context = self._make_grid(
            level=6,
            dx=context_dx,
            x0=x0,
            y0=y0,
            nx=context_n,
            ny=context_n,
        )
        key = self._grid_key(context)
        with self._lock:
            cached = self._regime_context_cache.get(key)
            if cached is not None or key in self._regime_context_cache:
                self._regime_context_cache.move_to_end(key)
                return cached
        land = None
        try:
            land = rasterize_grid_land(
                context,
                size=384,
                cache_version=f"v{NEST2D_VERSION}-context",
            )
        except Exception:
            land = None
        if land is None:
            land = self._render_global_land(context, 384, 384)
        result = classify_regime(~land) if land is not None else None
        if result is not None and result.dominant != "land":
            metrics = dict(result.metrics)
            metrics["classification_context_m"] = int(context_n * context_dx)
            metrics["classification_scale"] = "fixed_context"
            result = RegimeClassification(result.dominant, metrics)
        with self._lock:
            self._regime_context_cache[key] = result
            self._regime_context_cache.move_to_end(key)
            while len(self._regime_context_cache) > 64:
                self._regime_context_cache.popitem(last=False)
        return result

    def _zone_context_regime(
        self, center_x: float, center_y: float
    ) -> RegimeClassification | None:
        """Fast 1 km / 24 km terrain classification for zone sampling."""
        context_dx = 1000.0
        context_n = 24
        snap_m = 2000.0
        snapped_x = round(center_x / snap_m) * snap_m
        snapped_y = round(center_y / snap_m) * snap_m
        context = self._make_grid(
            level=2,
            dx=context_dx,
            x0=snapped_x - 0.5 * context_n * context_dx,
            y0=snapped_y - 0.5 * context_n * context_dx,
            nx=context_n,
            ny=context_n,
        )
        key = self._grid_key(context)
        with self._lock:
            cached = self._zone_context_cache.get(key)
            if cached is not None or key in self._zone_context_cache:
                self._zone_context_cache.move_to_end(key)
                return cached
        land = None
        try:
            land = rasterize_grid_land(
                context,
                size=96,
                cache_version=f"v{NEST2D_VERSION}-zone-context",
            )
        except Exception:
            land = None
        if land is None:
            land = self._render_global_land(context, 192, 192)
        result = classify_regime(~land) if land is not None else None
        with self._lock:
            self._zone_context_cache[key] = result
            self._zone_context_cache.move_to_end(key)
            while len(self._zone_context_cache) > 96:
                self._zone_context_cache.popitem(last=False)
        return result

    def _harbour_zone_mask(
        self, sim_grid: GridSpec, wet: np.ndarray
    ) -> np.ndarray:
        """Return wet-grid cells belonging to sheltered-harbour terrain.

        Three-by-three fixed 24 km context samples across the simulated domain
        identify harbour basins even when the view centre sits at the harbour
        entrance or an open-coast headland.  Each sample centre is snapped to
        the nearest wet cell before classification so a sample over hills or
        harbour land never mislabels adjacent coastal water.  This lets the
        harbour solver run for basin cells while open-coast/ocean cells keep
        the coast regime.
        """
        wet_arr = np.asarray(wet, dtype=bool)
        wet_hash = hashlib.blake2b(
            np.packbits(wet_arr.reshape(-1), bitorder="little").tobytes(),
            digest_size=8,
        ).hexdigest()
        key = f"{self._grid_key(sim_grid)}:{wet_hash}"
        with self._lock:
            cached = self._harbour_zone_cache.get(key)
            if cached is not None:
                self._harbour_zone_cache.move_to_end(key)
                return cached.copy() & wet_arr
        x0, y0, x1, y1 = sim_grid.bounds
        fractions = (0.15, 0.5, 0.85)
        xs = np.array([x0 + f * (x1 - x0) for f in fractions], dtype=np.float64)
        ys = np.array([y0 + f * (y1 - y0) for f in fractions], dtype=np.float64)
        cell_x = sim_grid.x0 + (np.arange(sim_grid.nx) + 0.5) * sim_grid.dx
        cell_y = sim_grid.y0 + (np.arange(sim_grid.ny) + 0.5) * sim_grid.dy
        wet_pts = np.argwhere(wet_arr)
        flags = np.zeros((3, 3), dtype=bool)
        if wet_pts.size:
            wet_x = cell_x[wet_pts[:, 1]]
            wet_y = cell_y[wet_pts[:, 0]]
            for iy, cy in enumerate(ys):
                for ix, cx in enumerate(xs):
                    idx = int(
                        np.argmin((wet_x - cx) ** 2 + (wet_y - cy) ** 2)
                    )
                    context = self._zone_context_regime(
                        float(wet_x[idx]), float(wet_y[idx])
                    )
                    flags[iy, ix] = bool(
                        context is not None
                        and context.dominant == "sheltered_harbour"
                    )
        if not flags.any():
            mask = np.zeros((sim_grid.ny, sim_grid.nx), dtype=bool)
        elif flags.all():
            mask = np.ones((sim_grid.ny, sim_grid.nx), dtype=bool)
        else:
            ix = np.argmin(np.abs(cell_x[:, None] - xs[None, :]), axis=1)
            iy = np.argmin(np.abs(cell_y[:, None] - ys[None, :]), axis=1)
            mask = flags[np.ix_(iy.astype(int), ix.astype(int))]
        mask &= wet_arr
        with self._lock:
            self._harbour_zone_cache[key] = mask.copy()
            self._harbour_zone_cache.move_to_end(key)
            while len(self._harbour_zone_cache) > 48:
                self._harbour_zone_cache.popitem(last=False)
        return mask

    def _classify_grid(
        self, grid: GridSpec, sim_grid: GridSpec, wet: np.ndarray
    ) -> tuple[RegimeClassification, np.ndarray | None]:
        local = classify_regime(wet)
        if grid.dx > 500.0 or local.dominant == "land":
            return local, None
        zone = self._harbour_zone_mask(sim_grid, wet)
        zone_wet = zone & np.asarray(wet, dtype=bool)
        wet_count = max(int(np.asarray(wet, dtype=bool).sum()), 1)
        fraction = float(zone_wet.sum() / wet_count)
        if fraction >= 0.65:
            context = self._context_regime(grid)
            metrics = dict(context.metrics) if context is not None else dict(local.metrics)
            metrics["local_water_fraction"] = local.metrics.get("water_fraction")
            metrics["local_open_boundary_fraction"] = local.metrics.get(
                "open_boundary_fraction"
            )
            metrics["harbour_zone_fraction"] = round(fraction, 3)
            return RegimeClassification("sheltered_harbour", metrics), None
        if fraction >= 0.02:
            metrics = dict(local.metrics)
            metrics["classification_scale"] = "fixed_context_zone"
            metrics["classification_context_m"] = 24000
            metrics["harbour_zone_fraction"] = round(fraction, 3)
            metrics["harbour_zone_cells"] = int(zone_wet.sum())
            return RegimeClassification("mixed_coast_harbour", metrics), zone_wet
        metrics = dict(local.metrics)
        metrics["harbour_zone_fraction"] = round(fraction, 3)
        return RegimeClassification(local.dominant, metrics), None

    def _simulation_grid(
        self, grid: GridSpec
    ) -> tuple[GridSpec, int, int]:
        """Expand the simulated domain by a buffer inside the NZ macro domain.

        Display/slices still use the requested view grid; the projection is
        solved on the larger domain and then cropped so boundary conditions and
        nearby headlands/basins influence the visible result without edge
        artefacts.
        """
        macro = self._macro_run().site
        mx0, my0, mx1, my1 = macro.bounds
        dx, dy = float(grid.dx), float(grid.dy)
        could_left = int(math.floor((grid.x0 - mx0) / dx + 1e-6)) if grid.x0 > mx0 else 0
        could_right = int(
            math.floor((mx1 - (grid.x0 + grid.nx * dx)) / dx + 1e-6)
        ) if grid.x0 + grid.nx * dx < mx1 else 0
        could_bottom = int(math.floor((grid.y0 - my0) / dy + 1e-6)) if grid.y0 > my0 else 0
        could_top = int(
            math.floor((my1 - (grid.y0 + grid.ny * dy)) / dy + 1e-6)
        ) if grid.y0 + grid.ny * dy < my1 else 0
        left = min(SIM_BUFFER_CELLS, max(0, could_left))
        right = min(SIM_BUFFER_CELLS, max(0, could_right))
        bottom = min(SIM_BUFFER_CELLS, max(0, could_bottom))
        top = min(SIM_BUFFER_CELLS, max(0, could_top))
        if left == 0 and right == 0 and bottom == 0 and top == 0:
            return grid, 0, 0
        sim_grid = self._make_grid(
            level=int(self._level_by_dx(grid.dx)["level"]),
            dx=dx,
            x0=grid.x0 - left * dx,
            y0=grid.y0 - bottom * dy,
            nx=grid.nx + left + right,
            ny=grid.ny + bottom + top,
        )
        return sim_grid, left, bottom

    @staticmethod
    def _parent_flow_arrays(
        frame: NestFrame,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return parent eta and base (pre-wind/wave-drift) velocities.

        Coarse parent grids often mark a narrow harbour mouth or inlet as land
        even though the finer child mask resolves it as water.  Parent arrays
        are zero on land, so sampling them directly would inject a stagnant
        "land shadow" into every finer level.  Fill dry parent cells from the
        nearest wet parent cell before interpolation.
        """
        eta = np.asarray(frame.eta, dtype=np.float64).copy()
        u = np.asarray(
            frame.base_u if frame.base_u is not None else frame.u,
            dtype=np.float64,
        ).copy()
        v = np.asarray(
            frame.base_v if frame.base_v is not None else frame.v,
            dtype=np.float64,
        ).copy()
        wet = np.asarray(frame.wet, dtype=bool)
        if wet.any() and not wet.all():
            indices = ndimage.distance_transform_edt(
                ~wet, return_distances=False, return_indices=True
            )
            eta = eta[indices[0], indices[1]]
            u = u[indices[0], indices[1]]
            v = v[indices[0], indices[1]]
        return eta, u, v

    def _compute_frame(
        self,
        grid: GridSpec,
        target_time: datetime,
        *,
        allow_static_parent: bool = True,
        progress: Callable[[NestFrame], None] | None = None,
        client_mask: np.ndarray | None = None,
        mask_hash: str | None = None,
    ) -> NestFrame:
        # allow_static_parent is kept for callers/scripts from the earlier
        # fixed-site parent experiment; dynamic grids now always use the
        # deterministic dynamic parent chain below.
        _ = allow_static_parent
        client_key: tuple[str, str, str] | None = None
        if client_mask is not None:
            client_key = (
                self._grid_key(grid),
                target_time.isoformat(),
                mask_hash or "",
            )
            with self._lock:
                cached_client = self._client_frames.get(client_key)
                if cached_client is not None:
                    self._client_frames.move_to_end(client_key)
                    if progress is not None:
                        progress(cached_client)
                    return cached_client
        else:
            cached = self._load_cached_frame(grid, target_time)
            if cached is not None:
                if progress is not None:
                    progress(cached)
                return cached
        with self._frame_lock:
            sim_grid, ox, oy = self._simulation_grid(grid)
            buffered = (
                sim_grid.nx != grid.nx
                or sim_grid.ny != grid.ny
                or ox != 0
                or oy != 0
            )
            mask_size = SIM_MASK_SIZE if buffered else 1024
            started = time.perf_counter()
            parent_grid, parent_dx = self._parent_grid(sim_grid)
            if parent_grid is None:
                parent_frame = self._macro_snapshot(target_time)
                parent_type = "nz_macro"
                parent_run_id = "nz-macro-001"
            else:
                parent_frame = self._compute_frame(
                    parent_grid,
                    target_time,
                    allow_static_parent=False,
                    progress=progress,
                )
                parent_type = "dynamic_nest"
                parent_run_id = f"nest2d-dx{int(round(parent_grid.dx))}"
            parent_eta, parent_u, parent_v = self._parent_flow_arrays(parent_frame)
            if client_mask is not None:
                wet_sim, depth_sim = self._geometry_from_parent(
                    sim_grid,
                    parent_frame,
                    mask_size=mask_size,
                    client_wet=client_mask,
                    client_mask_hash=mask_hash,
                )
                mask_source = f"client_1bit_{mask_hash[:8] if mask_hash else ''}"
            else:
                wet_sim, depth_sim = self._geometry_from_parent(
                    sim_grid, parent_frame, mask_size=mask_size
                )
                _grid_water, _grid_integral, mask_source = (
                    self._grid_coastline_mask(sim_grid, size=mask_size)
                )
            parent_is_harbour = bool(
                parent_frame.diagnostics.get("coast_model")
                in {
                    "sheltered_harbour_tide_model",
                    "mixed_coast_harbour_model",
                }
                or parent_frame.diagnostics.get("coastline_class")
                in {"sheltered_harbour", "mixed_coast_harbour"}
            )
            classification, harbour_mask = self._classify_grid(
                grid, sim_grid, wet_sim
            )
            coast_class = classification.dominant
            coast_metrics = classification.metrics
            tide_rate = (
                self._sea_level_rate_m_per_s(sim_grid, target_time)
                if coast_class in {"sheltered_harbour", "mixed_coast_harbour"}
                else 0.0
            )
            # The independent wind/wave layer is introduced once at the top
            # dynamic grid of each parent chain (the grid whose parent is the
            # macro field) and combined with the parent flow BEFORE coastline
            # projection.  Every finer child then inherits the already-steered
            # total flow and projects it again on its own coastline geometry,
            # so direction steering applies at every hierarchy level without
            # double-counting the drift.
            if parent_type == "nz_macro":
                drift_u, drift_v, forcing = self._windwave.sample(
                    sim_grid, target_time, depth_sim, wet_sim
                )
                forcing["inherited_from_parent"] = False
                forcing["applied_at_cell_m"] = float(sim_grid.dx)
            else:
                drift_u = None
                drift_v = None
                forcing = dict(parent_frame.diagnostics.get("wind_wave") or {})
                forcing["inherited_from_parent"] = True
            projection, model_name, model_extra = solve_regime_flow(
                grid=sim_grid,
                wet=wet_sim,
                depth=depth_sim,
                parent_grid=parent_frame.grid,
                parent_eta=parent_eta,
                parent_u=parent_u,
                parent_v=parent_v,
                classification=classification,
                tide_rate_m_per_s=tide_rate,
                extra_u=drift_u,
                extra_v=drift_v,
                parent_is_harbour=parent_is_harbour,
                harbour_mask=harbour_mask,
            )
            sl = (slice(oy, oy + grid.ny), slice(ox, ox + grid.nx))
            base_u = projection.u[sl].astype(np.float64)
            base_v = projection.v[sl].astype(np.float64)
            eta = projection.eta[sl].astype(np.float64)
            wet = wet_sim[sl]
            depth = depth_sim[sl]
            u = np.where(wet, base_u, 0.0)
            v = np.where(wet, base_v, 0.0)
            frame = NestFrame(
                grid=grid,
                eta=np.where(wet, eta, 0.0),
                u=u,
                v=v,
                wet=wet,
                depth=depth,
                base_u=base_u,
                base_v=base_v,
                diagnostics={
                    **projection.diagnostics,
                    **model_extra,
                    "model": model_name,
                    "coast_model": model_name,
                    "coastline_class": coast_class,
                    "coastline_metrics": coast_metrics,
                    "coast_mask_source": mask_source,
                    "client_mask": client_mask is not None,
                    "mask_hash": mask_hash,
                    "sim_cells": [sim_grid.nx, sim_grid.ny],
                    "display_cells": [grid.nx, grid.ny],
                    "sim_buffer_cells": [
                        ox,
                        oy,
                        sim_grid.nx - grid.nx - ox,
                        sim_grid.ny - grid.ny - oy,
                    ],
                    "parent_type": parent_type,
                    "parent_run_id": parent_run_id,
                    "parent_dx": parent_frame.grid.dx,
                    "parent_model": (
                        "nz-macro-001"
                        if parent_type == "nz_macro"
                        else parent_frame.diagnostics.get(
                            "coast_model",
                            parent_frame.diagnostics.get("model", "dynamic_nest"),
                        )
                    ),
                    "parent_cells": [
                        parent_frame.grid.nx,
                        parent_frame.grid.ny,
                    ],
                    "wind_wave": forcing,
                    "target_time": target_time.isoformat(),
                    "runtime_seconds": round(time.perf_counter() - started, 3),
                    "cached": False,
                },
            )
            if client_key is not None:
                with self._lock:
                    self._client_frames[client_key] = frame
                    self._client_frames.move_to_end(client_key)
                    while len(self._client_frames) > 16:
                        self._client_frames.popitem(last=False)
            else:
                self._store_frame(frame, target_time)
            if progress is not None:
                progress(frame)
            return frame

    def water_mask_png(self, run_id: str) -> Path:
        """Return a cached high-resolution water mask PNG for a dynamic grid."""
        grid, _level, _meta = self._grid_from_run_id(run_id)
        path = (
            self._cache_dir
            / f"v{NEST2D_VERSION}"
            / "masks"
            / f"{self._grid_key(grid)}.png"
        )
        if path.exists():
            return path
        out_size = 1024
        sim_grid, ox, oy = self._simulation_grid(grid)
        buffered = (
            sim_grid.nx != grid.nx
            or sim_grid.ny != grid.ny
            or ox != 0
            or oy != 0
        )
        mask_size = SIM_MASK_SIZE if buffered else out_size
        water_full, _integral, _source = self._grid_coastline_mask(
            sim_grid, size=mask_size
        )
        if buffered:
            x0f = ox / sim_grid.nx * mask_size
            x1f = (ox + grid.nx) / sim_grid.nx * mask_size
            y0f = (1.0 - (oy + grid.ny) / sim_grid.ny) * mask_size
            y1f = (1.0 - oy / sim_grid.ny) * mask_size
            image = Image.fromarray((water_full * 255).astype(np.uint8), mode="L")
            cropped = image.crop((x0f, y0f, x1f, y1f)).resize(
                (out_size, out_size), Image.Resampling.NEAREST
            )
            water = np.asarray(cropped) > 127
        else:
            water = water_full
        x_min, y_min, x_max, y_max = grid.bounds
        cols_x = x_min + (np.arange(out_size) + 0.5) / out_size * (x_max - x_min)
        rows_y = y_max - (np.arange(out_size) + 0.5) / out_size * (y_max - y_min)
        hires_overlays = (
            []
            if _source.startswith("linz_aerial")
            else list(reversed(self._static_sources()))
        )
        for source in hires_overlays:
            hires = source.get("hires_water")
            if hires is None:
                continue
            sg = source["grid"]
            sx0, sy0, sx1, sy1 = sg.bounds
            ix = np.where((cols_x >= sx0) & (cols_x < sx1))[0]
            iy = np.where((rows_y >= sy0) & (rows_y < sy1))[0]
            if len(ix) == 0 or len(iy) == 0:
                continue
            src_h, src_w = hires.shape
            scols = np.clip(
                ((cols_x[ix] - sx0) / max(sx1 - sx0, 1e-9) * src_w).astype(int),
                0,
                src_w - 1,
            )
            srows = np.clip(
                ((sy1 - rows_y[iy]) / max(sy1 - sy0, 1e-9) * src_h).astype(int),
                0,
                src_h - 1,
            )
            water[np.ix_(iy, ix)] = hires[np.ix_(srows, scols)]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.png")
        Image.fromarray((water * 255).astype(np.uint8), mode="L").save(tmp)
        tmp.replace(path)
        return path

    def _tide_heights_m(self, grid: GridSpec) -> list[float]:
        key = self._grid_key(grid)
        with self._lock:
            cached = self._tide_cache.get(key)
            if cached is not None:
                self._tide_cache.move_to_end(key)
                return cached
        heights: list[float] = []
        try:
            if self._macro_product is None:
                self._macro_product = load_macro_grid()
            center_x = grid.x0 + 0.5 * grid.nx * grid.dx
            center_y = grid.y0 + 0.5 * grid.ny * grid.dy
            lat, lon = nztm2000_to_wgs84(center_x, center_y)
            times = self._times_list()
            series = sample_macro_series(
                self._macro_product,
                lat=lat,
                lon=lon,
                target_times=times,
                variables=("sea_level_m",),
            )
            values = series.get("sea_level_m")
            if values is not None:
                heights = [
                    round(1.1559 + float(value), 3)
                    if np.isfinite(value)
                    else 0.0
                    for value in values
                ]
        except Exception:
            heights = []
        with self._lock:
            self._tide_cache[key] = heights
            self._tide_cache.move_to_end(key)
            while len(self._tide_cache) > 32:
                self._tide_cache.popitem(last=False)
        return heights

    def _sea_level_rate_m_per_s(self, grid: GridSpec, target_time: datetime) -> float:
        heights = self._tide_heights_m(grid)
        times = self._times_list()
        target = target_time.astimezone(ZoneInfo(NEST_TIMEZONE))
        index = next(
            (
                idx
                for idx, value in enumerate(times)
                if abs((value - target).total_seconds()) < 60
            ),
            None,
        )
        if heights and index is not None:
            if 0 < index < len(heights) - 1:
                return float(
                    (heights[index + 1] - heights[index - 1]) / (2 * 3600.0)
                )
            if index < len(heights) - 1:
                return float((heights[index + 1] - heights[index]) / 3600.0)
            if index > 0:
                return float((heights[index] - heights[index - 1]) / 3600.0)
        return 0.0

    # ------------------------------------------------------------- run summary
    def register_client_mask(self, run_id: str, raw: bytes) -> dict[str, Any]:
        """Register one browser-generated 1-bit simulation-grid mask in memory."""
        grid, _level, _meta = self._grid_from_run_id(run_id)
        sim_grid, ox, oy = self._simulation_grid(grid)
        cells = sim_grid.nx * sim_grid.ny
        need = (cells + 7) // 8
        data = bytes(raw[:need])
        if len(data) < need:
            data += b"\x00" * (need - len(data))
        bits = np.unpackbits(
            np.frombuffer(data, dtype=np.uint8), bitorder="little"
        )[:cells]
        mask = bits.reshape(sim_grid.ny, sim_grid.nx).astype(bool)
        mask_hash = hashlib.blake2b(bits.tobytes(), digest_size=8).hexdigest()
        token = secrets.token_urlsafe(12)
        with self._lock:
            self._client_masks[token] = {
                "run_id": run_id,
                "grid_key": self._grid_key(sim_grid),
                "mask": mask,
                "hash": mask_hash,
                "bytes": need,
            }
            self._client_masks.move_to_end(token)
            while len(self._client_masks) > 128:
                self._client_masks.popitem(last=False)
        return {
            "mask_token": token,
            "mask_hash": mask_hash,
            "cells": [sim_grid.nx, sim_grid.ny],
            "bytes_used": need,
            "bytes_received": len(raw),
        }

    def resolve_client_mask(
        self, run_id: str, mask_token: str | None
    ) -> tuple[np.ndarray, str] | None:
        if not mask_token:
            return None
        grid, _level, _meta = self._grid_from_run_id(run_id)
        sim_grid, _ox, _oy = self._simulation_grid(grid)
        with self._lock:
            entry = self._client_masks.get(mask_token)
            if entry is not None:
                self._client_masks.move_to_end(mask_token)
        if entry is None:
            return None
        if (
            entry.get("run_id") != run_id
            or entry.get("grid_key") != self._grid_key(sim_grid)
        ):
            return None
        return entry["mask"], entry["hash"]

    def client_display_mask(
        self, run_id: str, mask_token: str | None
    ) -> np.ndarray | None:
        resolved = self.resolve_client_mask(run_id, mask_token)
        if resolved is None:
            return None
        grid, _level, _meta = self._grid_from_run_id(run_id)
        sim_grid, ox, oy = self._simulation_grid(grid)
        mask = resolved[0]
        return mask[oy : oy + grid.ny, ox : ox + grid.nx].copy()

    def _summary(
        self,
        grid: GridSpec,
        level: int,
        level_meta: dict[str, float],
    ) -> dict[str, Any]:
        times = self._times_list()
        species = self._species_list()
        sim_grid, ox, oy = self._simulation_grid(grid)
        return {
            "run_id": self._run_id_for_grid(grid, level),
            "site": grid.model_dump(mode="json"),
            "sim_grid": sim_grid.model_dump(mode="json"),
            "sim_buffer_cells": [
                ox,
                oy,
                sim_grid.nx - grid.nx - ox,
                sim_grid.ny - grid.ny - oy,
            ],
            "scenario": {
                "mode": "forecast",
                "run_time": times[0].isoformat(),
                "source": (
                    f"On-demand adaptive 2D simulation with dynamic parent chain and "
                    f"independent wind/wave forcing (open ocean / open coast / sheltered harbour) · "
                    f"level {level} · {int(round(grid.dx))} m cells"
                ),
            },
            "times": [value.isoformat() for value in times],
            "species": [item.model_dump(mode="json") for item in species],
            "variables": [
                item.model_dump(mode="json") for item in variables_for_run(True)
            ],
            "disclaimer": NEST_DISCLAIMER,
            "tide_heights_m": self._tide_heights_m(grid),
            "dynamic": True,
            "nest": {
                "version": NEST2D_VERSION,
                "level": level,
                "cell_size_m": grid.dx,
                "zoom_min": float(level_meta["zoom_min"]),
                "zoom_max": float(level_meta["zoom_max"]),
                "cells": [int(grid.nx), int(grid.ny)],
                "default_cells": NEST_CELLS,
                "viewport_adaptive": (
                    float(grid.dx) < 10000.0
                    and "nx" not in level_meta
                    and "ny" not in level_meta
                ),
                "parent_cell_size_m": _PARENT_DX.get(grid.dx),
                "model": "generic ocean / coast / harbour regimes + generic wind-wave forcing",
            },
        }

    def resolve(
        self,
        *,
        lat: float,
        lon: float,
        zoom: float,
        viewport_width: float | None = None,
        viewport_height: float | None = None,
    ) -> dict[str, Any]:
        if zoom < 4.0:
            raise InvalidQueryError(
                "Dynamic 2D grids are used at zoom 4 and closer"
            )
        grid, level_meta = self._grid_for_view(
            lat,
            lon,
            zoom,
            viewport_width=viewport_width,
            viewport_height=viewport_height,
        )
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
        self, run_id: str, time_index: int, mask_token: str | None = None
    ) -> tuple[GridSpec, datetime, NestFrame]:
        grid, _level, _level_meta = self._grid_from_run_id(run_id)
        times = self._times_list()
        if not 0 <= time_index < len(times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(times) - 1}"
            )
        target_time = times[time_index]
        resolved = self.resolve_client_mask(run_id, mask_token)
        if resolved is not None:
            mask, mask_hash = resolved
            frame = self._compute_frame(
                grid,
                target_time,
                client_mask=mask,
                mask_hash=mask_hash,
            )
        else:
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

    def _slice_payload(
        self,
        *,
        run_id: str,
        grid: GridSpec,
        target_time: datetime,
        frame: NestFrame,
        variable: str,
        selected_species: SpeciesSpec | None,
        time_index: int,
        sigma_index: int,
        include_vectors: bool,
        preview: bool = False,
        preview_stage: str | None = None,
    ) -> dict[str, Any]:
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
            "display_cells": [int(grid.nx), int(grid.ny)],
            "x0": grid.x0,
            "y0": grid.y0,
            "dx": grid.dx,
            "dy": grid.dy,
            "values": self._flat(values_2d, valid_2d),
            "mask": valid_2d.reshape(-1).astype(bool).tolist(),
            "coast_model": frame.diagnostics.get(
                "coast_model", "open_coast_projection_model"
            ),
            "coastline_metrics": frame.diagnostics.get("coastline_metrics"),
            "coast_mask_source": frame.diagnostics.get("coast_mask_source"),
            "sim_cells": frame.diagnostics.get("sim_cells"),
            "sim_buffer_cells": frame.diagnostics.get("sim_buffer_cells"),
            "parent_type": frame.diagnostics.get("parent_type"),
            "parent_dx": frame.diagnostics.get("parent_dx"),
            "parent_model": frame.diagnostics.get("parent_model"),
            "wind_wave": frame.diagnostics.get("wind_wave"),
            "coast_model_label": MODEL_LABELS.get(
                frame.diagnostics.get("coast_model", "open_coast_projection_model"),
                "Adaptive coast",
            ),
            "preview": bool(preview),
        }
        if preview_stage is not None:
            result["preview_stage"] = preview_stage
        if include_vectors:
            result["vectors"] = {
                "u": self._flat(np.where(wet, frame.u, 0.0), wet),
                "v": self._flat(np.where(wet, frame.v, 0.0), wet),
            }
        return result

    def slice(
        self,
        run_id: str,
        *,
        variable: str,
        species: str | None = None,
        time_index: int = 0,
        sigma_index: int = 0,
        include_vectors: bool = False,
        mask_token: str | None = None,
    ) -> dict[str, Any]:
        if variable not in VARIABLES:
            valid = ", ".join(VARIABLES)
            raise InvalidQueryError(
                f"Unknown variable: {variable}. Expected one of: {valid}"
            )
        if variable in REQUIRES_SPECIES and species is None:
            raise InvalidQueryError(
                f"species is required for variable {variable!r}"
            )
        grid, target_time, frame = self._frame_for_request(
            run_id, time_index, mask_token=mask_token
        )
        if not 0 <= sigma_index < grid.n_sigma:
            raise InvalidQueryError(
                f"sigma_index must be between 0 and {grid.n_sigma - 1}"
            )
        selected_species = self._species_for(species)
        return self._slice_payload(
            run_id=run_id,
            grid=grid,
            target_time=target_time,
            frame=frame,
            variable=variable,
            selected_species=selected_species,
            time_index=time_index,
            sigma_index=sigma_index,
            include_vectors=include_vectors,
        )

    def _preview_frame_for_grid(
        self, grid: GridSpec, parent_frame: NestFrame
    ) -> NestFrame:
        """Map a coarse parent frame onto the requested display grid."""
        pgrid = parent_frame.grid
        eta, u, v = self.sample_parent_to_grid(grid, parent_frame)
        x = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
        y = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dy
        xx, yy = np.meshgrid(x, y)
        fx = (xx - pgrid.x0) / pgrid.dx - 0.5
        fy = (yy - pgrid.y0) / pgrid.dy - 0.5
        coords = np.array([fy, fx])
        wet = (
            ndimage.map_coordinates(
                parent_frame.wet.astype(np.uint8),
                coords,
                order=0,
                mode="nearest",
            )
            > 0
        )
        depth_source = np.where(
            parent_frame.wet,
            np.maximum(np.asarray(parent_frame.depth, dtype=np.float64), 1.0),
            0.0,
        )
        depth = ndimage.map_coordinates(
            depth_source, coords, order=0, mode="nearest"
        )
        if not wet.any():
            # A coarse 50 km/12.5 km parent cell can cover the whole local
            # view as "land" even when the fine coastline mask is water.
            # Keep the preview visible (mask clipping still happens in the
            # viewer); the finer preview and final frame replace it shortly.
            wet = np.ones_like(wet, dtype=bool)
        depth = np.where(wet, np.maximum(depth, 1.0), 0.0)
        return NestFrame(
            grid=grid,
            eta=np.where(wet, eta, 0.0),
            u=np.where(wet, u, 0.0),
            v=np.where(wet, v, 0.0),
            wet=wet,
            depth=depth,
            diagnostics={
                **parent_frame.diagnostics,
                "preview_source": "coarse_parent",
                "preview_parent_dx": float(pgrid.dx),
            },
        )

    def _cached_preview_frame(
        self, grid: GridSpec, target_time: datetime
    ) -> tuple[NestFrame | None, str]:
        child = grid
        while True:
            parent_grid, _parent_dx = self._parent_grid(child)
            if parent_grid is None:
                # Do not fabricate a macro-field preview for a cold local view:
                # the 50 km macro field is often mostly land/very weak around a
                # coastal view and appears as a misleading flat blue flash.
                return None, "NZ macro"
            cached = self._load_cached_frame(parent_grid, target_time)
            if cached is not None:
                return cached, f"{int(round(parent_grid.dx))} m parent"
            child = parent_grid

    def slice_stream(
        self,
        run_id: str,
        *,
        variable: str,
        species: str | None = None,
        time_index: int = 0,
        sigma_index: int = 0,
        include_vectors: bool = False,
        mask_token: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield one immediate preview event, then the final slice.

        Flow is a global spatial solve, so final cell velocities cannot be
        emitted incrementally.  Instead the finest already-cached parent
        frame (or the macro field) is mapped onto the display grid immediately
        as a clearly-marked preview, and the viewer gets exactly one final
        update when the nest finishes.  This avoids repeated whole-overlay
        repaints while the parent chain and projection solve.
        """
        if variable not in VARIABLES:
            valid = ", ".join(VARIABLES)
            raise InvalidQueryError(
                f"Unknown variable: {variable}. Expected one of: {valid}"
            )
        if variable in REQUIRES_SPECIES and species is None:
            raise InvalidQueryError(
                f"species is required for variable {variable!r}"
            )
        grid, _level, _level_meta = self._grid_from_run_id(run_id)
        times = self._times_list()
        if not 0 <= time_index < len(times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(times) - 1}"
            )
        target_time = times[time_index]
        if not 0 <= sigma_index < grid.n_sigma:
            raise InvalidQueryError(
                f"sigma_index must be between 0 and {grid.n_sigma - 1}"
            )
        selected_species = self._species_for(species)
        resolved_client = self.resolve_client_mask(run_id, mask_token)
        client_mask = resolved_client[0] if resolved_client is not None else None
        client_mask_hash = (
            resolved_client[1] if resolved_client is not None else None
        )
        cached_final = (
            None
            if client_mask is not None
            else self._load_cached_frame(grid, target_time)
        )
        if client_mask is not None:
            client_key = (
                self._grid_key(grid),
                target_time.isoformat(),
                client_mask_hash or "",
            )
            with self._lock:
                cached_final = self._client_frames.get(client_key)
                if cached_final is not None:
                    self._client_frames.move_to_end(client_key)
        if cached_final is not None:
            def cached_events() -> Iterator[dict[str, Any]]:
                yield {
                    "type": "final",
                    "slice": self._slice_payload(
                        run_id=run_id,
                        grid=grid,
                        target_time=target_time,
                        frame=cached_final,
                        variable=variable,
                        selected_species=selected_species,
                        time_index=time_index,
                        sigma_index=sigma_index,
                        include_vectors=include_vectors,
                    ),
                }

            return cached_events()

        def events() -> Iterator[dict[str, Any]]:
            initial_frame, initial_stage = self._cached_preview_frame(
                grid, target_time
            )
            if initial_frame is not None:
                preview_frame = self._preview_frame_for_grid(
                    grid, initial_frame
                )
                yield {
                    "type": "preview",
                    "slice": self._slice_payload(
                        run_id=run_id,
                        grid=grid,
                        target_time=target_time,
                        frame=preview_frame,
                        variable=variable,
                        selected_species=selected_species,
                        time_index=time_index,
                        sigma_index=sigma_index,
                        include_vectors=include_vectors,
                        preview=True,
                        preview_stage=initial_stage,
                    ),
                }
            try:
                if client_mask is not None:
                    frame = self._compute_frame(
                        grid,
                        target_time,
                        client_mask=client_mask,
                        mask_hash=client_mask_hash,
                    )
                else:
                    frame = self._compute_frame(grid, target_time)
            except Exception as exc:  # noqa: BLE001 - forwarded to client
                yield {
                    "type": "error",
                    "detail": str(exc),
                    "error": type(exc).__name__,
                }
                return
            yield {
                "type": "final",
                "slice": self._slice_payload(
                    run_id=run_id,
                    grid=grid,
                    target_time=target_time,
                    frame=frame,
                    variable=variable,
                    selected_species=selected_species,
                    time_index=time_index,
                    sigma_index=sigma_index,
                    include_vectors=include_vectors,
                ),
            }

        return events()

    def point(
        self,
        run_id: str,
        *,
        x: float,
        y: float,
        species: str | None,
        time_index: int = 0,
        mask_token: str | None = None,
    ) -> dict[str, Any]:
        grid, target_time, frame = self._frame_for_request(
            run_id, time_index, mask_token=mask_token
        )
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
        mask_token: str | None = None,
    ) -> dict[str, Any]:
        point = self.point(
            run_id,
            x=x,
            y=y,
            species=species,
            time_index=time_index,
            mask_token=mask_token,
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
