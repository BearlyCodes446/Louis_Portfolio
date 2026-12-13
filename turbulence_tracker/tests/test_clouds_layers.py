"""Offline tests for clouds at flight level and the map turbulence layer."""

import math

import pandas as pd
import pytest

from turbulence_tracker.clouds import (bracketing_levels, cloud_cover_at, cloud_grid,
                                       grid_points, pressure_hpa)
from turbulence_tracker.map_layers import advisories_json, turbulence_layer
from turbulence_tracker.parse import parse_gairmets, parse_isigmets

NOW = pd.Timestamp("2026-12-13T20:20:00Z")


# ---------- standard atmosphere ----------

def test_pressure_at_sea_level_and_tropopause():
    assert pressure_hpa(0) == pytest.approx(1013.25)
    assert pressure_hpa(11000 / 0.3048) == pytest.approx(226.32, abs=0.05)


def test_pressure_at_common_flight_levels():
    # ICAO table: FL300 ~ 300.9 hPa, FL340 ~ 250.0 hPa, FL390 ~ 196.8 hPa
    assert pressure_hpa(30000) == pytest.approx(300.9, abs=0.5)
    assert pressure_hpa(34000) == pytest.approx(250.0, abs=0.5)
    assert pressure_hpa(39000) == pytest.approx(196.8, abs=0.5)


def test_bracketing_levels_log_pressure_weight():
    up, lo, w = bracketing_levels(math.sqrt(300 * 250))  # geometric mean
    assert (up, lo) == (250, 300)
    assert w == pytest.approx(0.5)


# ---------- Open-Meteo parsing ----------

def fake_open_meteo(url, params=None, **_):
    lats = params["latitude"].split(",")
    hourly_vars = params["hourly"].split(",")
    times = ["2026-12-13T19:00", "2026-12-13T20:00", "2026-12-13T21:00", "2026-12-13T22:00"]
    out = []
    for i, _ in enumerate(lats):
        h = {"time": times}
        for v in hourly_vars:
            # 300 hPa: 0/40/80/100 %, 250 hPa: 0/20/40/60 %; RH constant 50
            if v == "cloud_cover_300hPa":
                h[v] = [0, 40, 80, 100]
            elif v == "cloud_cover_250hPa":
                h[v] = [0, 20, 40, 60]
            else:
                h[v] = [50, 50, 50, 50]
        out.append({"latitude": float(lats[i]), "hourly": h})
    return out if len(out) > 1 else out[0]


def test_cloud_cover_interpolates_and_picks_nearest_hour():
    alt = 32000  # ~274.5 hPa, between 300 and 250
    up, lo, w = bracketing_levels(pressure_hpa(alt))
    df = cloud_cover_at([50, 51], [-95, -96], alt, now=NOW, get_json=fake_open_meteo)
    assert len(df) == 2
    # 20:20 -> nearest hour 20:00: (1-w)*40 + w*20
    assert df["cloud_pct"].iloc[0] == pytest.approx((1 - w) * 40 + w * 20)
    # with an ETA 90 minutes out -> 21:50 -> nearest 22:00
    df2 = cloud_cover_at([50], [-95], alt, times=[NOW + pd.Timedelta(minutes=90)],
                         now=NOW, get_json=fake_open_meteo)
    assert df2["cloud_pct"].iloc[0] == pytest.approx((1 - w) * 100 + w * 60)


def test_grid_points_and_cloud_grid():
    lats, lons, dlat, dlon = grid_points(50, -95, 2, 1)
    assert len(lats) == 25 and dlat == 1 and dlon == pytest.approx(1 / math.cos(math.radians(50)))
    g = cloud_grid(50, -95, 32000, half_span_deg=2, now=NOW, get_json=fake_open_meteo)
    assert g["ok"] and len(g["cells"]) == 25 and g["level_hpa"] == pytest.approx(274.5, abs=0.5)


# ---------- turbulence layer ----------

GAIRMET = [{"tag": "6W", "validTime": "2026-12-13T21:00:00.000Z", "hazard": "TURB-HI",
            "severity": "MOD", "top": "310", "base": "180",
            "coords": [{"lat": "40.36", "lon": "-86.89"}, {"lat": "39.52", "lon": "-84.80"},
                       {"lat": "37.14", "lon": "-86.26"}, {"lat": "40.36", "lon": "-86.89"}]}]
ISIGMET = [{"firId": "ENOB", "validTimeFrom": 1797177600, "validTimeTo": 1797192000,
            "hazard": "TURB", "qualifier": "SEV", "base": 24000, "top": 35000,
            "coords": [{"lon": 0, "lat": 63.25}, {"lon": 0, "lat": 66.167},
                       {"lon": 4.667, "lat": 63.717}, {"lon": 0, "lat": 63.25}]}]


def test_advisories_filtered_by_level_time_and_view():
    adv = pd.concat([parse_gairmets(GAIRMET), parse_isigmets(ISIGMET)], ignore_index=True)
    conus = (24, -130, 50, -60)
    # FL300 inside the G-AIRMET band (18-31k); the ISIGMET is outside the view
    out = advisories_json(adv, 30000, NOW, conus)
    assert [a["source"] for a in out] == ["G-AIRMET"]
    assert out[0]["severity"] == "MOD" and out[0]["coords"][0] == [40.36, -86.89]
    # FL390 is more than 4,000 ft above the G-AIRMET top (31k)
    assert advisories_json(adv, 39000, NOW, conus) == []
    # the ISIGMET (valid 16-20Z) shows over Norway at 19Z...
    world = (-90, -180, 90, 180)
    at19 = pd.Timestamp("2026-12-13T19:00:00Z")
    assert {a["source"] for a in advisories_json(adv, 30000, at19, world)} == {"G-AIRMET", "ISIGMET"}
    # ...but not at 20:20Z, after it expired
    assert {a["source"] for a in advisories_json(adv, 30000, NOW, world)} == {"G-AIRMET"}


def test_turbulence_layer_shapes_pireps():
    pirep = [{"obsTime": 1797191640, "acType": "B739", "lat": 30.64, "lon": -88.73, "fltLvl": 340,
              "tbInt1": "MOD", "tbType1": "CAT", "tbInt2": "", "rawOb": "MOB UA /TB CONS MOD CAT"}]

    def fake(endpoint, params):
        if endpoint == "pirep":
            assert params["level"] == 340 and params["inten"] == "lgt"
            return pirep
        return parse_gairmets(GAIRMET)

    out = turbulence_layer((24, -130, 50, -60), 34000, now=NOW, get_json=fake)
    assert out["pireps"][0]["intensity"] == "MOD" and out["pireps"][0]["alt_ft"] == 34000
    assert len(out["advisories"]) == 1
