#!/usr/bin/env python3
"""Train a dense per-aerial-pixel shoreline depth U-Net POC.

Input: aerial RGB box pixels (LINZ zoom-19).
Target: dense per-pixel log depth built from 10 m GWRC chart-depth cells
(nearest-cell upsampling for training only; at inference the U-Net predicts a
dense depth field per aerial pixel). Only valid wet/chart-water cells with low
rock cover are supervised.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from fishmap.query import rocks  # noqa: E402
from fishmap.query.detail import DetailService  # noqa: E402
from fishmap.query.shoreline_nn import (  # noqa: E402
    DENSE_METRICS_PATH,
    DENSE_MODEL_PATH,
    DenseDepthUNet,
    normalize_patches,
    predict_dense_depth,
)
from train_shoreline_depth import select_boxes  # noqa: E402

DATA_DIR = REPO_ROOT / "data" / "cache" / "shoreline_nn"
DENSE_DATASET_PATH = DATA_DIR / "dense_dataset.npz"
DENSE_BOXES_PATH = DATA_DIR / "dense_boxes.json"

CROP_SIZE = 128
CROPS_PER_BOX = 80


def load_box_training_arrays(
    service: DetailService,
    run,
    hires,
    i: int,
    j: int,
) -> dict | None:
    gx0 = i * 16 + 3
    gy0 = j * 16 + 3
    gx1 = gx0 + 10
    gy1 = gy0 + 10
    wet0 = service._local_wet_mask(run, gx0, gy0, 10, 10)
    if not wet0.any():
        return None
    depth0, depth_meta = service._local_depth(run, gx0, gy0, 10, 10, wet0)
    rock_fraction, _image, _meta = rocks.detect_rocks(
        run,
        gx0=gx0,
        gy0=gy0,
        gx1=gx1,
        gy1=gy1,
        hires_water=hires,
        enable_fetch=True,
    )
    rock_fraction = np.asarray(rock_fraction, dtype=np.float64)
    chosen = rocks.load_box_aerial(
        run, gx0=gx0, gy0=gy0, gx1=gx1, gy1=gy1, enable_fetch=True
    )
    if chosen is None:
        return None
    mx0, my0, mx1, my1 = rocks.box_pixel_bounds(chosen)
    image = chosen["arr"][my0:my1, mx0:mx1, :]
    image = np.clip(image, 0, 255).astype(np.uint8)
    height, width = image.shape[:2]
    col = np.clip(
        np.floor((np.arange(width) + 0.5) / width * 10).astype(np.int32), 0, 9
    )
    row = np.clip(
        np.floor((np.arange(height) + 0.5) / height * 10).astype(np.int32), 0, 9
    )
    cell_i, cell_row = np.meshgrid(col, row)
    cell_j = 9 - cell_row
    valid_cell = (
        wet0
        & ~(rock_fraction >= 0.25)
        & (rock_fraction < 0.15)
        & np.isfinite(depth0)
        & (depth0 >= 0.25)
    )
    target_depth = np.where(valid_cell, depth0, np.nan)[cell_j, cell_i]
    valid = valid_cell[cell_j, cell_i]
    target_log = np.zeros((height, width), dtype=np.float32)
    target_log[valid] = np.log(np.clip(target_depth[valid], 0.2, 60.0))
    return {
        "image": image,
        "target_log": target_log,
        "valid": valid,
        "depth0": depth0,
        "wet0": wet0,
        "valid_cell": valid_cell,
        "rock_fraction": rock_fraction,
        "cell_i": cell_i,
        "cell_j": cell_j,
        "depth_source": depth_meta.get("source"),
    }


def prepare_dataset(max_shore_boxes: int, max_deep_boxes: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    service = DetailService()
    run = service._get_run("wellington-tide-001")
    hires = service._hires_water_mask(run)
    boxes = select_boxes(max_shore_boxes, max_deep_boxes)
    rng = np.random.default_rng(42)
    patches: list[np.ndarray] = []
    targets: list[np.ndarray] = []
    valids: list[np.ndarray] = []
    box_ids: list[int] = []
    meta = []
    started = time.time()
    for box_idx, (i, j, kind) in enumerate(boxes):
        data = load_box_training_arrays(service, run, hires, i, j)
        if data is None:
            continue
        image = data["image"]
        target_log = data["target_log"]
        valid = data["valid"]
        height, width = image.shape[:2]
        if height <= CROP_SIZE or width <= CROP_SIZE:
            continue
        taken = 0
        attempts = 0
        while taken < CROPS_PER_BOX and attempts < CROPS_PER_BOX * 8:
            attempts += 1
            y0 = int(rng.integers(0, height - CROP_SIZE + 1))
            x0 = int(rng.integers(0, width - CROP_SIZE + 1))
            crop_valid = valid[y0 : y0 + CROP_SIZE, x0 : x0 + CROP_SIZE]
            if crop_valid.mean() < 0.25:
                continue
            patches.append(image[y0 : y0 + CROP_SIZE, x0 : x0 + CROP_SIZE])
            targets.append(
                target_log[y0 : y0 + CROP_SIZE, x0 : x0 + CROP_SIZE]
            )
            valids.append(crop_valid.astype(np.uint8))
            box_ids.append(box_idx)
            taken += 1
        meta.append(
            {
                "box_idx": box_idx,
                "macro_i": i,
                "macro_j": j,
                "kind": kind,
                "n_crops": taken,
                "image_size": [width, height],
            }
        )
        print(
            f"  dense box {box_idx + 1}/{len(boxes)} ({i},{j}) crops={taken} "
            f"total={len(patches)} {time.time() - started:.1f}s",
            flush=True,
        )
    if not patches:
        raise RuntimeError("No dense crops collected")
    patches_arr = np.stack(patches).astype(np.uint8)
    targets_arr = np.stack(targets).astype(np.float16)
    valids_arr = np.stack(valids).astype(np.uint8)
    box_ids_arr = np.asarray(box_ids, dtype=np.int32)
    np.savez_compressed(
        DENSE_DATASET_PATH,
        patches=patches_arr,
        targets=targets_arr,
        valids=valids_arr,
        box_ids=box_ids_arr,
    )
    DENSE_BOXES_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(
        f"Dense dataset: {len(patches_arr)} crops {patches_arr.shape} from "
        f"{len(meta)} boxes; saved {DENSE_DATASET_PATH}",
        flush=True,
    )


def train_dense(epochs: int = 50, seed: int = 42) -> dict:
    if not DENSE_DATASET_PATH.exists():
        raise FileNotFoundError(f"Run --prepare first: missing {DENSE_DATASET_PATH}")
    torch.manual_seed(seed)
    np.random.seed(seed)
    data = np.load(DENSE_DATASET_PATH)
    patches = data["patches"]
    targets = data["targets"].astype(np.float32)
    valids = data["valids"].astype(np.float32)
    box_ids = data["box_ids"]
    unique_boxes = np.unique(box_ids)
    val_boxes = set(unique_boxes[::5].tolist())
    val_mask = np.isin(box_ids, list(val_boxes))
    train_mask = ~val_mask
    if not val_mask.any() or not train_mask.any():
        raise RuntimeError("Empty dense train/val split")
    train_patches = patches[train_mask]
    val_patches = patches[val_mask]
    mean = (train_patches.reshape(-1, 3).mean(axis=0) / 255.0).astype(np.float32)
    std = (train_patches.reshape(-1, 3).std(axis=0) / 255.0).astype(np.float32)
    std = np.maximum(std, 1e-3)

    train_x = normalize_patches(train_patches, mean, std)
    val_x = normalize_patches(val_patches, mean, std)
    train_ds = TensorDataset(
        torch.from_numpy(train_x).permute(0, 3, 1, 2),
        torch.from_numpy(targets[train_mask]),
        torch.from_numpy(valids[train_mask]),
    )
    val_ds = TensorDataset(
        torch.from_numpy(val_x).permute(0, 3, 1, 2),
        torch.from_numpy(targets[val_mask]),
        torch.from_numpy(valids[val_mask]),
    )
    loader = DataLoader(train_ds, batch_size=8, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=8, shuffle=False)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = DenseDepthUNet(dropout=0.1).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1.5e-3, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)

    def masked_loss(pred, target, mask):
        err = (pred - target) ** 2 * mask
        return err.sum() / torch.clamp(mask.sum(), min=1.0)

    best_state = None
    best_val = float("inf")
    history = []
    for epoch in range(1, epochs + 1):
        model.train()
        train_loss = 0.0
        train_n = 0
        for xb, yb, mb in loader:
            xb, yb, mb = xb.to(device), yb.to(device), mb.to(device)
            if torch.rand(1).item() < 0.5:
                xb = torch.flip(xb, dims=[3])
                yb = torch.flip(yb, dims=[2])
                mb = torch.flip(mb, dims=[2])
            if torch.rand(1).item() < 0.5:
                xb = torch.flip(xb, dims=[2])
                yb = torch.flip(yb, dims=[1])
                mb = torch.flip(mb, dims=[1])
            optimizer.zero_grad()
            pred = model(xb)
            loss = masked_loss(pred, yb, mb)
            loss.backward()
            optimizer.step()
            train_loss += float(loss.item()) * len(yb)
            train_n += len(yb)
        scheduler.step()
        model.eval()
        val_loss = 0.0
        val_n = 0
        with torch.no_grad():
            for xb, yb, mb in val_loader:
                xb, yb, mb = xb.to(device), yb.to(device), mb.to(device)
                loss = masked_loss(model(xb), yb, mb)
                val_loss += float(loss.item()) * len(yb)
                val_n += len(yb)
        train_loss /= max(train_n, 1)
        val_loss /= max(val_n, 1)
        history.append(
            {
                "epoch": epoch,
                "train_mse_log": round(train_loss, 4),
                "val_mse_log": round(val_loss, 4),
            }
        )
        if val_loss < best_val:
            best_val = val_loss
            best_state = {
                k: v.detach().cpu().clone() for k, v in model.state_dict().items()
            }
        if epoch == 1 or epoch % 5 == 0 or epoch == epochs:
            print(
                f"epoch {epoch:2d}/{epochs} | train {train_loss:.4f} | val {val_loss:.4f} | best {best_val:.4f}",
                flush=True,
            )

    model.load_state_dict(best_state)
    model.eval()
    # Full-box cell-aggregated validation on spatially held-out boxes.
    DENSE_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_bundle = {
        "model": model,
        "device": device,
        "mean": mean,
        "std": std,
        "metrics": {},
        "model_path": str(DENSE_MODEL_PATH),
    }
    service = DetailService()
    run = service._get_run("wellington-tide-001")
    hires = service._hires_water_mask(run)
    boxes_meta = json.loads(DENSE_BOXES_PATH.read_text(encoding="utf-8"))
    val_box_ids = {m["box_idx"] for m in boxes_meta if m["box_idx"] in val_boxes}
    val_box_meta = [m for m in boxes_meta if m["box_idx"] in val_box_ids]
    pred_cells = []
    true_cells = []
    for m in val_box_meta:
        data = load_box_training_arrays(
            service, run, hires, int(m["macro_i"]), int(m["macro_j"])
        )
        if data is None:
            continue
        image = data["image"].astype(np.float32)
        pred_depth, _std = predict_dense_depth(
            image, tmp_bundle, mc_samples=1, tile_size=512, overlap=48
        )
        height, width = image.shape[:2]
        for j in range(10):
            for i in range(10):
                if not data["valid_cell"][j, i]:
                    continue
                mask = (data["cell_j"] == j) & (data["cell_i"] == i)
                if not mask.any():
                    continue
                pred_cells.append(float(np.nanmean(pred_depth[mask])))
                true_cells.append(float(data["depth0"][j, i]))
    pred_cells_arr = np.asarray(pred_cells, dtype=np.float64)
    true_cells_arr = np.asarray(true_cells, dtype=np.float64)

    def metrics(mask: np.ndarray | None = None) -> dict:
        p = pred_cells_arr if mask is None else pred_cells_arr[mask]
        t = true_cells_arr if mask is None else true_cells_arr[mask]
        if len(t) == 0:
            return {"n": 0}
        err = p - t
        mae = float(np.mean(np.abs(err)))
        rmse = float(np.sqrt(np.mean(err**2)))
        ss_res = float(np.sum(err**2))
        ss_tot = float(np.sum((t - t.mean()) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
        return {
            "n": int(len(t)),
            "mae_m": round(mae, 3),
            "rmse_m": round(rmse, 3),
            "r2": round(r2, 3),
        }

    metrics_all = metrics()
    metrics_shallow5 = metrics(true_cells_arr < 5.0)
    metrics_shallow10 = metrics(true_cells_arr < 10.0)
    result = {
        "model": "DenseDepthUNet",
        "crop_size_train": CROP_SIZE,
        "n_crops_train": int(train_mask.sum()),
        "n_crops_val": int(val_mask.sum()),
        "n_boxes_train": int(len(unique_boxes) - len(val_boxes)),
        "n_boxes_val": int(len(val_boxes)),
        "best_val_mse_log_patch": round(best_val, 4),
        "metrics_val_cell_aggregated": metrics_all,
        "metrics_val_shallow_lt5m": metrics_shallow5,
        "metrics_val_shallow_lt10m": metrics_shallow10,
        "history": history,
        "limitations": [
            "dense per-aerial-pixel depth is trained on 10 m GWRC chart-depth labels upsampled for supervision; sub-10 m variation is learned from imagery patterns, not directly measured shallow bathymetry",
            "shallow chart labels are weak/sparse near shore",
            "spatially held-out boxes, same harbour imagery domain",
            "POC shoreline depth model, not survey/navigation grade",
        ],
    }
    torch.save(
        {
            "state_dict": best_state,
            "config": {
                "dropout": 0.1,
                "mean": mean.tolist(),
                "std": std.tolist(),
                "target": "log_depth_below_chart_datum",
            },
        },
        DENSE_MODEL_PATH,
    )
    DENSE_METRICS_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != "history"}, indent=2
        ),
        flush=True,
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--train", action="store_true")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--max-shore-boxes", type=int, default=30)
    parser.add_argument("--max-deep-boxes", type=int, default=6)
    args = parser.parse_args()
    do_all = not args.prepare and not args.train
    if args.prepare or do_all:
        prepare_dataset(args.max_shore_boxes, args.max_deep_boxes)
    if args.train or do_all:
        train_dense(epochs=args.epochs)


if __name__ == "__main__":
    main()
