#!/usr/bin/env python3
"""Sample-validate aerial-derived coastline masks along the Wellington coast."""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

SAMPLE_POINTS = [
    ("Baring Head", -41.4167, 174.8936),
    ("Makara west", -41.2450, 174.6380),
    ("Petone / harbour north", -41.2323, 174.8823),
    ("Sinclair Head", -41.3654, 174.7187),
    ("Miramar", -41.3275, 174.8432),
    ("Ohariu Bay", -41.1988, 174.7203),
    ("Cape Terawhiti", -41.3216, 174.6340),
    ("Ngauranga", -41.2653, 174.7877),
    ("Lowry Bay", -41.2862, 174.8898),
    ("Owhiro Bay", -41.3465, 174.7780),
    ("Pencarrow", -41.3722, 174.8624),
    ("Eastbourne", -41.2376, 174.8287),
]
ZOOMS = [13, 14, 15, 16, 17]


def post_json(url: str, body: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=120) as response:
        return json.load(response)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8787")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("/tmp/opencode/wellington_coast_aerial_validation.json"),
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    records = []
    failures = []
    for name, lat, lon in SAMPLE_POINTS:
        for zoom in ZOOMS:
            started = time.time()
            try:
                summary = post_json(
                    f"{base}/api/nests/resolve",
                    {"lat": lat, "lon": lon, "zoom": zoom},
                )
                run_id = summary["run_id"]
                slice_payload = get_json(
                    f"{base}/api/nests/{run_id}/slice?"
                    "variable=current_speed&time_index=0&sigma_index=0&include_vectors=true"
                )
                mask_source = slice_payload.get("coast_mask_source")
                wet = int(sum(slice_payload["mask"]))
                total = int(slice_payload["nx"] * slice_payload["ny"])
                record = {
                    "name": name,
                    "lat": lat,
                    "lon": lon,
                    "zoom": zoom,
                    "run_id": run_id,
                    "cell_size_m": summary["nest"]["cell_size_m"],
                    "width": slice_payload["nx"],
                    "height": slice_payload["ny"],
                    "mask_source": mask_source,
                    "coast_model": slice_payload.get("coast_model_label"),
                    "water_cells": wet,
                    "total_cells": total,
                    "water_fraction": round(wet / max(total, 1), 4),
                    "metrics": slice_payload.get("coastline_metrics"),
                    "sim_cells": slice_payload.get("sim_cells"),
                    "sim_buffer_cells": slice_payload.get("sim_buffer_cells"),
                    "seconds": round(time.time() - started, 2),
                }
                records.append(record)
                if not str(mask_source or "").startswith("linz_aerial"):
                    failures.append(f"{name} z{zoom}: mask_source={mask_source}")
                if zoom >= 14 and not (0 < wet < total):
                    failures.append(
                        f"{name} z{zoom}: detail grid has no mixed coast "
                        f"(wet={wet}/{total})"
                    )
                buffer = slice_payload.get("sim_buffer_cells") or [0, 0, 0, 0]
                if zoom >= 13 and max(buffer) < 12:
                    failures.append(
                        f"{name} z{zoom}: simulation buffer too small {buffer}"
                    )
                print(
                    f"{name:22s} z{zoom} {record['cell_size_m']:>5.0f}m "
                    f"water={record['water_fraction']:.3f} "
                    f"model={record['coast_model']} mask={mask_source} "
                    f"buf={record['sim_buffer_cells']} "
                    f"t={record['seconds']:.2f}s",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{name} z{zoom}: {exc}")
                print(f"FAIL {name} z{zoom}: {exc}", flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {"samples": records, "failures": failures},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Wrote {args.output}; samples={len(records)} failures={len(failures)}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
