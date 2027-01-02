const state = {
  source: null,
  runs: [],
  run: null,
  slice: null,
  previewSlice: null,
  localPreviewActive: false,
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
  maskToken: 0,
  maskResourceCache: new Map(),
  browserMaskResourceCache: new Map(),
  maskTokenValue: null,
  maskPromise: null,
  maskPromiseRunId: null,
  sliceCache: new Map(),
  resolvedRunCache: new Map(),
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
  structureGLs: null,
  areaSelection: null,
  areaPreview: null,
  areaSelecting: false,
  areaDragStart: null,
  areaDragLastLatLng: null,
  lastAreaSelectionTime: 0,
  timeRulerKey: "",
  runSwitching: false,
  runSwitchToken: 0,
  viewSyncTimer: null,
  viewSyncToken: 0,
  pendingViewSync: false,
  computePending: 0,
  computeTimer: null,
  computeHideTimer: null,
  computeShownAt: 0,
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
const DETAIL_MIN_ZOOM = 10;
const ELASTIC_MAX_SELECTION_M = 5000;
const FORECAST_TIMEZONE = "Pacific/Auckland";
const NEST2D_PREFIX = "nest2d-";
const DYNAMIC_NEST_MIN_ZOOM = 4;
const STATIC_LOCAL_MIN_ZOOM = 17.5;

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

// Single normalised current-speed scale shared by 2D background, 3D detail
// overlays, legend, 2D arrows and 3D structure arrows: 0..0.5 m/s with a
// square-root mapping so weak harbour flows stay visible.
function speedFraction(value) {
  const speed = Number(value);
  if (!Number.isFinite(speed) || speed <= 0) return 0;
  return Math.sqrt(Math.min(1, speed / SPEED_SCALE_MAX));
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
const MAP_VIEW_STORAGE = "fishmap.mapView.v1";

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

async function requestRunDetail({
  runId,
  gx0,
  gy0,
  gx1,
  gy1,
  timeIndex,
  maskToken,
}) {
  const body = {
    gx0,
    gy0,
    gx1,
    gy1,
    time_index: timeIndex,
  };
  if (maskToken) body.mask_token = maskToken;
  return fetchJSON(`${API_BASE}/api/runs/${encodeURIComponent(runId)}/detail`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function isDynamicNestRun(runOrId) {
  const id = typeof runOrId === "string" ? runOrId : runOrId?.run_id;
  return Boolean(id && String(id).startsWith(NEST2D_PREFIX));
}

async function requestNestResolve({ lat, lon, zoom, viewport_width, viewport_height }) {
  const payload = { lat, lon, zoom };
  if (Number.isFinite(viewport_width) && Number.isFinite(viewport_height)) {
    payload.viewport_width = viewport_width;
    payload.viewport_height = viewport_height;
  }
  return fetchJSON(`${API_BASE}/api/nests/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

function nestSliceParams({
  variable,
  species,
  timeIndex,
  sigmaIndex,
  maskToken,
}) {
  const params = new URLSearchParams({
    variable,
    time_index: String(timeIndex),
    sigma_index: String(sigmaIndex),
    include_vectors: "true",
  });
  if (species) params.set("species", species);
  if (maskToken) params.set("mask_token", maskToken);
  return params;
}

async function requestNestSlice({
  runId,
  variable,
  species,
  timeIndex,
  sigmaIndex,
  maskToken,
}) {
  const params = nestSliceParams({
    variable,
    species,
    timeIndex,
    sigmaIndex,
    maskToken,
  });
  return fetchJSON(
    `${API_BASE}/api/nests/${encodeURIComponent(runId)}/slice?${params.toString()}`,
  );
}

async function requestNestSliceStream({
  runId,
  variable,
  species,
  timeIndex,
  sigmaIndex,
  maskToken,
  onPreview,
}) {
  const params = nestSliceParams({
    variable,
    species,
    timeIndex,
    sigmaIndex,
    maskToken,
  });
  const fallback = () =>
    requestNestSlice({
      runId,
      variable,
      species,
      timeIndex,
      sigmaIndex,
      maskToken,
    });
  let response;
  try {
    response = await fetch(
      `${API_BASE}/api/nests/${encodeURIComponent(runId)}/slice/stream?${params.toString()}`,
      { headers: { Accept: "application/x-ndjson" } },
    );
  } catch {
    return fallback();
  }
  if (!response.ok || !response.body?.getReader) {
    return fallback();
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalSlice = null;
  let streamError = null;
  const handleLine = (raw) => {
    const line = raw.trim();
    if (!line) return;
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      return;
    }
    if (message.type === "preview" && message.slice) {
      if (typeof onPreview === "function") onPreview(message.slice);
    } else if (message.type === "final" && message.slice) {
      finalSlice = message.slice;
    } else if (message.type === "error") {
      streamError = new Error(message.detail || "Simulation stream failed");
    }
  };
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let newline;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        handleLine(buffer.slice(0, newline));
        buffer = buffer.slice(newline + 1);
      }
      if (streamError) throw streamError;
    }
    buffer += decoder.decode();
    if (buffer) handleLine(buffer);
  } catch (error) {
    if (finalSlice) throw error;
    return fallback();
  }
  if (streamError) throw streamError;
  return finalSlice ?? fallback();
}

async function requestNestPoint({
  runId,
  x,
  y,
  species,
  timeIndex,
  maskToken,
}) {
  const params = new URLSearchParams({
    x: String(x),
    y: String(y),
    species,
    time_index: String(timeIndex),
  });
  if (maskToken) params.set("mask_token", maskToken);
  return fetchJSON(
    `${API_BASE}/api/nests/${encodeURIComponent(runId)}/point?${params.toString()}`,
  );
}

async function requestElasticDetail({
  runId,
  gx0,
  gy0,
  gx1,
  gy1,
  timeIndex,
  maskToken,
}) {
  const body = {
    run_id: runId,
    gx0,
    gy0,
    gx1,
    gy1,
    time_index: timeIndex,
  };
  if (maskToken) body.mask_token = maskToken;
  return fetchJSON(`${API_BASE}/api/detail/elastic`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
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
  maskToken,
}) {
  const body = {
    gx0,
    gy0,
    gx1,
    gy1,
    time_index: timeIndex,
  };
  if (maskToken) body.mask_token = maskToken;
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
    selectRun() {},
    async listRuns() {
      return fetchJSON("/api/runs");
    },
    getHiresMaskUrl(runId) {
      if (isDynamicNestRun(runId)) {
        return `/api/nests/${encodeURIComponent(runId)}/water-mask-hires`;
      }
      return `/api/runs/${encodeURIComponent(runId)}/water-mask-hires`;
    },
    async resolveNest(view) {
      return requestNestResolve(view);
    },
    async getSlice({
      runId,
      variable,
      species,
      timeIndex,
      sigmaIndex,
      maskToken,
      onPreview,
    }) {
      if (isDynamicNestRun(runId)) {
        const request = {
          runId,
          variable,
          species,
          timeIndex,
          sigmaIndex,
          maskToken,
        };
        if (typeof onPreview === "function") {
          return requestNestSliceStream({ ...request, onPreview });
        }
        return requestNestSlice(request);
      }
      const params = new URLSearchParams({
        variable,
        time_index: String(timeIndex),
        sigma_index: String(sigmaIndex),
        include_vectors: "true",
      });
      if (species) params.set("species", species);
      return fetchJSON(`/api/runs/${encodeURIComponent(runId)}/slice?${params.toString()}`);
    },
    async getPoint({ runId, x, y, species, timeIndex, maskToken }) {
      if (isDynamicNestRun(runId)) {
        return requestNestPoint({
          runId,
          x,
          y,
          species,
          timeIndex,
          maskToken,
        });
      }
      const params = new URLSearchParams({
        x: String(x),
        y: String(y),
        species,
        time_index: String(timeIndex),
      });
      return fetchJSON(`/api/runs/${encodeURIComponent(runId)}/point?${params.toString()}`);
    },
    async runDetail({
      runId,
      gx0,
      gy0,
      gx1,
      gy1,
      timeIndex,
      maskToken,
    }) {
      return requestRunDetail({
        runId,
        gx0,
        gy0,
        gx1,
        gy1,
        timeIndex,
        maskToken,
      });
    },
    async runElasticDetail({
      runId,
      gx0,
      gy0,
      gx1,
      gy1,
      timeIndex,
      maskToken,
    }) {
      return requestElasticDetail({
        runId,
        gx0,
        gy0,
        gx1,
        gy1,
        timeIndex,
        maskToken,
      });
    },
    async generateIllustration(params) {
      return requestIllustration(params);
    },
  };
}

function createStaticSource() {
  const cache = new Map();
  let activePath = "/data";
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
  const fetchRun = () =>
    cachedFetch(`run:${activePath}`, staticUrl(`${activePath}/run.json`));
  const fetchTime = (timeIndex) =>
    cachedFetch(
      `time:${activePath}:${timeIndex}`,
      staticUrl(`${activePath}/times/t${timeIndex}.json`),
    );
  const fetchSpecies = (timeIndex, species) =>
    cachedFetch(
      `species:${activePath}:${timeIndex}:${species}`,
      staticUrl(`${activePath}/times/t${timeIndex}-${species}.json`),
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
    selectRun(run) {
      if (isDynamicNestRun(run)) return;
      activePath = run?.data_path || "/data";
    },
    async listRuns() {
      const runs = await fetchJSON(staticUrl("/data/runs.json"));
      return Array.isArray(runs) && runs.length ? runs : [await fetchRun()];
    },
    getHiresMaskUrl(runId) {
      if (isDynamicNestRun(runId)) {
        return `${API_BASE}/api/nests/${encodeURIComponent(runId)}/water-mask-hires`;
      }
      return staticUrl(`${activePath}/water-mask-hires.png`);
    },
    async resolveNest(view) {
      return requestNestResolve(view);
    },

    async getSlice({
      runId,
      variable,
      species,
      timeIndex,
      sigmaIndex,
      maskToken,
      onPreview,
    }) {
      if (isDynamicNestRun(runId)) {
        const request = {
          runId,
          variable,
          species,
          timeIndex,
          sigmaIndex,
          maskToken,
        };
        if (typeof onPreview === "function") {
          return requestNestSliceStream({ ...request, onPreview });
        }
        return requestNestSlice(request);
      }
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

    async getPoint({ runId, x, y, species, timeIndex, maskToken }) {
      if (isDynamicNestRun(runId)) {
        return requestNestPoint({
          runId,
          x,
          y,
          species,
          timeIndex,
          maskToken,
        });
      }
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
    async runDetail({
      runId,
      gx0,
      gy0,
      gx1,
      gy1,
      timeIndex,
      maskToken,
    }) {
      return requestRunDetail({
        runId,
        gx0,
        gy0,
        gx1,
        gy1,
        timeIndex,
        maskToken,
      });
    },
    async runElasticDetail({
      runId,
      gx0,
      gy0,
      gx1,
      gy1,
      timeIndex,
      maskToken,
    }) {
      return requestElasticDetail({
        runId,
        gx0,
        gy0,
        gx1,
        gy1,
        timeIndex,
        maskToken,
      });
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

function boundsOverlapFraction(reference, view) {
  if (!reference || !view || !reference.intersects(view)) return 0;
  const north = Math.min(reference.getNorth(), view.getNorth());
  const south = Math.max(reference.getSouth(), view.getSouth());
  const east = Math.min(reference.getEast(), view.getEast());
  const west = Math.max(reference.getWest(), view.getWest());
  const height = Math.max(0, north - south);
  const width = Math.max(0, east - west);
  const viewHeight = Math.max(view.getNorth() - view.getSouth(), 1e-9);
  const viewWidth = Math.max(view.getEast() - view.getWest(), 1e-9);
  return (height * width) / (viewHeight * viewWidth);
}

function loadSavedMapView(map) {
  try {
    const saved = JSON.parse(localStorage.getItem(MAP_VIEW_STORAGE) || "null");
    if (!saved || typeof saved !== "object") return null;
    const lat = Number(saved.lat);
    const lng = Number(saved.lng);
    const zoom = Number(saved.zoom);
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || !Number.isFinite(zoom)) {
      return null;
    }
    if (lat < -85.05 || lat > 85.05 || Math.abs(lng) > 10000) return null;
    const minZoom = map.getMinZoom();
    const maxZoom = map.getMaxZoom();
    return {
      lat,
      lng,
      zoom: Math.max(minZoom, Math.min(maxZoom, zoom)),
    };
  } catch {
    return null;
  }
}

function saveMapView() {
  if (!state.map) return;
  try {
    const center = state.map.getCenter();
    const zoom = state.map.getZoom();
    if (
      !Number.isFinite(center.lat) ||
      !Number.isFinite(center.lng) ||
      !Number.isFinite(zoom)
    ) {
      return;
    }
    localStorage.setItem(
      MAP_VIEW_STORAGE,
      JSON.stringify({
        lat: center.lat,
        lng: center.lng,
        zoom,
      }),
    );
  } catch {
    // Ignore storage failures (private mode / full storage).
  }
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
          ? speedFraction(value)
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

const MASK_ALGORITHM_VERSION = "browser-mask-v1";

let maskWorker = null;
let maskWorkerSeq = 0;
const maskWorkerPending = new Map();

function getMaskWorker() {
  if (maskWorker || typeof Worker === "undefined") return maskWorker;
  try {
    const version = window.FISHMAP_ASSET_VERSION
      ? `?v=${encodeURIComponent(window.FISHMAP_ASSET_VERSION)}`
      : "";
    maskWorker = new Worker(
      new URL(`mask-worker.js${version}`, window.location.href),
    );
  } catch {
    maskWorker = null;
    return null;
  }
  maskWorker.onmessage = (event) => {
    const message = event.data || {};
    const pending = maskWorkerPending.get(message.requestId);
    if (!pending) return;
    maskWorkerPending.delete(message.requestId);
    if (message.error) pending.reject(new Error(message.error));
    else pending.resolve(message);
  };
  maskWorker.onerror = (event) => {
    const error = new Error(event?.message || "Mask worker failed");
    for (const pending of maskWorkerPending.values()) pending.reject(error);
    maskWorkerPending.clear();
    try {
      maskWorker.terminate();
    } catch {
      // ignore
    }
    maskWorker = null;
  };
  return maskWorker;
}

function requestMaskWorker(message) {
  const worker = getMaskWorker();
  if (!worker) return Promise.reject(new Error("Web Worker unavailable"));
  return new Promise((resolve, reject) => {
    maskWorkerPending.set(message.requestId, { resolve, reject });
    worker.postMessage(message);
  });
}

async function uploadClientMask(runId, bits) {
  const response = await fetch(
    `${API_BASE}/api/nests/${encodeURIComponent(runId)}/mask`,
    {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: bits,
    },
  );
  if (!response.ok) {
    throw new Error(`Mask upload failed (${response.status})`);
  }
  return response.json();
}

async function loadBrowserMaskResource(run) {
  if (!run?.sim_grid || !run?.site) return null;
  const cacheKey = `${MASK_ALGORITHM_VERSION}:${run.run_id}`;
  if (state.browserMaskResourceCache.has(cacheKey)) {
    return state.browserMaskResourceCache.get(cacheKey);
  }
  const promise = (async () => {
    try {
      const requestId = ++maskWorkerSeq;
      const result = await requestMaskWorker({
        type: "mask",
        requestId,
        cacheKey,
        bounds: run.sim_grid.wgs84_bounds,
        simCells: [run.sim_grid.nx, run.sim_grid.ny],
        displayCells: [run.site.nx, run.site.ny],
        buffer: run.sim_buffer_cells || [0, 0],
        key: getLinzStandardKey(),
      });
      const bits = new Uint8Array(result.bits);
      const upload = await uploadClientMask(run.run_id, bits);
      const alphaCanvas = maskImageToAlphaCanvas(result.bitmap);
      result.bitmap?.close?.();
      return {
        image: alphaCanvas,
        alphaCanvas,
        maskToken: upload.mask_token,
        source: "browser",
        runtimeMs: result.runtimeMs ?? null,
        tiles: result.tiles ?? null,
        cached: Boolean(result.cached),
      };
    } catch {
      return null;
    }
  })();
  state.browserMaskResourceCache.set(cacheKey, promise);
  while (state.browserMaskResourceCache.size > 8) {
    const oldest = state.browserMaskResourceCache.keys().next().value;
    state.browserMaskResourceCache.delete(oldest);
  }
  const resource = await promise;
  if (!resource) state.browserMaskResourceCache.delete(cacheKey);
  return resource;
}

async function loadHiresMaskResource(source, runId) {
  const url = source.getHiresMaskUrl(runId);
  if (!url) return null;
  if (state.maskResourceCache.has(url)) {
    return state.maskResourceCache.get(url);
  }
  const promise = (async () => {
    try {
      const image = new Image();
      image.crossOrigin = "anonymous";
      image.src = url;
      await image.decode();
      if (!(image.naturalWidth > 0)) return null;
      return { image, alphaCanvas: maskImageToAlphaCanvas(image) };
    } catch {
      return null;
    }
  })();
  state.maskResourceCache.set(url, promise);
  while (state.maskResourceCache.size > 12) {
    const oldest = state.maskResourceCache.keys().next().value;
    state.maskResourceCache.delete(oldest);
  }
  const resource = await promise;
  if (!resource) state.maskResourceCache.delete(url);
  return resource;
}

async function refreshHiresMaskForRun(run) {
  const token = ++state.maskToken;
  state.hiresMask = null;
  state.maskAlphaCanvas = null;
  state.maskTokenValue = null;
  if (!run || !state.source) return null;
  const runId = run.run_id;
  let resource = null;
  if (isDynamicNestRun(run)) {
    resource = await loadBrowserMaskResource(run);
    if (token !== state.maskToken || state.run?.run_id !== runId) return null;
    if (!resource) {
      // Fallback to the legacy server water-mask endpoint if the browser
      // worker/IndexedDB/raw-tile fetch is unavailable.
      resource = await loadHiresMaskResource(state.source, runId);
      if (token !== state.maskToken || state.run?.run_id !== runId) return null;
    }
  } else {
    resource = await loadHiresMaskResource(state.source, runId);
    if (token !== state.maskToken || state.run?.run_id !== runId) return null;
  }
  state.hiresMask = resource?.image ?? resource?.alphaCanvas ?? null;
  state.maskAlphaCanvas = resource?.alphaCanvas ?? null;
  state.maskTokenValue = resource?.maskToken ?? null;
  // Only repaint a completed slice when the hires mask arrives.  A preview
  // gets clipped by the mask automatically when the final slice replaces it,
  // avoiding an extra whole-overlay repaint during a cold solve.
  if (state.maskAlphaCanvas && state.slice) {
    updateFieldOverlay(state.slice);
  }
  return resource;
}

function maskImageToAlphaCanvas(image) {
  const width = image.naturalWidth || image.width;
  const height = image.naturalHeight || image.height;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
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

function buildFieldOverlayCanvas(slice, mask) {
  const lowRes = buildFieldCanvas(slice);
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

function buildOverlayCanvas(slice) {
  return buildFieldOverlayCanvas(slice, state.maskAlphaCanvas);
}

// Custom Canvas tile layer: every visible map tile samples the current
// solved raster in projected space.  On pan/zoom Leaflet immediately builds
// new tiles from the cached raster (no server wait, no giant data-URL image
// swap), and unknown outer tiles stay transparent so the satellite basemap
// shows through.
const FieldTileLayer = window.L
  ? L.GridLayer.extend({
      options: {
        pane: "fieldPane",
        tileSize: 256,
        opacity: 0.82,
        updateWhenIdle: false,
        updateWhenZooming: true,
        keepBuffer: 4,
        className: "field-tile",
      },
      initialize(options) {
        L.setOptions(this, options);
        this._entry = null;
        this._fieldOpacity = this.options.opacity ?? 0.82;
      },
      onAdd(map) {
        L.GridLayer.prototype.onAdd.call(this, map);
        if (this._container) {
          this._container.classList.add("field-tile-container");
          this._container.style.opacity = String(this._fieldOpacity);
        }
      },
      setSlice(slice, bounds, maskCanvas, opacity) {
        this._fieldOpacity = opacity;
        if (!slice) {
          this._entry = null;
          this._refresh();
          return;
        }
        this._entry = {
          slice,
          bounds,
          sourceCanvas: buildFieldOverlayCanvas(slice, maskCanvas),
          preview: Boolean(slice.preview),
        };
        this._refresh();
      },
      clear() {
        this._entry = null;
        this._refresh();
      },
      getBounds() {
        return this._entry ? this._entry.bounds : null;
      },
      setFieldOpacity(opacity) {
        this._fieldOpacity = opacity;
        if (this._container) {
          this._container.style.opacity = String(opacity);
        }
      },
      _refresh() {
        this.setFieldOpacity(this._fieldOpacity);
        if (this._map) this.redraw();
      },
      createTile(coords) {
        const tileSize = this.getTileSize();
        const canvas = document.createElement("canvas");
        canvas.width = tileSize.x;
        canvas.height = tileSize.y;
        canvas.className = "leaflet-tile field-tile";
        const ctx = canvas.getContext("2d");
        const entry = this._entry;
        const map = this._map;
        if (!entry || !entry.bounds || !map) return canvas;
        const bounds = entry.bounds;
        const nw = map.project(
          L.latLng(bounds.getNorth(), bounds.getWest()),
          coords.z,
        );
        const se = map.project(
          L.latLng(bounds.getSouth(), bounds.getEast()),
          coords.z,
        );
        const tx0 = coords.x * tileSize.x;
        const ty0 = coords.y * tileSize.y;
        const tx1 = tx0 + tileSize.x;
        const ty1 = ty0 + tileSize.y;
        const ix0 = Math.max(tx0, nw.x);
        const iy0 = Math.max(ty0, nw.y);
        const ix1 = Math.min(tx1, se.x);
        const iy1 = Math.min(ty1, se.y);
        if (ix1 <= ix0 || iy1 <= iy0) return canvas;
        const src = entry.sourceCanvas;
        const spanX = Math.max(se.x - nw.x, 1e-9);
        const spanY = Math.max(se.y - nw.y, 1e-9);
        const sx = ((ix0 - nw.x) / spanX) * src.width;
        const sy = ((iy0 - nw.y) / spanY) * src.height;
        const sw = ((ix1 - ix0) / spanX) * src.width;
        const sh = ((iy1 - iy0) / spanY) * src.height;
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        // Extend the destination by one pixel into the adjacent tile so
        // bilinear filtering cannot leave a hairline seam at tile edges.
        ctx.drawImage(
          src,
          sx,
          sy,
          sw,
          sh,
          ix0 - tx0,
          iy0 - ty0,
          ix1 - ix0 + 1,
          iy1 - iy0 + 1,
        );
        return canvas;
      },
    })
  : null;

function updateFieldOverlay(slice) {
  if (!state.map || !state.fieldOverlay || !slice) return;
  const bounds = slice._geoBounds || gridGeoBounds();
  const opacity = slice.preview ? 0.55 : 0.82;
  state.fieldOverlay.setSlice(slice, bounds, state.maskAlphaCanvas, opacity);
}

function sliceCacheKey(runId, params) {
  const needsSpecies = ["presence", "confidence"].includes(params.variable);
  const speciesKey = needsSpecies ? (params.species ?? "") : "";
  const maskKey = params.maskToken || "server";
  return `${runId}|${params.variable}|${speciesKey}|${params.timeIndex}|${params.sigmaIndex}|${maskKey}`;
}

function rememberRun(run) {
  if (!run || !isDynamicNestRun(run)) return;
  state.resolvedRunCache.delete(run.run_id);
  state.resolvedRunCache.set(run.run_id, run);
  while (state.resolvedRunCache.size > 16) {
    const oldest = state.resolvedRunCache.keys().next().value;
    state.resolvedRunCache.delete(oldest);
  }
}

function updateSelectedMarker() {
  if (!state.selectedMarker || !state.selected || !state.slice || !state.map) return;
  const bounds = gridGeoBounds();
  const frame = gridProjectionFrame(state.slice, bounds);
  state.selectedMarker.setLatLng(cellLatLng(frame, state.selected.i, state.selected.j));
  state.selectedMarker.setOpacity(1);
}

// Fixed site runs remain in the API for reference/legacy detail tooling, but
// the viewer never switches to a fixed site run by overlap: every zoom level
// uses the dynamic 2D hierarchy with generic ocean/coast/harbour regimes and
// the deterministic dynamic parent chain.
const RUN_MIN_ZOOM = {};

function macroRunForView() {
  return (
    state.runs.find((run) => run.site?.site_id === "nz-macro") ??
    state.runs[0] ??
    state.run
  );
}

function staticLocalRunForView() {
  if (!state.map) return null;
  const zoom = state.map.getZoom();
  if (zoom < STATIC_LOCAL_MIN_ZOOM) return null;
  const center = state.map.getCenter();
  const candidates = state.runs.filter((run) => {
    if (isDynamicNestRun(run)) return false;
    const siteId = run.site?.site_id;
    const minZoom = RUN_MIN_ZOOM[siteId];
    if (minZoom === undefined || zoom < minZoom) return false;
    const bounds = run.site?.wgs84_bounds;
    if (!bounds) return false;
    return (
      center.lat <= bounds.north &&
      center.lat >= bounds.south &&
      center.lng >= bounds.west &&
      center.lng <= bounds.east
    );
  });
  if (!candidates.length) return null;
  candidates.sort(
    (a, b) => (a.site?.dx ?? Infinity) - (b.site?.dx ?? Infinity),
  );
  return candidates[0];
}

function desiredRunForView() {
  if (!state.map || !state.runs.length) return state.run;
  const zoom = state.map.getZoom();
  if (zoom < DYNAMIC_NEST_MIN_ZOOM) return macroRunForView();
  const staticRun = staticLocalRunForView();
  if (staticRun) return staticRun;
  // Dynamic 2D nest requested below.
  return null;
}

function dynamicNestCoversView(run) {
  if (!state.map || !isDynamicNestRun(run)) return false;
  const zoom = state.map.getZoom();
  const nest = run.nest;
  if (nest) {
    if (zoom < (nest.zoom_min ?? 0) || zoom >= (nest.zoom_max ?? Infinity)) {
      return false;
    }
  }
  const bounds = run.site?.wgs84_bounds;
  if (!bounds) return false;
  if (nest && nest.viewport_adaptive === false) {
    // Coarse/overview grids intentionally cover the NZ domain rather than the
    // exact browser viewport; reuse them while the view centre stays inside.
    const center = state.map.getCenter();
    const latSpan = bounds.north - bounds.south;
    const lngSpan = bounds.east - bounds.west;
    const marginLat = latSpan * 0.01;
    const marginLng = lngSpan * 0.01;
    return (
      center.lat <= bounds.north - marginLat &&
      center.lat >= bounds.south + marginLat &&
      center.lng >= bounds.west + marginLng &&
      center.lng <= bounds.east - marginLng
    );
  }
  const view = state.map.getBounds();
  const latPad = Math.max((view.getNorth() - view.getSouth()) * 0.01, 1e-6);
  const lngPad = Math.max((view.getEast() - view.getWest()) * 0.01, 1e-6);
  return (
    view.getNorth() <= bounds.north - latPad &&
    view.getSouth() >= bounds.south + latPad &&
    view.getEast() <= bounds.east - lngPad &&
    view.getWest() >= bounds.west + lngPad
  );
}

async function activateRun(run) {
  if (!run || run.run_id === state.run?.run_id || state.runSwitching) return;
  state.runSwitching = true;
  const token = ++state.runSwitchToken;
  stopTimePlayback();
  const oldRun = state.run;
  const oldSlice = state.slice ?? state.previewSlice;
  const prevTimeIso = state.run?.times?.[state.timeIndex] ?? null;
  const prevSpecies = $("species-select")?.value ?? "";
  const prevVariable = $("variable-select")?.value ?? "";
  const prevSigma = Number($("sigma-select")?.value ?? 0) || 0;
  const oldBoundsData = oldRun?.site?.wgs84_bounds;
  const oldBounds = oldBoundsData
    ? L.latLngBounds(
        [oldBoundsData.south, oldBoundsData.west],
        [oldBoundsData.north, oldBoundsData.east],
      )
    : null;
  const sameVariable = oldSlice && oldSlice.variable === prevVariable;
  const sameTime = oldSlice && oldSlice.time_index === state.timeIndex;
  const overlap =
    oldBounds && state.map
      ? boundsOverlapFraction(oldBounds, state.map.getBounds())
      : 0;
  // Keep the already-rendered previous grid visible for pans AND zoom changes
  // whenever its geographic bounds still overlap the new viewport.  Zooming
  // in therefore upscales the known higher-resolution overlay; zooming out
  // leaves the known area in place with satellite imagery around it.  The
  // coarse server preview stream is skipped so the viewer only swaps once to
  // the final new nest.
  const reusePrevious = Boolean(
    oldSlice &&
      state.fieldOverlay &&
      sameVariable &&
      sameTime &&
      overlap > 0.0001,
  );
  try {
    clearDetail();
    if (!$("point-panel").hidden) closePointPanel();
    state.selected = null;
    state.slice = null;
    state.previewSlice = null;
    state.point = null;
    state.areaSelection = null;
    state.detailPoint = null;
    if (reusePrevious) {
      if (oldSlice && oldBounds) oldSlice._geoBounds = oldBounds;
      state.localPreviewActive = true;
    } else {
      state.localPreviewActive = false;
      state.fieldOverlay?.clear();
      state.arrowLayer?.setSlice(null);
    }
    rememberRun(run);
    state.selectedMarker?.setOpacity(0);
    state.source.selectRun?.(run);
    state.run = run;
    state.maskPromise = refreshHiresMaskForRun(run);
    state.maskPromiseRunId = run.run_id;
    void state.maskPromise;
    if (token !== state.runSwitchToken) return;
    populateControls();
    if (run.species.some((item) => item.id === prevSpecies)) {
      $("species-select").value = prevSpecies;
      updateSpeciesControl();
    }
    if (
      UI_VARIABLES.includes(prevVariable) &&
      variableMeta(prevVariable)
    ) {
      $("variable-select").value = prevVariable;
      updateVariableControl();
    }
    const sigmaCount = run.site.sigma_centers.length;
    $("sigma-select").value = String(
      Math.max(0, Math.min(sigmaCount - 1, prevSigma)),
    );
    updateDepthControl();
    if (prevTimeIso) {
      const prevMs = Date.parse(prevTimeIso);
      const timeMs = run.times.map((iso) => Date.parse(String(iso)));
      let nearest = 0;
      let best = Infinity;
      timeMs.forEach((ms, index) => {
        const diff = Math.abs(ms - prevMs);
        if (diff < best) {
          best = diff;
          nearest = index;
        }
      });
      setTimeIndex(nearest, false);
    }
    updateDetailControls();
    await loadSlice();
  } finally {
    if (token === state.runSwitchToken) {
      state.runSwitching = false;
      state.pendingViewSync = false;
      void syncActiveRunToView();
    }
  }
}

function fixedDomainCoversView(run) {
  if (!state.map || run?.adapter?.mode !== "fixed_domain") return false;
  const bounds = run.site?.wgs84_bounds;
  if (!bounds) return false;
  if (state.map.getZoom() < (run.adapter.min_zoom ?? 12)) return false;
  const center = state.map.getCenter();
  return (
    center.lat >= bounds.south &&
    center.lat <= bounds.north &&
    center.lng >= bounds.west &&
    center.lng <= bounds.east
  );
}

async function syncActiveRunToView() {
  if (!state.map || state.areaSelecting) return;
  if (state.runSwitching) {
    state.pendingViewSync = true;
    return;
  }
  const token = ++state.viewSyncToken;
  const desired = desiredRunForView();
  if (desired) {
    if (desired.run_id !== state.run?.run_id) {
      await activateRun(desired);
    }
    return;
  }
  if (fixedDomainCoversView(state.run)) {
    return;
  }
  if (isDynamicNestRun(state.run) && dynamicNestCoversView(state.run)) {
    return;
  }
  const params = currentSliceParams();
  const cachedRuns = [...state.resolvedRunCache.values()].filter(
    (run) =>
      run.run_id !== state.run?.run_id && dynamicNestCoversView(run),
  );
  if (cachedRuns.length) {
    const withSlice = cachedRuns.find((run) =>
      state.sliceCache.has(sliceCacheKey(run.run_id, params)),
    );
    await activateRun(withSlice ?? cachedRuns[0]);
    return;
  }
  let resolving = false;
  try {
    const center = state.map.getCenter();
    const zoom = state.map.getZoom();
    const size = state.map.getSize();
    beginCompute("Computing 2D simulation for current view…");
    resolving = true;
    const run = await state.source.resolveNest?.({
      lat: center.lat,
      lon: center.lng,
      zoom,
      viewport_width: size.x,
      viewport_height: size.y,
    });
    endCompute();
    resolving = false;
    if (token !== state.viewSyncToken) return;
    if (!run?.run_id) return;
    if (run.run_id === state.run?.run_id) return;
    await activateRun(run);
  } catch (error) {
    if (resolving) endCompute();
    if (token !== state.viewSyncToken) return;
    setStatus(`2D nest failed: ${error.message}`, true);
  }
}

function isMaxZoom() {
  if (!state.map) return false;
  return state.map.getZoom() >= state.map.getMaxZoom() - 0.01;
}

function detailSelectionAllowed() {
  return Boolean(state.map && state.map.getZoom() >= DETAIL_MIN_ZOOM);
}

function detailElasticActive() {
  return !isMaxZoom();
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
  const elastic = detailElasticActive();
  const sideMeters = elastic
    ? Math.min(1000, Math.max(100, site.dx))
    : 100;
  const cells = Math.max(1, Math.round(sideMeters / DETAIL_CELL_SIZE_M));
  const nx = Math.min(cells, metrics.totalNx);
  const ny = Math.min(cells, metrics.totalNy);
  if (!elastic) {
    const cx = i * cellsX + cellsX / 2;
    const cy = j * cellsY + cellsY / 2;
    let gx0 = Math.round(cx - nx / 2);
    let gy0 = Math.round(cy - ny / 2);
    gx0 = Math.max(0, Math.min(metrics.totalNx - nx, gx0));
    gy0 = Math.max(0, Math.min(metrics.totalNy - ny, gy0));
    return makeAreaSelection(gx0, gy0, gx0 + nx, gy0 + ny);
  }
  const cx = (i + 0.5) * cellsX;
  const cy = (j + 0.5) * cellsY;
  let gx0 = Math.max(0, Math.round(cx - nx / 2));
  let gy0 = Math.max(0, Math.round(cy - ny / 2));
  gx0 = Math.min(metrics.totalNx - nx, gx0);
  gy0 = Math.min(metrics.totalNy - ny, gy0);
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
  if (!detailSelectionAllowed() || state.detail || !state.areaSelection) {
    hideAreaPreview();
    return;
  }
  showAreaPreview(state.areaSelection.bounds);
}

function updateDetailControls() {
  const visible = detailSelectionAllowed();
  const section = $("detail-section");
  const detailOpen = $("detail-open");
  const selecting = Boolean(state.areaSelecting);
  const running = Boolean(state.detailRunning);
  if (detailOpen) {
    detailOpen.hidden = !visible;
    detailOpen.setAttribute("aria-pressed", String(selecting));
    detailOpen.setAttribute("aria-busy", String(running));
    detailOpen.classList.toggle("busy", running);
    detailOpen.disabled = running;
    const label = running
      ? "Running 3D detail simulation"
      : selecting
        ? "Cancel area selection"
        : "Select 3D detail area";
    detailOpen.title = label;
    detailOpen.setAttribute("aria-label", label);
  }
  if (!visible) {
    if (state.areaSelecting) {
      state.areaSelecting = false;
      state.areaDragStart = null;
      state.areaDragLastLatLng = null;
      state.map?.dragging.enable();
      state.map?.getContainer().classList.remove("detail-selecting");
    }
    if (section) section.hidden = true;
    refreshAreaPreview();
    return;
  }
  if (section) section.hidden = !state.detailPoint;
  if (!state.areaSelection && state.selected) {
    state.areaSelection = defaultAreaSelectionForCell(
      state.selected.i,
      state.selected.j,
    );
  }
  refreshAreaPreview();
}

function clearDetailPoint() {
  if (state.detailCellOutline && state.map) {
    state.map.removeLayer(state.detailCellOutline);
  }
  state.detailCellOutline = null;
  state.detailPoint = null;
  const section = $("detail-section");
  if (section) section.hidden = true;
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
}

function updateStructurePin() {
  const button = $("structure-open");
  if (!button) return;
  const bounds = state.detailBounds;
  const map = state.map;
  if (!state.detail || !bounds || !map) {
    button.hidden = true;
    button.setAttribute("aria-expanded", "false");
    return;
  }
  button.hidden = false;
  const nw = map.latLngToContainerPoint(bounds.getNorthWest());
  const se = map.latLngToContainerPoint(bounds.getSouthEast());
  const mapRect = map.getContainer().getBoundingClientRect();
  const leftEdge = mapRect.left + Math.min(nw.x, se.x);
  const rightEdge = mapRect.left + Math.max(nw.x, se.x);
  const topEdge = mapRect.top + Math.min(nw.y, se.y);
  const bottomEdge = mapRect.top + Math.max(nw.y, se.y);
  const width = button.offsetWidth || 42;
  const height = button.offsetHeight || 42;
  const gap = 10;
  const margin = 8;
  const viewportWidth = window.innerWidth;
  const viewportHeight = window.innerHeight;
  if (
    rightEdge < 0 ||
    leftEdge > viewportWidth ||
    bottomEdge < 0 ||
    topEdge > viewportHeight
  ) {
    button.hidden = true;
    return;
  }
  const clampX = (value) =>
    Math.max(margin, Math.min(viewportWidth - width - margin, value));
  const clampY = (value) =>
    Math.max(margin, Math.min(viewportHeight - height - margin, value));
  let left;
  let top;
  if (rightEdge + gap + width <= viewportWidth - margin) {
    left = rightEdge + gap;
    top = clampY((topEdge + bottomEdge) / 2 - height / 2);
  } else if (leftEdge - gap - width >= margin) {
    left = leftEdge - gap - width;
    top = clampY((topEdge + bottomEdge) / 2 - height / 2);
  } else if (topEdge - gap - height >= margin) {
    left = clampX((leftEdge + rightEdge) / 2 - width / 2);
    top = topEdge - gap - height;
  } else {
    left = clampX((leftEdge + rightEdge) / 2 - width / 2);
    top = clampY(bottomEdge + gap);
  }
  button.style.left = `${Math.round(left)}px`;
  button.style.top = `${Math.round(top)}px`;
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
  updateStructurePin();
  if (state.mediaModal) closeMediaModal();
  resetIllustration();
}

function clearDetail() {
  state.detailToken += 1;
  state.detailRunning = false;
  removeDetailLayers();
  state.detail = null;
  state.detailKey = null;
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
  $("detail-section").hidden = false;
  $("detail-point").hidden = false;
  const resX = Number(result.dx || 10);
  const resY = Number(result.dy || result.dx || 10);
  const resLabel =
    result.elastic && Math.abs(resX - 10) > 0.05
      ? `${resX.toFixed(resX < 10 ? 1 : 0)}×${resY.toFixed(resY < 10 ? 1 : 0)} m`
      : "10 m";
  $("detail-point-caption").textContent =
    `${resLabel} detail cell · ${cellState}` +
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
  captionEl = $("modal-structure-caption"),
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
      let rockExposed = false;
      if (rockData) {
        const rc = Math.min(rockW - 1, Math.floor(((c + 0.5) / W) * rockW));
        const ri = (rr * rockW + rc) * 4;
        rockHit = rockData[ri + 3] > 20;
        // Orange exposed-rock pixels have a high green channel; submerged
        // rock pixels are magenta.
        rockExposed = rockHit && rockData[ri + 1] > 90;
      }
      const blocked = Boolean(rockBlocked[cellIdx]);
      let z;
      let color;
      if (rockHit) {
        if (rockExposed) {
          z = 0.0;
          color = [251, 146, 60];
        } else if (blocked) {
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
      : ` · confidence ${Math.round(meanBedConfidence * 100)}%`;
  let captionText = `Aerial-pixel bed ${W}×${H} px${bedMeanNote}`;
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
          const lenM = minDim * 0.07 + minDim * 0.17 * speedFraction(speed);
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
  if (!result || result.elastic || !state.source || state.illustrationRunning) return;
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
      maskToken: state.maskTokenValue,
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
  closeChoiceBars();
  closeDepthControl();
  state.mediaModal = "structure";
  $("media-modal-title").textContent = "Simulated 3D underwater structure";
  $("modal-structure").hidden = false;
  $("modal-illustration").hidden = true;
  $("media-modal").hidden = false;
  $("structure-open")?.setAttribute("aria-expanded", "true");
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
  $("structure-open")?.setAttribute("aria-expanded", "false");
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
  if (result.elastic) {
    document.querySelectorAll(".illustration-button").forEach((button) => {
      button.disabled = true;
      button.textContent = "Illustration unavailable for elastic 3D slice";
    });
    const status = $("illustration-status");
    if (status) {
      status.textContent =
        "Illustrative scene is disabled for elastic slices; zoom to maximum and select a detail box for full 10 m detail.";
      status.classList.remove("error");
    }
  }
  if (result.bed_depth_image) prepareDenseStructure(result);
  refreshAreaPreview();
  updateDetailControls();
  updateStructurePin();
}

async function runDetail() {
  if (!state.run || !state.source || !state.slice || !state.areaSelection) return;
  if (!detailSelectionAllowed() || state.areaSelecting) return;
  const selection = state.areaSelection;
  const { gx0, gy0, gx1, gy1, nx, ny } = selection;
  const elastic = detailElasticActive();
  const widthM = (gx1 - gx0) * DETAIL_CELL_SIZE_M;
  const heightM = (gy1 - gy0) * DETAIL_CELL_SIZE_M;
  if (elastic) {
    if (Math.max(widthM, heightM) > ELASTIC_MAX_SELECTION_M) {
      setStatus("Area too large — choose a box under 5 km", true);
      return;
    }
  } else if (nx * ny > MAX_DETAIL_CELLS) {
    return;
  }
  const timeIndex = state.timeIndex;
  const key = `${state.run.run_id}:${elastic ? "e" : "f"}:${gx0}-${gx1}:${gy0}-${gy1}:${timeIndex}`;
  removeDetailLayers();
  state.detail = null;
  state.detailKey = null;
  const token = ++state.detailToken;
  state.detailRunning = true;
  updateDetailControls();
  beginCompute(
    elastic
      ? "Computing elastic 3D detail simulation…"
      : "Computing 3D detail simulation…",
  );
  try {
    const result = elastic
      ? await state.source.runElasticDetail({
          runId: state.run.run_id,
          gx0,
          gy0,
          gx1,
          gy1,
          timeIndex,
          maskToken: state.maskTokenValue,
        })
      : await state.source.runDetail({
          runId: state.run.run_id,
          gx0,
          gy0,
          gx1,
          gy1,
          timeIndex,
          maskToken: state.maskTokenValue,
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
      !detailSelectionAllowed()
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
    setStatus(`Detail failed: ${error.message}`, true);
    updateDetailControls();
  } finally {
    endCompute();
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
  const cells = selection.nx * selection.ny;
  const elastic = detailElasticActive();
  const widthM = selection.nx * DETAIL_CELL_SIZE_M;
  const heightM = selection.ny * DETAIL_CELL_SIZE_M;
  if (
    (elastic && Math.max(widthM, heightM) > ELASTIC_MAX_SELECTION_M) ||
    (!elastic && cells > MAX_DETAIL_CELLS)
  ) {
    setStatus(
      elastic ? "Area too large — choose a box under 5 km" : "Area too large",
      true,
    );
    refreshAreaPreview();
    updateDetailControls();
    return;
  }
  state.areaSelection = selection;
  state.areaSelecting = false;
  state.map.dragging.enable();
  state.map.getContainer().classList.remove("detail-selecting");
  setStatus("");
  refreshAreaPreview();
  updateDetailControls();
  runDetail();
}

function onAreaMouseUp(event) {
  finishAreaSelection(event.latlng);
}

function areaLatLngFromClient(clientX, clientY) {
  const rect = state.map.getContainer().getBoundingClientRect();
  return state.map.containerPointToLatLng(
    L.point(clientX - rect.left, clientY - rect.top),
  );
}

function onAreaTouchStart(event) {
  if (!state.areaSelecting || !state.map) return;
  event.preventDefault();
  event.stopPropagation();
  const touch = event.touches[0];
  if (!touch) return;
  const latlng = areaLatLngFromClient(touch.clientX, touch.clientY);
  state.areaDragStart = L.CRS.EPSG3857.project(latlng);
  state.areaDragLastLatLng = latlng;
  showAreaPreview(L.latLngBounds(latlng, latlng));
}

function onAreaTouchMove(event) {
  if (!state.areaSelecting || !state.areaDragStart || !state.map) return;
  event.preventDefault();
  event.stopPropagation();
  const touch = event.touches[0] ?? event.changedTouches[0];
  if (!touch) return;
  const latlng = areaLatLngFromClient(touch.clientX, touch.clientY);
  state.areaDragLastLatLng = latlng;
  const start = L.CRS.EPSG3857.unproject(state.areaDragStart);
  showAreaPreview(L.latLngBounds(start, latlng));
}

function onAreaTouchEnd(event) {
  if (!state.areaSelecting || !state.areaDragStart || !state.map) return;
  event.preventDefault();
  event.stopPropagation();
  const touch = event.changedTouches[0];
  const latlng = touch
    ? areaLatLngFromClient(touch.clientX, touch.clientY)
    : state.areaDragLastLatLng;
  if (!latlng) return;
  finishAreaSelection(latlng);
}

function onAreaTouchCancel(event) {
  if (!state.areaSelecting) return;
  event.preventDefault();
  event.stopPropagation();
  state.areaDragStart = null;
  state.areaDragLastLatLng = null;
  refreshAreaPreview();
}

function setAreaSelecting(active) {
  if (!state.map) return;
  if (active) {
    if (state.detailRunning || !detailSelectionAllowed()) return;
    clearDetail();
    state.areaSelecting = true;
    state.areaDragStart = null;
    state.areaDragLastLatLng = null;
    state.map.dragging.disable();
    state.map.getContainer().classList.add("detail-selecting");
  } else {
    state.areaSelecting = false;
    state.areaDragStart = null;
    state.areaDragLastLatLng = null;
    state.map.dragging.enable();
    state.map.getContainer().classList.remove("detail-selecting");
  }
  setStatus("");
  refreshAreaPreview();
  updateDetailControls();
}

function toggleDetailSelection() {
  if (!detailSelectionAllowed() || state.detailRunning) return;
  setAreaSelecting(!state.areaSelecting);
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ARROW_MIN_LENGTH = 10; // px, keeps very weak currents readable
const ARROW_MAX_LENGTH = 36; // px at 0.50 m/s
const ARROW_MIN_SPEED = 0.0005; // m/s, keep weak harbour currents readable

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
        if (!slice?.vectors) return;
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
            const fraction = speedFraction(speed);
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
    minZoom: 4,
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
    { minZoom: 4, maxZoom: 22, maxNativeZoom: 22, tileSize: 256 },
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
  const savedView = loadSavedMapView(map);
  if (savedView) {
    map.setView([savedView.lat, savedView.lng], savedView.zoom, {
      animate: false,
    });
  } else {
    const wide = window.matchMedia("(min-width: 901px)").matches;
    map.fitBounds(
      bounds,
      wide
        ? { paddingTopLeft: [336, 24], paddingBottomRight: [356, 24] }
        : { paddingTopLeft: [12, 130], paddingBottomRight: [12, 96] },
    );
  }
  syncZoomControl();

  state.fieldOverlay = new FieldTileLayer({
    pane: "fieldPane",
    opacity: 0.82,
  }).addTo(map);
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
  map.on("move zoom viewreset resize", updateStructurePin);
  map.on("zoomend", () => {
    syncZoomControl();
    updateDetailControls();
  });
  map.on("moveend zoomend", saveMapView);
  map.on("moveend zoomend", () => {
    if (state.viewSyncTimer) clearTimeout(state.viewSyncTimer);
    state.viewSyncTimer = setTimeout(() => {
      state.viewSyncTimer = null;
      void syncActiveRunToView();
    }, 260);
  });
  map.on("mousedown", onAreaMouseDown);
  map.on("mousemove", onAreaMouseMove);
  map.on("mouseup", onAreaMouseUp);
}

function setComputeText(text) {
  const textEl = $("compute-indicator-text");
  if (textEl && text) textEl.textContent = text;
}

function beginCompute(text = "Computing simulation in background…") {
  state.computePending += 1;
  const indicator = $("compute-indicator");
  if (!indicator) return;
  if (state.computeHideTimer) {
    clearTimeout(state.computeHideTimer);
    state.computeHideTimer = null;
  }
  if (!indicator.hidden) {
    setComputeText(text);
    return;
  }
  if (state.computeTimer) clearTimeout(state.computeTimer);
  state.computeTimer = setTimeout(() => {
    state.computeTimer = null;
    if (state.computePending <= 0) return;
    const el = $("compute-indicator");
    if (!el) return;
    setComputeText(text);
    el.hidden = false;
    state.computeShownAt = performance.now();
  }, 120);
}

function endCompute() {
  state.computePending = Math.max(0, state.computePending - 1);
  if (state.computePending > 0) return;
  if (state.computeTimer) {
    clearTimeout(state.computeTimer);
    state.computeTimer = null;
  }
  const indicator = $("compute-indicator");
  if (!indicator || indicator.hidden) return;
  const elapsed = performance.now() - state.computeShownAt;
  const delay = Math.max(0, 320 - elapsed);
  if (state.computeHideTimer) clearTimeout(state.computeHideTimer);
  state.computeHideTimer = setTimeout(() => {
    state.computeHideTimer = null;
    if (state.computePending > 0) return;
    const el = $("compute-indicator");
    if (el) el.hidden = true;
  }, delay);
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

function localDateKey(date = new Date(), timeZone = FORECAST_TIMEZONE) {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(date);
    const values = Object.fromEntries(
      parts
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, part.value]),
    );
    return `${values.year}-${values.month}-${values.day}`;
  } catch {
    return date.toISOString().slice(0, 10);
  }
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
  // Prefer 09:00 on today's Pacific/Auckland local date; otherwise the first
  // frame on today or the next available frame.
  const todayKey = localDateKey();
  let preferred = times.findIndex(
    (iso) => dateKey(iso) === todayKey && /T09:00/.test(String(iso)),
  );
  if (preferred < 0) {
    preferred = times.findIndex((iso) => dateKey(iso) === todayKey);
  }
  if (preferred < 0) {
    const nowMs = Date.now();
    preferred = times.findIndex((iso) => Date.parse(String(iso)) >= nowMs);
  }
  const defaultIndex = preferred >= 0 ? preferred : 0;
  state.timeIndex = defaultIndex;

  $("time-play").disabled = times.length < 2;
  state.timeRulerKey = "";
  setTimeIndex(defaultIndex, false);
}

function scenarioIsoAtMinute(minute) {
  const first = String(state.run?.times?.[0] ?? "");
  const match = first.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  if (!match) return first;
  const base = Date.UTC(
    Number(match[1]),
    Number(match[2]) - 1,
    Number(match[3]),
    Number(match[4]),
    Number(match[5]),
  );
  return new Date(base + minute * 60000).toISOString().slice(0, 16);
}

function timeDayGroups() {
  const groups = [];
  (state.run?.times ?? []).forEach((iso, index) => {
    const key = dateKey(iso);
    let group = groups[groups.length - 1];
    if (!group || group.key !== key) {
      group = { key, start: index, end: index };
      groups.push(group);
    }
    group.end = index;
  });
  return groups;
}

function renderTimeRuler() {
  const ticks = $("time-ticks");
  const daysElement = $("time-days");
  const times = state.run?.times ?? [];
  if (!ticks || !daysElement || !times.length) return;
  const mobile = isMobileTimeline();
  const timeWindow = currentTimelineWindow();
  const totalMinutes = Math.max(1, state.timeSpanMinutes);
  const rulerKey = `${mobile ? "m" : "d"}:${timeWindow.start}:${timeWindow.length}`;
  if (state.timeRulerKey === rulerKey) return;
  state.timeRulerKey = rulerKey;

  const groups = timeDayGroups();
  const dayStarts = new Set(
    groups.map((group) => Math.round(state.timeMinutes[group.start])),
  );
  const many = mobile || times.length > 12;
  ticks.innerHTML = "";
  ticks.classList.toggle("many", many);

  if (mobile) {
    const step = 6 * 60;
    const firstTick = Math.ceil(timeWindow.start / step) * step;
    for (
      let minute = firstTick;
      minute <= timeWindow.end + 0.001;
      minute += step
    ) {
      const tick = document.createElement("button");
      tick.type = "button";
      tick.className = "time-tick";
      tick.tabIndex = -1;
      tick.style.left = `${((minute - timeWindow.start) / timeWindow.length) * 100}%`;
      if (dayStarts.has(Math.round(minute))) tick.classList.add("day-start");
      tick.title = formatTime(scenarioIsoAtMinute(minute));
      ticks.append(tick);
    }
  } else {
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
  }

  daysElement.innerHTML = "";
  daysElement.hidden = !many;
  if (many) {
    groups.forEach((group, index) => {
      const startMin = state.timeMinutes[group.start];
      const endMin =
        index + 1 < groups.length
          ? state.timeMinutes[groups[index + 1].start]
          : totalMinutes;
      if (endMin <= startMin) return; // trailing midnight endpoint has no day width
      const visibleStart = Math.max(startMin, timeWindow.start);
      const visibleEnd = Math.min(endMin, timeWindow.end);
      if (visibleEnd <= visibleStart) return;
      const widthPct =
        ((visibleEnd - visibleStart) / timeWindow.length) * 100;
      if (mobile && widthPct < 12) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "time-day";
      button.dataset.day = group.key;
      button.style.left = `${((visibleStart - timeWindow.start) / timeWindow.length) * 100}%`;
      button.style.width = `${widthPct}%`;
      button.textContent = dayLabel(group.key);
      button.title = `Jump to ${dayLabel(group.key)}`;
      button.addEventListener("click", () => {
        const target = Math.max(startMin, timeWindow.start);
        setTimeIndex(nearestTimeIndex(target), true);
      });
      daysElement.append(button);
    });
  }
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

const MOBILE_TIMELINE_WINDOW_MINUTES = 48 * 60;

function isMobileTimeline() {
  return window.matchMedia("(max-width: 900px)").matches;
}

function currentTimelineWindow() {
  const total = Math.max(1, state.timeSpanMinutes);
  if (!isMobileTimeline()) {
    return { start: 0, length: total, end: total };
  }
  const length = Math.min(total, MOBILE_TIMELINE_WINDOW_MINUTES);
  const maxStart = Math.max(0, total - length);
  const activeMinute = state.timeMinutes[state.timeIndex] ?? 0;
  const start = Math.max(0, Math.min(maxStart, activeMinute - length / 2));
  return { start, length, end: start + length };
}

function tideHeightAtMinute(minutes, heights, target) {
  const last = minutes.length - 1;
  if (target <= minutes[0]) return heights[0];
  if (target >= minutes[last]) return heights[last];
  let index = 0;
  while (index < last - 1 && minutes[index + 1] < target) index += 1;
  const m0 = minutes[index];
  const m1 = minutes[index + 1];
  const h0 = heights[index];
  const h1 = heights[index + 1];
  if (!Number.isFinite(h0)) return h1;
  if (!Number.isFinite(h1)) return h0;
  const fraction = m1 === m0 ? 0 : (target - m0) / (m1 - m0);
  return h0 + (h1 - h0) * Math.max(0, Math.min(1, fraction));
}

function drawTideWave() {
  const canvas = $("tide-wave");
  const slider = $("time-slider");
  if (!canvas || !slider) return;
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

  const heights = state.run?.tide_heights_m;
  const minutes = state.timeMinutes;
  if (
    !Array.isArray(heights) ||
    heights.length < 2 ||
    heights.length !== minutes.length
  ) {
    return;
  }

  const siteId = state.run?.site?.site_id;
  const dynamicLocal =
    isDynamicNestRun(state.run) &&
    (state.run.nest?.cell_size_m ?? Infinity) <= 250;
  const localTideCurve =
    siteId === "wellington-harbour-demo" ||
    siteId === "makara-beach" ||
    dynamicLocal;
  if (!localTideCurve) {
    // A single tide-height curve is not representative at NZ/regional scale.
    // Keep the timeline usable with a neutral track and active-time marker.
    const window = currentTimelineWindow();
    const activeMinute = state.timeMinutes[state.timeIndex] ?? 0;
    const progress = Math.max(
      0,
      Math.min(1, (activeMinute - window.start) / window.length),
    );
    const thumbWidth =
      parseFloat(getComputedStyle(slider).getPropertyValue("--time-thumb-w")) ||
      32;
    const markerX =
      thumbWidth / 2 + progress * Math.max(0, width - thumbWidth);
    const midY = height / 2;
    ctx.beginPath();
    ctx.moveTo(thumbWidth / 2, midY);
    ctx.lineTo(width - thumbWidth / 2, midY);
    ctx.lineCap = "round";
    ctx.lineWidth = 2;
    ctx.strokeStyle = "rgba(148, 163, 184, 0.5)";
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(markerX, 0);
    ctx.lineTo(markerX, height);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "rgba(15, 118, 110, 0.45)";
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(markerX, midY, 4.5, 0, Math.PI * 2);
    ctx.fillStyle = "#1d4ed8";
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();
    return;
  }

  const timeWindow = currentTimelineWindow();
  const samples = [];
  const startHeight = tideHeightAtMinute(minutes, heights, timeWindow.start);
  if (Number.isFinite(startHeight)) {
    samples.push({ minute: timeWindow.start, value: startHeight });
  }
  for (let index = 0; index < minutes.length; index += 1) {
    const minute = minutes[index];
    const value = heights[index];
    if (
      minute > timeWindow.start &&
      minute < timeWindow.end &&
      Number.isFinite(value)
    ) {
      samples.push({ minute, value });
    }
  }
  const endHeight = tideHeightAtMinute(minutes, heights, timeWindow.end);
  if (Number.isFinite(endHeight)) {
    samples.push({ minute: timeWindow.end, value: endHeight });
  }
  if (samples.length < 2) return;
  const finite = samples.map((sample) => sample.value);
  const low = Math.min(...finite);
  const high = Math.max(...finite);
  const span = high - low || 1;
  const padY = 8;
  const yFor = (value) =>
    padY + (1 - (value - low) / span) * (height - padY * 2);
  const points = samples.map((sample) => ({
    x: ((sample.minute - timeWindow.start) / timeWindow.length) * width,
    y: yFor(sample.value),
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

  const activeMinute = state.timeMinutes[state.timeIndex] ?? 0;
  const progress = Math.max(
    0,
    Math.min(1, (activeMinute - timeWindow.start) / timeWindow.length),
  );
  const thumbWidth =
    parseFloat(getComputedStyle(slider).getPropertyValue("--time-thumb-w")) ||
    32;
  const markerX =
    thumbWidth / 2 + progress * Math.max(0, width - thumbWidth);
  let markerIndex = 0;
  while (
    markerIndex < points.length - 2 &&
    points[markerIndex + 1].x < markerX
  ) {
    markerIndex += 1;
  }
  const p0 = points[markerIndex];
  const p1 = points[Math.min(points.length - 1, markerIndex + 1)];
  const dx = p1.x - p0.x || 1;
  const fraction = Math.max(0, Math.min(1, (markerX - p0.x) / dx));
  const currentY = p0.y + (p1.y - p0.y) * fraction;
  ctx.beginPath();
  ctx.moveTo(markerX, 0);
  ctx.lineTo(markerX, height);
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "rgba(15, 118, 110, 0.45)";
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(markerX, currentY, 4.5, 0, Math.PI * 2);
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
  const timeWindow = currentTimelineWindow();
  const activeMinute = state.timeMinutes[index] ?? 0;
  const rawProgress =
    timeWindow.length > 0
      ? ((activeMinute - timeWindow.start) / timeWindow.length) * 100
      : 0;
  const progress = Math.max(0, Math.min(100, rawProgress));
  slider.style.setProperty("--progress", `${progress.toFixed(2)}%`);
  renderTimeRuler();
  document.querySelectorAll(".time-tick").forEach((tick) => {
    if (tick.dataset.index === undefined) return;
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

function bindMobileTimelineDrag() {
  const wrap = document.querySelector(".time-slider-wrap");
  const slider = $("time-slider");
  if (!wrap || !slider) return;
  let drag = null;

  const thumbWidth = () =>
    parseFloat(getComputedStyle(slider).getPropertyValue("--time-thumb-w")) ||
    32;

  const selectMinute = (minute) => {
    const nearest = nearestTimeIndex(
      Math.max(0, Math.min(state.timeSpanMinutes, minute)),
    );
    if (nearest === state.timeIndex) return;
    setTimeIndex(nearest, true);
  };

  wrap.addEventListener("pointerdown", (event) => {
    if (!isMobileTimeline() || drag) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    event.preventDefault();
    const timeWindow = currentTimelineWindow();
    const travel = Math.max(1, wrap.clientWidth - thumbWidth());
    drag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      lastX: event.clientX,
      minute: state.timeMinutes[state.timeIndex],
      startWindow: timeWindow,
      minutesPerPx: Math.max(1, timeWindow.length) / travel,
      moved: false,
    };
    wrap.setPointerCapture?.(event.pointerId);
    wrap.classList.add("dragging");
  });

  wrap.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    event.preventDefault();
    if (Math.abs(event.clientX - drag.startX) > 3) drag.moved = true;
    const dx = event.clientX - drag.lastX;
    if (!dx) return;
    drag.lastX = event.clientX;
    drag.minute += dx * drag.minutesPerPx;
    selectMinute(drag.minute);
  });

  const finishDrag = (event, cancelled) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    if (!cancelled && !drag.moved) {
      const rect = wrap.getBoundingClientRect();
      const thumb = thumbWidth();
      const travel = Math.max(1, wrap.clientWidth - thumb);
      const x = event.clientX - rect.left - wrap.clientLeft - thumb / 2;
      const progress = Math.max(0, Math.min(1, x / travel));
      selectMinute(
        drag.startWindow.start + progress * drag.startWindow.length,
      );
    }
    const pointerId = drag.pointerId;
    drag = null;
    wrap.classList.remove("dragging");
    if (wrap.hasPointerCapture?.(pointerId)) {
      wrap.releasePointerCapture(pointerId);
    }
  };

  wrap.addEventListener("pointerup", (event) => finishDrag(event, false));
  wrap.addEventListener("pointercancel", (event) => finishDrag(event, true));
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
    drawTideWave();
  });
  observer.observe($("profile-canvas"));
  observer.observe($("detail-profile-canvas"));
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
  bindMobileTimelineDrag();
  $("time-play").addEventListener("click", toggleTimePlayback);
  $("illustration-generate").addEventListener("click", () =>
    generateIllustration(state.illustrationShown),
  );
  $("structure-open").addEventListener("click", openStructureModal);
  $("illustration-expand").addEventListener("click", openIllustrationModal);
  $("illustration-image").addEventListener("click", openIllustrationModal);
  $("point-open").addEventListener("click", openPointPanel);
  $("detail-open").addEventListener("click", toggleDetailSelection);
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
    } else if (state.areaSelecting) setAreaSelecting(false);
    else if (!$("point-panel").hidden) closePointPanel();
  });
  window.addEventListener("resize", () => {
    updateStructurePin();
    if (state.mediaModal === "structure") drawModalStructureIfOpen();
  });
  window.addEventListener("mouseup", () => {
    if (state.areaSelecting && state.areaDragStart && state.areaDragLastLatLng) {
      finishAreaSelection(state.areaDragLastLatLng);
    }
  });
  window.addEventListener("pagehide", saveMapView);
  const mapContainer = $("map");
  if (mapContainer) {
    mapContainer.addEventListener("touchstart", onAreaTouchStart, {
      passive: false,
      capture: true,
    });
    mapContainer.addEventListener("touchmove", onAreaTouchMove, {
      passive: false,
      capture: true,
    });
    mapContainer.addEventListener("touchend", onAreaTouchEnd, {
      passive: false,
      capture: true,
    });
    mapContainer.addEventListener("touchcancel", onAreaTouchCancel, {
      passive: false,
      capture: true,
    });
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopTimePlayback();
  });
}

function openPointPanel() {
  const panel = $("point-panel");
  const button = $("point-open");
  if (!panel || !panel.hidden) return;
  closeChoiceBars();
  closeDepthControl();
  panel.hidden = false;
  button.hidden = true;
  button.setAttribute("aria-expanded", "true");
  // The profile canvases have zero size while hidden; draw after layout.
  requestAnimationFrame(() => {
    drawProfile();
    drawDetailProfile();
    state.arrowLayer?.redraw();
    state.detailArrowLayer?.redraw();
  });
}

function closePointPanel() {
  const panel = $("point-panel");
  const button = $("point-open");
  if (!panel || panel.hidden) return;
  panel.hidden = true;
  button.hidden = false;
  button.setAttribute("aria-expanded", "false");
  button.focus();
}

async function init() {
  try {
    state.source = createDataSource();
    const runs = await state.source.listRuns();
    if (!Array.isArray(runs) || runs.length === 0) {
      throw new Error("No runs available");
    }
    state.runs = runs;
    state.run = runs.find((run) => run.site?.site_id === "nz-macro") ?? runs[0];
    state.source.selectRun?.(state.run);
    populateControls();
    setupMap();
    if (new URLSearchParams(window.location.search).has("review")) {
      // Read-only-ish hook used by Playwright visual review scripts; only
      // exposed when the page is opened with ?review=1.
      window.__fishmapReview = {
        state,
        map: state.map,
        setView(lat, lon, zoom) {
          state.map.setView([lat, lon], zoom, { animate: false });
        },
        setTimeIndex(index) {
          setTimeIndex(Number(index), true);
        },
      };
    }
    state.maskPromise = refreshHiresMaskForRun(state.run);
    state.maskPromiseRunId = state.run.run_id;
    void state.maskPromise;
    bindEvents();
    observeResize();
    await loadSlice();
    updateDetailControls();
    void syncActiveRunToView();
  } catch (error) {
    setStatus(`Error: ${error.message}`, true);
  }
}

function applyPreviewSlice(slice) {
  if (!state.run || !slice || slice.run_id !== state.run.run_id) return;
  slice._geoBounds = gridGeoBounds();
  state.previewSlice = slice;
  updateLegend(slice);
  updateFieldOverlay(slice);
  state.arrowLayer?.setSlice(slice);
  const stage = slice.preview_stage ? ` (${slice.preview_stage})` : "";
  setStatus(`Preview${stage} · refining 2D simulation…`);
}

function currentSliceParams() {
  return {
    variable: $("variable-select").value,
    species: $("species-select").value,
    timeIndex: state.timeIndex,
    sigmaIndex: Number($("sigma-select").value),
    maskToken: state.maskTokenValue || "",
  };
}

async function applyFinalSlice(slice, token) {
  if (token !== state.sliceToken) return;
  state.previewSlice = null;
  state.slice = slice;
  slice._geoBounds = gridGeoBounds();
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

  const coastTag = slice.coast_model_label ? ` · ${slice.coast_model_label}` : "";
  setStatus(
    `${slice.label} · ${slice.nx} × ${slice.ny} cells${coastTag} · click a cell`,
  );
  updateFieldOverlay(slice);
  state.arrowLayer?.setSlice(slice);
  updateSelectedMarker();
  await loadPoint();
}

async function loadSlice() {
  if (!state.run || !state.source) return;
  const token = ++state.sliceToken;
  state.pointToken += 1; // Ignore point responses from before this control change.
  state.previewSlice = null;
  if (
    isDynamicNestRun(state.run) &&
    state.maskPromise &&
    state.maskPromiseRunId === state.run.run_id
  ) {
    await state.maskPromise;
    if (token !== state.sliceToken) return;
  }
  const params = currentSliceParams();
  const cacheKey = sliceCacheKey(state.run.run_id, params);
  const cachedSlice = state.sliceCache.get(cacheKey);
  const keepLocalPreview = Boolean(state.localPreviewActive);
  const dynamicCompute = !cachedSlice && isDynamicNestRun(state.run);
  if (dynamicCompute) beginCompute("Computing 2D simulation for current view…");
  if (!cachedSlice) {
    setStatus(
      keepLocalPreview
        ? "Updating 2D simulation · reusing previous view…"
        : "Loading…",
    );
  }
  try {
    let slice = cachedSlice;
    if (!slice) {
      const onPreview = keepLocalPreview
        ? undefined
        : (previewSlice) => {
            if (token !== state.sliceToken) return;
            if (previewSlice?.run_id !== state.run?.run_id) return;
            applyPreviewSlice(previewSlice);
          };
      slice = await state.source.getSlice({
        runId: state.run.run_id,
        ...params,
        onPreview,
      });
      if (token !== state.sliceToken) return;
      state.sliceCache.set(cacheKey, slice);
      while (state.sliceCache.size > 16) {
        const oldest = state.sliceCache.keys().next().value;
        state.sliceCache.delete(oldest);
      }
    }
    await applyFinalSlice(slice, token);
  } catch (error) {
    if (token !== state.sliceToken) return;
    setStatus(`Error: ${error.message}`, true);
  } finally {
    state.localPreviewActive = false;
    if (dynamicCompute) endCompute();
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
      maskToken: state.maskTokenValue,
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
