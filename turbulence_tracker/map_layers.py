"""JSON-ready turbulence layers for the radar map: advisory polygons and
pilot reports near the aircraft's cruising level, inside a map view."""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from . import fetch as awc
from .parse import parse_pireps

LEVEL_BAND_FT = 4000  # show reports/advisories within this of cruise


def _iso(t):
    return None if pd.isna(t) else pd.Timestamp(t).isoformat()


def _num(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) or pd.isna(x) else float(x)


def advisories_json(adv: pd.DataFrame, alt_ft: Optional[float], now: pd.Timestamp,
                    bbox=None, horizon_hr: float = 3.0):
    """Advisory polygons that touch the cruise level band and are valid now
    or within horizon_hr. bbox=(lat0, lon0, lat1, lon1) keeps only polygons
    overlapping the view."""
    out = []
    if adv is None or adv.empty:
        return out
    end = now + pd.Timedelta(hours=horizon_hr)
    for r in adv.itertuples():
        coords = list(r.coords or [])
        if len(coords) < 3:
            continue
        base, top = _num(r.base_ft), _num(r.top_ft)
        if alt_ft is not None:
            if base is not None and alt_ft < base - LEVEL_BAND_FT:
                continue
            if top is not None and alt_ft > top + LEVEL_BAND_FT:
                continue
        vf, vt = r.valid_from, r.valid_to
        if pd.notna(vt) and pd.Timestamp(vt) < now:
            continue
        if pd.notna(vf) and pd.Timestamp(vf) > end:
            continue
        if bbox is not None:
            lats = [c[0] for c in coords]
            lons = [c[1] for c in coords]
            lat0, lon0, lat1, lon1 = bbox
            if max(lats) < lat0 or min(lats) > lat1:
                continue
            if lon1 - lon0 < 360 and (max(lons) < lon0 or min(lons) > lon1):
                continue
        out.append({
            "source": r.source, "severity": r.severity, "hazard": r.hazard,
            "base_ft": base, "top_ft": top, "issuer": r.issuer,
            "valid_from": _iso(vf), "valid_to": _iso(vt),
            "current": (pd.isna(vf) or pd.Timestamp(vf) <= now),
            "coords": [[round(float(a), 3), round(float(b), 3)] for a, b in coords],
            "raw": (r.raw_text or "")[:400] if isinstance(r.raw_text, str) else None,
        })
    return out


def pireps_json(p: pd.DataFrame):
    out = []
    if p is None or p.empty:
        return out
    for r in p.itertuples():
        if pd.isna(r.lat) or pd.isna(r.lon):
            continue
        out.append({"lat": float(r.lat), "lon": float(r.lon), "alt_ft": _num(r.alt_ft),
                    "intensity": r.turb_intensity, "type": r.turb_type or None,
                    "base_ft": _num(r.turb_base_ft), "top_ft": _num(r.turb_top_ft),
                    "aircraft": r.aircraft, "time": _iso(r.obs_time), "raw": r.raw_text})
    return out


def turbulence_layer(bbox, alt_ft: Optional[float] = None, age_hours: float = 2.0,
                     now=None, get_json=None) -> dict:
    """Turbulence near cruise level inside bbox = (lat0, lon0, lat1, lon1)."""
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    lat0, lon0, lat1, lon1 = bbox
    params = {"format": "json", "age": age_hours, "inten": "lgt",
              "bbox": f"{lat0:.1f},{lon0:.1f},{lat1:.1f},{lon1:.1f}"}
    if alt_ft is not None:
        params["level"] = int(round(alt_ft / 100))
    us = awc.touches_north_america(bbox)  # PIREPs / US advisories only there
    if get_json is None:
        raw = awc._get_json("pirep", params) if us else []
        adv = awc.fetch_advisories(level_ft=alt_ft, bbox=bbox, thunderstorms=True)
    else:  # tests: raw dict of endpoint -> json
        raw = get_json("pirep", params) if us else []
        adv = get_json("advisories", None)
    return {"ok": True, "generated": now.isoformat(), "alt_ft": alt_ft,
            "advisories": advisories_json(adv, alt_ft, now, bbox),
            "pireps": pireps_json(parse_pireps(raw or []))}
