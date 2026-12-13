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


def fake_get_json(url, params=None, method="GET", body=None, timeout=30):
    if url.endswith("/routeset"):
        assert body["planes"][0]["callsign"] == "KAL036"
        return [{"callsign": "KAL036", "plausible": True, "_airports": [
            {"icao": "KATL", "iata": "ATL", "name": "Atlanta", "lat": 33.6367, "lon": -84.4281},
            {"icao": "RKSI", "iata": "ICN", "name": "Incheon", "lat": 37.4691, "lon": 126.451}]}]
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
    assert out["path"][-1] == pytest.approx([37.4691, 126.451], abs=1e-3)
