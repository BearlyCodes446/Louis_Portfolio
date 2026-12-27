// Flight data providers. Each one takes a query (callsign or ICAO 24-bit hex)
// and resolves to a normalised position object, or null when the aircraft
// isn't visible to that network. Providers are tried in order.
//
// Normalised shape:
//   { hex, callsign, lat, lon, altFt, gsKt, trackDeg, vrateFpm,
//     type, reg, onGround, seenAt (ms epoch), source }

const FT_PER_M = 3.28084;
const KT_PER_MS = 1.94384;

const HEX_RE = /^[0-9a-f]{6}$/i;

// Escape text from feeds before it goes into Leaflet tooltips, which are HTML.
// PIREP text, advisory names, callsigns etc. come from third parties.
function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Radar coverage boxes [south, west, north, east]. Regional sources are only
// queried (and their tiles only drawn) inside these, so a flight over Asia
// doesn't spend requests on US / Canadian servers that have nothing there.
const REGIONS = {
  us: [20, -130, 55, -60],          // NWS / NCEP MRMS CONUS mosaic
  canada: [41, -142, 84, -50],      // ECCC GeoMet radar composite
  northAmerica: [15, -170, 75, -50],
};

function wrapLon(lon) {
  return ((((lon + 180) % 360) + 360) % 360) - 180;
}

function inRegion(lat, lon, box) {
  const [s, w, n, e] = box;
  const x = wrapLon(lon);
  return lat >= s && lat <= n && x >= w && x <= e;
}

// Does a map view (south, west, north, east; west/east may run past +-180)
// overlap a region box?
function viewTouches(view, box) {
  const [s, w, n, e] = view;
  if (n < box[0] || s > box[2]) return false;
  if (e - w >= 360) return true;
  return [-360, 0, 360].some((k) => !(e + k < box[1] || w + k > box[3]));
}

// ...and is it entirely inside the box?
function viewInside(view, box) {
  const [s, w, n, e] = view;
  if (s < box[0] || n > box[2] || e - w >= 360) return false;
  return [-360, 0, 360].some((k) => w + k >= box[1] && e + k <= box[3]);
}

function isHex(q) {
  return HEX_RE.test(q);
}

async function getJson(url, timeoutMs = 10000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { signal: ctrl.signal, cache: "no-store" });
    if (res.status === 429) {
      let after = Number(res.headers.get("Retry-After")) || 0;
      try { after = (await res.json()).retry_after || after; } catch { /* not JSON */ }
      const err = new Error("rate limited");
      err.rateLimited = true;
      err.retryAfterS = after || 300;
      throw err;
    }
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

// adsb.lol serves the readsb "v2" API format.
function fromReadsb(ac, nowMs, source) {
  if (ac == null || ac.lat == null || ac.lon == null) return null;
  const onGround = ac.alt_baro === "ground";
  return {
    hex: (ac.hex || "").toLowerCase(),
    callsign: (ac.flight || "").trim(),
    lat: ac.lat,
    lon: ac.lon,
    altFt: onGround ? 0 : (typeof ac.alt_baro === "number" ? ac.alt_baro : ac.alt_geom ?? null),
    gsKt: ac.gs ?? null,
    trackDeg: ac.track ?? ac.true_heading ?? null,
    vrateFpm: ac.baro_rate ?? ac.geom_rate ?? null,
    type: ac.t || null,
    reg: ac.r || null,
    onGround,
    seenAt: nowMs - (ac.seen_pos ?? ac.seen ?? 0) * 1000,
    source,
  };
}

// The feeds don't send CORS headers, so the browser can only reach them
// through serve.py's /proxy. Detected once; without it, calls go direct
// (works only from a page/extension context that ignores CORS).
let proxyCheck = null;
function hasProxy() {
  if (!proxyCheck) {
    proxyCheck = location.protocol.startsWith("http")
      ? fetch("/proxy/health", { cache: "no-store" }).then((r) => r.ok).catch(() => false)
      : Promise.resolve(false);
  }
  return proxyCheck;
}

async function feedUrl(feed, directBase, path) {
  return (await hasProxy()) ? `/proxy/${feed}/${path}` : `${directBase}/${path}`;
}

function readsbProvider(name, feed, directBase) {
  return {
    name,
    async lookup(q) {
      const path = isHex(q) ? `v2/hex/${q.toLowerCase()}` : `v2/callsign/${q.toUpperCase()}`;
      const data = await getJson(await feedUrl(feed, directBase, path));
      const list = data.ac || [];
      if (!list.length) return null;
      // Prefer the freshest position if several transponders match.
      list.sort((a, b) => (a.seen_pos ?? 99) - (b.seen_pos ?? 99));
      return fromReadsb(list[0], data.now ?? Date.now(), name);
    },
  };
}

// OpenSky REST API. Callsign search has no server-side filter, so we pull all
// states and filter here. That's heavy and OpenSky's allowance is small, so it
// runs last and at most once a minute (minIntervalMs).
const openSkyProvider = {
  name: "OpenSky",
  minIntervalMs: 60 * 1000,
  async lookup(q) {
    const path = isHex(q) ? `api/states/all?icao24=${q.toLowerCase()}` : "api/states/all";
    const data = await getJson(await feedUrl("opensky", "https://opensky-network.org", path), 20000);
    const want = q.toUpperCase();
    const s = (data.states || []).find((st) =>
      isHex(q) ? st[0] === q.toLowerCase() : (st[1] || "").trim().toUpperCase() === want
    );
    if (!s || s[5] == null || s[6] == null) return null;
    const altM = s[7] ?? s[13];
    return {
      hex: s[0],
      callsign: (s[1] || "").trim(),
      lat: s[6],
      lon: s[5],
      altFt: s[8] ? 0 : altM != null ? altM * FT_PER_M : null,
      gsKt: s[9] != null ? s[9] * KT_PER_MS : null,
      trackDeg: s[10],
      vrateFpm: s[11] != null ? s[11] * FT_PER_M * 60 : null,
      type: null,
      reg: null,
      onGround: !!s[8],
      seenAt: (s[3] ?? data.time) * 1000,
      source: "OpenSky",
    };
  },
};

const FLIGHT_PROVIDERS = [
  readsbProvider("adsb.lol", "adsb.lol", "https://api.adsb.lol"),
  // adsb.fi open data: personal, non-commercial use, 1 request/s.
  readsbProvider("adsb.fi", "adsb.fi", "https://opendata.adsb.fi/api"),
  openSkyProvider,
];

// Per-provider pacing: { name: { last, result, query, pausedUntil } }.
const providerState = {};

// Try each provider in turn; return the first hit plus what happened.
// errors: real failures. paused: providers resting after a rate limit, as
// [{name, untilMs}]. A rate-limited provider is skipped until its pause ends
// instead of being asked again on every poll.
async function findFlight(query, providers = FLIGHT_PROVIDERS, nowMs = Date.now()) {
  const errors = [], paused = [];
  for (const p of providers) {
    const st = (providerState[p.name] ||= {});
    if (st.pausedUntil > nowMs) { paused.push({ name: p.name, untilMs: st.pausedUntil }); continue; }
    if (p.minIntervalMs && st.query === query && nowMs - st.last < p.minIntervalMs) {
      if (st.result) return { flight: st.result, errors, paused };
      continue;
    }
    try {
      const hit = await p.lookup(query);
      Object.assign(st, { last: nowMs, query, result: hit });
      if (hit) return { flight: hit, errors, paused };
    } catch (e) {
      if (e.rateLimited) {
        st.pausedUntil = nowMs + e.retryAfterS * 1000;
        paused.push({ name: p.name, untilMs: st.pausedUntil });
      } else {
        errors.push(`${p.name}: ${e.message || e}`);
      }
    }
  }
  return { flight: null, errors, paused, proxied: await hasProxy() };
}

if (typeof module !== "undefined") {
  module.exports = { findFlight, fromReadsb, isHex, hasProxy, esc, FLIGHT_PROVIDERS, providerState,
                     REGIONS, inRegion, viewTouches, viewInside, wrapLon };
}
