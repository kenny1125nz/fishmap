"""Small CNN for shoreline shallow-depth estimation (POC).

Input: a small RGB patch from LINZ zoom-19 aerial imagery centred on a 10 m
detail cell. Output: depth below chart datum (metres). Trained offline on
GWRC chart-depth samples in shoreline boxes; inference is optional and falls
back to the existing deterministic shoreline POC if torch/checkpoint is absent.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np

try:
    import torch
    import torch.nn as nn
except Exception:  # pragma: no cover - optional ML dependency
    torch = None
    nn = None

from fishmap.config import REPO_ROOT

PATCH_SIZE = 96
MODEL_PATH = REPO_ROOT / "data" / "models" / "shoreline-depth-cnn.pt"
METRICS_PATH = REPO_ROOT / "data" / "models" / "shoreline-depth-cnn.json"
DENSE_MODEL_PATH = REPO_ROOT / "data" / "models" / "shoreline-depth-unet.pt"
DENSE_METRICS_PATH = REPO_ROOT / "data" / "models" / "shoreline-depth-unet.json"

_MODEL_CACHE: dict[str, dict[str, Any]] = {}
_DENSE_MODEL_CACHE: dict[str, dict[str, Any]] = {}


if nn is not None:

    class ShorelineDepthCNN(nn.Module):
        def __init__(self, dropout: float = 0.12):
            super().__init__()
            self.features = nn.Sequential(
                nn.Conv2d(3, 16, 3, padding=1),
                nn.BatchNorm2d(16),
                nn.ReLU(),
                nn.MaxPool2d(2),
                nn.Conv2d(16, 32, 3, padding=1),
                nn.BatchNorm2d(32),
                nn.ReLU(),
                nn.MaxPool2d(2),
                nn.Conv2d(32, 64, 3, padding=1),
                nn.BatchNorm2d(64),
                nn.ReLU(),
                nn.MaxPool2d(2),
                nn.Conv2d(64, 96, 3, padding=1),
                nn.BatchNorm2d(96),
                nn.ReLU(),
                nn.MaxPool2d(2),
                nn.Conv2d(96, 128, 3, padding=1),
                nn.BatchNorm2d(128),
                nn.ReLU(),
            )
            self.head = nn.Sequential(
                nn.AdaptiveAvgPool2d(1),
                nn.Flatten(),
                nn.Dropout(dropout),
                nn.Linear(128, 64),
                nn.ReLU(),
                nn.Dropout(dropout),
                nn.Linear(64, 1),
            )

        def forward(self, x):
            return self.head(self.features(x)).squeeze(-1)

    class _ConvBlock(nn.Module):
        def __init__(self, in_channels: int, out_channels: int):
            super().__init__()
            self.block = nn.Sequential(
                nn.Conv2d(in_channels, out_channels, 3, padding=1),
                nn.BatchNorm2d(out_channels),
                nn.ReLU(inplace=True),
                nn.Conv2d(out_channels, out_channels, 3, padding=1),
                nn.BatchNorm2d(out_channels),
                nn.ReLU(inplace=True),
            )

        def forward(self, x):
            return self.block(x)

    class DenseDepthUNet(nn.Module):
        """Dense per-pixel log-depth U-Net (stride-4 decoder upsampling)."""

        def __init__(self, dropout: float = 0.1):
            super().__init__()
            self.enc1 = _ConvBlock(3, 16)
            self.enc2 = _ConvBlock(16, 32)
            self.enc3 = _ConvBlock(32, 64)
            self.bottleneck = nn.Sequential(
                _ConvBlock(64, 128), nn.Dropout2d(dropout)
            )
            self.pool = nn.MaxPool2d(2)
            self.dec3 = _ConvBlock(128 + 64, 64)
            self.dec2 = _ConvBlock(64 + 32, 32)
            self.dec1 = _ConvBlock(32 + 16, 16)
            self.out = nn.Conv2d(16, 1, 1)

        @staticmethod
        def _up_to(x, size):
            return nn.functional.interpolate(
                x, size=size, mode="bilinear", align_corners=False
            )

        def forward(self, x):
            e1 = self.enc1(x)
            e2 = self.enc2(self.pool(e1))
            e3 = self.enc3(self.pool(e2))
            b = self.bottleneck(self.pool(e3))
            d3 = self.dec3(
                torch.cat([self._up_to(b, e3.shape[-2:]), e3], dim=1)
            )
            d2 = self.dec2(
                torch.cat([self._up_to(d3, e2.shape[-2:]), e2], dim=1)
            )
            d1 = self.dec1(
                torch.cat([self._up_to(d2, e1.shape[-2:]), e1], dim=1)
            )
            return self.out(d1).squeeze(1)


def torch_available() -> bool:
    return torch is not None


def extract_cell_patches(
    chosen: dict[str, Any],
    *,
    gx0: int,
    gy0: int,
    gx1: int,
    gy1: int,
    patch_size: int = PATCH_SIZE,
) -> np.ndarray:
    """Extract a centred aerial RGB patch for each local 10 m grid cell.

    Returns uint8 array ``(ny, nx, patch_size, patch_size, 3)`` in model-cell
    orientation (j=0 south).
    """
    nx = gx1 - gx0
    ny = gy1 - gy0
    arr = chosen["arr"]
    height, width = arr.shape[:2]
    crop_x0, crop_y0, _crop_x1, _crop_y1 = chosen["crop_world"]
    bx0, by0, bx1, by1 = chosen["box_world"]
    half = patch_size // 2
    patches = np.zeros((ny, nx, patch_size, patch_size, 3), dtype=np.uint8)
    for j in range(ny):
        y_world = by0 + (1.0 - (j + 0.5) / ny) * (by1 - by0)
        cy = int(round(y_world - crop_y0 - 0.5))
        for i in range(nx):
            x_world = bx0 + ((i + 0.5) / nx) * (bx1 - bx0)
            cx = int(round(x_world - crop_x0 - 0.5))
            y0 = cy - half
            x0 = cx - half
            y1 = y0 + patch_size
            x1 = x0 + patch_size
            sy0 = max(0, y0)
            sx0 = max(0, x0)
            sy1 = min(height, y1)
            sx1 = min(width, x1)
            if sy1 <= sy0 or sx1 <= sx0:
                continue
            patch = arr[sy0:sy1, sx0:sx1, :]
            canvas = np.zeros((patch_size, patch_size, 3), dtype=np.float32)
            dy = sy0 - y0
            dx = sx0 - x0
            canvas[dy : dy + patch.shape[0], dx : dx + patch.shape[1], :] = patch
            patches[j, i] = np.clip(canvas, 0, 255).astype(np.uint8)
    return patches


def normalize_patches(
    patches: np.ndarray, mean: np.ndarray, std: np.ndarray
) -> np.ndarray:
    arr = patches.astype(np.float32) / 255.0
    return (arr - mean) / np.maximum(std, 1e-5)


def load_model(
    model_path: Path | str | None = None,
    metrics_path: Path | str | None = None,
) -> dict[str, Any] | None:
    if torch is None:
        return None
    path = Path(model_path) if model_path is not None else MODEL_PATH
    if not path.exists():
        return None
    key = f"{path}:{path.stat().st_mtime_ns}"
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    try:
        checkpoint = torch.load(path, map_location="cpu", weights_only=False)
        cfg = checkpoint.get("config", {})
        patch_size = int(cfg.get("patch_size", PATCH_SIZE))
        model = ShorelineDepthCNN(dropout=float(cfg.get("dropout", 0.12)))
        model.load_state_dict(checkpoint["state_dict"])
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        model.to(device)
        model.eval()
        metrics = {}
        mpath = Path(metrics_path) if metrics_path is not None else METRICS_PATH
        if mpath.exists():
            try:
                metrics = json.loads(mpath.read_text(encoding="utf-8"))
            except ValueError:
                metrics = {}
        bundle = {
            "model": model,
            "device": device,
            "patch_size": patch_size,
            "mean": np.asarray(cfg.get("mean", [0.5, 0.5, 0.5]), dtype=np.float32),
            "std": np.asarray(cfg.get("std", [0.25, 0.25, 0.25]), dtype=np.float32),
            "metrics": metrics,
            "model_path": str(path),
        }
        _MODEL_CACHE[key] = bundle
        return bundle
    except Exception:
        return None


def load_dense_model(
    model_path: Path | str | None = None,
    metrics_path: Path | str | None = None,
) -> dict[str, Any] | None:
    if torch is None:
        return None
    path = Path(model_path) if model_path is not None else DENSE_MODEL_PATH
    if not path.exists():
        return None
    key = f"dense:{path}:{path.stat().st_mtime_ns}"
    if key in _DENSE_MODEL_CACHE:
        return _DENSE_MODEL_CACHE[key]
    try:
        checkpoint = torch.load(path, map_location="cpu", weights_only=False)
        cfg = checkpoint.get("config", {})
        model = DenseDepthUNet(dropout=float(cfg.get("dropout", 0.1)))
        model.load_state_dict(checkpoint["state_dict"])
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        model.to(device)
        model.eval()
        metrics = {}
        mpath = Path(metrics_path) if metrics_path is not None else DENSE_METRICS_PATH
        if mpath.exists():
            try:
                metrics = json.loads(mpath.read_text(encoding="utf-8"))
            except ValueError:
                metrics = {}
        bundle = {
            "model": model,
            "device": device,
            "mean": np.asarray(cfg.get("mean", [0.5, 0.5, 0.5]), dtype=np.float32),
            "std": np.asarray(cfg.get("std", [0.25, 0.25, 0.25]), dtype=np.float32),
            "metrics": metrics,
            "model_path": str(path),
        }
        _DENSE_MODEL_CACHE[key] = bundle
        return bundle
    except Exception:
        return None


def predict_dense_depth(
    image: np.ndarray,
    bundle: dict[str, Any],
    *,
    mc_samples: int = 4,
    tile_size: int = 512,
    overlap: int = 48,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Predict dense log-depth uncertainty and depth for a box aerial image."""
    if torch is None or image.size == 0:
        return None
    model = bundle["model"]
    device = bundle["device"]
    mean = bundle["mean"]
    std = bundle["std"]
    height, width = image.shape[:2]
    samples_mean = np.zeros((height, width), dtype=np.float64)
    samples_var = np.zeros((height, width), dtype=np.float64)
    samples_count = np.zeros((height, width), dtype=np.float64)
    stride = max(1, tile_size - overlap)
    model.eval()
    # MC dropout in bottleneck via Dropout2d
    for module in model.modules():
        if isinstance(module, nn.Dropout2d):
            module.train()
    for y0 in range(0, height, stride):
        y1 = min(height, y0 + tile_size)
        if y1 - y0 < tile_size and y0 > 0:
            y0 = max(0, y1 - tile_size)
        for x0 in range(0, width, stride):
            x1 = min(width, x0 + tile_size)
            if x1 - x0 < tile_size and x0 > 0:
                x0 = max(0, x1 - tile_size)
            tile = image[y0:y1, x0:x1, :].astype(np.float32)
            # accumulate MC samples for this tile
            padded_h = ((tile.shape[0] + 7) // 8) * 8
            padded_w = ((tile.shape[1] + 7) // 8) * 8
            # pad before normalize to avoid edge artifacts in reflect
            canvas = np.pad(
                tile,
                ((0, padded_h - tile.shape[0]), (0, padded_w - tile.shape[1]), (0, 0)),
                mode="reflect",
            )
            norm = normalize_patches(canvas, mean, std)
            tensor = (
                torch.from_numpy(norm).permute(2, 0, 1).unsqueeze(0).to(device)
            )
            outputs = []
            with torch.no_grad():
                for _ in range(max(1, mc_samples)):
                    out = model(tensor).squeeze(0).squeeze(0).cpu().numpy()
                    outputs.append(out[: tile.shape[0], : tile.shape[1]])
            stack = np.stack(outputs, axis=0)
            tile_mean = stack.mean(axis=0)
            tile_var = stack.var(axis=0)
            th, tw = y1 - y0, x1 - x0
            samples_mean[y0:y1, x0:x1] += tile_mean[:th, :tw]
            samples_var[y0:y1, x0:x1] += tile_var[:th, :tw]
            samples_count[y0:y1, x0:x1] += 1.0
    model.eval()
    count = np.maximum(samples_count, 1.0)
    mean_log = samples_mean / count
    var_log = samples_var / count
    depth = np.exp(np.clip(mean_log, math.log(0.15), math.log(60.0)))
    log_std = np.sqrt(np.maximum(var_log, 0.0))
    if (samples_count <= 0).any():
        depth[samples_count <= 0] = np.nan
    return depth.astype(np.float64), log_std.astype(np.float64)


def predict_depth(
    patches: np.ndarray,
    bundle: dict[str, Any],
    *,
    mc_samples: int = 8,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Predict depth (m) and log-space uncertainty for patches.

    ``patches`` has shape ``(n, patch_size, patch_size, 3)`` uint8/float.
    Returns ``(mean_depth_m, log_std)`` arrays of shape ``(n,)``.
    """
    if torch is None or patches.size == 0:
        return None
    model = bundle["model"]
    device = bundle["device"]
    mean = bundle["mean"]
    std = bundle["std"]
    normalized = normalize_patches(patches, mean, std)
    tensor = torch.from_numpy(normalized).permute(0, 3, 1, 2).to(device)
    model.eval()
    for module in model.modules():
        if isinstance(module, nn.Dropout):
            module.train()
    outputs = []
    with torch.no_grad():
        samples = max(1, int(mc_samples))
        for _ in range(samples):
            log_depth = model(tensor).detach().cpu().numpy()
            outputs.append(log_depth)
    stacked = np.stack(outputs, axis=0)
    mean_log = stacked.mean(axis=0)
    std_log = stacked.std(axis=0)
    # restore deterministic eval mode
    model.eval()
    depth = np.exp(np.clip(mean_log, math.log(0.1), math.log(60.0)))
    return depth.astype(np.float64), std_log.astype(np.float64)
