#!/usr/bin/env python3
"""Fetch the LINZ Basemaps aerial tile pyramid for a configured area.

The tiles are the same official LINZ Basemaps layer that Sea Map uses, pulled
directly from LINZ. Uses Standard Access with a locally generated dynamic API
key unless LINZ_API_KEY is set. Downloads are paced below the Standard Access
limit and are resumable.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sources" / "linz-aerial-wellington-harbour.yaml"
USER_AGENT = "fishmap-hobby/0.1 (local research; LINZ Basemaps Standard Access)"

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _redact(text: str) -> str:
    return re.sub(r"(api=)[^&\s]+", r"\1<redacted>", text)


def new_standard_api_key() -> str:
    """Create a Standard Access dynamic key in the same format as the LINZ web app.

    Standard Access keys are client-generated ULIDs with a leading ``c`` and are
    valid for 30 days. See basemaps.linz.govt.nz technical documentation.
    """
    timestamp_ms = int(time.time() * 1000)
    time_part = []
    for _ in range(10):
        time_part.append(_CROCKFORD[timestamp_ms % 32])
        timestamp_ms //= 32
    random_part = "".join(secrets.choice(_CROCKFORD) for _ in range(16))
    return ("c" + "".join(reversed(time_part)) + random_part).lower()


def lon_to_tile_x(lon: float, zoom: int) -> int:
    return math.floor((lon + 180.0) / 360.0 * (2**zoom))


def lat_to_tile_y(lat: float, zoom: int) -> int:
    lat_rad = math.radians(lat)
    return math.floor(
        (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2**zoom)
    )


@dataclass(frozen=True)
class Tile:
    z: int
    x: int
    y: int


def plan_tiles(bounds: dict[str, float], zooms: list[int]) -> dict[int, dict[str, Any]]:
    plan: dict[int, dict[str, Any]] = {}
    for z in zooms:
        x_min = lon_to_tile_x(bounds["west"], z)
        x_max = lon_to_tile_x(bounds["east"], z)
        y_min = lat_to_tile_y(bounds["north"], z)
        y_max = lat_to_tile_y(bounds["south"], z)
        plan[z] = {
            "x_min": x_min,
            "x_max": x_max,
            "y_min": y_min,
            "y_max": y_max,
            "count": (x_max - x_min + 1) * (y_max - y_min + 1),
        }
    return plan


class RateLimiter:
    def __init__(self, requests_per_second: float):
        self._interval = 1.0 / requests_per_second
        self._lock = threading.Lock()
        self._next_start = time.monotonic()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            sleep_for = max(0.0, self._next_start - now)
            self._next_start = max(now, self._next_start) + self._interval
        if sleep_for > 0:
            time.sleep(sleep_for)


def is_valid_webp(path: Path) -> bool:
    try:
        head = path.read_bytes()[:12]
    except OSError:
        return False
    return len(head) == 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def fetch_one(
    client: httpx.Client,
    limiter: RateLimiter,
    url: str,
    dest: Path,
    max_attempts: int,
) -> tuple[str, int, str]:
    """Return (status, bytes, message). Status is 'ok', 'missing', or 'failed'."""
    last_error = "unknown error"
    for attempt in range(1, max_attempts + 1):
        limiter.wait()
        try:
            response = client.get(url)
        except httpx.HTTPError as exc:
            last_error = _redact(f"{type(exc).__name__}: {exc}")
            time.sleep(min(2**attempt, 20))
            continue

        content_type = response.headers.get("content-type", "")
        if response.status_code == 200 and content_type.startswith("image/"):
            content = response.content
            if len(content) < 12 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
                last_error = f"unexpected image payload ({len(content)} bytes, {content_type})"
                time.sleep(min(2**attempt, 8))
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(content)
            tmp.replace(dest)
            return "ok", len(content), ""

        if response.status_code == 404:
            return "missing", 0, "404 No tile information found"

        if response.status_code == 429:
            retry_after = response.headers.get("retry-after")
            wait = float(retry_after) if retry_after else min(15 * attempt, 60)
            last_error = "429 rate limited"
            time.sleep(wait)
            continue

        if response.status_code == 400:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = response.text[:160]
            raise RuntimeError(
                "LINZ rejected the API key (HTTP 400): "
                f"{message}. Set LINZ_API_KEY to a fresh Standard Access key."
            )

        last_error = f"HTTP {response.status_code}: {response.text[:160]}"
        if response.status_code >= 500:
            time.sleep(min(2**attempt, 20))
            continue
        break

    return "failed", 0, last_error


def tile_url(base_url: str, tile: Tile, fmt: str, api_key: str) -> str:
    return f"{base_url}/{tile.z}/{tile.x}/{tile.y}.{fmt}?api={api_key}"


def fetch_tiles(
    config: dict[str, Any],
    *,
    api_key: str,
    force: bool,
    dry_run: bool,
) -> dict[str, Any]:
    source = config["source"]
    bounds = config["bounds"]
    zooms = [int(z) for z in config["zooms"]]
    output_dir = REPO_ROOT / config["output_dir"]
    download = config.get("download", {})
    rate = float(download.get("requests_per_second", 10))
    concurrency = int(download.get("concurrency", 8))
    timeout = float(download.get("timeout_seconds", 30))
    max_attempts = int(download.get("max_attempts", 5))

    plan = plan_tiles(bounds, zooms)
    total = sum(item["count"] for item in plan.values())
    print(
        f"Area: {config['area_id']} | zooms {zooms[0]}-{zooms[-1]} | "
        f"{total} tiles planned",
        flush=True,
    )
    for z in zooms:
        item = plan[z]
        print(
            f"  z{z}: x {item['x_min']}-{item['x_max']} "
            f"({item['x_max'] - item['x_min'] + 1}) "
            f"y {item['y_min']}-{item['y_max']} "
            f"({item['y_max'] - item['y_min'] + 1}) = {item['count']}",
            flush=True,
        )
    if dry_run:
        return {"plan": plan, "total": total, "dry_run": True}

    started_at = datetime.now(timezone.utc)
    started_monotonic = time.monotonic()
    limiter = RateLimiter(rate)
    limits = httpx.Limits(
        max_connections=concurrency + 2, max_keepalive_connections=concurrency
    )
    headers = {"User-Agent": USER_AGENT, "Accept": "image/webp,image/*;q=0.8"}

    pending: list[Tile] = []
    skipped = 0
    skipped_bytes = 0
    for z in zooms:
        item = plan[z]
        for x in range(item["x_min"], item["x_max"] + 1):
            for y in range(item["y_min"], item["y_max"] + 1):
                dest = output_dir / str(z) / str(x) / f"{y}.{source['format']}"
                if not force and is_valid_webp(dest):
                    skipped += 1
                    skipped_bytes += dest.stat().st_size
                else:
                    pending.append(Tile(z, x, y))

    print(
        f"Existing valid tiles: {skipped}; to fetch: {len(pending)} | "
        f"rate {rate}/s, concurrency {concurrency}",
        flush=True,
    )

    downloaded = 0
    downloaded_bytes = 0
    missing: list[str] = []
    failures: list[dict[str, str]] = []
    completed = 0
    last_report = time.monotonic()

    def worker(tile: Tile) -> tuple[Tile, str, int, str]:
        url = tile_url(source["base_url"], tile, source["format"], api_key)
        dest = output_dir / str(tile.z) / str(tile.x) / f"{tile.y}.{source['format']}"
        client = httpx.Client(
            timeout=timeout, limits=limits, headers=headers, follow_redirects=True
        )
        try:
            status, size, message = fetch_one(client, limiter, url, dest, max_attempts)
        finally:
            client.close()
        return tile, status, size, message

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {executor.submit(worker, tile): tile for tile in pending}
        try:
            for future in as_completed(futures):
                tile, status, size, message = future.result()
                completed += 1
                if status == "ok":
                    downloaded += 1
                    downloaded_bytes += size
                elif status == "missing":
                    missing.append(f"{tile.z}/{tile.x}/{tile.y}")
                else:
                    failures.append(
                        {
                            "tile": f"{tile.z}/{tile.x}/{tile.y}",
                            "error": message,
                        }
                    )
                now = time.monotonic()
                if completed % 100 == 0 or now - last_report >= 15:
                    elapsed = now - started_monotonic
                    rate_now = downloaded / elapsed if elapsed > 0 else 0
                    remaining = len(pending) - completed
                    eta = remaining / rate_now if rate_now > 0 else 0
                    print(
                        f"progress {completed}/{len(pending)} | ok {downloaded} | "
                        f"missing {len(missing)} | failed {len(failures)} | "
                        f"{downloaded_bytes / 1e6:.1f} MB | {rate_now:.1f} tiles/s | "
                        f"ETA {eta / 60:.1f} min",
                        flush=True,
                    )
                    last_report = now
        except KeyboardInterrupt:
            print("Interrupted; cancelling pending tiles...", flush=True)
            for future in futures:
                future.cancel()
            raise

    finished_at = datetime.now(timezone.utc)
    total_bytes = downloaded_bytes + skipped_bytes
    manifest = {
        "area_id": config["area_id"],
        "description": config.get("description", ""),
        "source": {
            **source,
            "url_template": f"{source['base_url']}/{{z}}/{{x}}/{{y}}.{source['format']}?api=<standard-key>",
            "api_access": "standard-dynamic",
        },
        "bounds": bounds,
        "zooms": zooms,
        "tile_plan": {str(z): plan[z] for z in zooms},
        "local": {
            "dir": config["output_dir"],
            "layout": "{z}/{x}/{y}.webp",
            "tile_matrix": source["tile_matrix"],
        },
        "fetched_at": finished_at.isoformat(),
        "started_at": started_at.isoformat(),
        "duration_seconds": round(time.monotonic() - started_monotonic, 1),
        "counts": {
            "planned": total,
            "downloaded": downloaded,
            "skipped_existing": skipped,
            "missing": len(missing),
            "failed": len(failures),
        },
        "bytes": {
            "downloaded": downloaded_bytes,
            "skipped_existing": skipped_bytes,
            "total": total_bytes,
        },
        "missing_tiles": missing[:200],
        "failures": failures[:200],
    }
    manifest_path = output_dir / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    attribution_path = output_dir / "ATTRIBUTION.txt"
    attribution_path.write_text(
        "LINZ Basemaps - Aerial Imagery Basemap\n"
        f"{source['attribution']}\n"
        + "\n".join(source["attribution_urls"])
        + "\n\n"
        "Tiles fetched directly from LINZ Basemaps Standard Access. Sea Map uses the "
        "same LINZ layer; this local cache is not from seamap.co.nz.\n"
        "Imagery dates vary by tile. Not for navigation.\n",
        encoding="utf-8",
    )
    print(
        f"Done in {manifest['duration_seconds']}s | downloaded {downloaded}, "
        f"skipped {skipped}, missing {len(missing)}, failed {len(failures)} | "
        f"{total_bytes / 1e6:.1f} MB | manifest: {manifest_path}",
        flush=True,
    )
    if failures:
        print("Some tiles failed; re-run the script to retry them.", flush=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--dry-run", action="store_true", help="Print tile counts only")
    parser.add_argument(
        "--force", action="store_true", help="Re-download tiles that already exist"
    )
    args = parser.parse_args()

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    api_key = os.environ.get("LINZ_API_KEY") or new_standard_api_key()
    fetch_tiles(config, api_key=api_key, force=args.force, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
