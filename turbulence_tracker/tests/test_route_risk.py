"""Unit tests against known answers. Run: python -m pytest turbulence_tracker/tests"""

import numpy as np
import pandas as pd
import pytest

from turbulence_tracker.geo import (EARTH_RADIUS_NM, great_circle_points, haversine_nm,
                                    point_in_polygon, route_segments)
from turbulence_tracker.risk import (ScoringParams, intensity_to_score, score_route,
                                     tail_risk)
from turbulence_tracker.sample_data import sample_inputs
from turbulence_tracker.sources import (advisories_from_airsigmet_json, airport,
                                        parse_altitude_ft, pireps_from_json)

JFK, LAX = airport("KJFK", fetch=False), airport("KLAX", fetch=False)


# ---------- geometry ----------

def test_quarter_meridian_distance():
    # equator to pole is a quarter of the circumference: pi/2 * R
    assert haversine_nm(0, 0, 90, 0) == pytest.approx(np.pi / 2 * EARTH_RADIUS_NM)


def test_one_degree_of_latitude_is_about_60_nm():
    assert haversine_nm(0, 0, 1, 0) == pytest.approx(60.04, abs=0.05)


def test_jfk_lax_distance():
    # published great-circle distance JFK-LAX is 2,145 nm (2,475 statute miles)
    assert haversine_nm(JFK[1], JFK[2], LAX[1], LAX[2]) == pytest.approx(2145, abs=5)


def test_equator_midpoint():
    lat, lon = great_circle_points(0, 0, 0, 90, 3)
    assert lat[1] == pytest.approx(0, abs=1e-9)
    assert lon[1] == pytest.approx(45)


def test_great_circle_crosses_antimeridian():
    lat, lon = great_circle_points(0, 170, 0, -170, 3)
    assert abs(lon[1]) == pytest.approx(180)


def test_segments_cover_route():
    seg = route_segments(JFK[1], JFK[2], LAX[1], LAX[2], 25)
    assert seg["length_nm"].sum() == pytest.approx(seg["total_nm"])
    assert len(seg["mid_lat"]) == int(np.ceil(seg["total_nm"] / 25))
    # midpoints are equally spaced along track
    d = haversine_nm(seg["mid_lat"][:-1], seg["mid_lon"][:-1],
                     seg["mid_lat"][1:], seg["mid_lon"][1:])
    assert np.allclose(d, seg["length_nm"][0], rtol=1e-6)


def test_point_in_polygon():
    sq_lat, sq_lon = [0, 0, 10, 10], [0, 10, 10, 0]
    assert point_in_polygon(5, 5, sq_lat, sq_lon)
    assert not point_in_polygon(15, 5, sq_lat, sq_lon)
    # polygon straddling the antimeridian
    assert point_in_polygon(5, 179.5, [0, 0, 10, 10], [178, -178, -178, 178])


# ---------- intensity and tail measures ----------

@pytest.mark.parametrize("label,score", [
    ("NEG", 0), ("LGT", 1), ("lgt-mod", 2), ("MOD", 3), ("MOD-SEV", 4),
    ("SEV", 5), ("EXTM", 7), ("OCNL MOD", 3), ("???", np.nan)])
def test_intensity_scale(label, score):
    got = intensity_to_score(label)
    assert (np.isnan(got) and np.isnan(score)) or got == score


def test_tail_risk_known_answer():
    # scores 1..100: 95th percentile (linear) = 95.05, ES = mean of 96..100 = 98
    var, es = tail_risk(np.arange(1, 101), 0.95)
    assert var == pytest.approx(95.05)
    assert es == pytest.approx(98.0)


def test_tail_risk_constant_route():
    var, es = tail_risk(np.full(40, 2.0))
    assert var == es == 2.0


# ---------- scoring ----------

WHEN = pd.Timestamp("2026-12-13T18:00Z")


def _one_pirep(lat, lon, alt, intensity="MOD", age_hr=0.0):
    return pd.DataFrame({"lat": [lat], "lon": [lon], "alt_ft": [alt],
                         "intensity": [intensity],
                         "obs_time": [WHEN - pd.Timedelta(hours=age_hr)]})


def test_no_data_means_smooth():
    rr = score_route(JFK, LAX, 35000, when=WHEN)
    assert rr.summary["max"] == 0 and rr.summary["level"] == "smooth"


def test_pirep_on_route_at_cruise_scores_full_intensity():
    seg = route_segments(JFK[1], JFK[2], LAX[1], LAX[2], 25)
    i = 40
    rr = score_route(JFK, LAX, 35000,
                     pireps=_one_pirep(seg["mid_lat"][i], seg["mid_lon"][i], 35000),
                     when=WHEN)
    assert rr.segments["score"].iloc[i] == pytest.approx(3.0)


def test_pirep_kernels_known_values():
    # one scale away horizontally, vertically and in time -> 3 * e^-0.5 * e^-0.5 * e^-1
    p = ScoringParams()
    seg = route_segments(0, 0, 0, 10, 25)
    mid_lat, mid_lon = seg["mid_lat"][5], seg["mid_lon"][5]
    north = mid_lat + p.horiz_scale_nm / 60.04  # ~60 nm due north
    rr = score_route(("A", 0, 0), ("B", 0, 10), 35000,
                     pireps=_one_pirep(north, mid_lon, 35000 + p.vert_scale_ft,
                                       age_hr=p.time_scale_hr),
                     when=WHEN, params=p)
    expected = 3 * np.exp(-0.5) * np.exp(-0.5) * np.exp(-1)
    assert rr.segments["score"].iloc[5] == pytest.approx(expected, rel=1e-3)


def test_far_pirep_ignored():
    rr = score_route(("A", 0, 0), ("B", 0, 10), 35000,
                     pireps=_one_pirep(5.0, 5.0, 35000, "SEV"), when=WHEN)  # ~300 nm off
    assert rr.summary["max"] == 0


def test_advisory_altitude_and_time_filters():
    box = {"kind": "SIGMET", "intensity": "SEV", "lats": [-1, -1, 1, 1],
           "lons": [4, 6, 6, 4], "base_ft": 30000, "top_ft": 39000,
           "valid_from": WHEN - pd.Timedelta(hours=1),
           "valid_to": WHEN + pd.Timedelta(hours=1)}
    adv = pd.DataFrame([box])
    route = (("A", 0, 0), ("B", 0, 10))
    hit = score_route(*route, 35000, advisories=adv, when=WHEN)
    assert hit.summary["max"] == 5
    assert "SIGMET" in set(hit.segments["advisories"])
    assert score_route(*route, 20000, advisories=adv, when=WHEN).summary["max"] == 0
    later = WHEN + pd.Timedelta(hours=5)
    assert score_route(*route, 35000, advisories=adv, when=later).summary["max"] == 0


def test_sample_route_tail_exceeds_mean():
    pireps, adv, when = sample_inputs()
    rr = score_route(JFK, LAX, 35000, pireps, adv, when)
    s = rr.summary
    assert s["es"] >= s["var"] >= s["mean"]
    assert s["max"] == 5  # SIGMET box sits on the route
    # the low-level G-AIRMET must not touch a FL350 route
    assert not rr.segments["advisories"].str.contains("TURB-LO").any()


# ---------- parsers ----------

@pytest.mark.parametrize("raw,ft", [(350, 35000), ("FL240", 24000), (28000, 28000),
                                    ("SFC", 0), ("XYZ", np.nan)])
def test_parse_altitude(raw, ft):
    got = parse_altitude_ft(raw)
    assert (np.isnan(got) and np.isnan(ft)) or got == ft


def test_pirep_parser_splits_two_layers():
    rows = [{"lat": 40, "lon": -100, "fltLvl": 350, "obsTime": 1765648800,
             "tbInt1": "MOD", "tbBas1": 330, "tbTop1": 370, "tbInt2": "LGT",
             "rawOb": "UA /OV ..."}]
    df = pireps_from_json(rows)
    assert list(df["intensity"]) == ["MOD", "LGT"]
    assert df["alt_ft"].iloc[0] == 35000   # midpoint of 33,000-37,000
    assert df["alt_ft"].iloc[1] == 35000   # falls back to flight level


def test_airsigmet_parser_keeps_turbulence_only():
    poly = [{"lat": 0, "lon": 0}, {"lat": 0, "lon": 1}, {"lat": 1, "lon": 1}]
    rows = [{"airSigmetType": "SIGMET", "hazard": "TURB", "coords": poly,
             "altitudeLow1": 28000, "altitudeHi1": 40000},
            {"airSigmetType": "SIGMET", "hazard": "CONVECTIVE", "coords": poly}]
    df = advisories_from_airsigmet_json(rows)
    assert len(df) == 1 and df["intensity"].iloc[0] == "SEV"


def test_accepts_data_pull_module_columns():
    # column names produced by the package's fetch/parse module
    seg = route_segments(0, 0, 0, 10, 25)
    pireps = pd.DataFrame({"lat": [seg["mid_lat"][3]], "lon": [seg["mid_lon"][3]],
                           "alt_ft": [35000], "turb_intensity": ["MOD"], "obs_time": [WHEN]})
    adv = pd.DataFrame([{"coords": [(-1, 6), (-1, 8), (1, 8), (1, 6)], "severity": "SEV",
                         "source": "SIGMET", "base_ft": float("nan"), "top_ft": float("nan"),
                         "valid_from": WHEN - pd.Timedelta(hours=1),
                         "valid_to": WHEN + pd.Timedelta(hours=1)}])
    rr = score_route(("A", 0, 0), ("B", 0, 10), 35000, pireps, adv, WHEN)
    assert rr.segments["score"].iloc[3] == pytest.approx(3.0)
    assert rr.summary["max"] == 5
    assert "SIGMET" in set(rr.segments["advisories"])
