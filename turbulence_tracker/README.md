# In-Flight Turbulence Tracker: Live Flights × Pilot Reports

**Author:** Changchi (Louis) Zhang
**Stack:** Python 3 · NumPy · pandas · requests · Matplotlib · pytest
**Data:** [OpenSky Network REST API](https://openskynetwork.github.io/opensky-api/rest.html) (live aircraft positions) · [aviationweather.gov Data API](https://aviationweather.gov/data/api/) (pilot reports, PIREPs)

## Overview

This project takes one live flight, finds every recent pilot report of turbulence around it, and turns those reports into a single turbulence-risk number. It pulls the aircraft's position, altitude, speed and heading from OpenSky, pulls turbulence PIREPs from the Aviation Weather Center, keeps the reports within a chosen radius, weights each one by how close it is in distance, altitude and time, and plots the result on a map. The framing borrows from market risk: each PIREP is an observation, and the score is a weighted estimate of the severity the aircraft is likely to meet. Every pure function is unit-tested against known answers, and the API calls are tested offline with canned responses.

## Files

| File | Description |
|---|---|
| `turbulence_tracker.py` | Fetchers, parsing, distance filter, risk score, map, and the command-line entry point |
| `test_turbulence_tracker.py` | 26 offline unit tests (pytest) |
| `requirements.txt` | Python dependencies |

## What the Code Does

### 1. `get_flight(callsign, icao24)`: live position from OpenSky
- Calls `/api/states/all` and turns each state vector (a positional list of 17 fields) into a dict with `parse_state`.
- Filters by callsign or ICAO24 transponder code, drops aircraft on the ground, and converts units: barometric altitude m → ft (× 3.28084), velocity m/s → kt (× 1.943844).
- With no flight given, `busiest_airborne_flight()` picks a flight cruising above 30,000 ft over the contiguous US, which is handy for demos.
- Anonymous access works. If `OPENSKY_CLIENT_ID` and `OPENSKY_CLIENT_SECRET` are set, it fetches an OAuth2 token first for a larger request budget.

### 2. `get_pireps(lat, lon, radius_nm, age_hours)`: turbulence reports
- Requests `type=turb` PIREPs in JSON from `/api/data/pirep`, using a bounding box (`bounding_box`) that just contains the search circle. One degree of latitude is 60 nm, and a degree of longitude shrinks by $\cos(\text{lat})$.
- `parse_pireps` keeps each report's position, flight level (× 100 → ft), intensity, aircraft type and time. When the decoded intensity field is empty, it reads the `/TB` group of the raw report text instead.
- `intensity_to_score` maps intensity codes onto a 0–4 severity scale: NEG 0, LGT 1, MOD 2, SEV 3, EXTM 4. Ranges such as `LGT-MOD` take the midpoint (1.5).

### 3. `nearby_reports(...)`: great-circle filter
Computes the haversine distance from the aircraft to every report in one vectorized call and keeps those within the radius, nearest first:

$$d = 2R \arcsin\sqrt{\sin^2\tfrac{\Delta\varphi}{2} + \cos\varphi_1\cos\varphi_2\sin^2\tfrac{\Delta\lambda}{2}}, \qquad R = 3440.065\ \text{nm}$$

### 4. `risk_score(reports, altitude_ft)`: weighted severity
Each report $i$ gets a weight that decays with horizontal distance $d_i$, altitude gap $\lvert\Delta h_i\rvert$ and age $a_i$:

$$w_i = e^{-d_i/R}\; e^{-\lvert\Delta h_i\rvert/H}\; e^{-a_i/T}, \qquad \text{score} = \frac{\sum_i w_i\, s_i}{\sum_i w_i}$$

with $R$ = search radius (default 150 nm), $H$ = 4,000 ft and $T$ = the look-back window (default 2 h). A report with no altitude gets an altitude weight of 0.5. The score stays on the 0–4 severity scale and is banded as smooth (< 0.5), light, moderate or severe (≥ 2.5). The total weight $\sum w_i$ is reported next to it, because a score of 2 from one distant report means much less than a score of 2 from five close ones.

### 5. `plot_map(...)`: the map
Aircraft marker with a heading arrow, range rings at ⅓, ⅔ and the full radius, and each PIREP colored by intensity and labeled with its flight level. The axis aspect is set to $1/\cos(\text{lat})$ so distances look right at the aircraft's latitude.

## Unit Tests (known answers)

- One degree of latitude = 60.04 nm, and JFK → LAX ≈ 2,145 nm (published great-circle distance).
- The bounding box edge sits exactly one radius north of the aircraft.
- Intensity codes, ranges (`LGT-MOD` → 1.5) and raw `/TB` groups parse to the right severity.
- A 10,668 m / 231.5 m/s state vector converts to 35,000 ft / 450 kt.
- Risk score: one report on top of the aircraft returns its own severity with weight 1. Two equally weighted MOD and LGT reports average to 1.5 with total weight $2e^{-1/3}$. A distant, stale, lower report barely moves the score.
- `get_flight` picks the right callsign and skips grounded aircraft, using a mocked API response.

```bash
pytest turbulence_tracker/          # 26 passed
```

## Sample Results

*Pending a live run.* The cloud session that wrote this code could not reach OpenSky or aviationweather.gov, so no live figures are shown yet. Running the command below fills this section with real output: the flight, the number of PIREPs found, the risk score and the saved map.

## Methodology Notes and Assumptions

- **Snapshot, not a route.** The score describes the airspace around the aircraft's current position only. It does not project the flight path ahead.
- **Severity scale:** the 0–4 scale treats the steps between intensity categories as equal, which is a simplification. Pilots rate intensity subjectively, and the same air feels worse in a regional jet than in a widebody.
- **Decay constants** ($R$, $H$, $T$) are judgment calls, not fitted values. They are function arguments so they can be tuned.
- **Altitude:** OpenSky barometric altitude is compared with the PIREP flight level, both read as pressure altitude in hundreds of feet.

## Limitations

- **PIREPs are sparse and biased.** They exist only where pilots flew and chose to report. Smooth air is under-reported, so an empty map does not mean smooth air. The score is a conditional average over reports, not a probability of turbulence.
- **No forecast products yet.** SIGMETs, G-AIRMETs and the Graphical Turbulence Guidance (GTG) product would fill the gaps between reports and are the natural next step.
- **Coverage:** PIREPs are densest over the United States. Over oceans and much of the world there may be none.
- **OpenSky limits:** anonymous users get a small daily credit budget and 10-second time resolution. Position data can lag by several seconds, and some aircraft are not tracked at all.
- **Map:** plain latitude/longitude axes with no coastline or state borders, to avoid extra mapping dependencies.

## How to Run

```bash
pip install -r turbulence_tracker/requirements.txt
cd turbulence_tracker
python turbulence_tracker.py --callsign UAL123          # a specific flight
python turbulence_tracker.py --radius 200 --age 3       # auto-pick a cruising US flight
```

Optional, for a larger OpenSky budget: create an API client in your OpenSky account and set `OPENSKY_CLIENT_ID` and `OPENSKY_CLIENT_SECRET` before running.
# Route Turbulence Risk: Tail Risk Along a Great-Circle Path

**Author:** Changchi (Louis) Zhang
**Stack:** Python 3 · NumPy · pandas · requests · pytest

## Overview

Given two airports and a cruise altitude, this module finds turbulence pilot reports (PIREPs) and turbulence advisories (SIGMETs, AIRMETs, G-AIRMETs) near the great-circle route, scores every ~25 nm segment, and summarises the route the way a risk desk summarises a loss distribution: an average, a worst case, and a **tail measure** over the worst 5% of segments in the spirit of VaR and Expected Shortfall.

Why a tail measure? An average hides the one bad patch. A 2,100 nm flight that is smooth for 1,900 nm and severe for 175 nm has a low mean score but a high ES, and the ES is what matters to someone deciding whether to keep the seatbelt sign on.

## Usage

```bash
pip install -r turbulence_tracker/requirements.txt

# live data from aviationweather.gov
python -m turbulence_tracker KJFK KLAX --alt 35000 --csv jfk_lax.csv

# bundled synthetic example, no network needed
python -m turbulence_tracker KJFK KLAX --sample

# tests
python -m pytest turbulence_tracker/tests
```

From Python:

```python
from turbulence_tracker.risk import score_route
from turbulence_tracker.sources import airport, fetch_pireps, fetch_advisories, route_bbox

o, d = airport("KJFK"), airport("KLAX")
rr = score_route(o, d, 35000,
                 pireps=fetch_pireps(route_bbox(o[1], o[2], d[1], d[2])),
                 advisories=fetch_advisories(),
                 when="2026-12-13T18:00Z")
print(rr)            # summary
rr.segments          # per-segment DataFrame
```

`score_route` takes plain DataFrames, so any data source works (see the column list at the top of `risk.py`). It also accepts the column names of the package's data pull module (`turb_intensity`, `coords`, `severity`, `source`), so its `fetch_pireps()` / `fetch_advisories()` output can be passed straight in.

## Methodology

### 1. Route geometry (`geo.py`)
- Distances use the haversine formula on a sphere of radius 3,440.065 nm.
- Route points come from **spherical linear interpolation** between the two airports' unit vectors, so the path is exact on the sphere and crosses the antimeridian correctly:

$$\mathbf{p}(t) = \frac{\sin((1-t)\,\omega)}{\sin\omega}\,\mathbf{a} + \frac{\sin(t\,\omega)}{\sin\omega}\,\mathbf{b}, \qquad \omega = \arccos(\mathbf{a}\cdot\mathbf{b})$$

- The route is split into equal segments of about 25 nm; each segment is scored at its midpoint.

### 2. Intensity scale
Reported intensities map to an ordinal 0-7 score: smooth 0, light 1, light-moderate 2, moderate 3, moderate-severe 4, severe 5, severe-extreme 6, extreme 7.

### 3. PIREP contribution
Each report's score is discounted by how far it is from the segment in space and time:

$$w = s \cdot e^{-\frac12 (d/60\,\text{nm})^2} \cdot e^{-\frac12 (\Delta h/4000\,\text{ft})^2} \cdot e^{-\text{age}/2\,\text{h}}$$

Reports more than 150 nm away are ignored. A segment takes the **maximum** discounted report rather than the sum, so ten pilots reporting the same bump don't add up to "extreme". All scales live in `ScoringParams` and are judgment calls, not calibrated values.

### 4. Advisory contribution
A segment inherits an advisory's intensity when its midpoint lies inside the advisory polygon (ray-casting test), the cruise altitude is inside the advisory's base-top band (±2,000 ft), and the advisory is valid at the flight time. Turbulence SIGMETs count as severe (5); AIRMET Tango and G-AIRMET turbulence count as moderate (3) unless a severity is given.

Segment score = max(PIREP score, advisory score).

### 5. Route summary and tail risk
Higher score means worse, so the tail is the **right** tail (the mirror of the returns-based VaR in `hw6_cz2990.py`):

$$\text{VaR}_{95} = Q_{0.95}(\text{segment scores}), \qquad \text{ES}_{95} = \mathbb{E}\left[\,S \mid S \ge \text{VaR}_{95}\,\right]$$

Segments are equal length, so this is the average score over the worst 5% of the route by distance. The summary also reports the mean, the max, and the share (and nm) of the route at moderate or worse. The plain-language risk level is a band on ES: smooth < 1, light < 2, moderate < 3.5, moderate-severe < 5, severe ≥ 5.

## Sample Result (synthetic data)

`python -m turbulence_tracker KJFK KLAX --sample` runs on **made-up inputs** in `sample_data.py` (moderate reports over the Rockies plus a severe SIGMET box over southwest Colorado). It is a demonstration of the method, not a real forecast.

```
KJFK -> KLAX at FL350, 2146 nm, 86 segments
  mean score        0.74
  max score         5.00
  VaR95 (segment)   4.53
  ES95 (worst 5%)  5.00
  share >= moderate 8.1% (175 nm)
  risk level        severe
```

The mean (0.74, "smooth") and the tail (ES 5.0, "severe") tell very different stories; that gap is exactly what the tail measure is for.

## Tests

`tests/test_route_risk.py` checks against known answers, including:
- equator-to-pole distance equals πR/2, and 1° of latitude ≈ 60 nm
- JFK-LAX great-circle distance ≈ 2,145 nm
- slerp midpoint of (0°, 0°)-(0°, 90°) is (0°, 45°); a path from 170°E to 170°W crosses 180°
- a PIREP exactly one scale away in distance, altitude and time scores 3·e^-0.5·e^-0.5·e^-1
- for scores 1..100: VaR95 = 95.05 and ES95 = 98
- advisories are ignored outside their altitude band or validity window
- API parsers handle two turbulence layers per PIREP and drop non-turbulence SIGMETs

## Limitations

- The live parsers in `sources.py` follow aviationweather.gov's JSON as commonly returned; the API's OpenAPI spec does not document response fields, so check them against a live response before relying on them.
- PIREPs are sparse and biased toward busy airspace; no reports does not mean smooth air.
- The route is the great circle, not the filed route, and altitude is held constant (no climb or descent).
- Kernel scales and the intensity-to-score mapping are reasonable defaults, not fitted to outcomes.
- Polygon containment treats lat/lon as planar, which is fine for advisory-sized areas away from the poles.
