"""Pure functions that turn aviationweather.gov JSON into tidy DataFrames.

Field names follow the Data API's JSON output (e.g. ``tbInt1``,
``altitudeHi1``, ``coords``). The parsers are deliberately tolerant
of small variations (epoch vs ISO times, coordinate dicts vs pairs,
altitudes as ``"FL240"``/``"SFC"``) because the API returns slightly
different shapes per product.

Output schemas
--------------
PIREPs (``PIREP_COLUMNS``): one row per reported turbulence layer.
    lat, lon, alt_ft, turb_intensity, obs_time are the core columns.
Advisories (``ADVISORY_COLUMNS``): one row per polygon.
    ``coords`` is a list of ``(lat, lon)`` tuples.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Optional

import pandas as pd

# Ordinal scale used to compare intensities; range values sit halfway.
INTENSITY_RANK = {
    "NEG": 0.0, "SMTH": 0.0, "SMTH-LGT": 0.5, "LGT": 1.0, "LGT-MOD": 1.5,
    "MOD": 2.0, "MOD-SEV": 2.5, "SEV": 3.0, "SEV-EXTM": 3.5, "EXTM": 4.0,
}

_INTENSITY_ALIASES = {
    "NIL": "NEG", "NONE": "NEG", "SMOOTH": "SMTH", "LIGHT": "LGT",
    "LT": "LGT", "MODERATE": "MOD", "SEVERE": "SEV", "EXTREME": "EXTM",
    "EXT": "EXTM", "EXTRM": "EXTM",
}

PIREP_COLUMNS = [
    "obs_time", "receipt_time", "report_type", "station", "aircraft",
    "lat", "lon", "alt_ft", "turb_intensity", "turb_rank", "turb_type",
    "turb_freq", "turb_base_ft", "turb_top_ft", "layer", "raw_text",
]

ADVISORY_COLUMNS = [
    "source", "advisory_id", "issuer", "hazard", "severity", "severity_rank",
    "valid_from", "valid_to", "base_ft", "top_ft", "coords",
    "movement_dir", "movement_kt", "raw_text",
]

# G-AIRMETs are snapshots valid at one instant; each represents the
# hazard +-90 minutes either side (snapshots are issued 3 hours apart).
GAIRMET_HALF_WINDOW = pd.Timedelta(minutes=90)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _first(rec: dict, *keys: str) -> Any:
    for k in keys:
        v = rec.get(k)
        if v is not None and v != "":
            return v
    return None


def _to_time(value: Any) -> pd.Timestamp:
    """Epoch seconds, epoch ms, or a date string -> UTC Timestamp (or NaT)."""
    if value is None or value == "":
        return pd.NaT
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and math.isnan(value):
            return pd.NaT
        unit = "ms" if abs(value) > 1e11 else "s"
        return pd.Timestamp(value, unit=unit, tz="UTC")
    s = str(value).strip()
    if s.isdigit():
        return _to_time(int(s))
    m = re.fullmatch(r"(\d{8})_(\d{4})Z?", s)
    if m:
        return pd.to_datetime(m.group(1) + m.group(2), format="%Y%m%d%H%M", utc=True)
    return pd.to_datetime(s, utc=True)


def _to_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(out) else out


def _hundreds_to_ft(value: Any) -> Optional[float]:
    """PIREP flight levels and layer bases are in hundreds of feet."""
    if isinstance(value, str):
        return _altitude_ft(value, hundreds=True)
    v = _to_float(value)
    return None if v is None else v * 100


def _altitude_ft(value: Any, hundreds: bool = False) -> Optional[float]:
    """Parse altitudes like 18000, "FL240", "240", "SFC", "UNK" to feet.

    Bare numbers are treated as feet unless ``hundreds`` is True or the
    value is a string of three digits or fewer (a flight level).
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and math.isnan(value):
            return None
        return float(value) * (100 if hundreds else 1)
    s = str(value).strip().upper()
    if s in {"SFC", "GND", "SURFACE"}:
        return 0.0
    m = re.fullmatch(r"FL\s*(\d{2,3})", s)
    if m:
        return float(m.group(1)) * 100
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(FT)?", s)
    if m:
        v = float(m.group(1))
        if hundreds or (m.group(2) is None and len(m.group(1)) <= 3):
            return v * 100
        return v
    return None


def _auto_ft(value: Any) -> Optional[float]:
    """Altitude whose unit varies by feed: values under 1000 are taken as
    hundreds of feet (flight levels), larger values as feet."""
    v = _altitude_ft(value)
    if v is None:
        return None
    num = _to_float(value)
    if num is not None and 0 < num < 1000:
        return num * 100
    return v


def normalize_intensity(value: Any) -> Optional[str]:
    """Map raw intensity text to codes in ``INTENSITY_RANK``.

    ``"lgt-mod"`` -> ``"LGT-MOD"``, ``"MOD/SEV"`` -> ``"MOD-SEV"``,
    ``"SEVERE"`` -> ``"SEV"``, ``"OCNL MOD"`` -> ``"MOD"``.
    Unrecognised text is returned upper-cased so nothing is silently lost.
    """
    if value is None or value == "":
        return None
    s = str(value).strip().upper()
    s = re.sub(r"\s*(/|-|\bTO\b)\s*", "-", s)
    s = re.sub(r"\b(OCNL|ISOL|INTMT|CONT|FREQ)\b\s*", "", s).strip(" -")
    parts = [_INTENSITY_ALIASES.get(p, p) for p in s.split("-") if p]
    code = "-".join(parts)
    if code in INTENSITY_RANK:
        return code
    # Ranges sometimes skip a step ("LGT-SEV"); keep it but it has no rank.
    return code or None


def intensity_rank(code: Optional[str]) -> float:
    if code is None:
        return float("nan")
    if code in INTENSITY_RANK:
        return INTENSITY_RANK[code]
    ranks = [INTENSITY_RANK[p] for p in code.split("-") if p in INTENSITY_RANK]
    return sum(ranks) / len(ranks) if ranks else float("nan")


def _severity_code(value: Any) -> Optional[str]:
    """Advisory severity may be text ("MOD", "SEV") or a number (1..4)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {1: "LGT", 2: "MOD", 3: "SEV", 4: "EXTM"}.get(int(value))
    return normalize_intensity(value)


def parse_coords(raw: Any) -> list[tuple[float, float]]:
    """Normalise a polygon to a list of ``(lat, lon)`` tuples.

    Accepts ``[{"lat": .., "lon": ..}, ...]``, GeoJSON-style
    ``[[lon, lat], ...]`` (optionally nested one level for polygons),
    or a ``"lat,lon;lat,lon"`` string.
    """
    if raw is None:
        return []
    if isinstance(raw, dict):  # GeoJSON geometry
        raw = raw.get("coordinates", [])
    if isinstance(raw, str):
        pts = []
        for chunk in raw.split(";"):
            bits = chunk.replace(",", " ").split()
            if len(bits) == 2:
                pts.append((float(bits[0]), float(bits[1])))
        return pts
    raw = list(raw)
    # Unwrap polygon / multipolygon nesting down to a ring.
    while raw and isinstance(raw[0], (list, tuple)) and raw[0] \
            and isinstance(raw[0][0], (list, tuple)):
        raw = list(raw[0])
    pts = []
    for p in raw:
        if isinstance(p, dict):
            lat, lon = _to_float(p.get("lat")), _to_float(p.get("lon"))
        else:  # GeoJSON order is (lon, lat)
            lon, lat = _to_float(p[0]), _to_float(p[1])
        if lat is not None and lon is not None:
            pts.append((lat, lon))
    return pts


_COMPASS = {d: i * 22.5 for i, d in enumerate(
    "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split())}


def _direction(value: Any) -> Optional[float]:
    """Movement direction as degrees; accepts 270 or compass text like "W"."""
    if isinstance(value, str) and value.strip().upper() in _COMPASS:
        return _COMPASS[value.strip().upper()]
    return _to_float(value)


def _records(raw: Any) -> Iterable[dict]:
    """Flatten GeoJSON features into plain dicts."""
    for rec in raw or []:
        if rec.get("type") == "Feature":
            flat = dict(rec.get("properties") or {})
            flat.setdefault("coords", rec.get("geometry"))
            yield flat
        else:
            yield rec


def _frame(rows: list[dict], columns: list[str], time_cols: list[str]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=columns)
    for c in time_cols:
        df[c] = pd.to_datetime(df[c], utc=True)
    for c in ("lat", "lon", "alt_ft", "turb_base_ft", "turb_top_ft",
              "base_ft", "top_ft", "turb_rank", "severity_rank",
              "movement_dir", "movement_kt"):
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


# --------------------------------------------------------------------------
# PIREPs
# --------------------------------------------------------------------------

def parse_pireps(raw: Any, turbulence_only: bool = True) -> pd.DataFrame:
    """PIREP JSON -> DataFrame with ``PIREP_COLUMNS``.

    A report can describe up to two turbulence layers (``tbInt1`` and
    ``tbInt2``); each becomes its own row with ``layer`` = 1 or 2.
    Layer bases/tops default to the aircraft's altitude when not given.
    With ``turbulence_only=False`` reports without turbulence are kept
    as a single row with ``turb_intensity`` = None.
    """
    rows = []
    for rec in _records(raw):
        alt = _hundreds_to_ft(_first(rec, "fltLvl", "fltlvl", "altitude"))
        base = {
            "obs_time": _to_time(_first(rec, "obsTime", "obs_time")),
            "receipt_time": _to_time(_first(rec, "receiptTime", "receipt_time")),
            "report_type": _first(rec, "pirepType", "reportType"),
            "station": _first(rec, "icaoId", "stationId"),
            "aircraft": _first(rec, "acType", "aircraftRef"),
            "lat": _to_float(rec.get("lat")),
            "lon": _to_float(rec.get("lon")),
            "alt_ft": alt,
            "raw_text": _first(rec, "rawOb", "rawText"),
        }
        layers = []
        for i in (1, 2):
            inten = normalize_intensity(rec.get(f"tbInt{i}"))
            if inten is None:
                continue
            bas = _hundreds_to_ft(rec.get(f"tbBas{i}"))
            top = _hundreds_to_ft(rec.get(f"tbTop{i}"))
            layers.append({
                **base,
                "turb_intensity": inten,
                "turb_rank": intensity_rank(inten),
                "turb_type": rec.get(f"tbType{i}"),
                "turb_freq": rec.get(f"tbFreq{i}"),
                "turb_base_ft": bas if bas is not None else alt,
                "turb_top_ft": top if top is not None else (bas if bas is not None else alt),
                "layer": i,
            })
        if layers:
            rows.extend(layers)
        elif not turbulence_only:
            rows.append({**base, "layer": 0})
    df = _frame(rows, PIREP_COLUMNS, ["obs_time", "receipt_time"])
    df["layer"] = df["layer"].astype("Int64")
    return df.sort_values("obs_time", kind="stable").reset_index(drop=True)


# --------------------------------------------------------------------------
# Advisories
# --------------------------------------------------------------------------

def _advisory_row(source: str, **kw: Any) -> dict:
    sev = kw.get("severity")
    kw["severity_rank"] = intensity_rank(sev)
    return {"source": source, **kw}


def parse_sigmets(raw: Any, hazard: Optional[str] = "TURB") -> pd.DataFrame:
    """Domestic ``/airsigmet`` JSON -> DataFrame with ``ADVISORY_COLUMNS``.

    ``source`` is ``"SIGMET"``, ``"AIRMET"`` or ``"CONVECTIVE SIGMET"`` from
    ``airSigmetType``. Rows whose hazard doesn't match ``hazard`` are
    dropped (pass ``None`` to keep everything).
    """
    rows = []
    for rec in _records(raw):
        hz = str(_first(rec, "hazard") or "").upper()
        if hazard and hz and hz != hazard.upper():
            continue
        lows = [_altitude_ft(rec.get(k)) for k in ("altitudeLow1", "altitudeLow2")]
        his = [_altitude_ft(rec.get(k)) for k in ("altitudeHi1", "altitudeHi2")]
        lows = [v for v in lows if v is not None]
        his = [v for v in his if v is not None]
        rows.append(_advisory_row(
            str(_first(rec, "airSigmetType", "type") or "SIGMET").upper(),
            advisory_id=_first(rec, "airSigmetId", "seriesId", "alphaChar"),
            issuer=_first(rec, "icaoId"),
            hazard=hz or None,
            severity=_severity_code(_first(rec, "severity")),
            valid_from=_to_time(_first(rec, "validTimeFrom")),
            valid_to=_to_time(_first(rec, "validTimeTo")),
            base_ft=min(lows) if lows else None,
            top_ft=max(his) if his else None,
            coords=parse_coords(_first(rec, "coords", "geometry")),
            movement_dir=_direction(rec.get("movementDir")),
            movement_kt=_to_float(rec.get("movementSpd")),
            raw_text=_first(rec, "rawAirSigmet", "rawText"),
        ))
    return _frame(rows, ADVISORY_COLUMNS, ["valid_from", "valid_to"])


# Thunderstorm SIGMETs (embedded, obscured, frequent, squall line) carry no
# turbulence qualifier, but ICAO SIGMETs for TS imply severe turbulence in and
# near the cells. Scored as moderate-severe: aircraft deviate around storms,
# so a TS area on the path is a "likely bumpy / rerouting" signal.
TS_SEVERITY = "MOD-SEV"


def parse_isigmets(raw: Any, hazard: Any = "TURB") -> pd.DataFrame:
    """International ``/isigmet`` JSON -> DataFrame with ``ADVISORY_COLUMNS``.

    ``hazard`` is one hazard (``"TURB"``), several (``("TURB", "TS")``) or
    None for all. Severity comes from the ``qualifier`` field (e.g.
    ``"SEV"``); thunderstorm (TS) SIGMETs get ``TS_SEVERITY``.
    """
    if isinstance(hazard, str):
        hazard = (hazard,)
    wanted = {h.upper() for h in hazard} if hazard else None
    rows = []
    for rec in _records(raw):
        hz = str(_first(rec, "hazard") or "").upper()
        if wanted and hz and hz not in wanted:
            continue
        sev = _severity_code(_first(rec, "qualifier", "severity"))
        if hz == "TS" and sev not in INTENSITY_RANK:
            sev = TS_SEVERITY
        fir = _first(rec, "firId", "firName")
        rows.append(_advisory_row(
            "ISIGMET",
            advisory_id=_first(rec, "isigmetId", "seriesId"),
            issuer=_first(rec, "icaoId", "firId") if fir is None else fir,
            hazard=hz or None,
            severity=sev,
            valid_from=_to_time(_first(rec, "validTimeFrom")),
            valid_to=_to_time(_first(rec, "validTimeTo")),
            base_ft=_altitude_ft(_first(rec, "base", "altitudeLow")),
            top_ft=_altitude_ft(_first(rec, "top", "tops", "altitudeHi")),
            coords=parse_coords(_first(rec, "coords", "geometry")),
            movement_dir=_direction(_first(rec, "dir", "movementDir")),
            movement_kt=_to_float(_first(rec, "spd", "movementSpd")),
            raw_text=_first(rec, "rawSigmet", "rawText"),
        ))
    return _frame(rows, ADVISORY_COLUMNS, ["valid_from", "valid_to"])


def parse_gairmets(raw: Any) -> pd.DataFrame:
    """``/gairmet`` JSON -> DataFrame with ``ADVISORY_COLUMNS``.

    G-AIRMET turbulence areas are moderate turbulence by definition, so
    ``severity`` defaults to ``"MOD"`` when the record has none. Each
    snapshot is given a validity window of ``validTime`` +-90 minutes.
    """
    rows = []
    for rec in _records(raw):
        hz = str(_first(rec, "hazard") or "").upper().replace("_", "-")
        sev = _severity_code(_first(rec, "severity"))
        if sev is None and hz.startswith("TURB"):
            sev = "MOD"
        vt = _to_time(_first(rec, "validTime", "valid_time"))
        top = _auto_ft(_first(rec, "top", "tops"))
        base = _auto_ft(_first(rec, "base"))
        rows.append(_advisory_row(
            "G-AIRMET",
            advisory_id=_first(rec, "gairmetId", "tag"),
            issuer="KKCI",
            hazard=hz or None,
            severity=sev,
            valid_from=vt - GAIRMET_HALF_WINDOW if pd.notna(vt) else pd.NaT,
            valid_to=vt + GAIRMET_HALF_WINDOW if pd.notna(vt) else pd.NaT,
            base_ft=base,
            top_ft=top,
            coords=parse_coords(_first(rec, "coords", "geometry")),
            movement_dir=None,
            movement_kt=None,
            raw_text=_first(rec, "dueTo", "due_to"),
        ))
    return _frame(rows, ADVISORY_COLUMNS, ["valid_from", "valid_to"])
