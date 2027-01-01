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

**Public site policy: local RTX 3060 only.** No external image API/token is
called when visitors press the illustration button. Stronger external APIs
(OpenAI GPT Image, Gemini Nano Banana, Cloudflare FLUX.2, etc.) can give better
prompt adherence, but wiring them into the public site would let visitors spend
the owner's tokens; any future external provider must be a private/rate-limited
server-side setup with explicit opt-in, not the public default.

- Model: local **SDXL-Turbo** (`stabilityai/sdxl-turbo`) via `diffusers`,
  RTX 3060 12 GB, 512×512, 2 steps, guidance 0.0; ~0.75 s after model load.
- Prompt: compressed scientific 3D-cutaway reference prompt (under the CLIP
  77-token window) with the selected area's approximate mean depth.
- It is prompt/illustration-driven and does **not** feed the selected aerial
  pixels into the model; layout/rock structure is approximate/hallucinated. The
  actual selected-area rock structure remains in the dense 3D structure view
  and deterministic overlay.
- Cache: generated PNGs in `data/cache/illustrations/{run_id}/`; model weights
  in `data/cache/huggingface/` (both gitignored).
- If torch/diffusers/model are unavailable, returns a deterministic
  cross-section schematic.

Optional Python extras: `pip install -e ".[ml]"` (torch, diffusers,
transformers, accelerate, safetensors).

## Prompt

The prompt follows the scientific cutaway reference composition and stays
under the CLIP token limit:

```text
Scientific 3D cutaway of shallow underwater seabed under choppy foamy ocean,
<depth> m deep, rocky outcrops, rocky sandy seabed, transparent water column,
colour-coded current streamlines and eddies, whitewater over rocks, plan-view
inset, cross-section inset, north arrow, scale bar, marine engineering
infographic, labels
```

SDXL-Turbo cannot reliably render exact text annotations or obey the full
composition; labels/insets may be stylized or pseudo-text. Real numeric data is
supplied by the deterministic viewer overlay.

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

In the **Simulated 3D underwater structure** view (opened from the cube icon
button beside the selected 10 m detail area), the **Generate illustrative
underwater scene** button requests an illustration for the current detail
box/time and selected 10 m cell (if one is selected). The image is shown with:

- an “Illustrative / AI-generated · not to scale · not survey data” tag,
- deterministic neutral overlay text with time, depth range, rock cover, mean
  current direction/speed and surface/bed speeds,
- no fishing recommendations or interpretations; the user interprets the
  visual and context data.

Clicking **Regenerate** requests a new random seed. Images are cached per
detail box/time/cell/seed. The 3D structure view opens in a large modal canvas
from the map icon button, and the illustration can be expanded to a large
modal view by clicking the image or its ⤢ button. Close with ×, backdrop click
or Escape.

## Limitations

- Visual content is generative/illustrative and can invent or misplace rocks,
  currents, whitewater and annotations; it is not conditioned on the selected
  aerial pixels.
- Generated labels/inset text may contain misspellings or pseudo-text; real
  numbers are supplied by the deterministic viewer overlay.
- It is for illustrative context only; do not use for navigation, safety or as
  an accurate bathymetry/current product.
- Public-site generation runs only on the local RTX 3060; this avoids spending
  owner API tokens. Local GPU availability affects whether generation succeeds
  (otherwise schematic fallback).
