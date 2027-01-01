#!/usr/bin/env python3
"""Fetch and clip Natural Earth 1:10m land polygons to the NZ region.

Used as the global coastline fallback for on-demand 2D grids outside the
high-resolution LINZ local site masks. Natural Earth is public domain; LINZ
Topographic hires masks still take priority inside configured local sites.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
from shapely.geometry import box, mapping, shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SOURCE_URL = (
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
    "master/geojson/ne_10m_land.geojson"
)
OUTPUT = ROOT / "data" / "raw" / "coastline" / "ne_10m_land_nz.geojson"


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {SOURCE_URL} ...", flush=True)
    response = httpx.get(SOURCE_URL, timeout=90, follow_redirects=True)
    response.raise_for_status()
    data = response.json()
    clip = box(160, -50, 180, -30)
    polygons = []
    for feature in data.get("features", []):
        geom = shape(feature["geometry"])
        if geom.is_empty or not geom.intersects(clip):
            continue
        clipped = geom.intersection(clip)
        if not clipped.is_empty:
            polygons.append(clipped)
    if not polygons:
        raise RuntimeError("No Natural Earth land polygons found in NZ region")
    land = unary_union(polygons)
    payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "source": "Natural Earth 1:10m land (public domain), NZ box clip"
                },
                "geometry": mapping(land),
            }
        ],
    }
    OUTPUT.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {OUTPUT} ({OUTPUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
