// Live flight position overlaid on the NWS (NCEP MRMS) base reflectivity radar.

const FLIGHT_POLL_MS = 15000;
const RADAR_REFRESH_MS = 120000;
const TRAIL_MAX_POINTS = 2000;

// NWS/NCEP GeoServer, MRMS quality-controlled base reflectivity mosaic (CONUS).
const RADAR_WMS = "https://opengeo.ncep.noaa.gov/geoserver/conus/conus_bref_qcd/ows";
const RADAR_LAYER = "conus_bref_qcd";

// ---------- map ----------

// radar.weather.gov keeps its view in a "settings" query param:
// "v1_" + base64(JSON). Reuse it so a radar.weather.gov link opens the same view.
// Default is the view Louis shared (centred on the Ohio Valley, animating).
const DEFAULT_NWS_SETTINGS = {
  agenda: { center: [-87.107, 37.774], zoom: 6.766 },
  animating: true,
  opacity: { national: 0.6 },
};

function parseNwsSettings(raw) {
  if (!raw) return null;
  try {
    let v = raw;
    const m = raw.match(/[?&]settings=([^&#]+)/);
    if (m) v = m[1];
    v = decodeURIComponent(v).replace(/^v1_/, "");
    return JSON.parse(atob(v));
  } catch {
    return null;
  }
}

const pageParams = new URLSearchParams(window.location.search);
const nws = parseNwsSettings(pageParams.get("settings")) || DEFAULT_NWS_SETTINGS;
const [startLon, startLat] = nws.agenda?.center || DEFAULT_NWS_SETTINGS.agenda.center;
const startZoom = nws.agenda?.zoom ?? DEFAULT_NWS_SETTINGS.agenda.zoom;
const startOpacity = nws.opacity?.national ?? 0.6;

const map = L.map("map", { worldCopyJump: true, zoomSnap: 0.25 }).setView([startLat, startLon], startZoom);

const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas";
L.tileLayer(`${ESRI}/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`, {
  attribution: "Basemap &copy; Esri, HERE, Garmin, &copy; OpenStreetMap contributors",
  maxZoom: 16,
}).addTo(map);
// Labels and state lines go above the radar so they stay readable.
map.createPane("labels");
map.getPane("labels").style.zIndex = 450;
map.getPane("labels").style.pointerEvents = "none";
L.tileLayer(`${ESRI}/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`, { pane: "labels", maxZoom: 16 }).addTo(map);

// ---------- radar (static latest frame, or an animated loop like radar.weather.gov) ----------

const ANIM_FRAMES = 10;
const ANIM_FRAME_MS = 500;
const ANIM_HOLD_MS = 1500;

function radarLayer(time) {
  const opts = {
    layers: RADAR_LAYER,
    format: "image/png",
    transparent: true,
    opacity: 0,
    attribution: 'Radar: <a href="https://radar.weather.gov/">NOAA/NWS</a>',
  };
  if (time) opts.time = time;
  return L.tileLayer.wms(RADAR_WMS, opts);
}

let radarOpacity = startOpacity;
let liveRadar = radarLayer(null);   // added by updateRadarRegions() when the US is in view
liveRadar.setOpacity(radarOpacity);
let frames = []; // [{time, layer}]
let frameIdx = 0;
let animTimer = null;
const $animate = document.getElementById("animate");
const $frameTime = document.getElementById("frame-time");
$animate.checked = nws.animating !== false;
document.getElementById("opacity").value = radarOpacity;

// Expand a WMS time dimension ("t1,t2,..." or "start/end/PT5M") to ISO strings.
function parseTimeDimension(text) {
  const out = [];
  for (const part of text.trim().split(/\s*,\s*/)) {
    const iv = part.split("/");
    if (iv.length === 3) {
      const step = iv[2].match(/PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?/);
      const stepMs = step ? ((+step[1] || 0) * 3600 + (+step[2] || 0) * 60 + (+step[3] || 0)) * 1000 : 0;
      const end = Date.parse(iv[1]);
      if (!stepMs) continue;
      for (let t = Math.max(Date.parse(iv[0]), end - stepMs * ANIM_FRAMES * 2); t <= end; t += stepMs) {
        out.push(new Date(t).toISOString());
      }
    } else if (part) {
      out.push(part);
    }
  }
  return out;
}

async function loadRadarTimes() {
  const res = await fetch(`${RADAR_WMS}?service=WMS&version=1.3.0&request=GetCapabilities`, { cache: "no-store" });
  if (!res.ok) throw new Error(`capabilities ${res.status}`);
  const xml = new DOMParser().parseFromString(await res.text(), "text/xml");
  const layers = [...xml.getElementsByTagName("Layer")];
  const layer = layers.find((l) => {
    const name = l.getElementsByTagName("Name")[0]?.textContent || "";
    return name === RADAR_LAYER || name.endsWith(`:${RADAR_LAYER}`);
  });
  const dim = [...(layer || xml).getElementsByTagName("Dimension")].find((d) => d.getAttribute("name") === "time");
  if (!dim) throw new Error("no time dimension");
  return parseTimeDimension(dim.textContent).slice(-ANIM_FRAMES);
}

function showFrame(i) {
  frames.forEach((f, j) => f.layer.setOpacity(j === i ? radarOpacity : 0));
  const t = frames[i]?.time;
  $frameTime.textContent = t ? new Date(t).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
}

// Each (re)start gets a generation number. A loop or a pending rebuild from an
// older generation stops itself, so overlapping refreshes can't leave two
// loops fighting or orphaned frames stuck on the map.
let animGen = 0;

function stepAnimation(gen) {
  if (gen !== animGen || !frames.length) return;
  showFrame(frameIdx);
  const wait = frameIdx === frames.length - 1 ? ANIM_HOLD_MS : ANIM_FRAME_MS;
  frameIdx = (frameIdx + 1) % frames.length;
  animTimer = setTimeout(() => stepAnimation(gen), wait);
}

function removeFrames(list) {
  list.forEach((f) => map.removeLayer(f.layer));
}

function stopAnimation() {
  animGen++;
  clearTimeout(animTimer);
  removeFrames(frames);
  frames = [];
  $frameTime.textContent = "latest";
  liveRadar.setOpacity(radarOpacity);
}

async function startAnimation() {
  if (!usInView) return;
  const gen = ++animGen;
  let times;
  try {
    times = await loadRadarTimes();
  } catch (e) {
    if (gen === animGen && !frames.length) $frameTime.textContent = "latest (loop unavailable)";
    return;
  }
  if (gen !== animGen || !$animate.checked || times.length < 2) return;
  // Build the new loop next to the old one and swap only once its frames have
  // loaded, so the radar never blanks out during the 2-minute refresh.
  const next = times.map((time) => ({ time, layer: radarLayer(time).addTo(map) }));
  await Promise.race([
    Promise.all(next.map((f) => new Promise((ok) => f.layer.once("load", ok)))),
    new Promise((ok) => setTimeout(ok, 15000)),
  ]);
  if (gen !== animGen) {
    removeFrames(next);
    return;
  }
  clearTimeout(animTimer);
  removeFrames(frames);
  frames = next;
  liveRadar.setOpacity(0);
  frameIdx = 0;
  stepAnimation(gen);
}

function viewBox() {
  const b = map.getBounds();
  return [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()];
}

// Environment Canada radar (rain + snow rate) for where the NWS mosaic ends.
// The plane leaves NWS coverage at the border; without this the map goes blank.
const CANADA_WMS = "https://geo.weather.gc.ca/geomet";
const CANADA_LAYERS = ["RADAR_1KM_RRAI", "RADAR_1KM_RSNO"];
const canadaRadar = L.tileLayer.wms(CANADA_WMS, {
  layers: CANADA_LAYERS.join(","),
  format: "image/png",
  transparent: true,
  opacity: radarOpacity,
  bounds: [[REGIONS.canada[0], REGIONS.canada[1]], [REGIONS.canada[2], REGIONS.canada[3]]],
  attribution: 'Canada radar: <a href="https://eccc-msc.github.io/open-data/">ECCC MSC GeoMet</a>',
});

// RainViewer global radar composite for everywhere else (Asia, Europe,
// Australia...). Free for personal / educational use: past frames only,
// one colour scheme, native tiles up to zoom 7, 100 requests per minute per
// IP, so it only loads outside North America, latest frame only, refreshed
// every 10 minutes. https://www.rainviewer.com/api.html
const RAINVIEWER_JSON = "https://api.rainviewer.com/public/weather-maps.json";
const RAINVIEWER_REFRESH_MS = 600000;
let globalRadar = null;
let globalRadarTime = null;

async function loadGlobalRadar() {
  const data = await getJson(RAINVIEWER_JSON, 8000);
  const past = data.radar?.past || [];
  const last = past[past.length - 1];
  if (!last || !data.host) throw new Error("no RainViewer frames");
  const url = `${data.host}${last.path}/256/{z}/{x}/{y}/2/1_1.png`;
  globalRadarTime = last.time * 1000;
  if (globalRadar) {
    globalRadar.setUrl(url);
  } else {
    globalRadar = L.tileLayer(url, {
      opacity: radarOpacity, maxNativeZoom: 7, maxZoom: 16, updateWhenIdle: true, keepBuffer: 1,
      attribution: 'Global radar: <a href="https://www.rainviewer.com/" target="_blank" rel="noopener">RainViewer</a>',
    });
  }
  return globalRadar;
}

// Which radar sources does the current view need? Regional layers come and go
// as the map moves, so their servers are only asked for tiles they can serve.
let usInView = false;
let globalWanted = false;
function updateRadarRegions() {
  const v = viewBox();
  const wantUs = viewTouches(v, REGIONS.us);
  const wantCa = viewTouches(v, REGIONS.canada);
  globalWanted = !viewInside(v, REGIONS.northAmerica);
  if (wantUs !== usInView) {
    usInView = wantUs;
    if (wantUs) {
      liveRadar.addTo(map);
      if ($animate.checked) startAnimation();
    } else {
      stopAnimation();
      map.removeLayer(liveRadar);
    }
  }
  if (wantCa && !map.hasLayer(canadaRadar)) canadaRadar.addTo(map);
  if (!wantCa && map.hasLayer(canadaRadar)) map.removeLayer(canadaRadar);
  if (globalWanted && !(globalRadar && map.hasLayer(globalRadar))) {
    (globalRadar ? Promise.resolve(globalRadar) : loadGlobalRadar())
      .then((l) => { if (globalWanted && !map.hasLayer(l)) l.addTo(map); })
      .catch((e) => console.warn("global radar", e));
  }
  if (!globalWanted && globalRadar && map.hasLayer(globalRadar)) map.removeLayer(globalRadar);
  $animate.disabled = !usInView;
  if (!usInView) {
    $frameTime.textContent = globalWanted && globalRadarTime
      ? new Date(globalRadarTime).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "latest";
  }
}
map.on("moveend", updateRadarRegions);
// With ?flight=, the map jumps to the flight or its route within a second or
// two; wait for that instead of loading radar for the default (US) view first.
if (pageParams.get("flight") && !pageParams.get("settings")) setTimeout(updateRadarRegions, 6000);
else updateRadarRegions();

function refreshRadar() {
  // Cache-bust so the browser pulls the newest mosaic frame, then rebuild the loop.
  if (map.hasLayer(canadaRadar)) canadaRadar.setParams({ _t: Math.floor(Date.now() / RADAR_REFRESH_MS) });
  if (usInView) {
    liveRadar.setParams({ _t: Math.floor(Date.now() / RADAR_REFRESH_MS) });
    if ($animate.checked) startAnimation();
  }
}
setInterval(refreshRadar, RADAR_REFRESH_MS);
setInterval(() => {
  if (globalWanted) loadGlobalRadar().then(updateRadarRegions).catch((e) => console.warn("global radar", e));
}, RAINVIEWER_REFRESH_MS);

$animate.addEventListener("change", () => ($animate.checked ? startAnimation() : stopAnimation()));

document.getElementById("opacity").addEventListener("input", (e) => {
  radarOpacity = parseFloat(e.target.value);
  if (frames.length) showFrame((frameIdx + frames.length - 1) % frames.length);
  else liveRadar.setOpacity(radarOpacity);
  canadaRadar.setOpacity(radarOpacity);
  if (globalRadar) globalRadar.setOpacity(radarOpacity);
});

// ---------- aircraft marker + trail ----------

let marker = null;
const trailLine = L.polyline([], { color: "#ffd54f", weight: 2, opacity: 0.85 }).addTo(map);
let trail = [];
let currentHex = null;

function altitudeColour(ft) {
  if (ft == null) return "#ffffff";
  if (ft < 10000) return "#80cbc4";
  if (ft < 25000) return "#ffd54f";
  if (ft < 35000) return "#ffffff";
  return "#e1bee7";
}

function planeIcon(trackDeg, altFt, ghosted = false) {
  const rot = trackDeg ?? 0;
  const fill = ghosted ? "#7d8796" : altitudeColour(altFt);
  const svg = `
    <svg width="34" height="34" viewBox="0 0 24 24" style="transform: rotate(${rot}deg)">
      <path fill="${fill}" stroke="#111" stroke-width="0.6"
        d="M12 2c.8 0 1.3.9 1.3 2v5.2l7.7 4.6v2l-7.7-2.4v4.6l2.2 1.7V21L12 20l-3.5 1v-1.3l2.2-1.7v-4.6L3 15.8v-2l7.7-4.6V4c0-1.1.5-2 1.3-2z"/>
    </svg>`;
  return L.divIcon({ className: "plane-icon", html: svg, iconSize: [34, 34], iconAnchor: [17, 17] });
}

function trailKey(hex) {
  return `rfm-trail-${hex}`;
}

function loadTrail(hex) {
  try {
    return JSON.parse(localStorage.getItem(trailKey(hex))) || [];
  } catch {
    return [];
  }
}

// Drop saved trails nobody has updated in a week, so localStorage doesn't fill up.
(function pruneTrails() {
  const cutoff = Date.now() - 7 * 24 * 3600 * 1000;
  try {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const k = localStorage.key(i);
      if (!k?.startsWith("rfm-trail-") && !k?.startsWith("rfm-last-")) continue;
      const v = JSON.parse(localStorage.getItem(k));
      const t = Array.isArray(v) ? v[v.length - 1]?.[2] : v?.seenAt;
      if (!t || t < cutoff) localStorage.removeItem(k);
    }
  } catch { /* storage disabled or corrupt entry: ignore */ }
})();

function saveTrail(hex) {
  try {
    localStorage.setItem(trailKey(hex), JSON.stringify(trail.slice(-TRAIL_MAX_POINTS)));
  } catch {
    /* storage full or disabled: trail just won't persist */
  }
}

function addTrailPoint(f) {
  const last = trail[trail.length - 1];
  if (last && last[0] === f.lat && last[1] === f.lon) return;
  // Leaflet draws the short way round only if longitudes are continuous.
  let lon = f.lon;
  if (last) {
    while (lon - last[1] > 180) lon -= 360;
    while (lon - last[1] < -180) lon += 360;
  }
  trail.push([f.lat, lon, f.seenAt]);
  if (trail.length > TRAIL_MAX_POINTS) trail = trail.slice(-TRAIL_MAX_POINTS);
  trailLine.setLatLngs(trail.map((p) => [p[0], p[1]]));
  saveTrail(f.hex);
}

// ---------- last known position (for when the flight drops off the feeds) ----------

const LAST_SEEN_MAX_MS = 24 * 3600 * 1000;
let ghost = null;

function rememberFlight(q, f) {
  try { localStorage.setItem(`rfm-last-${q}`, JSON.stringify(f)); } catch { /* ignore */ }
}

function lastKnown(q) {
  try {
    const f = JSON.parse(localStorage.getItem(`rfm-last-${q}`));
    if (f && Date.now() - f.seenAt < LAST_SEEN_MAX_MS) return f;
  } catch { /* fall through */ }
  return lastFromTrails();
}

// Older versions of the page only saved trails (per aircraft hex, no
// callsign). Use the most recently updated one from the last 20 h, with speed
// and heading worked out from its last two points.
function lastFromTrails() {
  let best = null, candidates = 0;
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i);
    if (!k?.startsWith("rfm-trail-")) continue;
    try {
      const t = JSON.parse(localStorage.getItem(k));
      const p = t?.[t.length - 1];
      if (!p || Date.now() - p[2] >= LAST_SEEN_MAX_MS) continue;
      candidates++;
      if (!best || p[2] > best.p[2]) best = { hex: k.slice(10), t, p };
    } catch { /* skip */ }
  }
  // Trails don't record the callsign, so only trust this when it's unambiguous.
  if (!best || best.t.length < 2 || candidates > 1) return null;
  const n = best.t.length;
  const q = best.t.findLast((x) => best.p[2] - x[2] >= 60000) || best.t[n - 2];
  const hours = (best.p[2] - q[2]) / 3.6e6;
  const r = Math.PI / 180;
  const d = 2 * 3440.065 * Math.asin(Math.sqrt(Math.sin((best.p[0] - q[0]) * r / 2) ** 2
    + Math.cos(q[0] * r) * Math.cos(best.p[0] * r) * Math.sin((best.p[1] - q[1]) * r / 2) ** 2));
  const y = Math.sin((best.p[1] - q[1]) * r) * Math.cos(best.p[0] * r);
  const x = Math.cos(q[0] * r) * Math.sin(best.p[0] * r) - Math.sin(q[0] * r) * Math.cos(best.p[0] * r) * Math.cos((best.p[1] - q[1]) * r);
  return { hex: best.hex, callsign: query, lat: best.p[0], lon: ((best.p[1] + 540) % 360) - 180, altFt: null,
           gsKt: hours > 0 ? d / hours : null, trackDeg: (Math.atan2(y, x) / r + 360) % 360,
           onGround: false, seenAt: best.p[2], source: "saved trail" };
}

function fmtAgo(ms) {
  const min = Math.round(ms / 60000);
  return min < 60 ? `${min} min ago` : `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")} min ago`;
}

// Grey plane where the aircraft was last seen, with its trail.
function showGhost(f) {
  clearGhost();
  if (!f) return;
  const when = new Date(f.seenAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  ghost = L.marker([f.lat, f.lon], { icon: planeIcon(f.trackDeg, null, true), zIndexOffset: 500 })
    .bindTooltip(`Last seen ${when} (${fmtAgo(Date.now() - f.seenAt)})<br>${f.onGround ? "on the ground"
      : [f.altFt != null ? `${Math.round(f.altFt).toLocaleString()} ft` : null,
         f.gsKt != null ? `${Math.round(f.gsKt)} kt` : null].filter(Boolean).join(", ")} · ${esc(f.source)}`,
      { direction: "top", offset: [0, -14] })
    .addTo(map);
  if (!currentHex) {
    trail = loadTrail(f.hex);
    trailLine.setLatLngs(trail.map((p) => [p[0], p[1]]));
  }
}

function clearGhost() {
  if (ghost) { ghost.remove(); ghost = null; }
}

// ---------- radar value under the aircraft (WMS GetFeatureInfo) ----------

// The NWS layer is pre-rendered RGB, so GetFeatureInfo returns a colour, not
// dBZ. Map the colour back through the colour table radar.weather.gov uses for
// this layer ("BNOB"): 20 steps of 5 dBZ from -25 to 75, each a linear ramp
// from its first colour to its second.
const BNOB_STEPS = [
  [[141, 129, 128], [150, 145, 83]], [[150, 145, 83], [178, 178, 131]],
  [[178, 178, 131], [210, 212, 180]], [[210, 212, 180], [176, 182, 180]],
  [[176, 182, 180], [148, 155, 181]], [[148, 155, 181], [99, 118, 168]],
  [[99, 118, 168], [67, 94, 159]], [[67, 94, 159], [94, 173, 207]],
  [[94, 173, 207], [82, 214, 162]], [[82, 214, 162], [14, 214, 20]],
  [[14, 214, 20], [11, 136, 15]], [[11, 136, 15], [9, 94, 9]],
  [[9, 94, 9], [255, 226, 0]], [[255, 226, 0], [234, 179, 46]],
  [[234, 179, 46], [255, 177, 0]], [[255, 0, 0], [162, 16, 17]],
  [[162, 16, 17], [177, 0, 0]], [[255, 255, 255], [227, 116, 252]],
  [[227, 116, 252], [255, 117, 255]], [[172, 0, 252], [89, 0, 210]],
];
const BNOB_MIN_DBZ = -25;
const BNOB_STEP_DBZ = 5;

function colourToDbz([r, g, b]) {
  let best = { d: Infinity, dbz: null };
  BNOB_STEPS.forEach(([c0, c1], i) => {
    for (let k = 0; k <= 10; k++) {
      const t = k / 10;
      const c = [0, 1, 2].map((j) => c0[j] + (c1[j] - c0[j]) * t);
      const d = (c[0] - r) ** 2 + (c[1] - g) ** 2 + (c[2] - b) ** 2;
      if (d < best.d) best = { d, dbz: BNOB_MIN_DBZ + BNOB_STEP_DBZ * (i + t) };
    }
  });
  return best.dbz;
}

async function radarValueAt(lat, lon) {
  const d = 0.05;
  const params = new URLSearchParams({
    service: "WMS",
    version: "1.1.1",
    request: "GetFeatureInfo",
    layers: RADAR_LAYER,
    query_layers: RADAR_LAYER,
    srs: "EPSG:4326",
    bbox: [lon - d, lat - d, lon + d, lat + d].join(","),
    width: "101",
    height: "101",
    x: "50",
    y: "50",
    info_format: "application/json",
  });
  const data = await getJson(`${RADAR_WMS}?${params}`, 8000);
  const p = data.features?.[0]?.properties;
  if (!p) return null;
  if ("RED_BAND" in p) {
    if (!p.ALPHA_BAND) return null; // transparent pixel: no echo
    return colourToDbz([p.RED_BAND, p.GREEN_BAND, p.BLUE_BAND]);
  }
  const v = Object.values(p).find((x) => typeof x === "number");
  return v == null || v < -30 ? null : v;
}

function describeDbz(v) {
  if (v == null) return "no echo";
  let label = "very light";
  if (v >= 50) label = "heavy / convective";
  else if (v >= 35) label = "moderate";
  else if (v >= 20) label = "light";
  return `~${v.toFixed(0)} dBZ (${label})`;
}

// Canadian radar gives precipitation rate, not dBZ. Returns e.g.
// {kind: "snow", value: 0.4, unit: "cm/h", label: "Light"} or null if no echo,
// undefined if the point is outside Canadian coverage.
async function canadaRadarAt(lat, lon) {
  const d = 0.05;
  let best;
  for (const layer of CANADA_LAYERS) {
    const params = new URLSearchParams({
      service: "WMS", version: "1.1.1", request: "GetFeatureInfo", layers: layer, query_layers: layer,
      srs: "EPSG:4326", bbox: [lon - d, lat - d, lon + d, lat + d].join(","),
      width: "101", height: "101", x: "50", y: "50", info_format: "application/json",
    });
    const data = await getJson(`${CANADA_WMS}?${params}`, 8000);
    const p = data.features?.[0]?.properties;
    if (!p) continue; // outside coverage for this layer
    if (best === undefined) best = null;
    if (p.value > 0) {
      best = { kind: layer.endsWith("RSNO") ? "snow" : "rain", value: p.value,
               unit: layer.endsWith("RSNO") ? "cm/h" : "mm/h", label: p.class };
    }
  }
  return best;
}

// One readout for any point: NWS dBZ in the US, ECCC rate in Canada. Each
// server is only asked about points inside its coverage. Elsewhere the map
// shows RainViewer's picture, which has no point readout.
async function describeRadarAt(lat, lon) {
  const us = inRegion(lat, lon, REGIONS.us);
  if (us) {
    try {
      const v = await radarValueAt(lat, lon);
      if (v != null) return describeDbz(v);
    } catch { /* fall through to Canada */ }
  }
  if (inRegion(lat, lon, REGIONS.canada)) {
    try {
      const c = await canadaRadarAt(lat, lon);
      if (c) return `${c.kind} ${c.value} ${c.unit}${c.label ? ` (${c.label.toLowerCase()})` : ""}`;
      if (c === null) return "no echo";
    } catch { /* ignore */ }
  }
  if (us) return "no echo";
  return inRegion(lat, lon, REGIONS.northAmerica) ? "no radar coverage here" : "radar readout: US/Canada only";
}

// Draw the panel legend from the same table so it matches the map.
(function drawLegend() {
  const n = BNOB_STEPS.length;
  const stops = BNOB_STEPS.flatMap(([c0, c1], i) => [
    `rgb(${c0}) ${(i / n) * 100}%`,
    `rgb(${c1}) ${((i + 1) / n) * 100}%`,
  ]);
  document.querySelector("#legend .bar").style.background = `linear-gradient(to right, ${stops.join(", ")})`;
})();

// ---------- panel ----------

const $status = document.getElementById("status");
const $flight = document.getElementById("flight");
const $follow = document.getElementById("follow");
const $input = document.getElementById("callsign");

function setStatus(text, isError = false) {
  $status.textContent = text;
  $status.classList.toggle("error", isError);
}

function setField(name, value) {
  const el = $flight.querySelector(`[data-f="${name}"]`);
  if (el) el.textContent = value ?? "-";
}

function fmt(n, digits = 0) {
  return n == null || Number.isNaN(n) ? null : Number(n).toLocaleString(undefined, { maximumFractionDigits: digits });
}

function renderFlight(f) {
  $flight.hidden = false;
  setField("callsign", `${f.callsign || "?"} (${f.hex.toUpperCase()})`);
  setField("aircraft", [f.type, f.reg].filter(Boolean).join(" · ") || null);
  setField("position", `${f.lat.toFixed(3)}, ${f.lon.toFixed(3)}`);
  setField("altitude", f.onGround ? "on ground" : fmt(f.altFt) && `${fmt(f.altFt)} ft`);
  setField("speed", fmt(f.gsKt) && `${fmt(f.gsKt)} kt`);
  setField("vrate", fmt(f.vrateFpm) && `${f.vrateFpm > 0 ? "+" : ""}${fmt(f.vrateFpm)} ft/min`);
  setField("track", fmt(f.trackDeg) && `${fmt(f.trackDeg)}°`);
  setField("source", f.source);
  setField("updated", new Date(f.seenAt).toLocaleTimeString());
}

// ---------- polling ----------

let query = null;
let pollTimer = null;

// Accept a bare callsign/hex, or a Flightradar24 / FlightAware style URL.
function parseQuery(raw) {
  const s = raw.trim();
  if (!s) return null;
  const m = s.match(/flightradar24\.com\/([A-Za-z0-9]+)(?:\/|$)/i) || s.match(/flightaware\.com\/live\/flight\/([A-Za-z0-9]+)/i);
  return (m ? m[1] : s).replace(/\s+/g, "").toUpperCase();
}

// Status line when no feed has the aircraft. A rate-limited feed is expected
// now and then, so it's reported as a pause, not an error.
function missingMessage(q, errors, paused, seen) {
  const parts = [`${q} isn't on the ADS-B feeds right now (on the ground, not yet departed, or out of receiver range, e.g. over the ocean).`];
  if (seen) parts.push(`Last seen ${fmtAgo(Date.now() - seen.seenAt)} (grey plane).`
    + (!seen.onGround && seen.gsKt > 150 ? " The yellow dashed plane is its estimated position now." : ""));
  parts.push("The route outlook is below.");
  for (const p of paused) {
    const min = Math.max(1, Math.ceil((p.untilMs - Date.now()) / 60000));
    parts.push(`${p.name} asked us to slow down, so it's paused for ~${min} min; the other feeds are still checked every ${FLIGHT_POLL_MS / 1000} s.`);
  }
  if (errors.length) parts.push(`Errors: ${errors.join("; ")}`);
  return parts.join(" ");
}

// One poll at a time: a slow feed (OpenSky can take 20 s) must not let polls
// pile up, and a result for a callsign the user has since replaced is dropped.
let polling = false;
async function poll() {
  if (!query || polling) return;
  polling = true;
  const asked = query;
  try {
    await pollOnce(asked);
  } catch (e) {
    console.error("poll failed", e);
    if (asked === query) setStatus(`Update failed: ${e.message || e}`, true);
  } finally {
    polling = false;
  }
}

async function pollOnce(asked) {
  const { flight, errors, paused = [], proxied } = await findFlight(asked);
  if (asked !== query) return;
  if (!flight) {
    if (errors.length && !proxied) {
      setStatus("The flight feeds block direct browser requests. Start the page with `python serve.py` and open http://localhost:8000 instead.", true);
      return;
    }
    const seen = lastKnown(query);
    setStatus(missingMessage(query, errors, paused, seen), errors.length > 0 && errors.length + paused.length >= FLIGHT_PROVIDERS.length);
    $flight.hidden = true;  // live-position rows would all be "-"
    if (!marker) showGhost(seen);
    window.flightHud?.missing(query, seen);
    if (typeof onFlightMissing === "function") onFlightMissing(query, seen);
    return;
  }

  if (flight.hex !== currentHex) {
    currentHex = flight.hex;
    trail = loadTrail(flight.hex);
    trailLine.setLatLngs(trail.map((p) => [p[0], p[1]]));
  }

  // Keep the marker on the same world copy as the trail.
  const last = trail[trail.length - 1];
  addTrailPoint(flight);
  const lon = trail.length ? trail[trail.length - 1][1] : flight.lon;
  const pos = [flight.lat, lon];

  if (!marker) {
    marker = L.marker(pos, { icon: planeIcon(flight.trackDeg, flight.altFt) }).addTo(map);
    // Keep the radar.weather.gov view unless the aircraft is outside it.
    if (!map.getBounds().contains(pos)) map.panTo(pos);
  } else {
    marker.setLatLng(pos);
    marker.setIcon(planeIcon(flight.trackDeg, flight.altFt));
    if ($follow.checked) map.panTo(pos, { animate: !!last });
  }

  clearGhost();
  rememberFlight(query, flight);
  renderFlight(flight);
  window.flightHud?.flight(flight);
  const ageS = Math.round((Date.now() - flight.seenAt) / 1000);
  setStatus(`Tracking ${flight.callsign || flight.hex.toUpperCase()}, position ${ageS}s old.`);

  if (typeof onFlightUpdate === "function") onFlightUpdate(flight, pos);
  if (typeof onLayersFlightUpdate === "function") onLayersFlightUpdate(flight);

  const radarText = await describeRadarAt(flight.lat, flight.lon);
  setField("dbz", radarText);
  window.flightHud?.radar(radarText ? `Radar: ${radarText}` : "");
}

function startTracking(raw) {
  const q = parseQuery(raw);
  if (!q) return;
  query = q;
  $input.value = q;
  currentHex = null;
  trail = [];
  trailLine.setLatLngs([]);
  if (marker) {
    marker.remove();
    marker = null;
  }
  clearGhost();
  window.flightHud?.searching(q);
  if (typeof resetPrediction === "function") resetPrediction();
  const url = new URL(window.location.href);
  url.searchParams.set("flight", q);
  history.replaceState(null, "", url);

  setStatus(`Looking up ${q}…`);
  clearInterval(pollTimer);
  poll();
  pollTimer = setInterval(poll, FLIGHT_POLL_MS);
}

document.getElementById("search").addEventListener("submit", (e) => {
  e.preventDefault();
  startTracking($input.value);
});

const initial = pageParams.get("flight");
startTracking(initial || "KAL036");
