"""Does Ghost actually predict anything?

Recognising famous names at the top of the board is suggestive, not evidence.
The honest test is out-of-sample: fit on matches up to a cutoff date, then
predict matches played after it, having never seen them.

Everything is scored per game rather than per match, because that is the unit
the model claims to predict. The baseline is a coin flip, which is exactly what
you know without a rating system.

    python scripts/backtest.py
    python scripts/backtest.py --cutoff 2026-01-01 --min-robustness 40
"""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import db  # noqa: E402
from ghost.model import CALIBRATION, Observation, fit, game_win_prob  # noqa: E402


def parse_when(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load(conn):
    rows = conn.execute(
        """SELECT player_a, player_b, score_a, score_b, played_at
             FROM matches
            WHERE played_at IS NOT NULL AND played_at <> ''
         ORDER BY played_at"""
    ).fetchall()
    out = []
    for r in rows:
        when = parse_when(r["played_at"])
        if when:
            out.append((when, r["player_a"], r["player_b"], r["score_a"], r["score_b"]))
    return out


def score(result, test, min_robustness: float, temperature: float = 1.0) -> dict | None:
    """Score a fitted model against held-out matches, per game."""
    ratings = {n: p.rating for n, p in result.players.items()}
    robust = {n: p.robustness for n, p in result.players.items()}

    n_games = n_matches = right = 0
    ll_model = ll_coin = brier = 0.0

    for _when, a, b, sa, sb in test:
        ka, kb = str(a), str(b)
        if ka not in ratings or kb not in ratings:
            continue
        if min(robust[ka], robust[kb]) < min_robustness:
            continue

        p = game_win_prob(ratings[ka], ratings[kb], temperature)
        p = min(max(p, 1e-6), 1 - 1e-6)
        ll_model += sa * math.log(p) + sb * math.log(1 - p)
        ll_coin += (sa + sb) * math.log(0.5)
        brier += sa * (1 - p) ** 2 + sb * p**2
        n_games += sa + sb
        n_matches += 1
        if (p > 0.5) == (sa > sb) or sa == sb:
            right += 1

    if not n_games:
        return None
    return {
        "games": n_games, "matches": n_matches,
        "avg_model": ll_model / n_games, "avg_coin": ll_coin / n_games,
        "skill": 1 - (ll_model / ll_coin), "brier": brier / n_games,
        "winner": right / n_matches,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutoff", help="ISO date; default splits off the last 20%% of matches")
    ap.add_argument("--min-robustness", type=float, default=25.0,
                    help="only score a test match if both players are this well known")
    ap.add_argument("--prior-games", type=float, default=4.0,
                    help="regularisation strength: pseudo-games per player")
    ap.add_argument("--sweep", action="store_true",
                    help="try a range of prior strengths and report which predicts best")
    ap.add_argument("--temperature", type=float, default=None,
                    help="divide rating gaps by this before quoting odds "
                         "(default: the fitted CALIBRATION constant)")
    ap.add_argument("--fit-temperature", action="store_true",
                    help="search for the temperature that predicts held-out games best")
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    args = ap.parse_args()

    conn = db.connect(args.db)
    matches = load(conn)
    if len(matches) < 200:
        sys.exit(f"only {len(matches)} dated matches - crawl more first")

    cutoff = parse_when(args.cutoff) or matches[int(len(matches) * 0.8)][0]
    train = [m for m in matches if m[0] < cutoff]
    test = [m for m in matches if m[0] >= cutoff]
    if not train or not test:
        sys.exit(f"cutoff {cutoff.date()} leaves {len(train)} train / {len(test)} test")

    print(f"\n  cutoff {cutoff.date()}   train {len(train):,} matches   test {len(test):,}")

    # Fit as if standing at the cutoff: decay is measured from that moment, so
    # the model gets no information it could not have had at the time.
    obs = [
        Observation(str(a), str(b), sa, sb, (cutoff - when).total_seconds() / 86400.0)
        for when, a, b, sa, sb in train
    ]

    if args.sweep:
        print(f"\n  {'prior':>7} {'log loss':>10} {'skill':>8} {'Brier':>8} {'winner':>8}")
        print("  " + "-" * 46)
        best = None
        for prior in (1, 2, 4, 8, 16, 32, 64, 128):
            r = fit(obs, prior_games=float(prior))
            m = score(r, test, args.min_robustness)
            if not m:
                continue
            print(f"  {prior:>7} {-m['avg_model']:>10.4f} {m['skill']:>+7.1%} "
                  f"{m['brier']:>8.4f} {m['winner']:>7.1%}")
            if best is None or m["skill"] > best[1]["skill"]:
                best = (prior, m)
        if best:
            print(f"\n  best prior-games = {best[0]} at {best[1]['skill']:+.1%} skill")
            print("  (more prior = ratings shrunk harder toward the field average)")
        conn.close()
        return 0

    result = fit(obs, prior_games=args.prior_games)
    ratings = {n: p.rating for n, p in result.players.items()}
    robust = {n: p.robustness for n, p in result.players.items()}
    print(f"  fitted {len(ratings):,} players in {result.iterations} iterations "
          f"(prior {args.prior_games:g})")

    temperature = args.temperature if args.temperature is not None else CALIBRATION

    if args.fit_temperature:
        # Choosing the temperature on the same games we then report it on would
        # be circular, so the held-out period is split in two: the earlier half
        # picks the constant, the later half is scored with it and never
        # consulted during the search.
        mid = len(test) // 2
        validate, test = test[:mid], test[mid:]
        print(f"\n  fitting on {len(validate):,} validation matches, "
              f"reporting on {len(test):,} untouched ones")
        print(f"\n  {'temp':>6} {'log loss':>10} {'skill':>8}")
        print("  " + "-" * 26)
        best = None
        t = 0.6
        while t <= 4.001:
            m = score(result, validate, args.min_robustness, t)
            if m:
                if best is None or m["skill"] > best[1]["skill"]:
                    best = (t, m)
                if abs(t * 10 - round(t * 10)) < 1e-9 and round(t * 10) % 2 == 0:
                    print(f"  {t:>6.1f} {-m['avg_model']:>10.4f} {m['skill']:>+7.2%}")
            t += 0.1
        if best:
            temperature = round(best[0], 2)
            print(f"\n  best on validation: temperature {temperature:.2f} "
                  f"({best[1]['skill']:+.2%} skill there)")
            print(f"  a {100 * temperature:.0f} point gap now means what 100 used to")
            print(f"  set CALIBRATION = {temperature:.2f} in ghost/model.py")

    # Score the held-out games.
    n_games = n_matches = 0
    ll_model = ll_coin = 0.0
    brier = 0.0
    right = 0
    skipped = 0
    buckets = {}

    for _when, a, b, sa, sb in test:
        ka, kb = str(a), str(b)
        if ka not in ratings or kb not in ratings:
            skipped += 1
            continue
        if min(robust[ka], robust[kb]) < args.min_robustness:
            skipped += 1
            continue

        p = game_win_prob(ratings[ka], ratings[kb], temperature)
        p = min(max(p, 1e-6), 1 - 1e-6)

        ll_model += sa * math.log(p) + sb * math.log(1 - p)
        ll_coin += (sa + sb) * math.log(0.5)
        brier += sa * (1 - p) ** 2 + sb * p**2
        n_games += sa + sb

        n_matches += 1
        if (p > 0.5) == (sa > sb) or sa == sb:
            right += 1

        key = min(int(max(p, 1 - p) * 10), 9)          # confidence decile
        won, tot = buckets.get(key, (0.0, 0.0))
        favoured, against = (sa, sb) if p >= 0.5 else (sb, sa)
        buckets[key] = (won + favoured, tot + favoured + against)

    if not n_games:
        sys.exit("no scoreable test matches - lower --min-robustness or crawl more")

    avg_model = ll_model / n_games
    avg_coin = ll_coin / n_games
    skill = 1 - (ll_model / ll_coin)

    print(f"\n  scored {n_matches:,} matches / {n_games:,} games at temperature "
          f"{temperature:.2f}\n  ({skipped:,} skipped as too unfamiliar)")
    print(f"\n  log loss per game    Ghost {-avg_model:.4f}   coin flip {-avg_coin:.4f}")
    print(f"  skill score          {skill:+.1%}   (0% = no better than a coin flip)")
    print(f"  Brier score          {brier / n_games:.4f}   (lower is better, .25 = coin flip)")
    print(f"  match winner picked  {right / n_matches:.1%}")

    print(f"\n  calibration - when Ghost says the favourite wins this often, do they?")
    print(f"  {'predicted':>11} {'actual':>9} {'games':>9}")
    print("  " + "-" * 32)
    for key in sorted(buckets):
        won, tot = buckets[key]
        if tot < 30:
            continue
        lo, hi = key * 10, key * 10 + 10
        print(f"  {lo:>4}-{hi:<3}%  {won / tot * 100:>8.1f}% {int(tot):>9,}")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
