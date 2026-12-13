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
| Radar | NWS/NCEP GeoServer WMS, layer `conus_bref_qcd` (MRMS quality-controlled base reflectivity), the same national layer radar.weather.gov draws | CONUS only. Refreshed every 2 minutes. Animates the last 10 frames when "Animate radar loop" is on. |
| Radar value under the aircraft | WMS `GetFeatureInfo` on the same layer | Shown in dBZ with a light/moderate/heavy label. Falls back to "unavailable" if the request is blocked or the aircraft is outside CONUS. |
| Aircraft position | adsb.lol, then OpenSky (both free, no key), through `serve.py` | Polled every 15 seconds. The first feed that sees the aircraft wins. |
| Flight trail | Built in the browser from each poll | Saved in `localStorage` per aircraft, so a reload keeps the breadcrumb. |
| Basemap | Esri World Dark Gray canvas, with labels and state lines drawn above the radar | |

The plane icon rotates with the heading and is coloured by altitude
(teal below 10,000 ft, yellow below 25,000 ft, white below 35,000 ft, lilac above).

Flightradar24 itself has no free public API, so the page uses community ADS-B
feeds that see the same transponder. A Flightradar24 or FlightAware URL is only
used to read the callsign.

## Running it

No build step and no dependencies beyond Python 3:

```bash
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

- Radar coverage is the continental US. Over the Pacific or Asia the aircraft
  still shows, but there's no radar under it.
- Reflectivity is precipitation, not turbulence. Clear-air turbulence won't
  show on radar, and an aircraft at cruise is often above the echo tops.
- A flight only shows while it's airborne and in range of a volunteer ADS-B
  receiver.
- Not for navigation.
