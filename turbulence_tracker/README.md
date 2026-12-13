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
