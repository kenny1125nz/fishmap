#!/usr/bin/env python3
"""Prepare a shoreline aerial-patch depth dataset and train a small CNN POC.

Labels come from GWRC Rule 202A harbour depth samples at 10 m detail cells in
shoreline boxes; inputs are LINZ zoom-19 aerial RGB patches centred on each
cell. This is a POC learned shallow-depth estimator, not a survey product:
chart labels are weak/limited near shore and the model is trained spatially
held-out across boxes.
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

from fishmap.query import rocks  # noqa: E402
from fishmap.query.detail import DetailService  # noqa: E402
from fishmap.query.shoreline_nn import (  # noqa: E402
    MODEL_PATH,
    METRICS_PATH,
    PATCH_SIZE,
    ShorelineDepthCNN,
    extract_cell_patches,
    normalize_patches,
)

DATA_DIR = REPO_ROOT / "data" / "cache" / "shoreline_nn"
DATASET_PATH = DATA_DIR / "dataset.npz"
BOXES_PATH = DATA_DIR / "boxes.json"


def select_boxes(max_shore_boxes: int = 30, max_deep_boxes: int = 6) -> list[tuple[int, int, str]]:
    mask = np.load(REPO_ROOT / "data/processed/masks/wellington-harbour-water-mask.npz")
    water = mask["water"]
    frac = mask["topo_water_fraction"]
    depth = np.load(REPO_ROOT / "data/processed/depth/wellington-harbour-depth.npz")["depth"]
    shore_candidates = []
    for j in range(100):
        for i in range(100):
            if not (0.2 < frac[j, i] < 0.96 and water[j, i]):
                continue
            has_land = any(
                not water[min(99, max(0, j + dj)), min(99, max(0, i + di))]
                for dj, di in [(-1, 0), (1, 0), (0, -1), (0, 1)]
            )
            if not has_land:
                continue
            dval = float(depth[j, i]) if np.isfinite(depth[j, i]) else 99.0
            if dval < 12.0:
                shore_candidates.append((i, j))
    selected: list[tuple[int, int, str]] = []
    chosen_cells: list[tuple[int, int]] = []

    def spaced(cell: tuple[int, int], min_dist: float) -> bool:
        return all(
            (cell[0] - oi) ** 2 + (cell[1] - oj) ** 2 >= min_dist**2
            for oi, oj in chosen_cells
        )

    # greedy spatial spread over shoreline candidates
    for min_dist in [12.0, 9.0, 7.0]:
        for cell in shore_candidates:
            if len(selected) >= max_shore_boxes:
                break
            if spaced(cell, min_dist):
                selected.append((cell[0], cell[1], "shore"))
                chosen_cells.append(cell)
        if len(selected) >= max_shore_boxes:
            break

    deep_candidates = []
    for j in range(5, 95, 6):
        for i in range(5, 95, 6):
            if frac[j, i] > 0.98 and water[j, i]:
                dval = float(depth[j, i]) if np.isfinite(depth[j, i]) else 0.0
                if 10.0 <= dval <= 35.0:
                    deep_candidates.append((i, j))
    for cell in deep_candidates:
        if len(selected) >= max_shore_boxes + max_deep_boxes:
            break
        if spaced(cell, 12.0):
            selected.append((cell[0], cell[1], "deep"))
            chosen_cells.append(cell)
    return selected


def prepare_dataset(max_boxes_shore: int, max_boxes_deep: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    service = DetailService()
    run = service._get_run("wellington-tide-001")
    hires = service._hires_water_mask(run)
    boxes = select_boxes(max_boxes_shore, max_boxes_deep)
    print(f"Selected {len(boxes)} boxes", flush=True)
    patches_all: list[np.ndarray] = []
    depths_all: list[float] = []
    box_ids_all: list[int] = []
    boxes_meta: list[dict] = []
    started = time.time()
    for box_idx, (i, j, kind) in enumerate(boxes):
        gx0 = i * 16 + 3
        gy0 = j * 16 + 3
        gx1 = gx0 + 10
        gy1 = gy0 + 10
        wet0 = service._local_wet_mask(run, gx0, gy0, 10, 10)
        if not wet0.any():
            continue
        depth0, depth_meta = service._local_depth(run, gx0, gy0, 10, 10, wet0)
        rock_fraction, _rock_image, _rock_meta = rocks.detect_rocks(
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
            print(f"  box {box_idx} ({i},{j}) no aerial; skipped", flush=True)
            continue
        patches = extract_cell_patches(
            chosen,
            gx0=gx0,
            gy0=gy0,
            gx1=gx1,
            gy1=gy1,
            patch_size=PATCH_SIZE,
        )
        n_take = 0
        for jj in range(10):
            for ii in range(10):
                if not wet0[jj, ii]:
                    continue
                if not np.isfinite(depth0[jj, ii]) or depth0[jj, ii] < 0.25:
                    continue
                if rock_fraction[jj, ii] >= 0.15:
                    continue
                patches_all.append(patches[jj, ii])
                depths_all.append(float(depth0[jj, ii]))
                box_ids_all.append(box_idx)
                n_take += 1
        boxes_meta.append(
            {
                "box_idx": box_idx,
                "macro_i": i,
                "macro_j": j,
                "kind": kind,
                "gx0": gx0,
                "gy0": gy0,
                "n_samples": n_take,
                "aerial_source": f"z{chosen['zoom']}",
                "depth_source": depth_meta.get("source"),
            }
        )
        if (box_idx + 1) % 5 == 0 or box_idx == len(boxes) - 1:
            print(
                f"  prepared box {box_idx + 1}/{len(boxes)} | samples {len(depths_all)} | "
                f"{time.time() - started:.1f}s",
                flush=True,
            )
    if not patches_all:
        raise RuntimeError("No training patches collected")
    patches_arr = np.stack(patches_all, axis=0).astype(np.uint8)
    depths_arr = np.asarray(depths_all, dtype=np.float32)
    box_ids_arr = np.asarray(box_ids_all, dtype=np.int32)
    np.savez_compressed(
        DATASET_PATH,
        patches=patches_arr,
        depths=depths_arr,
        box_ids=box_ids_arr,
    )
    BOXES_PATH.write_text(json.dumps(boxes_meta, indent=2), encoding="utf-8")
    print(
        f"Dataset: {len(depths_arr)} samples from {len(boxes_meta)} boxes | "
        f"patches {patches_arr.shape} | depth min/median/max "
        f"{depths_arr.min():.2f}/{np.median(depths_arr):.2f}/{depths_arr.max():.2f}",
        flush=True,
    )
    for lo, hi in [(0, 2), (2, 5), (5, 10), (10, 20), (20, 50)]:
        print(
            f"  depth {lo}-{hi} m: {int(((depths_arr >= lo) & (depths_arr < hi)).sum())}",
            flush=True,
        )


def train_model(epochs: int = 40, seed: int = 42) -> dict:
    if not DATASET_PATH.exists():
        raise FileNotFoundError(f"Run --prepare first: missing {DATASET_PATH}")
    torch.manual_seed(seed)
    np.random.seed(seed)
    data = np.load(DATASET_PATH)
    patches = data["patches"]
    depths = data["depths"].astype(np.float64)
    box_ids = data["box_ids"]
    unique_boxes = np.unique(box_ids)
    # Hold out whole boxes for spatial validation.
    val_boxes = set(unique_boxes[::5].tolist())
    if len(unique_boxes) < 2:
        raise RuntimeError("Need at least 2 boxes for a spatial train/val split")
    val_mask = np.isin(box_ids, list(val_boxes))
    train_mask = ~val_mask
    if val_mask.sum() == 0 or train_mask.sum() == 0:
        raise RuntimeError("Empty train/val split")

    train_patches = patches[train_mask]
    train_depths = depths[train_mask]
    val_patches = patches[val_mask]
    val_depths = depths[val_mask]
    mean = train_patches.reshape(-1, 3).mean(axis=0).astype(np.float32) / 255.0
    std = train_patches.reshape(-1, 3).std(axis=0).astype(np.float32) / 255.0
    std = np.maximum(std, 1e-3)
    train_x = normalize_patches(train_patches, mean, std)
    val_x = normalize_patches(val_patches, mean, std)
    train_y = np.log(np.maximum(train_depths, 0.2)).astype(np.float32)
    val_y = np.log(np.maximum(val_depths, 0.2)).astype(np.float32)

    train_ds = TensorDataset(
        torch.from_numpy(train_x).permute(0, 3, 1, 2),
        torch.from_numpy(train_y),
    )
    val_ds = TensorDataset(
        torch.from_numpy(val_x).permute(0, 3, 1, 2),
        torch.from_numpy(val_y),
    )
    loader = DataLoader(train_ds, batch_size=32, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=64, shuffle=False)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = ShorelineDepthCNN(dropout=0.12).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)
    loss_fn = nn.MSELoss()
    best_state = None
    best_val = float("inf")
    history = []
    for epoch in range(1, epochs + 1):
        model.train()
        train_loss = 0.0
        train_count = 0
        for xb, yb in loader:
            xb = xb.to(device)
            yb = yb.to(device)
            if torch.rand(1).item() < 0.5:
                xb = torch.flip(xb, dims=[3])
            if torch.rand(1).item() < 0.5:
                xb = torch.flip(xb, dims=[2])
            optimizer.zero_grad()
            pred = model(xb)
            loss = loss_fn(pred, yb)
            loss.backward()
            optimizer.step()
            train_loss += float(loss.item()) * len(yb)
            train_count += len(yb)
        scheduler.step()
        model.eval()
        val_loss = 0.0
        val_count = 0
        with torch.no_grad():
            for xb, yb in val_loader:
                xb = xb.to(device)
                yb = yb.to(device)
                pred = model(xb)
                val_loss += float(loss_fn(pred, yb).item()) * len(yb)
                val_count += len(yb)
        train_loss /= max(train_count, 1)
        val_loss /= max(val_count, 1)
        history.append(
            {"epoch": epoch, "train_mse_log": round(train_loss, 4), "val_mse_log": round(val_loss, 4)}
        )
        if val_loss < best_val:
            best_val = val_loss
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        if epoch == 1 or epoch % 5 == 0 or epoch == epochs:
            print(
                f"epoch {epoch:2d}/{epochs} | train logMSE {train_loss:.4f} | "
                f"val logMSE {val_loss:.4f} | best {best_val:.4f}",
                flush=True,
            )
    model.load_state_dict(best_state)
    model.eval()
    pred_log = []
    with torch.no_grad():
        for xb, _yb in val_loader:
            pred_log.append(model(xb.to(device)).cpu().numpy())
    pred_log = np.concatenate(pred_log)
    pred_depth = np.exp(np.clip(pred_log, np.log(0.1), np.log(60.0)))
    true_depth = val_depths

    def metrics(mask: np.ndarray | None = None) -> dict:
        p = pred_depth if mask is None else pred_depth[mask]
        t = true_depth if mask is None else true_depth[mask]
        if len(t) == 0:
            return {"n": 0}
        err = p - t
        mae = float(np.mean(np.abs(err)))
        rmse = float(np.sqrt(np.mean(err**2)))
        ss_res = float(np.sum(err**2))
        ss_tot = float(np.sum((t - t.mean()) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
        baseline_mae = float(np.mean(np.abs(t - np.median(train_depths))))
        return {
            "n": int(len(t)),
            "mae_m": round(mae, 3),
            "rmse_m": round(rmse, 3),
            "r2": round(r2, 3),
            "median_baseline_mae_m": round(baseline_mae, 3),
        }

    result = {
        "model": "ShorelineDepthCNN",
        "patch_size": PATCH_SIZE,
        "n_train": int(train_mask.sum()),
        "n_val": int(val_mask.sum()),
        "n_boxes_train": int(len(unique_boxes) - len(val_boxes)),
        "n_boxes_val": int(len(val_boxes)),
        "best_val_mse_log": round(best_val, 4),
        "metrics_val": metrics(),
        "metrics_val_shallow_lt5m": metrics(true_depth < 5.0),
        "metrics_val_shallow_lt10m": metrics(true_depth < 10.0),
        "depth_range_train_m": [round(float(train_depths.min()), 2), round(float(train_depths.max()), 2)],
        "depth_range_val_m": [round(float(val_depths.min()), 2), round(float(val_depths.max()), 2)],
        "history": history,
        "limitations": [
            "labels are GWRC chart-depth samples; shallow shoreline labels are sparse and themselves uncertain",
            "spatially held-out boxes, but same harbour imagery domain",
            "POC shoreline depth model, not survey/navigation grade",
        ],
    }
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "state_dict": best_state,
            "config": {
                "patch_size": PATCH_SIZE,
                "dropout": 0.12,
                "mean": mean.tolist(),
                "std": std.tolist(),
                "target": "log_depth_below_chart_datum",
            },
        },
        MODEL_PATH,
    )
    METRICS_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "history"}, indent=2), flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Collect dataset from shoreline boxes")
    parser.add_argument("--train", action="store_true", help="Train model on saved dataset")
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--max-shore-boxes", type=int, default=30)
    parser.add_argument("--max-deep-boxes", type=int, default=6)
    args = parser.parse_args()
    do_all = not args.prepare and not args.train
    if args.prepare or do_all:
        prepare_dataset(args.max_shore_boxes, args.max_deep_boxes)
    if args.train or do_all:
        train_model(epochs=args.epochs)


if __name__ == "__main__":
    main()
