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

- Model: small CNN (`ShorelineDepthCNN`, `src/fishmap/query/shoreline_nn.py`)
  taking a centred 96 px (~21 m) aerial RGB patch around each 10 m cell and
  predicting log depth below Chart Datum.
- Training data: 2,068 shoreline cells from 32 spatial boxes across the
  harbour, labels from GWRC Rule 202A 10 m chart-depth samples, patches from
  cached LINZ zoom-19 aerial tiles (`scripts/train_shoreline_depth.py`).
- Spatial holdout: 7 boxes / 479 samples.
- Validation (linear depth): MAE 3.39 m, RMSE 4.50 m, R² 0.67; shallow
  `<5 m` MAE 1.81 m (R² is poor for the narrow shallow range); `<10 m`
  MAE 1.62 m. This is a weak-label POC, not survey accuracy.
- Checkpoint: `data/models/shoreline-depth-cnn.pt` (gitignored local artifact;
  retrain with:
  ```bash
  PYTHONPATH=src python scripts/train_shoreline_depth.py
  ```
  ).
- Inference is optional (`ml` extra: `torch`); without a checkpoint/torch the
  service falls back to the earlier colour-regression shoreline POC.
- Blending: neural prediction is weighted mainly in shallow/low-chart-
  confidence cells; deep chart cells stay chart-based. Rock obstacles/rises and
  confidence remain explicit.

## Open questions

- Do we have any local echo-sounder, drone, or survey depths near the target
  rocky areas?
- Can we obtain imagery at multiple known tide stages for waterline constraints?
- Which target rocky boxes should be the first validation sites?
- What minimum accuracy is useful for fish-behaviour detail: absolute depth or
  relative structure/confidence?
