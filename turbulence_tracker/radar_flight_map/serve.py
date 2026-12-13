"""Serve the radar flight map locally, with a small proxy for the flight feeds.

The ADS-B feeds (adsb.lol, OpenSky) don't send CORS headers, so a page can't
call them straight from the browser. This server hosts the page and forwards
/proxy/<feed>/<path> to an allow-listed feed, server side.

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
    "opensky": "https://opensky-network.org",
}
REPO_ROOT = Path(__file__).resolve().parents[2]
PREDICT_TTL_S = 300  # recompute the predicted path at most every 5 minutes
_predict_cache = {}
_predict_lock = threading.Lock()
USER_AGENT = "radar-flight-map/1.0 (+https://github.com/BearlyCodes446/Louis_Portfolio)"
TIMEOUT_S = 20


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
        req = urllib.request.Request(f"{base}/{tail}", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
                body = res.read()
                return self._send(res.status, body, res.headers.get("Content-Type", "application/json"))
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read(), e.headers.get("Content-Type", "text/plain"))
        except (urllib.error.URLError, TimeoutError) as e:
            return self._send(502, f'{{"error":"{type(e).__name__}"}}'.encode(), "application/json")

    def _predict(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        try:
            callsign = q["callsign"].strip().upper()
            lat, lon = float(q["lat"]), float(q["lon"])
            alt, gs = float(q.get("alt") or 35000), float(q.get("gs") or 0)
        except (KeyError, ValueError):
            return self._send(400, b'{"ok":false,"error":"need callsign, lat, lon"}', "application/json")

        key = (callsign, q.get("origin"), q.get("dest"))
        with _predict_lock:
            hit = _predict_cache.get(key)
        if hit and time.time() - hit[0] < PREDICT_TTL_S and not q.get("refresh"):
            return self._send(200, hit[1], "application/json")

        try:
            if str(REPO_ROOT) not in sys.path:
                sys.path.insert(0, str(REPO_ROOT))
            from turbulence_tracker.predicted_path import predict
        except ImportError as e:
            msg = {"ok": False, "error": f"predicted path needs numpy, pandas and requests ({e})"}
            return self._send(500, json.dumps(msg).encode(), "application/json")
        try:
            out = predict(callsign, lat, lon, alt, gs, origin=q.get("origin"),
                          destination=q.get("dest"), icao24=q.get("hex"))
        except Exception as e:
            traceback.print_exc()
            msg = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            return self._send(502, json.dumps(msg).encode(), "application/json")
        body = json.dumps(out, default=str).encode()
        if out.get("ok"):
            with _predict_lock:
                _predict_cache[key] = (time.time(), body)
        return self._send(200, body, "application/json")

    def _layer(self, kind):
        """/api/turbulence?lat0&lon0&lat1&lon1&alt  and  /api/clouds?lat&lon&alt"""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        try:
            alt = float(q["alt"]) if q.get("alt") else None
            if kind == "turbulence":
                box = tuple(round(float(q[k]), 0) for k in ("lat0", "lon0", "lat1", "lon1"))
                key = (kind, box, None if alt is None else round(alt, -3))
                ttl = 300
            else:
                lat, lon = round(float(q["lat"]), 0), round(float(q["lon"]), 0)
                key = (kind, lat, lon, round(alt or 35000, -3))
                ttl = 900
        except (KeyError, ValueError):
            return self._send(400, b'{"ok":false,"error":"bad parameters"}', "application/json")

        with _predict_lock:
            hit = _predict_cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return self._send(200, hit[1], "application/json")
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
        with _predict_lock:
            _predict_cache[key] = (time.time(), body)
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
        super().end_headers()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--bind", default="127.0.0.1")
    args = ap.parse_args()
    root = Path(__file__).resolve().parent
    server = http.server.ThreadingHTTPServer((args.bind, args.port), partial(Handler, directory=str(root)))
    print(f"Radar flight map: http://localhost:{args.port}/?flight=KAL036")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
