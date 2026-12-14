// Turbulence (advisories + pilot reports) and clouds at the aircraft's cruising
// level, from serve.py's /api/turbulence and /api/clouds.

const TURB_REFRESH_MS = 5 * 60 * 1000;
const CLOUD_REFRESH_MS = 15 * 60 * 1000;

const turbLayer = L.layerGroup().addTo(map);
const cloudLayer = L.layerGroup().addTo(map);
const $showTurb = document.getElementById("show-turb");
const $showClouds = document.getElementById("show-clouds");
let cruiseFt = null;
let lastPlane = null;

const SEV_COLOUR = { LGT: "#ffee58", "LGT-MOD": "#ffca28", MOD: "#ffa726", "MOD-SEV": "#ef5350",
                     SEV: "#e53935", "SEV-EXTM": "#e040fb", EXTM: "#e040fb" };

function fl(ft) {
  return ft == null ? "?" : `FL${String(Math.round(ft / 100)).padStart(3, "0")}`;
}

function fmtTime(iso) {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "?";
}

// ---------- turbulence ----------

let turbAt = 0;
let turbKey = "";
let turbSeq = 0;

async function loadTurbulence(force = false) {
  if (!$showTurb.checked) return;
  const b = map.getBounds().pad(0.3);
  const box = [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].map((x) => Math.round(x));
  box[0] = Math.max(-90, box[0]); box[2] = Math.min(90, box[2]);
  if (box[3] - box[1] >= 360) { box[1] = -180; box[3] = 180; }
  const key = `${box.join(",")}|${cruiseFt}`;
  if (!force && key === turbKey && Date.now() - turbAt < TURB_REFRESH_MS) return;
  const params = new URLSearchParams({ lat0: box[0], lon0: box[1], lat1: box[2], lon1: box[3] });
  if (cruiseFt != null) params.set("alt", Math.round(cruiseFt));
  const seq = ++turbSeq;
  try {
    const res = await fetch(`/api/turbulence?${params}`);
    const data = await res.json().catch(() => ({ ok: false, error: `server answered ${res.status}` }));
    if (seq !== turbSeq) return;  // a newer request (map moved again) has been sent
    if (!data.ok) throw new Error(data.error);
    turbKey = key;
    turbAt = Date.now();
    drawTurbulence(data);
  } catch (e) {
    console.warn("turbulence layer", e);
  }
}

function drawTurbulence(data) {
  turbLayer.clearLayers();
  for (const a of data.advisories) {
    const col = SEV_COLOUR[a.severity] || "#ffa726";
    L.polygon(a.coords, {
      color: col, weight: 2, opacity: 0.9, fillColor: col,
      fillOpacity: a.current ? 0.18 : 0.07, dashArray: a.current ? null : "6 6",
    }).bindTooltip(
      (a.hazard === "TS"
        ? `<b>${esc(a.source)} thunderstorms</b> <span class="muted">${esc(a.issuer || "")}</span>`
        : `<b>${esc(a.source)} ${esc(a.severity)} turbulence</b> <span class="muted">${esc(a.issuer || "")}</span>`)
      + `<br>${a.base_ft == null ? "SFC" : fl(a.base_ft)} to ${fl(a.top_ft)}`
      + `<br>valid ${fmtTime(a.valid_from)} to ${fmtTime(a.valid_to)}${a.current ? "" : " (forecast)"}`,
      { sticky: true },
    ).addTo(turbLayer);
  }
  for (const p of data.pireps) {
    const col = SEV_COLOUR[p.intensity] || "#ffee58";
    const ageMin = p.time ? Math.round((Date.now() - Date.parse(p.time)) / 60000) : null;
    L.marker([p.lat, p.lon], {
      icon: L.divIcon({
        className: "pirep-icon",
        html: `<svg width="18" height="16" viewBox="0 0 18 16"><path d="M9 1 L17 15 L1 15 Z" fill="${col}" stroke="#111" stroke-width="1.2"/></svg>`,
        iconSize: [18, 16], iconAnchor: [9, 10],
      }),
    }).bindTooltip(
      `<b>PIREP ${esc(p.intensity)}${p.type ? " " + esc(p.type) : ""}</b> at ${fl(p.alt_ft)}`
      + `<br>${esc(p.aircraft)} ${ageMin != null ? `${ageMin} min ago` : ""}<br><span class="raw">${esc(p.raw)}</span>`,
      { direction: "top" },
    ).addTo(turbLayer);
  }
  const $t = document.getElementById("turb-count");
  if ($t) $t.textContent = `${data.advisories.length} areas, ${data.pireps.length} reports near ${fl(data.alt_ft)}`;
}

let moveTimer = null;
map.on("moveend", () => {
  clearTimeout(moveTimer);
  moveTimer = setTimeout(() => loadTurbulence(), 600);
});
setInterval(() => loadTurbulence(true), TURB_REFRESH_MS);
$showTurb.addEventListener("change", () => ($showTurb.checked ? loadTurbulence(true) : turbLayer.clearLayers()));

// ---------- clouds at cruise level ----------

let cloudAt = 0;
let cloudCentre = null;
let cloudData = null;
let cloudSeq = 0;

function cloudCellAt(lat, lon) {
  if (!cloudData) return null;
  const [dlat, dlon] = cloudData.cell_deg;
  let best = null, bd = Infinity;
  for (const c of cloudData.cells) {
    const d = Math.abs(c.lat - lat) / dlat + Math.abs(((c.lon - lon + 540) % 360) - 180) / dlon;
    if (d < bd) { bd = d; best = c; }
  }
  return bd <= 1.5 ? best : null;
}

async function loadClouds(lat, lon, force = false) {
  if (!$showClouds.checked || cruiseFt == null) return;
  const moved = !cloudCentre || Math.abs(cloudCentre[0] - lat) > 1.5 || Math.abs(cloudCentre[1] - lon) > 2.5;
  if (!force && !moved && Date.now() - cloudAt < CLOUD_REFRESH_MS) return;
  cloudAt = Date.now();
  cloudCentre = [lat, lon];
  const seq = ++cloudSeq;
  try {
    const params = new URLSearchParams({ lat: lat.toFixed(2), lon: lon.toFixed(2), alt: Math.round(cruiseFt) });
    const res = await fetch(`/api/clouds?${params}`);
    const data = await res.json().catch(() => ({ ok: false, error: `server answered ${res.status}` }));
    if (seq !== cloudSeq) return;
    if (!data.ok) throw new Error(data.error);
    cloudData = data;
    drawClouds(data);
    updateCloudReadout(lat, lon);
  } catch (e) {
    cloudAt = Date.now() - CLOUD_REFRESH_MS + 60000; // retry in a minute
    const el = document.querySelector('[data-f="clouds"]');
    if (el) el.textContent = "unavailable";
  }
}

function drawClouds(data) {
  cloudLayer.clearLayers();
  if (!$showClouds.checked) return;
  const [dlat, dlon] = data.cell_deg;
  for (const c of data.cells) {
    if (c.cloud == null || c.cloud < 5) continue;
    L.rectangle([[c.lat - dlat / 2, c.lon - dlon / 2], [c.lat + dlat / 2, c.lon + dlon / 2]], {
      stroke: false, fillColor: "#e8f1ff", fillOpacity: 0.08 + 0.5 * (c.cloud / 100), interactive: false,
    }).addTo(cloudLayer);
  }
  const b = L.latLngBounds(data.cells.map((c) => [c.lat, c.lon])).pad(0.05);
  L.rectangle(b, { color: "#cfd8e3", weight: 1, opacity: 0.4, fill: false, dashArray: "3 5", interactive: false })
    .bindTooltip(`Clouds at ${fl(data.alt_ft)} (~${Math.round(data.level_hpa)} hPa), model hour ${fmtTime(data.valid)}`)
    .addTo(cloudLayer);
}

function cloudWords(pct) {
  if (pct == null) return "-";
  const w = pct < 10 ? "clear" : pct < 30 ? "few" : pct < 60 ? "scattered" : pct < 90 ? "broken" : "overcast";
  return `${pct}% (${w})`;
}

function updateCloudReadout(lat, lon) {
  const el = document.querySelector('[data-f="clouds"]');
  const lab = document.querySelector('[data-f="clouds-label"]');
  if (lab && cruiseFt != null) lab.textContent = `Clouds at ${fl(cruiseFt)}`;
  if (!el) return;
  const c = cloudCellAt(lat, lon);
  el.textContent = c ? cloudWords(c.cloud) : "-";
  window.flightHud?.clouds(c ? cloudWords(c.cloud) : "–", cruiseFt != null ? `Clouds at ${fl(cruiseFt)}` : null);
}

$showClouds.addEventListener("change", () => {
  if ($showClouds.checked) {
    if (cloudData) drawClouds(cloudData);
    else if (lastPlane) loadClouds(lastPlane[0], lastPlane[1], true);
  } else {
    cloudLayer.clearLayers();
  }
});

// Called from app.js after every position update.
function onLayersFlightUpdate(flight) {
  if (!flight.onGround && flight.altFt) {
    // Round to 1,000 ft so small altitude wobbles don't refetch everything.
    const alt = Math.round(flight.altFt / 1000) * 1000;
    const altChanged = cruiseFt !== alt;
    cruiseFt = alt;
    if (altChanged) loadTurbulence(true);
  }
  lastPlane = [flight.lat, flight.lon];
  loadClouds(flight.lat, flight.lon);
  updateCloudReadout(flight.lat, flight.lon);
}

loadTurbulence(true);
