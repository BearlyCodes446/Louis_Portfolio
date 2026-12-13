"""Serve the radar flight map locally, with a small proxy for the flight feeds.

The ADS-B feeds (adsb.lol, OpenSky) don't send CORS headers, so a page can't
call them straight from the browser. This server hosts the page and forwards
/proxy/<feed>/<path> to an allow-listed feed, server side.

    python serve.py            # http://localhost:8000/?flight=KAL036
    python serve.py --port 9000

Standard library only.
"""

import argparse
import http.server
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path

FEEDS = {
    "adsb.lol": "https://api.adsb.lol",
    "opensky": "https://opensky-network.org",
}
USER_AGENT = "radar-flight-map/1.0 (+https://github.com/BearlyCodes446/Louis_Portfolio)"
TIMEOUT_S = 20


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/proxy/health":
            return self._send(200, b'{"ok":true}', "application/json")
        if self.path.startswith("/proxy/"):
            return self._proxy()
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

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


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
