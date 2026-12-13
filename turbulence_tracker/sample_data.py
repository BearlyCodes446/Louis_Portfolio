"""Synthetic inputs for demos and tests. NOT real weather.

Shaped like normalised aviationweather.gov output for a JFK -> LAX flight:
a cluster of moderate chop over the Rockies, a severe-turbulence SIGMET
box over southwest Colorado at high altitude, and scattered light reports.
"""

import pandas as pd

WHEN = pd.Timestamp("2026-12-13T18:00Z")


def sample_inputs():
    t = lambda h: WHEN - pd.Timedelta(hours=h)
    pireps = pd.DataFrame([
        # lat,  lon,    alt_ft, intensity, age (hr)
        (40.9, -80.5, 34000, "LGT", 0.5),
        (40.6, -88.0, 36000, "LGT", 1.0),
        (39.8, -95.0, 35000, "SMTH-LGT", 0.2),
        (38.3, -104.0, 35000, "MOD", 0.3),
        (37.8, -106.0, 36000, "MOD-SEV", 0.4),
        (37.2, -107.5, 34000, "MOD", 1.5),
        (36.7, -110.0, 33000, "LGT-MOD", 0.8),
        (35.5, -114.0, 22000, "SEV", 0.5),   # well below cruise: little effect
        (34.5, -117.0, 35000, "LGT", 2.5),
    ], columns=["lat", "lon", "alt_ft", "intensity", "age"])
    pireps["obs_time"] = pireps.pop("age").map(t)

    advisories = pd.DataFrame([{
        "kind": "SIGMET", "intensity": "SEV",
        "lats": [39.0, 39.0, 36.5, 36.5], "lons": [-109.0, -106.5, -106.5, -109.0],
        "base_ft": 30000, "top_ft": 39000,
        "valid_from": WHEN - pd.Timedelta(hours=1), "valid_to": WHEN + pd.Timedelta(hours=3),
    }, {
        "kind": "G-AIRMET TURB-LO", "intensity": "MOD",
        "lats": [44.0, 44.0, 40.0, 40.0], "lons": [-90.0, -84.0, -84.0, -90.0],
        "base_ft": 0, "top_ft": 18000,   # low-level: should not hit FL350
        "valid_from": WHEN - pd.Timedelta(hours=1.5), "valid_to": WHEN + pd.Timedelta(hours=1.5),
    }])
    return pireps, advisories, WHEN
