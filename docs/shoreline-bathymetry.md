# Shoreline Bathymetry and 3D Underwater Structure Roadmap

Working design note for the rocky-shoreline detail workflow. This is a hobby
prototype; the aim is useful relative structure and honest confidence, not a
survey-grade navigation product.

## Priority order

1. **Detailed shoreline bed elevation / water depth** (current focus).
2. **Rock/reef classification** (pixel-level 2D detection is acceptable for
   now; neural segmentation can improve it later).
3. **Fused 2.5D bed/obstacle heightfield**, using simple interpolation first.
4. **Local 3D sigma-layer flow** and fish-behaviour inputs.
5. Neural depth/relief refinement only when validation data exists.

## 1. Shoreline bed elevation / water depth

Chart depth is mostly a navigation product: very shallow water near shore is
often blank, generalized, or represented only by a few contours. A 10 m chart
raster cell mixes land, water and rock, and chart datum ignores tide stage and
intertidal wetting/drying. Chart/GWRC depth should therefore be trusted mainly
offshore and treated as a loose constraint near shore.

### Deliverable

A time-independent local **bed elevation** grid (`z_bed`) with a confidence
layer, rather than a single static "depth" value. At any forecast time:

```text
water_depth(x, y, t) = tide_surface_height(x, y, t) - z_bed(x, y)
```

This naturally handles tide stage and intertidal wetting/drying and keeps the
vertical datum explicit.

All inputs/outputs must declare their vertical datum. Chart depth is positive
below Chart Datum; tide predictions are heights above Chart Datum; land
elevation uses NZVD2016. Do not mix them silently.

### Hybrid shoreline depth inputs

- **Offshore (> ~5–10 m):** GWRC / LINZ chart raster and contours.
- **Shallow shoreline (0–5 m):**
  - satellite/aerial shallow-water depth (SDB): empirical band/log-ratio
    models or small CNN regression;
  - multi-tide waterline constraints: waterline at known tide height gives an
    elevation contour (useful for the 0–2 m intertidal zone);
  - rock/land/sand masks so interpolation does not cross obstacles;
  - optional local echo-sounder/drone/survey points if available.
- **Confidence / uncertainty:** per cell, e.g. high where chart depth valid and
  consistent; medium where interpolated; low where only optical/visual
  extrapolation is possible.
- **Interpolation:** constrain by land/rock breaklines and blend at detail-box
  boundaries to the parent model. Simple interpolation should come before a
  complex neural model.

### Data gaps

Without sonar/lidar/survey data, shallow depth near shore is an estimate.
Shallow-water optical depth only works in reasonably clear water and needs
calibration; Wellington Harbour turbidity limits it. A small set of local
sounder/drone/survey points or multi-tide imagery would materially improve the
POC.

## 2. Rock / reef classification

Existing pixel-level aerial detection is acceptable as a 2D class baseline. The
target classes are:

- exposed / emergent rock,
- awash / intertidal rock,
- submerged rock / reef,
- sand / beach,
- wharf / boat / man-made,
- vegetation / land.

A neural segmentation model (U-Net / SegFormer / SAM, fine-tuned on labelled
LINZ aerial crops, using the existing heuristic as weak prelabels) is a good
future improvement. It improves the 2D footprint but does not by itself give
rock height.

## 3. 2.5D bed and obstacle model

Fuse bed elevation and rock classes into a heightfield:

- exposed rock: bed at/above surface -> dry obstacle;
- submerged rock: local bed rise and roughness, with confidence;
- beach/sand: separate class;
- unknown rock height: estimate a range rather than fake precision.

Use simple interpolation and transparent thresholds first. A neural 3D model is
risky without shallow 3D training labels.

## 4. Local 3D flow and fish behaviour

The local 3D detail solver already uses sigma layers, rock roughness/obstacles
and parent forcing. Once the shoreline bed layer is credible:

- use bed elevation + confidence to drive the local 3D bed;
- show the real vertical profile and 3D structure view;
- optionally run an ensemble of plausible shallow bed scenarios (low/mid/high)
  to display current/feature uncertainty rather than a single false-precision
  result.

For fish behaviour near rocks, relative structure matters most: rock class and
shelter, layer-specific current/shear, local depth range/confidence.

## Neural models: where they fit

- **Good fit:** 2D rock/reef/sand segmentation; shallow-water depth regression
  calibrated against chart/echo-sounder depths.
- **Possible later:** image-conditioned shallow relief refinement where
  validation data exists.
- **Not reliable alone:** hidden underwater 3D rock reconstruction from one
  aerial image. Photogrammetry/NeRF/Gaussian Splatting mostly reconstruct the
  water surface or exposed rock; water absorbs/scatters underwater light.
- True submerged 3D structure needs multibeam sonar, bathymetric LiDAR,
  soundings, or calibrated SDB.

## POC scope for step 1

For a selected 10 m detail box:

- take chart/GWRC depth as offshore base;
- estimate shallow shoreline depth with a neural model from LINZ aerial RGB
  patches, blended only where chart confidence is low;
- respect rock/land masks and estimate bed rise for rocks;
- output bed elevation, water depth, confidence and source label per cell;
- display the shoreline bed estimate and confidence in the detail/3D structure
  view;
- keep the result explicitly labelled POC / estimated, not charted survey
  depth.

### Current neural POC implementation

- Primary model: dense U-Net (`DenseDepthUNet`, `src/fishmap/query/shoreline_nn.py`)
  that maps LINZ zoom-19 aerial RGB pixels to a **dense per-aerial-pixel log
  depth map** below Chart Datum. Per-pixel inference is performed on the full
  selected box image (tiled for large boxes); per-pixel predictions are then
  aggregated to 10 m cells for the 10 m × 10 m × 8-layer simulation.
- Training data: 2,476 aerial crops (128 px) from 32 spatial shoreline boxes,
  supervised by 10 m GWRC Rule 202A chart-depth samples (nearest-cell
  upsampling for dense supervision only; valid wet/low-rock cells only).
  Training script: `scripts/train_shoreline_dense.py`.
- Spatial holdout: 7 boxes / 479 cell-aggregated validation cells.
- Validation (cell-aggregated linear depth): MAE 3.20 m, RMSE 4.17 m,
  R² 0.72; shallow `<5 m` MAE 1.91 m (shallow-range R² is poor), `<10 m`
  MAE 1.93 m. This is a weak-label POC, not survey accuracy; sub-10 m shape is
  learned from imagery patterns and is not directly measured bathymetry.
- Checkpoint: `data/models/shoreline-depth-unet.pt` (gitignored local artifact;
  retrain with:
  ```bash
  PYTHONPATH=src python scripts/train_shoreline_dense.py
  ```
  ).
- Inference is optional (`ml` extra: `torch`). Fallback order if the dense
  checkpoint is unavailable: older cell-CNN checkpoint, then colour regression,
  then chart-only.
- Blending: dense neural prediction is weighted mainly in shallow/low-chart-
  confidence cells; deep chart cells stay chart-based. Rock obstacles/rises and
  confidence remain explicit.
- Viewer: the **Simulated 3D underwater structure** view (opened from the cube
  icon button next to the selected area) renders the dense per-aerial-pixel
  bed depth map and pixel-level rock mask (WebGL heightfield), while current
  arrows and vertical profiles remain on the 10 m × 10 m × 8 simulation grid.
  Exposed rock within 4 m of the chart waterline is shown in orange and submerged/awash rock in magenta; dark
  underwater kelp is rejected by the mineral-colour thresholds. Dark
  emergent/awash rock heads are flagged from neutral dark cores or from a dark
  core inside a whitewater halo convolution kernel. Whitewater is admitted as
  reef foam only when a local convolution-density kernel finds a clustered foam
  patch next to rock/shallow-reef context, rejecting isolated open-water sun
  glint.

## Open questions

- Do we have any local echo-sounder, drone, or survey depths near the target
  rocky areas?
- Can we obtain imagery at multiple known tide stages for waterline constraints?
- Which target rocky boxes should be the first validation sites?
- What minimum accuracy is useful for fish-behaviour detail: absolute depth or
  relative structure/confidence?
