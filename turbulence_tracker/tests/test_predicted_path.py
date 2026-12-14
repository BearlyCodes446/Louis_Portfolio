"""Offline tests for path scoring and history-based path prediction."""

import numpy as np
import pandas as pd
import pytest

from turbulence_tracker.geo import haversine_nm, interpolate_path, path_segments
from turbulence_tracker.predicted_path import (
    choose_reference, parse_track, past_departures, predict, remaining_path)
from turbulence_tracker.risk import score_path

NOW = pd.Timestamp("2026-12-13T18:30:00Z")


# ---------- geometry ----------

def test_interpolate_path_midpoint_of_meridian_leg():
    lat, lon = interpolate_path([0, 10], [0, 0], [haversine_nm(0, 0, 5, 0)])
    assert lat[0] == pytest.approx(5.0, abs=1e-6)
    assert lon[0] == pytest.approx(0.0, abs=1e-6)


def test_path_segments_cover_polyline_length():
    lats, lons = [0, 0, 5], [0, 5, 5]   # an L-shaped path
    seg = path_segments(lats, lons, 25.0)
    expected = haversine_nm(0, 0, 0, 5) + haversine_nm(0, 5, 5, 5)
    assert seg["total_nm"] == pytest.approx(expected)
    assert seg["length_nm"].sum() == pytest.approx(expected)
    assert np.all(seg["length_nm"] <= 25.0 + 1e-9)
    # the corner is on the path: some segment boundary sits near (0, 5)
    d = haversine_nm(seg["end_lat"], seg["end_lon"], 0, 5)
    assert d.min() < 13


# ---------- score_path ----------

def _box(lat0, lon0, lat1, lon1):
    return [lat0, lat0, lat1, lat1], [lon0, lon1, lon1, lon0]


def test_score_path_uses_eta_for_advisory_validity():
    # Path due east along the equator, 0E -> 10E (600 nm). At 300 kt the
    # aircraft reaches 5E (300 nm) after 60 min.
    lats, lons = [0.0, 0.0], [0.0, 10.0]
    near_lats, near_lons = _box(-1, 1, 1, 2)   # reached after ~12-24 min
    far_lats, far_lons = _box(-1, 8, 1, 9)     # reached after ~96-108 min
    adv = pd.DataFrame([
        # valid only for the next 30 minutes: hits the near box
        {"lats": near_lats, "lons": near_lons, "base_ft": 30000, "top_ft": 40000,
         "intensity": "MOD", "kind": "G-AIRMET",
         "valid_from": NOW - pd.Timedelta(hours=1), "valid_to": NOW + pd.Timedelta(minutes=30)},
        # also expires in 30 min, but we only get there after 96 min: ignored
        {"lats": far_lats, "lons": far_lons, "base_ft": 30000, "top_ft": 40000,
         "intensity": "SEV", "kind": "SIGMET",
         "valid_from": NOW - pd.Timedelta(hours=1), "valid_to": NOW + pd.Timedelta(minutes=30)},
    ])
    seg, summ = score_path(lats, lons, 35000, None, adv, now=NOW, speed_kt=300, horizon_min=60)
    assert summ["next"]["max"] == pytest.approx(3.0)
    assert summ["rest"]["max"] == pytest.approx(0.0)
    assert summ["next"]["worst"]["advisories"] == "G-AIRMET"
    assert summ["next"]["nm"] == pytest.approx(300, abs=25)


def test_score_path_pireps_aged_against_now():
    lats, lons = [0.0, 0.0], [0.0, 2.0]
    p = pd.DataFrame([{"lat": 0.0, "lon": 1.0, "alt_ft": 35000, "intensity": "SEV",
                       "obs_time": NOW}])
    _, summ = score_path(lats, lons, 35000, p, None, now=NOW, speed_kt=450)
    assert summ["all"]["max"] == pytest.approx(5.0, rel=0.05)
    assert summ["all"]["level"] in ("moderate-severe", "severe")


# ---------- prediction from history ----------

def _track(icao24, pts, t0=1797000000):
    return {"icao24": icao24, "startTime": t0, "endTime": t0 + 3600 * len(pts),
            "calllsign": "KAL036",
            "path": [[t0 + 600 * i, la, lo, 10000, 0.0, False] for i, (la, lo) in enumerate(pts)]}


# Two past KAL036 flights from KATL: one routed east of the current position,
# one passing right over it. The second should be chosen.
EAST = [(33.6, -84.4), (36.0, -84.0), (38.0, -84.5), (42.0, -86.0), (50.0, -95.0)]
OVER = [(33.6, -84.4), (36.0, -85.0), (38.35, -85.88), (42.0, -88.0), (52.0, -100.0)]


# Shapes below match live responses checked on 2026-12-13.
HEXDB_AIRPORTS = {
    "KATL": {"country_code": "US", "iata": "ATL", "icao": "KATL",
             "airport": "Hartsfield-Jackson Atlanta International Airport",
             "latitude": 33.6367, "longitude": -84.4281},
    "RKSI": {"country_code": "KR", "iata": "ICN", "icao": "RKSI",
             "airport": "Incheon International Airport", "latitude": 37.4633, "longitude": 126.44},
}


def fake_get_json(url, params=None, method="GET", body=None, timeout=30):
    if url.endswith("/route/icao/KAL036"):
        return {"flight": "KAL036", "route": "KATL-RKSI", "updatetime": 1317156744}
    if "/airport/icao/" in url:
        return HEXDB_AIRPORTS.get(url.rsplit("/", 1)[1])
    if url.endswith("/routeset"):
        assert body["planes"][0]["callsign"] == "KAL036"
        # adsb.lol has no route for KAL036 (live answer on 2026-12-13)
        return [{"callsign": "KAL036", "airport_codes": "unknown", "_airports": []}]
    if url.endswith("/flights/departure"):
        assert params["airport"] == "KATL"
        assert params["end"] - params["begin"] < 2 * 86400
        return [
            {"icao24": "71c010", "callsign": "KAL036  ", "firstSeen": params["end"] - 7200,
             "lastSeen": params["end"] + 40000, "estArrivalAirport": "RKSI"},
            {"icao24": "a1b2c3", "callsign": "DAL123  ", "firstSeen": params["end"] - 7000,
             "lastSeen": params["end"] - 100, "estArrivalAirport": "KJFK"},
        ] if params["end"] > NOW.timestamp() - 2 * 86400 else [
            {"icao24": "71c011", "callsign": "KAL036", "firstSeen": params["end"] - 9000,
             "lastSeen": params["end"] + 40000, "estArrivalAirport": "RKSI"}]
    if url.endswith("/tracks/all"):
        return _track(params["icao24"], OVER if params["icao24"] == "71c011" else EAST)
    raise AssertionError(f"unexpected call {url}")


def test_past_departures_filters_callsign_and_windows():
    flights = past_departures("KATL", "KAL036", NOW, days=4, get_json=fake_get_json,
                              use_cache=False)
    assert {f["icao24"] for f in flights} == {"71c010", "71c011"}
    assert all(f["callsign"] == "KAL036" for f in flights)
    assert flights[0]["first_seen"] >= flights[-1]["first_seen"]  # newest first


def test_choose_reference_and_remaining_path():
    tracks = [({"icao24": "e"}, parse_track(_track("e", EAST))),
              ({"icao24": "o"}, parse_track(_track("o", OVER)))]
    meta, tr, idx, miss = choose_reference(tracks, 38.35, -85.88)
    assert meta["icao24"] == "o" and idx == 2 and miss < 1
    lats, lons = remaining_path(tr, idx, 38.35, -85.88)
    assert (lats[0], lons[0]) == (38.35, -85.88)
    assert list(zip(lats[1:], lons[1:])) == OVER[3:]


def test_choose_reference_rejects_far_tracks():
    tracks = [({"icao24": "e"}, parse_track(_track("e", EAST)))]
    assert choose_reference(tracks, 10.0, -150.0) is None


def test_predict_end_to_end_offline():
    empty = (pd.DataFrame(columns=["lat", "lon", "alt_ft", "intensity", "obs_time"]),
             pd.DataFrame())
    out = predict("KAL036", 38.35, -85.88, 30000, 500, now=NOW, history_days=4,
                  get_json=fake_get_json, weather=empty, use_cache=False)
    assert out["ok"]
    assert out["method"]["kind"] == "history" and out["method"]["icao24"] == "71c011"
    assert out["route"]["destination"]["icao"] == "RKSI"
    assert out["path"][0] == [38.35, -85.88]
    assert len(out["history"]) == 2
    assert out["summary"]["next"]["nm"] == pytest.approx(500, abs=30)  # 60 min at 500 kt
    assert out["summary"]["all"]["level"] == "smooth"
    etas = [s["eta_min"] for s in out["segments"]]
    assert etas == sorted(etas)


def test_predict_falls_back_to_great_circle():
    def no_history(url, params=None, method="GET", body=None, timeout=30):
        if url.endswith("/flights/departure"):
            return []
        return fake_get_json(url, params, method, body, timeout)
    empty = (pd.DataFrame(columns=["lat", "lon", "alt_ft", "intensity", "obs_time"]),
             pd.DataFrame())
    out = predict("KAL036", 38.35, -85.88, 30000, 500, now=NOW, history_days=2,
                  get_json=no_history, weather=empty, use_cache=False)
    assert out["ok"] and out["method"]["kind"] == "great_circle"
    assert out["path"][-1] == pytest.approx([37.4633, 126.44], abs=1e-3)


class _Forbidden(Exception):
    class response:
        status_code = 403


def test_predict_explains_opensky_needs_an_account():
    def anon(url, params=None, method="GET", body=None, timeout=30):
        if "opensky" in url and "/flights/" in url:
            raise _Forbidden("You cannot access historical flights")
        return fake_get_json(url, params, method, body, timeout)
    empty = (pd.DataFrame(columns=["lat", "lon", "alt_ft", "intensity", "obs_time"]),
             pd.DataFrame())
    out = predict("KAL036", 50.14, -92.32, 31400, 480, now=NOW, history_days=2,
                  get_json=anon, weather=empty, use_cache=False)
    assert out["ok"] and out["method"]["kind"] == "great_circle"
    assert out["route"]["source"] == "hexdb.io"
    assert any("OPENSKY_CLIENT_ID" in n for n in out["notes"])


def test_lookup_route_falls_back_to_adsblol():
    from turbulence_tracker.predicted_path import lookup_route

    def no_hexdb(url, params=None, method="GET", body=None, timeout=30):
        if "hexdb" in url:
            return None
        if url.endswith("/routeset"):
            return [{"callsign": "KAL036", "_airports": [
                {"icao": "KATL", "lat": 33.6, "lon": -84.4}, {"icao": "RKSI", "lat": 37.5, "lon": 126.4}]}]
        raise AssertionError(url)
    notes = []
    r = lookup_route("KAL036", 40, -90, no_hexdb, notes)
    assert r["source"] == "adsb.lol" and r["destination"]["icao"] == "RKSI"
    assert notes == ["hexdb.io has no route for KAL036"]


# Live answers on 2026-12-14: hexdb.io still has KAL479 to Hanoi (2018),
# adsb.lol has the current Incheon - Ho Chi Minh City route.
KAL479_AIRPORTS = {
    "RKSI": HEXDB_AIRPORTS["RKSI"],
    "VVNB": {"icao": "VVNB", "iata": "HAN", "airport": "Noi Bai International Airport",
             "latitude": 21.2212, "longitude": 105.807},
}


def kal479_get_json(url, params=None, method="GET", body=None, timeout=30, plausible=True):
    if url.endswith("/route/icao/KAL479"):
        return {"flight": "KAL479", "route": "RKSI-VVNB", "updatetime": 1542175338}
    if "/airport/icao/" in url:
        return KAL479_AIRPORTS.get(url.rsplit("/", 1)[1])
    if url.endswith("/routeset"):
        return [{"callsign": "KAL479", "airport_codes": "RKSI-VVTS", "plausible": plausible,
                 "_airports": [
                     {"icao": "RKSI", "iata": "ICN", "name": "Incheon", "lat": 37.4691, "lon": 126.451},
                     {"icao": "VVTS", "iata": "SGN", "name": "Tan Son Nhat", "lat": 10.8188,
                      "lon": 106.652}]}]
    raise AssertionError(url)


def test_lookup_route_prefers_adsblol_over_stale_hexdb():
    from turbulence_tracker.predicted_path import lookup_route
    notes = []
    r = lookup_route("KAL479", None, None, kal479_get_json, notes)  # probe at hexdb origin
    assert r["source"] == "adsb.lol" and r["destination"]["icao"] == "VVTS"
    assert any("RKSI-VVNB" in n and "out of date" in n for n in notes)


def test_lookup_route_skips_implausible_adsblol_route():
    from turbulence_tracker.predicted_path import lookup_route

    def implausible(url, params=None, method="GET", body=None, timeout=30):
        return kal479_get_json(url, params, method, body, timeout, plausible=False)
    r = lookup_route("KAL479", 30.0, 122.0, implausible, [])
    assert r["source"] == "hexdb.io" and r["destination"]["icao"] == "VVNB"


# ---------- planned outlook when the aircraft isn't visible ----------

EMPTY_WX = (pd.DataFrame(columns=["lat", "lon", "alt_ft", "intensity", "obs_time"]),
            pd.DataFrame())


def test_predict_planned_uses_newest_past_track_whole():
    out = predict("KAL036", None, None, 35000, 0, now=NOW, history_days=4,
                  get_json=fake_get_json, weather=EMPTY_WX, use_cache=False)
    assert out["ok"] and out["method"]["planned"]
    assert out["method"]["kind"] == "history" and out["method"]["icao24"] == "71c010"  # newest
    assert out["path"][0] == [EAST[0][0], EAST[0][1]] and out["path"][-1] == list(EAST[-1])
    # timed from departure at the planned cruise speed
    assert out["summary"]["next"]["nm"] == pytest.approx(480, abs=30)
    assert out["flown"] == []
    assert any("not visible" in n for n in out["notes"])


class _RateLimited(Exception):
    class response:
        status_code = 429


def test_predict_planned_falls_back_to_great_circle_when_rate_limited():
    def limited(url, params=None, method="GET", body=None, timeout=30):
        if "opensky" in url:
            raise _RateLimited("429 Too Many Requests")
        if url.endswith("/routeset"):
            # without a live position, adsb.lol is probed at hexdb's origin
            assert body["planes"][0]["lat"] == pytest.approx(33.6367)
        return fake_get_json(url, params, method, body, timeout)
    out = predict("KAL036", None, None, 35000, 0, now=NOW, history_days=2,
                  get_json=limited, weather=EMPTY_WX, use_cache=False)
    assert out["ok"] and out["method"] == {"kind": "great_circle", "planned": True, "flights_found": 0}
    assert out["path"][0] == pytest.approx([33.6367, -84.4281], abs=1e-3)
    assert out["path"][-1] == pytest.approx([37.4633, 126.44], abs=1e-3)
    assert any("rate limit" in n for n in out["notes"])
