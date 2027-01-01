"""Query service for slices, profiles, and points.

The service only reads published run data. In Step 0 there is one in-memory
synthetic run; later it can be backed by stored run artifacts without changing
the API shape.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from fishmap.contracts import (
    REQUIRES_SPECIES,
    VARIABLES,
    VARIABLE_ORDER,
    RunSummary,
    SpeciesSpec,
    variables_for_run,
)
from fishmap.pipeline.demo import DemoRun, get_available_runs, get_demo_run


class QueryError(Exception):
    """Base class for query failures."""


class NotFoundError(QueryError):
    """Requested run or resource does not exist."""


class InvalidQueryError(QueryError):
    """Query parameters are invalid for the requested run."""


class QueryService:
    def __init__(self, run: DemoRun | None = None):
        self._run = run

    # ------------------------------------------------------------------ runs
    def _runs(self) -> tuple[DemoRun, ...]:
        if self._run is not None:
            return (self._run,)
        return get_available_runs()

    def _get_run(self, run_id: str) -> DemoRun:
        for run in self._runs():
            if run.run_id == run_id:
                return run
        raise NotFoundError(f"Unknown run: {run_id}")

    def _summary(self, run: DemoRun) -> RunSummary:
        return RunSummary(
            run_id=run.run_id,
            site=run.site,
            scenario=run.scenario,
            times=run.times,
            species=run.species,
            variables=variables_for_run(run.depth is not None),
            disclaimer=run.disclaimer,
            tide_heights_m=list(run.tide_heights_m),
        )

    def list_runs(self) -> list[RunSummary]:
        return [self._summary(run) for run in self._runs()]

    def get_run(self, run_id: str) -> RunSummary:
        return self._summary(self._get_run(run_id))

    def water_mask_hires_path(self, run_id: str):
        return self._get_run(run_id).water_mask_hires_path

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _check_time_index(run: DemoRun, time_index: int) -> None:
        if not 0 <= time_index < len(run.times):
            raise InvalidQueryError(
                f"time_index must be between 0 and {len(run.times) - 1}"
            )

    @staticmethod
    def _check_sigma_index(run: DemoRun, sigma_index: int) -> None:
        if not 0 <= sigma_index < run.site.n_sigma:
            raise InvalidQueryError(
                f"sigma_index must be between 0 and {run.site.n_sigma - 1}"
            )

    @staticmethod
    def _get_species(run: DemoRun, species_id: str | None) -> SpeciesSpec | None:
        if species_id is None:
            return None
        for species in run.species:
            if species.id == species_id:
                return species
        valid = ", ".join(species.id for species in run.species)
        raise InvalidQueryError(f"Unknown species: {species_id}. Expected one of: {valid}")

    @staticmethod
    def _resolve_array(
        run: DemoRun,
        time_index: int,
        variable: str,
        species: SpeciesSpec | None,
    ) -> tuple[np.ndarray, np.ndarray | None]:
        if variable not in VARIABLES:
            valid = ", ".join(VARIABLE_ORDER)
            raise InvalidQueryError(f"Unknown variable: {variable}. Expected one of: {valid}")
        if variable in REQUIRES_SPECIES and species is None:
            raise InvalidQueryError(f"species is required for variable {variable!r}")

        hydro = run.hydro[time_index]
        features = run.features[time_index]
        if variable == "depth":
            if run.depth is None:
                raise InvalidQueryError("Depth grid is not available for this run")
            depth_layers = np.broadcast_to(
                run.depth[None, :, :], hydro.u.shape
            ).copy()
            depth_valid = np.isfinite(depth_layers)
            if run.water_mask is not None:
                depth_valid = depth_valid & run.water_mask[None, :, :]
            return depth_layers, depth_valid

        non_species_mask = None
        if run.water_mask is not None:
            non_species_mask = np.broadcast_to(
                run.water_mask[None, :, :], hydro.u.shape
            ).copy()

        if variable == "current_speed":
            return features.speed, non_species_mask
        if variable == "vorticity":
            return features.vorticity, non_species_mask
        if variable == "u":
            return hydro.u, non_species_mask
        if variable == "v":
            return hydro.v, non_species_mask

        assert species is not None  # guarded above
        estimate = run.presence[time_index][species.id]
        valid_mask = estimate.valid_mask
        if run.water_mask is not None:
            valid_mask = valid_mask & run.water_mask[None, :, :]
        if variable == "presence":
            return estimate.probability, valid_mask
        return estimate.confidence, valid_mask

    @staticmethod
    def _cell_index(run: DemoRun, x: float, y: float) -> tuple[int, int]:
        grid = run.site
        index_i = math.floor((x - grid.x0) / grid.dx)
        index_j = math.floor((y - grid.y0) / grid.dy)
        if not (0 <= index_i < grid.nx and 0 <= index_j < grid.ny):
            raise InvalidQueryError("Point is outside the site grid")
        return index_i, index_j

    @staticmethod
    def _value_or_none(value: float, valid: bool) -> float | None:
        if not valid or not np.isfinite(value):
            return None
        return round(float(value), 6)

    @staticmethod
    def _flat_values(
        values_2d: np.ndarray, valid_2d: np.ndarray
    ) -> list[float | None]:
        return [
            QueryService._value_or_none(value, bool(valid))
            for value, valid in zip(values_2d.reshape(-1), valid_2d.reshape(-1))
        ]

    # --------------------------------------------------------------- slices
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
        run = self._get_run(run_id)
        self._check_time_index(run, time_index)
        self._check_sigma_index(run, sigma_index)
        selected_species = self._get_species(run, species)
        array, valid_mask = self._resolve_array(
            run, time_index, variable, selected_species
        )

        values_2d = array[sigma_index]
        if valid_mask is None:
            valid_2d = np.isfinite(values_2d)
        else:
            valid_2d = valid_mask[sigma_index]

        flat_valid = valid_2d.reshape(-1)
        values = self._flat_values(values_2d, valid_2d)
        meta = VARIABLES[variable]

        result: dict[str, Any] = {
            "run_id": run.run_id,
            "site_id": run.site.site_id,
            "mode": run.scenario.mode,
            "variable": variable,
            "label": meta.label,
            "unit": meta.unit,
            "value_range": list(meta.value_range),
            "species": (
                selected_species.model_dump()
                if selected_species is not None and variable in REQUIRES_SPECIES
                else None
            ),
            "time": run.times[time_index].isoformat(),
            "time_index": time_index,
            "sigma_index": sigma_index,
            "sigma": run.site.sigma_centers[sigma_index],
            "nx": run.site.nx,
            "ny": run.site.ny,
            "x0": run.site.x0,
            "y0": run.site.y0,
            "dx": run.site.dx,
            "dy": run.site.dy,
            "values": values,
            "mask": flat_valid.astype(bool).tolist(),
        }

        if include_vectors:
            u_array, u_mask = self._resolve_array(run, time_index, "u", selected_species)
            v_array, v_mask = self._resolve_array(run, time_index, "v", selected_species)
            u_values = u_array[sigma_index]
            v_values = v_array[sigma_index]
            u_valid = np.isfinite(u_values) if u_mask is None else u_mask[sigma_index]
            v_valid = np.isfinite(v_values) if v_mask is None else v_mask[sigma_index]
            result["vectors"] = {
                "u": self._flat_values(u_values, u_valid),
                "v": self._flat_values(v_values, v_valid),
            }
        return result

    # ---------------------------------------------------------------- point
    def point(
        self,
        run_id: str,
        *,
        x: float,
        y: float,
        species: str | None,
        time_index: int = 0,
    ) -> dict[str, Any]:
        run = self._get_run(run_id)
        self._check_time_index(run, time_index)
        selected_species = self._get_species(run, species)
        if selected_species is None:
            raise InvalidQueryError("species is required for point queries")
        index_i, index_j = self._cell_index(run, x, y)

        profile_variables = (
            "current_speed",
            "depth",
            "u",
            "v",
            "vorticity",
            "presence",
            "confidence",
        )
        profiles: dict[str, list[float | None]] = {}
        presence_valid_any = False
        for name in profile_variables:
            array, valid_mask = self._resolve_array(
                run, time_index, name, selected_species
            )
            column = array[:, index_j, index_i]
            if valid_mask is None:
                valid_column = np.isfinite(column)
            else:
                valid_column = valid_mask[:, index_j, index_i]
            profiles[name] = [
                self._value_or_none(value, bool(valid))
                for value, valid in zip(column, valid_column)
            ]
            if name == "presence":
                presence_valid_any = bool(np.any(valid_column))

        return {
            "run_id": run.run_id,
            "site_id": run.site.site_id,
            "mode": run.scenario.mode,
            "x": run.site.x0 + (index_i + 0.5) * run.site.dx,
            "y": run.site.y0 + (index_j + 0.5) * run.site.dy,
            "i": index_i,
            "j": index_j,
            "valid": presence_valid_any,
            "time": run.times[time_index].isoformat(),
            "time_index": time_index,
            "species": selected_species.model_dump(),
            "sigma_centers": run.site.sigma_centers,
            "profiles": profiles,
            "units": {name: VARIABLES[name].unit for name in profiles},
            "labels": {name: VARIABLES[name].label for name in profiles},
        }

    # -------------------------------------------------------------- profile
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
        run = self._get_run(run_id)
        self._check_time_index(run, time_index)
        selected_species = self._get_species(run, species)
        index_i, index_j = self._cell_index(run, x, y)
        array, valid_mask = self._resolve_array(
            run, time_index, variable, selected_species
        )

        column = array[:, index_j, index_i]
        if valid_mask is None:
            valid_column = np.isfinite(column)
        else:
            valid_column = valid_mask[:, index_j, index_i]
        values = [
            self._value_or_none(value, bool(valid))
            for value, valid in zip(column, valid_column)
        ]
        meta = VARIABLES[variable]
        return {
            "run_id": run.run_id,
            "site_id": run.site.site_id,
            "mode": run.scenario.mode,
            "variable": variable,
            "label": meta.label,
            "unit": meta.unit,
            "value_range": list(meta.value_range),
            "species": (
                selected_species.model_dump()
                if selected_species is not None and variable in REQUIRES_SPECIES
                else None
            ),
            "x": run.site.x0 + (index_i + 0.5) * run.site.dx,
            "y": run.site.y0 + (index_j + 0.5) * run.site.dy,
            "i": index_i,
            "j": index_j,
            "time": run.times[time_index].isoformat(),
            "time_index": time_index,
            "sigma_centers": run.site.sigma_centers,
            "values": values,
            "mask": valid_column.astype(bool).tolist(),
        }
