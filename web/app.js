const state = {
  source: null,
  run: null,
  slice: null,
  selected: null, // { i, j }
  point: null,
  sliceToken: 0,
  pointToken: 0,
  map: null,
  fieldOverlay: null,
  arrowLayer: null,
  selectedMarker: null,
  tileErrorShown: false,
  hiresMask: null,
  maskAlphaCanvas: null,
  playTimer: null,
  timeIndex: 0,
  timeMinutes: [],
  timeSpanMinutes: 1,
  detail: null,
  detailKey: null,
  detailBounds: null,
  detailOverlay: null,
  detailRockOverlay: null,
  detailOutline: null,
  detailArrowLayer: null,
  detailBorderRenderer: null,
  detailCellOutline: null,
  detailPoint: null,
  detailRunning: false,
  detailToken: 0,
  illustrationRunning: false,
  illustrationShown: false,
  illustrationToken: 0,
  mediaModal: null,
  showVectors: true,
  structureGLs: null,
  areaSelection: null,
  areaPreview: null,
  areaSelecting: false,
  areaDragStart: null,
  areaDragLastLatLng: null,
  lastAreaSelectionTime: 0,
};

const API_BASE =
  window.FISHMAP_API_BASE ??
  (window.FISHMAP_DATA_MODE === "static" ? "https://fishmap-api.lifejourney.today" : "");
const STATIC_ASSET_VERSION = window.FISHMAP_ASSET_VERSION ?? "";
const staticUrl = (path) =>
  STATIC_ASSET_VERSION
    ? `${path}?v=${encodeURIComponent(STATIC_ASSET_VERSION)}`
    : path;
const DETAIL_CELL_SIZE_M = 10;
const MAX_DETAIL_CELLS = 900;

const UI_VARIABLES = ["current_speed", "presence", "depth"];
const SPECIES_EMOJI = { kahawai: "🐟", snapper: "🐠" };
const VARIABLE_EMOJI = { current_speed: "🌊", presence: "🎣", depth: "📏" };
const VARIABLE_SHORT_LABEL = {
  current_speed: "Current",
  presence: "Presence",
  depth: "Depth",
};
const SPEED_SCALE_MAX = 0.5; // m/s; fixed reference for colour scale and arrow length
const SPEED_TO_CM_S = 100; // viewer displays currents in cm/s; API/model stay in m/s

function formatCmS(value, digits = 1) {
  if (value === null || value === undefined) return "—";
  const cm = value * SPEED_TO_CM_S;
  const rounded = Math.abs(cm) < 0.05 ? 0 : cm;
  return `${rounded.toFixed(digits)} cm/s`;
}

const PALETTES = {
  current_speed: [
    [236, 245, 249],
    [180, 220, 235],
    [105, 180, 215],
    [45, 125, 180],
    [235, 185, 95],
    [210, 95, 50],
  ],
  presence: [
    [247, 252, 240],
    [204, 235, 197],
    [123, 204, 196],
    [44, 140, 190],
    [8, 64, 129],
  ],
  depth: [
    [255, 245, 200],
    [170, 230, 220],
    [80, 180, 220],
    [30, 100, 180],
    [8, 30, 80],
  ],
  default: [
    [241, 245, 249],
    [148, 163, 184],
    [51, 65, 85],
  ],
};

const $ = (id) => document.getElementById(id);

const CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
const LINZ_KEY_STORAGE = "fishmap.linz.standardKey.v1";

async function fetchJSON(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      if (body && body.detail) detail = body.detail;
    } catch {
      // Keep the status text when the body is not JSON.
    }
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return response.json();
}

async function requestRunDetail({ runId, gx0, gy0, gx1, gy1, timeIndex }) {
  return fetchJSON(`${API_BASE}/api/runs/${encodeURIComponent(runId)}/detail`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      gx0,
      gy0,
      gx1,
      gy1,
      time_index: timeIndex,
    }),
  });
}

async function requestIllustration({
  runId,
  gx0,
  gy0,
  gx1,
  gy1,
  timeIndex,
  cellI,
  cellJ,
  seed,
}) {
  const body = {
    gx0,
    gy0,
    gx1,
    gy1,
    time_index: timeIndex,
  };
  if (cellI !== null && cellI !== undefined) body.cell_i = cellI;
  if (cellJ !== null && cellJ !== undefined) body.cell_j = cellJ;
  if (seed !== null && seed !== undefined) body.seed = seed;
  return fetchJSON(`${API_BASE}/api/runs/${encodeURIComponent(runId)}/illustration`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function createDataSource() {
  // The static export flips this flag in its copy of index.html.
  return window.FISHMAP_DATA_MODE === "static" ? createStaticSource() : createApiSource();
}

function createApiSource() {
  return {
    async listRuns() {
      return fetchJSON("/api/runs");
    },
    getHiresMaskUrl(runId) {
      return `/api/runs/${encodeURIComponent(runId)}/water-mask-hires`;
    },
    async getSlice({ runId, variable, species, timeIndex, sigmaIndex }) {
      const params = new URLSearchParams({
        variable,
        time_index: String(timeIndex),
        sigma_index: String(sigmaIndex),
        include_vectors: "true",
      });
      if (species) params.set("species", species);
      return fetchJSON(`/api/runs/${encodeURIComponent(runId)}/slice?${params.toString()}`);
    },
    async getPoint({ runId, x, y, species, timeIndex }) {
      const params = new URLSearchParams({
        x: String(x),
        y: String(y),
        species,
        time_index: String(timeIndex),
      });
      return fetchJSON(`/api/runs/${encodeURIComponent(runId)}/point?${params.toString()}`);
    },
    async runDetail({ runId, gx0, gy0, gx1, gy1, timeIndex }) {
      return requestRunDetail({ runId, gx0, gy0, gx1, gy1, timeIndex });
    },
    async generateIllustration(params) {
      return requestIllustration(params);
    },
  };
}

function createStaticSource() {
  const cache = new Map();
  const cachedFetch = (key, url) => {
    if (!cache.has(key)) {
      cache.set(
        key,
        fetchJSON(url).catch((error) => {
          cache.delete(key);
          throw error;
        }),
      );
    }
    return cache.get(key);
  };
  const fetchRun = () => cachedFetch("run", staticUrl("/data/run.json"));
  const fetchTime = (timeIndex) =>
    cachedFetch(
      `time:${timeIndex}`,
      staticUrl(`/data/times/t${timeIndex}.json`),
    );
  const fetchSpecies = (timeIndex, species) =>
    cachedFetch(
      `species:${timeIndex}:${species}`,
      staticUrl(`/data/times/t${timeIndex}-${species}.json`),
    );

  const findSpecies = (run, speciesId) => {
    const species = run.species.find((item) => item.id === speciesId);
    if (!species) throw new Error(`Unknown species: ${speciesId}`);
    return species;
  };

  // Barotropic bundles store one 2D field (uniform across sigma layers);
  // nested bundles keep one array per sigma layer.
  const sigmaLayer = (bundle, key, sigmaIndex) => {
    const data = bundle[key];
    if (data === null || data === undefined) return null;
    return bundle.uniform_sigma ? data : data[sigmaIndex];
  };
  const valueAt = (bundle, key, sigmaIndex, index) => {
    const layer = sigmaLayer(bundle, key, sigmaIndex);
    return layer ? layer[index] : null;
  };

  return {
    async listRuns() {
      return [await fetchRun()];
    },
    getHiresMaskUrl() {
      return staticUrl("/data/water-mask-hires.png");
    },

    async getSlice({ variable, species, timeIndex, sigmaIndex }) {
      const run = await fetchRun();
      const meta = run.variables.find((item) => item.id === variable);
      if (!meta) throw new Error(`Unknown variable: ${variable}`);
      const site = run.site;
      const hydro = await fetchTime(timeIndex);
      const uField = sigmaLayer(hydro, "u", sigmaIndex);
      const vField = sigmaLayer(hydro, "v", sigmaIndex);

      let values;
      let mask;
      let selectedSpecies = null;
      if (variable === "depth") {
        if (!hydro.depth) throw new Error("Depth grid is not available");
        values = hydro.depth;
        mask = values.map((value) => value !== null);
      } else if (variable === "current_speed") {
        const u = uField;
        const v = vField;
        values = u.map((component, index) => {
          const vComponent = v[index];
          if (
            component === null ||
            component === undefined ||
            vComponent === null ||
            vComponent === undefined
          ) {
            return null;
          }
          return Math.round(Math.hypot(component, vComponent) * 1e4) / 1e4;
        });
        mask = values.map((value) => value !== null);
      } else if (variable === "presence" || variable === "confidence") {
        if (!species) throw new Error(`species is required for variable '${variable}'`);
        selectedSpecies = findSpecies(run, species);
        const speciesBundle = await fetchSpecies(timeIndex, selectedSpecies.id);
        const presence = sigmaLayer(speciesBundle, "presence", sigmaIndex);
        const confidence = sigmaLayer(speciesBundle, "confidence", sigmaIndex);
        mask = presence.map((value) => value !== null);
        const source = variable === "presence" ? presence : confidence;
        values = source.map((value, index) => (mask[index] ? value : null));
      } else {
        throw new Error(`Static demo does not expose variable '${variable}'`);
      }

      return {
        run_id: run.run_id,
        site_id: site.site_id,
        mode: run.scenario.mode,
        variable,
        label: meta.label,
        unit: meta.unit,
        value_range: meta.value_range,
        species: selectedSpecies,
        time: run.times[timeIndex],
        time_index: timeIndex,
        sigma_index: sigmaIndex,
        sigma: site.sigma_centers[sigmaIndex],
        nx: site.nx,
        ny: site.ny,
        x0: site.x0,
        y0: site.y0,
        dx: site.dx,
        dy: site.dy,
        values,
        mask,
        vectors: { u: uField, v: vField },
      };
    },

    async getPoint({ x, y, species, timeIndex }) {
      const run = await fetchRun();
      const site = run.site;
      const selectedSpecies = findSpecies(run, species);
      const i = Math.floor((x - site.x0) / site.dx);
      const j = Math.floor((y - site.y0) / site.dy);
      if (i < 0 || i >= site.nx || j < 0 || j >= site.ny) {
        throw new Error("Point is outside the site grid");
      }

      const [hydro, speciesBundle] = await Promise.all([
        fetchTime(timeIndex),
        fetchSpecies(timeIndex, selectedSpecies.id),
      ]);
      const index = j * site.nx + i;
      const profiles = {
        current_speed: [],
        depth: [],
        u: [],
        v: [],
        presence: [],
        confidence: [],
      };
      site.sigma_centers.forEach((_, sigmaIndex) => {
        const u = valueAt(hydro, "u", sigmaIndex, index);
        const v = valueAt(hydro, "v", sigmaIndex, index);
        const presence = valueAt(speciesBundle, "presence", sigmaIndex, index);
        profiles.u.push(u);
        profiles.v.push(v);
        profiles.current_speed.push(
          u === null || v === null
            ? null
            : Math.round(Math.hypot(u, v) * 1e4) / 1e4,
        );
        profiles.depth.push(hydro.depth ? hydro.depth[index] : null);
        profiles.presence.push(presence);
        profiles.confidence.push(
          presence === null
            ? null
            : valueAt(speciesBundle, "confidence", sigmaIndex, index),
        );
      });

      const labels = {};
      const units = {};
      for (const name of Object.keys(profiles)) {
        const meta = run.variables.find((item) => item.id === name);
        labels[name] = meta?.label ?? name;
        units[name] = meta?.unit ?? "";
      }

      return {
        run_id: run.run_id,
        site_id: site.site_id,
        mode: run.scenario.mode,
        x: site.x0 + (i + 0.5) * site.dx,
        y: site.y0 + (j + 0.5) * site.dy,
        i,
        j,
        valid: profiles.presence.some((value) => value !== null),
        time: run.times[timeIndex],
        time_index: timeIndex,
        species: selectedSpecies,
        sigma_centers: site.sigma_centers,
        profiles,
        units,
        labels,
      };
    },
    async runDetail({ runId, gx0, gy0, gx1, gy1, timeIndex }) {
      return requestRunDetail({ runId, gx0, gy0, gx1, gy1, timeIndex });
    },
    async generateIllustration(params) {
      return requestIllustration(params);
    },
  };
}

function formatTime(iso) {
  // Keep the scenario's wall-clock time instead of converting to the browser timezone.
  const match = String(iso).match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/);
  return match ? `${match[1]} ${match[2]}` : String(iso);
}

function formatNumber(value, digits = 2) {
  if (value === null || value === undefined) return "—";
  return Number(value).toFixed(digits);
}

function formatAxisValue(value) {
  if (Math.abs(value) >= 100) return value.toFixed(0);
  if (Math.abs(value) >= 10) return value.toFixed(1);
  return value.toFixed(2);
}

function variableMeta(id) {
  return state.run?.variables.find((item) => item.id === id) ?? null;
}

function rgb(color) {
  return `rgb(${color[0]}, ${color[1]}, ${color[2]})`;
}

function paletteFor(variable) {
  return PALETTES[variable] || PALETTES.default;
}

function legendGradient(variable) {
  const colors = paletteFor(variable);
  const stops = colors.map(
    (color, index) => `${rgb(color)} ${((index / (colors.length - 1)) * 100).toFixed(0)}%`,
  );
  return `linear-gradient(90deg, ${stops.join(", ")})`;
}

function sampleColor(colors, value) {
  const clamped = Math.min(1, Math.max(0, value));
  const scaled = clamped * (colors.length - 1);
  const lower = Math.min(colors.length - 2, Math.floor(scaled));
  const mix = scaled - lower;
  const a = colors[lower];
  const b = colors[lower + 1];
  return [
    a[0] + (b[0] - a[0]) * mix,
    a[1] + (b[1] - a[1]) * mix,
    a[2] + (b[2] - a[2]) * mix,
  ];
}

function getLinzStandardKey() {
  // LINZ Standard Access keys are client-generated ULIDs with a leading "c",
  // valid for 30 days. This follows the same approach as basemaps.linz.govt.nz.
  try {
    const saved = JSON.parse(localStorage.getItem(LINZ_KEY_STORAGE) || "null");
    if (
      saved &&
      typeof saved.key === "string" &&
      /^c[0-9a-hjkmnp-tv-z]{26}$/.test(saved.key) &&
      Date.now() - saved.created < 30 * 24 * 60 * 60 * 1000
    ) {
      return saved.key;
    }
  } catch {
    // Ignore storage errors and generate a fresh key.
  }

  let timestamp = Date.now();
  const timePart = [];
  for (let index = 0; index < 10; index += 1) {
    timePart.push(CROCKFORD[timestamp % 32]);
    timestamp = Math.floor(timestamp / 32);
  }
  const random = new Uint8Array(16);
  crypto.getRandomValues(random);
  const randomPart = Array.from(random, (value) => CROCKFORD[value % 32]).join("");
  const key = `c${timePart.reverse().join("")}${randomPart}`.toLowerCase();
  try {
    localStorage.setItem(LINZ_KEY_STORAGE, JSON.stringify({ key, created: Date.now() }));
  } catch {
    // Local storage may be unavailable; the key still works for this page view.
  }
  return key;
}

function gridGeoBounds() {
  const bounds = state.run.site.wgs84_bounds;
  return L.latLngBounds([bounds.south, bounds.west], [bounds.north, bounds.east]);
}

function gridProjectionFrame(slice, bounds) {
  return {
    nw: L.CRS.EPSG3857.project(bounds.getNorthWest()),
    se: L.CRS.EPSG3857.project(bounds.getSouthEast()),
    nx: slice.nx,
    ny: slice.ny,
  };
}

function cellLatLng(frame, i, j) {
  const px = frame.nw.x + ((i + 0.5) / frame.nx) * (frame.se.x - frame.nw.x);
  const py = frame.se.y + ((j + 0.5) / frame.ny) * (frame.nw.y - frame.se.y);
  return L.CRS.EPSG3857.unproject(L.point(px, py));
}

function buildFieldCanvas(slice) {
  const canvas = document.createElement("canvas");
  canvas.width = slice.nx;
  canvas.height = slice.ny;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(slice.nx, slice.ny);
  const colors = paletteFor(slice.variable);
  const [low, high] = slice.value_range;
  const span = high - low || 1;

  for (let j = 0; j < slice.ny; j++) {
    const imageRow = slice.ny - 1 - j; // north is up in the image
    for (let i = 0; i < slice.nx; i++) {
      const index = j * slice.nx + i;
      const p = (imageRow * slice.nx + i) * 4;
      const value = slice.values[index];
      if (value === null || value === undefined || !slice.mask[index]) {
        image.data[p + 3] = 0; // no-data cells let the aerial basemap show through
        continue;
      }
      // Current speed uses a square-root scale (0..0.5 m/s) so weak basin
      // currents and strong choke currents both get a smooth colour gradient.
      const normalized =
        slice.variable === "current_speed"
          ? Math.sqrt(Math.max(0, value) / SPEED_SCALE_MAX)
          : (value - low) / span;
      const color = sampleColor(colors, normalized);
      image.data[p] = Math.round(color[0]);
      image.data[p + 1] = Math.round(color[1]);
      image.data[p + 2] = Math.round(color[2]);
      image.data[p + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  return canvas;
}

async function loadHiresMask(source, runId) {
  const url = source.getHiresMaskUrl(runId);
  if (!url) return null;
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image.naturalWidth > 0 ? image : null;
  } catch {
    return null;
  }
}

function maskImageToAlphaCanvas(image) {
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const ctx = canvas.getContext("2d");
  ctx.drawImage(image, 0, 0);
  const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
  const data = imageData.data;
  for (let i = 0; i < data.length; i += 4) {
    const alpha = data[i]; // north-up mask: white = water, black = not water
    data[i] = 255;
    data[i + 1] = 255;
    data[i + 2] = 255;
    data[i + 3] = alpha;
  }
  ctx.putImageData(imageData, 0, 0);
  return canvas;
}

function buildOverlayCanvas(slice) {
  const lowRes = buildFieldCanvas(slice);
  const mask = state.maskAlphaCanvas;
  if (!mask) return lowRes;

  // Upscale colours smoothly, then clip to the high-resolution coastline mask.
  const canvas = document.createElement("canvas");
  canvas.width = mask.width;
  canvas.height = mask.height;
  const ctx = canvas.getContext("2d");
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(lowRes, 0, 0, canvas.width, canvas.height);
  ctx.globalCompositeOperation = "destination-in";
  ctx.drawImage(mask, 0, 0);
  ctx.globalCompositeOperation = "source-over";
  return canvas;
}

function updateFieldOverlay(slice) {
  if (!state.map) return;
  const bounds = gridGeoBounds();
  const url = buildOverlayCanvas(slice).toDataURL("image/png");
  if (!state.fieldOverlay) {
    state.fieldOverlay = L.imageOverlay(url, bounds, {
      pane: "fieldPane",
      opacity: 0.82,
      interactive: false,
      className: "field-overlay",
    }).addTo(state.map);
  } else {
    state.fieldOverlay.setBounds(bounds);
    state.fieldOverlay.setUrl(url);
  }
}

function updateSelectedMarker() {
  if (!state.selectedMarker || !state.selected || !state.slice || !state.map) return;
  const bounds = gridGeoBounds();
  const frame = gridProjectionFrame(state.slice, bounds);
  state.selectedMarker.setLatLng(cellLatLng(frame, state.selected.i, state.selected.j));
}

function isMaxZoom() {
  if (!state.map) return false;
  return state.map.getZoom() >= state.map.getMaxZoom() - 0.01;
}

function detailGridMetrics() {
  const site = state.run.site;
  const totalNx = Math.max(
    1,
    Math.round((site.nx * site.dx) / DETAIL_CELL_SIZE_M),
  );
  const totalNy = Math.max(
    1,
    Math.round((site.ny * site.dy) / DETAIL_CELL_SIZE_M),
  );
  return {
    totalNx,
    totalNy,
    cellsPerParentX: site.dx / DETAIL_CELL_SIZE_M,
    cellsPerParentY: site.dy / DETAIL_CELL_SIZE_M,
  };
}

function projectedGridFrame() {
  const bounds = gridGeoBounds();
  return {
    nw: L.CRS.EPSG3857.project(bounds.getNorthWest()),
    se: L.CRS.EPSG3857.project(bounds.getSouthEast()),
  };
}

function selectionGeoBounds(selection) {
  const metrics = detailGridMetrics();
  const { nw, se } = projectedGridFrame();
  const fx0 = selection.gx0 / metrics.totalNx;
  const fx1 = selection.gx1 / metrics.totalNx;
  const fy0 = selection.gy0 / metrics.totalNy;
  const fy1 = selection.gy1 / metrics.totalNy;
  const xW = nw.x + fx0 * (se.x - nw.x);
  const xE = nw.x + fx1 * (se.x - nw.x);
  const yS = se.y + fy0 * (nw.y - se.y);
  const yN = se.y + fy1 * (nw.y - se.y);
  return L.latLngBounds(
    L.CRS.EPSG3857.unproject(L.point(xW, yS)),
    L.CRS.EPSG3857.unproject(L.point(xE, yN)),
  );
}

function makeAreaSelection(gx0, gy0, gx1, gy1) {
  return {
    gx0,
    gy0,
    gx1,
    gy1,
    nx: gx1 - gx0,
    ny: gy1 - gy0,
    bounds: selectionGeoBounds({ gx0, gy0, gx1, gy1 }),
  };
}

function defaultAreaSelectionForCell(i, j) {
  const site = state.run.site;
  const metrics = detailGridMetrics();
  const cellsX = Math.max(1, Math.round(site.dx / DETAIL_CELL_SIZE_M));
  const cellsY = Math.max(1, Math.round(site.dy / DETAIL_CELL_SIZE_M));
  const nx = Math.min(10, cellsX);
  const ny = Math.min(10, cellsY);
  let gx0 = i * cellsX + Math.floor((cellsX - nx) / 2);
  let gy0 = j * cellsY + Math.floor((cellsY - ny) / 2);
  gx0 = Math.max(0, Math.min(metrics.totalNx - nx, gx0));
  gy0 = Math.max(0, Math.min(metrics.totalNy - ny, gy0));
  return makeAreaSelection(gx0, gy0, gx0 + nx, gy0 + ny);
}

function snapAreaFromProjected(pointA, pointB) {
  const metrics = detailGridMetrics();
  const { nw, se } = projectedGridFrame();
  const spanX = se.x - nw.x;
  const spanY = nw.y - se.y;
  const fx1 = (pointA.x - nw.x) / spanX;
  const fx2 = (pointB.x - nw.x) / spanX;
  const fy1 = (pointA.y - se.y) / spanY;
  const fy2 = (pointB.y - se.y) / spanY;
  const fxMin = Math.max(0, Math.min(1, Math.min(fx1, fx2)));
  const fxMax = Math.max(0, Math.min(1, Math.max(fx1, fx2)));
  const fyMin = Math.max(0, Math.min(1, Math.min(fy1, fy2)));
  const fyMax = Math.max(0, Math.min(1, Math.max(fy1, fy2)));
  let gx0 = Math.floor(fxMin * metrics.totalNx + 1e-9);
  let gx1 = Math.ceil(fxMax * metrics.totalNx - 1e-9);
  let gy0 = Math.floor(fyMin * metrics.totalNy + 1e-9);
  let gy1 = Math.ceil(fyMax * metrics.totalNy - 1e-9);
  gx0 = Math.max(0, Math.min(metrics.totalNx - 1, gx0));
  gx1 = Math.max(gx0 + 1, Math.min(metrics.totalNx, gx1));
  gy0 = Math.max(0, Math.min(metrics.totalNy - 1, gy0));
  gy1 = Math.max(gy0 + 1, Math.min(metrics.totalNy, gy1));
  return makeAreaSelection(gx0, gy0, gx1, gy1);
}

function cellIndexAtLatLng(latlng, bounds, nx, ny) {
  const frame = gridProjectionFrame({ nx, ny }, bounds);
  const projected = L.CRS.EPSG3857.project(latlng);
  const i = Math.floor(
    ((projected.x - frame.nw.x) / (frame.se.x - frame.nw.x)) * nx,
  );
  const j = Math.floor(
    ((projected.y - frame.se.y) / (frame.nw.y - frame.se.y)) * ny,
  );
  return { i, j };
}

function subCellGeoBounds(bounds, i, j, nx, ny) {
  const nw = L.CRS.EPSG3857.project(bounds.getNorthWest());
  const se = L.CRS.EPSG3857.project(bounds.getSouthEast());
  const xW = nw.x + (i / nx) * (se.x - nw.x);
  const xE = nw.x + ((i + 1) / nx) * (se.x - nw.x);
  const yS = se.y + (j / ny) * (nw.y - se.y);
  const yN = se.y + ((j + 1) / ny) * (nw.y - se.y);
  return L.latLngBounds(
    L.CRS.EPSG3857.unproject(L.point(xW, yS)),
    L.CRS.EPSG3857.unproject(L.point(xE, yN)),
  );
}

function setDetailStatus(text, isError = false) {
  const element = $("detail-status");
  if (!element) return;
  element.textContent = text;
  element.classList.toggle("error", isError);
}

function ensureAreaPreview() {
  if (!state.areaPreview) {
    state.areaPreview = L.rectangle(
      L.latLngBounds([
        [-41.28, 174.76],
        [-41.27, 174.77],
      ]),
      {
        renderer: state.detailBorderRenderer,
        pane: "detailArrowPane",
        interactive: false,
        color: "#38bdf8",
        weight: 2.5,
        dashArray: "7 5",
        fillColor: "#38bdf8",
        fillOpacity: 0.12,
        className: "detail-area-preview",
      },
    );
  }
  return state.areaPreview;
}

function showAreaPreview(bounds) {
  if (!state.map) return;
  const rect = ensureAreaPreview();
  rect.setBounds(bounds);
  if (!state.map.hasLayer(rect)) rect.addTo(state.map);
}

function hideAreaPreview() {
  if (state.areaPreview && state.map && state.map.hasLayer(state.areaPreview)) {
    state.map.removeLayer(state.areaPreview);
  }
}

function refreshAreaPreview() {
  if (!state.map) return;
  if (state.areaSelecting && state.areaDragStart && state.areaDragLastLatLng) {
    const start = L.CRS.EPSG3857.unproject(state.areaDragStart);
    showAreaPreview(L.latLngBounds(start, state.areaDragLastLatLng));
    return;
  }
  if (!isMaxZoom() || state.detail || !state.areaSelection) {
    hideAreaPreview();
    return;
  }
  showAreaPreview(state.areaSelection.bounds);
}

function updateDetailControls() {
  const section = $("detail-section");
  if (!section) return;
  const visible = isMaxZoom();
  const detailOpen = $("detail-open");
  if (detailOpen) detailOpen.hidden = !visible;
  section.hidden = !visible;
  if (!visible) {
    const pointPanel = $("point-panel");
    if (
      pointPanel &&
      !pointPanel.hidden &&
      pointPanel.classList.contains("detail-mode")
    ) {
      closePointPanel();
    }
    refreshAreaPreview();
    return;
  }
  if (!state.areaSelection && state.selected) {
    state.areaSelection = defaultAreaSelectionForCell(
      state.selected.i,
      state.selected.j,
    );
  }
  const selection = state.areaSelection;
  const cells = selection ? selection.nx * selection.ny : 0;
  const tooLarge = Boolean(selection) && cells > MAX_DETAIL_CELLS;
  $("detail-caption").textContent = selection
    ? `${selection.nx} × ${selection.ny} cells @ 10 m · ${selection.nx * DETAIL_CELL_SIZE_M} × ${selection.ny * DETAIL_CELL_SIZE_M} m`
    : "no area selected";
  const selectButton = $("detail-select");
  selectButton.textContent = state.areaSelecting
    ? "Cancel selection"
    : "Select area";
  selectButton.disabled = Boolean(state.detailRunning);
  selectButton.classList.toggle("active", state.areaSelecting);
  selectButton.setAttribute("aria-pressed", String(state.areaSelecting));
  const runButton = $("detail-run");
  runButton.disabled =
    Boolean(state.detailRunning) || state.areaSelecting || !selection || tooLarge;
  runButton.textContent = state.detailRunning
    ? "Running 10 m simulation…"
    : selection
      ? `Run 10 m detail (${selection.nx} × ${selection.ny})`
      : "Run 10 m detail";
  const clear = $("detail-clear");
  clear.hidden = !state.detail;
  clear.disabled = Boolean(state.detailRunning);
  const info = $("detail-selection-info");
  if (info) {
    if (state.areaSelecting) {
      info.textContent = "Map dragging is paused: drag a box on the map to select a new detail area.";
      info.classList.remove("error");
    } else if (tooLarge) {
      info.textContent = `Selection too large: ${cells} cells (max ${MAX_DETAIL_CELLS}). Select a smaller area.`;
      info.classList.add("error");
    } else {
      info.textContent =
        "Use Select area to draw a different 10 m detail box on the map.";
      info.classList.remove("error");
    }
  }
  refreshAreaPreview();
}

function clearDetailPoint() {
  if (state.detailCellOutline && state.map) {
    state.map.removeLayer(state.detailCellOutline);
  }
  state.detailCellOutline = null;
  state.detailPoint = null;
  const point = $("detail-point");
  if (point) point.hidden = true;
  const profileCanvas = $("detail-profile-canvas");
  if (profileCanvas) {
    const ctx = profileCanvas.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, profileCanvas.width, profileCanvas.height);
  }
  const profileCaption = $("detail-profile-caption");
  if (profileCaption) profileCaption.textContent = "";
  drawDetailProfile();
  if (state.detail) drawDetailStructure();
}

function removeDetailLayers() {
  if (state.detailOverlay && state.map) {
    state.map.removeLayer(state.detailOverlay);
  }
  state.detailOverlay = null;
  if (state.detailRockOverlay && state.map) {
    state.map.removeLayer(state.detailRockOverlay);
  }
  state.detailRockOverlay = null;
  if (state.detailOutline && state.map) {
    state.map.removeLayer(state.detailOutline);
  }
  state.detailOutline = null;
  state.detailArrowLayer?.setSlice(null);
  clearDetailPoint();
  state.detailBounds = null;
  const structurePanel = $("structure-panel");
  if (structurePanel) structurePanel.hidden = true;
  const structureCaption = $("structure-caption");
  if (structureCaption) structureCaption.textContent = "";
  if (state.mediaModal) closeMediaModal();
  resetIllustration();
}

function clearDetail(message = "", isError = false) {
  state.detailToken += 1;
  state.detailRunning = false;
  removeDetailLayers();
  state.detail = null;
  state.detailKey = null;
  setDetailStatus(message, isError);
  refreshAreaPreview();
  updateDetailControls();
}

function renderDetailPoint(i, j) {
  const result = state.detail;
  if (!result || !state.detailBounds) return;
  const index = j * result.nx + i;
  const wet = Boolean(result.mask[index]);
  const speed = result.values[index];
  const depth = result.depth[index];
  const u = result.vectors?.u?.[index];
  const v = result.vectors?.v?.[index];
  const rockFraction = result.rock_fraction?.[index] ?? 0;
  const rockBlocked = Boolean(result.rock_blocked?.[index]);
  const rockRough = Boolean(result.rock_rough?.[index]);
  const bedConfidence = result.bed_confidence?.[index];
  const bedSource = result.bed_source?.[index];
  const bedDepth = result.bed_depth?.[index];
  const waterDepth = bedDepth ?? depth;
  const cellState = rockBlocked
    ? "Rock obstacle"
    : !wet
      ? "Land / dry"
      : rockRough
        ? "Rocky water (rough)"
        : "Water";
  state.detailPoint = { i, j };
  $("detail-point").hidden = false;
  $("detail-point-caption").textContent =
    `10 m detail cell · ${cellState}` +
    (rockFraction > 0 ? ` · rock ${Math.round(rockFraction * 100)}%` : "");
  $("detail-point-cell").textContent = `i ${i} · j ${j}`;
  $("detail-point-xy").textContent =
    `${Math.round(result.x0 + (i + 0.5) * result.dx).toLocaleString("en-NZ")}, ` +
    `${Math.round(result.y0 + (j + 0.5) * result.dy).toLocaleString("en-NZ")}`;
  const stats = [
    { label: "Depth-avg speed", value: formatCmS(speed) },
    {
      label: "Water depth (POC)",
      value:
        waterDepth === null || waterDepth === undefined
          ? "—"
          : `${waterDepth.toFixed(2)} m`,
    },
    { label: "Eastward (avg)", value: formatCmS(u) },
    { label: "Northward (avg)", value: formatCmS(v) },
    {
      label: "Rock cover",
      value: `${Math.round(rockFraction * 100)}%`,
    },
    { label: "Cell state", value: cellState },
    {
      label: "Bed confidence",
      value:
        bedConfidence === null || bedConfidence === undefined
          ? "—"
          : `${Math.round(bedConfidence * 100)}%`,
    },
    { label: "Bed source", value: bedSource ?? "—" },
  ];
  const statsElement = $("detail-point-stats");
  statsElement.innerHTML = "";
  for (const item of stats) {
    const wrapper = document.createElement("div");
    wrapper.className = "stat";
    const label = document.createElement("div");
    label.className = "label";
    label.textContent = item.label;
    const value = document.createElement("div");
    value.className = "value";
    value.textContent = item.value;
    wrapper.append(label, value);
    statsElement.append(wrapper);
  }
  if (state.detailCellOutline && state.map) {
    state.map.removeLayer(state.detailCellOutline);
  }
  const cellBounds = subCellGeoBounds(
    state.detailBounds,
    i,
    j,
    result.nx,
    result.ny,
  );
  state.detailCellOutline = L.rectangle(cellBounds, {
    renderer: state.detailBorderRenderer,
    pane: "detailArrowPane",
    interactive: false,
    color: "#ffffff",
    weight: 2.5,
    opacity: 1,
    fillColor: "#22d3ee",
    fillOpacity: 0.35,
    className: "detail-cell-highlight",
  }).addTo(state.map);
  $("detail-point").scrollIntoView({ block: "nearest", behavior: "smooth" });
  drawDetailProfile();
  drawDetailStructure();
}

function drawDetailProfile() {
  const canvas = $("detail-profile-canvas");
  if (!canvas) return;
  const result = state.detail;
  const point = state.detailPoint;
  const caption = $("detail-profile-caption");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!result || !point || !result.layers || !width || !height) {
    if (caption) caption.textContent = "";
    return;
  }
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const index = point.j * result.nx + point.i;
  const layers = result.layers;
  const sigmas = layers.sigma || [];
  const values = (layers.speed || []).map((layer) => {
    const value = layer[index];
    return value === null || value === undefined ? null : value * SPEED_TO_CM_S;
  });
  const wet = Boolean(result.mask[index]);
  const hasData = wet && values.some((value) => value !== null);
  if (!hasData) {
    ctx.fillStyle = "#64748b";
    ctx.font = "12px ui-sans-serif, system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("No water column at this cell", width / 2, height / 2);
    if (caption) {
      caption.textContent = result.rock_blocked?.[index]
        ? "rock obstacle"
        : "land / dry";
    }
    return;
  }
  const finite = values.filter((value) => value !== null);
  const maxValue = Math.max(...finite, 0.1);
  const xMax = Math.max(0.2, maxValue * 1.15);
  const margin = { top: 12, right: 12, bottom: 22, left: 38 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;
  const accent = "#0f766e";
  const ink = "#475569";
  const grid = "#e2e8f0";
  ctx.font = "11px ui-sans-serif, system-ui, sans-serif";
  ctx.lineWidth = 1;
  ctx.strokeStyle = grid;
  for (let k = 0; k <= 2; k++) {
    const x = margin.left + (k / 2) * plotW;
    ctx.beginPath();
    ctx.moveTo(x, margin.top);
    ctx.lineTo(x, margin.top + plotH);
    ctx.stroke();
    ctx.fillStyle = ink;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(((k / 2) * xMax).toFixed(xMax >= 10 ? 0 : 1), x, margin.top + plotH + 6);
  }
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  sigmas.forEach((sigma, idx) => {
    const y = margin.top + sigma * plotH;
    ctx.strokeStyle = grid;
    ctx.beginPath();
    ctx.moveTo(margin.left, y);
    ctx.lineTo(margin.left + plotW, y);
    ctx.stroke();
    if (idx === 0 || idx === sigmas.length - 1 || idx === Math.floor(sigmas.length / 2)) {
      ctx.fillStyle = ink;
      ctx.fillText(`σ ${sigma.toFixed(2)}`, margin.left - 6, y);
    }
  });
  ctx.fillStyle = ink;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillText("cm/s", margin.left + plotW / 2, height - 13);
  const xFor = (value) => margin.left + (value / xMax) * plotW;
  const yFor = (sigma) => margin.top + sigma * plotH;
  ctx.strokeStyle = accent;
  ctx.fillStyle = accent;
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  let drawing = false;
  ctx.beginPath();
  values.forEach((value, idx) => {
    if (value === null) {
      drawing = false;
      return;
    }
    const x = xFor(value);
    const y = yFor(sigmas[idx]);
    if (!drawing) {
      ctx.moveTo(x, y);
      drawing = true;
    } else {
      ctx.lineTo(x, y);
    }
  });
  ctx.stroke();
  values.forEach((value, idx) => {
    if (value === null) return;
    ctx.beginPath();
    ctx.arc(xFor(value), yFor(sigmas[idx]), 3, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = accent;
    ctx.stroke();
  });
  const surface = values[0];
  const bottom = values[values.length - 1];
  if (caption) {
    caption.textContent =
      `${formatCmS(surface === null ? null : surface / SPEED_TO_CM_S, 2)} surface · ` +
      `${formatCmS(bottom === null ? null : bottom / SPEED_TO_CM_S, 2)} bed`;
  }
}

const structureIndexCache = new Map();

function loadImagePixels(dataUrl) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => {
      const c = document.createElement("canvas");
      c.width = image.naturalWidth;
      c.height = image.naturalHeight;
      const ctx = c.getContext("2d");
      ctx.drawImage(image, 0, 0);
      resolve({
        width: c.width,
        height: c.height,
        data: ctx.getImageData(0, 0, c.width, c.height).data,
      });
    };
    image.onerror = () => reject(new Error("Could not decode detail image"));
    image.src = dataUrl;
  });
}

function prepareDenseStructure(result) {
  if (!result || result._dense || result._denseLoading) return;
  result._denseLoading = true;
  const bedPromise = result.bed_depth_image
    ? loadImagePixels(result.bed_depth_image)
    : Promise.resolve(null);
  const rockPromise = result.rock_image
    ? loadImagePixels(result.rock_image)
    : Promise.resolve(null);
  Promise.all([bedPromise, rockPromise])
    .then(([bed, rock]) => {
      result._denseLoading = false;
      result._dense = bed ? { bed, rock } : null;
      if (state.detail === result) {
        drawDetailStructure();
        drawModalStructureIfOpen();
      }
    })
    .catch(() => {
      result._denseLoading = false;
      result._dense = null;
    });
}

function getStructureGL(glCanvas) {
  if (!state.structureGLs) state.structureGLs = new Map();
  const existing = state.structureGLs.get(glCanvas);
  if (existing) return existing;
  const gl =
    glCanvas.getContext("webgl2", { antialias: true, alpha: false }) ||
    glCanvas.getContext("webgl", { antialias: true, alpha: false });
  if (!gl) return null;
  let uintExt = true;
  if (!(typeof WebGL2RenderingContext !== "undefined" && gl instanceof WebGL2RenderingContext)) {
    uintExt = Boolean(gl.getExtension("OES_element_index_uint"));
  }
  if (!uintExt) return null;
  const compile = (type, source) => {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      gl.deleteShader(shader);
      return null;
    }
    return shader;
  };
  const vertexShader = compile(
    gl.VERTEX_SHADER,
    "attribute vec3 a_pos; attribute vec3 a_color; varying vec3 v_color; void main(){ gl_Position = vec4(a_pos, 1.0); v_color = a_color; }",
  );
  const fragmentShader = compile(
    gl.FRAGMENT_SHADER,
    "precision mediump float; varying vec3 v_color; void main(){ gl_FragColor = vec4(v_color, 1.0); }",
  );
  if (!vertexShader || !fragmentShader) return null;
  const program = gl.createProgram();
  gl.attachShader(program, vertexShader);
  gl.attachShader(program, fragmentShader);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
  const vertexBuffer = gl.createBuffer();
  const indexBuffer = gl.createBuffer();
  const stateGL = {
    canvas: glCanvas,
    gl,
    program,
    aPos: gl.getAttribLocation(program, "a_pos"),
    aColor: gl.getAttribLocation(program, "a_color"),
    vertexBuffer,
    indexBuffer,
    indexKey: null,
    indexCount: 0,
  };
  state.structureGLs.set(glCanvas, stateGL);
  return stateGL;
}

function getStructureIndices(width, height) {
  const key = `${width}x${height}`;
  if (structureIndexCache.has(key)) return structureIndexCache.get(key);
  if (structureIndexCache.size > 3) structureIndexCache.clear();
  const count = (width - 1) * (height - 1) * 6;
  const indices = new Uint32Array(count);
  let p = 0;
  for (let r = 0; r < height - 1; r++) {
    for (let c = 0; c < width - 1; c++) {
      const a = r * width + c;
      const b = a + 1;
      const d = a + width;
      const e = d + 1;
      indices[p++] = a;
      indices[p++] = d;
      indices[p++] = b;
      indices[p++] = b;
      indices[p++] = d;
      indices[p++] = e;
    }
  }
  structureIndexCache.set(key, { indices, count });
  return { indices, count };
}

function drawDenseStructure(
  result,
  glCanvas,
  overlayCanvas,
  captionEl = $("structure-caption"),
) {
  const dense = result._dense;
  if (!dense?.bed) return false;
  const cssW = overlayCanvas.clientWidth;
  const cssH = overlayCanvas.clientHeight;
  if (!cssW || !cssH) return false;
  const dpr = window.devicePixelRatio || 1;
  for (const canvas of [glCanvas, overlayCanvas]) {
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
  }
  const glState = getStructureGL(glCanvas);
  if (!glState) return false;
  const gl = glState.gl;
  const bed = dense.bed;
  const rock = dense.rock;
  const W = bed.width;
  const H = bed.height;
  const nx = result.nx;
  const ny = result.ny;
  const widthM = nx * result.dx;
  const heightM = ny * result.dy;
  const depthScale = Number(result.bed_depth_image_scale_m || 40);
  const rockBlocked = result.rock_blocked || [];
  const rockFraction = result.rock_fraction || [];
  const chartDepth = result.chart_depth || [];
  const colCell = new Int32Array(W);
  for (let c = 0; c < W; c++) {
    colCell[c] = Math.min(nx - 1, Math.floor(((c + 0.5) / W) * nx));
  }
  const rowCell = new Int32Array(H);
  for (let r = 0; r < H; r++) {
    rowCell[r] = Math.min(ny - 1, Math.floor(((r + 0.5) / H) * ny));
  }
  const bedData = bed.data;
  const rockData = rock?.data;
  const rockW = rock?.width || 0;
  const rockH = rock?.height || 0;
  let maxDepth = 2;
  for (let p = 3; p < bedData.length; p += 4) {
    if (bedData[p] > 0) {
      const depth = (bedData[p - 3] / 255) * depthScale;
      if (depth > maxDepth) maxDepth = depth;
    }
  }
  const zExag = Math.min(3, Math.max(1.2, 12 / Math.max(maxDepth, 1)));
  const yaw = 0.62;
  const pitch = 0.58;
  const cosY = Math.cos(yaw);
  const sinY = Math.sin(yaw);
  const sinP = Math.sin(pitch);
  const cosP = Math.cos(pitch);
  const raw = (x, y, z) => {
    const xc = x - widthM / 2;
    const yc = y - heightM / 2;
    const rx = xc * cosY - yc * sinY;
    const ry = xc * sinY + yc * cosY;
    return [rx, ry * sinP - z * zExag * cosP, ry * cosP + z * zExag * sinP];
  };
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minD = Infinity;
  let maxD = -Infinity;
  for (const x of [0, widthM]) {
    for (const y of [0, heightM]) {
      for (const z of [0, -maxDepth]) {
        const [rx, sy, dep] = raw(x, y, z);
        minX = Math.min(minX, rx);
        maxX = Math.max(maxX, rx);
        minY = Math.min(minY, sy);
        maxY = Math.max(maxY, sy);
        minD = Math.min(minD, dep);
        maxD = Math.max(maxD, dep);
      }
    }
  }
  const pad = 14;
  const scale = Math.min(
    (cssW - pad * 2) / Math.max(maxX - minX, 1e-6),
    (cssH - pad * 2) / Math.max(maxY - minY, 1e-6),
  );
  const offsetX = cssW / 2 - ((minX + maxX) / 2) * scale;
  const offsetY = cssH / 2 - ((minY + maxY) / 2) * scale;
  const project = (x, y, z) => {
    const [rx, sy, dep] = raw(x, y, z);
    return [
      offsetX + rx * scale,
      offsetY + sy * scale,
      maxD > minD ? 1 - (2 * (dep - minD)) / (maxD - minD) : 0,
    ];
  };
  const depthRamp = [
    [254, 240, 138],
    [56, 189, 248],
    [59, 130, 246],
    [99, 102, 241],
  ];
  const vertices = new Float32Array(W * H * 6);
  let vp = 0;
  for (let r = 0; r < H; r++) {
    const y = heightM - ((r + 0.5) / H) * heightM;
    const rr = rockData
      ? Math.min(rockH - 1, Math.floor(((r + 0.5) / H) * rockH))
      : 0;
    for (let c = 0; c < W; c++) {
      const x = ((c + 0.5) / W) * widthM;
      const bi = (r * W + c) * 4;
      const bedAlpha = bedData[bi + 3];
      const depth = bedAlpha > 0 ? (bedData[bi] / 255) * depthScale : null;
      const cellIdx = (ny - 1 - rowCell[r]) * nx + colCell[c];
      let rockHit = false;
      if (rockData) {
        const rc = Math.min(rockW - 1, Math.floor(((c + 0.5) / W) * rockW));
        const ri = (rr * rockW + rc) * 4;
        rockHit = rockData[ri + 3] > 20;
      }
      const blocked = Boolean(rockBlocked[cellIdx]);
      let z;
      let color;
      if (rockHit) {
        if (blocked) {
          z = 0.0;
          color = [244, 114, 182];
        } else {
          const d =
            depth === null
              ? Number(chartDepth[cellIdx] ?? result.depth?.[cellIdx] ?? 4)
              : depth;
          z = -d;
          const mix = 0.6 + 0.3 * Math.min(1, rockFraction[cellIdx] || 0);
          color = [219, 39, 119].map(
            (value, channel) =>
              value * mix +
              sampleColor(
                depthRamp,
                Math.min(1, d / 40),
              )[channel] *
                (1 - mix),
          );
        }
      } else if (depth !== null) {
        z = -depth;
        color = sampleColor(depthRamp, Math.min(1, depth / 40));
      } else if (blocked) {
        const d = Number(chartDepth[cellIdx] ?? result.depth?.[cellIdx] ?? 4);
        z = -Math.max(d, 0.5);
        color = [62, 38, 58];
      } else {
        z = 0;
        color = [44, 55, 74];
      }
      const projected = project(x, y, z);
      const screenX = projected[0];
      const screenY = projected[1];
      const ndcZ = projected[2];
      vertices[vp++] = (screenX / cssW) * 2 - 1;
      vertices[vp++] = 1 - (screenY / cssH) * 2;
      vertices[vp++] = ndcZ;
      vertices[vp++] = color[0] / 255;
      vertices[vp++] = color[1] / 255;
      vertices[vp++] = color[2] / 255;
    }
  }
  gl.viewport(0, 0, glCanvas.width, glCanvas.height);
  gl.clearColor(0.043, 0.071, 0.125, 1);
  gl.clearDepth(1.0);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LEQUAL);
  gl.disable(gl.BLEND);
  gl.useProgram(glState.program);
  gl.bindBuffer(gl.ARRAY_BUFFER, glState.vertexBuffer);
  gl.bufferData(gl.ARRAY_BUFFER, vertices, gl.DYNAMIC_DRAW);
  gl.enableVertexAttribArray(glState.aPos);
  gl.vertexAttribPointer(glState.aPos, 3, gl.FLOAT, false, 24, 0);
  gl.enableVertexAttribArray(glState.aColor);
  gl.vertexAttribPointer(glState.aColor, 3, gl.FLOAT, false, 24, 12);
  const indexData = getStructureIndices(W, H);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, glState.indexBuffer);
  if (glState.indexKey !== `${W}x${H}`) {
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, indexData.indices, gl.STATIC_DRAW);
    glState.indexKey = `${W}x${H}`;
    glState.indexCount = indexData.count;
  }
  gl.drawElements(gl.TRIANGLES, indexData.count, gl.UNSIGNED_INT, 0);

  // 2D overlay: selected-cell current arrows and selection outline.
  const ctx = overlayCanvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  glCanvas.style.display = "block";
  const dp = state.detailPoint;
  const meanBedConfidence = result.stats?.bed_confidence_mean;
  const bedMeanNote =
    meanBedConfidence === null || meanBedConfidence === undefined
      ? ""
      : ` · bed POC mean confidence ${Math.round(meanBedConfidence * 100)}%`;
  let captionText = `Dense per-aerial-pixel bed depth (${W} × ${H} px), pixel-level rock mask and water surface${bedMeanNote}. Click a 10 m cell to show its 8-layer current profile.`;
  if (dp && dp.i >= 0 && dp.i < nx && dp.j >= 0 && dp.j < ny) {
    const idx = dp.j * nx + dp.i;
    const xCenter = (dp.i + 0.5) * result.dx;
    const yCenter = (dp.j + 0.5) * result.dy;
    if (result.mask?.[idx]) {
      const depth = result.depth?.[idx] ?? 0;
      const x0 = dp.i * result.dx;
      const x1 = x0 + result.dx;
      const y0 = dp.j * result.dy;
      const y1 = y0 + result.dy;
      const corners = [
        project(x0, y0, -depth),
        project(x1, y0, -depth),
        project(x1, y1, -depth),
        project(x0, y1, -depth),
      ];
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 2;
      ctx.beginPath();
      corners.forEach((p, index) => {
        if (index === 0) ctx.moveTo(p[0], p[1]);
        else ctx.lineTo(p[0], p[1]);
      });
      ctx.closePath();
      ctx.stroke();
      const top = project(xCenter, yCenter, 0);
      const bottom = project(xCenter, yCenter, -depth);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(34, 211, 238, 0.75)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(top[0], top[1]);
      ctx.lineTo(bottom[0], bottom[1]);
      ctx.stroke();
      ctx.restore();
      const layers = result.layers;
      if (layers?.sigma && layers?.speed) {
        const nLayers = layers.n_sigma || layers.sigma.length;
        const minDim = Math.min(widthM, heightM);
        for (let layerIndex = 0; layerIndex < nLayers; layerIndex++) {
          const speed = layers.speed[layerIndex]?.[idx];
          const u = layers.u?.[layerIndex]?.[idx];
          const v = layers.v?.[layerIndex]?.[idx];
          if (
            speed === null ||
            speed === undefined ||
            u === null ||
            u === undefined ||
            v === null ||
            v === undefined
          ) {
            continue;
          }
          const mag = Math.hypot(u, v);
          if (mag < 1e-7) continue;
          const sigma = layers.sigma[layerIndex];
          const z = -sigma * depth;
          const lenM =
            minDim * 0.07 +
            minDim * 0.17 * Math.min(1, speed / SPEED_SCALE_MAX);
          const ux = u / mag;
          const uy = v / mag;
          const a = project(
            xCenter - (ux * lenM) / 2,
            yCenter - (uy * lenM) / 2,
            z,
          );
          const b = project(
            xCenter + (ux * lenM) / 2,
            yCenter + (uy * lenM) / 2,
            z,
          );
          ctx.strokeStyle = "rgba(2, 6, 23, 0.8)";
          ctx.lineWidth = 3;
          ctx.beginPath();
          ctx.moveTo(a[0], a[1]);
          ctx.lineTo(b[0], b[1]);
          ctx.stroke();
          ctx.strokeStyle = "#fde68a";
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.moveTo(a[0], a[1]);
          ctx.lineTo(b[0], b[1]);
          ctx.stroke();
          const angle = Math.atan2(b[1] - a[1], b[0] - a[0]);
          const head = 4.5;
          ctx.beginPath();
          ctx.moveTo(
            b[0] - head * Math.cos(angle - Math.PI / 6),
            b[1] - head * Math.sin(angle - Math.PI / 6),
          );
          ctx.lineTo(b[0], b[1]);
          ctx.lineTo(
            b[0] - head * Math.cos(angle + Math.PI / 6),
            b[1] - head * Math.sin(angle + Math.PI / 6),
          );
          ctx.stroke();
        }
      }
      const surfaceSpeed = result.layers?.speed?.[0]?.[idx];
      const bottomSpeed =
        result.layers?.speed?.[
          (result.layers?.n_sigma || result.layers?.speed?.length || 1) - 1
        ]?.[idx];
      const bedSrc = result.bed_source?.[idx];
      const bedConf = result.bed_confidence?.[idx];
      const bedNote = bedSrc
        ? ` · bed ${bedSrc}${bedConf !== null && bedConf !== undefined ? ` ${Math.round(bedConf * 100)}%` : ""}`
        : "";
      captionText = `Cell i ${dp.i} · j ${dp.j} · depth ${depth.toFixed(1)} m · surface ${formatCmS(surfaceSpeed)} · bed ${formatCmS(bottomSpeed)} · rock ${Math.round((rockFraction[idx] || 0) * 100)}%${bedNote}`;
    } else {
      const isRock = Boolean(rockBlocked[idx]);
      const bedSrc = result.bed_source?.[idx];
      const bedConf = result.bed_confidence?.[idx];
      const bedNote = bedSrc
        ? ` · bed ${bedSrc}${bedConf !== null && bedConf !== undefined ? ` ${Math.round(bedConf * 100)}%` : ""}`
        : "";
      captionText = `Cell i ${dp.i} · j ${dp.j} · ${
        isRock ? "rock obstacle" : "land / dry"
      } · rock ${Math.round((rockFraction[idx] || 0) * 100)}%${bedNote}`;
    }
  }
  if (captionEl) captionEl.textContent = captionText;
  return true;
}

function compassDirection(u, v) {
  if (Math.abs(u) < 1e-9 && Math.abs(v) < 1e-9) return "calm";
  const angle = ((Math.atan2(u, v) * 180) / Math.PI + 360) % 360;
  const names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  return names[Math.floor((angle + 22.5) / 45) % 8];
}

function illustrationOverlayText(result) {
  const stats = result.stats || {};
  const mask = result.mask || [];
  const u = result.vectors?.u || [];
  const v = result.vectors?.v || [];
  let su = 0;
  let sv = 0;
  let count = 0;
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i] || u[i] === null || u[i] === undefined) continue;
    if (v[i] === null || v[i] === undefined) continue;
    su += Number(u[i]);
    sv += Number(v[i]);
    count += 1;
  }
  const meanU = count ? su / count : 0;
  const meanV = count ? sv / count : 0;
  const meanSpeed = Math.hypot(meanU, meanV);
  const direction = compassDirection(meanU, meanV);
  const depthMin = stats.depth_min_m;
  const depthMax = stats.depth_max_m;
  const depthText =
    depthMin !== undefined && depthMin !== null && depthMax !== undefined
      ? `~${Number(depthMin).toFixed(0)}–${Number(depthMax).toFixed(0)} m depth`
      : "depth estimate";
  const rockPct = stats.rock_cells
    ? Math.round((100 * stats.rock_cells) / Math.max(stats.wet_cells || 1, 1))
    : 0;
  const surfaceSpeed =
    stats.speed_surface_mean_cm_s === null ||
    stats.speed_surface_mean_cm_s === undefined
      ? null
      : stats.speed_surface_mean_cm_s / 100;
  const bottomSpeed =
    stats.speed_bottom_mean_cm_s === null ||
    stats.speed_bottom_mean_cm_s === undefined
      ? null
      : stats.speed_bottom_mean_cm_s / 100;
  return (
    `${formatTime(result.time)} · ${depthText} · rock cover ${rockPct}% · ` +
    `mean current ${direction} ${formatCmS(meanSpeed)} · ` +
    `surface ${formatCmS(surfaceSpeed)} / bed ${formatCmS(bottomSpeed)} · ` +
    `context only — interpretation left to the user.`
  );
}

function resetIllustration() {
  state.illustrationToken += 1;
  state.illustrationRunning = false;
  state.illustrationShown = false;
  const image = $("illustration-image");
  if (image) image.removeAttribute("src");
  const wrap = $("illustration-wrap");
  if (wrap) wrap.hidden = true;
  const overlay = $("illustration-overlay");
  if (overlay) overlay.textContent = "";
  const status = $("illustration-status");
  if (status) {
    status.textContent = "";
    status.classList.remove("error");
  }
  const button = $("illustration-generate");
  if (button) {
    button.disabled = false;
    button.textContent = "Generate illustrative underwater scene";
  }
  const expand = $("illustration-expand");
  if (expand) expand.hidden = true;
}

async function generateIllustration(regenerate = false) {
  const result = state.detail;
  if (!result || !state.source || state.illustrationRunning) return;
  const token = ++state.illustrationToken;
  const button = $("illustration-generate");
  const status = $("illustration-status");
  state.illustrationRunning = true;
  button.disabled = true;
  button.textContent = "Generating illustrative reef scene…";
  if (status) {
    status.textContent = "Generating on local RTX GPU (SD-Turbo)…";
    status.classList.remove("error");
  }
  try {
    const data = await state.source.generateIllustration({
      runId: state.run.run_id,
      gx0: result.gx0,
      gy0: result.gy0,
      gx1: result.gx1,
      gy1: result.gy1,
      timeIndex: result.time_index,
      cellI: state.detailPoint?.i ?? null,
      cellJ: state.detailPoint?.j ?? null,
      seed: regenerate ? Math.floor(Math.random() * 2_000_000_000) : null,
    });
    if (token !== state.illustrationToken) return;
    state.illustrationRunning = false;
    state.illustrationShown = true;
    const image = $("illustration-image");
    if (image) image.src = data.image_data_url;
    const wrap = $("illustration-wrap");
    if (wrap) {
      wrap.hidden = false;
      wrap.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
    const overlay = $("illustration-overlay");
    const overlayText = illustrationOverlayText(result);
    if (overlay) overlay.textContent = overlayText;
    const expand = $("illustration-expand");
    if (expand) expand.hidden = false;
    if (state.mediaModal === "illustration") {
      const modalImage = $("modal-illustration-image");
      if (modalImage) modalImage.src = data.image_data_url;
      const modalOverlay = $("modal-illustration-overlay");
      if (modalOverlay) modalOverlay.textContent = overlayText;
    }
    if (status) {
      const modelLabel =
        data.model === "sdxl-turbo-scientific-cutaway"
          ? "SDXL-Turbo · local RTX · scientific cutaway prompt"
          : data.model === "sdxl-turbo-img2img"
            ? "SDXL-Turbo · local RTX"
            : data.model === "sdxl-turbo"
              ? "SDXL-Turbo · local RTX"
              : data.model === "sd-turbo"
                ? "SD-Turbo · local RTX"
                : "schematic fallback";
      status.textContent =
        `${modelLabel} · ${data.width}×${data.height} · illustrative only${data.cached ? " · cached" : ""}`;
    }
    button.disabled = false;
    button.textContent = "Regenerate illustrative underwater scene";
  } catch (error) {
    if (token !== state.illustrationToken) return;
    state.illustrationRunning = false;
    button.disabled = false;
    button.textContent = state.illustrationShown
      ? "Regenerate illustrative underwater scene"
      : "Generate illustrative underwater scene";
    if (status) {
      status.textContent = `Illustration failed: ${error.message}`;
      status.classList.add("error");
    }
  }
}

function drawModalStructureIfOpen() {
  if (state.mediaModal !== "structure") return;
  const result = state.detail;
  const glCanvas = $("modal-structure-gl-canvas");
  const overlayCanvas = $("modal-structure-canvas");
  const caption = $("modal-structure-caption");
  if (!result || !glCanvas || !overlayCanvas) return;
  if (result._dense) {
    drawDenseStructure(result, glCanvas, overlayCanvas, caption);
  } else {
    if (caption) {
      caption.textContent = result.bed_depth_image
        ? "Loading dense per-pixel 3D structure…"
        : "Dense 3D structure is not available for this result.";
    }
    if (result.bed_depth_image) prepareDenseStructure(result);
  }
}

function openStructureModal() {
  if (!state.detail) return;
  state.mediaModal = "structure";
  $("media-modal-title").textContent =
    "Simulated 3D underwater structure (expanded)";
  $("modal-structure").hidden = false;
  $("modal-illustration").hidden = true;
  $("media-modal").hidden = false;
  requestAnimationFrame(() => drawModalStructureIfOpen());
}

function openIllustrationModal() {
  const image = $("illustration-image");
  if (!state.detail || !state.illustrationShown || !image?.src) return;
  state.mediaModal = "illustration";
  $("media-modal-title").textContent =
    "Illustrative underwater structure (expanded · AI-generated)";
  $("modal-structure").hidden = true;
  $("modal-illustration").hidden = false;
  $("modal-illustration-image").src = image.src;
  $("modal-illustration-overlay").textContent =
    $("illustration-overlay").textContent;
  $("media-modal").hidden = false;
}

function closeMediaModal() {
  state.mediaModal = null;
  const modal = $("media-modal");
  if (modal) modal.hidden = true;
  const modalImage = $("modal-illustration-image");
  if (modalImage) modalImage.removeAttribute("src");
  const caption = $("modal-structure-caption");
  if (caption) caption.textContent = "";
}

function openInfoModal() {
  const modal = $("info-modal");
  if (!modal || !modal.hidden) return;
  closeChoiceBars();
  closeDepthControl();
  modal.hidden = false;
  $("info-open").setAttribute("aria-expanded", "true");
  $("info-modal-close").focus();
}

function closeInfoModal() {
  const modal = $("info-modal");
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  $("info-open").setAttribute("aria-expanded", "false");
  $("info-open").focus();
}

function drawDetailStructure() {
  const canvas = $("structure-canvas");
  const glCanvas = $("structure-gl-canvas");
  const result = state.detail;
  if (!canvas || !result || canvas.closest("[hidden]")) return;
  if (result.bed_depth_image && !result._dense && !result._denseLoading) {
    prepareDenseStructure(result);
  }
  if (result._dense && glCanvas) {
    if (drawDenseStructure(result, glCanvas, canvas)) return;
  }
  if (glCanvas) glCanvas.style.display = "none";
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const bg = ctx.createLinearGradient(0, 0, 0, height);
  bg.addColorStop(0, "#0b1220");
  bg.addColorStop(1, "#111c33");
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);

  const nx = result.nx;
  const ny = result.ny;
  const dx = result.dx;
  const dy = result.dy;
  const widthM = nx * dx;
  const heightM = ny * dy;
  const chartDepth = result.chart_depth || [];
  let maxDepth = 2;
  for (const value of chartDepth) {
    if (value !== null && value !== undefined && value > maxDepth) maxDepth = value;
  }
  for (const value of result.depth || []) {
    if (value !== null && value !== undefined && value > maxDepth) maxDepth = value;
  }
  const zExag = Math.min(3, Math.max(1.2, 12 / Math.max(maxDepth, 1)));
  const yaw = 0.62;
  const pitch = 0.58;
  const cosY = Math.cos(yaw);
  const sinY = Math.sin(yaw);
  const sinP = Math.sin(pitch);
  const cosP = Math.cos(pitch);
  const raw = (px, py, z) => {
    const xc = px - widthM / 2;
    const yc = py - heightM / 2;
    const rx = xc * cosY - yc * sinY;
    const ry = xc * sinY + yc * cosY;
    return [rx, ry * sinP - z * zExag * cosP];
  };
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (const px of [0, widthM]) {
    for (const py of [0, heightM]) {
      for (const z of [0, -maxDepth]) {
        const [rx, ry] = raw(px, py, z);
        minX = Math.min(minX, rx);
        maxX = Math.max(maxX, rx);
        minY = Math.min(minY, ry);
        maxY = Math.max(maxY, ry);
      }
    }
  }
  const pad = 14;
  const scale = Math.min(
    (width - pad * 2) / Math.max(maxX - minX, 1e-6),
    (height - pad * 2) / Math.max(maxY - minY, 1e-6),
  );
  const offsetX = width / 2 - ((minX + maxX) / 2) * scale;
  const offsetY = height / 2 - ((minY + maxY) / 2) * scale;
  const project = (px, py, z) => {
    const [rx, ry] = raw(px, py, z);
    return [offsetX + rx * scale, offsetY + ry * scale];
  };
  const polygon = (points, fill, stroke = null, lineWidth = 1) => {
    ctx.beginPath();
    points.forEach((point, index) => {
      if (index === 0) ctx.moveTo(point[0], point[1]);
      else ctx.lineTo(point[0], point[1]);
    });
    ctx.closePath();
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lineWidth;
      ctx.stroke();
    }
  };
  const quad = (x0, y0, x1, y1, z, fill, stroke, lineWidth) => {
    polygon(
      [
        project(x0, y0, z),
        project(x1, y0, z),
        project(x1, y1, z),
        project(x0, y1, z),
      ],
      fill,
      stroke,
      lineWidth,
    );
  };

  const depthRamp = [
    [254, 240, 138],
    [56, 189, 248],
    [59, 130, 246],
    [99, 102, 241],
  ];
  const rgbString = (color, alpha = 1) =>
    `rgba(${Math.round(color[0])}, ${Math.round(color[1])}, ${Math.round(color[2])}, ${alpha})`;
  const rockFraction = result.rock_fraction || [];
  const rockBlocked = result.rock_blocked || [];
  const mask = result.mask || [];
  const cells = [];
  for (let j = 0; j < ny; j++) {
    for (let i = 0; i < nx; i++) {
      const xc = (i + 0.5) * dx - widthM / 2;
      const yc = (j + 0.5) * dy - heightM / 2;
      cells.push({
        i,
        j,
        idx: j * nx + i,
        order: xc * sinY + yc * cosY,
      });
    }
  }
  cells.sort((a, b) => a.order - b.order);

  for (const cell of cells) {
    const { i, j, idx } = cell;
    const x0 = i * dx;
    const x1 = (i + 1) * dx;
    const y0 = j * dy;
    const y1 = (j + 1) * dy;
    if (mask[idx]) {
      const depth =
        result.depth[idx] ?? chartDepth[idx] ?? 0;
      const z = -depth;
      let color = sampleColor(depthRamp, Math.min(1, depth / 40));
      const frac = rockFraction[idx] || 0;
      if (frac > 0.005 && !rockBlocked[idx]) {
        const mix = Math.min(0.65, frac * 2.0);
        color = color.map(
          (value, channel) => value * (1 - mix) + [219, 39, 119][channel] * mix,
        );
      }
      quad(
        x0,
        y0,
        x1,
        y1,
        z,
        rgbString(color, 0.95),
        "rgba(15, 23, 42, 0.28)",
        0.5,
      );
    } else if (rockBlocked[idx]) {
      const baseDepth = chartDepth[idx] ?? result.depth?.[idx] ?? 6;
      const zBottom = -baseDepth;
      const zTop = 0.35;
      const c = [
        project(x0, y0, zBottom),
        project(x1, y0, zBottom),
        project(x1, y1, zBottom),
        project(x0, y1, zBottom),
      ];
      const t = [
        project(x0, y0, zTop),
        project(x1, y0, zTop),
        project(x1, y1, zTop),
        project(x0, y1, zTop),
      ];
      const sideShades = ["#9d174d", "#be185d", "#831843", "#be185d"];
      for (let edge = 0; edge < 4; edge++) {
        const next = (edge + 1) % 4;
        polygon(
          [c[edge], c[next], t[next], t[edge]],
          sideShades[edge],
          "rgba(15, 23, 42, 0.25)",
          0.5,
        );
      }
      polygon(t, "#f472b6", "rgba(255, 255, 255, 0.4)", 0.6);
    } else {
      quad(
        x0,
        y0,
        x1,
        y1,
        0,
        "rgba(148, 163, 184, 0.62)",
        "rgba(15, 23, 42, 0.18)",
        0.5,
      );
    }
  }

  // Translucent water surface over wet cells.
  for (const cell of cells) {
    if (!mask[cell.idx]) continue;
    const { i, j } = cell;
    quad(
      i * dx,
      j * dy,
      (i + 1) * dx,
      (j + 1) * dy,
      0,
      "rgba(56, 189, 248, 0.12)",
      "rgba(186, 230, 253, 0.10)",
      0.5,
    );
  }

  const dp = state.detailPoint;
  const meanBedConfidence = result.stats?.bed_confidence_mean;
  const bedMeanNote =
    meanBedConfidence === null || meanBedConfidence === undefined
      ? ""
      : ` · bed POC mean confidence ${Math.round(meanBedConfidence * 100)}%`;
  let captionText =
    `Bed depth, rock obstacles and translucent water surface${bedMeanNote}. Click a 10 m detail cell to show its vertical current profile.`;
  if (dp && dp.i >= 0 && dp.i < nx && dp.j >= 0 && dp.j < ny) {
    const idx = dp.j * nx + dp.i;
    const xCenter = (dp.i + 0.5) * dx;
    const yCenter = (dp.j + 0.5) * dy;
    if (mask[idx]) {
      const depth = result.depth[idx] ?? 0;
      quad(
        dp.i * dx,
        dp.j * dy,
        (dp.i + 1) * dx,
        (dp.j + 1) * dy,
        -depth,
        null,
        "#22d3ee",
        2,
      );
      const p0 = project(xCenter, yCenter, 0);
      const p1 = project(xCenter, yCenter, -depth);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(34, 211, 238, 0.75)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(p0[0], p0[1]);
      ctx.lineTo(p1[0], p1[1]);
      ctx.stroke();
      ctx.restore();
      const layers = result.layers;
      if (layers?.sigma && layers?.speed) {
        const nLayers = layers.n_sigma || layers.sigma.length;
        const minDim = Math.min(widthM, heightM);
        for (let layerIndex = 0; layerIndex < nLayers; layerIndex++) {
          const speed = layers.speed[layerIndex]?.[idx];
          const u = layers.u?.[layerIndex]?.[idx];
          const v = layers.v?.[layerIndex]?.[idx];
          if (
            speed === null ||
            speed === undefined ||
            u === null ||
            u === undefined ||
            v === null ||
            v === undefined
          ) {
            continue;
          }
          const mag = Math.hypot(u, v);
          if (mag < 1e-7) continue;
          const sigma = layers.sigma[layerIndex];
          const z = -sigma * depth;
          const lenM =
            minDim * 0.07 +
            minDim * 0.17 * Math.min(1, speed / SPEED_SCALE_MAX);
          const ux = u / mag;
          const uy = v / mag;
          const a = project(
            xCenter - (ux * lenM) / 2,
            yCenter - (uy * lenM) / 2,
            z,
          );
          const b = project(
            xCenter + (ux * lenM) / 2,
            yCenter + (uy * lenM) / 2,
            z,
          );
          ctx.strokeStyle = "rgba(2, 6, 23, 0.8)";
          ctx.lineWidth = 3;
          ctx.beginPath();
          ctx.moveTo(a[0], a[1]);
          ctx.lineTo(b[0], b[1]);
          ctx.stroke();
          ctx.strokeStyle = "#fde68a";
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.moveTo(a[0], a[1]);
          ctx.lineTo(b[0], b[1]);
          ctx.stroke();
          const angle = Math.atan2(b[1] - a[1], b[0] - a[0]);
          const head = 4.5;
          ctx.beginPath();
          ctx.moveTo(
            b[0] - head * Math.cos(angle - Math.PI / 6),
            b[1] - head * Math.sin(angle - Math.PI / 6),
          );
          ctx.lineTo(b[0], b[1]);
          ctx.lineTo(
            b[0] - head * Math.cos(angle + Math.PI / 6),
            b[1] - head * Math.sin(angle + Math.PI / 6),
          );
          ctx.stroke();
        }
      }
      const surfaceSpeed = result.layers?.speed?.[0]?.[idx];
      const bottomSpeed =
        result.layers?.speed?.[
          (result.layers?.n_sigma || result.layers?.speed?.length || 1) - 1
        ]?.[idx];
      const bedSrc = result.bed_source?.[idx];
      const bedConf = result.bed_confidence?.[idx];
      const bedNote = bedSrc
        ? ` · bed ${bedSrc}${bedConf !== null && bedConf !== undefined ? ` ${Math.round(bedConf * 100)}%` : ""}`
        : "";
      captionText =
        `Cell i ${dp.i} · j ${dp.j} · depth ${depth.toFixed(
          1,
        )} m · surface ${formatCmS(surfaceSpeed)} · bed ${formatCmS(
          bottomSpeed,
        )} · rock ${Math.round((rockFraction[idx] || 0) * 100)}%${bedNote}`;
    } else {
      const isRock = Boolean(rockBlocked[idx]);
      const bedSrc = result.bed_source?.[idx];
      const bedConf = result.bed_confidence?.[idx];
      const bedNote = bedSrc
        ? ` · bed ${bedSrc}${bedConf !== null && bedConf !== undefined ? ` ${Math.round(bedConf * 100)}%` : ""}`
        : "";
      captionText = `Cell i ${dp.i} · j ${dp.j} · ${
        isRock ? "rock obstacle" : "land / dry"
      } · rock ${Math.round((rockFraction[idx] || 0) * 100)}%${bedNote}`;
    }
    quad(
      dp.i * dx,
      dp.j * dy,
      (dp.i + 1) * dx,
      (dp.j + 1) * dy,
      0,
      null,
      "rgba(34, 211, 238, 0.65)",
      1.2,
    );
  }
  const caption = $("structure-caption");
  if (caption) caption.textContent = captionText;
}

function showDetail(result, key) {
  removeDetailLayers();
  const bounds = selectionGeoBounds(result);
  state.detailBounds = bounds;
  const detailSlice = {
    run_id: result.run_id,
    variable: "current_speed",
    label: result.label,
    unit: result.unit,
    value_range: result.value_range,
    nx: result.nx,
    ny: result.ny,
    x0: result.x0,
    y0: result.y0,
    dx: result.dx,
    dy: result.dy,
    values: result.values,
    mask: result.mask,
    vectors: result.vectors,
    _geoBounds: bounds,
  };
  const url = buildFieldCanvas(detailSlice).toDataURL("image/png");
  state.detailOverlay = L.imageOverlay(url, bounds, {
    pane: "detailFieldPane",
    opacity: 0.88,
    interactive: false,
    className: "field-overlay detail-overlay",
  }).addTo(state.map);
  if (result.rock_image) {
    state.detailRockOverlay = L.imageOverlay(result.rock_image, bounds, {
      pane: "detailRockPane",
      opacity: 0.9,
      interactive: false,
      className: "field-overlay detail-rock-overlay",
    }).addTo(state.map);
  }
  state.detailOutline = L.layerGroup([
    L.rectangle(bounds, {
      renderer: state.detailBorderRenderer,
      pane: "detailArrowPane",
      interactive: false,
      color: "#0f172a",
      weight: 7,
      opacity: 0.9,
      fill: false,
      className: "detail-border detail-border-casing",
    }),
    L.rectangle(bounds, {
      renderer: state.detailBorderRenderer,
      pane: "detailArrowPane",
      interactive: false,
      color: "#fbbf24",
      weight: 3.5,
      opacity: 1,
      fill: false,
      className: "detail-border detail-border-line",
    }),
  ]).addTo(state.map);
  state.detailArrowLayer?.setSlice(detailSlice);
  state.detail = result;
  state.detailKey = key;
  if (result.bed_depth_image) prepareDenseStructure(result);
  const stats = result.stats || {};
  const diag = result.diagnostics || {};
  const range = `${formatNumber(stats.speed_min_cm_s, 2)}–${formatNumber(
    stats.speed_max_cm_s,
    2,
  )} cm/s`;
  const rockSource = diag.rocks?.source ?? "";
  const rockNote = rockSource.startsWith("unavailable")
    ? " · rocks unavailable"
    : (stats.rock_cells ?? 0) > 0
      ? ` · rocks ${stats.rock_cells} (${stats.rock_blocked_cells ?? 0} blocked)`
      : " · rocks none detected";
  setDetailStatus(
    `10 m 3D detail${result.cached ? " (cached)" : ""} · ${stats.wet_cells}/${
      stats.grid_cells ?? result.nx * result.ny
    } wet · ${range} · mean ${formatNumber(
      stats.speed_mean_cm_s,
      2,
    )} cm/s · parent ${formatNumber(stats.parent_speed_cm_s, 2)} cm/s · ${
      stats.n_sigma ?? result.layers?.n_sigma ?? 8
    } layers · ${diag.n_steps} steps${rockNote}`,
  );
  refreshAreaPreview();
  updateDetailControls();
  const structurePanel = $("structure-panel");
  if (structurePanel) {
    structurePanel.hidden = false;
    structurePanel.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  requestAnimationFrame(() => drawDetailStructure());
}

async function runDetail() {
  if (!state.run || !state.source || !state.slice || !state.areaSelection) return;
  if (!isMaxZoom() || state.areaSelecting) return;
  const selection = state.areaSelection;
  const { gx0, gy0, gx1, gy1, nx, ny } = selection;
  if (nx * ny > MAX_DETAIL_CELLS) return;
  const timeIndex = state.timeIndex;
  const key = `${state.run.run_id}:${gx0}-${gx1}:${gy0}-${gy1}:${timeIndex}`;
  removeDetailLayers();
  state.detail = null;
  state.detailKey = null;
  const token = ++state.detailToken;
  state.detailRunning = true;
  updateDetailControls();
  setDetailStatus(
    `Running 10 m local simulation (${nx} × ${ny} cells, 30 min warm-up)…`,
  );
  try {
    const result = await state.source.runDetail({
      runId: state.run.run_id,
      gx0,
      gy0,
      gx1,
      gy1,
      timeIndex,
    });
    if (token !== state.detailToken) return;
    const current = state.areaSelection;
    if (
      !current ||
      current.gx0 !== gx0 ||
      current.gy0 !== gy0 ||
      current.gx1 !== gx1 ||
      current.gy1 !== gy1 ||
      state.timeIndex !== timeIndex ||
      !isMaxZoom()
    ) {
      state.detailRunning = false;
      updateDetailControls();
      return;
    }
    state.detailRunning = false;
    showDetail(result, key);
  } catch (error) {
    if (token !== state.detailToken) return;
    state.detailRunning = false;
    setDetailStatus(`Detail failed: ${error.message}`, true);
    updateDetailControls();
  }
}

function onAreaMouseDown(event) {
  if (!state.areaSelecting || !state.map) return;
  state.areaDragStart = L.CRS.EPSG3857.project(event.latlng);
  state.areaDragLastLatLng = event.latlng;
  showAreaPreview(L.latLngBounds(event.latlng, event.latlng));
}

function onAreaMouseMove(event) {
  if (!state.areaSelecting || !state.areaDragStart) return;
  state.areaDragLastLatLng = event.latlng;
  const start = L.CRS.EPSG3857.unproject(state.areaDragStart);
  showAreaPreview(L.latLngBounds(start, event.latlng));
}

function finishAreaSelection(latlng) {
  if (!state.areaSelecting || !state.areaDragStart || !state.map) return;
  const endPoint = L.CRS.EPSG3857.project(latlng);
  const selection = snapAreaFromProjected(state.areaDragStart, endPoint);
  state.areaDragStart = null;
  state.areaDragLastLatLng = null;
  state.lastAreaSelectionTime = performance.now();
  state.areaSelection = selection;
  state.areaSelecting = false;
  state.map.dragging.enable();
  state.map.getContainer().classList.remove("detail-selecting");
  const cells = selection.nx * selection.ny;
  if (cells > MAX_DETAIL_CELLS) {
    setDetailStatus(
      `Selected area is too large (${selection.nx} × ${selection.ny} = ${cells} cells; max ${MAX_DETAIL_CELLS}).`,
      true,
    );
  } else {
    setDetailStatus("Area selected — run the 10 m detail simulation.");
  }
  refreshAreaPreview();
  updateDetailControls();
}

function onAreaMouseUp(event) {
  finishAreaSelection(event.latlng);
}

function setAreaSelecting(active) {
  if (!state.map) return;
  if (active) {
    if (state.detailRunning) return;
    clearDetail();
    state.areaSelecting = true;
    state.areaDragStart = null;
    state.areaDragLastLatLng = null;
    state.map.dragging.disable();
    state.map.getContainer().classList.add("detail-selecting");
    setDetailStatus("Drag a box on the map to select a 10 m detail area.");
  } else {
    state.areaSelecting = false;
    state.areaDragStart = null;
    state.areaDragLastLatLng = null;
    state.map.dragging.enable();
    state.map.getContainer().classList.remove("detail-selecting");
    setDetailStatus("");
  }
  refreshAreaPreview();
  updateDetailControls();
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ARROW_MIN_LENGTH = 10; // px, keeps very weak currents readable
const ARROW_MAX_LENGTH = 36; // px at 0.50 m/s
const ARROW_MIN_SPEED = 0.002; // m/s, below this direction is noise

const ArrowLayer = window.L
  ? L.Layer.extend({
      options: { paneName: "arrowPane", minStride: 4 },
      initialize(options) {
        L.setOptions(this, options);
      },
      onAdd(map) {
        this._map = map;
        this._svg = document.createElementNS(SVG_NS, "svg");
        this._svg.setAttribute("class", "fishmap-arrows");
        this._svg.setAttribute("aria-hidden", "true");
        this._svg.style.position = "absolute";
        this._svg.style.overflow = "visible";
        this._svg.style.pointerEvents = "none";
        const pane =
          map.getPane(this.options.paneName) || map.getPane("overlayPane");
        pane.appendChild(this._svg);
        map.on("moveend resize viewreset", this.redraw, this);
        map.on("zoomstart", this.hide, this);
        map.on("zoomend", this.showAndRedraw, this);
        this.redraw();
      },
      onRemove(map) {
        map.off("moveend resize viewreset", this.redraw, this);
        map.off("zoomstart", this.hide, this);
        map.off("zoomend", this.showAndRedraw, this);
        if (this._svg?.parentNode) this._svg.parentNode.removeChild(this._svg);
        this._svg = null;
        this._map = null;
      },
      hide() {
        if (this._svg) this._svg.style.visibility = "hidden";
      },
      showAndRedraw() {
        if (this._svg) this._svg.style.visibility = "visible";
        this.redraw();
      },
      setSlice(slice) {
        this._slice = slice;
        this.redraw();
      },
      redraw() {
        const map = this._map;
        const svg = this._svg;
        if (!map || !svg) return;
        const size = map.getSize();
        L.DomUtil.setPosition(svg, map.containerPointToLayerPoint([0, 0]));
        svg.setAttribute("width", String(size.x));
        svg.setAttribute("height", String(size.y));
        svg.setAttribute("viewBox", `0 0 ${size.x} ${size.y}`);
        while (svg.firstChild) svg.removeChild(svg.firstChild);

        const slice = this._slice;
        if (!slice?.vectors || !state.showVectors) return;
        const { nx, ny, vectors } = slice;
        const bounds = slice._geoBounds || gridGeoBounds();
        const frame = gridProjectionFrame(slice, bounds);
        const cellPoint = (i, j) =>
          map.latLngToContainerPoint(cellLatLng(frame, i, j));
        const p0 = cellPoint(0, 0);
        const p1 = cellPoint(1, 0);
        const p2 = cellPoint(0, 1);
        const cellPx = Math.max(
          Math.hypot(p1.x - p0.x, p1.y - p0.y),
          Math.hypot(p2.x - p0.x, p2.y - p0.y),
        );
        // Keep arrows about 44 px apart on screen regardless of zoom.
        const stride = Math.max(
          this.options.minStride,
          Math.ceil(44 / Math.max(cellPx, 1)),
        );

        const paths = [];
        for (let j = Math.floor(stride / 2); j < ny; j += stride) {
          for (let i = Math.floor(stride / 2); i < nx; i += stride) {
            const index = j * nx + i;
            const u = vectors.u[index];
            const v = vectors.v[index];
            if (u === null || u === undefined || v === null || v === undefined) continue;
            const speed = Math.hypot(u, v);
            if (speed < ARROW_MIN_SPEED) continue;

            const p = cellPoint(i, j);
            const fraction = Math.min(1, speed / SPEED_SCALE_MAX);
            const length =
              ARROW_MIN_LENGTH + (ARROW_MAX_LENGTH - ARROW_MIN_LENGTH) * fraction;
            const ux = u / speed;
            const uy = -v / speed;
            const x0 = p.x - (ux * length) / 2;
            const y0 = p.y - (uy * length) / 2;
            const x1 = p.x + (ux * length) / 2;
            const y1 = p.y + (uy * length) / 2;
            const head = Math.max(4.5, Math.min(7, length * 0.32));
            const angle = Math.atan2(uy, ux);
            const h1x = x1 - head * Math.cos(angle - Math.PI / 6);
            const h1y = y1 - head * Math.sin(angle - Math.PI / 6);
            const h2x = x1 - head * Math.cos(angle + Math.PI / 6);
            const h2y = y1 - head * Math.sin(angle + Math.PI / 6);
            // Simple line arrow: shaft + two open arrowhead strokes.
            paths.push(
              `M${x0.toFixed(1)} ${y0.toFixed(1)}L${x1.toFixed(1)} ${y1.toFixed(1)}` +
                `M${h1x.toFixed(1)} ${h1y.toFixed(1)}L${x1.toFixed(1)} ${y1.toFixed(1)}` +
                `L${h2x.toFixed(1)} ${h2y.toFixed(1)}`,
            );
          }
        }
        if (!paths.length) return;
        const d = paths.join("");
        const addPath = (stroke, width, opacity, className) => {
          const path = document.createElementNS(SVG_NS, "path");
          path.setAttribute("d", d);
          path.setAttribute("fill", "none");
          path.setAttribute("stroke", stroke);
          path.setAttribute("stroke-width", String(width));
          path.setAttribute("stroke-linecap", "round");
          path.setAttribute("stroke-linejoin", "round");
          path.setAttribute("opacity", String(opacity));
          path.setAttribute("vector-effect", "non-scaling-stroke");
          path.setAttribute("class", className);
          return path;
        };
        svg.appendChild(addPath("rgba(2, 6, 23, 0.78)", 3.4, 0.85, "arrow-shadow"));
        svg.appendChild(addPath("#ffffff", 1.8, 0.96, "arrow-line"));
      },
    })
  : null;

function setupMap() {
  if (!window.L || !ArrowLayer) throw new Error("Map library failed to load");
  const map = L.map("map", {
    zoomControl: false,
    attributionControl: false,
    minZoom: 9,
    maxZoom: 18,
    preferCanvas: true,
  });
  for (const [name, zIndex] of [
    ["fieldPane", 420],
    ["arrowPane", 430],
    ["detailFieldPane", 440],
    ["detailRockPane", 445],
    ["detailArrowPane", 450],
  ]) {
    map.createPane(name);
    const pane = map.getPane(name);
    pane.style.zIndex = String(zIndex);
    pane.style.pointerEvents = "none";
  }

  const key = getLinzStandardKey();
  const aerial = L.tileLayer(
    `https://basemaps.linz.govt.nz/v1/tiles/aerial/WebMercatorQuad/{z}/{x}/{y}.webp?api=${encodeURIComponent(key)}`,
    { minZoom: 9, maxZoom: 22, maxNativeZoom: 22, tileSize: 256 },
  );
  aerial.on("tileerror", () => {
    if (!state.tileErrorShown) {
      state.tileErrorShown = true;
      setStatus("Some LINZ aerial tiles failed to load — check your connection.", true);
    }
  });
  aerial.addTo(map);
  state.map = map;

  const bounds = gridGeoBounds();
  const wide = window.matchMedia("(min-width: 901px)").matches;
  map.fitBounds(
    bounds,
    wide
      ? { paddingTopLeft: [336, 24], paddingBottomRight: [356, 24] }
      : { paddingTopLeft: [12, 130], paddingBottomRight: [12, 96] },
  );
  syncZoomControl();

  state.arrowLayer = new ArrowLayer().addTo(map);
  state.detailArrowLayer = new ArrowLayer({
    paneName: "detailArrowPane",
    minStride: 1,
  }).addTo(map);
  // The map uses preferCanvas; use an explicit SVG renderer in the same top
  // pane so the detail border stays above the image overlay.
  state.detailBorderRenderer = L.svg({ pane: "detailArrowPane" }).addTo(map);
  state.selectedMarker = L.marker(bounds.getCenter(), {
    interactive: false,
    keyboard: false,
    icon: L.divIcon({ className: "selected-cell-marker", iconSize: [18, 18] }),
  }).addTo(map);
  map.on("click", onMapClick);
  map.on("zoomend", () => {
    syncZoomControl();
    updateDetailControls();
  });
  map.on("mousedown", onAreaMouseDown);
  map.on("mousemove", onAreaMouseMove);
  map.on("mouseup", onAreaMouseUp);
}

function setStatus(text, isError = false) {
  const status = $("map-status");
  status.textContent = text;
  status.classList.toggle("error", isError);
}

function sigmaDescriptor(index, count) {
  return index === 0 ? "near surface" : index === count - 1 ? "near bed" : "mid-water";
}

function sigmaLabel(sigma, index, count) {
  const descriptor = sigmaDescriptor(index, count);
  return `${index + 1}/${count} · σ ${sigma.toFixed(2)} · ${descriptor}`;
}

function speciesEmoji(species) {
  return SPECIES_EMOJI[species?.id] ?? "🐟";
}

function speciesShortLabel(species) {
  return String(species?.label ?? "").replace(/\s*\(demo\)\s*$/i, "");
}

function buildChoiceBar(container, options, onSelect) {
  container.innerHTML = "";
  for (const option of options) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "choice-option";
    button.dataset.value = option.value;
    button.title = option.title;
    button.setAttribute("aria-pressed", "false");
    const emoji = document.createElement("span");
    emoji.setAttribute("aria-hidden", "true");
    emoji.textContent = option.emoji;
    const label = document.createElement("span");
    label.textContent = option.label;
    button.append(emoji, label);
    button.addEventListener("click", () => onSelect(option.value));
    container.append(button);
  }
}

function markChoiceBar(containerId, value) {
  document.querySelectorAll(`#${containerId} .choice-option`).forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.value === value));
  });
}

function closeDepthControl() {
  const control = $("depth-control");
  const button = $("depth-toggle");
  if (!control || !button) return;
  control.hidden = true;
  button.setAttribute("aria-expanded", "false");
  button.title = "Show depth slider";
  button.setAttribute("aria-label", "Show depth slider");
}

function setDepthControlOpen(open) {
  const control = $("depth-control");
  const button = $("depth-toggle");
  if (!control || !button) return;
  if (open) closeChoiceBars();
  control.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
  const label = open ? "Hide depth slider" : "Show depth slider";
  button.title = label;
  button.setAttribute("aria-label", label);
}

function setChoiceBarOpen(kind, open) {
  const bar = $(`${kind}-bar`);
  const toggle = $(`${kind}-toggle`);
  if (!bar || !toggle) return;
  bar.hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  if (open) {
    closeDepthControl();
    const other = kind === "species" ? "variable" : "species";
    const otherBar = $(`${other}-bar`);
    const otherToggle = $(`${other}-toggle`);
    if (otherBar) otherBar.hidden = true;
    if (otherToggle) otherToggle.setAttribute("aria-expanded", "false");
  }
}

function closeChoiceBars() {
  setChoiceBarOpen("species", false);
  setChoiceBarOpen("variable", false);
}

function updateSpeciesControl() {
  const value = $("species-select").value;
  const species = state.run.species.find((item) => item.id === value);
  $("species-icon").textContent = speciesEmoji(species);
  const label = species ? `Fish species: ${species.label}` : "Choose fish species";
  $("species-toggle").title = label;
  $("species-toggle").setAttribute("aria-label", label);
  markChoiceBar("species-bar", value);
}

function updateVariableControl() {
  const value = $("variable-select").value;
  const meta = variableMeta(value);
  $("variable-icon").textContent = VARIABLE_EMOJI[value] ?? "📊";
  const label = meta ? `Map variable: ${meta.label}` : "Choose map variable";
  $("variable-toggle").title = label;
  $("variable-toggle").setAttribute("aria-label", label);
  markChoiceBar("variable-bar", value);
}

function updateDepthControl() {
  const slider = $("sigma-select");
  const sigmas = state.run?.site?.sigma_centers ?? [];
  const index = Number(slider.value) || 0;
  const count = sigmas.length || 1;
  const sigma = sigmas[index] ?? 0;
  const label = sigmaLabel(sigma, index, count);
  slider.setAttribute("aria-valuetext", label);
  slider.title = label;
  const readout = $("depth-readout");
  readout.textContent = `${index + 1}/${count} · σ ${sigma.toFixed(2)}`;
  readout.title = label;
}

function selectChoice(kind, value) {
  const input = $(kind === "species" ? "species-select" : "variable-select");
  if (input.value === value) {
    closeChoiceBars();
    return;
  }
  input.value = value;
  if (kind === "species") updateSpeciesControl();
  else updateVariableControl();
  closeChoiceBars();
  loadSlice();
}

function shortTime(iso) {
  const match = String(iso).match(/T(\d{2}:\d{2})/);
  return match ? match[1] : String(iso);
}

function dateKey(iso) {
  return String(iso).slice(0, 10);
}

function dayLabel(key) {
  const date = new Date(`${key}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return key.slice(5);
  const weekdays = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  return `${weekdays[date.getUTCDay()]} ${date.getUTCDate()}`;
}

function buildTimeSlider() {
  const times = state.run.times;
  const slider = $("time-slider");
  const timeMs = times.map((iso) => Date.parse(String(iso)));
  const startMs = timeMs[0];
  const totalMinutes = Math.max(1, Math.round((timeMs[timeMs.length - 1] - startMs) / 60000));
  state.timeMinutes = timeMs.map((ms) => Math.round((ms - startMs) / 60000));
  state.timeSpanMinutes = totalMinutes;

  slider.min = "0";
  slider.max = String(totalMinutes);
  slider.step = "15";
  // Prefer the 09:00 flood frame on the first day; otherwise start at this first frame.
  const preferred = times.findIndex((iso) => /T09:00/.test(String(iso)));
  const defaultIndex = preferred >= 0 ? preferred : 0;
  state.timeIndex = defaultIndex;

  const timesCount = times.length;
  const many = timesCount > 12;
  const ticks = $("time-ticks");
  ticks.innerHTML = "";
  ticks.classList.toggle("many", many);
  let previousDay = "";
  times.forEach((iso, index) => {
    const tick = document.createElement("button");
    tick.type = "button";
    tick.className = "time-tick";
    tick.dataset.index = String(index);
    tick.tabIndex = -1;
    tick.style.left = `${(state.timeMinutes[index] / totalMinutes) * 100}%`;
    const key = dateKey(iso);
    if (key !== previousDay) {
      tick.classList.add("day-start");
      previousDay = key;
    }
    if (!many) tick.textContent = shortTime(iso);
    tick.title = formatTime(iso);
    tick.addEventListener("click", () => setTimeIndex(index));
    ticks.append(tick);
  });

  const daysElement = $("time-days");
  daysElement.innerHTML = "";
  daysElement.hidden = !many;
  if (many) {
    const groups = [];
    times.forEach((iso, index) => {
      const key = dateKey(iso);
      let group = groups[groups.length - 1];
      if (!group || group.key !== key) {
        group = { key, start: index, end: index };
        groups.push(group);
      }
      group.end = index;
    });
    groups.forEach((group, index) => {
      const startMin = state.timeMinutes[group.start];
      const endMin =
        index + 1 < groups.length
          ? state.timeMinutes[groups[index + 1].start]
          : totalMinutes;
      if (endMin <= startMin) return; // trailing midnight endpoint has no day width
      const button = document.createElement("button");
      button.type = "button";
      button.className = "time-day";
      button.dataset.day = group.key;
      button.style.left = `${(startMin / totalMinutes) * 100}%`;
      button.style.width = `${((endMin - startMin) / totalMinutes) * 100}%`;
      button.textContent = dayLabel(group.key);
      button.title = `Jump to ${dayLabel(group.key)}`;
      button.addEventListener("click", () => setTimeIndex(group.start));
      daysElement.append(button);
    });
  }
  $("time-play").disabled = timesCount < 2;
  setTimeIndex(defaultIndex, false);
}

function nearestTimeIndex(minutes) {
  let nearest = 0;
  let best = Infinity;
  for (let index = 0; index < state.timeMinutes.length; index += 1) {
    const distance = Math.abs(state.timeMinutes[index] - minutes);
    if (distance < best) {
      best = distance;
      nearest = index;
    }
  }
  return nearest;
}

function drawTideWave() {
  const canvas = $("tide-wave");
  const slider = $("time-slider");
  const heights = state.run?.tide_heights_m;
  const minutes = state.timeMinutes;
  if (
    !canvas ||
    !slider ||
    !Array.isArray(heights) ||
    heights.length < 2 ||
    heights.length !== minutes.length
  ) {
    return;
  }
  const wrap = canvas.parentElement;
  const width = wrap?.clientWidth ?? 0;
  const height = wrap?.clientHeight ?? 0;
  if (!width || !height) return;

  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const finite = heights.filter((value) => Number.isFinite(value));
  if (finite.length < 2) return;
  const low = Math.min(...finite);
  const high = Math.max(...finite);
  const span = high - low || 1;
  const total = Math.max(1, state.timeSpanMinutes);
  const padY = 8;
  const yFor = (value) =>
    padY + (1 - (value - low) / span) * (height - padY * 2);
  const points = heights.map((value, index) => ({
    x: (minutes[index] / total) * width,
    y: yFor(value),
  }));

  const traceWave = () => {
    ctx.beginPath();
    ctx.moveTo(points[0].x, points[0].y);
    for (let index = 1; index < points.length - 1; index += 1) {
      const midX = (points[index].x + points[index + 1].x) / 2;
      const midY = (points[index].y + points[index + 1].y) / 2;
      ctx.quadraticCurveTo(points[index].x, points[index].y, midX, midY);
    }
    const last = points[points.length - 1];
    ctx.lineTo(last.x, last.y);
  };

  traceWave();
  ctx.lineTo(width, height);
  ctx.lineTo(0, height);
  ctx.closePath();
  const fill = ctx.createLinearGradient(0, 0, 0, height);
  fill.addColorStop(0, "rgba(56, 189, 248, 0.24)");
  fill.addColorStop(1, "rgba(37, 99, 235, 0.1)");
  ctx.fillStyle = fill;
  ctx.fill();

  traceWave();
  ctx.lineJoin = "round";
  ctx.lineWidth = 2;
  ctx.strokeStyle = "rgba(37, 99, 235, 0.68)";
  ctx.stroke();

  const currentMinutes = Math.max(0, Math.min(total, Number(slider.value) || 0));
  const currentX = (currentMinutes / total) * width;
  let markerIndex = 0;
  while (
    markerIndex < points.length - 2 &&
    points[markerIndex + 1].x < currentX
  ) {
    markerIndex += 1;
  }
  const p0 = points[markerIndex];
  const p1 = points[Math.min(points.length - 1, markerIndex + 1)];
  const dx = p1.x - p0.x || 1;
  const fraction = Math.max(0, Math.min(1, (currentX - p0.x) / dx));
  const currentY = p0.y + (p1.y - p0.y) * fraction;
  ctx.beginPath();
  ctx.arc(currentX, currentY, 4, 0, Math.PI * 2);
  ctx.fillStyle = "#1d4ed8";
  ctx.fill();
  ctx.lineWidth = 2;
  ctx.strokeStyle = "#ffffff";
  ctx.stroke();
}

function updateTimeUI() {
  const slider = $("time-slider");
  const times = state.run?.times ?? [];
  if (!times.length) return;
  const index = state.timeIndex;
  const iso = times[index];
  const key = dateKey(iso);
  $("time-readout").textContent = shortTime(iso);
  const tideHeight = state.run?.tide_heights_m?.[index];
  const tideText = Number.isFinite(tideHeight)
    ? `, tide height ${tideHeight.toFixed(2)} metres`
    : "";
  slider.setAttribute("aria-valuetext", `${formatTime(iso)}${tideText}`);
  if (Number.isFinite(tideHeight)) {
    slider.title = `Tide height ${tideHeight.toFixed(2)} m`;
  }
  const rawProgress =
    state.timeSpanMinutes > 0 ? (Number(slider.value) / state.timeSpanMinutes) * 100 : 0;
  const progress = Math.max(0, Math.min(100, rawProgress));
  slider.style.setProperty("--progress", `${progress.toFixed(2)}%`);
  document.querySelectorAll(".time-tick").forEach((tick) => {
    tick.classList.toggle("active", Number(tick.dataset.index) === index);
  });
  document.querySelectorAll(".time-day").forEach((day) => {
    day.classList.toggle("active", day.dataset.day === key);
  });
  drawTideWave();
}

function setTimeIndex(index, load = true) {
  const slider = $("time-slider");
  const count = state.run.times.length;
  const clamped = Math.max(0, Math.min(count - 1, index));
  const changed = clamped !== state.timeIndex;
  state.timeIndex = clamped;
  slider.value = String(state.timeMinutes[clamped]);
  updateTimeUI();
  if (load) {
    if (changed) clearDetail();
    loadSlice();
  }
}

function stopTimePlayback() {
  if (state.playTimer) {
    clearInterval(state.playTimer);
    state.playTimer = null;
  }
  const button = $("time-play");
  button.classList.remove("playing");
  button.textContent = "▶";
  button.setAttribute("aria-label", "Play time steps");
  button.title = "Play through forecast times";
}

function toggleTimePlayback() {
  if (state.playTimer) {
    stopTimePlayback();
    return;
  }
  const count = state.run.times.length;
  if (count < 2) return;
  const button = $("time-play");
  button.classList.add("playing");
  button.textContent = "⏸";
  button.setAttribute("aria-label", "Pause time steps");
  button.title = "Pause";
  const interval = count > 60 ? 500 : count > 12 ? 800 : 1500;
  state.playTimer = setInterval(() => {
    setTimeIndex((state.timeIndex + 1) % count);
  }, interval);
}

function populateControls() {
  const run = state.run;
  $("species-select").value = run.species[0]?.id ?? "";
  buildChoiceBar(
    $("species-bar"),
    run.species.map((species) => ({
      value: species.id,
      label: speciesShortLabel(species),
      title: `Fish species: ${species.label}`,
      emoji: speciesEmoji(species),
    })),
    (value) => selectChoice("species", value),
  );
  updateSpeciesControl();

  const variables = UI_VARIABLES.map((id) => variableMeta(id)).filter(Boolean);
  $("variable-select").value = variables[0]?.id ?? "";
  buildChoiceBar(
    $("variable-bar"),
    variables.map((meta) => ({
      value: meta.id,
      label: VARIABLE_SHORT_LABEL[meta.id] ?? meta.label,
      title: `Map variable: ${meta.label}`,
      emoji: VARIABLE_EMOJI[meta.id] ?? "📊",
    })),
    (value) => selectChoice("variable", value),
  );
  updateVariableControl();

  const sigmaCount = run.site.sigma_centers.length;
  const slider = $("sigma-select");
  slider.min = "0";
  slider.max = String(Math.max(0, sigmaCount - 1));
  slider.step = "1";
  slider.value = "0";
  updateDepthControl();

  buildTimeSlider();

  $("run-meta").textContent = `${run.scenario.mode.toUpperCase()} · ${run.scenario.source}`;
  $("run-meta").title = `Run time: ${formatTime(run.scenario.run_time)}`;
  $("footer-source").textContent = run.disclaimer;
}

function observeResize() {
  const observer = new ResizeObserver(() => {
    drawProfile();
    drawDetailProfile();
    drawDetailStructure();
    drawTideWave();
  });
  observer.observe($("profile-canvas"));
  observer.observe($("detail-profile-canvas"));
  observer.observe($("structure-canvas"));
  observer.observe($("structure-gl-canvas"));
  const tideWave = $("tide-wave");
  if (tideWave?.parentElement) observer.observe(tideWave.parentElement);
}

function syncZoomControl() {
  const slider = $("zoom-slider");
  const map = state.map;
  if (!slider || !map) return;
  slider.min = String(map.getMinZoom());
  slider.max = String(map.getMaxZoom());
  const zoom = map.getZoom();
  slider.value = String(zoom);
  slider.title = `Map zoom ${zoom}`;
  slider.setAttribute("aria-valuetext", `Zoom ${zoom}`);
}

function bindEvents() {
  $("depth-toggle").addEventListener("click", () => {
    setDepthControlOpen($("depth-control").hidden);
  });
  $("zoom-slider").addEventListener("input", () => {
    const zoom = Number($("zoom-slider").value);
    if (!state.map || state.map.getZoom() === zoom) return;
    state.map.setZoom(zoom);
  });
  $("species-toggle").addEventListener("click", () => {
    setChoiceBarOpen("species", $("species-bar").hidden);
  });
  $("variable-toggle").addEventListener("click", () => {
    setChoiceBarOpen("variable", $("variable-bar").hidden);
  });
  $("sigma-select").addEventListener("input", updateDepthControl);
  $("sigma-select").addEventListener("change", () => loadSlice());
  $("sigma-select").addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const slider = event.currentTarget;
    const delta = event.key === "ArrowUp" ? -1 : 1;
    const next = Math.max(
      Number(slider.min),
      Math.min(Number(slider.max), Number(slider.value) + delta),
    );
    if (next === Number(slider.value)) return;
    slider.value = String(next);
    updateDepthControl();
    loadSlice();
  });
  document.addEventListener("pointerdown", (event) => {
    if (!event.target.closest?.(".map-tools")) {
      closeChoiceBars();
      closeDepthControl();
    }
  });
  $("time-slider").addEventListener("input", () => {
    const raw = Number($("time-slider").value);
    const nearest = nearestTimeIndex(raw);
    const changed = nearest !== state.timeIndex;
    state.timeIndex = nearest;
    updateTimeUI();
    if (changed) {
      clearDetail();
      loadSlice();
    }
  });
  $("time-slider").addEventListener("change", () => {
    setTimeIndex(state.timeIndex, false);
  });
  $("time-play").addEventListener("click", toggleTimePlayback);
  $("vectors-toggle").addEventListener("click", () => {
    closeChoiceBars();
    closeDepthControl();
    state.showVectors = !state.showVectors;
    const button = $("vectors-toggle");
    button.setAttribute("aria-pressed", String(state.showVectors));
    button.title = state.showVectors ? "Hide current arrows" : "Show current arrows";
    state.arrowLayer?.redraw();
    state.detailArrowLayer?.redraw();
  });
  $("detail-select").addEventListener("click", () =>
    setAreaSelecting(!state.areaSelecting),
  );
  $("detail-run").addEventListener("click", runDetail);
  $("detail-clear").addEventListener("click", () => clearDetail());
  $("illustration-generate").addEventListener("click", () =>
    generateIllustration(state.illustrationShown),
  );
  $("structure-expand").addEventListener("click", openStructureModal);
  $("illustration-expand").addEventListener("click", openIllustrationModal);
  $("illustration-image").addEventListener("click", openIllustrationModal);
  $("point-open").addEventListener("click", () => openPointPanel(false));
  $("detail-open").addEventListener("click", openDetailPanel);
  $("point-panel-close").addEventListener("click", closePointPanel);
  $("info-open").addEventListener("click", openInfoModal);
  $("info-modal-close").addEventListener("click", closeInfoModal);
  $("info-modal").addEventListener("click", (event) => {
    if (
      event.target === $("info-modal") ||
      event.target.classList?.contains("media-modal-backdrop") ||
      event.target.hasAttribute?.("data-close-info")
    ) {
      closeInfoModal();
    }
  });
  $("media-modal-close").addEventListener("click", closeMediaModal);
  $("media-modal").addEventListener("click", (event) => {
    if (
      event.target === $("media-modal") ||
      event.target.classList?.contains("media-modal-backdrop")
    ) {
      closeMediaModal();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("info-modal").hidden) closeInfoModal();
    else if (state.mediaModal) closeMediaModal();
    else if (
      !$("species-bar").hidden ||
      !$("variable-bar").hidden ||
      !$("depth-control").hidden
    ) {
      closeChoiceBars();
      closeDepthControl();
    } else if (!$("point-panel").hidden) closePointPanel();
  });
  window.addEventListener("resize", () => {
    if (state.mediaModal === "structure") drawModalStructureIfOpen();
  });
  window.addEventListener("mouseup", () => {
    if (state.areaSelecting && state.areaDragStart && state.areaDragLastLatLng) {
      finishAreaSelection(state.areaDragLastLatLng);
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopTimePlayback();
  });
}

function openPointPanel(detailMode = false) {
  const panel = $("point-panel");
  const button = $("point-open");
  if (!panel) return;
  closeChoiceBars();
  closeDepthControl();
  panel.classList.toggle("detail-mode", detailMode);
  $("point-heading").textContent = detailMode
    ? "10 m detail simulation"
    : "Point inspection";
  if (panel.hidden) {
    panel.hidden = false;
    button.hidden = true;
    button.setAttribute("aria-expanded", "true");
  }
  // The profile canvases have zero size while hidden; draw after layout.
  requestAnimationFrame(() => {
    drawProfile();
    drawDetailProfile();
    state.arrowLayer?.redraw();
    state.detailArrowLayer?.redraw();
  });
}

function openDetailPanel() {
  const section = $("detail-section");
  if (!section || section.hidden) return;
  const panel = $("point-panel");
  if (!panel || (!panel.hidden && panel.classList.contains("detail-mode"))) {
    closePointPanel();
    return;
  }
  openPointPanel(true);
  requestAnimationFrame(() => $("detail-select")?.focus({ preventScroll: true }));
}

function closePointPanel() {
  const panel = $("point-panel");
  const button = $("point-open");
  if (!panel || panel.hidden) return;
  panel.hidden = true;
  panel.classList.remove("detail-mode");
  $("point-heading").textContent = "Point inspection";
  button.hidden = false;
  button.setAttribute("aria-expanded", "false");
  button.focus();
}

function setPanelExpanded(button, expanded) {
  const body = document.getElementById(button.dataset.target);
  if (!body) return;
  body.hidden = !expanded;
  button.setAttribute("aria-expanded", String(expanded));
  button.setAttribute("aria-label", expanded ? "Collapse panel" : "Expand panel");
  button.textContent = expanded ? "−" : "+";
}

function initPanels() {
  const narrow = window.matchMedia("(max-width: 900px)").matches;
  document.querySelectorAll(".panel-toggle").forEach((button) => {
    setPanelExpanded(button, !narrow);
    button.addEventListener("click", () => {
      const body = document.getElementById(button.dataset.target);
      if (!body) return;
      const expanded = body.hidden;
      if (expanded && narrow) {
        // Mobile: keep only one expanded sheet at a time so the map stays usable.
        document.querySelectorAll(".panel-toggle").forEach((other) => {
          if (other === button) return;
          const otherBody = document.getElementById(other.dataset.target);
          if (otherBody && !otherBody.hidden) {
            setPanelExpanded(other, false);
          }
        });
      }
      setPanelExpanded(button, expanded);
      if (expanded) {
        // The profile canvas has zero size while hidden; draw after layout.
        requestAnimationFrame(() => {
          drawProfile();
          drawDetailProfile();
          drawDetailStructure();
          state.arrowLayer?.redraw();
          state.detailArrowLayer?.redraw();
        });
      }
    });
  });
}

async function init() {
  try {
    state.source = createDataSource();
    const runs = await state.source.listRuns();
    if (!Array.isArray(runs) || runs.length === 0) {
      throw new Error("No runs available");
    }
    state.run = runs[0];
    populateControls();
    setupMap();
    state.hiresMask = await loadHiresMask(state.source, state.run.run_id);
    state.maskAlphaCanvas = state.hiresMask
      ? maskImageToAlphaCanvas(state.hiresMask)
      : null;
    bindEvents();
    initPanels();
    observeResize();
    await loadSlice();
    updateDetailControls();
  } catch (error) {
    setStatus(`Error: ${error.message}`, true);
  }
}

async function loadSlice() {
  if (!state.run || !state.source) return;
  const token = ++state.sliceToken;
  state.pointToken += 1; // Ignore point responses from before this control change.
  setStatus("Loading…");
  try {
    const slice = await state.source.getSlice({
      runId: state.run.run_id,
      variable: $("variable-select").value,
      species: $("species-select").value,
      timeIndex: state.timeIndex,
      sigmaIndex: Number($("sigma-select").value),
    });
    if (token !== state.sliceToken) return;

    state.slice = slice;
    updateLegend(slice);
    if (!state.selected) {
      state.selected = { i: Math.floor(slice.nx / 2), j: Math.floor(slice.ny / 2) };
    }
    state.selected.i = Math.min(slice.nx - 1, Math.max(0, state.selected.i));
    state.selected.j = Math.min(slice.ny - 1, Math.max(0, state.selected.j));
    if (state.detail && state.detail.time_index !== state.timeIndex) {
      clearDetail();
    } else {
      updateDetailControls();
    }

    setStatus(
      `${slice.label} · ${slice.nx} × ${slice.ny} cells · click a cell`,
    );
    updateFieldOverlay(slice);
    state.arrowLayer?.setSlice(slice);
    updateSelectedMarker();
    await loadPoint();
  } catch (error) {
    if (token !== state.sliceToken) return;
    setStatus(`Error: ${error.message}`, true);
  }
}

function updateLegend(slice) {
  const speciesSuffix = slice.species ? ` — ${slice.species.label}` : "";
  $("legend-label").textContent = `${slice.label}${speciesSuffix}`;
  const isSpeed = slice.variable === "current_speed";
  $("legend-unit").textContent = isSpeed
    ? "(cm/s · √ scale)"
    : `(${slice.unit})`;
  $("legend-min").textContent = isSpeed ? "0" : formatAxisValue(slice.value_range[0]);
  $("legend-max").textContent = isSpeed
    ? String(Math.round(SPEED_SCALE_MAX * SPEED_TO_CM_S))
    : formatAxisValue(slice.value_range[1]);
  $("legend-bar").style.background = legendGradient(slice.variable);
  $("legend-bar").title = isSpeed
    ? "Square-root colour scale: 0–50 cm/s (low basin speeds expanded, high choke speeds compressed)"
    : "";
}

function onMapClick(event) {
  const slice = state.slice;
  if (!slice || !state.map) return;
  if (state.areaSelecting) return;
  if (performance.now() - state.lastAreaSelectionTime < 300) return;

  if (
    state.detail &&
    state.detailBounds &&
    state.detailBounds.contains(event.latlng)
  ) {
    const { i, j } = cellIndexAtLatLng(
      event.latlng,
      state.detailBounds,
      state.detail.nx,
      state.detail.ny,
    );
    if (i >= 0 && i < state.detail.nx && j >= 0 && j < state.detail.ny) {
      renderDetailPoint(i, j);
      return;
    }
  }
  if (state.detailPoint) clearDetailPoint();

  const bounds = gridGeoBounds();
  if (!bounds.contains(event.latlng)) return;

  const { i, j } = cellIndexAtLatLng(event.latlng, bounds, slice.nx, slice.ny);
  if (i < 0 || i >= slice.nx || j < 0 || j >= slice.ny) return;

  const changed =
    !state.selected || state.selected.i !== i || state.selected.j !== j;
  state.selected = { i, j };
  updateSelectedMarker();
  if (changed) {
    state.areaSelection = defaultAreaSelectionForCell(i, j);
    clearDetail();
  } else {
    updateDetailControls();
  }
  loadPoint();
}

async function loadPoint() {
  const slice = state.slice;
  const selected = state.selected;
  if (!state.run || !state.source || !slice || !selected) return;

  const x = slice.x0 + (selected.i + 0.5) * slice.dx;
  const y = slice.y0 + (selected.j + 0.5) * slice.dy;
  const token = ++state.pointToken;
  try {
    const point = await state.source.getPoint({
      runId: state.run.run_id,
      x,
      y,
      species: $("species-select").value,
      timeIndex: state.timeIndex,
    });
    if (token !== state.pointToken) return;
    state.point = point;
    renderPoint();
  } catch (error) {
    if (token !== state.pointToken) return;
    state.point = null;
    $("point-content").hidden = true;
    $("point-empty").hidden = false;
    $("point-empty").textContent = `Could not load point: ${error.message}`;
  }
}

function renderPoint() {
  const point = state.point;
  if (!point) return;

  $("point-empty").hidden = true;
  $("point-content").hidden = false;
  $("point-cell").textContent = `i ${point.i} · j ${point.j}`;
  $("point-xy").textContent =
    `${Math.round(point.x).toLocaleString("en-NZ")}, ${Math.round(point.y).toLocaleString("en-NZ")}`;

  const validRow = $("point-valid");
  validRow.textContent = point.valid
    ? "Data present"
    : "No data — outside demo coverage";
  validRow.className = `valid-row ${point.valid ? "ok" : "missing"}`;

  const sigmaIndex = Number($("sigma-select").value);
  const profiles = point.profiles;
  const speed = profiles.current_speed?.[sigmaIndex];
  const waterDepth = profiles.depth?.[sigmaIndex];
  const u = profiles.u?.[sigmaIndex];
  const v = profiles.v?.[sigmaIndex];
  const presence = profiles.presence?.[sigmaIndex];
  const confidence = profiles.confidence?.[sigmaIndex];
  const hasPresence = presence !== null && presence !== undefined;

  const stats = [
    {
      label: "Current speed",
      value: formatCmS(speed),
    },
    {
      label: "Water depth",
      value:
        waterDepth === null || waterDepth === undefined
          ? "—"
          : `${waterDepth.toFixed(2)} m`,
    },
    {
      label: "Presence likelihood",
      value: hasPresence ? presence.toFixed(2) : "—",
    },
    {
      label: "Confidence",
      value: hasPresence ? formatNumber(confidence, 2) : "—",
    },
    {
      label: "Eastward current",
      value: formatCmS(u),
    },
    {
      label: "Northward current",
      value: formatCmS(v),
    },
  ];

  const statsElement = $("point-stats");
  statsElement.innerHTML = "";
  for (const item of stats) {
    const wrapper = document.createElement("div");
    wrapper.className = "stat";
    const label = document.createElement("div");
    label.className = "label";
    label.textContent = item.label;
    const value = document.createElement("div");
    value.className = "value";
    value.textContent = item.value;
    wrapper.append(label, value);
    statsElement.append(wrapper);
  }

  const variable = $("variable-select").value;
  const meta = variableMeta(variable);
  const selectedSigma = Number(point.sigma_centers[sigmaIndex]).toFixed(2);
  const speciesSuffix = variable === "presence" ? ` · ${point.species.label}` : "";
  $("profile-caption").textContent =
    `${meta?.label ?? variable}${speciesSuffix} · σ ${selectedSigma} selected`;

  drawProfile();
}

function drawProfile() {
  const canvas = $("profile-canvas");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;

  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const point = state.point;
  const variable = $("variable-select").value;
  const meta = variableMeta(variable);
  if (!point || !meta) return;

  const isSpeed = variable === "current_speed";
  const rawValues = point.profiles[variable] || [];
  const values = isSpeed
    ? rawValues.map((value) =>
        value === null || value === undefined ? null : value * SPEED_TO_CM_S,
      )
    : rawValues;
  const sigmas = point.sigma_centers;
  const [low, high] = isSpeed ? [0, SPEED_SCALE_MAX * SPEED_TO_CM_S] : meta.value_range;
  const span = high - low || 1;
  const margin = { top: 18, right: 16, bottom: 30, left: 46 };
  const plotW = width - margin.left - margin.right;
  const plotH = height - margin.top - margin.bottom;
  const accent = variable === "presence" ? "#1d4ed8" : "#0f766e";
  const ink = "#475569";
  const grid = "#e2e8f0";

  ctx.font = '12px ui-sans-serif, system-ui, sans-serif';
  ctx.lineWidth = 1;
  ctx.strokeStyle = grid;
  ctx.fillStyle = ink;

  for (let k = 0; k <= 2; k++) {
    const fraction = k / 2;
    const x = margin.left + fraction * plotW;
    const value = low + fraction * span;
    ctx.beginPath();
    ctx.moveTo(x, margin.top);
    ctx.lineTo(x, margin.top + plotH);
    ctx.stroke();
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(isSpeed ? value.toFixed(0) : formatAxisValue(value), x, margin.top + plotH + 8);
  }

  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  sigmas.forEach((sigma, index) => {
    const y = margin.top + sigma * plotH;
    ctx.strokeStyle = grid;
    ctx.beginPath();
    ctx.moveTo(margin.left, y);
    ctx.lineTo(margin.left + plotW, y);
    ctx.stroke();
    if (index === 0 || index === sigmas.length - 1 || index === Math.floor(sigmas.length / 2)) {
      ctx.fillStyle = ink;
      ctx.fillText(`σ ${sigma.toFixed(2)}`, margin.left - 8, y);
    }
  });

  ctx.fillStyle = ink;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.fillText(
    isSpeed ? "cm/s" : meta.unit === "probability" ? "likelihood" : meta.unit,
    margin.left + plotW / 2,
    height - 14,
  );
  ctx.save();
  ctx.translate(11, margin.top + plotH / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText("depth (σ)", 0, 0);
  ctx.restore();

  const selectedIndex = Number($("sigma-select").value);
  if (sigmas[selectedIndex] !== undefined) {
    const y = margin.top + sigmas[selectedIndex] * plotH;
    ctx.strokeStyle = "rgba(15, 118, 110, 0.45)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(margin.left, y);
    ctx.lineTo(margin.left + plotW, y);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  const hasData = values.some((value) => value !== null && value !== undefined);
  if (!hasData) {
    ctx.fillStyle = ink;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("No data at this cell", margin.left + plotW / 2, margin.top + plotH / 2);
    return;
  }

  const xFor = (value) => margin.left + ((value - low) / span) * plotW;
  const yFor = (sigma) => margin.top + sigma * plotH;

  ctx.strokeStyle = accent;
  ctx.fillStyle = accent;
  ctx.lineWidth = 2.2;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  let drawing = false;
  ctx.beginPath();
  values.forEach((value, index) => {
    if (value === null || value === undefined) {
      drawing = false;
      return;
    }
    const x = xFor(value);
    const y = yFor(sigmas[index]);
    if (!drawing) {
      ctx.moveTo(x, y);
      drawing = true;
    } else {
      ctx.lineTo(x, y);
    }
  });
  ctx.stroke();

  values.forEach((value, index) => {
    if (value === null || value === undefined) return;
    const x = xFor(value);
    const y = yFor(sigmas[index]);
    ctx.beginPath();
    ctx.arc(x, y, index === selectedIndex ? 4.2 : 3, 0, Math.PI * 2);
    ctx.fillStyle = index === selectedIndex ? accent : "#ffffff";
    ctx.fill();
    ctx.lineWidth = 1.8;
    ctx.strokeStyle = accent;
    ctx.stroke();
  });
}

init();
