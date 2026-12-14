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
    s.advisories ? `Advisory: ${s.advisories}` : null,
    s.pirep_score > 0 ? `Pilot reports nearby: ${s.pirep_score.toFixed(1)}` : null,
    s.cloud_pct != null ? `Cloud at cruise: ${Math.round(s.cloud_pct)}%` : null,
  ];
  return rows.filter(Boolean).join("<br>");
}

function clearHover() {
  hoverLayer.clearLayers();
  map.closeTooltip(hoverCard);
  hoverIdx = -1;
}

function nearestSegment(pt) {
  let best = null;
  for (let i = 0; i < hoverSegs.length; i++) {
    const { a, b } = hoverSegs[i];
    const pa = map.latLngToContainerPoint(a), pb = map.latLngToContainerPoint(b);
    const d = L.LineUtil.pointToSegmentDistance(pt, pa, pb);
    if (d <= HOVER_PX && (!best || d < best.d)) best = { i, d, pa, pb };
  }
  return best;
}

map.on("mousemove", (e) => {
  if (!hoverSegs.length || !map.hasLayer(predictLayer)) return;
  const hit = nearestSegment(e.containerPoint);
  if (!hit) { if (hoverIdx !== -1) clearHover(); return; }
  const snapPt = L.LineUtil.closestPointOnSegment(e.containerPoint, hit.pa, hit.pb);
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
});
map.on("mouseout zoomstart movestart", clearHover);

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
    }).bindTooltip(`KAL past flight ${h.date} (${h.icao24.toUpperCase()})`, { sticky: true })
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
      .bindTooltip(dest.iata || dest.icao, { permanent: true, direction: "right", className: "eta-label" })
      .addTo(predictLayer);
  }
}

function renderOutlook(data) {
  $predict.hidden = false;
  const m = data.method || {};
  const route = data.route?.origin && data.route?.destination
    ? `${data.route.origin.iata || data.route.origin.icao} → ${data.route.destination.iata || data.route.destination.icao}. ` : "";
  const hint = data.notes?.find((n) => n.includes("OPENSKY_CLIENT_ID"))
    ? " Past-flight history needs a free OpenSky API client (see README)."
    : data.notes?.find((n) => n.includes("rate limit"))
      ? " OpenSky is rate-limiting requests, so past flights weren't checked this time." : "";
  if (m.planned) {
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
      + (n.worst?.advisories ? ` (${n.worst.advisories})` : "")
    : "no ground speed, can't time the path");
  setBadge("rest-level", r.level);
  setP("rest-detail", r.segments
    ? `${Math.round(r.nm)} nm, worst-5% avg ${r.es.toFixed(1)}/7, ${(100 * (r.share_moderate_plus || 0)).toFixed(0)}% moderate+`
    : "-");
  const adv = data.advisories_on_path || [];
  setP("advisories", adv.length ? `Advisories on path: ${adv.join(", ")}` :
    `No turbulence advisories on the path (${data.inputs.advisories} active, ${data.inputs.pireps} PIREPs checked).`);
  setP("age", `· ${new Date(data.generated).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`);
}

// Radar reflectivity sampled along the next hour of the predicted path.
async function radarAhead(data) {
  const horizon = data.summary?.horizon_min ?? 60;
  const soon = data.segments.filter((s) => s.eta_min != null && s.eta_min <= horizon);
  if (!soon.length) return setP("radar-ahead", "-");
  const step = Math.max(1, Math.ceil(soon.length / RADAR_AHEAD_SAMPLES));
  const picks = soon.filter((_, i) => i % step === 0);
  const vals = await Promise.all(picks.map(async (s) => {
    try {
      return { s, v: await radarValueAt(s.start[0], s.start[1]) };
    } catch {
      return { s, v: undefined };
    }
  }));
  const ok = vals.filter((x) => x.v !== undefined);
  if (!ok.length || ok.every((x) => x.v == null)) {
    // Outside NWS coverage: try Canadian radar along the same points.
    const ca = await Promise.all(picks.map(async (s) => {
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
  if (flight.onGround) return onFlightMissing((flight.callsign || query).trim());
  const stale = !prediction || prediction.callsign !== query || prediction.data?.method?.planned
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

// The aircraft isn't on any feed: show the planned route instead, so the page
// still answers "is this route bumpy right now?". Fits the map to it once.
let plannedFitFor = null;
async function onFlightMissing(callsign) {
  const fresh = prediction && prediction.callsign === callsign && Date.now() - prediction.at < PREDICT_REFRESH_MS;
  if (fresh || predicting) return;
  predicting = true;
  try {
    const params = new URLSearchParams({ callsign, alt: 35000 });
    for (const k of ["origin", "dest"]) {
      const v = pageParams.get(k);
      if (v) params.set(k, v);
    }
    const res = await fetch(`/api/predict?${params}`, { cache: "no-store" });
    const data = await res.json().catch(() => ({ ok: false, error: `server answered ${res.status}` }));
    if (!data.ok) throw new Error([data.error, ...(data.notes || [])].filter(Boolean).join("; "));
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
