// Flight-tracker chrome: the always-visible bottom bar (callsign, route
// progress, status, altitude, speed, heading, turbulence, clouds) and the
// foldable side panel. Other scripts push data in through window.hud.

(function () {
  const $hud = document.getElementById("hud");
  const $panel = document.getElementById("panel");
  const $fold = document.getElementById("panel-fold");
  const $open = document.getElementById("panel-open");
  // Small screens start with the panel folded so the map is usable; the
  // choice is remembered separately for small and large screens.
  const small = window.matchMedia("(max-width: 900px)");
  const panelKey = () => `rfm-panel-folded-${small.matches ? "small" : "large"}`;

  // ---------- foldable panel ----------
  function setFolded(folded) {
    document.body.classList.toggle("panel-folded", folded);
    $panel.setAttribute("aria-hidden", folded ? "true" : "false");
    $open.hidden = !folded;
    try { localStorage.setItem(panelKey(), folded ? "1" : "0"); } catch { /* private mode */ }
    setTimeout(() => map.invalidateSize(), 220);
  }
  $fold.addEventListener("click", () => setFolded(true));
  $open.addEventListener("click", () => setFolded(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "p" && !e.ctrlKey && !e.metaKey && !e.altKey && !/INPUT|TEXTAREA/.test(e.target.tagName)) {
      setFolded(!document.body.classList.contains("panel-folded"));
    }
  });
  function initialFold() {
    let v = null;
    try { v = localStorage.getItem(panelKey()); } catch { /* ignore */ }
    return v == null ? small.matches : v === "1";
  }
  setFolded(initialFold());
  small.addEventListener("change", () => setFolded(initialFold()));
  // Phone: tapping the map closes the sheet so it isn't in the way.
  map.on("click", () => {
    if (window.matchMedia("(max-width: 600px)").matches && !document.body.classList.contains("panel-folded")) setFolded(true);
  });

  // Remember which panel sections are open.
  for (const d of $panel.querySelectorAll("details[data-key]")) {
    const k = `rfm-sec-${d.dataset.key}`;
    try { const v = localStorage.getItem(k); if (v != null) d.open = v === "1"; } catch { /* ignore */ }
    d.addEventListener("toggle", () => { try { localStorage.setItem(k, d.open ? "1" : "0"); } catch { /* ignore */ } });
  }

  // Long status messages are clamped to three lines; click to expand.
  const $status = document.getElementById("status");
  $status.addEventListener("click", () => $status.classList.toggle("expanded"));

  // ---------- bottom bar ----------
  const el = (k) => $hud.querySelector(`[data-h="${k}"]`);
  const set = (k, v) => { const e = el(k); if (e) e.textContent = v ?? "–"; };
  let route = null;      // {origin, destination}
  let lastFlight = null;
  let lastSeenAt = null;

  function nm(lat1, lon1, lat2, lon2) {
    const r = Math.PI / 180, a = Math.sin((lat2 - lat1) * r / 2) ** 2
      + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2;
    return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function setStatusPill(kind, text) {
    const p = el("status");
    p.className = `pill ${kind}`;
    p.textContent = text;
  }

  function drawRoute() {
    const o = route?.origin, d = route?.destination;
    set("from", o ? (o.iata || o.icao) : "–");
    set("to", d ? (d.iata || d.icao) : "–");
    el("from").title = o?.name || "";
    el("to").title = d?.name || "";
    let frac = null, left = null;
    if (o && d && lastFlight && !lastFlight.onGround) {
      const done = nm(o.lat, o.lon, lastFlight.lat, lastFlight.lon);
      const togo = nm(lastFlight.lat, lastFlight.lon, d.lat, d.lon);
      frac = done / Math.max(1, done + togo);
      left = togo;
    }
    el("progress").style.width = frac == null ? "0%" : `${(100 * frac).toFixed(1)}%`;
    el("plane").style.left = frac == null ? "0%" : `${(100 * frac).toFixed(1)}%`;
    el("plane").hidden = frac == null;
    set("route-note", left == null ? "" : `${Math.round(left).toLocaleString()} nm to go`
      + (lastFlight.gsKt > 100 ? ` · ~${fmtDuration(left / lastFlight.gsKt * 60)}` : ""));
  }

  function fmtDuration(min) {
    const h = Math.floor(min / 60), m = Math.round(min % 60);
    return h ? `${h} h ${String(m).padStart(2, "0")} m` : `${m} min`;
  }

  function tick() {
    if (lastSeenAt == null) return set("updated", "–");
    const s = Math.round((Date.now() - lastSeenAt) / 1000);
    const m = Math.round(s / 60);
    set("updated", s < 90 ? `${s}s ago` : m < 60 ? `${m} min ago` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} m ago`);
  }
  setInterval(tick, 1000);

  window.flightHud = {
    searching(q) {
      lastFlight = null; route = null; lastSeenAt = null;
      set("callsign", q); set("aircraft", "");
      setStatusPill("wait", "Searching");
      for (const k of ["alt-fl"]) set(k, "");
      for (const k of ["alt", "vrate", "speed", "heading", "turb", "clouds", "radar"]) set(k, "–");
      el("turb").className = "badge";
      drawRoute(); tick();
    },
    missing(q, seen) {
      set("callsign", q);
      setStatusPill("off", "Not visible");
      el("status").title = "";
      if (seen) {
        lastSeenAt = seen.seenAt;
        set("aircraft", ["last seen " + new Date(seen.seenAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
                         seen.type].filter(Boolean).join(" · "));
        tick();
      } else {
        set("aircraft", "not on any ADS-B feed");
      }
      for (const k of ["alt", "vrate", "speed", "heading", "radar"]) set(k, "–");
      lastFlight = null;
      drawRoute();
    },
    flight(f) {
      lastFlight = f; lastSeenAt = f.seenAt;
      set("callsign", f.callsign || f.hex.toUpperCase());
      set("aircraft", [f.type, f.reg].filter(Boolean).join(" · "));
      const v = f.vrateFpm ?? 0;
      if (f.onGround) setStatusPill("ground", "On ground");
      else if (v > 500) setStatusPill("air", "Climbing");
      else if (v < -500) setStatusPill("air", "Descending");
      else setStatusPill("air", "En route");
      set("alt", f.onGround ? "GND" : f.altFt == null ? "–" : Math.round(f.altFt).toLocaleString());
      set("alt-fl", f.onGround || f.altFt == null ? "" : `FL${String(Math.round(f.altFt / 100)).padStart(3, "0")}`);
      set("vrate", Math.abs(v) < 100 ? "level" : `${v > 0 ? "▲" : "▼"} ${Math.abs(Math.round(v)).toLocaleString()} ft/min`);
      set("speed", f.gsKt == null ? "–" : Math.round(f.gsKt).toLocaleString());
      set("heading", f.trackDeg == null ? "–" : `${String(Math.round(f.trackDeg) % 360).padStart(3, "0")}°`);
      el("heading-arrow").style.transform = `rotate(${f.trackDeg ?? 0}deg)`;
      drawRoute(); tick();
    },
    estimated(e) {
      lastFlight = e; lastSeenAt = e.lastFix.seenAt;
      set("callsign", e.callsign || "?");
      set("aircraft", `last live fix ${new Date(e.lastFix.seenAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`);
      setStatusPill("est", e.arrived ? "Probably landed" : "Estimated");
      el("status").title = "No live ADS-B position; dead-reckoned along the predicted path";
      set("alt", e.altFt == null ? "–" : `~${(Math.round(e.altFt / 100) * 100).toLocaleString()}`);
      set("alt-fl", "last known");
      set("vrate", "no live data");
      set("speed", e.gsKt == null ? "–" : `~${Math.round(e.gsKt)}`);
      set("heading", e.trackDeg == null ? "–" : `~${String(Math.round(e.trackDeg) % 360).padStart(3, "0")}°`);
      el("heading-arrow").style.transform = `rotate(${e.trackDeg ?? 0}deg)`;
      if (e.route) route = e.route;
      drawRoute(); tick();
    },
    outlook(data) {
      if (data?.route) { route = data.route; drawRoute(); }
      const n = data?.summary?.next;
      const t = el("turb");
      t.textContent = n?.level || "–";
      t.className = "badge";
      if (n?.level) t.style.background = levelColour(n.level);
      set("turb-label", data?.method?.planned ? "Turbulence, first hour" : "Turbulence, next hour");
    },
    clouds(text, label) { set("clouds", text); if (label) set("clouds-label", label); },
    radar(text) { set("radar", text); },
  };
  // app.js starts tracking before this script loads.
  if (typeof query !== "undefined" && query) window.flightHud.searching(query);
})();
