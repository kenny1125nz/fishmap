#!/usr/bin/env python3
"""Build a site water mask from LINZ Topographic coastline vector tiles only.

Used for pilot areas such as Makara Beach where the Wellington Harbour chart
mosaic does not cover the site. Produces the same NPZ/PNG/hires outputs as
``build_water_mask.py`` (without chart comparison diagnostics).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import yaml
from PIL import Image

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "scripts"))
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from build_water_mask import (  # noqa: E402
    build_topo_land_mask,
    download_topo_tiles,
    new_standard_api_key,
    topo_water_fractions,
)
from fishmap.config import REPO_ROOT, load_site_config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "configs" / "sources" / "linz-topo-makara.yaml",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    site = load_site_config(REPO_ROOT / config["site_config"]).site
    api_key = os.environ.get("LINZ_API_KEY") or new_standard_api_key()
    topo_zoom, topo_bounds = download_topo_tiles(
        config, site, api_key=api_key, force=args.force
    )
    topo_land = build_topo_land_mask(config, site, topo_zoom, topo_bounds)
    topo_water_fraction = topo_water_fractions(topo_land, site)
    water = topo_water_fraction >= 0.5

    mask_dir = REPO_ROOT / config["mask_output_dir"]
    mask_dir.mkdir(parents=True, exist_ok=True)
    name = config["mask_name"]
    wb = site.wgs84_bounds
    mask_path = mask_dir / f"{name}.npz"
    np.savez_compressed(
        mask_path,
        water=water,
        topo_water_fraction=topo_water_fraction,
        nx=np.int32(site.nx),
        ny=np.int32(site.ny),
        nztm_bounds=np.asarray(site.bounds, dtype=np.float64),
        wgs84_bounds=np.asarray(
            [wb["south"], wb["west"], wb["north"], wb["east"]], dtype=np.float64
        ),
    )
    Image.fromarray((water[::-1] * 255).astype(np.uint8), mode="L").save(
        mask_dir / f"{name}.png"
    )
    hires_path = mask_dir / f"{name}-hires.png"
    Image.fromarray(((~topo_land) * 255).astype(np.uint8), mode="L").save(hires_path)
    metadata = {
        "area_id": config["area_id"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "site_id": site.site_id,
        "method": "Water mask from LINZ Topographic vector coastline polygons (majority water per grid cell).",
        "grid": {
            "nx": site.nx,
            "ny": site.ny,
            "nztm_bounds": list(site.bounds),
            "wgs84_bounds": wb,
            "orientation": "array[j, i] with j=0 south, i=0 west; PNGs are north-up",
        },
        "sources": {
            "topographic": {
                **config["topo"],
                "tiles_dir": config["topo"]["output_dir"],
                "zoom": topo_zoom,
                "tile_bounds": topo_bounds,
            }
        },
        "counts": {
            "cells_total": int(water.size),
            "water_cells": int(water.sum()),
            "non_water_cells": int((~water).sum()),
        },
        "files": {
            "npz": str(mask_path.relative_to(REPO_ROOT)),
            "png": str((mask_dir / f"{name}.png").relative_to(REPO_ROOT)),
            "hires_png": str(hires_path.relative_to(REPO_ROOT)),
            "metadata": str((mask_dir / f"{name}.json").relative_to(REPO_ROOT)),
        },
    }
    (mask_dir / f"{name}.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        f"Mask {name}: {int(water.sum())}/{water.size} water cells -> {mask_path}"
    )


if __name__ == "__main__":
    main()
