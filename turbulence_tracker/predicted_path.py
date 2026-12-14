"""Predict where a flight goes next from its own recent history, and score
turbulence along that predicted path for now and the next hour.

How the prediction works
------------------------
1. Find the flight's route (origin / destination) from adsb.lol's route
   set, with hexdb.io's route table as the fallback, or take it from the caller.
2. Ask OpenSky for the last few days of departures from the origin and keep
   the ones flying the same callsign. OpenSky only serves history to signed-in
   API clients (free account; set OPENSKY_CLIENT_ID / OPENSKY_CLIENT_SECRET).
   Airlines rotate aircraft, so each day
   can be a different tail; matching on callsign + origin finds them all.
3. Download each of those flights' tracks from OpenSky.
4. Pick the historical track that passes closest to where the aircraft is
   now (smallest cross-track miss). From its nearest point onwards, that
   track is the predicted path. Same flight number, same departure, similar
   time of day: the best simple predictor of the routing ATC will give.
5. If no history is available, fall back to the great circle from the
   current position to the destination.

When the aircraft isn't visible (on the ground, or beyond ADS-B receivers),
call predict() with lat=lon=None for a "planned" outlook: the whole of the
most recent past track (or the origin-destination great circle), timed as if
it departed now at a typical cruise speed.

The predicted path is then scored with risk.score_path, using live PIREPs and
turbulence advisories (SIGMET, international SIGMET, AIRMET, G-AIRMET) from
aviationweather.gov, with each advisory checked at the segment's ETA, and
with a weather-model turbulence index (model_wx.py: wind shear and
convection at cruise from Open-Meteo), which is what covers regions without
pilot reports or domestic advisories, such as Asia and the oceans.

Network access is isolated in small functions taking a `get_json` callable,
so the logic is testable offline with saved responses.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from .geo import great_circle_points, haversine_nm
from .risk import ScoringParams, score_path

OPENSKY = "https://opensky-network.org/api"
OPENSKY_TOKEN_URL = ("https://auth.opensky-network.org/auth/realms/opensky-network/"
                     "protocol/openid-connect/token")
ADSBLOL_ROUTESET = "https://api.adsb.lol/api/0/routeset"
HEXDB = "https://hexdb.io/api/v1"
USER_AGENT = "turbulence-tracker/0.1 (portfolio project)"
FT_PER_M = 3.28084
CACHE_DIR = Path(__file__).resolve().parent / ".cache"

GetJson = Callable[..., object]


# --------------------------------------------------------------------------
# HTTP (thin, swappable)
# --------------------------------------------------------------------------

_token = {"value": None, "expires": 0.0}
_token_lock = threading.Lock()  # serve.py is threaded; fetch one token, not one per request


def _opensky_headers():
    """Bearer token if OPENSKY_CLIENT_ID / OPENSKY_CLIENT_SECRET are set.

    Anonymous access works too but has a small daily credit budget.
    """
    cid, secret = os.environ.get("OPENSKY_CLIENT_ID"), os.environ.get("OPENSKY_CLIENT_SECRET")
    headers = {"User-Agent": USER_AGENT}
    if not (cid and secret):
        return headers
    with _token_lock:
        if _token["value"] is None or time.time() > _token["expires"] - 60:
            import requests
            r = requests.post(OPENSKY_TOKEN_URL, timeout=20, data={
                "grant_type": "client_credentials", "client_id": cid, "client_secret": secret})
            r.raise_for_status()
            body = r.json()
            _token["value"] = body["access_token"]
            _token["expires"] = time.time() + float(body.get("expires_in", 1800))
        headers["Authorization"] = f"Bearer {_token['value']}"
    return headers


def http_get_json(url, params=None, method="GET", body=None, timeout=30):
    """Default network layer. Returns parsed JSON, or None on 404/204."""
    import requests
    headers = _opensky_headers() if url.startswith(OPENSKY) else {"User-Agent": USER_AGENT}
    if method == "POST":
        r = requests.post(url, json=body, headers=headers, timeout=timeout)
    else:
        r = requests.get(url, params=params, headers=headers, timeout=timeout)
    if r.status_code in (204, 404) or not r.content:
        return None
    r.raise_for_status()
    return r.json()


def _cached(key: str, fn: Callable[[], object], max_age_s: Optional[float] = None):
    """Tiny on-disk JSON cache. Past flights and tracks never change, so they
    are kept indefinitely; this keeps OpenSky credit use low."""
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / (key.replace("/", "_") + ".json")
    if path.exists() and (max_age_s is None or time.time() - path.stat().st_mtime < max_age_s):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            path.unlink(missing_ok=True)  # truncated or corrupt: fetch again
    value = fn()
    if value is not None:
        # Write to a temp file and rename, so a concurrent reader never sees half a file.
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(value))
        os.replace(tmp, path)
    return value


# --------------------------------------------------------------------------
# Route lookup
# --------------------------------------------------------------------------

def _hexdb_airport(icao: str, get_json: GetJson):
    a = get_json(f"{HEXDB}/airport/icao/{icao}")
    if not a or a.get("latitude") is None:
        return None
    return {"icao": a.get("icao", icao), "iata": a.get("iata"), "name": a.get("airport"),
            "lat": float(a["latitude"]), "lon": float(a["longitude"])}


def lookup_route_hexdb(callsign: str, get_json: GetJson = http_get_json):
    """Route from hexdb.io: {"flight": "KAL036", "route": "KATL-RKSI"}."""
    rec = get_json(f"{HEXDB}/route/icao/{callsign.upper()}")
    codes = (rec or {}).get("route") or ""
    parts = [c for c in codes.split("-") if c]
    if len(parts) < 2:
        return None
    o, d = _hexdb_airport(parts[0], get_json), _hexdb_airport(parts[-1], get_json)
    if not (o and d):
        return None
    return {"origin": o, "destination": d, "source": "hexdb.io"}


def lookup_route_adsblol(callsign: str, lat: float, lon: float, get_json: GetJson = http_get_json):
    """Route from adsb.lol's routeset (POST). Empty for many long-haul flights.

    adsb.lol checks the route against the position it is given and flags
    implausible ones; those are skipped.
    """
    body = {"planes": [{"callsign": callsign.upper(), "lat": lat, "lng": lon}]}
    data = get_json(ADSBLOL_ROUTESET, method="POST", body=body)
    if not data:
        return None
    rec = data[0] if isinstance(data, list) else data
    airports = rec.get("_airports") or []
    if len(airports) < 2 or rec.get("plausible") in (False, 0):
        return None

    def ap(a):
        return {"icao": a.get("icao"), "iata": a.get("iata"), "name": a.get("name"),
                "lat": float(a["lat"]), "lon": float(a["lon"])}

    return {"origin": ap(airports[0]), "destination": ap(airports[-1]), "source": "adsb.lol"}


def _codes(route):
    return f"{route['origin']['icao']}-{route['destination']['icao']}"


def lookup_route(callsign: str, lat: float, lon: float, get_json: GetJson = http_get_json,
                 notes: Optional[list] = None):
    """Origin and destination for a callsign.

    adsb.lol's routeset is preferred: it is crowd-maintained and current
    (hexdb.io still has KAL479 as Incheon-Hanoi from 2018; it now flies to
    Ho Chi Minh City). adsb.lol needs a position to check the route against,
    so without a live one the hexdb.io origin is used as the probe. hexdb.io
    is the fallback (adsb.lol has no route for some long-haul flights, e.g.
    KAL036).

    Returns {"origin": {icao, iata, name, lat, lon}, "destination": {...}, "source"} or None.
    """
    def note(msg):
        if notes is not None:
            notes.append(msg)

    hexdb = None
    try:
        hexdb = lookup_route_hexdb(callsign, get_json)
        if not hexdb:
            note(f"hexdb.io has no route for {callsign}")
    except Exception as e:
        note(f"hexdb.io route lookup failed: {type(e).__name__}")

    if lat is None or lon is None:
        lat, lon = ((hexdb["origin"]["lat"], hexdb["origin"]["lon"]) if hexdb else (None, None))
    lol = None
    if lat is not None and lon is not None:
        try:
            lol = lookup_route_adsblol(callsign, lat, lon, get_json)
            if not lol:
                note(f"adsb.lol has no route for {callsign}")
        except Exception as e:
            note(f"adsb.lol route lookup failed: {type(e).__name__}")

    if lol:
        if hexdb and _codes(hexdb) != _codes(lol):
            note(f"hexdb.io's route for {callsign} ({_codes(hexdb)}) is out of date; "
                 f"using adsb.lol's {_codes(lol)}")
        return lol
    return hexdb


def live_track(icao24: str, get_json: GetJson = http_get_json) -> pd.DataFrame:
    """Today's flown track for an aircraft in the air (OpenSky, works anonymously)."""
    return parse_track(get_json(f"{OPENSKY}/tracks/all", params={"icao24": icao24, "time": 0}))


# --------------------------------------------------------------------------
# History from OpenSky
# --------------------------------------------------------------------------

def past_departures(origin_icao: str, callsign: str, now: pd.Timestamp, days: int = 6,
                    get_json: GetJson = http_get_json, use_cache: bool = True):
    """Past flights with this callsign departing origin, newest first.

    OpenSky's departure endpoint takes at most 2 days per call and is only
    filled in overnight, so this walks back in 2-day windows ending yesterday.
    Each item: {icao24, callsign, first_seen, last_seen, arrival}.
    """
    want = callsign.strip().upper()
    end_day = (now.normalize() - pd.Timedelta(seconds=1))
    out = []
    for k in range(0, days, 2):
        hi = end_day - pd.Timedelta(days=k)
        lo = (hi - pd.Timedelta(days=2)) + pd.Timedelta(seconds=1)
        b, e = int(lo.timestamp()), int(hi.timestamp())
        key = f"dep_{origin_icao}_{b}_{e}"

        def fetch(b=b, e=e):
            return get_json(f"{OPENSKY}/flights/departure",
                            params={"airport": origin_icao, "begin": b, "end": e}) or []

        rows = _cached(key, fetch) if use_cache else fetch()
        for r in rows or []:
            if (r.get("callsign") or "").strip().upper() != want:
                continue
            out.append({"icao24": r["icao24"], "callsign": want,
                        "first_seen": int(r["firstSeen"]), "last_seen": int(r["lastSeen"]),
                        "arrival": r.get("estArrivalAirport")})
    out.sort(key=lambda f: f["first_seen"], reverse=True)
    return out


def parse_track(raw) -> pd.DataFrame:
    """OpenSky /tracks JSON -> DataFrame(time, lat, lon, alt_ft, on_ground)."""
    cols = ["time", "lat", "lon", "alt_ft", "on_ground"]
    if not raw or not raw.get("path"):
        return pd.DataFrame(columns=cols)
    rows = []
    for p in raw["path"]:
        t, lat, lon, alt_m = p[0], p[1], p[2], p[3]
        if lat is None or lon is None:
            continue
        rows.append([t, float(lat), float(lon),
                     np.nan if alt_m is None else alt_m * FT_PER_M, bool(p[5]) if len(p) > 5 else False])
    return pd.DataFrame(rows, columns=cols)


def fetch_track(icao24: str, at_time: int, get_json: GetJson = http_get_json,
                use_cache: bool = True) -> pd.DataFrame:
    key = f"track_{icao24}_{at_time}"

    def fetch():
        return get_json(f"{OPENSKY}/tracks/all", params={"icao24": icao24, "time": at_time})

    return parse_track(_cached(key, fetch) if use_cache else fetch())


# --------------------------------------------------------------------------
# Prediction
# --------------------------------------------------------------------------

def nearest_point(track: pd.DataFrame, lat: float, lon: float):
    """(index, distance nm) of the track vertex closest to (lat, lon)."""
    d = haversine_nm(track["lat"].to_numpy(), track["lon"].to_numpy(), lat, lon)
    i = int(np.argmin(d))
    return i, float(d[i])


def choose_reference(tracks: list, lat: float, lon: float, max_miss_nm: float = 150.0):
    """Pick the historical track passing closest to the current position.

    tracks: list of (meta dict, DataFrame). Returns (meta, track, idx, miss_nm)
    or None if no track comes within max_miss_nm.
    """
    best = None
    for meta, tr in tracks:
        if len(tr) < 2:
            continue
        i, miss = nearest_point(tr, lat, lon)
        if i >= len(tr) - 1:
            continue  # nearest point is the end of the track: nothing ahead
        if best is None or miss < best[3]:
            best = (meta, tr, i, miss)
    if best is None or best[3] > max_miss_nm:
        return None
    return best


def remaining_path(track: pd.DataFrame, idx: int, lat: float, lon: float):
    """Current position, then the reference track from the vertex after idx."""
    ahead = track.iloc[idx + 1:]
    return (np.concatenate([[lat], ahead["lat"].to_numpy()]),
            np.concatenate([[lon], ahead["lon"].to_numpy()]))


def great_circle_path(lat, lon, dest_lat, dest_lon, step_nm=50.0):
    dist = float(haversine_nm(lat, lon, dest_lat, dest_lon))
    n = max(2, int(np.ceil(dist / step_nm)) + 1)
    return great_circle_points(lat, lon, dest_lat, dest_lon, n)


def _bbox(lats, lons, pad=2.0):
    lons = np.asarray(lons, dtype=float)
    # unwrap so a Pacific crossing doesn't produce a box spanning the globe
    lons = np.degrees(np.unwrap(np.radians(lons)))
    lo_lon, hi_lon = lons.min() - pad, lons.max() + pad
    if hi_lon - lo_lon >= 360 or lo_lon < -180 or hi_lon > 180:
        lo_lon, hi_lon = -180.0, 180.0
    return (max(-90.0, float(np.min(lats)) - pad), float(lo_lon),
            min(90.0, float(np.max(lats)) + pad), float(hi_lon))


def fetch_weather(lats, lons, cruise_ft, get_json: GetJson = http_get_json):
    """Live PIREPs near the path and current turbulence / thunderstorm advisories.

    PIREPs and the US domestic advisories are only requested when the path
    comes near North America; elsewhere (e.g. Seoul to Ho Chi Minh City)
    there are essentially no PIREPs and those products don't apply, and the
    international SIGMETs plus the weather model (model_wx.py) cover it.
    """
    from . import fetch as awc
    from .parse import parse_pireps

    bbox = _bbox(lats, lons)
    lat0, lon0, lat1, lon1 = bbox
    raw = []
    if awc.touches_north_america(bbox):
        # The API returns at most 400 reports, so narrow to turbulence reports
        # (light or worse) within +-3000 ft of cruise.
        raw = get_json(f"{awc.BASE_URL}/pirep", params={
            "format": "json", "age": 2, "bbox": f"{lat0:.1f},{lon0:.1f},{lat1:.1f},{lon1:.1f}",
            "level": int(round(cruise_ft / 100)), "inten": "lgt"})
    pireps = parse_pireps(raw or [])
    advisories = awc.fetch_advisories(level_ft=cruise_ft, bbox=bbox, thunderstorms=True)
    return pireps, advisories


PLANNED_SPEED_KT = 480.0  # typical long-haul cruise ground speed for "if it left now"


def predict(callsign: str, lat: Optional[float], lon: Optional[float], alt_ft: float, gs_kt: float,
            now: Optional[pd.Timestamp] = None, origin: Optional[str] = None,
            destination: Optional[str] = None, history_days: int = 6,
            horizon_min: float = 60.0, get_json: GetJson = http_get_json,
            weather: Optional[tuple] = None, use_cache: bool = True,
            icao24: Optional[str] = None) -> dict:
    """Predicted path + turbulence outlook for a flight in progress.

    With lat/lon None (aircraft not visible), returns a planned outlook for
    the whole route instead. Returns a JSON-ready dict (see the README).
    """
    planned = lat is None or lon is None
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now).tz_convert("UTC")
    notes = []

    route = lookup_route(callsign, lat, lon, get_json, notes)
    if origin or destination:
        route = route or {"origin": None, "destination": None}
        from .sources import airport
        for key, code in (("origin", origin), ("destination", destination)):
            if code:
                c, la, lo = airport(code)
                route[key] = {"icao": c, "lat": la, "lon": lo, "name": None, "iata": None}

    history, tracks = [], []
    if route and route.get("origin"):
        try:
            history = past_departures(route["origin"]["icao"], callsign, now, history_days,
                                      get_json, use_cache)
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 429:
                notes.append("OpenSky rate limit reached, so past flights weren't checked this time "
                             "(cached ones are still used); try again in a few minutes")
            elif status in (401, 403):
                notes.append("OpenSky only serves past flights to signed-in API clients; set "
                             "OPENSKY_CLIENT_ID and OPENSKY_CLIENT_SECRET (free account) to "
                             "predict from history")
            else:
                notes.append(f"OpenSky history failed: {type(e).__name__}: {e}")
        for f in history[:5]:
            try:
                mid = (f["first_seen"] + f["last_seen"]) // 2
                tracks.append((f, fetch_track(f["icao24"], mid, get_json, use_cache)))
            except Exception as e:
                notes.append(f"track {f['icao24']} failed: {type(e).__name__}")
    else:
        notes.append("origin airport unknown, so no history lookup")

    if planned:
        return _planned(callsign, route, history, tracks, alt_ft, now, horizon_min,
                        get_json, weather, notes)

    ref = choose_reference(tracks, lat, lon)
    if ref is not None:
        meta, tr, idx, miss = ref
        plats, plons = remaining_path(tr, idx, lat, lon)
        method = {"kind": "history", "icao24": meta["icao24"],
                  "date": pd.Timestamp(meta["first_seen"], unit="s", tz="UTC").strftime("%Y-%m-%d"),
                  "miss_nm": round(miss, 1), "flights_found": len(history)}
    elif route and route.get("destination"):
        d = route["destination"]
        plats, plons = great_circle_path(lat, lon, d["lat"], d["lon"])
        method = {"kind": "great_circle", "flights_found": len(history)}
        notes.append("no usable historical track; using the great circle to the destination")
    else:
        return {"ok": False, "error": "no route or history for this flight", "notes": notes,
                "route": route}

    flown = []
    if icao24:
        try:
            ft = live_track(icao24.lower(), get_json)
            flown = [[round(a, 3), round(b, 3)] for a, b in zip(ft["lat"], ft["lon"])]
        except Exception as e:
            notes.append(f"flown track unavailable: {type(e).__name__}")

    return _score_and_pack(callsign, route, method, plats, plons, flown, tracks, history,
                           alt_ft, gs_kt, now, horizon_min, get_json, weather, notes)


def _planned(callsign, route, history, tracks, alt_ft, now, horizon_min, get_json, weather, notes):
    """Whole-route outlook when the aircraft isn't visible right now."""
    usable = [(m, t) for m, t in tracks if len(t) >= 2]
    if usable:
        meta, tr = usable[0]  # newest past flight
        plats, plons = tr["lat"].to_numpy(dtype=float), tr["lon"].to_numpy(dtype=float)
        method = {"kind": "history", "planned": True, "icao24": meta["icao24"],
                  "date": pd.Timestamp(meta["first_seen"], unit="s", tz="UTC").strftime("%Y-%m-%d"),
                  "miss_nm": None, "flights_found": len(history)}
    elif route and route.get("origin") and route.get("destination"):
        o, d = route["origin"], route["destination"]
        plats, plons = great_circle_path(o["lat"], o["lon"], d["lat"], d["lon"])
        method = {"kind": "great_circle", "planned": True, "flights_found": len(history)}
        notes.append("no past track available; using the great circle from origin to destination")
    else:
        return {"ok": False, "error": "aircraft not visible and no route or history for this flight",
                "notes": notes, "route": route}
    notes.append(f"aircraft not visible; timed as if departing now at {PLANNED_SPEED_KT:.0f} kt")
    return _score_and_pack(callsign, route, method, plats, plons, [], tracks, history,
                           alt_ft, PLANNED_SPEED_KT, now, horizon_min, get_json, weather, notes)


def _score_and_pack(callsign, route, method, plats, plons, flown, tracks, history,
                    alt_ft, gs_kt, now, horizon_min, get_json, weather, notes):
    if weather is None:
        weather = fetch_weather(plats, plons, alt_ft, get_json)
    pireps, advisories = weather

    # Weather-model turbulence index (wind shear / convection) and clouds at
    # cruise along the path, at each segment's ETA. Model data is global, so
    # this is what carries the outlook where there are no pilot reports
    # (most of Asia and the oceans). One Open-Meteo call per 100 samples.
    def model(mid_lats, mid_lons, etas):
        from .model_wx import segment_model
        try:
            return segment_model(list(mid_lats), list(mid_lons), list(etas), alt_ft,
                                 now=now, every=max(4, len(mid_lats) // 90 + 1),
                                 get_json=get_json)
        except Exception as e:
            notes.append(f"weather model along path unavailable: {type(e).__name__}")
            raise

    seg, summary = score_path(plats, plons, alt_ft, pireps, advisories, now=now,
                              speed_kt=gs_kt, horizon_min=horizon_min,
                              params=ScoringParams(), model=model)

    def num(row, col, nd=0):
        v = getattr(row, col, None)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return None if not np.isfinite(v) else round(v, nd) if nd else int(round(v))

    hit = set()
    for labels in seg["advisories"]:
        hit.update(x for x in labels.split(", ") if x)
    if (seg["model_score"] > 0).any():
        hit.add("weather model")

    return {
        "ok": True,
        "generated": now.isoformat(),
        "callsign": callsign.upper(),
        "route": route,
        "method": method,
        "path": [[round(a, 4), round(b, 4)] for a, b in zip(plats, plons)],
        "flown": flown,
        "history": [{"icao24": m["icao24"],
                     "date": pd.Timestamp(m["first_seen"], unit="s", tz="UTC").strftime("%Y-%m-%d"),
                     "path": [[round(a, 3), round(b, 3)] for a, b in
                              zip(t["lat"].to_numpy()[::2], t["lon"].to_numpy()[::2])]}
                    for m, t in tracks if len(t)],
        "segments": [{"start": [round(r.start_lat, 4), round(r.start_lon, 4)],
                      "end": [round(r.end_lat, 4), round(r.end_lon, 4)],
                      "eta_min": None if np.isnan(r.eta_min) else round(float(r.eta_min), 1),
                      "score": round(float(r.score), 2),
                      "pirep_score": round(float(r.pirep_score), 2),
                      "advisory_score": round(float(r.advisory_score), 2),
                      "advisories": r.advisories,
                      "model_score": round(float(r.model_score), 2),
                      "model": r.model,
                      "vws": num(r, "vws", 1),
                      "cape": num(r, "cape"),
                      "cloud_pct": num(r, "cloud_pct")}
                     for r in seg.itertuples()],
        "summary": summary,
        "advisories_on_path": sorted(hit),
        "inputs": {"pireps": int(len(pireps)), "advisories": int(len(advisories))},
        "notes": notes,
    }
