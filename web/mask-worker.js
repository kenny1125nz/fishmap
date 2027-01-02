/* Browser-side LINZ aerial wet/dry mask generator.
 *
 * Fetches the same official LINZ Basemaps aerial tiles used by the basemap,
 * classifies water/land in a worker, aggregates the 1-bit simulation-grid
 * mask, and returns a crisp 1024 px display mask bitmap.  Results are cached
 * locally in IndexedDB so the server no longer stores high-resolution mask
 * caches for browser-driven views.
 */

const AERIAL_BASE = "https://basemaps.linz.govt.nz/v1/tiles/aerial/WebMercatorQuad";
const MASK_SIZE = 1536;
const DISPLAY_MASK_SIZE = 1024;
const MAX_TILES = 100;
const DB_NAME = "fishmap-mask-cache";
const DB_STORE = "masks";

let dbPromise = null;

function openMaskDb() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve) => {
    try {
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains(DB_STORE)) {
          db.createObjectStore(DB_STORE);
        }
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
  return dbPromise;
}

async function idbGet(key) {
  const db = await openMaskDb();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(DB_STORE, "readonly");
      const req = tx.objectStore(DB_STORE).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function idbPut(key, value) {
  const db = await openMaskDb();
  if (!db) return;
  await new Promise((resolve) => {
    try {
      const tx = db.transaction(DB_STORE, "readwrite");
      tx.objectStore(DB_STORE).put(value, key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
      tx.onabort = () => resolve();
    } catch {
      resolve();
    }
  });
}

function lonToTileX(lon, zoom) {
  return Math.floor(((lon + 180) / 360) * 2 ** zoom);
}

function latToTileY(lat, zoom) {
  const rad = (lat * Math.PI) / 180;
  return Math.floor(((1 - Math.asinh(Math.tan(rad)) / Math.PI) / 2) * 2 ** zoom);
}

function tileBounds(bounds, zoom) {
  return {
    x0: lonToTileX(bounds.west, zoom),
    x1: lonToTileX(bounds.east, zoom),
    y0: latToTileY(bounds.north, zoom),
    y1: latToTileY(bounds.south, zoom),
  };
}

function chooseAerialZoom(bounds) {
  let chosen = null;
  for (let zoom = 8; zoom <= 18; zoom += 1) {
    const tb = tileBounds(bounds, zoom);
    const count = (tb.x1 - tb.x0 + 1) * (tb.y1 - tb.y0 + 1);
    if (count <= MAX_TILES) chosen = zoom;
    else break;
  }
  return chosen;
}

function worldX(lon, zoom) {
  return ((lon + 180) / 360) * 256 * 2 ** zoom;
}

function worldY(lat, zoom) {
  const rad = (lat * Math.PI) / 180;
  const n = Math.asinh(Math.tan(rad)) / Math.PI;
  return ((1 - n) / 2) * 256 * 2 ** zoom;
}

async function fetchTileBitmap(zoom, x, y, key) {
  const url = `${AERIAL_BASE}/${zoom}/${x}/${y}.webp?api=${encodeURIComponent(key)}`;
  const response = await fetch(url, { mode: "cors", credentials: "omit" });
  if (!response.ok) {
    throw new Error(`LINZ aerial tile ${zoom}/${x}/${y} failed (${response.status})`);
  }
  const blob = await response.blob();
  return createImageBitmap(blob);
}

async function stitchTiles(bounds, zoom, key) {
  const tb = tileBounds(bounds, zoom);
  const tiles = [];
  for (let tx = tb.x0; tx <= tb.x1; tx += 1) {
    for (let ty = tb.y0; ty <= tb.y1; ty += 1) {
      tiles.push({ tx, ty });
    }
  }
  const bitmaps = new Array(tiles.length);
  let cursor = 0;
  const workerCount = Math.min(6, tiles.length);
  async function worker() {
    while (cursor < tiles.length) {
      const index = cursor;
      cursor += 1;
      const { tx, ty } = tiles[index];
      bitmaps[index] = await fetchTileBitmap(zoom, tx, ty, key);
    }
  }
  await Promise.all(Array.from({ length: workerCount }, () => worker()));

  const canvas = new OffscreenCanvas(MASK_SIZE, MASK_SIZE);
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  const xw = worldX(bounds.west, zoom);
  const xe = worldX(bounds.east, zoom);
  const yn = worldY(bounds.north, zoom);
  const ys = worldY(bounds.south, zoom);
  for (let index = 0; index < tiles.length; index += 1) {
    const { tx, ty } = tiles[index];
    const dx = ((tx * 256 - xw) / (xe - xw)) * MASK_SIZE;
    const dy = ((ty * 256 - yn) / (ys - yn)) * MASK_SIZE;
    const dw = (256 / (xe - xw)) * MASK_SIZE;
    const dh = (256 / (ys - yn)) * MASK_SIZE;
    ctx.drawImage(bitmaps[index], dx, dy, dw, dh);
    bitmaps[index].close?.();
  }
  return { canvas, tileCount: tiles.length };
}

function classifyAerialWater(imageData) {
  const data = imageData.data;
  const px = data.length / 4;
  const state = new Uint8Array(px); // 0 uncertain, 1 land, 2 water
  const queue = new Int32Array(px);
  let head = 0;
  let tail = 0;
  for (let i = 0; i < px; i += 1) {
    const p = i * 4;
    const r = data[p];
    const g = data[p + 1];
    const b = data[p + 2];
    const br = b - r;
    const bright = (r + g + b) / 3;
    const maximum = Math.max(r, g, b);
    const minimum = Math.min(r, g, b);
    const sat = (maximum - minimum) / Math.max(maximum, 1);
    const highWater = br >= 14;
    const highLand = br <= 4;
    const uncertain =
      (bright >= 170 && sat <= 0.25) ||
      bright <= 35 ||
      (!highWater && !highLand);
    if (!uncertain) {
      state[i] = highWater ? 2 : 1;
      queue[tail++] = i;
    }
  }
  // Fill uncertain pixels (foam/dark shadow/ambiguous colour) from the
  // nearest confident water/land pixel instead of needing a server topo prior.
  const n = MASK_SIZE;
  while (head < tail) {
    const idx = queue[head++];
    const label = state[idx];
    const x = idx % n;
    const y = (idx / n) | 0;
    if (x > 0) {
      const j = idx - 1;
      if (state[j] === 0) {
        state[j] = label;
        queue[tail++] = j;
      }
    }
    if (x < n - 1) {
      const j = idx + 1;
      if (state[j] === 0) {
        state[j] = label;
        queue[tail++] = j;
      }
    }
    if (y > 0) {
      const j = idx - n;
      if (state[j] === 0) {
        state[j] = label;
        queue[tail++] = j;
      }
    }
    if (y < n - 1) {
      const j = idx + n;
      if (state[j] === 0) {
        state[j] = label;
        queue[tail++] = j;
      }
    }
  }
  const water = new Uint8Array(px);
  for (let i = 0; i < px; i += 1) {
    water[i] = state[i] === 2 ? 1 : 0;
  }
  return water;
}

function majorityMedian(water) {
  const n = MASK_SIZE;
  const out = new Uint8Array(water.length);
  for (let y = 0; y < n; y += 1) {
    const y0 = y > 0 ? y - 1 : y;
    const y1 = y < n - 1 ? y + 1 : y;
    for (let x = 0; x < n; x += 1) {
      const x0 = x > 0 ? x - 1 : x;
      const x1 = x < n - 1 ? x + 1 : x;
      let count =
        water[y0 * n + x0] +
        water[y0 * n + x] +
        water[y0 * n + x1] +
        water[y * n + x0] +
        water[y * n + x] +
        water[y * n + x1] +
        water[y1 * n + x0] +
        water[y1 * n + x] +
        water[y1 * n + x1];
      out[y * n + x] = count >= 5 ? 1 : 0;
    }
  }
  return out;
}

function keepOceanConnected(water) {
  const n = MASK_SIZE;
  const labels = new Int32Array(water.length);
  const stack = new Int32Array(water.length);
  const edgeFlags = new Uint8Array(water.length + 1);
  const sizes = new Int32Array(water.length + 1);
  let count = 0;
  let hasEdge = false;
  let largestLabel = 0;
  let largestSize = 0;
  for (let start = 0; start < water.length; start += 1) {
    if (!water[start] || labels[start]) continue;
    count += 1;
    let sp = 0;
    stack[sp++] = start;
    labels[start] = count;
    let size = 0;
    let touchesEdge = false;
    while (sp > 0) {
      const idx = stack[--sp];
      size += 1;
      const x = idx % n;
      const y = (idx / n) | 0;
      if (x === 0 || y === 0 || x === n - 1 || y === n - 1) {
        touchesEdge = true;
      }
      if (x > 0) {
        const j = idx - 1;
        if (water[j] && !labels[j]) {
          labels[j] = count;
          stack[sp++] = j;
        }
      }
      if (x < n - 1) {
        const j = idx + 1;
        if (water[j] && !labels[j]) {
          labels[j] = count;
          stack[sp++] = j;
        }
      }
      if (y > 0) {
        const j = idx - n;
        if (water[j] && !labels[j]) {
          labels[j] = count;
          stack[sp++] = j;
        }
      }
      if (y < n - 1) {
        const j = idx + n;
        if (water[j] && !labels[j]) {
          labels[j] = count;
          stack[sp++] = j;
        }
      }
    }
    sizes[count] = size;
    if (size > largestSize) {
      largestSize = size;
      largestLabel = count;
    }
    if (touchesEdge) {
      edgeFlags[count] = 1;
      hasEdge = true;
    }
  }
  const out = new Uint8Array(water.length);
  for (let i = 0; i < water.length; i += 1) {
    if (!water[i]) continue;
    const label = labels[i];
    if (hasEdge) out[i] = edgeFlags[label] ? 1 : 0;
    else out[i] = label === largestLabel ? 1 : 0;
  }
  return out;
}

function buildIntegral(water) {
  const n = MASK_SIZE;
  const stride = n + 1;
  const integral = new Int32Array(stride * stride);
  for (let y = 0; y < n; y += 1) {
    let rowSum = 0;
    const rowOffset = y * n;
    const prevOffset = y * stride;
    const curOffset = (y + 1) * stride;
    for (let x = 0; x < n; x += 1) {
      rowSum += water[rowOffset + x];
      integral[curOffset + x + 1] = integral[prevOffset + x + 1] + rowSum;
    }
  }
  return integral;
}

function aggregateCells(integral, simNx, simNy) {
  const n = MASK_SIZE;
  const stride = n + 1;
  const bytes = new Uint8Array(Math.ceil((simNx * simNy) / 8));
  const totalCells = simNx * simNy;
  for (let j = 0; j < simNy; j += 1) {
    const r0f = ((simNy - (j + 1)) / simNy) * n;
    const r1f = ((simNy - j) / simNy) * n;
    const ja0 = Math.max(0, Math.min(n, Math.floor(r0f + 1e-9)));
    const ja1 = Math.max(ja0 + 1, Math.min(n, Math.ceil(r1f - 1e-9)));
    for (let i = 0; i < simNx; i += 1) {
      const c0f = (i / simNx) * n;
      const c1f = ((i + 1) / simNx) * n;
      const ia0 = Math.max(0, Math.min(n, Math.floor(c0f + 1e-9)));
      const ia1 = Math.max(ia0 + 1, Math.min(n, Math.ceil(c1f - 1e-9)));
      const total = (ia1 - ia0) * (ja1 - ja0);
      if (total <= 0) continue;
      const sum =
        integral[ja1 * stride + ia1] -
        integral[ja0 * stride + ia1] -
        integral[ja1 * stride + ia0] +
        integral[ja0 * stride + ia0];
      if (sum / total >= 0.5) {
        const bitIndex = j * simNx + i;
        bytes[bitIndex >> 3] |= 1 << (bitIndex & 7);
      }
    }
  }
  return bytes.subarray(0, Math.ceil(totalCells / 8));
}

function buildDisplayMask(water, simNx, simNy, displayNx, displayNy, buffer) {
  const n = MASK_SIZE;
  const source = new OffscreenCanvas(n, n);
  const sctx = source.getContext("2d");
  const image = sctx.createImageData(n, n);
  const data = image.data;
  for (let i = 0; i < water.length; i += 1) {
    const p = i * 4;
    const value = water[i] ? 255 : 0;
    data[p] = value;
    data[p + 1] = value;
    data[p + 2] = value;
    data[p + 3] = 255;
  }
  sctx.putImageData(image, 0, 0);
  const [ox, oy] = buffer;
  const x0f = (ox / simNx) * n;
  const x1f = ((ox + displayNx) / simNx) * n;
  const y0f = (1 - (oy + displayNy) / simNy) * n;
  const y1f = (1 - oy / simNy) * n;
  const out = new OffscreenCanvas(DISPLAY_MASK_SIZE, DISPLAY_MASK_SIZE);
  const octx = out.getContext("2d");
  octx.imageSmoothingEnabled = false;
  octx.drawImage(
    source,
    x0f,
    y0f,
    x1f - x0f,
    y1f - y0f,
    0,
    0,
    DISPLAY_MASK_SIZE,
    DISPLAY_MASK_SIZE,
  );
  return octx.getImageData(0, 0, DISPLAY_MASK_SIZE, DISPLAY_MASK_SIZE);
}

function displayMaskCanvasFromImageData(imageData) {
  const canvas = new OffscreenCanvas(DISPLAY_MASK_SIZE, DISPLAY_MASK_SIZE);
  const ctx = canvas.getContext("2d");
  ctx.putImageData(imageData, 0, 0);
  return canvas;
}

async function runMaskRequest(message) {
  const {
    requestId,
    cacheKey,
    bounds,
    simCells,
    displayCells,
    buffer,
    key,
  } = message;
  const [simNx, simNy] = simCells;
  const [displayNx, displayNy] = displayCells;
  const cached = await idbGet(cacheKey);
  if (cached && cached.bits && cached.maskBlob) {
    try {
      const bitmap = await createImageBitmap(cached.maskBlob);
      const bits = cached.bits.slice
        ? cached.bits.slice(0)
        : new Uint8Array(cached.bits).buffer;
      return { type: "mask-result", requestId, bits, bitmap, cached: true };
    } catch {
      // Corrupt cache entry; fall through to recompute.
    }
  }

  const started = performance.now();
  const zoom = chooseAerialZoom(bounds);
  if (zoom === null) {
    throw new Error("No suitable LINZ aerial zoom for mask bounds");
  }
  const { canvas, tileCount } = await stitchTiles(bounds, zoom, key);
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const imageData = ctx.getImageData(0, 0, MASK_SIZE, MASK_SIZE);
  let water = classifyAerialWater(imageData);
  water = majorityMedian(water);
  water = keepOceanConnected(water);
  const integral = buildIntegral(water);
  const bits = aggregateCells(integral, simNx, simNy);
  const displayImage = buildDisplayMask(
    water,
    simNx,
    simNy,
    displayNx,
    displayNy,
    buffer,
  );
  const displayCanvas = displayMaskCanvasFromImageData(displayImage);
  const maskBlob = await displayCanvas.convertToBlob({ type: "image/png" });
  const bitmap = await createImageBitmap(maskBlob);
  try {
    const bitsCopy = bits.slice().buffer;
    await idbPut(cacheKey, { bits: bitsCopy, maskBlob });
  } catch {
    // IndexedDB quota/private mode: still return the computed mask.
  }
  return {
    type: "mask-result",
    requestId,
    bits: bits.buffer,
    bitmap,
    cached: false,
    zoom,
    tiles: tileCount,
    runtimeMs: Math.round(performance.now() - started),
  };
}

self.onmessage = async (event) => {
  const message = event.data;
  if (!message || message.type !== "mask") return;
  try {
    const result = await runMaskRequest(message);
    const transfer = [result.bits];
    if (result.bitmap) transfer.push(result.bitmap);
    self.postMessage(result, transfer);
  } catch (error) {
    self.postMessage({
      type: "mask-result",
      requestId: message.requestId,
      error: error?.message || String(error),
    });
  }
};
