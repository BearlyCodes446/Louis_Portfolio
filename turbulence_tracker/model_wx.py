"""Model-based turbulence and cloud check at cruise level, anywhere in the world.

Pilot reports and US advisories are dense over North America and sparse
elsewhere: over Korea, China, the South China Sea and Vietnam there are almost
no PIREPs, so a route there would look "smooth" just because nobody reported.
This module fills the gap with numerical weather model output from Open-Meteo
(free, no key, global), at the pressure levels around the aircraft's flight
level (see clouds.py for the flight level -> pressure conversion):

Clear-air turbulence: vertical wind shear (VWS)
    Wind vectors at the two pressure levels around cruise, divided by their
    height difference (geopotential height), in knots per 1,000 ft. CAT
    forecasters use rough thresholds of ~4-6 kt/1000 ft for light-moderate
    and 6+ for moderate or worse. Model shear is smoothed over ~10-25 km grid
    cells, so real peaks are higher; the score below is a screening index,
    not a forecast of what the aircraft will feel.

Convective turbulence: CAPE + cloud at cruise
    Convective available potential energy (J/kg) says how strongly storms
    could develop; cloud cover at cruise level says whether cloud actually
    reaches the flight level. Both together point at thunderstorm tops near
    the aircraft (the South China Sea is a classic place for this).

Both are mapped onto the same 0-7 scale as risk.py (1 light, 2 moderate,
3.5 moderate-severe), and capped below "severe" because model data alone
shouldn't claim more than that.
"""

from __future__ import annotations

import math
from typing import Callable, Iterable, Optional

import numpy as np
import pandas as pd

from .clouds import (MAX_LOCATIONS_PER_CALL, OPEN_METEO, PRESSURE_LEVELS_HPA,
                     _default_get_json, bracketing_levels, pressure_hpa)

FT_PER_M = 3.28084
VWS_ONSET = 3.0          # kt/1000 ft where the shear index starts counting
VWS_PER_POINT = 2.0      # kt/1000 ft per score point above onset
VWS_CAP = 3.5            # max score from shear (moderate-severe)
CAPE_ONSET = 500.0       # J/kg
CAPE_PER_POINT = 600.0
CONV_CAP = 2.5


def _uv(speed, direction_deg):
    """Wind (speed, meteorological direction it blows FROM) -> (u, v)."""
    r = math.radians(direction_deg)
    return -speed * math.sin(r), -speed * math.cos(r)


def shear_kt_per_kft(s1, d1, z1_m, s2, d2, z2_m):
    """Vertical wind shear between two levels in kt per 1,000 ft."""
    if None in (s1, d1, z1_m, s2, d2, z2_m):
        return None
    dz_kft = abs(z2_m - z1_m) * FT_PER_M / 1000.0
    if dz_kft < 0.5:
        return None
    u1, v1 = _uv(s1, d1)
    u2, v2 = _uv(s2, d2)
    return math.hypot(u2 - u1, v2 - v1) / dz_kft


def shear_score(vws):
    if vws is None or not math.isfinite(vws):
        return 0.0
    return float(min(VWS_CAP, max(0.0, (vws - VWS_ONSET) / VWS_PER_POINT)))


def convective_score(cape, cloud_pct):
    if cape is None or not math.isfinite(cape) or cape < CAPE_ONSET:
        return 0.0
    base = min(CONV_CAP, (cape - CAPE_ONSET) / CAPE_PER_POINT)
    cloud = 0.0 if cloud_pct is None or not math.isfinite(cloud_pct) else cloud_pct
    return float(base * (0.4 + 0.6 * min(1.0, cloud / 60.0)))


def _shear_levels(p_hpa):
    """Two levels to take shear across: the ones around p, or the nearest pair."""
    up, lo, _ = bracketing_levels(p_hpa)
    if up != lo:
        return up, lo
    levels = sorted(PRESSURE_LEVELS_HPA, reverse=True)
    i = levels.index(up)
    return (levels[i + 1], up) if i + 1 < len(levels) else (up, levels[i - 1])


def model_at(lats: Iterable[float], lons: Iterable[float], alt_ft: float,
             times: Optional[Iterable] = None, now=None,
             get_json: Callable = _default_get_json) -> pd.DataFrame:
    """Model weather at a flight level for a set of points (one call per 100).

    Returns DataFrame(lat, lon, time, level_hpa, cloud_pct, vws, cape,
    shear_score, conv_score, score, label).
    """
    lats = [float(x) for x in lats]
    lons = [float(x) for x in lons]
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    when = [now] * len(lats) if times is None else [pd.Timestamp(t) for t in times]
    when = [t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC") for t in when]
    p = pressure_hpa(alt_ft)
    up, lo, w = bracketing_levels(p)
    s_up, s_lo = _shear_levels(p)
    lv = sorted({up, lo, s_up, s_lo})
    hourly = (["cape"] + [f"cloud_cover_{x}hPa" for x in lv] + [f"wind_speed_{x}hPa" for x in lv]
              + [f"wind_direction_{x}hPa" for x in lv] + [f"geopotential_height_{x}hPa" for x in lv])
    hours_ahead = max(2, int(max(((t - now).total_seconds() for t in when), default=0) // 3600) + 2)

    cols = ["lat", "lon", "time", "level_hpa", "cloud_pct", "vws", "cape",
            "shear_score", "conv_score", "score", "label"]
    rows = []
    for start in range(0, len(lats), MAX_LOCATIONS_PER_CALL):
        la_ = lats[start:start + MAX_LOCATIONS_PER_CALL]
        lo_ = lons[start:start + MAX_LOCATIONS_PER_CALL]
        data = get_json(OPEN_METEO, params={
            "latitude": ",".join(f"{x:.3f}" for x in la_),
            "longitude": ",".join(f"{((x + 180) % 360) - 180:.3f}" for x in lo_),
            "hourly": ",".join(hourly), "wind_speed_unit": "kn",
            "forecast_hours": min(hours_ahead, 48), "past_hours": 1, "timezone": "UTC",
        })
        if isinstance(data, dict):
            data = [data]
        for k, rec in enumerate(data):
            i = start + k
            h = rec["hourly"]
            t = pd.to_datetime(h["time"], utc=True)
            j = int(np.argmin(np.abs((t - when[i]).total_seconds())))

            def val(name, h=h, j=j):
                a = h.get(name)
                return None if not a or a[j] is None else float(a[j])

            c_up, c_lo = val(f"cloud_cover_{up}hPa"), val(f"cloud_cover_{lo}hPa")
            cloud = (c_lo if c_up is None else c_up if c_lo is None else (1 - w) * c_lo + w * c_up)
            vws = shear_kt_per_kft(val(f"wind_speed_{s_up}hPa"), val(f"wind_direction_{s_up}hPa"),
                                   val(f"geopotential_height_{s_up}hPa"),
                                   val(f"wind_speed_{s_lo}hPa"), val(f"wind_direction_{s_lo}hPa"),
                                   val(f"geopotential_height_{s_lo}hPa"))
            cape = val("cape")
            ss, cs = shear_score(vws), convective_score(cape, cloud)
            if max(ss, cs) <= 0:
                label = ""
            elif ss >= cs:
                label = f"model wind shear {vws:.0f} kt/1000 ft"
            else:
                label = f"model convection (CAPE {cape:.0f})"
            rows.append({"lat": lats[i], "lon": lons[i], "time": t[j], "level_hpa": round(p, 1),
                         "cloud_pct": cloud, "vws": vws, "cape": cape,
                         "shear_score": ss, "conv_score": cs, "score": max(ss, cs), "label": label})
    return pd.DataFrame(rows, columns=cols)


def segment_model(seg_lats, seg_lons, etas, alt_ft, now=None, every: int = 4,
                  get_json: Callable = _default_get_json):
    """Model weather for path segments, sampling every `every`-th segment at its
    ETA and giving each segment the value of the sample at or before it.

    Returns a DataFrame with one row per segment (same columns as model_at).
    """
    n = len(seg_lats)
    if n == 0:
        return pd.DataFrame(columns=["score", "label", "cloud_pct", "vws", "cape"])
    idx = list(range(0, n, every))
    m = model_at([seg_lats[i] for i in idx], [seg_lons[i] for i in idx], alt_ft,
                 times=[etas[i] for i in idx], now=now, get_json=get_json)
    owner = np.minimum(np.arange(n) // every, len(m) - 1)
    return m.iloc[owner].reset_index(drop=True)
