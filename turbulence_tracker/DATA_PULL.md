# In-Flight Turbulence Tracker: data pull module

Pulls turbulence observations and advisories from the
[aviationweather.gov Data API](https://aviationweather.gov/data/api/) into
pandas DataFrames, as the first building block of a route turbulence risk
scorer.

| Function | Endpoint | Returns |
|---|---|---|
| `fetch_pireps()` | `/api/data/pirep` | Pilot reports, one row per turbulence layer |
| `fetch_sigmets()` | `/api/data/airsigmet` | US domestic SIGMETs / AIRMETs |
| `fetch_isigmets()` | `/api/data/isigmet` | International SIGMETs |
| `fetch_gairmets()` | `/api/data/gairmet` | G-AIRMET turbulence (Tango `turb-hi`, `turb-lo`) |
| `fetch_advisories()` | all three advisory endpoints | One combined advisory table |

```python
from turbulence_tracker import fetch_pireps, fetch_advisories

pireps = fetch_pireps(station="KDEN", distance_nm=200, age_hours=3, level_ft=35000)
advisories = fetch_advisories(level_ft=35000)
```

## Output columns

**PIREPs** (`PIREP_COLUMNS`): `obs_time` (UTC), `lat`, `lon`, `alt_ft`,
`turb_intensity` (`NEG`, `LGT`, `LGT-MOD`, `MOD`, `MOD-SEV`, `SEV`, `EXTM`),
`turb_rank` (0 to 4, ranges sit halfway), `turb_base_ft`, `turb_top_ft`,
`turb_type`, `turb_freq`, `layer`, `station`, `aircraft`, `report_type`,
`raw_text`.

**Advisories** (`ADVISORY_COLUMNS`): `source` (`SIGMET`, `AIRMET`,
`ISIGMET`, `G-AIRMET`), `severity`, `severity_rank`, `valid_from`,
`valid_to` (UTC), `base_ft`, `top_ft`, `coords` (list of `(lat, lon)`),
`movement_dir`, `movement_kt`, `hazard`, `issuer`, `advisory_id`, `raw_text`.

## Methodology notes

- PIREP flight levels and layer bases/tops come in hundreds of feet and
  are converted to feet. A layer with no base/top falls back to the
  aircraft's altitude.
- Intensity text is normalised (`MOD/SEV` -> `MOD-SEV`, `OCNL MOD` -> `MOD`,
  `SEVERE` -> `SEV`) so reports and advisories share one ordinal scale.
- G-AIRMETs are snapshots at a single valid time issued every 3 hours, so
  each gets a window of +-90 minutes. Their turbulence areas are moderate by
  definition, so `severity` defaults to `MOD`.
- The API's `level` filter (+-3000 ft) isn't offered for G-AIRMETs, so
  `fetch_advisories(level_ft=...)` applies the same band client-side.
- A 204 No Content reply becomes an empty DataFrame with the right columns.

## Tests

```
pip install pandas requests pytest
python -m pytest turbulence_tracker
```

The parsers are pure functions tested against saved responses in
`tests/fixtures/`; the HTTP layer is tested with a fake session, so the
suite runs offline. The fixtures were written by hand to match the API's
documented JSON field names. To refresh against real data, run
`python -m turbulence_tracker.capture_samples`, which writes
`live_*.json` files alongside them.
