"""Bradley-Terry rating engine on a Fargo-compatible scale.

Each player has a latent strength r > 0. The probability that A wins any single
game against B is r_A / (r_A + r_B).

Ratings are the log of that strength, scaled so a 100-point gap means 2:1 game
odds:

    r = 2 ** (rating / 100)

A 100-point favorite wins 2 games out of 3; a 200-point favorite wins 4 out of 5.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Rating points per doubling of game odds. FargoRate uses 100.
SCALE = 100.0

# Games older than this contribute half as much. FargoRate uses 3 years.
DEFAULT_HALF_LIFE_DAYS = 3 * 365.25

# Games needed before a rating is considered established.
ESTABLISHED_ROBUSTNESS = 200.0


def strength(rating: float) -> float:
    """Rating points -> Bradley-Terry strength."""
    return 2.0 ** (rating / SCALE)


def rating_of(r: float) -> float:
    """Bradley-Terry strength -> rating points."""
    return SCALE * math.log2(r)


def decay_weight(age_days: float, half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """Exponential time decay. Age 0 -> 1.0, one half-life -> 0.5."""
    if age_days <= 0.0:
        return 1.0
    return 0.5 ** (age_days / half_life_days)


@dataclass(frozen=True)
class Observation:
    """One head-to-head result: a set of games between two players."""

    player_a: str
    player_b: str
    games_a: int
    games_b: int
    age_days: float = 0.0

    @property
    def total_games(self) -> int:
        return self.games_a + self.games_b


@dataclass
class PlayerRating:
    name: str
    rating: float
    robustness: float
    games_won: float = 0.0
    games_lost: float = 0.0

    @property
    def established(self) -> bool:
        return self.robustness >= ESTABLISHED_ROBUSTNESS


@dataclass
class FitResult:
    players: dict[str, PlayerRating] = field(default_factory=dict)
    iterations: int = 0
    converged: bool = False
    log_likelihood: float = 0.0

    def table(self, *, min_robustness: float = 0.0) -> list[PlayerRating]:
        rows = [p for p in self.players.values() if p.robustness >= min_robustness]
        return sorted(rows, key=lambda p: p.rating, reverse=True)


def fit(
    observations: list[Observation],
    *,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
    prior_games: float = 12.0,
    prior_rating: float = 500.0,
    starter_ratings: dict[str, float] | None = None,
    normalize_to: float | None = None,
    tol: float = 1e-7,
    max_iter: int = 5000,
) -> FitResult:
    """Fit ratings by maximum likelihood using the MM algorithm.

    Every player is given `prior_games` pseudo-games - half won, half lost -
    against a fixed virtual opponent at `prior_rating` (or at their own starter
    rating, if one is supplied). This does three jobs at once:

      * keeps undefeated or winless players from running off to +/- infinity,
      * pins the overall scale, which Bradley-Terry otherwise leaves undetermined,
      * makes the whole player graph connected, so the fit is always well posed.

    Once a player has hundreds of real games the prior is numerically irrelevant,
    which is the same behaviour as FargoRate discarding a starter rating once
    robustness passes 200.

    `normalize_to` re-centres the mean rating after every sweep (default:
    `prior_rating`). Bradley-Terry leaves the overall offset undetermined, so the
    solver would otherwise spend thousands of iterations crawling along that flat
    direction while the ratings that matter - the gaps between players - are
    already settled. Re-centring jumps straight to where the prior drags the
    population anyway, cutting the iteration count by ~100x. Use `rescale()`
    afterwards to put the numbers on whatever scale you want to publish.
    """
    if prior_games <= 0.0:
        raise ValueError("prior_games must be > 0 to keep the fit well posed")

    starter_ratings = starter_ratings or {}

    # Weighted wins per player, and weighted games played between each pair.
    wins: dict[str, float] = {}
    losses: dict[str, float] = {}
    pair_games: dict[tuple[str, str], float] = {}

    for obs in observations:
        if obs.player_a == obs.player_b:
            raise ValueError(f"self-match for {obs.player_a!r}")
        if obs.total_games <= 0:
            continue

        w = decay_weight(obs.age_days, half_life_days)
        if w <= 0.0:
            continue

        for name in (obs.player_a, obs.player_b):
            wins.setdefault(name, 0.0)
            losses.setdefault(name, 0.0)

        wins[obs.player_a] += w * obs.games_a
        wins[obs.player_b] += w * obs.games_b
        losses[obs.player_a] += w * obs.games_b
        losses[obs.player_b] += w * obs.games_a

        key = _pair_key(obs.player_a, obs.player_b)
        pair_games[key] = pair_games.get(key, 0.0) + w * obs.total_games

    if not wins:
        return FitResult(converged=True)

    # Adjacency: for each player, the opponents they faced and the weighted
    # number of games against each.
    opponents: dict[str, list[tuple[str, float]]] = {name: [] for name in wins}
    for (a, b), n in pair_games.items():
        opponents[a].append((b, n))
        opponents[b].append((a, n))

    anchor = {name: strength(starter_ratings.get(name, prior_rating)) for name in wins}
    prior_wins = prior_games / 2.0
    centre = prior_rating if normalize_to is None else normalize_to

    r = dict(anchor)  # start each player at their prior
    converged = False
    iterations = 0

    for iterations in range(1, max_iter + 1):
        new_r: dict[str, float] = {}
        for name, r_i in r.items():
            denom = prior_games / (r_i + anchor[name])
            for opp, n in opponents[name]:
                denom += n / (r_i + r[opp])
            new_r[name] = (wins[name] + prior_wins) / denom

        # Re-centre: collapse the flat global-offset direction.
        mean_rating = sum(rating_of(v) for v in new_r.values()) / len(new_r)
        gauge = strength(centre - mean_rating)
        for name in new_r:
            new_r[name] *= gauge

        shift = max(abs(rating_of(new_r[n]) - rating_of(r[n])) for n in r)
        r = new_r
        if shift < tol:
            converged = True
            break

    result = FitResult(iterations=iterations, converged=converged)
    for name, r_i in r.items():
        result.players[name] = PlayerRating(
            name=name,
            rating=rating_of(r_i),
            robustness=wins[name] + losses[name],
            games_won=wins[name],
            games_lost=losses[name],
        )
    result.log_likelihood = log_likelihood(observations, result, half_life_days=half_life_days)
    return result


def log_likelihood(
    observations: list[Observation],
    fitted: FitResult,
    *,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
) -> float:
    """Weighted log-likelihood of the observed games under the fitted ratings."""
    total = 0.0
    for obs in observations:
        a = fitted.players.get(obs.player_a)
        b = fitted.players.get(obs.player_b)
        if a is None or b is None:
            continue
        w = decay_weight(obs.age_days, half_life_days)
        p = game_win_prob(a.rating, b.rating)
        if obs.games_a:
            total += w * obs.games_a * math.log(p)
        if obs.games_b:
            total += w * obs.games_b * math.log1p(-p)
    return total


# Raw maximum-likelihood gaps come out wider than reality delivers, so a 100
# point gap on the unadjusted fit wins closer to 60% of games than the 66.7% the
# scale promises. Ranking and prediction pull in opposite directions here: light
# regularisation ranks best but over-states gaps, while heavy regularisation
# calibrates beautifully and wrecks the ranking, because shrinkage scales with
# games played and the board reorders toward whoever competed most rather than
# whoever played best.
#
# Rather than carry a correction factor at prediction time and publish a scale
# that does not mean what it says, we compress the fitted spread by this factor
# so 100 points genuinely is 2:1. Ordering is untouched - it is a monotone
# transform - and every consumer can use game_win_prob directly.
#
# Fitted out of sample by scripts/backtest.py --fit-temperature: chosen on a
# validation window, then confirmed on matches it never saw.
#
# Re-measure it as the archive grows, because it moves - and the direction is
# the interesting part. At 8k training matches it wanted 1.40, and at 21k it
# wants 1.20, while out-of-sample skill climbed from +1.4% to +3.3%. The
# correction is shrinking toward 1.0 as the raw fit stops overfitting, which is
# what should happen. Eventually this constant should retire itself.
CALIBRATION = 1.20


def calibrate(fitted: FitResult, factor: float = CALIBRATION,
              centre: float | None = None) -> FitResult:
    """Compress the spread of a fit so the scale means what it claims.

    Every rating moves toward `centre` by `factor`. Nobody changes places.
    """
    if factor <= 0:
        raise ValueError("calibration factor must be positive")
    if not fitted.players:
        return fitted
    if centre is None:
        centre = sum(p.rating for p in fitted.players.values()) / len(fitted.players)
    for p in fitted.players.values():
        p.rating = centre + (p.rating - centre) / factor
    return fitted


def rate_one(results: list[tuple[float, int, int]], *,
             prior_games: float = 12.0, prior_rating: float = 500.0,
             lo: float = 100.0, hi: float = 1000.0, tol: float = 1e-4) -> float:
    """Rate a single new player against opponents whose ratings are already known.

    `results` is a list of (opponent_rating, games_won, games_lost).

    The full solver moves every player at once, which a newcomer's handful of
    games does not warrant - one extra person barely shifts an established
    field. Holding the opponents fixed reduces the problem to one unknown, and
    the log-likelihood in that unknown is strictly concave, so its derivative
    crosses zero exactly once and bisection finds it in a few dozen steps.

    Same prior as the full fit, so a newcomer who wins every game lands
    somewhere sensible instead of at infinity.
    """
    def slope(rating: float) -> float:
        # d/dR of the log-likelihood. Positive means the rating is too low.
        total = 0.0
        for opp, won, lost in results:
            p = game_win_prob(rating, opp)
            total += won * (1.0 - p) - lost * p
        p0 = game_win_prob(rating, prior_rating)
        total += (prior_games / 2.0) * (1.0 - p0) - (prior_games / 2.0) * p0
        return total

    if slope(lo) <= 0:
        return lo
    if slope(hi) >= 0:
        return hi
    while hi - lo > tol:
        mid = (lo + hi) / 2.0
        if slope(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def rescale(fitted: FitResult, reference: str, target_rating: float) -> FitResult:
    """Shift every rating so `reference` lands on `target_rating`.

    Bradley-Terry only determines ratings up to a common offset, so this changes
    nothing about the predictions - it just puts the numbers on a scale you
    recognise (e.g. anchor a known player to their published Fargo).
    """
    if reference not in fitted.players:
        raise KeyError(f"no rating for {reference!r}")
    offset = target_rating - fitted.players[reference].rating
    for p in fitted.players.values():
        p.rating += offset
    return fitted


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


# --- Predictions -----------------------------------------------------------


def game_win_prob(rating_a: float, rating_b: float, temperature: float = 1.0) -> float:
    """Probability that A wins any single game against B.

    This is the definition of the scale: a 100 point gap is exactly 2:1 odds.
    The temperature argument exists so scripts/backtest.py can search for the
    factor that makes that true out of sample - see CALIBRATION.
    """
    return 1.0 / (1.0 + 2.0 ** (-(rating_a - rating_b) / (SCALE * temperature)))


def race_win_prob(p: float, race_a: int, race_b: int) -> float:
    """Probability A reaches `race_a` games before B reaches `race_b`.

    A wins iff B has at most race_b - 1 games when A gets their race_a'th.
    """
    if race_a <= 0:
        return 1.0
    if race_b <= 0:
        return 0.0

    total = 0.0
    for k in range(race_b):  # games B wins along the way
        total += math.comb(race_a - 1 + k, k) * (p**race_a) * ((1.0 - p) ** k)
    return total


def fair_race(rating_a: float, rating_b: float, race_a: int) -> int:
    """Race length for the underdog that comes closest to an even match.

    A is the favourite, racing to `race_a`; the return value is how many games B
    needs. Shortening B's race helps B, so the favourite's win probability rises
    monotonically with `race_b` - we want the length that lands nearest 50/50,
    not the first one to cross it.
    """
    p = game_win_prob(rating_a, rating_b)
    best, best_gap = race_a, float("inf")
    for race_b in range(1, race_a + 1):
        gap = abs(race_win_prob(p, race_a, race_b) - 0.5)
        if gap < best_gap:
            best, best_gap = race_b, gap
    return best
