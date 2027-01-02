#!/usr/bin/env python3
"""Playwright visual review of the published Fishmap site across regions/zooms.

Unlike ``review_simulation_regions.py`` (which inspects the numerical solver
directly), this script drives the real published viewer with a browser:
it moves the Leaflet map to characteristic regions at each integer zoom level,
waits for the dynamic 2D nest slice/overlay/arrows/LINZ tiles to settle, and
captures full-page screenshots plus a compact DOM/slice state snapshot.

Requires the site to expose the review hook when opened with ``?review=1``
(``window.__fishmapReview``).  Outputs screenshots, contact sheets, summary
JSON and a markdown report under data/review/playwright-review.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(REPO_ROOT / "src"))
from review_simulation_regions import REGIONS  # noqa: E402

# Integer zooms because the published Leaflet viewer snaps zoom levels to 1.
LEVELS: tuple[dict[str, Any], ...] = (
    {"key": "z7-12.5km", "zoom": 7, "label": "zoom 7 · 12.5 km"},
    {"key": "z9-4km", "zoom": 9, "label": "zoom 9 · 4 km"},
    {"key": "z11-1km", "zoom": 11, "label": "zoom 11 · 1 km"},
    {"key": "z13-250m", "zoom": 13, "label": "zoom 13 · 250 m"},
    {"key": "z14-100m", "zoom": 14, "label": "zoom 14 · 100 m"},
)

EXPECTED_CELL_M = {
    7: 12500.0,
    9: 4000.0,
    11: 1000.0,
    13: 250.0,
    14: 100.0,
}

# Crop full desktop screenshot to the central map area for contact sheets.
CROP_BOX = (70, 35, 1210, 735)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _browser_executable(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    env = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if env and Path(env).exists():
        return env
    for candidate in (
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/home/kenny/.cache/ms-playwright/chromium-1140/chrome-linux/chrome",
    ):
        if Path(candidate).exists():
            return candidate
    return None


STATE_JS = """() => {
  const ref = window.__fishmapReview;
  if (!ref) return null;
  const s = ref.state;
  const map = ref.map;
  const ci = document.querySelector('#compute-indicator');
  const statusEl = document.querySelector('#map-status');
  const run = s.run || null;
  const slice = s.slice || null;
  return {
    center: map ? map.getCenter() : null,
    zoom: map ? map.getZoom() : null,
    runId: run ? run.run_id : null,
    runDynamic: !!(run && run.dynamic),
    nest: run ? (run.nest || null) : null,
    runSwitching: !!s.runSwitching,
    sliceRunId: slice ? slice.run_id : null,
    sliceTimeIndex: slice ? slice.time_index : null,
    timeIndex: s.timeIndex,
    time: run && run.times ? run.times[s.timeIndex] : null,
    computeHidden: ci ? ci.hidden : true,
    statusText: statusEl ? statusEl.textContent : '',
  };
}"""

DETAIL_JS = """() => {
  const ref = window.__fishmapReview;
  if (!ref) return null;
  const s = ref.state;
  const map = ref.map;
  const slice = s.slice;
  if (!slice) return null;
  const values = slice.values || [];
  const mask = slice.mask || [];
  let wet = 0, speedSum = 0, speedMax = 0;
  for (let i = 0; i < values.length; i += 1) {
    const v = values[i];
    if (mask[i] && v !== null && v !== undefined && Number.isFinite(v)) {
      wet += 1;
      speedSum += v;
      if (v > speedMax) speedMax = v;
    }
  }
  const b = s.run?.site?.wgs84_bounds;
  const c = map.getCenter();
  let centerValue = null;
  let centerMask = null;
  if (b && slice.nx && slice.ny) {
    const fx = (c.lng - b.west) / Math.max(b.east - b.west, 1e-9);
    const fy = (c.lat - b.south) / Math.max(b.north - b.south, 1e-9);
    const i = Math.max(0, Math.min(slice.nx - 1, Math.floor(fx * slice.nx)));
    const j = Math.max(0, Math.min(slice.ny - 1, Math.floor(fy * slice.ny)));
    const idx = j * slice.nx + i;
    centerValue = values[idx] ?? null;
    centerMask = mask[idx] ?? null;
  }
  const imgs = [...document.querySelectorAll('.leaflet-tile-pane img.leaflet-tile')];
  const incompleteTiles = imgs.filter((img) => !img.complete || img.naturalWidth === 0).length;
  const fieldTiles = [...document.querySelectorAll('canvas.field-tile')];
  const imageOverlays = [...document.querySelectorAll('img.field-overlay')];
  const overlays = fieldTiles.length ? fieldTiles : imageOverlays;
  const overlayLoaded = overlays.length > 0 && (
    fieldTiles.length
      ? fieldTiles.some((tile) => tile.width > 0 && tile.height > 0)
      : imageOverlays.every((img) => img.complete && img.naturalWidth > 0)
  );
  const mapEl = document.getElementById('map');
  const mapRect = mapEl ? mapEl.getBoundingClientRect() : null;
  let overlayRect = null;
  if (fieldTiles.length) {
    const rects = fieldTiles.map((tile) => tile.getBoundingClientRect());
    overlayRect = {
      left: Math.min(...rects.map((r) => r.left)),
      right: Math.max(...rects.map((r) => r.right)),
      top: Math.min(...rects.map((r) => r.top)),
      bottom: Math.max(...rects.map((r) => r.bottom)),
    };
  } else if (imageOverlays[0]) {
    overlayRect = imageOverlays[0].getBoundingClientRect();
  }
  const overlayCoversViewport = !!(
    mapRect &&
    overlayRect &&
    mapRect.width > 0 &&
    mapRect.height > 0 &&
    overlayRect.left <= mapRect.left + 2 &&
    overlayRect.right >= mapRect.right - 2 &&
    overlayRect.top <= mapRect.top + 2 &&
    overlayRect.bottom >= mapRect.bottom - 2
  );
  const arrowPaths = document.querySelectorAll('.leaflet-arrow-pane path.arrow-line').length;
  return {
    run_id: s.run?.run_id || null,
    slice_run_id: slice.run_id || null,
    site_id: s.run?.site?.site_id || null,
    nesting: s.run?.nest || null,
    status: document.querySelector('#map-status')?.textContent || '',
    time: s.run?.times?.[s.timeIndex] || null,
    time_index: s.timeIndex,
    nx: slice.nx,
    ny: slice.ny,
    dx: slice.dx,
    dy: slice.dy,
    x0: slice.x0,
    y0: slice.y0,
    coast_model: slice.coast_model || null,
    coast_model_label: slice.coast_model_label || null,
    coastline_metrics: slice.coastline_metrics || null,
    coast_mask_source: slice.coast_mask_source || null,
    parent_type: slice.parent_type || null,
    parent_dx: slice.parent_dx ?? null,
    parent_model: slice.parent_model || null,
    wind_wave: slice.wind_wave || null,
    sim_cells: slice.sim_cells || null,
    sim_buffer_cells: slice.sim_buffer_cells || null,
    display_cells: slice.display_cells || [slice.nx, slice.ny],
    map_viewport_px: mapRect ? [Math.round(mapRect.width), Math.round(mapRect.height)] : null,
    overlay_covers_viewport: overlayCoversViewport,
    wet_cells: wet,
    total_cells: values.length,
    wet_fraction: values.length ? wet / values.length : 0,
    speed_mean: wet ? speedSum / wet : 0,
    speed_max: speedMax,
    center_value: centerValue,
    center_mask: centerMask,
    map_center: c ? [c.lat, c.lng] : null,
    map_zoom: map ? map.getZoom() : null,
    linz_tiles: imgs.length,
    incomplete_linz_tiles: incompleteTiles,
    field_overlay_count: overlays.length,
    field_overlay_loaded: overlayLoaded,
    arrow_paths: arrowPaths,
    hires_mask_loaded: !!s.hiresMask,
  };
}"""


def wait_for_ready(page, *, timeout: float = 180.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last_sig = None
    stable = 0
    last_state = None
    while time.time() < deadline:
        state = page.evaluate(STATE_JS)
        if state:
            last_state = state
            status = str(state.get("statusText") or "")
            ready = bool(
                state.get("runId")
                and state.get("sliceRunId") == state.get("runId")
                and state.get("sliceTimeIndex") == state.get("timeIndex")
                and not state.get("runSwitching")
                and state.get("computeHidden")
                and "Loading" not in status
                and not status.startswith("Computing")
                and "failed" not in status.lower()
                and "Error:" not in status
            )
            center = state.get("center") or {}
            sig = (
                state.get("runId"),
                state.get("sliceRunId"),
                state.get("timeIndex"),
                state.get("zoom"),
                round(float(center.get("lat", 0.0)), 4),
                round(float(center.get("lng", 0.0)), 4),
            )
            if ready:
                if sig == last_sig:
                    stable += 1
                else:
                    stable = 0
                    last_sig = sig
                if stable >= 3:
                    return state
            else:
                stable = 0
        page.wait_for_timeout(250)
    raise TimeoutError(f"viewer did not settle: {last_state}")


def wait_visuals(page, timeout: float = 12.0) -> dict[str, Any]:
    # Wait until LINZ tiles and the field overlay image have decoded, but do
    # not fail the review if a tile 404/network error leaves one broken image.
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = page.evaluate(
            """() => {
              const imgs = [...document.querySelectorAll('.leaflet-tile-pane img.leaflet-tile')];
              const bad = imgs.filter((img) => !img.complete || img.naturalWidth === 0).length;
              const fieldTiles = [...document.querySelectorAll('canvas.field-tile')];
              const overlays = [...document.querySelectorAll('img.field-overlay')];
              const overlayReady = fieldTiles.length
                ? fieldTiles.some((tile) => tile.width > 0 && tile.height > 0)
                : overlays.length > 0 && overlays.every((img) => img.complete && img.naturalWidth > 0);
              return {tiles: imgs.length, bad, overlayReady};
            }"""
        )
        if info and info["tiles"] > 0 and info["bad"] == 0 and info["overlayReady"]:
            break
        page.wait_for_timeout(200)
    page.wait_for_timeout(350)
    return info or {}


def _crop_for_sheet(path: Path, out_path: Path) -> Path:
    image = Image.open(path).convert("RGB")
    w, h = image.size
    x0, y0, x1, y1 = CROP_BOX
    x1 = min(x1, w)
    y1 = min(y1, h)
    crop = image.crop((x0, y0, x1, y1))
    crop.save(out_path)
    return out_path


def render_region_sheet(
    region: dict[str, Any],
    crop_paths: list[Path],
) -> Image.Image:
    tiles = [Image.open(path).convert("RGB") for path in crop_paths]
    tile_w, tile_h = 340, int(340 * tiles[0].height / tiles[0].width)
    margin = 10
    title_h = 46
    width = margin + len(tiles) * (tile_w + margin)
    height = title_h + tile_h + margin * 2
    sheet = Image.new("RGB", (width, height), (10, 15, 22))
    draw = ImageDraw.Draw(sheet)
    draw.text(
        (margin, 8),
        f"{region['name']} ({region['lat']:.4f}, {region['lon']:.4f}) · {region['note']}",
        fill=(248, 250, 252),
        font=_font(17, bold=True),
    )
    for idx, (tile, level) in enumerate(zip(tiles, LEVELS)):
        x = margin + idx * (tile_w + margin)
        tile = tile.resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        sheet.paste(tile, (x, title_h))
        draw.rectangle((x, title_h, x + tile_w, title_h + 22), fill=(15, 23, 42))
        draw.text((x + 6, title_h + 4), level["label"], fill=(186, 230, 253), font=_font(12, bold=True))
    return sheet


def render_contact_sheet(
    title: str,
    regions: list[dict[str, Any]],
    crop_paths: dict[tuple[str, str], Path],
    *,
    tile_w: int = 300,
) -> Image.Image:
    first = Image.open(next(iter(crop_paths.values())))
    tile_h = int(tile_w * first.height / first.width)
    margin = 8
    title_h = 48
    width = margin + len(LEVELS) * (tile_w + margin)
    height = title_h + len(regions) * (tile_h + margin) + 12
    sheet = Image.new("RGB", (width, height), (10, 15, 22))
    draw = ImageDraw.Draw(sheet)
    draw.text((margin, 8), title, fill=(248, 250, 252), font=_font(20, bold=True))
    for ci, level in enumerate(LEVELS):
        x = margin + ci * (tile_w + margin)
        draw.text((x + 4, 30), level["label"], fill=(147, 197, 253), font=_font(12, bold=True))
    for ri, region in enumerate(regions):
        y = title_h + ri * (tile_h + margin)
        for ci, level in enumerate(LEVELS):
            x = margin + ci * (tile_w + margin)
            tile = Image.open(crop_paths[(region["id"], level["key"])]).convert("RGB")
            sheet.paste(
                tile.resize((tile_w, tile_h), Image.Resampling.LANCZOS),
                (x, y),
            )
        # row label strip at left/top of first tile
        draw.rectangle((margin, y, margin + 170, y + 20), fill=(15, 23, 42))
        draw.text((margin + 4, y + 3), region["name"], fill=(248, 250, 252), font=_font(11, bold=True))
    return sheet


def analyze_record(record: dict[str, Any]) -> list[dict[str, str]]:
    flags: list[dict[str, str]] = []
    slice_info = record.get("slice") or {}
    if not slice_info.get("run_id"):
        flags.append({"severity": "warning", "code": "no_slice", "detail": "no slice state in browser"})
    if slice_info.get("slice_run_id") != slice_info.get("run_id"):
        flags.append({"severity": "warning", "code": "slice_run_mismatch", "detail": "state.slice.run_id != state.run.run_id"})
    if record["level"]["zoom"] >= 7 and not record.get("run_dynamic"):
        flags.append({"severity": "warning", "code": "not_dynamic", "detail": "viewer run is not a dynamic nest at zoom >= 7"})
    expected_nest = EXPECTED_CELL_M.get(int(record["level"]["zoom"]))
    nest = slice_info.get("nesting") or {}
    cell = nest.get("cell_size_m")
    if expected_nest is not None and cell is not None and abs(float(cell) - expected_nest) > 1e-6:
        flags.append({"severity": "warning", "code": "cell_size_mismatch", "detail": f"expected {expected_nest} m, got {cell}"})
    if not slice_info.get("coast_model_label"):
        flags.append({"severity": "warning", "code": "missing_model_label", "detail": "no coast_model_label in slice"})
    if not slice_info.get("wind_wave"):
        flags.append({"severity": "warning", "code": "missing_wind_wave", "detail": "no wind_wave metadata in slice"})
    if not slice_info.get("field_overlay_loaded"):
        flags.append({"severity": "warning", "code": "field_overlay_missing", "detail": "field overlay image not loaded"})
    if (
        slice_info.get("field_overlay_loaded")
        and slice_info.get("overlay_covers_viewport") is False
        and (slice_info.get("nesting") or {}).get("viewport_adaptive", True) is not False
    ):
        size = slice_info.get("map_viewport_px") or []
        flags.append(
            {
                "severity": "warning",
                "code": "field_overlay_not_covering_viewport",
                "detail": (
                    f"display grid {slice_info.get('nx')}×{slice_info.get('ny')} "
                    f"does not cover the {size[0] if len(size) > 0 else '?'}×"
                    f"{size[1] if len(size) > 1 else '?'} map viewport"
                ),
            }
        )
    if slice_info.get("arrow_paths", 0) <= 0:
        flags.append({"severity": "warning", "code": "no_arrows", "detail": "no arrow path found in viewer"})
    if slice_info.get("incomplete_linz_tiles", 0) > 0:
        flags.append(
            {"severity": "info", "code": "linz_tiles_incomplete", "detail": f"{slice_info.get('incomplete_linz_tiles')} LINZ tile(s) incomplete"}
        )
    status = str(slice_info.get("status") or "")
    if "failed" in status.lower() or "error" in status.lower():
        flags.append({"severity": "warning", "code": "status_error", "detail": status})
    if slice_info.get("wet_fraction", 1.0) <= 0.0:
        flags.append({"severity": "warning", "code": "all_dry", "detail": "viewer slice has no wet cells"})
    if slice_info.get("wet_fraction", 1.0) > 0 and slice_info.get("speed_mean", 0.0) < 0.005:
        flags.append({"severity": "warning", "code": "stagnant_view", "detail": f"browser slice mean speed={slice_info.get('speed_mean'):.4f} m/s"})
    return flags


def render_review_md(metadata: dict[str, Any], records: list[dict[str, Any]]) -> str:
    lines = [
        "# Playwright published-site visual review (auto-generated)",
        "",
        f"- Base URL: {metadata['base_url']}",
        f"- Generated: {metadata['generated_at']}",
        f"- Viewport: {metadata['viewport']} · browser timezone `{metadata['timezone']}`",
        f"- Levels: {', '.join(level['label'] for level in LEVELS)}",
        "",
        "## Automatic warnings",
        "",
    ]
    warnings = []
    for rec in records:
        for flag in rec["flags"]:
            if flag["severity"] == "warning":
                warnings.append(
                    f"- **{rec['region_name']} · {rec['level']['key']}**: `{flag['code']}` — {flag['detail']}"
                )
    lines.extend(warnings or ["- None"])
    lines += [
        "",
        "## Region × zoom summary",
        "",
        "| Region | Level | Model | Parent | Grid | wet% | v mean/max | arrows | overlay | tiles | flags |",
        "|---|---|---|---|---|---:|---:|---:|---|---:|---|",
    ]
    for rec in records:
        s = rec["slice"]
        nest = s.get("nesting") or {}
        model = s.get("coast_model_label") or "—"
        parent = s.get("parent_dx")
        parent_txt = f"{int(round(parent))}m" if parent else "—"
        flags = ", ".join(sorted({f["code"] for f in rec["flags"]})) or "—"
        grid_txt = f"{s.get('nx')}×{s.get('ny')}"
        lines.append(
            f"| {rec['region_name']} | {rec['level']['key']} | {model} | {parent_txt} | {grid_txt} | "
            f"{100*s.get('wet_fraction', 0):.0f} | {s.get('speed_mean', 0):.2f}/{s.get('speed_max', 0):.2f} | "
            f"{s.get('arrow_paths', 0)} | {s.get('field_overlay_loaded')} | "
            f"{s.get('linz_tiles', 0) - s.get('incomplete_linz_tiles', 0)}/{s.get('linz_tiles', 0)} | {flags} |"
        )
    lines.append("")
    lines.append("## Screenshots")
    lines.append("")
    for rec in records:
        lines.append(f"- {rec['region_name']} · {rec['level']['key']}: `{rec['screenshot']}`")
    lines.append("")
    return "\n".join(lines)


def render_index_html(metadata: dict[str, Any], records: list[dict[str, Any]], sheets: list[str]) -> str:
    rows = []
    for rec in records:
        s = rec["slice"]
        flags = ", ".join(sorted({f["code"] for f in rec["flags"]})) or "—"
        label = s.get("coast_model_label") or "—"
        rows.append(
            "<tr>"
            f"<td>{html.escape(rec['region_name'])}</td>"
            f"<td>{html.escape(rec['level']['label'])}</td>"
            f"<td>{html.escape(label)}</td>"
            f"<td>{s.get('speed_mean', 0):.2f}</td>"
            f"<td>{s.get('arrow_paths', 0)}</td>"
            f"<td>{html.escape(flags)}</td>"
            "</tr>"
        )
    sheet_html = "".join(
        f'<h2>{html.escape(Path(name).stem)}</h2><img src="{html.escape(name)}" style="max-width:100%;border:1px solid #334155">'
        for name in sheets
    )
    links = "".join(
        f'<li><a href="{html.escape(rec["screenshot"])}">{html.escape(rec["region_name"])} · {html.escape(rec["level"]["key"])}</a></li>'
        for rec in records
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Fishmap Playwright review</title>
<style>body{{background:#0b1220;color:#e2e8f0;font-family:system-ui,sans-serif;margin:24px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{border:1px solid #334155;padding:5px 7px;text-align:left}}th{{background:#1e293b}}
</style></head><body>
<h1>Fishmap published-site visual review</h1>
<p>{html.escape(metadata['generated_at'])} · {html.escape(metadata['base_url'])} · viewport {html.escape(metadata['viewport'])}</p>
{sheet_html}
<h2>All screenshots</h2><ul>{links}</ul>
<h2>Summary</h2>
<table><thead><tr><th>Region</th><th>Level</th><th>Model</th><th>v mean</th><th>arrows</th><th>flags</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
</body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="https://fishmap.lifejourney.today")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--time-index", type=int, default=9)
    parser.add_argument("--limit-regions", type=int, default=None)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=860)
    parser.add_argument("--browser-executable", default=None)
    parser.add_argument("--headful", action="store_true")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    url = base + ("&" if "?" in base else "?") + "review=1"
    regions = list(REGIONS[: args.limit_regions] if args.limit_regions else REGIONS)
    out = args.output_dir or (
        REPO_ROOT / "data" / "review" / "playwright-review" / f"time{args.time_index}-{time.strftime('%Y%m%d')}"
    )
    (out / "screens").mkdir(parents=True, exist_ok=True)
    (out / "crops").mkdir(parents=True, exist_ok=True)
    (out / "regions").mkdir(parents=True, exist_ok=True)
    (out / "sheets").mkdir(parents=True, exist_ok=True)

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    records: list[dict[str, Any]] = []
    started = time.time()

    executable = _browser_executable(args.browser_executable)
    launch_kwargs: dict[str, Any] = {
        "headless": not args.headful,
        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
    }
    if executable:
        launch_kwargs["executable_path"] = executable

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            viewport={"width": args.width, "height": args.height},
            timezone_id="Pacific/Auckland",
            locale="en-NZ",
        )
        page = context.new_page()
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url}"))

        print(f"Opening {url}", flush=True)
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        try:
            page.wait_for_function(
                "() => Boolean(window.__fishmapReview && window.__fishmapReview.state && window.__fishmapReview.state.run && window.__fishmapReview.state.slice)",
                timeout=90000,
            )
        except PlaywrightTimeoutError as exc:
            raise SystemExit(
                f"Review hook did not initialize. Is the deployed site updated with ?review=1 support? {exc}"
            ) from exc
        # Wait for the initial viewport to settle onto its dynamic run first;
        # otherwise setting an index against the shorter 6-hourly macro run
        # before the nest activates would map to the wrong hourly frame.
        page.wait_for_function(
            "() => { const s=window.__fishmapReview.state; return Boolean(s.run?.dynamic && s.slice?.run_id === s.run?.run_id); }",
            timeout=90000,
        )
        page.wait_for_timeout(500)
        page.evaluate(
            "(index) => window.__fishmapReview.setTimeIndex(index)", args.time_index
        )
        page.wait_for_timeout(400)
        wait_for_ready(page)
        wait_visuals(page)

        for ri, region in enumerate(regions, start=1):
            region_crops: list[Path] = []
            for level in LEVELS:
                key = level["key"]
                print(
                    f"[{ri}/{len(regions)}] {region['name']:24s} {level['label']}",
                    flush=True,
                )
                t0 = time.time()
                page.evaluate(
                    "(args) => window.__fishmapReview.setView(args.lat, args.lon, args.zoom)",
                    {"lat": region["lat"], "lon": region["lon"], "zoom": level["zoom"]},
                )
                # Pick up the map move and any nest resolve / slice load.
                page.wait_for_timeout(350)
                try:
                    wait_for_ready(page, timeout=180.0)
                except TimeoutError as exc:
                    console_errors.append(f"{region['id']} z{level['zoom']}: {exc}")
                wait_visuals(page, timeout=10.0)
                detail = page.evaluate(DETAIL_JS) or {}
                screenshot_rel = f"screens/{region['id']}-{key}.png"
                screenshot_path = out / screenshot_rel
                page.screenshot(path=str(screenshot_path), full_page=False)
                crop_rel = f"crops/{region['id']}-{key}.png"
                crop_path = out / crop_rel
                _crop_for_sheet(screenshot_path, crop_path)
                region_crops.append(crop_path)
                state = page.evaluate(STATE_JS) or {}
                record = {
                    "region_id": region["id"],
                    "region_name": region["name"],
                    "lat": region["lat"],
                    "lon": region["lon"],
                    "expect": region["expect"],
                    "level": dict(level),
                    "time_index": args.time_index,
                    "run_dynamic": bool(state.get("runDynamic")),
                    "state": state,
                    "slice": detail,
                    "screenshot": screenshot_rel,
                    "crop": crop_rel,
                    "runtime_seconds": round(time.time() - t0, 2),
                }
                record["flags"] = analyze_record(record)
                records.append(record)
                print(
                    f"    model={detail.get('coast_model_label')} parent={detail.get('parent_dx')} "
                    f"wet={detail.get('wet_fraction', 0):.2f} v={detail.get('speed_mean', 0):.2f} "
                    f"arrows={detail.get('arrow_paths')} overlay={detail.get('field_overlay_loaded')} "
                    f"tiles={detail.get('linz_tiles',0)-detail.get('incomplete_linz_tiles',0)}/{detail.get('linz_tiles',0)} "
                    f"flags={','.join(f['code'] for f in record['flags']) or '-'} ({record['runtime_seconds']:.1f}s)",
                    flush=True,
                )
            region_sheet = render_region_sheet(region, region_crops)
            region_sheet.save(out / "regions" / f"{region['id']}.png")

        # contact sheets of 5 regions each
        crop_paths = {
            (rec["region_id"], rec["level"]["key"]): out / rec["crop"] for rec in records
        }
        sheet_files: list[str] = []
        for gi in range(0, len(regions), 5):
            group = regions[gi : gi + 5]
            sheet_name = f"sheets/sheet_{gi // 5 + 1}.png"
            sheet = render_contact_sheet(
                f"Published site visual review · {regions[0]['name']} group · {args.base_url}",
                group,
                crop_paths,
            )
            sheet.save(out / sheet_name)
            sheet_files.append(sheet_name)
        browser.close()

    metadata = {
        "base_url": args.base_url,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "viewport": f"{args.width}×{args.height}",
        "timezone": "Pacific/Auckland",
        "time_index": args.time_index,
        "levels": [dict(level) for level in LEVELS],
        "regions": [dict(region) for region in regions],
        "elapsed_seconds": round(time.time() - started, 2),
        "console_errors": console_errors,
        "page_errors": page_errors,
        "failed_requests": failed_requests,
    }
    (out / "summary.json").write_text(
        json.dumps({"metadata": metadata, "records": records}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out / "review.md").write_text(render_review_md(metadata, records), encoding="utf-8")
    (out / "index.html").write_text(render_index_html(metadata, records, sheet_files), encoding="utf-8")
    print(f"Wrote Playwright review: {out} ({metadata['elapsed_seconds']:.1f}s)")
    print(f"  {out / 'review.md'}")
    print(f"  {out / 'index.html'}")
    for name in sheet_files:
        print(f"  {out / name}")
    if console_errors or page_errors:
        print(f"  console errors: {len(console_errors)}, page errors: {len(page_errors)}")


if __name__ == "__main__":
    main()
