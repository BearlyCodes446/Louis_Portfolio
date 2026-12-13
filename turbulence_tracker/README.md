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
