"""Great-circle geometry helpers (NumPy only).

All latitudes/longitudes are in decimal degrees, distances in nautical miles.
"""

import numpy as np

EARTH_RADIUS_NM = 3440.065  # mean Earth radius in nautical miles


def _to_unit_vectors(lat, lon):
    """Convert lat/lon (deg) to 3-D unit vectors on the sphere."""
    lat = np.radians(np.asarray(lat, dtype=float))
    lon = np.radians(np.asarray(lon, dtype=float))
    return np.stack([np.cos(lat) * np.cos(lon),
                     np.cos(lat) * np.sin(lon),
                     np.sin(lat)], axis=-1)


def _to_latlon(v):
    """Convert 3-D vectors back to lat/lon (deg)."""
    v = np.asarray(v, dtype=float)
    lat = np.degrees(np.arctan2(v[..., 2], np.hypot(v[..., 0], v[..., 1])))
    lon = np.degrees(np.arctan2(v[..., 1], v[..., 0]))
    return lat, lon


def haversine_nm(lat1, lon1, lat2, lon2):
    """Great-circle distance in nautical miles. Broadcasts over arrays."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dphi = p2 - p1
    dlmb = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_NM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def great_circle_points(lat1, lon1, lat2, lon2, n_points):
    """Return n_points evenly spaced along the great circle, endpoints included.

    Uses spherical linear interpolation (slerp) between the two unit vectors,
    so it is exact on the sphere and handles crossing the antimeridian.
    """
    if n_points < 2:
        raise ValueError("n_points must be at least 2")
    a = _to_unit_vectors(lat1, lon1)
    b = _to_unit_vectors(lat2, lon2)
    omega = np.arccos(np.clip(np.dot(a, b), -1.0, 1.0))  # central angle
    t = np.linspace(0.0, 1.0, n_points)
    if omega < 1e-12:  # same airport: every point is the start point
        pts = np.repeat(a[None, :], n_points, axis=0)
    else:
        pts = (np.sin((1 - t) * omega)[:, None] * a
               + np.sin(t * omega)[:, None] * b) / np.sin(omega)
    return _to_latlon(pts)


def route_segments(lat1, lon1, lat2, lon2, segment_nm=25.0):
    """Split the great-circle route into segments of about segment_nm each.

    Returns a dict of NumPy arrays: start/end/mid lat-lon, segment length and
    the along-track distance of each segment midpoint from the origin.
    """
    total = float(haversine_nm(lat1, lon1, lat2, lon2))
    n_seg = max(1, int(np.ceil(total / segment_nm)))
    lats, lons = great_circle_points(lat1, lon1, lat2, lon2, 2 * n_seg + 1)
    # even indices are segment boundaries, odd indices are segment midpoints
    seg_len = total / n_seg
    return {
        "start_lat": lats[0:-1:2], "start_lon": lons[0:-1:2],
        "end_lat": lats[2::2], "end_lon": lons[2::2],
        "mid_lat": lats[1::2], "mid_lon": lons[1::2],
        "length_nm": np.full(n_seg, seg_len),
        "along_track_nm": (np.arange(n_seg) + 0.5) * seg_len,
        "total_nm": total,
    }


def point_in_polygon(lat, lon, poly_lats, poly_lons):
    """Ray-casting point-in-polygon test on lat/lon treated as planar.

    Fine for advisory-sized polygons (a few hundred nm) away from the poles.
    Polygons that cross the antimeridian are unwrapped to the point's side.
    """
    px, py = float(lon), float(lat)
    xs = np.asarray(poly_lons, dtype=float).copy()
    ys = np.asarray(poly_lats, dtype=float)
    # unwrap longitudes so the polygon is continuous near the test point
    xs = (xs - px + 180.0) % 360.0 - 180.0 + px
    inside = False
    n = len(xs)
    j = n - 1
    for i in range(n):
        if (ys[i] > py) != (ys[j] > py):
            x_cross = xs[i] + (py - ys[i]) * (xs[j] - xs[i]) / (ys[j] - ys[i])
            if px < x_cross:
                inside = not inside
        j = i
    return inside


def path_length_nm(lats, lons):
    """Cumulative along-path distance (nm) at each vertex of a polyline."""
    lats = np.asarray(lats, dtype=float)
    lons = np.asarray(lons, dtype=float)
    if lats.size == 0:
        return np.zeros(0)
    legs = haversine_nm(lats[:-1], lons[:-1], lats[1:], lons[1:])
    return np.concatenate([[0.0], np.cumsum(legs)])


def interpolate_path(lats, lons, dist_nm):
    """Points at the given along-path distances, slerping within each leg."""
    lats = np.asarray(lats, dtype=float)
    lons = np.asarray(lons, dtype=float)
    cum = path_length_nm(lats, lons)
    dist = np.clip(np.asarray(dist_nm, dtype=float), 0.0, cum[-1])
    vec = _to_unit_vectors(lats, lons)
    leg = np.clip(np.searchsorted(cum, dist, side="right") - 1, 0, len(cum) - 2)
    span = cum[leg + 1] - cum[leg]
    t = np.where(span > 0, (dist - cum[leg]) / np.where(span > 0, span, 1.0), 0.0)
    a, b = vec[leg], vec[leg + 1]
    omega = np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0))
    small = omega < 1e-12
    s = np.where(small, 1.0, np.sin(omega))
    wa = np.where(small, 1 - t, np.sin((1 - t) * omega) / s)
    wb = np.where(small, t, np.sin(t * omega) / s)
    return _to_latlon(wa[:, None] * a + wb[:, None] * b)


def path_segments(lats, lons, segment_nm=25.0):
    """Split an arbitrary polyline (e.g. a flown track) into ~segment_nm pieces.

    Same output keys as route_segments, so the scorers work on either.
    """
    cum = path_length_nm(lats, lons)
    total = float(cum[-1]) if cum.size else 0.0
    n_seg = max(1, int(np.ceil(total / segment_nm)))
    seg_len = total / n_seg
    marks = np.arange(2 * n_seg + 1) * (seg_len / 2)
    plats, plons = interpolate_path(lats, lons, marks)
    return {
        "start_lat": plats[0:-1:2], "start_lon": plons[0:-1:2],
        "end_lat": plats[2::2], "end_lon": plons[2::2],
        "mid_lat": plats[1::2], "mid_lon": plons[1::2],
        "length_nm": np.full(n_seg, seg_len),
        "along_track_nm": (np.arange(n_seg) + 0.5) * seg_len,
        "total_nm": total,
    }
