# Live flight over NWS radar

A single static web page that puts a live aircraft position on top of the
National Weather Service radar mosaic, so you can see whether a flight is
heading into convective weather (a common source of turbulence).

Example: `index.html?flight=KAL036`. You can also paste a Flightradar24 link,
such as `https://www.flightradar24.com/KAL036/42f81609`, and the page pulls out
the callsign.

The map opens on the same view as radar.weather.gov. To reuse any
radar.weather.gov view, copy its `settings=` value into this page's URL:
`index.html?flight=KAL036&settings=v1_eyJ...`. The page reads the centre, zoom,
radar opacity and whether the loop is animating.

## How it works

| Layer | Source | Notes |
| --- | --- | --- |
| Radar (US) | NWS/NCEP GeoServer WMS, layer `conus_bref_qcd` (MRMS quality-controlled base reflectivity), the same national layer radar.weather.gov draws | CONUS only. Refreshed every 2 minutes. Animates the last 10 frames when "Animate radar loop" is on; new frames are loaded off-screen and swapped in only once they've drawn, so the radar never blanks during a refresh. |
| Radar (Canada) | Environment Canada GeoMet WMS, layers `RADAR_1KM_RRAI` (rain) and `RADAR_1KM_RSNO` (snow) | Fills the gap once a flight leaves the US. Shares the opacity slider. |
| Radar (rest of the world) | [RainViewer](https://www.rainviewer.com/api.html) global composite, latest frame | Shown when the view reaches outside North America (e.g. KAL479 Seoul to Ho Chi Minh City). Free for personal use with limits (no loop, native tiles to zoom 7, 100 requests per minute per IP), so it is refreshed every 10 minutes. |
| Which radar loads | `REGIONS` in `providers.js` | Each regional source is only added, animated and queried while the map view overlaps its coverage box, so a flight over Asia makes no requests to the NWS or Canadian servers (and vice versa for RainViewer). |
| Radar value under the aircraft | WMS `GetFeatureInfo` on the NWS layer, then on GeoMet | NWS gives dBZ; GeoMet gives a rain rate (mm/h) or snow rate (cm/h). Outside North America there's no point readout; "Radar ahead" then summarises the weather model along the next hour instead. |
| Turbulence near cruise level | `serve.py /api/turbulence`: international SIGMET areas for turbulence and thunderstorms (worldwide), plus aviationweather.gov PIREPs (last 2 h) and US G-AIRMET / SIGMET areas when the view touches North America | Only areas whose altitude band is within 4,000 ft of the aircraft's level and valid now or in the next 3 hours. Areas are coloured by severity (dashed = forecast, not yet valid); pilot reports are triangles. Reloads when the map moves and every 5 minutes. |
| Clouds at cruise level | `serve.py /api/clouds`: Open-Meteo GFS/ICON pressure-level cloud cover | The aircraft altitude is turned into a pressure level with the ICAO standard atmosphere (FL350 is about 238 hPa) and cloud cover is interpolated between the two model levels around it, on a 1 degree grid about 8 degrees across the aircraft. White shading = more cloud. The side panel shows the value at the aircraft. Model data, not an observation. |
| Aircraft position | adsb.lol, then [adsb.fi](https://adsb.fi) open data, then OpenSky (all free, no key), through `serve.py` | Polled every 15 seconds; the first feed that sees the aircraft wins. OpenSky is asked at most once a minute. `serve.py` caches answers for a few seconds and, when a feed answers 429 Too Many Requests, leaves it alone until its Retry-After time (OpenSky: `X-Rate-Limit-Retry-After-Seconds`, default 5 min); the page says the feed is paused rather than showing an error. With `OPENSKY_CLIENT_ID`/`SECRET` set, the proxy also signs in to OpenSky for its larger allowance. adsb.fi data is for personal, non-commercial use. |
| Flight trail | Built in the browser from each poll | Saved in `localStorage` per aircraft, so a reload keeps the breadcrumb. |
| Basemap | Esri World Dark Gray canvas, with labels and state lines drawn above the radar | |

The plane icon rotates with the heading and is coloured by altitude
(teal below 10,000 ft, yellow below 25,000 ft, white below 35,000 ft, lilac above).

Flightradar24 itself has no free public API, so the page uses community ADS-B
feeds that see the same transponder. A Flightradar24 or FlightAware URL is only
used to read the callsign.

## Predicted path and turbulence outlook

Once the aircraft is found, the page asks `serve.py` for `/api/predict`, which
runs `turbulence_tracker/predicted_path.py`:

1. **Route.** It gets the origin and destination from adsb.lol's crowd-maintained route
   database (KAL479: RKSI-VVTS), with hexdb.io's route table as the fallback (KAL036:
   KATL-RKSI; adsb.lol has no entry for it). hexdb.io can be years old: it still has
   KAL479 going to Hanoi, so when the two disagree adsb.lol wins and the page says so.
   You can override this with `&origin=KATL&dest=RKSI` in the page URL.
2. **History.** It gets the last 6 days of OpenSky departures from the origin, keeps those
   flying the same callsign (a different tail most days), and downloads each one's track.
3. **Prediction.** The past track that passes closest to the aircraft's current position is the
   reference, and the predicted path is that track from here onward. If no past track is
   usable, the path is the great circle to the destination.
4. **Turbulence.** `risk.score_path` splits the path into ~25 nm segments and gives each one
   an ETA from the current ground speed. It scores each segment from live PIREPs (last 2 h)
   and turbulence advisories (SIGMET, international SIGMET, AIRMET, G-AIRMET). An advisory
   only counts if it's valid at the segment's ETA, so a G-AIRMET forecast snapshot for
   +3 h affects the far end of the path, not the part just ahead.

On the map, past flights are thin grey dashes. The predicted path is a thick dashed line,
coloured by segment score: green smooth, yellow light, orange moderate, red
moderate-severe, magenta severe. It's thicker for the next 60 minutes, with a
`+60 min` marker. The panel shows the risk level for the next hour and for the
rest of the route, using the same ES/VaR tail measure as `score_route`. It also
shows the strongest radar echo on the next hour of path, sampled from the NWS layer.

**OpenSky needs a free account for step 2.** Anonymous access gets live tracks
only; past flights answer 403 "You cannot access historical flights". Without an
account, the page falls back to the great circle and says why. To turn history on:

1. Sign up at opensky-network.org, open your Account page, and create an API client.
2. Start the server with the client's credentials:

   ```bash
   # macOS / Linux
   OPENSKY_CLIENT_ID=... OPENSKY_CLIENT_SECRET=... python serve.py
   # Windows PowerShell
   $env:OPENSKY_CLIENT_ID="..."; $env:OPENSKY_CLIENT_SECRET="..."; python serve.py
   ```

Today's flown track (thin white line) comes from OpenSky's live track, which
works without an account.

The prediction refreshes every 5 minutes. Past flights and tracks are cached in
`turbulence_tracker/.cache/`, which keeps OpenSky usage low. Anonymous access
gets 400 credits a day; a 2-day departures query costs 30. With
`OPENSKY_CLIENT_ID` / `OPENSKY_CLIENT_SECRET` set, `serve.py` uses an OAuth
token for a bigger allowance.

### When the flight isn't airborne

If no feed has the aircraft (on the ground, not yet departed, or beyond the
receivers, e.g. mid-Pacific), the page still shows a route outlook:
`/api/predict` without `lat`/`lon` returns the whole of the flight's most
recent past track (or the origin-to-destination great circle if there's no
history), scored against current PIREPs and advisories and timed as if it
departed now at 480 kt. "Next hour" becomes "First hour" (after take-off).
The map zooms to the route once. As soon as a feed sees the aircraft again,
the live prediction replaces it.

### When there's no live position

Over the North Pacific there are no ADS-B ground receivers, so a long-haul
flight can vanish from every feed for hours while it's still flying. The page
remembers the last live fix (in `localStorage`; older versions' saved trails
work too). If it was airborne within the last 20 hours, the page:

- leaves a grey plane at the last fix,
- predicts the path from that fix and moves a **yellow dashed plane** along it
  at the last ground speed, with a dashed uncertainty ring (8% of the distance
  dead-reckoned, at least 15 nm),
- labels it "Estimated" in the bottom bar and explains it in the panel, and
- runs the turbulence outlook from the estimated position.

The live position replaces it as soon as a feed sees the aircraft again.
With no recent fix, the page shows the planned route instead (below).

### Layout

The bottom bar always shows the callsign, route progress (origin to
destination, nm and time to go), status (En route / Climbing / Descending / On
ground / Estimated / Not visible), altitude, ground speed, heading, the
next-hour turbulence level, clouds at cruise level and the age of the last
position. The side panel folds away with its ✕ button or the **P** key, and
the page remembers that choice.

On phones and tablets:

- **Phone (portrait):** the bar becomes three compact rows (callsign, status
  and turbulence; route progress; altitude, speed and heading). The panel is a
  bottom sheet that starts folded ("☰ Details") and closes when you tap the
  map. Zoom buttons are hidden, so use pinch to zoom.
- **Phone (landscape):** a single squeezed bar so the map keeps its height.
- **iPad:** the panel starts folded in portrait and open in landscape. The bar
  drops the clouds and last-position cells below 900 px.
- **Touch:** tap near the dashed path (within about 60 px) to pin that
  stretch's card, and tap elsewhere to clear it. Touch targets are larger, and
  the search box uses 16 px text so iOS doesn't zoom in on focus.

### Reading the path

Hover anywhere within about 60 pixels of the dashed path: the nearest stretch is
redrawn thick ("magnified"), a dot snaps to the closest point and a card shows
that stretch's ETA, turbulence score and level, any advisory it crosses, nearby
pilot reports and forecast cloud cover at cruise level. You don't need to land
the cursor on the line itself.

## Running it

No build step. The map and live position need only Python 3; the predicted
path needs the package's requirements:

```bash
pip install -r turbulence_tracker/requirements.txt
cd turbulence_tracker/radar_flight_map
python serve.py
# open http://localhost:8000/?flight=KAL036
```

`serve.py` is needed because adsb.lol and OpenSky don't send CORS headers, so
a browser page can't call them directly. It serves the page and forwards
`/proxy/adsb.lol/...` and `/proxy/opensky/...` to those two hosts only. The NWS
radar does allow browser requests, so the radar works on any static host (such
as GitHub Pages), but the aircraft won't show there without the proxy.

## Limits

- The predicted path is "where this flight went on a recent day", not the filed
  flight plan. Over the Pacific, track systems and winds can move the route by
  hundreds of miles from day to day.
- No-advisory/no-PIREP means "nothing reported", not "smooth". Over oceans and
  most of Asia there are almost no PIREPs and only international SIGMETs, so
  the outlook also scores a weather-model index at cruise (Open-Meteo):
  vertical wind shear for clear-air turbulence (onset 3 kt/1000 ft, +1 point
  per 2 kt/1000 ft, capped at 3.5 "moderate-severe") and CAPE with cloud at
  cruise for convection (capped at 2.5). A segment's score is the worst of
  reports, advisories and model. Model grids smooth out real shear peaks, so
  treat it as a screening index, not a forecast of the ride.

- Detailed radar (with a loop and a value under the aircraft) covers the US and
  Canada. Elsewhere it's RainViewer's coarser global picture; the cloud layer
  and the model turbulence index work everywhere because they're global models.
- Reflectivity is precipitation, not turbulence. Clear-air turbulence won't
  show on radar, and an aircraft at cruise is often above the echo tops.
- A flight only shows while it's airborne and in range of a volunteer ADS-B
  receiver.
- Not for navigation.
