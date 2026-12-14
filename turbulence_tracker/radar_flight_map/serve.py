"""Serve the radar flight map locally, with a small proxy for the flight feeds.

The ADS-B feeds (adsb.lol, adsb.fi, OpenSky) don't send CORS headers, so a page can't
call them straight from the browser. This server hosts the page and forwards
/proxy/<feed>/<path> to an allow-listed feed, server side. Proxy answers are
cached for a few seconds, and a feed that answers 429 Too Many Requests is
left alone until its Retry-After time, so polling can't dig the hole deeper.

    python serve.py            # http://localhost:8000/?flight=KAL036
    python serve.py --port 9000

It also serves /api/predict, which runs the turbulence_tracker package
(predicted path from the flight's history + turbulence along it). That part
needs numpy, pandas and requests (turbulence_tracker/requirements.txt); the
map and live position work with the standard library alone.
"""

import argparse
import http.server
import json
import math
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from functools import partial
from pathlib import Path

FEEDS = {
    "adsb.lol": "https://api.adsb.lol",
    "adsb.fi": "https://opendata.adsb.fi/api",
    "opensky": "https://opensky-network.org",
}
# Identical proxy requests within this many seconds are answered from memory.
# OpenSky's anonymous allowance is small and a callsign search downloads every
# aircraft in the sky, so it gets the longest cache.
PROXY_CACHE_S = {"opensky": 30, "adsb.fi": 5, "adsb.lol": 5}
# After a 429 the feed isn't called again until its Retry-After has passed.
DEFAULT_BACKOFF_S = {"opensky": 300, "adsb.fi": 60, "adsb.lol": 60}
_proxy_cache = {}       # url -> (time, status, body, content_type)
_backoff_until = {}     # feed -> epoch seconds
_proxy_lock = threading.Lock()
REPO_ROOT = Path(__file__).resolve().parents[2]
PREDICT_TTL_S = 300  # recompute the predicted path at most every 5 minutes
_predict_cache = {}
_predict_lock = threading.Lock()
USER_AGENT = "radar-flight-map/1.0 (+https://github.com/BearlyCodes446/Louis_Portfolio)"
TIMEOUT_S = 20


# Query parameters go into upstream URLs (hexdb.io, OpenSky), so they're
# checked against what real values look like before anything is fetched.
CALLSIGN_RE = re.compile(r"^[A-Z0-9]{2,8}$")
HEX_RE = re.compile(r"^[0-9a-f]{6}$")
AIRPORT_RE = re.compile(r"^[A-Z0-9]{3,4}$")
CACHE_MAX = 300  # entries in _predict_cache (predictions + map layers)


def _num(q, key, lo, hi, default=None):
    """A finite float in [lo, hi] from the query, or default when absent."""
    raw = q.get(key)
    if raw in (None, ""):
        if default is None:
            raise ValueError(f"missing {key}")
        return default
    v = float(raw)
    if not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{key} out of range")
    return v


def _match(q, key, pattern, transform=str.upper):
    """An optional parameter that must match pattern; None when absent."""
    raw = q.get(key)
    if raw in (None, ""):
        return None
    v = transform(raw.strip())
    if not pattern.match(v):
        raise ValueError(f"bad {key}")
    return v


def _cache_get(key, ttl):
    with _predict_lock:
        hit = _predict_cache.get(key)
    return hit[1] if hit and time.time() - hit[0] < ttl else None


def _cache_put(key, body):
    """Store, keeping the cache bounded (oldest entries go first)."""
    with _predict_lock:
        _predict_cache.pop(key, None)
        _predict_cache[key] = (time.time(), body)
        while len(_predict_cache) > CACHE_MAX:
            _predict_cache.pop(next(iter(_predict_cache)))


def _retry_after(headers, default):
    """Seconds to wait after a 429. OpenSky sends X-Rate-Limit-Retry-After-Seconds."""
    for h in ("X-Rate-Limit-Retry-After-Seconds", "Retry-After"):
        try:
            v = float(headers.get(h))
            if v > 0:
                return min(v, 6 * 3600)
        except (TypeError, ValueError):
            pass
    return default


def _opensky_auth():
    """Bearer token when OPENSKY_CLIENT_ID/SECRET are set (much larger allowance)."""
    if not (os.environ.get("OPENSKY_CLIENT_ID") and os.environ.get("OPENSKY_CLIENT_SECRET")):
        return {}
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from turbulence_tracker.predicted_path import _opensky_headers
        h = _opensky_headers()
        return {"Authorization": h["Authorization"]} if "Authorization" in h else {}
    except Exception as e:  # fall back to anonymous
        print(f"[serve] OpenSky sign-in failed, using anonymous access: {e}", file=sys.stderr)
        return {}


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/proxy/health":
            return self._send(200, b'{"ok":true}', "application/json")
        if self.path.startswith("/proxy/"):
            return self._proxy()
        if self.path.startswith("/api/predict"):
            return self._predict()
        if self.path.startswith("/api/turbulence"):
            return self._layer("turbulence")
        if self.path.startswith("/api/clouds"):
            return self._layer("clouds")
        return super().do_GET()

    def _proxy(self):
        rest = self.path[len("/proxy/"):]
        feed, _, tail = rest.partition("/")
        base = FEEDS.get(feed)
        if base is None:
            return self._send(404, b'{"error":"unknown feed"}', "application/json")
        url = f"{base}/{tail}"
        now = time.time()
        with _proxy_lock:
            wait = _backoff_until.get(feed, 0) - now
            hit = _proxy_cache.get(url)
        if wait > 0:
            return self._rate_limited(feed, wait)
        if hit and now - hit[0] < PROXY_CACHE_S.get(feed, 5):
            return self._send(hit[1], hit[2], hit[3])

        headers = {"User-Agent": USER_AGENT}
        if feed == "opensky":
            headers.update(_opensky_auth())
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
                body, ctype = res.read(), res.headers.get("Content-Type", "application/json")
                with _proxy_lock:
                    _proxy_cache[url] = (time.time(), res.status, body, ctype)
                    if len(_proxy_cache) > 200:
                        _proxy_cache.pop(next(iter(_proxy_cache)))
                return self._send(res.status, body, ctype)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = _retry_after(e.headers, DEFAULT_BACKOFF_S.get(feed, 60))
                with _proxy_lock:
                    _backoff_until[feed] = time.time() + wait
                print(f"[serve] {feed} rate-limited us; pausing it for {wait:.0f} s", file=sys.stderr)
                return self._rate_limited(feed, wait)
            return self._send(e.code, e.read(), e.headers.get("Content-Type", "text/plain"))
        except (urllib.error.URLError, TimeoutError) as e:
            return self._send(502, f'{{"error":"{type(e).__name__}"}}'.encode(), "application/json")

    def _rate_limited(self, feed, wait):
        body = json.dumps({"error": "rate limited", "feed": feed, "retry_after": int(wait) + 1}).encode()
        return self._send(429, body, "application/json")

    def _predict(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        # Without lat/lon this is the "planned" outlook for a flight that isn't
        # visible right now: the whole route, timed as if it departed now.
        try:
            callsign = _match(q, "callsign", CALLSIGN_RE)
            if callsign is None:
                raise ValueError("missing callsign")
            planned = not q.get("lat") or not q.get("lon")
            lat, lon = (None, None) if planned else (_num(q, "lat", -90, 90), _num(q, "lon", -180, 180))
            alt = _num(q, "alt", -2000, 60000, 35000)
            gs = _num(q, "gs", 0, 1000, 0)
            origin = _match(q, "origin", AIRPORT_RE)
            dest = _match(q, "dest", AIRPORT_RE)
            hex_id = _match(q, "hex", HEX_RE, str.lower)
        except ValueError as e:
            msg = {"ok": False, "error": f"{e}; need callsign (2-8 letters/digits), and lat/lon if airborne"}
            return self._send(400, json.dumps(msg).encode(), "application/json")

        # Live predictions depend on where the aircraft is, so the position
        # (to ~0.5 degree) is part of the cache key.
        where = "planned" if planned else (round(lat * 2) / 2, round(lon * 2) / 2)
        key = (callsign, origin, dest, where)
        cached = None if q.get("refresh") else _cache_get(key, PREDICT_TTL_S)
        if cached:
            return self._send(200, cached, "application/json")

        try:
            if str(REPO_ROOT) not in sys.path:
                sys.path.insert(0, str(REPO_ROOT))
            from turbulence_tracker.predicted_path import predict
        except ImportError as e:
            msg = {"ok": False, "error": f"predicted path needs numpy, pandas and requests ({e})"}
            return self._send(500, json.dumps(msg).encode(), "application/json")
        try:
            out = predict(callsign, lat, lon, alt, gs, origin=origin,
                          destination=dest, icao24=hex_id)
        except Exception as e:
            traceback.print_exc()
            msg = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            return self._send(502, json.dumps(msg).encode(), "application/json")
        body = json.dumps(out, default=str).encode()
        if out.get("ok"):
            _cache_put(key, body)
        return self._send(200, body, "application/json")

    def _layer(self, kind):
        """/api/turbulence?lat0&lon0&lat1&lon1&alt  and  /api/clouds?lat&lon&alt"""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        try:
            alt = _num(q, "alt", -2000, 60000) if q.get("alt") else None
            if kind == "turbulence":
                box = (round(_num(q, "lat0", -90, 90)), round(_num(q, "lon0", -540, 540)),
                       round(_num(q, "lat1", -90, 90)), round(_num(q, "lon1", -540, 540)))
                if box[0] > box[2] or box[1] > box[3]:
                    raise ValueError("box corners reversed")
                key = (kind, box, None if alt is None else round(alt, -3))
                ttl = 300
            else:
                lat, lon = round(_num(q, "lat", -90, 90)), round(_num(q, "lon", -180, 180))
                key = (kind, lat, lon, round(alt or 35000, -3))
                ttl = 900
        except ValueError as e:
            msg = {"ok": False, "error": f"bad parameters: {e}"}
            return self._send(400, json.dumps(msg).encode(), "application/json")

        cached = _cache_get(key, ttl)
        if cached:
            return self._send(200, cached, "application/json")
        try:
            if str(REPO_ROOT) not in sys.path:
                sys.path.insert(0, str(REPO_ROOT))
            if kind == "turbulence":
                from turbulence_tracker.map_layers import turbulence_layer
                out = turbulence_layer(box, alt)
            else:
                from turbulence_tracker.clouds import cloud_grid
                out = cloud_grid(lat, lon, alt or 35000)
        except Exception as e:
            traceback.print_exc()
            msg = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            return self._send(502, json.dumps(msg).encode(), "application/json")
        body = json.dumps(out, default=str).encode()
        if out.get("ok", True):
            _cache_put(key, body)
        return self._send(200, body, "application/json")

    def _send(self, status, body, content_type):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass  # the browser reloaded or navigated away mid-request

    def end_headers(self):
        # Don't let the browser keep stale copies of the page's JS/CSS after a git pull.
        if not self.path.startswith(("/proxy/", "/api/")):
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def list_directory(self, path):
        # Only the page's own files are served; don't advertise the folder.
        self.send_error(404, "Not found")
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--bind", default="127.0.0.1")
    args = ap.parse_args()
    root = Path(__file__).resolve().parent
    server = http.server.ThreadingHTTPServer((args.bind, args.port), partial(Handler, directory=str(root)))
    print(f"Radar flight map: http://localhost:{args.port}/?flight=KAL036")
    if args.bind not in ("127.0.0.1", "localhost", "::1"):
        print(f"[serve] listening on {args.bind}: anyone on this network can use the page and its proxy. "
              "Use it on a trusted network only.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
