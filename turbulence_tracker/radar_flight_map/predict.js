// Predicted path (dashed) and turbulence outlook along it, from serve.py's
// /api/predict, which runs turbulence_tracker.predicted_path.

const PREDICT_REFRESH_MS = 5 * 60 * 1000;
const RADAR_AHEAD_SAMPLES = 8;

const predictLayer = L.layerGroup().addTo(map);
const $predict = document.getElementById("predict");
const $showPredict = document.getElementById("show-predict");
let prediction = null; // { at, callsign, data }
let predicting = false;

function scoreColour(s) {
  if (s >= 5) return "#e040fb";
  if (s >= 3.5) return "#ef5350";
  if (s >= 2) return "#ffa726";
  if (s >= 1) return "#ffee58";
  return "#8bd17c";
}

function levelColour(level) {
  return { smooth: "#8bd17c", light: "#ffee58", moderate: "#ffa726",
           "moderate-severe": "#ef5350", severe: "#e040fb" }[level] || "#9aa5b5";
}

function setP(name, text) {
  const el = $predict.querySelector(`[data-p="${name}"]`);
  if (el) el.textContent = text ?? "-";
}

function setBadge(name, level) {
  const el = $predict.querySelector(`[data-p="${name}"]`);
  el.textContent = level || "-";
  el.style.background = levelColour(level);
}

// Keep longitudes continuous from a reference so Pacific crossings draw
// as one line instead of wrapping across the whole map.
function unwrap(points, refLon) {
  let prev = refLon;
  return points.map(([la, lo]) => {
    while (lo - prev > 180) lo -= 360;
    while (lo - prev < -180) lo += 360;
    prev = lo;
    return [la, lo];
  });
}

function resetPrediction() {
  prediction = null;
  if (typeof clearEstimate === "function") clearEstimate();
  predictLayer.clearLayers();
  $predict.hidden = true;
}

function fmtEta(min) {
  if (min == null) return "";
  if (min < 60) return `${Math.round(min)} min`;
  return `${Math.floor(min / 60)} h ${String(Math.round(min % 60)).padStart(2, "0")} min`;
}

// ---- Hover "magnifier" for the predicted path -------------------------------
// Instead of needing the cursor exactly on a 3 px line, the nearest path
// segment within HOVER_PX screen pixels is picked on every mouse move. That
// stretch of path is redrawn thick, with a dot at the closest point and a card
// showing its ETA, turbulence score, advisories and clouds.
const HOVER_PX = 60;          // how far from the line the cursor may be
const MAGNIFY_SEGS = 2;       // neighbours on each side drawn thick too
let hoverSegs = [];           // [{a, b, s}] in drawing order
const hoverLayer = L.layerGroup().addTo(map);
const hoverCard = L.tooltip({ direction: "top", offset: [0, -14], className: "seg-card", opacity: 1 });
let hoverIdx = -1;

function scoreWord(x) {
  return x >= 5 ? "severe" : x >= 3.5 ? "moderate-severe" : x >= 2 ? "moderate" : x >= 1 ? "light" : "smooth";
}

function segmentCard(s) {
  const rows = [
    `<b>${scoreWord(s.score)}</b> <span class="muted">score ${s.score.toFixed(1)} / 7</span>`,
    `ETA ${s.eta_min != null ? "+" + fmtEta(s.eta_min) : "unknown"}`,
    s.advisories ? `Advisory: ${esc(s.advisories)}` : null,
    s.pirep_score > 0 ? `Pilot reports nearby: ${s.pirep_score.toFixed(1)}` : null,
    s.model_score > 0 ? `Weather model: ${esc(s.model)} (${s.model_score.toFixed(1)})` : null,
    s.cloud_pct != null ? `Cloud at cruise: ${Math.round(s.cloud_pct)}%` : null,
    s.vws != null ? `<span class="muted">Wind shear ${s.vws.toFixed(1)} kt/1000 ft`
      + `${s.cape != null ? `, CAPE ${s.cape} J/kg` : ""}</span>` : null,
  ];
  return rows.filter(Boolean).join("<br>");
}

function clearHover() {
  hoverLayer.clearLayers();
  map.closeTooltip(hoverCard);
  hoverIdx = -1;
}

function nearestSegment(pt, maxPx = HOVER_PX) {
  let best = null;
  for (let i = 0; i < hoverSegs.length; i++) {
    const { a, b } = hoverSegs[i];
    const pa = map.latLngToContainerPoint(a), pb = map.latLngToContainerPoint(b);
    const d = L.LineUtil.pointToSegmentDistance(pt, pa, pb);
    if (d <= maxPx && (!best || d < best.d)) best = { i, d, pa, pb };
  }
  return best;
}

const TAP_PX = 44;            // touch: a fingertip is less precise than a cursor

function showSegmentAt(pt, maxPx) {
  if (!hoverSegs.length || !map.hasLayer(predictLayer)) return false;
  const hit = nearestSegment(pt, maxPx);
  if (!hit) { if (hoverIdx !== -1) clearHover(); return false; }
  const snapPt = L.LineUtil.closestPointOnSegment(pt, hit.pa, hit.pb);
  const snap = map.containerPointToLatLng(snapPt);
  const seg = hoverSegs[hit.i];
  if (hit.i !== hoverIdx) {
    hoverIdx = hit.i;
    hoverLayer.clearLayers();
    const lo = Math.max(0, hit.i - MAGNIFY_SEGS), hi = Math.min(hoverSegs.length - 1, hit.i + MAGNIFY_SEGS);
    for (let k = lo; k <= hi; k++) {
      const g = hoverSegs[k];
      L.polyline([g.a, g.b], {
        color: scoreColour(g.s.score), weight: k === hit.i ? 12 : 8, opacity: k === hit.i ? 1 : 0.8,
        lineCap: "round", interactive: false,
      }).addTo(hoverLayer);
    }
    hoverCard.setContent(segmentCard(seg.s));
  }
  hoverLayer.eachLayer((l) => { if (l instanceof L.CircleMarker) hoverLayer.removeLayer(l); });
  L.circleMarker(snap, { radius: 6, color: "#fff", weight: 2, fillColor: scoreColour(seg.s.score),
                         fillOpacity: 1, interactive: false }).addTo(hoverLayer);
  hoverCard.setLatLng(snap);
  if (!map.hasLayer(hoverCard)) hoverCard.addTo(map);
  return true;
}

// Mouse: follow the cursor. Touch (phones, iPads): tap near the path to pin a
// segment's card; tap elsewhere to clear it. Clicks do the same with a mouse.
let lastTouch = 0;
map.getContainer().addEventListener("touchstart", () => { lastTouch = Date.now(); }, { passive: true });
map.on("mousemove", (e) => {
  if (Date.now() - lastTouch < 800) return;  // emulated mouse event after a tap
  showSegmentAt(e.containerPoint, HOVER_PX);
});
map.on("click", (e) => {
  const touch = Date.now() - lastTouch < 800;
  if (!showSegmentAt(e.containerPoint, touch ? HOVER_PX : TAP_PX)) clearHover();
});
map.on("zoomstart", clearHover);
map.on("mouseout movestart", () => { if (Date.now() - lastTouch > 800) clearHover(); });


function drawPrediction(data, refLon) {
  predictLayer.clearLayers();
  hoverSegs = [];
  clearHover();
  if (!$showPredict.checked) return;

  if (data.flown?.length > 1) {
    L.polyline(unwrap(data.flown, refLon), { color: "#ffffff", weight: 1.5, opacity: 0.5 })
      .bindTooltip("Flown so far today", { sticky: true }).addTo(predictLayer);
  }

  for (const h of data.history || []) {
    L.polyline(unwrap(h.path, refLon), {
      color: "#9aa5b5", weight: 1.5, opacity: 0.45, dashArray: "2 6", interactive: true,
    }).bindTooltip(`${esc(data.callsign || query)} on ${esc(h.date)} (${esc(h.icao24.toUpperCase())})`, { sticky: true })
      .addTo(predictLayer);
  }

  const horizon = data.summary?.horizon_min ?? 60;
  let prev = refLon;
  let horizonMark = null;
  for (const s of data.segments) {
    const [a, b] = unwrap([s.start, s.end], prev);
    prev = b[1];
    const soon = s.eta_min != null && s.eta_min <= horizon;
    L.polyline([a, b], {
      color: scoreColour(s.score), weight: soon ? 4.5 : 3, opacity: soon ? 0.95 : 0.75,
      dashArray: "10 8", lineCap: "butt", interactive: false,
    }).addTo(predictLayer);
    hoverSegs.push({ a: L.latLng(a), b: L.latLng(b), s });
    if (!horizonMark && s.eta_min != null && s.eta_min >= horizon) horizonMark = a;
  }
  if (horizonMark) {
    L.circleMarker(horizonMark, { radius: 4, color: "#fff", weight: 1.5, fillColor: "#111", fillOpacity: 1 })
      .bindTooltip(`+${horizon} min`, { permanent: true, direction: "right", className: "eta-label" })
      .addTo(predictLayer);
  }
  const dest = data.route?.destination;
  if (dest) {
    const [[la, lo]] = unwrap([[dest.lat, dest.lon]], prev);
    L.circleMarker([la, lo], { radius: 4, color: "#fff", weight: 1.5, fillColor: "#2f7cf6", fillOpacity: 1 })
      .bindTooltip(esc(dest.iata || dest.icao), { permanent: true, direction: "right", className: "eta-label" })
      .addTo(predictLayer);
  }
}

function callsign(data) {
  return data.callsign || query;
}

function renderOutlook(data) {
  $predict.hidden = false;
  window.flightHud?.outlook(data);
  const m = data.method || {};
  const route = data.route?.origin && data.route?.destination
    ? `${data.route.origin.iata || data.route.origin.icao} → ${data.route.destination.iata || data.route.destination.icao}. ` : "";
  const hint = data.notes?.find((n) => n.includes("OPENSKY_CLIENT_ID"))
    ? " Past-flight history needs a free OpenSky API client (see README)."
    : data.notes?.find((n) => n.includes("rate limit"))
      ? " OpenSky is rate-limiting requests, so past flights weren't checked this time." : "";
  if (m.estimated) {
    const e = m.estimated;
    setP("method", `No live position: ${callsign(data)} was last seen ${fmtEta((Date.now() - e.lastSeen) / 60000)} ago`
      + ` (${e.source}), most likely because it's beyond the last ground receiver, e.g. over the ocean. The yellow`
      + ` dashed plane is an estimate: ${Math.round(e.movedNm).toLocaleString()} nm along the predicted path at its`
      + ` last ground speed (${Math.round(e.gsKt)} kt). ${route}The outlook below starts from that estimate.${hint}`);
  } else if (m.planned) {
    setP("method", `Not airborne or not in receiver range, so this is the whole route${m.kind === "history"
      ? `, following this flight's most recent track (${m.date}, ${m.icao24.toUpperCase()})`
      : " as a great circle"}. ${route}Turbulence is checked for today's conditions, timed as if it left now.${hint}`);
  } else {
    setP("method", m.kind === "history"
      ? `${route}Follows this flight's ${m.date} track (${m.icao24.toUpperCase()}), which passed ${m.miss_nm} nm from here. ${m.flights_found} past flights found.`
      : `${route}No usable past track, so this is the great circle to the destination.${hint}`);
  }
  setP("next-label", m.planned ? "First hour" : "Next hour");

  const n = data.summary.next, r = data.summary.rest;
  setBadge("next-level", n.level);
  setP("next-detail", n.segments
    ? `${Math.round(n.nm)} nm ${m.planned ? "after take-off" : "ahead"}, worst ${n.max.toFixed(1)}/7` + (n.worst && n.max > 0 ? ` in ${fmtEta(n.worst.eta_min)}` : "")
      + (n.worst?.advisories || n.worst?.model ? ` (${n.worst.advisories || n.worst.model})` : "")
    : "no ground speed, can't time the path");
  setBadge("rest-level", r.level);
  setP("rest-detail", r.segments
    ? `${Math.round(r.nm)} nm, worst-5% avg ${r.es.toFixed(1)}/7, ${(100 * (r.share_moderate_plus || 0)).toFixed(0)}% moderate+`
    : "-");
  const adv = data.advisories_on_path || [];
  setP("advisories", adv.length ? `On path: ${adv.join(", ")}` :
    `No advisories or model turbulence on the path (${data.inputs.advisories} advisories active`
    + `${data.inputs.pireps ? `, ${data.inputs.pireps} PIREPs` : ""} checked).`);
  setP("age", `· ${new Date(data.generated).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`);
}

// Radar reflectivity sampled along the next hour of the predicted path.
async function radarAhead(data) {
  const horizon = data.summary?.horizon_min ?? 60;
  const soon = data.segments.filter((s) => s.eta_min != null && s.eta_min <= horizon);
  if (!soon.length) return setP("radar-ahead", "-");
  const step = Math.max(1, Math.ceil(soon.length / RADAR_AHEAD_SAMPLES));
  const picks = soon.filter((_, i) => i % step === 0);
  const at = (s, box) => inRegion(s.start[0], s.start[1], box);
  const usPicks = picks.filter((s) => at(s, REGIONS.us));
  const caPicks = picks.filter((s) => at(s, REGIONS.canada));

  if (!usPicks.length && !caPicks.length) {
    // No point radar outside North America: summarise the weather model
    // along the same stretch instead (cloud at cruise, convection).
    const clouds = soon.map((s) => s.cloud_pct).filter((x) => x != null);
    const capes = soon.map((s) => s.cape).filter((x) => x != null);
    if (!clouds.length) return setP("radar-ahead", "no radar readout here (US/Canada only)");
    const cMax = Math.max(...clouds), capeMax = capes.length ? Math.max(...capes) : 0;
    return setP("radar-ahead", `model: up to ${Math.round(cMax)}% cloud at cruise`
      + (capeMax >= 500 ? `, storm energy ${capeMax} J/kg` : ""));
  }

  const vals = await Promise.all(usPicks.map(async (s) => {
    try {
      return { s, v: await radarValueAt(s.start[0], s.start[1]) };
    } catch {
      return { s, v: undefined };
    }
  }));
  const ok = vals.filter((x) => x.v !== undefined);
  if (!ok.length || ok.every((x) => x.v == null)) {
    // Outside NWS coverage: try Canadian radar along the same points.
    const ca = await Promise.all(caPicks.map(async (s) => {
      try { return { s, c: await canadaRadarAt(s.start[0], s.start[1]) }; } catch { return { s, c: undefined }; }
    }));
    const hits = ca.filter((x) => x.c);
    if (hits.length) {
      const w = hits.reduce((a, b) => (b.c.value > a.c.value ? b : a));
      return setP("radar-ahead", `${w.c.kind} ${w.c.value} ${w.c.unit} in ${fmtEta(w.s.eta_min)} (Canada radar)`);
    }
    if (ca.some((x) => x.c === null) || ok.length) return setP("radar-ahead", "no echoes on the next hour of path");
    return setP("radar-ahead", "no radar coverage on the next hour of path");
  }
  const best = ok.reduce((a, b) => ((b.v ?? -99) > (a.v ?? -99) ? b : a));
  setP("radar-ahead", best.v == null ? "no echoes on the next hour of path"
    : `max ${describeDbz(best.v)} in ${fmtEta(best.s.eta_min)}`);
}

async function onFlightUpdate(flight, pos) {
  if (flight.onGround) return onFlightMissing((flight.callsign || query).trim(), null);
  clearEstimate();
  const stale = !prediction || prediction.callsign !== query || prediction.data?.method?.planned || prediction.estimated
    || Date.now() - prediction.at > PREDICT_REFRESH_MS;
  if (prediction && !stale) return;
  if (predicting) return;
  predicting = true;
  try {
    const params = new URLSearchParams({
      callsign: (flight.callsign || query).trim(), lat: flight.lat.toFixed(4), lon: flight.lon.toFixed(4),
      alt: Math.round(flight.altFt ?? 35000), gs: Math.round(flight.gsKt ?? 0), hex: flight.hex,
    });
    for (const k of ["origin", "dest"]) {
      const v = pageParams.get(k);
      if (v) params.set(k, v);
    }
    const res = await fetch(`/api/predict?${params}`, { cache: "no-store" });
    const data = await res.json().catch(() => ({ ok: false, error: `server answered ${res.status}` }));
    if (!data.ok) {
      const why = [data.error, ...(data.notes || [])].filter(Boolean).join("; ");
      throw new Error(why || `server answered ${res.status}`);
    }
    prediction = { at: Date.now(), callsign: query, data, refLon: pos[1] };
    drawPrediction(data, pos[1]);
    renderOutlook(data);
    radarAhead(data);
  } catch (e) {
    $predict.hidden = false;
    setP("method", `Predicted path unavailable: ${e.message || e}`);
    prediction = { at: Date.now() - PREDICT_REFRESH_MS + 60000, callsign: query, data: null }; // retry in 1 min
  } finally {
    predicting = false;
  }
}

async function fetchPredict(fields) {
  const params = new URLSearchParams(fields);
  for (const k of ["origin", "dest"]) {
    const v = pageParams.get(k);
    if (v) params.set(k, v);
  }
  const res = await fetch(`/api/predict?${params}`, { cache: "no-store" });
  const data = await res.json().catch(() => ({ ok: false, error: `server answered ${res.status}` }));
  if (!data.ok) throw new Error([data.error, ...(data.notes || [])].filter(Boolean).join("; "));
  return data;
}

// ---------- no live position ----------
//
// Two fallbacks, best first:
// 1. Estimated position: we saw the aircraft airborne within the last
//    ESTIMATE_MAX_MS (e.g. before it flew beyond the last ground receiver over
//    the ocean). Predict its path from that last fix, then move it along that
//    path at its last ground speed for the time since. Marked "estimated" on
//    the map, the panel and the bottom bar, with an uncertainty ring.
// 2. Planned route: no recent fix. Show the whole route, timed as if it left now.

const ESTIMATE_MAX_MS = 20 * 3600 * 1000;
const estLayer = L.layerGroup().addTo(map);
let estBase = null;      // { key, path, route } predicted from the last fix
let estFitFor = null;
let plannedFitFor = null;

function nmBetween(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180, a = Math.sin((lat2 - lat1) * r / 2) ** 2
    + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2;
  return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(a)));
}

function bearingDeg(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180, y = Math.sin((lon2 - lon1) * r) * Math.cos(lat2 * r);
  const x = Math.cos(lat1 * r) * Math.sin(lat2 * r) - Math.sin(lat1 * r) * Math.cos(lat2 * r) * Math.cos((lon2 - lon1) * r);
  return (Math.atan2(y, x) / r + 360) % 360;
}

// Point `dist` nm along a [[lat, lon], ...] path (longitudes unwrapped first).
function walkPath(path, dist) {
  const p = unwrap(path, path[0][1]);
  let left = dist;
  for (let i = 1; i < p.length; i++) {
    const [a, b] = [p[i - 1], p[i]];
    const d = nmBetween(a[0], a[1], b[0], b[1]);
    if (d >= left && d > 0) {
      const f = left / d;
      return { lat: a[0] + f * (b[0] - a[0]), lon: a[1] + f * (b[1] - a[1]),
               trackDeg: bearingDeg(a[0], a[1], b[0], b[1]), arrived: false };
    }
    left -= d;
  }
  const n = p.length;
  return { lat: p[n - 1][0], lon: p[n - 1][1], arrived: true,
           trackDeg: n > 1 ? bearingDeg(p[n - 2][0], p[n - 2][1], p[n - 1][0], p[n - 1][1]) : 0 };
}

function estimateIcon(trackDeg) {
  const svg = `
    <svg width="38" height="38" viewBox="0 0 24 24" style="transform: rotate(${trackDeg ?? 0}deg)">
      <path fill="rgba(255,213,79,.25)" stroke="#ffd54f" stroke-width="1" stroke-dasharray="1.6 1.2"
        d="M12 2c.8 0 1.3.9 1.3 2v5.2l7.7 4.6v2l-7.7-2.4v4.6l2.2 1.7V21L12 20l-3.5 1v-1.3l2.2-1.7v-4.6L3 15.8v-2l7.7-4.6V4c0-1.1.5-2 1.3-2z"/>
    </svg>`;
  return L.divIcon({ className: "plane-icon est", html: svg, iconSize: [38, 38], iconAnchor: [19, 19] });
}

function clearEstimate() {
  estLayer.clearLayers();
  estBase = null;
}

async function onFlightMissing(callsign, seen) {
  const canEstimate = seen && !seen.onGround && (seen.gsKt ?? 0) > 150
    && Date.now() - seen.seenAt < ESTIMATE_MAX_MS;
  if (canEstimate) {
    try {
      return await estimateFlight(callsign, seen);
    } catch (e) {
      console.warn("position estimate failed:", e);
      clearEstimate();
    }
  } else {
    clearEstimate();
  }
  return plannedOutlook(callsign);
}

// The page's own last fix is only as recent as the last time this page was
// open. OpenSky's track for the aircraft can know a later point (e.g. its last
// receiver contact before the ocean), so ask once per aircraft every 10 min.
const refined = {};   // hex -> { at, fix }
function plausibleSpeed(kt) {
  return kt != null && kt >= 200 && kt <= 700 ? kt : null;  // two noisy points can give silly speeds
}

async function refineFix(seen) {
  if (!seen.hex) return seen;
  const r = refined[seen.hex];
  if (r && Date.now() - r.at < 10 * 60 * 1000) return r.fix && r.fix.seenAt > seen.seenAt ? r.fix : seen;
  refined[seen.hex] = { at: Date.now(), fix: null };
  try {
    const res = await fetch(`/proxy/opensky/api/tracks/all?icao24=${seen.hex}&time=0`, { cache: "no-store" });
    if (!res.ok) return seen;
    const t = await res.json();
    const pts = (t.path || []).filter((p) => p[1] != null && p[2] != null);
    if (pts.length < 2) return seen;
    const b = pts[pts.length - 1];
    const a = pts.findLast((p) => b[0] - p[0] >= 120) || pts[pts.length - 2];
    const hours = (b[0] - a[0]) / 3600;
    const fix = { ...seen, lat: b[1], lon: b[2], altFt: b[3] != null ? b[3] * 3.28084 : seen.altFt,
                  gsKt: plausibleSpeed(hours > 0 ? nmBetween(a[1], a[2], b[1], b[2]) / hours : null) ?? seen.gsKt,
                  trackDeg: b[4] ?? seen.trackDeg, onGround: !!b[5], seenAt: b[0] * 1000,
                  source: "OpenSky track" };
    refined[seen.hex].fix = fix;
    return fix.seenAt > seen.seenAt ? fix : seen;
  } catch {
    return seen;
  }
}

async function estimateFlight(callsign, seen) {
  seen = await refineFix(seen);
  if (seen.onGround) throw new Error("last OpenSky point is on the ground");
  const key = `${callsign}:${seen.seenAt}`;
  if (!estBase || estBase.key !== key) {
    if (predicting) return;
    predicting = true;
    try {
      const base = await fetchPredict({ callsign, lat: seen.lat.toFixed(4), lon: seen.lon.toFixed(4),
                                        alt: Math.round(seen.altFt ?? 35000), gs: Math.round(seen.gsKt) });
      estBase = { key, path: base.path, route: base.route, method: base.method };
    } finally {
      predicting = false;
    }
  }
  const elapsedMin = (Date.now() - seen.seenAt) / 60000;
  const movedNm = seen.gsKt * elapsedMin / 60;
  const est = walkPath(estBase.path, movedNm);
  const info = { ...seen, lat: est.lat, lon: est.lon, trackDeg: est.trackDeg, arrived: est.arrived,
                 movedNm, elapsedMin, lastFix: seen, route: estBase.route };

  // Marker + uncertainty ring (grows ~8% of the distance dead-reckoned, min 15 nm).
  estLayer.clearLayers();
  const radiusNm = Math.max(15, 0.08 * movedNm);
  const pos = unwrap([[est.lat, est.lon]], map.getCenter().lng)[0];
  L.circle(pos, { radius: radiusNm * 1852, color: "#ffd54f", weight: 1, opacity: 0.6, dashArray: "4 6",
                  fillColor: "#ffd54f", fillOpacity: 0.06, interactive: false }).addTo(estLayer);
  L.marker(pos, { icon: estimateIcon(est.trackDeg), zIndexOffset: 900 })
    .bindTooltip(est.arrived
      ? `Estimated: probably landed at ${esc(estBase.route?.destination?.iata || "the destination")}`
      : `Estimated position (no live data)<br>${Math.round(movedNm).toLocaleString()} nm along the predicted path since the last fix, `
        + `${fmtEta(elapsedMin)} ago, at ${Math.round(seen.gsKt)} kt<br>±${Math.round(radiusNm)} nm`,
      { direction: "top", offset: [0, -16] })
    .addTo(estLayer);
  window.flightHud?.estimated(info);
  if (typeof onLayersFlightUpdate === "function") onLayersFlightUpdate(info);  // clouds/turbulence at the estimate
  if (estFitFor !== key) {
    estFitFor = key;
    map.setView(pos, Math.min(map.getZoom(), 5));
  }

  // Outlook from the estimated position, refreshed every PREDICT_REFRESH_MS.
  const fresh = prediction?.estimated && prediction.callsign === callsign && Date.now() - prediction.at < PREDICT_REFRESH_MS;
  if (fresh || predicting || est.arrived) return;
  predicting = true;
  try {
    const data = await fetchPredict({ callsign, lat: est.lat.toFixed(4), lon: est.lon.toFixed(4),
                                      alt: Math.round(seen.altFt ?? 35000), gs: Math.round(seen.gsKt) });
    data.method = { ...data.method, estimated: { lastSeen: seen.seenAt, movedNm, gsKt: seen.gsKt, source: seen.source } };
    prediction = { at: Date.now(), callsign, data, refLon: pos[1], estimated: true };
    drawPrediction(data, pos[1]);
    renderOutlook(data);
    radarAhead(data);
  } finally {
    predicting = false;
  }
}

async function plannedOutlook(callsign) {
  const fresh = prediction && !prediction.estimated && prediction.callsign === callsign
    && Date.now() - prediction.at < PREDICT_REFRESH_MS;
  if (fresh || predicting) return;
  predicting = true;
  try {
    const data = await fetchPredict({ callsign, alt: 35000 });
    const refLon = data.path?.[0]?.[1] ?? map.getCenter().lng;
    prediction = { at: Date.now(), callsign, data, refLon };
    drawPrediction(data, refLon);
    renderOutlook(data);
    radarAhead(data);
    if (plannedFitFor !== callsign && data.path?.length > 1) {
      plannedFitFor = callsign;
      map.fitBounds(L.latLngBounds(unwrap(data.path, refLon)), { padding: [30, 30], maxZoom: 6 });
    }
  } catch (e) {
    $predict.hidden = false;
    setP("method", `Route outlook unavailable: ${e.message || e}`);
    prediction = { at: Date.now() - PREDICT_REFRESH_MS + 60000, callsign, data: null };
  } finally {
    predicting = false;
  }
}

$showPredict.addEventListener("change", () => {
  if (prediction?.data) drawPrediction(prediction.data, prediction.refLon);
  else predictLayer.clearLayers();
});
