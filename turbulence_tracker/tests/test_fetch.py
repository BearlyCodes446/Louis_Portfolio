"""Tests for the HTTP layer, using a fake session so no network is needed."""

import json

import pandas as pd
import pytest

from turbulence_tracker import fetch
from turbulence_tracker.fetch import BASE_URL


class FakeResponse:
    def __init__(self, payload=None, status=200):
        self.status_code = status
        self.content = b"" if payload is None else json.dumps(payload).encode()
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """Returns canned responses per endpoint and records each call."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        endpoint = url.rsplit("/", 1)[-1]
        route = self.routes[endpoint]
        return route(params) if callable(route) else route


def test_fetch_pireps_builds_query(load):
    s = FakeSession({"pirep": FakeResponse(load("pireps.json"))})
    df = fetch.fetch_pireps(station="KDEN", distance_nm=200, age_hours=3,
                            level_ft=35000, min_intensity="MOD", session=s)
    call = s.calls[0]
    assert call["url"] == f"{BASE_URL}/pirep"
    assert call["params"] == {"id": "KDEN", "distance": 200, "age": 3,
                              "level": 350, "inten": "mod", "format": "json"}
    assert "User-Agent" in call["headers"]
    assert len(df) == 5


def test_204_returns_empty_frame():
    s = FakeSession({"pirep": FakeResponse(None, status=204)})
    df = fetch.fetch_pireps(session=s)
    assert df.empty


def test_http_error_raises():
    s = FakeSession({"airsigmet": FakeResponse({"error": "x"}, status=500)})
    with pytest.raises(RuntimeError):
        fetch.fetch_sigmets(session=s)


def test_fetch_gairmets_queries_both_turb_hazards(load):
    s = FakeSession({"gairmet": FakeResponse(load("gairmets.json"))})
    df = fetch.fetch_gairmets(session=s)
    assert [c["params"]["hazard"] for c in s.calls] == ["turb-hi", "turb-lo"]
    assert all(c["params"]["type"] == "tango" for c in s.calls)
    assert len(df) == 4


def test_fetch_advisories_combines_and_filters_level(load):
    gair = load("gairmets.json")
    s = FakeSession({
        "airsigmet": FakeResponse(load("sigmets.json")),
        "isigmet": FakeResponse(load("isigmets.json")),
        "gairmet": lambda p: FakeResponse(
            [g for g in gair if str(g["hazard"]).lower() == p["hazard"]]),
    })
    all_df = fetch.fetch_advisories(session=s)
    assert sorted(all_df["source"].unique()) == ["AIRMET", "G-AIRMET", "ISIGMET", "SIGMET"]
    assert len(all_df) == 2 + 1 + 2

    fl350 = fetch.fetch_advisories(level_ft=35000, session=s)
    # Low-level AIRMET (SFC-18000) and turb-lo G-AIRMET (to 12000) drop out.
    assert set(fl350["source"]) == {"SIGMET", "ISIGMET", "G-AIRMET"}
    assert (fl350["top_ft"] >= 32000).all()


def test_fetch_advisories_all_empty():
    empty = FakeResponse(None, status=204)
    s = FakeSession({"airsigmet": empty, "isigmet": empty, "gairmet": empty})
    df = fetch.fetch_advisories(session=s)
    assert df.empty and "coords" in df.columns
