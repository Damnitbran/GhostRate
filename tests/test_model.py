"""Verification: can the solver recover ratings it has never seen?

We invent a field of players with known true ratings, simulate a season of
matches between them, throw away the truth, and check that the fit reconstructs
it. If this passes, the engine works.
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost.model import (  # noqa: E402
    Observation,
    decay_weight,
    fair_race,
    fit,
    game_win_prob,
    race_win_prob,
    rescale,
)


def simulate_race(rating_a: float, rating_b: float, race: int, rng: random.Random) -> tuple[int, int]:
    """Play a race to `race`, game by game, and return the score."""
    p = game_win_prob(rating_a, rating_b)
    a = b = 0
    while a < race and b < race:
        if rng.random() < p:
            a += 1
        else:
            b += 1
    return a, b


def test_recovers_known_ratings() -> None:
    rng = random.Random(20260724)

    n_players = 60
    truth = {f"P{i:02d}": rng.gauss(600.0, 90.0) for i in range(n_players)}
    names = list(truth)

    # A season: everyone plays a lot of races to 9 against random opponents.
    observations: list[Observation] = []
    for _ in range(6000):
        a, b = rng.sample(names, 2)
        games_a, games_b = simulate_race(truth[a], truth[b], 9, rng)
        observations.append(Observation(a, b, games_a, games_b))

    result = fit(observations)
    assert result.converged, "solver failed to converge"

    # Bradley-Terry fixes ratings only up to a common offset, so line the fit up
    # with the truth before comparing.
    rescale(result, names[0], truth[names[0]])

    errors = [result.players[n].rating - truth[n] for n in names]
    rmse = math.sqrt(sum(e * e for e in errors) / len(errors))
    worst = max(abs(e) for e in errors)

    print(f"  players={n_players} matches={len(observations)} iters={result.iterations}")
    print(f"  RMSE={rmse:.1f} pts   worst={worst:.1f} pts")

    assert rmse < 20.0, f"RMSE too high: {rmse:.1f}"
    assert worst < 60.0, f"worst error too high: {worst:.1f}"


def test_hundred_points_is_two_to_one() -> None:
    """The defining property of the scale."""
    assert math.isclose(game_win_prob(600, 500), 2 / 3, abs_tol=1e-12)
    assert math.isclose(game_win_prob(700, 500), 4 / 5, abs_tol=1e-12)
    assert math.isclose(game_win_prob(500, 500), 0.5, abs_tol=1e-12)
    print("  100 pts -> 2:1, 200 pts -> 4:1 confirmed")


def test_time_decay_matches_fargo() -> None:
    """FargoRate: 3-year-old games count half, 6-year-old games a quarter."""
    assert math.isclose(decay_weight(0), 1.0)
    assert math.isclose(decay_weight(3 * 365.25), 0.5, abs_tol=1e-9)
    assert math.isclose(decay_weight(6 * 365.25), 0.25, abs_tol=1e-9)
    print("  3yr -> 0.50, 6yr -> 0.25 confirmed")


def test_race_probabilities_are_a_distribution() -> None:
    """P(A wins race) + P(B wins race) must be exactly 1."""
    for p in (0.5, 0.62, 0.8):
        for ra, rb in ((9, 9), (9, 5), (11, 7)):
            pa = race_win_prob(p, ra, rb)
            pb = race_win_prob(1 - p, rb, ra)
            assert math.isclose(pa + pb, 1.0, abs_tol=1e-12), (p, ra, rb, pa + pb)
    # A dead-even race to 9 is a coin flip.
    assert math.isclose(race_win_prob(0.5, 9, 9), 0.5, abs_tol=1e-12)
    print("  race distributions sum to 1")


def test_fair_race_is_actually_fair() -> None:
    """Regression: the handicap must land near 50/50, not at the first crossing.

    Shortening the underdog's race helps the underdog, so the favourite's win
    probability rises with race_b. An earlier version scanned upward and stopped
    at the first race under 50%, which always returned 1 - the most lopsided
    handicap possible.
    """
    # Dead even players need the same race.
    assert fair_race(700, 700, 9) == 9

    for gap in (50, 100, 172, 250):
        hi, lo = 700, 700 - gap
        need = fair_race(hi, lo, 9)
        p = game_win_prob(hi, lo)
        prob = race_win_prob(p, 9, need)
        assert 1 <= need <= 9, f"gap {gap}: nonsense race {need}"
        assert abs(prob - 0.5) < 0.12, f"gap {gap}: race 9-{need} gives favourite {prob:.1%}"
        print(f"  {gap:>3} pt gap -> race 9 to {need}  (favourite {prob:.1%})")

    # The specific case that exposed the bug: a 172 point gap is not a 9-1 race.
    assert fair_race(691, 519, 9) > 1


def test_calibration_moves_nobody() -> None:
    """Compressing the spread must not reorder the board.

    Calibration exists so a 100 point gap means 2:1 out of sample rather than
    only nominally. It is a monotone transform about the mean, so every rating
    moves and every ranking stays put - if it ever reorders anyone, the fix has
    become a distortion.
    """
    from ghost.model import CALIBRATION, calibrate

    rng = random.Random(7)
    obs = []
    names = [f"P{i}" for i in range(25)]
    truth = {n: rng.gauss(600, 120) for n in names}
    for _ in range(1500):
        a, b = rng.sample(names, 2)
        ga, gb = simulate_race(truth[a], truth[b], 9, rng)
        obs.append(Observation(a, b, ga, gb))

    result = fit(obs)
    before = [p.name for p in result.table()]
    spread_before = max(p.rating for p in result.players.values()) - \
        min(p.rating for p in result.players.values())

    calibrate(result)
    after = [p.name for p in result.table()]
    spread_after = max(p.rating for p in result.players.values()) - \
        min(p.rating for p in result.players.values())

    assert before == after, "calibration reordered the board"
    assert math.isclose(spread_before / spread_after, CALIBRATION, rel_tol=1e-9), \
        f"spread shrank by {spread_before / spread_after:.3f}, expected {CALIBRATION}"
    print(f"  order preserved, spread {spread_before:.0f} -> {spread_after:.0f} pts "
          f"(/{CALIBRATION})")


def test_rating_one_player_agrees_with_the_full_fit() -> None:
    """The single-player solve must land where the real solver puts someone.

    A visitor entering their own results gets a number from a one-dimensional
    fit against fixed opponents, not from re-solving the whole archive. If those
    two disagreed, the site would be quoting people a rating the engine does not
    actually stand behind.
    """
    from ghost.model import rate_one

    rng = random.Random(31)
    names = [f"P{i}" for i in range(30)]
    truth = {n: rng.gauss(600, 100) for n in names}

    obs = []
    for _ in range(3000):
        a, b = rng.sample(names, 2)
        ga, gb = simulate_race(truth[a], truth[b], 9, rng)
        obs.append(Observation(a, b, ga, gb))

    # A newcomer plays a handful of the field.
    newcomer_true = 575.0
    entered = []
    for opp in rng.sample(names, 6):
        ga, gb = simulate_race(newcomer_true, truth[opp], 9, rng)
        obs.append(Observation("newcomer", opp, ga, gb))
        entered.append((opp, ga, gb))

    full = fit(obs)
    full_rating = full.players["newcomer"].rating

    solo = rate_one([(full.players[opp].rating, ga, gb) for opp, ga, gb in entered])

    gap = abs(solo - full_rating)
    print(f"  full fit {full_rating:.0f}, single-player solve {solo:.0f}, gap {gap:.1f} pts")
    assert gap < 12.0, f"single-player solve disagrees with the full fit by {gap:.1f}"


def test_rating_one_player_handles_the_extremes() -> None:
    """Someone who wins everything, or nothing, still gets a usable number."""
    from ghost.model import rate_one

    swept = rate_one([(600.0, 9, 0), (610.0, 9, 0), (590.0, 9, 0)])
    whitewashed = rate_one([(600.0, 0, 9), (610.0, 0, 9), (590.0, 0, 9)])
    even = rate_one([(600.0, 5, 5), (600.0, 5, 5)])

    assert math.isfinite(swept) and math.isfinite(whitewashed)
    assert swept > 600 > whitewashed, "sweeping should rate above, losing below"
    assert abs(even - 600) < 40, f"an even record should land near the opponent, got {even:.0f}"
    assert 100 <= whitewashed and swept <= 1000, "must stay inside the search bounds"
    print(f"  swept {swept:.0f}, whitewashed {whitewashed:.0f}, even {even:.0f}")


def test_undefeated_player_stays_finite() -> None:
    """Without a prior, an unbeaten player's rating diverges. It must not."""
    obs = [Observation("newcomer", "veteran", 9, 0)] * 3
    obs += [Observation("veteran", "other", 7, 9) for _ in range(40)]
    result = fit(obs)
    r = result.players["newcomer"]
    assert math.isfinite(r.rating)
    assert not r.established, "27 games should not count as established"
    print(f"  undefeated newcomer -> {r.rating:.0f} (robustness {r.robustness:.0f}), finite")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        print(f"\n{t.__name__}")
        try:
            t()
            print("  PASS")
        except AssertionError as exc:
            failed += 1
            print(f"  FAIL: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
