"""Fetch and normalise turbulence data from the aviationweather.gov Data API.

The scorer in risk.py only needs tidy DataFrames; this module turns raw API
JSON into them. Parsers are written defensively because the API's JSON field
names are not formally documented in its OpenAPI spec. If a dedicated data
pull module exists in this package, feed its DataFrames to score_route
directly instead.
"""

import re

import numpy as np
import pandas as pd

API = "https://aviationweather.gov/api/data"

# A small built-in table so common routes work offline. (ICAO: lat, lon)
AIRPORTS = {
    "KATL": (33.6367, -84.4281), "KBOS": (42.3643, -71.0052),
    "KDEN": (39.8617, -104.6732), "KDFW": (32.8968, -97.0380),
    "KEWR": (40.6925, -74.1687), "KIAH": (29.9844, -95.3414),
    "KJFK": (40.6398, -73.7789), "KLAS": (36.0801, -115.1522),
    "KLAX": (33.9425, -118.4081), "KLGA": (40.7772, -73.8726),
    "KMCO": (28.4294, -81.3090), "KMIA": (25.7932, -80.2906),
    "KMSP": (44.8820, -93.2218), "KORD": (41.9786, -87.9048),
    "KPHL": (39.8719, -75.2411), "KPHX": (33.4343, -112.0116),
    "KSEA": (47.4490, -122.3093), "KSFO": (37.6190, -122.3749),
    "KSLC": (40.7884, -111.9778), "KIAD": (38.9445, -77.4558),
    "EGLL": (51.4706, -0.4619), "LFPG": (49.0097, 2.5479),
    "EDDF": (50.0333, 8.5706), "RJTT": (35.5523, 139.7800),
    "CYYZ": (43.6772, -79.6306), "PHNL": (21.3187, -157.9224),
}


def _get_json(endpoint, params, timeout=30):
    import requests  # imported lazily so offline use needs no network deps
    r = requests.get(f"{API}/{endpoint}", params=params, timeout=timeout,
                     headers={"User-Agent": "turbulence-tracker (portfolio project)"})
    r.raise_for_status()
    return r.json() if r.text.strip() else []


def airport(code, fetch=True):
    """Return (code, lat, lon) for an ICAO code, using the built-in table first."""
    code = code.strip().upper()
    if len(code) == 3:          # allow "JFK" for US airports
        code = "K" + code
    if code in AIRPORTS:
        lat, lon = AIRPORTS[code]
        return code, lat, lon
    if not fetch:
        raise KeyError(f"{code} not in built-in airport table")
    rows = _get_json("airport", {"ids": code, "format": "json"})
    if not rows:
        raise KeyError(f"airport {code} not found")
    return code, float(rows[0]["lat"]), float(rows[0]["lon"])


def parse_altitude_ft(value):
    """Turn API altitude values into feet.

    Accepts feet (35000), flight levels as ints (350) or strings ("FL350"),
    and "SFC"/"SURFACE" -> 0. Returns NaN for anything else.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return np.nan
    if isinstance(value, str):
        v = value.strip().upper()
        if v in ("SFC", "SURFACE", "GND"):
            return 0.0
        m = re.fullmatch(r"FL?(\d{2,3})", v)
        if m:
            return float(m.group(1)) * 100
        try:
            value = float(v)
        except ValueError:
            return np.nan
    value = float(value)
    return value * 100 if value < 1000 else value  # small numbers are flight levels


def _epoch_or_iso(x):
    if x is None:
        return pd.NaT
    if isinstance(x, (int, float)):
        return pd.to_datetime(x, unit="s", utc=True)
    return pd.to_datetime(x, utc=True, errors="coerce")


def pireps_from_json(rows):
    """Normalise /pirep JSON to lat, lon, alt_ft, intensity, obs_time, raw.

    A report can carry two turbulence groups (tbInt1/tbInt2); each becomes a
    row. The layer midpoint (tbBas/tbTop) is used when given, otherwise the
    reporting flight level.
    """
    out = []
    for r in rows or []:
        flt = parse_altitude_ft(r.get("fltLvl"))
        for k in ("1", "2"):
            inten = r.get(f"tbInt{k}")
            if not inten:
                continue
            bas = parse_altitude_ft(r.get(f"tbBas{k}"))
            top = parse_altitude_ft(r.get(f"tbTop{k}"))
            alt = np.nanmean([bas, top]) if not (np.isnan(bas) and np.isnan(top)) else flt
            out.append({"lat": r.get("lat"), "lon": r.get("lon"), "alt_ft": alt,
                        "intensity": inten, "obs_time": _epoch_or_iso(r.get("obsTime")),
                        "raw": r.get("rawOb")})
    return pd.DataFrame(out, columns=["lat", "lon", "alt_ft", "intensity", "obs_time", "raw"])


def _coords(r):
    c = r.get("coords") or []
    lats = [float(p["lat"]) for p in c]
    lons = [float(p["lon"]) for p in c]
    return lats, lons


def advisories_from_airsigmet_json(rows):
    """Normalise /airsigmet JSON (turbulence only) to advisory rows.

    SIGMETs for turbulence are issued for severe-or-greater, AIRMET Tango for
    moderate, so those are the intensities assigned.
    """
    out = []
    for r in rows or []:
        if "TURB" not in str(r.get("hazard", "")).upper():
            continue
        kind = str(r.get("airSigmetType", "SIGMET")).upper()
        lats, lons = _coords(r)
        if len(lats) < 3:
            continue
        out.append({"kind": kind, "lats": lats, "lons": lons,
                    "base_ft": parse_altitude_ft(r.get("altitudeLow1")),
                    "top_ft": parse_altitude_ft(r.get("altitudeHi1")),
                    "intensity": "SEV" if "SIGMET" in kind else "MOD",
                    "valid_from": _epoch_or_iso(r.get("validTimeFrom")),
                    "valid_to": _epoch_or_iso(r.get("validTimeTo"))})
    return pd.DataFrame(out)


def advisories_from_gairmet_json(rows, valid_window_hr=3):
    """Normalise /gairmet JSON (TURB-HI / TURB-LO) to advisory rows.

    G-AIRMET snapshots are valid at one time; we treat each as valid for
    +/- half of the 3-hour snapshot interval.
    """
    out = []
    for r in rows or []:
        hz = str(r.get("hazard", "")).upper()
        if "TURB" not in hz:
            continue
        lats, lons = _coords(r)
        if len(lats) < 3:
            continue
        t = _epoch_or_iso(r.get("validTime"))
        half = pd.Timedelta(hours=valid_window_hr / 2)
        out.append({"kind": f"G-AIRMET {hz}", "lats": lats, "lons": lons,
                    "base_ft": parse_altitude_ft(r.get("base")),
                    "top_ft": parse_altitude_ft(r.get("top")),
                    "intensity": r.get("severity") or "MOD",
                    "valid_from": t - half if pd.notna(t) else pd.NaT,
                    "valid_to": t + half if pd.notna(t) else pd.NaT})
    return pd.DataFrame(out)


def fetch_pireps(bbox, age_hr=3):
    """PIREPs in a lat/lon box: bbox = (lat0, lon0, lat1, lon1)."""
    b = ",".join(f"{x:.2f}" for x in bbox)
    return pireps_from_json(_get_json("pirep", {"format": "json", "age": age_hr, "bbox": b}))


def fetch_advisories():
    """Current turbulence SIGMETs/AIRMETs plus G-AIRMET TURB-HI and TURB-LO."""
    frames = [advisories_from_airsigmet_json(
        _get_json("airsigmet", {"format": "json", "hazard": "turb"}))]
    for hz in ("turb-hi", "turb-lo"):
        frames.append(advisories_from_gairmet_json(
            _get_json("gairmet", {"format": "json", "hazard": hz})))
    frames = [f for f in frames if len(f)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def route_bbox(o_lat, o_lon, d_lat, d_lon, pad_deg=3.0):
    """Lat/lon box around a route, padded. Good enough for CONUS routes;
    long great circles bulge poleward, so pad more for transoceanic legs."""
    from .geo import great_circle_points
    lats, lons = great_circle_points(o_lat, o_lon, d_lat, d_lon, 50)
    return (lats.min() - pad_deg, lons.min() - pad_deg,
            lats.max() + pad_deg, lons.max() + pad_deg)
