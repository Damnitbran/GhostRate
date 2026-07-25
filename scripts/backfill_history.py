"""Reconstruct what every rating was on past dates.

The archive holds six years of results, so we can ask what Ghost would have said
at any point in that span - not by replaying old snapshots, but by refitting from
scratch at each date using only the matches played before it. Decay is measured
from the cutoff too, so a rating for March 2025 is exactly what March 2025 knew.

Snapshots land in the `ratings` table keyed by date, which is what turns a
leaderboard into a trajectory.

    python scripts/backfill_history.py --months 24
    python scripts/backfill_history.py --months 36 --every 3
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import db  # noqa: E402
from ghost.cli import load_observations  # noqa: E402
from ghost.model import calibrate, fit  # noqa: E402


def month_starts(oldest: datetime, newest: datetime, every: int) -> list[datetime]:
    """First of each month in range, stepping `every` months."""
    out = []
    year, month = oldest.year, oldest.month
    while True:
        when = datetime(year, month, 1, tzinfo=timezone.utc)
        if when > newest:
            break
        if when > oldest:
            out.append(when)
        month += every
        while month > 12:
            month -= 12
            year += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=24, help="how far back to go")
    ap.add_argument("--every", type=int, default=1, help="months between snapshots")
    ap.add_argument("--min-robustness", type=float, default=20.0,
                    help="skip storing ratings thinner than this, to keep the table small")
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    args = ap.parse_args()

    conn = db.connect(args.db)
    now = datetime.now(timezone.utc)
    oldest = now - timedelta(days=args.months * 30.44)

    span = conn.execute(
        "SELECT MIN(played_at) FROM matches WHERE played_at > ''").fetchone()[0]
    if span:
        first = datetime.fromisoformat(span.replace("Z", "+00:00"))
        oldest = max(oldest, first)

    cutoffs = month_starts(oldest, now, args.every)
    if not cutoffs:
        sys.exit("no months in range - is the archive empty?")

    print(f"refitting at {len(cutoffs)} dates, {cutoffs[0].date()} to {cutoffs[-1].date()}")
    print("each one sees only the matches played before it\n", flush=True)

    started = time.time()
    stored = 0

    for i, cutoff in enumerate(cutoffs, 1):
        obs = load_observations(conn, as_of=cutoff, before=cutoff)
        if len(obs) < 200:
            print(f"  {cutoff.date()}  only {len(obs)} matches, skipped", flush=True)
            continue

        result = calibrate(fit(obs))
        rows = result.table(min_robustness=args.min_robustness)
        stamp = cutoff.date().isoformat()
        conn.execute("DELETE FROM ratings WHERE computed_at = ?", (stamp,))
        db.save_ratings(conn, rows, computed_at=stamp)
        conn.commit()
        stored += len(rows)

        top = rows[0] if rows else None
        print(f"  {cutoff.date()}  {len(obs):>6,} matches  {len(rows):>5,} rated"
              f"   top: {top.rating:>5.0f}" if top else "", flush=True)

        if i % 6 == 0:
            print(f"    ... {i}/{len(cutoffs)}, {(time.time()-started)/60:.1f}m",
                  flush=True)

    snapshots = conn.execute(
        "SELECT COUNT(DISTINCT computed_at) FROM ratings").fetchone()[0]
    print(f"\ndone in {(time.time()-started)/60:.1f}m")
    print(f"  {stored:,} rating rows across {snapshots} snapshots")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
