"""Unit tests for turbulence_tracker.py. They run offline: the network calls
are replaced with canned API responses.

    pytest turbulence_tracker/
"""

import math

import numpy as np
import pandas as pd
import pytest

from turbulence_tracker import turbulence_tracker as tt


# --- geometry: known answers -------------------------------------------------

def test_one_degree_of_latitude_is_about_60_nm():
    # 2*pi*R/360 with R = 3440.065 nm
    assert tt.haversine_nm(40, -75, 41, -75) == pytest.approx(60.04, abs=0.01)


def test_jfk_to_lax_distance():
    # published great-circle distance JFK-LAX is about 2,145 nm (3,974 km)
    d = tt.haversine_nm(40.6413, -73.7781, 33.9416, -118.4085)
    assert d == pytest.approx(2145, rel=0.005)


def test_haversine_is_vectorized():
    d = tt.haversine_nm(0, 0, np.array([0, 0, 1]), np.array([0, 1, 0]))
    assert d[0] == 0
    assert d[1] == pytest.approx(d[2])          # 1 deg lon = 1 deg lat at the equator


def test_bounding_box_contains_circle():
    lat, lon, r = 45.0, -90.0, 120.0
    lamin, lomin, lamax, lomax = tt.bounding_box(lat, lon, r)
    assert tt.haversine_nm(lat, lon, lamax, lon) == pytest.approx(r, rel=0.01)
    assert tt.haversine_nm(lat, lon, lat, lomax) >= r * 0.99


# --- intensity parsing --------------------------------------------------------

@pytest.mark.parametrize("code, expected", [
    ("NEG", 0), ("LGT", 1), ("MOD", 2), ("SEV", 3), ("EXTM", 4),
    ("LGT-MOD", 1.5), ("MOD-SEV", 2.5), ("OCNL MOD", 2), ("mod chop", 2),
])
def test_intensity_to_score(code, expected):
    assert tt.intensity_to_score(code) == expected


def test_intensity_unknown_is_nan():
    assert math.isnan(tt.intensity_to_score("UNKN"))
    assert math.isnan(tt.intensity_to_score(None))


def test_intensity_from_raw_pirep():
    raw = "DEN UA /OV DEN090030/TM 1830/FL350/TP B738/TB MOD CAT/RM ZDV"
    assert tt.intensity_from_raw(raw) == "MOD CAT"


# --- OpenSky parsing ---------------------------------------------------------

STATE = ["a1b2c3", "UAL123  ", "United States", 1765650000, 1765650001,
         -95.0, 40.0, 10668.0, False, 231.5, 270.0, 0.0, None, 10900.0,
         "1234", False, 0]


def test_parse_state_units():
    row = tt.parse_state(STATE)
    assert row["callsign"] == "UAL123"
    assert row["altitude_ft"] == pytest.approx(35000, abs=1)       # 10,668 m
    assert row["ground_speed_kt"] == pytest.approx(450, abs=0.5)   # 231.5 m/s


def test_get_flight_filters_by_callsign(monkeypatch):
    other = list(STATE)
    other[1], other[0] = "DAL9", "ffffff"
    grounded = list(STATE)
    grounded[8] = True

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"time": 1765650000, "states": [other, grounded, STATE]}

    monkeypatch.setattr(tt.requests, "get", lambda *a, **k: Resp())
    monkeypatch.delenv("OPENSKY_CLIENT_ID", raising=False)
    f = tt.get_flight(callsign="ual123")
    assert f["icao24"] == "a1b2c3" and not f["on_ground"]
    with pytest.raises(LookupError):
        tt.get_flight(callsign="NOPE1")


# --- PIREP parsing, filtering and scoring ------------------------------------

NOW = pd.Timestamp("2026-12-13T18:00:00Z")
RECORDS = [
    {"lat": 40.0, "lon": -94.0, "fltLvl": 350, "tbInt1": "MOD", "acType": "B738",
     "obsTime": int((NOW - pd.Timedelta(minutes=30)).timestamp()), "rawOb": "x"},
    {"lat": 41.0, "lon": -95.0, "fltLvl": "200", "tbInt1": None,
     "obsTime": "2026-12-13T17:00:00Z", "rawOb": "UA /OV XYZ/FL200/TB LGT"},
    {"lat": 45.0, "lon": -80.0, "fltLvl": 350, "tbInt1": "SEV", "obsTime": None},
    {"lat": 40.5, "lon": -95.5, "fltLvl": 300, "tbInt1": None, "rawOb": "no tb group"},
    {"lon": -95.0, "tbInt1": "SEV"},                       # no latitude -> dropped
]


def test_parse_pireps():
    df = tt.parse_pireps(RECORDS)
    assert len(df) == 3                                    # unreadable intensity dropped
    assert list(df["severity"]) == [2, 1, 3]
    assert df.loc[1, "altitude_ft"] == 20000


def test_nearby_reports_sorted_and_filtered():
    df = tt.nearby_reports(tt.parse_pireps(RECORDS), 40.0, -95.0, 150)
    assert len(df) == 2                                    # the 45N/80W report is too far
    assert df["distance_nm"].is_monotonic_increasing


def test_risk_score_known_answers():
    base = dict(lat=0.0, lon=0.0, intensity="", turb_type=None, ac_type=None, raw="")
    # one report on top of the aircraft, same altitude, right now -> its own severity
    one = pd.DataFrame([dict(base, distance_nm=0.0, altitude_ft=35000.0,
                             severity=3.0, obs_time=NOW)])
    score, w = tt.risk_score(one, 35000, now=NOW)
    assert score == pytest.approx(3.0) and w == pytest.approx(1.0)

    # two equally weighted reports (MOD and LGT) average to 1.5
    two = pd.DataFrame([dict(base, distance_nm=50.0, altitude_ft=35000.0,
                             severity=s, obs_time=NOW) for s in (2.0, 1.0)])
    score, w = tt.risk_score(two, 35000, now=NOW, radius_nm=150)
    assert score == pytest.approx(1.5)
    assert w == pytest.approx(2 * math.exp(-50 / 150))

    # a far-off, stale report counts for less than a close, fresh one
    mix = pd.DataFrame([
        dict(base, distance_nm=10.0, altitude_ft=35000.0, severity=1.0, obs_time=NOW),
        dict(base, distance_nm=140.0, altitude_ft=20000.0, severity=3.0,
             obs_time=NOW - pd.Timedelta(hours=2))])
    score, _ = tt.risk_score(mix, 35000, now=NOW)
    assert 1.0 < score < 1.1


def test_risk_score_empty():
    assert tt.risk_score(pd.DataFrame(), 35000) == (0.0, 0.0)


@pytest.mark.parametrize("score, label", [(0.2, "smooth"), (1.0, "light"),
                                          (2.0, "moderate"), (3.1, "severe")])
def test_risk_label(score, label):
    assert tt.risk_label(score) == label


def test_plot_map_writes_png(tmp_path):
    flight = tt.parse_state(STATE)
    near = tt.nearby_reports(tt.parse_pireps(RECORDS), 40.0, -95.0, 150)
    out = tt.plot_map(flight, near, 150, 1.6, tmp_path / "map.png")
    assert out == tmp_path / "map.png"
    assert out.stat().st_size > 10_000
