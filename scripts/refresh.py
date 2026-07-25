"""The whole pipeline, end to end.

    crawl -> rate -> publish

This is what a scheduled job runs. Everything it touches is idempotent: events
are fetched once and cached forever, the fit is deterministic, and the site is
regenerated from scratch each time. Running it twice in a row is harmless.

    python scripts/refresh.py --events 300 --pages 10

On Windows, to run it nightly:

    schtasks /create /tn "Ghost refresh" /tr ^
      "python C:\\path\\to\\scripts\\refresh.py" /sc daily /st 04:00
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import crawl, db  # noqa: E402
from ghost.cuescore import CueScore  # noqa: E402


def step(label: str) -> None:
    print(f"\n{'=' * 62}\n{label}\n{'=' * 62}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="crawl, rate and publish in one pass")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--events", type=int, default=200)
    ap.add_argument("--pages", type=int, default=8)
    ap.add_argument("--players", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "docs"))
    ap.add_argument("--anchor", help='pin the scale, e.g. "Van Boening=800"')
    ap.add_argument("--skip-crawl", action="store_true", help="rate and publish only")
    ap.add_argument("--commit", action="store_true", help="commit the regenerated site")
    args = ap.parse_args()

    started = time.time()
    conn = db.connect()

    if not args.skip_crawl:
        step("1/3  crawl")
        client = CueScore(verbose=False)
        if not db.stats(conn)["pending"]:
            crawl.seed(conn)
        for rnd in range(1, args.rounds + 1):
            counts = crawl.run(conn, client, events=args.events,
                               pages=args.pages, players=args.players)
            s = db.stats(conn)
            print(f"  round {rnd}/{args.rounds}: +{counts['matches_new']} matches "
                  f"| {s['matches']:,} total, {s['players']:,} players, "
                  f"{s['events']:,} events, {s['pending']:,} queued", flush=True)
            if not s["pending"]:
                print("  frontier exhausted")
                break
    conn.close()

    step("2/3  rate")
    rate_cmd = [sys.executable, "-m", "ghost", "rate", "--top", "20"]
    if args.anchor:
        rate_cmd += ["--anchor", args.anchor]
    if subprocess.run(rate_cmd, cwd=ROOT).returncode:
        return 1

    step("3/3  publish")
    if subprocess.run([sys.executable, "-m", "ghost", "publish",
                       "--out", args.out, "--fragment"], cwd=ROOT).returncode:
        return 1

    if args.commit:
        step("commit")
        subprocess.run(["git", "add", args.out], cwd=ROOT)
        stamp = time.strftime("%Y-%m-%d")
        subprocess.run(["git", "commit", "-q", "-m", f"Refresh ratings {stamp}"], cwd=ROOT)

    print(f"\ndone in {(time.time() - started) / 60:.1f}m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
