"""Export the Step 0 demo run as static files for Cloudflare Pages.

This follows the offline-compute / online-serving split: Python produces the
artifacts, and the viewer reads precomputed data without needing a Python
backend.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np

from fishmap.config import REPO_ROOT
from fishmap.contracts import (
    RunSummary,
    variables_for_run,
)
from fishmap.pipeline.demo import DemoRun, build_demo_run

WEB_FILES = ("index.html", "favicon.svg", "_headers")
DATA_MODE_MARKER = 'window.FISHMAP_DATA_MODE = "api";'


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))


def _flat_rounded(array: np.ndarray, digits: int) -> list[float]:
    return [round(float(value), digits) for value in np.asarray(array).reshape(-1)]


def _layers_equal(stack: np.ndarray) -> bool:
    """True when every sigma layer is identical (e.g. a barotropic field)."""
    if stack.shape[0] <= 1:
        return True
    first = stack[0]
    return all(np.array_equal(first, stack[index], equal_nan=True) for index in range(1, stack.shape[0]))


def _flat_nullable(
    array: np.ndarray, digits: int, valid: np.ndarray | None = None
) -> list[float | None]:
    flat = np.asarray(array).reshape(-1)
    valid_flat = None if valid is None else np.asarray(valid).reshape(-1)
    values: list[float | None] = []
    for index, value in enumerate(flat):
        ok = bool(np.isfinite(value)) and (valid_flat is None or bool(valid_flat[index]))
        values.append(round(float(value), digits) if ok else None)
    return values


def _run_summary(run) -> RunSummary:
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


def _export_run_data(run, data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    summary = _run_summary(run)
    _write_json(data_dir / "run.json", summary.model_dump(mode="json"))
    if run.water_mask_hires_path is not None and run.water_mask_hires_path.exists():
        (data_dir / "water-mask-hires.png").write_bytes(
            run.water_mask_hires_path.read_bytes()
        )
    water_mask = run.water_mask
    times_dir = data_dir / "times"
    def hydro_layer(layer: np.ndarray, digits: int) -> list[float | None]:
        if water_mask is None:
            return _flat_rounded(layer, digits)
        return _flat_nullable(layer, digits, water_mask)

    for time_index, (time, hydro, presence_by_species) in enumerate(
        zip(run.times, run.hydro, run.presence)
    ):
        uniform_hydro = _layers_equal(hydro.u) and _layers_equal(hydro.v)
        if uniform_hydro:
            u_payload = hydro_layer(hydro.u[0], 4)
            v_payload = hydro_layer(hydro.v[0], 4)
        else:
            u_payload = [hydro_layer(layer, 4) for layer in hydro.u]
            v_payload = [hydro_layer(layer, 4) for layer in hydro.v]
        depth_layers = (
            _flat_nullable(run.depth, 2, water_mask)
            if run.depth is not None
            else None
        )
        _write_json(
            times_dir / f"t{time_index}.json",
            {
                "run_id": run.run_id,
                "time_index": time_index,
                "time": time.isoformat(),
                "uniform_sigma": uniform_hydro,
                "u": u_payload,
                "v": v_payload,
                "depth": depth_layers,
            },
        )
        for species in run.species:
            estimate = presence_by_species[species.id]
            uniform_presence = _layers_equal(estimate.probability) and _layers_equal(
                estimate.confidence
            )
            if uniform_presence:
                presence_payload = _flat_nullable(
                    estimate.probability[0], 3, water_mask
                )
                confidence_payload = _flat_rounded(estimate.confidence[0], 3)
            else:
                presence_payload = [
                    _flat_nullable(layer, 3, water_mask)
                    for layer in estimate.probability
                ]
                confidence_payload = [
                    _flat_rounded(layer, 3) for layer in estimate.confidence
                ]
            _write_json(
                times_dir / f"t{time_index}-{species.id}.json",
                {
                    "run_id": run.run_id,
                    "time_index": time_index,
                    "time": time.isoformat(),
                    "species_id": species.id,
                    "uniform_sigma": uniform_presence,
                    "presence": presence_payload,
                    "confidence": confidence_payload,
                },
            )


def export_static_site(
    out_dir: Path | str = REPO_ROOT / "dist",
    *,
    run: DemoRun | None = None,
    web_dir: Path | str | None = None,
) -> Path:
    out = Path(out_dir)
    web = Path(web_dir) if web_dir is not None else REPO_ROOT / "web"
    run = run if run is not None else build_demo_run()

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    styles_bytes = (web / "styles.css").read_bytes()
    app_bytes = (web / "app.js").read_bytes()
    styles_hash = hashlib.sha256(styles_bytes).hexdigest()[:10]
    app_hash = hashlib.sha256(app_bytes).hexdigest()[:10]
    styles_name = f"styles.{styles_hash}.css"
    app_name = f"app.{app_hash}.js"
    asset_version = f"{app_hash}-{styles_hash}"
    for name in WEB_FILES:
        if name == "index.html":
            html = (web / name).read_text(encoding="utf-8")
            if DATA_MODE_MARKER not in html:
                raise ValueError(f"Missing data-mode marker in {web / name}")
            html = html.replace(
                DATA_MODE_MARKER,
                f'window.FISHMAP_DATA_MODE = "static";\n  window.FISHMAP_ASSET_VERSION = "{asset_version}";',
            )
            html = html.replace('href="/styles.css"', f'href="/{styles_name}"')
            html = html.replace('src="/app.js"', f'src="/{app_name}"')
            (out / name).write_text(html, encoding="utf-8")
        else:
            shutil.copy2(web / name, out / name)
    (out / styles_name).write_bytes(styles_bytes)
    (out / app_name).write_bytes(app_bytes)
    # Compatibility copies for clients still holding an older HTML document.
    (out / "styles.css").write_bytes(styles_bytes)
    (out / "app.js").write_bytes(app_bytes)
    worker_path = web / "mask-worker.js"
    if worker_path.exists():
        shutil.copy2(worker_path, out / "mask-worker.js")
    vendor_dir = web / "vendor"
    if vendor_dir.is_dir():
        shutil.copytree(vendor_dir, out / "vendor", dirs_exist_ok=True)

    data_dir = out / "data"
    _export_run_data(run, data_dir)
    manifest = [{**_run_summary(run).model_dump(mode="json"), "data_path": "/data"}]
    try:
        from fishmap.pipeline.demo import get_available_runs

        extras = [item for item in get_available_runs() if item.run_id != run.run_id]
    except Exception:
        extras = []
    for extra in extras:
        extra_dir = data_dir / "runs" / extra.run_id
        _export_run_data(extra, extra_dir)
        manifest.append(
            {
                **_run_summary(extra).model_dump(mode="json"),
                "data_path": f"/data/runs/{extra.run_id}",
            }
        )
    _write_json(data_dir / "runs.json", manifest)
    return out
