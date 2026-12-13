import math

import pandas as pd
import pytest

from turbulence_tracker import (
    ADVISORY_COLUMNS, PIREP_COLUMNS, parse_gairmets, parse_isigmets,
    parse_pireps, parse_sigmets,
)
from turbulence_tracker.parse import (
    _altitude_ft, _to_time, intensity_rank, normalize_intensity, parse_coords,
)

UTC = "UTC"


# ---------------------------------------------------------------- helpers

@pytest.mark.parametrize("raw,expected", [
    ("lgt-mod", "LGT-MOD"), ("MOD/SEV", "MOD-SEV"), ("SEVERE", "SEV"),
    ("OCNL MOD", "MOD"), ("LGT TO MOD", "LGT-MOD"), ("NEG", "NEG"),
    (None, None), ("", None),
])
def test_normalize_intensity(raw, expected):
    assert normalize_intensity(raw) == expected


def test_intensity_rank_orders_codes():
    order = ["NEG", "LGT", "LGT-MOD", "MOD", "MOD-SEV", "SEV", "EXTM"]
    ranks = [intensity_rank(c) for c in order]
    assert ranks == sorted(ranks)
    assert math.isnan(intensity_rank(None))
    assert intensity_rank("LGT-SEV") == 2.0  # unknown range -> mean of ends


@pytest.mark.parametrize("raw,expected", [
    (18000, 18000.0), ("FL240", 24000.0), ("SFC", 0.0), ("240", 24000.0),
    ("12000", 12000.0), ("UNK", None), (None, None),
])
def test_altitude_ft(raw, expected):
    assert _altitude_ft(raw) == expected


@pytest.mark.parametrize("raw", [
    1704327120, 1704327120000, "2024-01-04T00:12:00Z",
    "2024-01-04 00:12:00", "20240104_0012Z",
])
def test_to_time_formats(raw):
    assert _to_time(raw) == pd.Timestamp("2024-01-04 00:12:00", tz=UTC)


def test_parse_coords_shapes():
    dicts = [{"lat": "40", "lon": "-100"}, {"lat": 41, "lon": -99}]
    geojson = [[-100, 40], [-99, 41]]
    nested = {"type": "Polygon", "coordinates": [geojson]}
    expected = [(40.0, -100.0), (41.0, -99.0)]
    assert parse_coords(dicts) == expected
    assert parse_coords(geojson) == expected
    assert parse_coords(nested) == expected
    assert parse_coords("40,-100;41,-99") == expected
    assert parse_coords(None) == []


# ---------------------------------------------------------------- PIREPs

def test_parse_pireps_schema_and_layers(load):
    df = parse_pireps(load("pireps.json"))
    assert list(df.columns) == PIREP_COLUMNS
    # 4 reports with turbulence; the DEN report has two layers; ORD (icing
    # only) is dropped.
    assert len(df) == 5
    assert "KORD" not in set(df["station"])
    assert str(df["obs_time"].dt.tz) == UTC
    assert df["obs_time"].is_monotonic_increasing


def test_parse_pireps_values(load):
    df = parse_pireps(load("pireps.json"))
    cou = df[df["station"] == "KCOU"].iloc[0]
    assert cou["lat"] == 38.65 and cou["lon"] == -92.65
    assert cou["alt_ft"] == 14000
    assert cou["turb_intensity"] == "LGT-MOD"
    assert cou["turb_rank"] == 1.5
    assert (cou["turb_base_ft"], cou["turb_top_ft"]) == (14000, 17000)
    assert cou["obs_time"] == pd.Timestamp("2024-01-04 00:12", tz=UTC)

    den = df[df["station"] == "KDEN"].sort_values("layer")
    assert den["turb_intensity"].tolist() == ["MOD", "SEV"]
    assert den["layer"].tolist() == [1, 2]
    # Layer 2 has no base/top, so it falls back to the aircraft altitude.
    assert den.iloc[1]["turb_base_ft"] == 35000

    airep = df[df["report_type"] == "AIREP"].iloc[0]
    assert airep["turb_intensity"] == "MOD-SEV"
    assert airep["turb_base_ft"] == airep["alt_ft"] == 38000


def test_parse_pireps_keep_all(load):
    df = parse_pireps(load("pireps.json"), turbulence_only=False)
    assert len(df) == 6
    assert df.loc[df["station"] == "KORD", "turb_intensity"].isna().all()


def test_parse_pireps_empty():
    df = parse_pireps([])
    assert df.empty and list(df.columns) == PIREP_COLUMNS


# ------------------------------------------------------------- advisories

def test_parse_sigmets(load):
    df = parse_sigmets(load("sigmets.json"))
    assert list(df.columns) == ADVISORY_COLUMNS
    assert len(df) == 2  # the icing SIGMET is filtered out
    sig = df.iloc[0]
    assert sig["source"] == "SIGMET"
    assert sig["severity"] == "SEV"  # numeric 3 -> SEV
    assert (sig["base_ft"], sig["top_ft"]) == (28000, 39000)
    assert sig["valid_from"] == pd.Timestamp("2024-01-04 14:00", tz=UTC)
    assert sig["coords"][0] == (41.5, -110.0) and len(sig["coords"]) == 4

    airmet = df.iloc[1]
    assert airmet["source"] == "AIRMET"
    assert airmet["base_ft"] == 0 and airmet["top_ft"] == 18000
    assert airmet["valid_to"] - airmet["valid_from"] == pd.Timedelta(hours=6)
    assert airmet["movement_dir"] == 270 and airmet["movement_kt"] == 25


def test_parse_sigmets_all_hazards(load):
    assert len(parse_sigmets(load("sigmets.json"), hazard=None)) == 3


def test_parse_isigmets(load):
    df = parse_isigmets(load("isigmets.json"))
    row = df.iloc[0]
    assert row["source"] == "ISIGMET"
    assert row["severity"] == "SEV" and row["severity_rank"] == 3.0
    assert (row["base_ft"], row["top_ft"]) == (30000, 40000)
    assert row["movement_dir"] == 270  # "W"
    assert row["issuer"] == "RJJJ"


def test_parse_gairmets(load):
    df = parse_gairmets(load("gairmets.json"))
    assert list(df.columns) == ADVISORY_COLUMNS
    hi, lo = df.iloc[0], df.iloc[1]
    assert hi["hazard"] == "TURB-HI" and hi["severity"] == "MOD"
    assert (hi["base_ft"], hi["top_ft"]) == (24000, 39000)
    assert hi["valid_from"] == pd.Timestamp("2024-01-04 16:30", tz=UTC)
    assert hi["valid_to"] == pd.Timestamp("2024-01-04 19:30", tz=UTC)
    assert hi["coords"][0] == (44.1, -100.2)
    # GeoJSON-ordered pairs are flipped to (lat, lon); base missing -> NaN.
    assert lo["coords"][0] == (37.0, -120.0)
    assert pd.isna(lo["base_ft"]) and lo["top_ft"] == 12000
