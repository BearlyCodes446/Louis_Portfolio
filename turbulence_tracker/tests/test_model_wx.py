"""Weather-model turbulence index (model_wx.py) and region gating for routes
outside North America (e.g. KAL479, Seoul to Ho Chi Minh City). Offline."""

import pandas as pd
import pytest

from turbulence_tracker import fetch
from turbulence_tracker.map_layers import turbulence_layer
from turbulence_tracker.model_wx import (convective_score, model_at, segment_model,
                                         shear_kt_per_kft, shear_score)
from turbulence_tracker.parse import parse_isigmets
from turbulence_tracker.risk import score_path

NOW = pd.Timestamp("2026-12-14T12:00:00Z")


# ---------- the physics ----------

def test_shear_zero_for_identical_winds():
    assert shear_kt_per_kft(50, 270, 10000, 50, 270, 11000) == pytest.approx(0)


def test_shear_pure_speed_change():
    # 30 kt more wind over 3,281 ft (1,000 m) = 9.1 kt per 1,000 ft
    assert shear_kt_per_kft(40, 270, 10000, 70, 270, 11000) == pytest.approx(30 / 3.28084)


def test_shear_direction_change():
    # 50 kt from the west vs 50 kt from the north: vector difference 70.7 kt
    assert shear_kt_per_kft(50, 270, 10000, 50, 0, 11000) == pytest.approx(
        50 * 2 ** 0.5 / 3.28084, rel=1e-6)


def test_shear_matches_open_meteo_sample():
    # Open-Meteo 20N 115E, 250 vs 200 hPa (checked by hand 2026-12-14)
    assert shear_kt_per_kft(42.6, 298, 10988.6, 53.8, 285, 12483.7) == pytest.approx(3.18, abs=0.01)


def test_shear_missing_or_degenerate_levels():
    assert shear_kt_per_kft(None, 270, 1, 2, 3, 4) is None
    assert shear_kt_per_kft(40, 270, 10000, 70, 270, 10100) is None  # < 500 ft apart


def test_scores_onset_and_caps():
    assert shear_score(None) == 0 and shear_score(3.0) == 0
    assert shear_score(5.0) == pytest.approx(1.0)        # light
    assert shear_score(7.0) == pytest.approx(2.0)        # moderate
    assert shear_score(50.0) == pytest.approx(3.5)       # capped below severe
    assert convective_score(400, 100) == 0
    assert convective_score(1100, 0) == pytest.approx(0.4)    # unstable, cloud below cruise
    assert convective_score(1100, 80) == pytest.approx(1.0)   # cloud reaches cruise
    assert convective_score(9000, 100) == pytest.approx(2.5)


# ---------- the Open-Meteo plumbing ----------

def fake_open_meteo(fast_wind_south_of=None):
    """Open-Meteo multi-location answer. Winds pick up with height south of a
    latitude (a jet-streak style shear zone), calm elsewhere."""
    calls = []

    def get_json(url, params=None, **_):
        calls.append(params)
        assert "api.open-meteo.com" in url and params["wind_speed_unit"] == "kn"
        hours = [(NOW + pd.Timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(-1, 6)]
        out = []
        for la in params["latitude"].split(","):
            sheared = fast_wind_south_of is not None and float(la) < fast_wind_south_of
            h = {"time": hours, "cape": [1500.0] * len(hours) if sheared else [100.0] * len(hours)}
            for var in params["hourly"].split(","):
                if var == "cape":
                    continue
                lvl = int(var.rsplit("_", 1)[1][:-3])
                if var.startswith("wind_speed"):
                    v = (20.0 + (300 - lvl) * 0.6) if sheared else 20.0
                elif var.startswith("wind_direction"):
                    v = 270.0
                elif var.startswith("geopotential"):
                    v = {150: 13600, 175: 12900, 200: 11800, 225: 11300, 250: 10400,
                         300: 9200, 350: 8100, 400: 7200}.get(lvl, 9000.0)
                else:  # cloud cover
                    v = 70.0 if sheared else 0.0
                h[var] = [v] * len(hours)
            out.append({"latitude": float(la), "hourly": h})
        return out if len(out) > 1 else out[0]
    return get_json, calls


def test_model_at_flags_shear_zone_only():
    gj, calls = fake_open_meteo(fast_wind_south_of=20)
    m = model_at([35, 15], [125, 110], 37000, now=NOW, get_json=gj)
    assert len(calls) == 1 and calls[0]["latitude"] == "35.000,15.000"
    calm, rough = m.iloc[0], m.iloc[1]
    assert calm["score"] == 0 and calm["label"] == ""
    assert rough["vws"] > 5 and rough["score"] > 1
    assert rough["label"].startswith("model ")
    assert rough["cloud_pct"] == pytest.approx(70)


def test_model_at_wraps_longitude():
    gj, calls = fake_open_meteo()
    model_at([10], [190], 35000, now=NOW, get_json=gj)
    assert calls[0]["longitude"] == "-170.000"


def test_segment_model_samples_and_fills_forward():
    gj, calls = fake_open_meteo(fast_wind_south_of=20)
    lats = [30, 28, 26, 24, 22, 18, 16]
    etas = [NOW + pd.Timedelta(minutes=10 * i) for i in range(len(lats))]
    m = segment_model(lats, [120] * len(lats), etas, 37000, now=NOW, every=3, get_json=gj)
    assert len(m) == len(lats)
    assert calls[0]["latitude"].count(",") == 2          # samples at 0, 3, 6
    assert list(m["score"] > 0) == [False] * 6 + [True]   # 6 takes sample 6 (16N)


def test_score_path_takes_max_with_model_and_survives_model_failure():
    lats, lons = [37.5, 10.8], [126.4, 106.7]                 # ICN -> SGN, ~1,900 nm

    def model(mid_lats, mid_lons, etas):
        s = [2.0 if la < 20 else 0.0 for la in mid_lats]
        return pd.DataFrame({"score": s, "label": ["model wind shear 7 kt/1000 ft" if x else ""
                                                   for x in s],
                             "cloud_pct": [50.0] * len(s), "vws": [7.0] * len(s),
                             "cape": [0.0] * len(s)})
    seg, summary = score_path(lats, lons, 37000, now=NOW, speed_kt=480, model=model)
    south = seg["mid_lat"] < 20
    assert (seg.loc[south, "score"] == 2.0).all() and (seg.loc[~south, "score"] == 0).all()
    assert "cloud_pct" in seg and "vws" in seg
    assert summary["all"]["worst"]["model"].startswith("model wind shear")
    assert summary["next"]["max"] == 0  # first hour is north of 20N

    def broken(*_):
        raise RuntimeError("no network")
    seg2, _ = score_path(lats, lons, 37000, now=NOW, speed_kt=480, model=broken)
    assert (seg2["score"] == 0).all() and (seg2["model_score"] == 0).all()


# ---------- region gating ----------

def test_touches_north_america():
    assert fetch.touches_north_america((30, -100, 40, -80))        # CONUS
    assert fetch.touches_north_america((50, -175, 60, -150))       # Alaska / Bering
    assert not fetch.touches_north_america((8, 104, 40, 129))      # ICN -> SGN
    assert fetch.touches_north_america((30, -180, 60, 180))        # Pacific crossing, wrapped
    assert fetch.touches_north_america(None)


class _Session:
    def __init__(self):
        self.endpoints = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.endpoints.append(url.rsplit("/", 1)[1])

        class R:
            status_code = 204
            content = b""

            def raise_for_status(self):
                pass

            def json(self):
                return None
        return R()


def test_fetch_advisories_skips_us_products_outside_north_america():
    s = _Session()
    fetch.fetch_advisories(level_ft=37000, session=s, bbox=(8, 104, 40, 129), thunderstorms=True)
    assert s.endpoints == ["isigmet"]
    s = _Session()
    fetch.fetch_advisories(level_ft=37000, session=s, bbox=(30, -100, 40, -80))
    assert sorted(set(s.endpoints)) == ["airsigmet", "gairmet", "isigmet"]


def test_isigmet_thunderstorms_scored_mod_sev():
    raw = [{"firId": "ZJSA", "hazard": "TS", "qualifier": "EMBD", "top": 30000,
            "validTimeFrom": 1797220800, "validTimeTo": 1797235200,
            "coords": [{"lat": 15, "lon": 110}, {"lat": 19, "lon": 110}, {"lat": 19, "lon": 114}]},
           {"firId": "ZSHA", "hazard": "TURB", "qualifier": "SEV", "base": 16000, "top": 37000,
            "coords": [{"lat": 30, "lon": 120}, {"lat": 33, "lon": 120}, {"lat": 33, "lon": 124}]},
           {"firId": "VVHM", "hazard": "VA", "coords": []}]
    assert list(parse_isigmets(raw)["hazard"]) == ["TURB"]                 # default unchanged
    both = parse_isigmets(raw, hazard=("TURB", "TS"))
    assert list(both["hazard"]) == ["TS", "TURB"]
    assert list(both["severity"]) == ["MOD-SEV", "SEV"]


def test_turbulence_layer_skips_pireps_outside_north_america():
    def fake(endpoint, params):
        if endpoint == "pirep":
            raise AssertionError("PIREPs aren't requested over Asia")
        return pd.DataFrame()
    out = turbulence_layer((8, 104, 40, 129), 37000, now=NOW, get_json=fake)
    assert out["pireps"] == [] and out["advisories"] == []
