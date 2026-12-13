"""HTTP layer for the aviationweather.gov Data API.

Each ``fetch_*`` function downloads JSON and hands it to the matching
pure ``parse_*`` function, so the parsing logic can be unit-tested
against saved responses without touching the network.

API reference: https://aviationweather.gov/data/api/
"""

from __future__ import annotations

from typing import Any, Optional

import pandas as pd
import requests

from .parse import (
    ADVISORY_COLUMNS,
    parse_gairmets,
    parse_isigmets,
    parse_pireps,
    parse_sigmets,
)

BASE_URL = "https://aviationweather.gov/api/data"
USER_AGENT = "turbulence-tracker/0.1 (portfolio project)"
DEFAULT_TIMEOUT = 20  # seconds


def _get_json(endpoint: str, params: dict[str, Any],
              session: Optional[requests.Session] = None,
              timeout: float = DEFAULT_TIMEOUT) -> list:
    """GET ``{BASE_URL}/{endpoint}`` with ``format=json`` and return a list.

    The API answers 204 No Content when nothing matches, which is
    returned here as an empty list. Other HTTP errors are raised.
    """
    query = {k: v for k, v in params.items() if v is not None}
    query.setdefault("format", "json")
    http = session or requests
    resp = http.get(f"{BASE_URL}/{endpoint}", params=query,
                    headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if resp.status_code == 204 or not resp.content:
        return []
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        # Some endpoints wrap results ({"data": [...]}) or return GeoJSON.
        data = data.get("data", data.get("features", [data]))
    return list(data)


def fetch_pireps(station: Optional[str] = None, distance_nm: Optional[float] = None,
                 age_hours: Optional[float] = None, level_ft: Optional[float] = None,
                 min_intensity: Optional[str] = None, date: Optional[str] = None,
                 turbulence_only: bool = True,
                 session: Optional[requests.Session] = None) -> pd.DataFrame:
    """Pilot reports (PIREPs/AIREPs) as a DataFrame, one row per turbulence layer.

    Parameters map to the API's ``id``, ``distance``, ``age``, ``level``
    (searched +-3000 ft), ``inten`` (``"lgt"``, ``"mod"`` or ``"sev"``)
    and ``date`` (``yyyymmdd_hhmm`` or ISO 8601) query parameters.
    ``level_ft`` is in feet; the API takes it in hundreds of feet.
    """
    level = None if level_ft is None else int(round(level_ft / 100))
    raw = _get_json("pirep", {
        "id": station, "distance": distance_nm, "age": age_hours,
        "level": level,
        "inten": min_intensity.lower() if min_intensity else None,
        "date": date,
    }, session)
    return parse_pireps(raw, turbulence_only=turbulence_only)


def fetch_sigmets(hazard: Optional[str] = "turb", type_: Optional[str] = None,
                  level_ft: Optional[float] = None, date: Optional[str] = None,
                  session: Optional[requests.Session] = None) -> pd.DataFrame:
    """Domestic US SIGMETs/AIRMETs (``/airsigmet``) as a DataFrame."""
    level = None if level_ft is None else int(round(level_ft / 100))
    raw = _get_json("airsigmet", {"hazard": hazard, "type": type_,
                                  "level": level, "date": date}, session)
    return parse_sigmets(raw)


def fetch_isigmets(hazard: Optional[str] = "turb", level_ft: Optional[float] = None,
                   date: Optional[str] = None,
                   session: Optional[requests.Session] = None) -> pd.DataFrame:
    """International SIGMETs (``/isigmet``) as a DataFrame."""
    level = None if level_ft is None else int(round(level_ft / 100))
    raw = _get_json("isigmet", {"hazard": hazard, "level": level,
                                "date": date}, session)
    return parse_isigmets(raw)


def fetch_gairmets(hazard: Optional[str] = None, date: Optional[str] = None,
                   session: Optional[requests.Session] = None) -> pd.DataFrame:
    """G-AIRMET snapshots (``/gairmet``) as a DataFrame.

    With ``hazard=None`` both turbulence hazards (``turb-hi`` and
    ``turb-lo``) are fetched from the Tango product.
    """
    hazards = [hazard] if hazard else ["turb-hi", "turb-lo"]
    frames = []
    for hz in hazards:
        raw = _get_json("gairmet", {"type": "tango", "hazard": hz,
                                    "date": date}, session)
        frames.append(parse_gairmets(raw))
    return _concat(frames)


def fetch_advisories(date: Optional[str] = None, level_ft: Optional[float] = None,
                     session: Optional[requests.Session] = None) -> pd.DataFrame:
    """All turbulence advisories (domestic SIGMET/AIRMET, international
    SIGMET, G-AIRMET) in one DataFrame with ``ADVISORY_COLUMNS``."""
    frames = [
        fetch_sigmets(level_ft=level_ft, date=date, session=session),
        fetch_isigmets(level_ft=level_ft, date=date, session=session),
        fetch_gairmets(date=date, session=session),
    ]
    df = _concat(frames)
    if level_ft is not None and not df.empty:
        # G-AIRMET has no server-side level filter; apply the same +-3000 ft.
        lo = df["base_ft"].fillna(0) <= level_ft + 3000
        hi = df["top_ft"].isna() | (df["top_ft"] >= level_ft - 3000)
        df = df[lo & hi].reset_index(drop=True)
    return df


def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame(columns=ADVISORY_COLUMNS)
    return pd.concat(frames, ignore_index=True)
