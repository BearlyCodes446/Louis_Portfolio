"""Cloud cover at the aircraft's cruising level.

Weather radar only sees precipitation, and only over land with radar coverage.
To see clouds at flight level anywhere in the world, this module uses
numerical weather model output: cloud cover (%) on pressure levels from the
Open-Meteo forecast API (GFS / ECMWF / ICON blend, free, no key).

Flight level -> pressure
------------------------
Aircraft fly pressure altitudes, so a flight level maps to a pressure through
the ICAO standard atmosphere:

    troposphere (h <= 11 km):  p = 1013.25 * (1 - 2.25577e-5 * h) ** 5.25588
    stratosphere (h > 11 km):  p = 226.32 * exp(-1.576883e-4 * (h - 11000))

with h in metres. FL320 -> about 275 hPa. Open-Meteo publishes fixed levels
(..., 400, 300, 250, 200, ... hPa), so cloud cover at the cruise pressure is
interpolated linearly in log-pressure between the two levels around it.
"""

from __future__ import annotations

import math
from typing import Callable, Iterable, Optional

import numpy as np
import pandas as pd

OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
PRESSURE_LEVELS_HPA = (1000, 975, 950, 925, 900, 850, 800, 700, 600, 500,
                       400, 300, 250, 200, 150, 100, 70, 50, 30)
M_PER_FT = 0.3048
MAX_LOCATIONS_PER_CALL = 100


def pressure_hpa(alt_ft: float) -> float:
    """ICAO standard-atmosphere pressure (hPa) at a pressure altitude in feet."""
    h = float(alt_ft) * M_PER_FT
    if h <= 11000:
        return 1013.25 * (1 - 2.25577e-5 * h) ** 5.25588
    return 226.32 * math.exp(-1.576883e-4 * (h - 11000))


def bracketing_levels(p_hpa: float):
    """(upper, lower, weight) where upper < p <= lower in hPa and the value at
    p is (1 - weight) * value(lower) + weight * value(upper), linear in log p."""
    levels = sorted(PRESSURE_LEVELS_HPA, reverse=True)  # 1000 ... 30
    if p_hpa >= levels[0]:
        return levels[0], levels[0], 0.0
    if p_hpa <= levels[-1]:
        return levels[-1], levels[-1], 0.0
    for lo, up in zip(levels, levels[1:]):  # lo is the higher pressure
        if up <= p_hpa <= lo:
            w = (math.log(lo) - math.log(p_hpa)) / (math.log(lo) - math.log(up))
            return up, lo, w
    raise ValueError(p_hpa)


def _default_get_json(url, params=None, timeout=30, **_):
    import requests
    r = requests.get(url, params=params, timeout=timeout,
                     headers={"User-Agent": "turbulence-tracker/0.1 (portfolio project)"})
    r.raise_for_status()
    return r.json()


def cloud_cover_at(lats: Iterable[float], lons: Iterable[float], alt_ft: float,
                   times: Optional[Iterable] = None, now=None,
                   get_json: Callable = _default_get_json) -> pd.DataFrame:
    """Model cloud cover (%) at a flight level for a set of points.

    times: optional per-point UTC times (e.g. ETAs); defaults to `now`. The
    nearest forecast hour is used for each point.
    Returns DataFrame(lat, lon, time, cloud_pct, rh_pct, level_hpa).
    """
    lats = [float(x) for x in lats]
    lons = [float(x) for x in lons]
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    when = [now] * len(lats) if times is None else [pd.Timestamp(t) for t in times]
    when = [t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC") for t in when]

    p = pressure_hpa(alt_ft)
    up, lo, w = bracketing_levels(p)
    var = [f"cloud_cover_{lo}hPa", f"cloud_cover_{up}hPa",
           f"relative_humidity_{lo}hPa", f"relative_humidity_{up}hPa"]
    hours_ahead = max(1, int(np.ceil(max((t - now).total_seconds() for t in when) / 3600)) + 2)

    rows = []
    for start in range(0, len(lats), MAX_LOCATIONS_PER_CALL):
        la = lats[start:start + MAX_LOCATIONS_PER_CALL]
        lo_ = lons[start:start + MAX_LOCATIONS_PER_CALL]
        data = get_json(OPEN_METEO, params={
            "latitude": ",".join(f"{x:.3f}" for x in la),
            "longitude": ",".join(f"{x:.3f}" for x in lo_),
            "hourly": ",".join(dict.fromkeys(var)),
            "forecast_hours": min(hours_ahead, 48), "past_hours": 1, "timezone": "UTC",
        })
        if isinstance(data, dict):
            data = [data]
        for k, rec in enumerate(data):
            i = start + k
            h = rec["hourly"]
            t = pd.to_datetime(h["time"], utc=True)
            j = int(np.argmin(np.abs((t - when[i]).total_seconds())))

            def at_level(prefix, h=h, j=j):
                a, b = h.get(f"{prefix}_{lo}hPa"), h.get(f"{prefix}_{up}hPa")
                va = a[j] if a else None
                vb = b[j] if b else None
                if va is None or vb is None:
                    return va if vb is None else vb
                return (1 - w) * va + w * vb

            rows.append({"lat": lats[i], "lon": lons[i], "time": t[j],
                         "cloud_pct": at_level("cloud_cover"),
                         "rh_pct": at_level("relative_humidity"),
                         "level_hpa": round(p, 1)})
    return pd.DataFrame(rows, columns=["lat", "lon", "time", "cloud_pct", "rh_pct", "level_hpa"])


def grid_points(lat: float, lon: float, half_span_deg: float = 4.0, step_deg: float = 1.0):
    """Regular lat/lon grid centred on a point (longitude step widened with
    latitude so cells stay roughly square on the ground)."""
    lon_step = step_deg / max(0.25, math.cos(math.radians(lat)))
    n_lat = int(round(half_span_deg / step_deg))
    n_lon = int(round(half_span_deg / step_deg))
    lats, lons = [], []
    for a in range(-n_lat, n_lat + 1):
        for b in range(-n_lon, n_lon + 1):
            la = lat + a * step_deg
            if -89 < la < 89:
                lats.append(round(la, 3))
                lons.append(round(((lon + b * lon_step + 180) % 360) - 180, 3))
    return lats, lons, step_deg, lon_step


def cloud_grid(lat: float, lon: float, alt_ft: float, half_span_deg: float = 4.0,
               step_deg: float = 1.0, now=None, get_json: Callable = _default_get_json) -> dict:
    """Cloud cover at flight level on a grid around a point, JSON-ready."""
    lats, lons, dlat, dlon = grid_points(lat, lon, half_span_deg, step_deg)
    df = cloud_cover_at(lats, lons, alt_ft, now=now, get_json=get_json)
    return {
        "ok": True, "alt_ft": alt_ft, "level_hpa": round(pressure_hpa(alt_ft), 1),
        "cell_deg": [dlat, round(dlon, 4)],
        "valid": None if df.empty else df["time"].iloc[0].isoformat(),
        "cells": [{"lat": r.lat, "lon": r.lon,
                   "cloud": None if pd.isna(r.cloud_pct) else round(float(r.cloud_pct)),
                   "rh": None if pd.isna(r.rh_pct) else round(float(r.rh_pct))}
                  for r in df.itertuples()],
    }
