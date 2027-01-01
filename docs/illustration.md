# Illustrative Underwater Structure Generation (POC)

This is an optional, explicitly illustrative feature. It does **not** feed back
into the hydrodynamic simulation or fish model, and is not survey, navigation
or fishing-truth data.

## Why

Detailed shoreline bathymetry is weak, and a fake-precise 3D bathymetry mesh is
less useful than an interpretive underwater scene showing:

- likely rocky structure and reef margins,
- rough depth range,
- current direction/speed (surface vs near-bed).

The image is generated for visual context; actual numeric data is overlaid
deterministically by the viewer, and the user interprets it.

## Model and runtime

Primary provider: **Cloudflare Workers AI FLUX.2 [dev]**
(`@cf/black-forest-labs/flux-2-dev`) via the Cloudflare REST API.

- Request: multipart form-data with the **full scientific-cutaway reference
  prompt** (depth substituted from the detail box) and the **actual selected
  area LINZ aerial crop as `input_image_0` reference** (512×512 PNG), so the
  generated water/rock layout follows the real selected shoreline structure.
- Output: 1024×1024 image with cutaway, streamlines, plan/cross-section insets,
  labels/scale bar style; generation took ~18 s in local testing.
- Authentication: uses `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` env
  vars if set, otherwise the local Wrangler OAuth login
  (`~/.config/.wrangler/config/default.toml`). Account id is discovered via the
  Cloudflare API when needed.
- Cache: `data/cache/illustrations/{run_id}/` (gitignored).

Fallback chain if Cloudflare/FLUX.2 is unavailable:

1. local **SDXL-Turbo** scientific reference prompt (RTX 3060 / `diffusers`,
   512×512, ~0.75 s after load, cached under `data/cache/huggingface/`);
2. deterministic cross-section schematic image.

Optional Python extras: `pip install -e ".[ml]"` (torch, diffusers,
transformers, accelerate, safetensors, httpx).

## Prompt

The full reference prompt is sent (FLUX.2 accepts long prompts), substituting
the selected area's approximate mean depth:

```text
Create a scientifically styled 3D cutaway illustration of a shallow underwater
seabed beneath choppy, foamy ocean water, approximately <depth> metres deep.
The scene should feature: rocky outcrops aligned along an underwater feature;
an irregular rocky and sandy seabed; a transparent water column revealing the
underwater terrain; directional water currents flowing around and between the
rocky outcrops; colour-coded streamlines illustrating incoming currents,
accelerated flow, turbulent zones and swirling eddies; wave breaking and
white-water turbulence around the exposed rocks.
Use image 0 as the real aerial reference for the shoreline and rock/reef
layout: keep the water/rock spatial arrangement from the reference image.
Include scientific annotations: Incoming Wave / Current; Rocky Outcrop (near
surface); Turbulent Flow (eddies); Irregular Rocky Seabed; Water Depth
approximately <depth> m; Water velocity legend (0.0-1.0 m/s).
Composition: main 3D perspective cutaway view; smaller overhead plan-view
inset; smaller side cross-section inset; north arrow and illustrative 0-20 m
scale bar; professional marine engineering and coastal hydrodynamics
visualisation style; clear labels, realistic underwater textures and
scientific presentation quality.
```

## API

```http
POST /api/runs/{run_id}/illustration
Content-Type: application/json

{
  "gx0": 947,
  "gy0": 1203,
  "gx1": 957,
  "gy1": 1213,
  "time_index": 36,
  "cell_i": 4,
  "cell_j": 4,
  "seed": 999
}
```

The endpoint reads/creates the cached detail result, generates or loads a
cached illustration, and returns an image data URL plus summary statistics
(`depth_min/max`, current direction/speed, surface/bottom speed, rock cover),
model name, seed and an explicit illustrative disclaimer.

## Viewer

In the **Simulated 3D underwater structure** panel, the **Generate illustrative
underwater scene** button requests an illustration for the current detail
box/time and selected 10 m cell (if one is selected). The image is shown with:

- an “Illustrative / AI-generated · not to scale · not survey data” tag,
- deterministic neutral overlay text with time, depth range, rock cover, mean
  current direction/speed and surface/bed speeds,
- no fishing recommendations or interpretations; the user interprets the
  visual and context data.

Clicking **Regenerate** requests a new random seed. Images are cached per
detail box/time/cell/seed. The 3D structure view has an expand button (⤢) that
opens a large modal canvas, and the illustration can be expanded to a large
modal view by clicking the image or its ⤢ button. Close with ×, backdrop click
or Escape.

## Limitations

- Visual content is generative/illustrative: it uses the selected aerial crop
  as a reference but can still invent or misplace rocks, currents, whitewater
  and annotations.
- Generated labels/inset text may contain misspellings or pseudo-text; real
  numbers are supplied by the deterministic viewer overlay.
- It is for illustrative context only; do not use for navigation, safety or as
  an accurate bathymetry/current product.
- Cloudflare Workers AI calls depend on valid local Wrangler OAuth/API token
  permissions and account AI availability; failures fall back to local
  SDXL-Turbo / schematic.
