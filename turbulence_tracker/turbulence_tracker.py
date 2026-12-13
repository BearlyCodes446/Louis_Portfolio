"""In-flight turbulence tracker.

Pulls a live flight's position from the OpenSky Network REST API, pulls recent
pilot reports (PIREPs) of turbulence from the aviationweather.gov Data API,
keeps the reports near the aircraft, scores them into a single turbulence-risk
number and plots everything on a map.

Usage:
    python turbulence_tracker.py --callsign UAL123
    python turbulence_tracker.py --icao24 a1b2c3 --radius 200 --age 3
"""

import argparse
import math
import os
import re
import time

import numpy as np
import pandas as pd
import requests
import matplotlib

matplotlib.use("Agg")  # write PNGs without needing a display
import matplotlib.pyplot as plt

OPENSKY_STATES_URL = "https://opensky-network.org/api/states/all"
OPENSKY_TOKEN_URL = ("https://auth.opensky-network.org/auth/realms/"
                     "opensky-network/protocol/openid-connect/token")
AWC_PIREP_URL = "https://aviationweather.gov/api/data/pirep"

EARTH_RADIUS_NM = 3440.065   # mean Earth radius in nautical miles
M_TO_FT = 3.28084
HEADERS = {"User-Agent": "turbulence-tracker (portfolio project)"}

# OpenSky state-vector columns, in the order the API returns them
STATE_COLUMNS = ["icao24", "callsign", "origin_country", "time_position",
                 "last_contact", "longitude", "latitude", "baro_altitude",
                 "on_ground", "velocity", "true_track", "vertical_rate",
                 "sensors", "geo_altitude", "squawk", "spi", "position_source"]

# Turbulence intensity codes -> numeric severity (0 = none, 4 = extreme).
# Ranges such as "LGT-MOD" sit halfway between their two ends.
INTENSITY_SCALE = {"NEG": 0.0, "SMTH": 0.0, "SMOOTH": 0.0, "NIL": 0.0,
                   "LGT": 1.0, "LIGHT": 1.0, "LGHT": 1.0,
                   "MOD": 2.0, "MODERATE": 2.0,
                   "SEV": 3.0, "SEVR": 3.0, "SEVERE": 3.0,
                   "EXTM": 4.0, "EXTRM": 4.0, "EXTREME": 4.0}


# ---------------------------------------------------------------------------
# Geometry and parsing helpers (pure functions, unit-tested offline)
# ---------------------------------------------------------------------------

def haversine_nm(lat1, lon1, lat2, lon2):
    """Great-circle distance in nautical miles. Works on scalars or NumPy arrays."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (np.sin((lat2 - lat1) / 2) ** 2
         + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2)
    return 2 * EARTH_RADIUS_NM * np.arcsin(np.sqrt(a))


def bounding_box(lat, lon, radius_nm):
    """(min_lat, min_lon, max_lat, max_lon) box that contains a circle of radius_nm."""
    dlat = radius_nm / 60.0                                   # 1 deg lat = 60 nm
    dlon = radius_nm / (60.0 * max(math.cos(math.radians(lat)), 0.01))
    return (max(lat - dlat, -90), max(lon - dlon, -180),
            min(lat + dlat, 90), min(lon + dlon, 180))


def intensity_to_score(code):
    """Map a turbulence intensity code ('MOD', 'LGT-MOD', 'SEV OCNL', ...) to 0-4.

    Returns NaN when no intensity can be read."""
    if code is None or (isinstance(code, float) and math.isnan(code)):
        return np.nan
    words = re.findall(r"[A-Z]+", str(code).upper())
    values = [INTENSITY_SCALE[w] for w in words if w in INTENSITY_SCALE]
    if not values:
        return np.nan
    return float(np.mean([min(values), max(values)]))


def intensity_from_raw(raw):
    """Read the intensity from the /TB group of a raw PIREP string."""
    if not raw:
        return None
    m = re.search(r"/TB\s+([^/]+)", str(raw).upper())
    return m.group(1).strip() if m else None


def parse_state(state):
    """Turn one OpenSky state vector (a list) into a dict with readable units."""
    row = dict(zip(STATE_COLUMNS, state))
    row["callsign"] = (row.get("callsign") or "").strip()
    alt_m = row.get("baro_altitude")
    if alt_m is None:
        alt_m = row.get("geo_altitude")
    row["altitude_ft"] = alt_m * M_TO_FT if alt_m is not None else np.nan
    vel = row.get("velocity")
    row["ground_speed_kt"] = vel * 1.943844 if vel is not None else np.nan
    return row


def parse_pireps(records):
    """Turn aviationweather.gov PIREP JSON records into a tidy DataFrame.

    Keeps one row per report with lat, lon, altitude_ft, intensity (text),
    severity (0-4), aircraft type, observation time and the raw text."""
    rows = []
    for r in records or []:
        lat, lon = r.get("lat"), r.get("lon")
        if lat is None or lon is None:
            continue
        raw = r.get("rawOb") or r.get("rawText") or ""
        inten = r.get("tbInt1") or intensity_from_raw(raw)
        fl = r.get("fltLvl")
        try:
            alt_ft = float(fl) * 100 if fl not in (None, "", "UNKN") else np.nan
        except (TypeError, ValueError):
            alt_ft = np.nan
        obs = r.get("obsTime")
        if isinstance(obs, (int, float)):
            obs = pd.to_datetime(obs, unit="s", utc=True)
        else:
            obs = pd.to_datetime(obs, utc=True, errors="coerce")
        rows.append({"lat": float(lat), "lon": float(lon), "altitude_ft": alt_ft,
                     "intensity": inten, "severity": intensity_to_score(inten),
                     "turb_type": r.get("tbType1"), "ac_type": r.get("acType"),
                     "obs_time": obs, "raw": raw})
    df = pd.DataFrame(rows, columns=["lat", "lon", "altitude_ft", "intensity",
                                     "severity", "turb_type", "ac_type",
                                     "obs_time", "raw"])
    return df[df["severity"].notna()].reset_index(drop=True)


def nearby_reports(pireps, lat, lon, radius_nm):
    """Add a distance_nm column and keep reports within radius_nm, nearest first."""
    df = pireps.copy()
    df["distance_nm"] = haversine_nm(lat, lon, df["lat"].values, df["lon"].values)
    df = df[df["distance_nm"] <= radius_nm]
    return df.sort_values("distance_nm").reset_index(drop=True)


def risk_score(reports, altitude_ft, now=None, radius_nm=150.0,
               alt_scale_ft=4000.0, age_scale_h=1.5):
    """Weighted turbulence risk on a 0-4 scale (same scale as severity).

    Each report's severity is weighted by how close it is in distance,
    altitude and time:
        w = exp(-d / R) * exp(-|dh| / H) * exp(-age / T)
    and the score is the weighted average severity. A report with unknown
    altitude gets an altitude weight of 0.5. Returns (score, total_weight);
    total_weight says how much evidence the score rests on."""
    if reports is None or len(reports) == 0:
        return 0.0, 0.0
    now = now or pd.Timestamp.now(tz="UTC")
    w_dist = np.exp(-reports["distance_nm"].values / radius_nm)
    dh = np.abs(reports["altitude_ft"].values - altitude_ft)
    w_alt = np.where(np.isnan(dh), 0.5, np.exp(-np.nan_to_num(dh) / alt_scale_ft))
    age_h = ((now - reports["obs_time"]).dt.total_seconds().values / 3600.0)
    age_h = np.where(np.isnan(age_h), 0.0, np.clip(age_h, 0, None))
    w_age = np.exp(-age_h / age_scale_h)
    w = w_dist * w_alt * w_age
    total = float(w.sum())
    if total == 0:
        return 0.0, 0.0
    return float(np.sum(w * reports["severity"].values) / total), total


def risk_label(score):
    """Plain-English band for a 0-4 risk score."""
    if score < 0.5:
        return "smooth"
    if score < 1.5:
        return "light"
    if score < 2.5:
        return "moderate"
    return "severe"


# ---------------------------------------------------------------------------
# Data fetchers (need network access to OpenSky and aviationweather.gov)
# ---------------------------------------------------------------------------

def opensky_token():
    """OAuth2 token if OPENSKY_CLIENT_ID / OPENSKY_CLIENT_SECRET are set, else None.

    Anonymous access works too, but with a small daily credit budget."""
    cid = os.environ.get("OPENSKY_CLIENT_ID")
    secret = os.environ.get("OPENSKY_CLIENT_SECRET")
    if not (cid and secret):
        return None
    resp = requests.post(OPENSKY_TOKEN_URL, timeout=20, data={
        "grant_type": "client_credentials", "client_id": cid, "client_secret": secret})
    resp.raise_for_status()
    return resp.json()["access_token"]


def get_states(icao24=None, bbox=None):
    """All OpenSky state vectors, optionally filtered by icao24 or a bounding box."""
    params = {}
    if icao24:
        params["icao24"] = icao24.lower()
    if bbox:
        params.update(dict(zip(["lamin", "lomin", "lamax", "lomax"], bbox)))
    headers = dict(HEADERS)
    token = opensky_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.get(OPENSKY_STATES_URL, params=params, headers=headers, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    return data.get("time"), [parse_state(s) for s in (data.get("states") or [])]


def get_flight(callsign=None, icao24=None):
    """Current position of one airborne flight, by callsign or ICAO24 hex code.

    Returns a dict with callsign, icao24, latitude, longitude, altitude_ft,
    ground_speed_kt, true_track and the OpenSky timestamp."""
    if not (callsign or icao24):
        raise ValueError("give a callsign or an icao24")
    ts, states = get_states(icao24=icao24)
    if callsign:
        target = callsign.strip().upper()
        states = [s for s in states if s["callsign"].upper() == target]
    states = [s for s in states if not s["on_ground"] and s["latitude"] is not None]
    if not states:
        raise LookupError(f"no airborne flight found for {callsign or icao24}")
    flight = states[0]
    flight["snapshot_time"] = pd.to_datetime(ts, unit="s", utc=True)
    return flight


def busiest_airborne_flight(bbox=(24, -125, 50, -66)):
    """Pick a cruising flight over the US when no callsign is given (for demos)."""
    _, states = get_states(bbox=bbox)
    cruising = [s for s in states if not s["on_ground"] and s["latitude"] is not None
                and s["callsign"] and s["altitude_ft"] > 30000]
    if not cruising:
        raise LookupError("no cruising flights in the box")
    return cruising[0]


def get_pireps(lat, lon, radius_nm=150, age_hours=2.0):
    """Turbulence PIREPs from aviationweather.gov in a box around (lat, lon)."""
    box = bounding_box(lat, lon, radius_nm)
    params = {"format": "json", "type": "turb", "age": age_hours,
              "bbox": ",".join(f"{v:.3f}" for v in box)}
    resp = requests.get(AWC_PIREP_URL, params=params, headers=HEADERS, timeout=60)
    if resp.status_code == 204:          # API answers 204 when nothing matches
        return parse_pireps([])
    resp.raise_for_status()
    return parse_pireps(resp.json())


# ---------------------------------------------------------------------------
# Map
# ---------------------------------------------------------------------------

SEVERITY_COLORS = {0: "#2e7d32", 1: "#f9a825", 2: "#ef6c00", 3: "#c62828", 4: "#6a1b9a"}


def plot_map(flight, reports, radius_nm, score, path="turbulence_map.png"):
    """Plot the aircraft, its heading, range rings and nearby PIREPs."""
    lat0, lon0 = flight["latitude"], flight["longitude"]
    fig, ax = plt.subplots(figsize=(8, 8))
    coslat = math.cos(math.radians(lat0))

    # range rings at 1/3, 2/3 and the full radius
    theta = np.linspace(0, 2 * np.pi, 361)
    for frac in (1 / 3, 2 / 3, 1.0):
        r = radius_nm * frac
        ax.plot(lon0 + r / 60 / coslat * np.sin(theta), lat0 + r / 60 * np.cos(theta),
                color="grey", lw=0.6, ls="--")
        ax.text(lon0, lat0 + r / 60, f"{r:.0f} nm", fontsize=7, color="grey",
                ha="center", va="bottom")

    # PIREPs, colored by severity, labeled with altitude difference in kft
    if len(reports):
        sev = reports["severity"].round().clip(0, 4).astype(int)
        ax.scatter(reports["lon"], reports["lat"], c=[SEVERITY_COLORS[s] for s in sev],
                   s=40 + 30 * reports["severity"], edgecolor="black", lw=0.5, zorder=3)
        for _, rep in reports.iterrows():
            if not np.isnan(rep["altitude_ft"]):
                ax.annotate(f"FL{rep['altitude_ft'] / 100:.0f}", (rep["lon"], rep["lat"]),
                            fontsize=6, xytext=(4, 4), textcoords="offset points")

    # aircraft and heading arrow (20% of the radius long)
    trk = math.radians(flight.get("true_track") or 0)
    L = radius_nm * 0.2 / 60
    ax.annotate("", xy=(lon0 + L * math.sin(trk) / coslat, lat0 + L * math.cos(trk)),
                xytext=(lon0, lat0), arrowprops=dict(arrowstyle="->", color="navy", lw=2))
    ax.plot(lon0, lat0, marker="^", color="navy", ms=12, zorder=4)

    handles = [plt.Line2D([], [], marker="o", ls="", color=c, mec="black", label=l)
               for l, c in zip(["none", "light", "moderate", "severe", "extreme"],
                               SEVERITY_COLORS.values())]
    handles.append(plt.Line2D([], [], marker="^", ls="", color="navy", label="aircraft"))
    ax.legend(handles=handles, loc="lower left", fontsize=8, title="PIREP intensity")

    alt = flight.get("altitude_ft", np.nan)
    ax.set_title(f"{flight['callsign'] or flight['icao24']} at {alt:,.0f} ft  |  "
                 f"{len(reports)} turbulence PIREPs within {radius_nm:.0f} nm\n"
                 f"risk score {score:.2f} / 4 ({risk_label(score)})", fontsize=10)
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.set_aspect(1 / coslat)       # keep distances roughly true at this latitude
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--callsign", help="ICAO callsign, e.g. UAL123")
    p.add_argument("--icao24", help="transponder hex code, e.g. a1b2c3")
    p.add_argument("--radius", type=float, default=150, help="search radius, nm")
    p.add_argument("--age", type=float, default=2.0, help="PIREP look-back, hours")
    p.add_argument("--out", default="turbulence_map.png")
    args = p.parse_args(argv)

    if args.callsign or args.icao24:
        flight = get_flight(args.callsign, args.icao24)
    else:
        flight = busiest_airborne_flight()
    print(f"Flight {flight['callsign']} ({flight['icao24']}): "
          f"{flight['latitude']:.3f}, {flight['longitude']:.3f}, "
          f"{flight['altitude_ft']:,.0f} ft, {flight['ground_speed_kt']:.0f} kt")

    pireps = get_pireps(flight["latitude"], flight["longitude"], args.radius, args.age)
    near = nearby_reports(pireps, flight["latitude"], flight["longitude"], args.radius)
    score, weight = risk_score(near, flight["altitude_ft"], radius_nm=args.radius,
                               age_scale_h=args.age)
    print(f"{len(near)} turbulence PIREPs within {args.radius:.0f} nm "
          f"(last {args.age:g} h); risk {score:.2f}/4 ({risk_label(score)}), "
          f"evidence weight {weight:.2f}")
    if len(near):
        print(near[["distance_nm", "altitude_ft", "intensity", "ac_type", "obs_time"]]
              .head(10).to_string(index=False))
    print("Map saved to", plot_map(flight, near, args.radius, score, args.out))


if __name__ == "__main__":
    main()
