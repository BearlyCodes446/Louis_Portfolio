"""serve.py proxy: short cache, and backing off a feed after 429."""

import http.server
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SERVE = Path(__file__).resolve().parents[1] / "radar_flight_map" / "serve.py"


def _load_serve():
    spec = importlib.util.spec_from_file_location("rfm_serve", SERVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Upstream(http.server.BaseHTTPRequestHandler):
    calls = []
    mode = "ok"

    def do_GET(self):
        type(self).calls.append(self.path)
        if type(self).mode == "429":
            self.send_response(429)
            self.send_header("X-Rate-Limit-Retry-After-Seconds", "120")
            self.end_headers()
            return
        body = json.dumps({"time": 1, "states": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture()
def proxy(monkeypatch):
    monkeypatch.delenv("OPENSKY_CLIENT_ID", raising=False)
    serve = _load_serve()
    _Upstream.calls, _Upstream.mode = [], "ok"
    up = _serve(_Upstream)
    serve.FEEDS["opensky"] = f"http://127.0.0.1:{up.server_port}"
    handler = type("H", (serve.Handler,), {"log_message": lambda *a: None})
    srv = _serve(handler)
    yield serve, f"http://127.0.0.1:{srv.server_port}/proxy/opensky/api/states/all"
    srv.shutdown()
    up.shutdown()


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_repeat_requests_are_cached(proxy):
    _, url = proxy
    assert _get(url)[0] == 200
    assert _get(url)[0] == 200
    assert len(_Upstream.calls) == 1


def test_429_pauses_the_feed_for_retry_after(proxy):
    serve, url = proxy
    _Upstream.mode = "429"
    status, body = _get(url)
    assert status == 429 and body["retry_after"] >= 120 and body["feed"] == "opensky"
    _Upstream.mode = "ok"
    status, body = _get(url + "?again")  # different URL, same feed: still paused
    assert status == 429
    assert len(_Upstream.calls) == 1   # upstream not asked again during the pause
    serve._backoff_until.clear()
    assert _get(url + "?again")[0] == 200


def test_retry_after_parsing():
    serve = _load_serve()
    assert serve._retry_after({"Retry-After": "30"}, 300) == 30
    assert serve._retry_after({"X-Rate-Limit-Retry-After-Seconds": "999999"}, 300) == 6 * 3600
    assert serve._retry_after({}, 300) == 300


# ---------- input validation, cache bound, no directory listing ----------

def _base(url):
    return url.split("/proxy/")[0]


@pytest.mark.parametrize("query", [
    "callsign=../../etc",          # would end up in the hexdb.io URL path
    "callsign=KAL036&lat=nan&lon=10",
    "callsign=KAL036&lat=95&lon=10",
    "callsign=KAL036&hex=zzzzzz",
    "callsign=KAL036&dest=K%2FJFK",
    "",
])
def test_predict_rejects_bad_parameters(proxy, query):
    _, url = proxy
    status, body = _get(f"{_base(url)}/api/predict?{query}")
    assert status == 400 and body["ok"] is False


@pytest.mark.parametrize("path", [
    "/api/clouds?lat=999&lon=0",
    "/api/clouds?lat=inf&lon=0",
    "/api/turbulence?lat0=50&lon0=0&lat1=40&lon1=10",   # corners reversed
])
def test_layers_reject_bad_parameters(proxy, path):
    _, url = proxy
    status, body = _get(_base(url) + path)
    assert status == 400 and body["ok"] is False


def test_cache_is_bounded():
    serve = _load_serve()
    for i in range(serve.CACHE_MAX + 50):
        serve._cache_put(("k", i), b"x")
    assert len(serve._predict_cache) == serve.CACHE_MAX
    assert ("k", 0) not in serve._predict_cache          # oldest went first
    assert serve._cache_get(("k", serve.CACHE_MAX + 49), 60) == b"x"


def test_no_directory_listing(tmp_path):
    from functools import partial
    serve = _load_serve()
    (tmp_path / "sub").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>ok</title>")
    handler = type("H", (serve.Handler,), {"log_message": lambda *a: None})
    srv = _serve(partial(handler, directory=str(tmp_path)))
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            assert r.status == 200 and r.headers["X-Content-Type-Options"] == "nosniff"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/sub/", timeout=5)
        assert e.value.code == 404
    finally:
        srv.shutdown()
