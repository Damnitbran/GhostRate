"""Long-running crawl driver.

Alternates discovery and ingestion so the frontier keeps growing while it is
being drained: HTML pages surface new events, those events surface new players,
and those players' profiles surface more events.

Rate limits live in the client, not here - this script never bypasses them.
Stop it at any time; the frontier table makes the next run resume cleanly.
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost import crawl, db  # noqa: E402
from ghost.cuescore import CueScore  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--pages", type=int, default=6, help="HTML discovery hops per round")
    ap.add_argument("--events", type=int, default=200, help="API tournament pulls per round")
    ap.add_argument("--players", action="store_true",
                    help="also crawl player profiles (slow, low yield)")
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    args = ap.parse_args()

    conn = db.connect(args.db)
    client = CueScore(verbose=False)
    started = time.time()

    if not db.stats(conn)["pending"]:
        crawl.seed(conn)

    totals = {"events": 0, "matches_new": 0, "pages": 0, "discovered": 0}

    for rnd in range(1, args.rounds + 1):
        try:
            counts = crawl.run(conn, client, events=args.events,
                               pages=args.pages, players=args.players)
        except KeyboardInterrupt:
            print("\ninterrupted - frontier saved, rerun to resume")
            break
        except Exception:
            traceback.print_exc()
            time.sleep(30)
            continue

        for k, v in counts.items():
            totals[k] += v
        conn.commit()

        s = db.stats(conn)
        mins = (time.time() - started) / 60
        print(f"[round {rnd:>2}/{args.rounds}  {mins:5.1f}m] "
              f"+{counts['matches_new']:>4} matches  "
              f"| archive: {s['matches']:>7,} matches, {s['players']:>6,} players, "
              f"{s['events']:>5,} events, {s['pending']:>6,} queued", flush=True)

        if not s["pending"]:
            print("frontier exhausted")
            break

    s = db.stats(conn)
    print(f"\ndone in {(time.time() - started) / 60:.1f}m")
    print(f"  matches {s['matches']:,}  players {s['players']:,}  events {s['events']:,}")
    print(f"  games   {s['games']:,}")
    print(f"  span    {s['earliest'][:10]} .. {s['latest'][:10]}")
    conn.commit()
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
