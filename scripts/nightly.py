"""The whole thing, unattended: crawl, re-rate, rebuild, deploy.

Meant for cron or Task Scheduler. A ratings site that stops updating is worse
than no ratings site - the numbers look authoritative and are quietly months out
of date - so this exists to make sure that never depends on someone remembering.

Every stage is idempotent. Events are fetched once and cached forever, the fit
is deterministic, the site is regenerated from scratch, and a deploy of
unchanged files is a no-op. Running it twice in a row changes nothing.

It deliberately does not stop on a failed crawl. If CueScore is down, the right
outcome is still to rebuild and deploy from the archive we already have, not to
skip the update entirely.

    python scripts/nightly.py --config nightly.json
    python scripts/nightly.py --dry-run          # everything except deploying

Config file (keep it out of git - it names your project, not a secret):

    {
      "base_url": "https://ghostratepool.web.app",
      "analytics": "G-XXXXXXXXXX",
      "verification": "...",
      "firebase_project": "ghostratepool",
      "rounds": 6,
      "events": 250,
      "pages": 8
    }
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import crawl, db, liquipedia  # noqa: E402
from ghost.cuescore import CueScore  # noqa: E402


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def find_firebase() -> str | None:
    """The CLI is often installed by npm, which is not always on cron's PATH."""
    found = shutil.which("firebase")
    if found:
        return found
    for candidate in (
        Path.home() / "AppData/Roaming/npm/firebase.cmd",
        Path("/usr/local/bin/firebase"),
        Path.home() / ".npm-global/bin/firebase",
        Path("/usr/bin/firebase"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "nightly.json"))
    ap.add_argument("--dry-run", action="store_true",
                    help="do everything except the deploy")
    ap.add_argument("--skip-crawl", action="store_true")
    args = ap.parse_args()

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        sys.exit(f"no config at {cfg_path}. See the docstring in this file.")
    # utf-8-sig, because a config edited in Notepad or written by PowerShell
    # arrives with a byte order mark and plain utf-8 refuses it outright.
    cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))

    for required in ("base_url", "firebase_project"):
        if not cfg.get(required):
            sys.exit(f"config is missing {required!r}")

    started = time.time()
    log(f"nightly run starting, archive at {db.DEFAULT_DB}")

    # --- 1. crawl -------------------------------------------------------
    if not args.skip_crawl:
        try:
            conn = db.connect()
            client = CueScore(verbose=False)
            if not db.stats(conn)["pending"]:
                crawl.seed(conn)
            gained = 0
            for rnd in range(1, int(cfg.get("rounds", 6)) + 1):
                counts = crawl.run(conn, client,
                                   events=int(cfg.get("events", 250)),
                                   pages=int(cfg.get("pages", 8)),
                                   players=bool(cfg.get("players", True)))
                gained += counts["matches_new"]
                s = db.stats(conn)
                log(f"  round {rnd}: +{counts['matches_new']} matches "
                    f"({s['matches']:,} total, {s['pending']:,} queued)")
                if not s["pending"]:
                    break
            conn.close()
            log(f"crawl added {gained:,} matches")
        except Exception:
            # A crawl failure must not stop the rest. Rebuilding from the
            # archive we already have is strictly better than not updating.
            log("crawl failed, continuing with the existing archive:")
            traceback.print_exc()

    # --- 1b. the elite events CueScore does not have ---------------------
    if not args.skip_crawl:
        try:
            conn = db.connect()
            counts = liquipedia.sync(conn, liquipedia.Client(verbose=False))
            conn.close()
            log(f"liquipedia added {counts['matches_new']:,} matches "
                f"across {counts['events']} events")
        except Exception:
            log("liquipedia sync failed, continuing with the existing archive:")
            traceback.print_exc()

    # --- 2. rate --------------------------------------------------------
    log("re-rating")
    rate = subprocess.run([sys.executable, "-m", "ghost", "rate", "--top", "10",
                           "--min-robustness", "100", "--min-reach", "5"],
                          cwd=ROOT, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
    if rate.returncode:
        log("rating failed, aborting rather than publishing a stale board")
        print(rate.stdout, rate.stderr)
        return 1
    print(rate.stdout)

    # --- 3. build -------------------------------------------------------
    log("building the site")
    build_cmd = [sys.executable, "-m", "ghost", "build", "--out", "site",
                 "--base-url", cfg["base_url"]]
    if cfg.get("analytics"):
        build_cmd += ["--analytics", cfg["analytics"]]
    if cfg.get("verification"):
        build_cmd += ["--google-verification", cfg["verification"]]
    built = subprocess.run(build_cmd, cwd=ROOT, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
    if built.returncode:
        log("build failed")
        print(built.stdout, built.stderr)
        return 1
    print(built.stdout)

    # --- 4. check before shipping ---------------------------------------
    log("verifying the build")
    checked = subprocess.run([sys.executable, str(ROOT / "tests" / "test_pages.py")],
                             cwd=ROOT, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
    if checked.returncode:
        log("the generated site failed its own checks - refusing to deploy")
        # stderr too: a test that crashes rather than fails (a timeout, say)
        # only explains itself there, and stdout alone read as a blank FAIL.
        print(checked.stdout[-2000:], checked.stderr[-2000:])
        return 1
    log("  checks passed")

    # --- 5. deploy ------------------------------------------------------
    if args.dry_run:
        log("dry run, not deploying")
        log(f"done in {(time.time() - started) / 60:.1f}m")
        return 0

    firebase = find_firebase()
    if not firebase:
        log("firebase CLI not found; site built but not deployed")
        return 1

    log("deploying")
    deploy = subprocess.run([firebase, "deploy", "--only", "hosting",
                             "--project", cfg["firebase_project"]],
                            cwd=ROOT, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
    if deploy.returncode:
        log("deploy failed")
        print(deploy.stdout[-2000:], deploy.stderr[-2000:])
        return 1

    log(f"deployed to {cfg['base_url']}")
    log(f"done in {(time.time() - started) / 60:.1f}m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
