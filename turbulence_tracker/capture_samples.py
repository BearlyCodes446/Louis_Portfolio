"""Save live aviationweather.gov responses as test fixtures.

Run from the repo root:  python -m turbulence_tracker.capture_samples
Writes to turbulence_tracker/tests/fixtures/live_*.json so the
hand-made fixtures used by the unit tests are left untouched.
"""

import json
import pathlib

import requests

from .fetch import BASE_URL, USER_AGENT

OUT = pathlib.Path(__file__).parent / "tests" / "fixtures"

QUERIES = {
    "live_pireps.json": ("pirep", {"id": "KDEN", "distance": 400, "age": 6}),
    "live_sigmets.json": ("airsigmet", {"hazard": "turb"}),
    "live_isigmets.json": ("isigmet", {"hazard": "turb"}),
    "live_gairmets.json": ("gairmet", {"type": "tango", "hazard": "turb-hi"}),
}


def main() -> None:
    for name, (endpoint, params) in QUERIES.items():
        resp = requests.get(f"{BASE_URL}/{endpoint}",
                            params={**params, "format": "json"},
                            headers={"User-Agent": USER_AGENT}, timeout=30)
        data = [] if resp.status_code == 204 else resp.json()
        (OUT / name).write_text(json.dumps(data, indent=2))
        print(f"{name}: HTTP {resp.status_code}, {len(data)} records")


if __name__ == "__main__":
    main()
