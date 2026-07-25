"""Re-read the handicap flag for events archived before we tracked it.

The schema migration guesses from the event name, which catches the obvious
cases and misses anything named in a language we did not think of. This asks the
API, which knows: a handicapped tournament carries a handicap object, an ordinary
one carries an empty list.

Only the flag is updated - matches already stored are left alone.

    python scripts/backfill_handicap.py            # events we have never checked
    python scripts/backfill_handicap.py --all      # re-check everything
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import db  # noqa: E402
from ghost.cuescore import CueScore  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="re-check every event")
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    args = ap.parse_args()

    conn = db.connect(args.db)

    # Events with matches are the only ones that can affect a rating.
    where = "match_count > 0"
    if not args.all:
        # Name-guessed rows are the ones most worth confirming, plus anything
        # never seen by a version that recorded the flag.
        where += " AND (handicap = 1 OR fetched_at IS NULL OR handicap IS NULL)"
    rows = conn.execute(
        f"SELECT event_id, name, handicap FROM events WHERE {where} "
        f"ORDER BY match_count DESC LIMIT ?", (args.limit,)).fetchall()

    if not rows:
        print("nothing to check")
        return 0

    print(f"checking {len(rows):,} events "
          f"(~{len(rows) * 1.5 / 60:.0f} min at the polite rate)\n", flush=True)

    client = CueScore(verbose=False)
    started = time.time()
    changed = confirmed = missing = 0

    for i, row in enumerate(rows, 1):
        doc = client.tournament(row["event_id"])
        if doc is None:
            missing += 1
            continue
        flag = db.is_handicap(doc)
        if flag != (row["handicap"] or 0):
            conn.execute("UPDATE events SET handicap = ? WHERE event_id = ?",
                         (flag, row["event_id"]))
            # Commit immediately. Batching writes here would hold the write lock
            # across the next batch of network calls - a minute or more - and
            # anything else touching the archive would time out waiting on a
            # transaction that is only sitting around waiting for HTTP.
            conn.commit()
            changed += 1
            verb = "handicap" if flag else "NOT handicap"
            print(f"  {verb:<13} {row['name'][:56]}", flush=True)
        else:
            confirmed += 1
        if i % 50 == 0:
            print(f"  ... {i}/{len(rows)}  {(time.time()-started)/60:.1f}m", flush=True)

    conn.commit()
    total_hc = conn.execute(
        "SELECT COUNT(*) FROM events WHERE handicap = 1 AND match_count > 0").fetchone()[0]
    hc_matches = conn.execute(
        """SELECT COUNT(*) FROM matches m JOIN events e ON e.event_id = m.event_id
            WHERE e.handicap = 1""").fetchone()[0]
    total_matches = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]

    print(f"\ndone in {(time.time()-started)/60:.1f}m")
    print(f"  corrected {changed}, confirmed {confirmed}, unavailable {missing}")
    print(f"  handicap events now: {total_hc:,}")
    print(f"  matches excluded from the fit: {hc_matches:,} of {total_matches:,} "
          f"({hc_matches / max(total_matches, 1):.1%})")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
