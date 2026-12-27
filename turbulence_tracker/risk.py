"""Score turbulence risk along a great-circle route.

Inputs are plain pandas DataFrames so any data source can feed them:

pireps:      lat, lon, alt_ft, intensity (e.g. "LGT", "MOD", "MOD-SEV"), obs_time (UTC)
advisories:  lats (list), lons (list), base_ft, top_ft, intensity,
             valid_from, valid_to (UTC), kind ("SIGMET", "AIRMET", "G-AIRMET")

The data pull module's column names (turb_intensity; coords as (lat, lon)
tuples, severity, source) are accepted too and mapped by normalise_inputs.

Each route segment gets a 0-7 risk score on the turbulence intensity scale
(1 = light, 3 = moderate, 5 = severe, 7 = extreme). The route is then
summarised like a loss distribution: mean, max, and a tail measure in the
spirit of VaR / Expected Shortfall over the worst 5% of segments.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .geo import haversine_nm, path_segments, point_in_polygon, route_segments

# Ordinal intensity scale. Ranges like "LGT-MOD" sit halfway between.
INTENSITY_SCALE = {
    "NEG": 0.0, "NONE": 0.0, "SMTH": 0.0, "SMOOTH": 0.0,
    "SMTH-LGT": 0.5,
    "LGT": 1.0, "LIGHT": 1.0,
    "LGT-MOD": 2.0,
    "MOD": 3.0, "MODERATE": 3.0,
    "MOD-SEV": 4.0,
    "SEV": 5.0, "SEVERE": 5.0,
    "SEV-EXTM": 6.0,
    "EXTM": 7.0, "EXTREME": 7.0,
}

MODERATE = 3.0


def intensity_to_score(label):
    """Map a turbulence intensity label to the 0-7 scale (NaN if unknown)."""
    if label is None or (isinstance(label, float) and np.isnan(label)):
        return np.nan
    key = str(label).strip().upper().replace(" ", "").replace("_", "-")
    if key in INTENSITY_SCALE:
        return INTENSITY_SCALE[key]
    # tolerate "OCNL MOD", "MOD CHOP", "CONS SEV" etc. by taking the worst word
    hits = [v for k, v in INTENSITY_SCALE.items() if k in key and "-" not in k]
    return max(hits) if hits else np.nan


@dataclass
class ScoringParams:
    """Tuning knobs. Defaults are judgment calls, not calibrated values."""
    segment_nm: float = 25.0         # route resolution
    horiz_scale_nm: float = 60.0     # PIREP influence falls to 61% at this distance
    vert_scale_ft: float = 4000.0    # ...and at this altitude difference
    time_scale_hr: float = 2.0       # ...and decays by 1/e every this many hours
    max_radius_nm: float = 150.0     # ignore PIREPs farther than this
    advisory_alt_buffer_ft: float = 2000.0
    tail_alpha: float = 0.95         # worst (1 - alpha) of segments = the tail


def normalise_inputs(pireps, advisories):
    """Accept either this module's column names or the data pull module's."""
    if pireps is not None and len(pireps) and "intensity" not in pireps:
        pireps = pireps.rename(columns={"turb_intensity": "intensity"})
    if advisories is not None and len(advisories):
        advisories = advisories.copy()
        if "lats" not in advisories and "coords" in advisories:
            advisories["lats"] = advisories["coords"].map(lambda c: [p[0] for p in c])
            advisories["lons"] = advisories["coords"].map(lambda c: [p[1] for p in c])
        if "intensity" not in advisories and "severity" in advisories:
            advisories["intensity"] = advisories["severity"]
        if "kind" not in advisories and "source" in advisories:
            advisories["kind"] = advisories["source"]
            if "hazard" in advisories:  # e.g. "ISIGMET TS" for thunderstorm areas
                ts = advisories["hazard"].astype(str).str.upper().eq("TS")
                advisories.loc[ts, "kind"] = advisories.loc[ts, "kind"].astype(str) + " TS"
    return pireps, advisories


def _gaussian(x, scale):
    return np.exp(-0.5 * (np.asarray(x, dtype=float) / scale) ** 2)


def pirep_segment_scores(seg, pireps, cruise_ft, when, params):
    """Score each segment from nearby PIREPs.

    Each report's intensity is discounted by a Gaussian kernel in horizontal
    distance and altitude, and exponentially by age. A segment takes the
    largest discounted report (max, not sum, so ten pilots reporting the same
    bump don't stack into "extreme").

    Returns (scores, n_nearby) arrays with one value per segment.
    """
    n_seg = len(seg["mid_lat"])
    if pireps is None or len(pireps) == 0:
        return np.zeros(n_seg), np.zeros(n_seg, dtype=int)

    sev = pireps["intensity"].map(intensity_to_score).to_numpy(dtype=float)
    alt = pireps["alt_ft"].to_numpy(dtype=float)
    ok = ~np.isnan(sev) & ~np.isnan(alt)
    sev, alt = sev[ok], alt[ok]
    plat = pireps["lat"].to_numpy(dtype=float)[ok]
    plon = pireps["lon"].to_numpy(dtype=float)[ok]

    if "obs_time" in pireps and when is not None:
        obs = pd.to_datetime(pireps["obs_time"], utc=True)[ok]
        age_hr = ((pd.Timestamp(when) - obs).dt.total_seconds() / 3600).to_numpy()
        k_t = np.exp(-np.clip(age_hr, 0, None) / params.time_scale_hr)
    else:
        k_t = np.ones(len(sev))

    # distance matrix: segments x reports
    d = haversine_nm(seg["mid_lat"][:, None], seg["mid_lon"][:, None],
                     plat[None, :], plon[None, :])
    k_h = _gaussian(d, params.horiz_scale_nm) * (d <= params.max_radius_nm)
    k_v = _gaussian(alt - cruise_ft, params.vert_scale_ft)[None, :]
    weighted = sev[None, :] * k_h * k_v * k_t[None, :]

    scores = weighted.max(axis=1) if weighted.shape[1] else np.zeros(n_seg)
    n_nearby = (d <= params.max_radius_nm).sum(axis=1)
    return scores, n_nearby


def advisory_segment_scores(seg, advisories, cruise_ft, when, params):
    """Score each segment from SIGMET / AIRMET / G-AIRMET polygons.

    A segment inherits an advisory's intensity when its midpoint is inside the
    polygon, cruise altitude is within the advisory's base-top band (plus a
    buffer), and the advisory is valid at `when`. Returns (scores, labels).
    """
    n_seg = len(seg["mid_lat"])
    scores = np.zeros(n_seg)
    labels = [[] for _ in range(n_seg)]
    if advisories is None or len(advisories) == 0:
        return scores, labels

    buf = params.advisory_alt_buffer_ft
    # `when` may be one time for the whole route or one per segment (ETA).
    seg_times = None
    if when is not None and not isinstance(when, pd.Timestamp) and np.ndim(when) == 1:
        seg_times = pd.DatetimeIndex(when)
    for _, adv in advisories.iterrows():
        sev = intensity_to_score(adv.get("intensity"))
        if np.isnan(sev):
            continue
        base = adv.get("base_ft", np.nan)
        top = adv.get("top_ft", np.nan)
        base = -np.inf if pd.isna(base) else float(base)
        top = np.inf if pd.isna(top) else float(top)
        if not (base - buf <= cruise_ft <= top + buf):
            continue
        vf, vt = adv.get("valid_from"), adv.get("valid_to")
        valid = np.ones(n_seg, dtype=bool)
        if when is not None:
            t = seg_times if seg_times is not None else pd.DatetimeIndex([pd.Timestamp(when)] * n_seg)
            if pd.notna(vf):
                valid &= np.asarray(t >= pd.Timestamp(vf))
            if pd.notna(vt):
                valid &= np.asarray(t <= pd.Timestamp(vt))
            if not valid.any():
                continue
        for i in range(n_seg):
            if valid[i] and point_in_polygon(seg["mid_lat"][i], seg["mid_lon"][i],
                                adv["lats"], adv["lons"]):
                if sev > scores[i]:
                    scores[i] = sev
                labels[i].append(str(adv.get("kind", "ADVISORY")))
    return scores, labels


def tail_risk(scores, alpha=0.95):
    """VaR / ES style tail measures for a vector of segment scores.

    Higher score = worse, so the tail is the right tail (unlike returns).
    VaR_alpha: the alpha-percentile segment score.
    ES_alpha:  mean score of the segments at or above VaR_alpha
               (the "worst 5%" when alpha = 0.95).
    """
    s = np.asarray(scores, dtype=float)
    if s.size == 0:
        return 0.0, 0.0
    var = float(np.percentile(s, alpha * 100))
    es = float(s[s >= var].mean())
    return var, es


@dataclass
class RouteRisk:
    origin: str
    destination: str
    cruise_ft: float
    distance_nm: float
    segments: pd.DataFrame
    summary: dict = field(default_factory=dict)

    def __str__(self):
        s = self.summary
        a = int(round(s["tail_alpha"] * 100))
        return (f"{self.origin} -> {self.destination} at FL{int(self.cruise_ft // 100):03d}, "
                f"{self.distance_nm:.0f} nm, {len(self.segments)} segments\n"
                f"  mean score        {s['mean']:.2f}\n"
                f"  max score         {s['max']:.2f}\n"
                f"  VaR{a} (segment)   {s['var']:.2f}\n"
                f"  ES{a} (worst {100 - a}%)  {s['es']:.2f}\n"
                f"  share >= moderate {s['share_moderate_plus']:.1%} "
                f"({s['nm_moderate_plus']:.0f} nm)\n"
                f"  risk level        {s['level']}")


def risk_level(es):
    """Plain-language band for the tail score."""
    if es < 1.0:
        return "smooth"
    if es < 2.0:
        return "light"
    if es < 3.5:
        return "moderate"
    if es < 5.0:
        return "moderate-severe"
    return "severe"


def score_route(origin, destination, cruise_ft, pireps=None, advisories=None,
                when=None, params=None):
    """Score turbulence risk along the great circle between two airports.

    origin / destination: (code, lat, lon) tuples.
    when: flight time (UTC) used for PIREP age and advisory validity.
    """
    params = params or ScoringParams()
    o_code, o_lat, o_lon = origin
    d_code, d_lat, d_lon = destination
    if when is not None:
        when = pd.Timestamp(when)
        when = when.tz_localize("UTC") if when.tzinfo is None else when.tz_convert("UTC")

    pireps, advisories = normalise_inputs(pireps, advisories)
    seg = route_segments(o_lat, o_lon, d_lat, d_lon, params.segment_nm)
    p_score, n_near = pirep_segment_scores(seg, pireps, cruise_ft, when, params)
    a_score, a_label = advisory_segment_scores(seg, advisories, cruise_ft, when, params)
    score = np.maximum(p_score, a_score)

    df = pd.DataFrame({
        "along_track_nm": seg["along_track_nm"],
        "mid_lat": seg["mid_lat"], "mid_lon": seg["mid_lon"],
        "length_nm": seg["length_nm"],
        "pirep_score": p_score, "pireps_nearby": n_near,
        "advisory_score": a_score,
        "advisories": [", ".join(sorted(set(x))) for x in a_label],
        "score": score,
    })
    var, es = tail_risk(score, params.tail_alpha)
    mod = score >= MODERATE
    summary = {
        "mean": float(score.mean()), "max": float(score.max()),
        "var": var, "es": es, "tail_alpha": params.tail_alpha,
        "share_moderate_plus": float(mod.mean()),
        "nm_moderate_plus": float(seg["length_nm"][mod].sum()),
        "level": risk_level(es),
    }
    return RouteRisk(o_code, d_code, cruise_ft, seg["total_nm"], df, summary)


def _utc(t):
    t = pd.Timestamp(t)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def score_path(lats, lons, cruise_ft, pireps=None, advisories=None, now=None,
               speed_kt=None, horizon_min=60.0, params=None, model=None):
    """Score turbulence risk along an arbitrary path, e.g. a predicted track.

    Unlike score_route, each segment gets its own ETA (now + distance / speed),
    so an advisory only counts if it is valid when the aircraft gets there,
    and the result is split into the next `horizon_min` minutes and the rest.
    PIREPs are aged against `now`: they are observations, not forecasts.

    model: optional callable(mid_lats, mid_lons, etas) -> DataFrame with one
    row per segment and columns score, label (plus anything else, e.g.
    cloud_pct, vws, cape, which are copied through). Used for weather-model
    turbulence indices where there are no reports (see model_wx.py). A
    failing model is ignored, so the PIREP / advisory score still comes back.

    Returns (segments DataFrame, {"next": summary, "rest": summary, "all": summary}).
    """
    params = params or ScoringParams()
    now = _utc(now) if now is not None else pd.Timestamp.now(tz="UTC")
    pireps, advisories = normalise_inputs(pireps, advisories)
    seg = path_segments(lats, lons, params.segment_nm)

    if speed_kt and speed_kt > 0:
        eta_min = seg["along_track_nm"] / speed_kt * 60.0
    else:
        eta_min = np.full(len(seg["mid_lat"]), np.nan)
    eta = pd.DatetimeIndex([now + pd.Timedelta(minutes=float(m)) if np.isfinite(m) else now
                            for m in eta_min])

    p_score, n_near = pirep_segment_scores(seg, pireps, cruise_ft, now, params)
    a_score, a_label = advisory_segment_scores(seg, advisories, cruise_ft, eta, params)
    n_seg = len(seg["mid_lat"])
    m_score, m_label, m_extra = np.zeros(n_seg), [""] * n_seg, {}
    if model is not None and n_seg:
        try:
            m = model(seg["mid_lat"], seg["mid_lon"], eta)
        except Exception:  # noqa: BLE001 - model data is optional
            m = None
        if m is not None and len(m) == n_seg:
            m_score = m["score"].fillna(0).to_numpy(dtype=float)
            m_label = [str(x) if isinstance(x, str) else "" for x in m["label"]]
            m_extra = {c: m[c].to_numpy() for c in ("cloud_pct", "vws", "cape") if c in m}
    score = np.maximum(np.maximum(p_score, a_score), m_score)

    df = pd.DataFrame({
        "along_track_nm": seg["along_track_nm"],
        "start_lat": seg["start_lat"], "start_lon": seg["start_lon"],
        "end_lat": seg["end_lat"], "end_lon": seg["end_lon"],
        "mid_lat": seg["mid_lat"], "mid_lon": seg["mid_lon"],
        "length_nm": seg["length_nm"],
        "eta_min": eta_min, "eta": eta,
        "pirep_score": p_score, "pireps_nearby": n_near,
        "advisory_score": a_score,
        "advisories": [", ".join(sorted(set(x))) for x in a_label],
        "model_score": m_score, "model": m_label,
        "score": score,
        **m_extra,
    })
    in_horizon = (df["eta_min"] <= horizon_min).to_numpy()
    if not np.isfinite(eta_min).any():
        in_horizon[:] = False

    def summarise(mask):
        s = score[mask]
        if s.size == 0:
            return {"segments": 0, "nm": 0.0, "mean": 0.0, "max": 0.0,
                    "var": 0.0, "es": 0.0, "level": "smooth", "worst": None}
        var, es = tail_risk(s, params.tail_alpha)
        sub = df[mask]
        w = sub.loc[sub["score"].idxmax()]
        return {"segments": int(s.size), "nm": float(sub["length_nm"].sum()),
                "mean": float(s.mean()), "max": float(s.max()), "var": var, "es": es,
                "level": risk_level(es),
                "share_moderate_plus": float((s >= MODERATE).mean()),
                "worst": {"lat": float(w["mid_lat"]), "lon": float(w["mid_lon"]),
                          "score": float(w["score"]), "eta_min": float(w["eta_min"]),
                          "advisories": w["advisories"],
                          "model": w["model"] if w["model_score"] >= max(
                              w["pirep_score"], w["advisory_score"]) and w["model_score"] > 0
                          else ""}}

    return df, {"next": summarise(in_horizon), "rest": summarise(~in_horizon),
                "all": summarise(np.ones(len(df), dtype=bool)),
                "horizon_min": horizon_min}
