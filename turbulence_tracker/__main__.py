"""Command line: python -m turbulence_tracker KJFK KLAX --alt 35000

Pulls live PIREPs and turbulence advisories from aviationweather.gov and
prints the route risk summary plus the worst segments.
Use --sample to run on the bundled synthetic example instead (no network).
"""

import argparse

import pandas as pd

from . import sources
from .risk import ScoringParams, score_route


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score turbulence risk along a great-circle route.")
    ap.add_argument("origin")
    ap.add_argument("destination")
    ap.add_argument("--alt", type=float, default=35000, help="cruise altitude in feet")
    ap.add_argument("--segment-nm", type=float, default=25.0)
    ap.add_argument("--age", type=int, default=3, help="PIREP look-back in hours")
    ap.add_argument("--sample", action="store_true", help="use bundled synthetic data (offline)")
    ap.add_argument("--csv", help="write per-segment scores to this CSV")
    args = ap.parse_args(argv)

    o = sources.airport(args.origin)
    d = sources.airport(args.destination)
    if args.sample:
        from .sample_data import sample_inputs
        pireps, advisories, when = sample_inputs()
    else:
        when = pd.Timestamp.now(tz="UTC")
        pireps = sources.fetch_pireps(sources.route_bbox(o[1], o[2], d[1], d[2]), args.age)
        advisories = sources.fetch_advisories()

    rr = score_route(o, d, args.alt, pireps, advisories, when,
                     ScoringParams(segment_nm=args.segment_nm))
    print(rr)
    print("\nWorst segments:")
    cols = ["along_track_nm", "mid_lat", "mid_lon", "pirep_score", "advisory_score",
            "advisories", "score"]
    print(rr.segments.nlargest(5, "score")[cols].round(2).to_string(index=False))
    if args.csv:
        rr.segments.to_csv(args.csv, index=False)
        print(f"\nWrote {args.csv}")


if __name__ == "__main__":
    main()
