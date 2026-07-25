"""Pages that answer questions people actually type into a search box.

The rest of the site answers "how is this player rated". Nobody searches that.
They search "what is a good pool rating" and "what race should I give" - and
those questions have no good answer online, because answering them properly
needs a rating distribution and a probability model, which most pool sites do
not have and we do.

Written from the archive rather than from opinion. Every number here is computed
at build time, so the pages cannot drift away from what the site actually says.
"""

from __future__ import annotations

import statistics

from .model import SCALE, fair_race, game_win_prob, race_win_prob
from .theme import breadcrumbs, esc, shell

PERCENTILES = (5, 10, 25, 50, 75, 90, 95, 99)
GAPS = (10, 25, 50, 75, 100, 150, 200, 250, 300)
RACES = (5, 7, 9, 11)


def distribution(players: list[dict]) -> dict:
    ratings = sorted(p["rating"] for p in players)
    n = len(ratings)
    return {
        "n": n,
        "at": {pct: round(ratings[min(int(n * pct / 100), n - 1)]) for pct in PERCENTILES},
        "low": round(ratings[0]),
        "high": round(ratings[-1]),
        "mean": round(statistics.mean(ratings)),
        "ratings": ratings,
    }


def percentile_of(dist: dict, rating: float) -> float:
    below = sum(1 for r in dist["ratings"] if r < rating)
    return below / dist["n"] * 100


def good_rating_page(players: list[dict], notable: list[dict],
                     css_href: str = "/style.css", image: str = "") -> str:
    """What counts as a good rating - answered with the actual spread."""
    d = distribution(players)

    rows = "".join(
        f'<div class="scale-row"><span>{pct}th percentile</span>'
        f'<span class="bar"><i style="width:{(d["at"][pct] - 300) / 4.2:.1f}%"></i></span>'
        f'<span>{d["at"][pct]}</span></div>'
        for pct in PERCENTILES
    )

    refs = "".join(
        f'<div class="game"><span class="dt">{round(p["rating"])}</span>'
        f'<span class="sc">{percentile_of(d, p["rating"]):.1f}%</span>'
        f'<span class="ev">{esc(p["name"])}</span></div>'
        for p in notable[:6]
    )

    median = d["at"][50]
    strong = d["at"][90]

    body = f"""
<div class="profile">
  <h1>What is a good pool rating?</h1>
  <p class="where">Answered with the actual spread across {d["n"]:,} rated players</p>
</div>

<section>
  <div class="prose">
    <p>
      A pool rating only means something next to other ratings, so the useful
      answer is not a number but a position. Across the {d["n"]:,} players rated
      here, the middle of the field sits at <b>{median}</b>. Break
      <b>{strong}</b> and you are in the top tenth. The best in the world are
      around <b>{d["high"]}</b>.
    </p>
    <p>
      Everyone on this list already competes in tournaments, which matters: the
      median is the middle of people who enter events, not the middle of everyone
      who has ever picked up a cue. Against a general pub population the whole
      table shifts down.
    </p>
  </div>
</section>

<section>
  <div class="head"><h2>The spread</h2>
    <p>Where each rating sits among rated players.</p></div>
  <div class="scale">{rows}</div>
  <p class="caveat">
    Lowest rated {d["low"]}, highest {d["high"]}, average {d["mean"]}.
  </p>
</section>

<section>
  <div class="head"><h2>Some players you might know</h2>
    <p>Rating, and the share of rated players they are above.</p></div>
  <div class="games">{refs}</div>
</section>

<section>
  <div class="head"><h2>What the number actually promises</h2></div>
  <div class="prose">
    <p>
      A gap of <b>100 points means 2:1 odds in a single game</b>. So a
      {median + 100} against a {median} wins about two racks in three - which is
      a smaller edge than most people expect, and it is why short races are so
      unpredictable. Over a race to nine that same gap wins the set about
      {race_win_prob(game_win_prob(100, 0), 9, 9) * 100:.0f}% of the time.
    </p>
    <p>
      The honest summary: a hundred points is a large gap in skill and a modest
      one in any single rack. Work out any matchup on the
      <a href="/calculator/">handicap calculator</a>, or
      <a href="/my-rating/">find your own rating</a> from matches you have
      played.
    </p>
  </div>
</section>
"""
    return shell(
        title="What is a good pool rating? The actual numbers | Ghost",
        description=(f"The middle of {d['n']:,} rated tournament players sits at "
                     f"{median}. Break {strong} and you are in the top tenth. The full "
                     f"spread, what each level means, and how to find your own."),
        body=body,
        path="/what-is-a-good-pool-rating/",
        css_href=css_href,
        image=image,
        breadcrumb=breadcrumbs([("Board", "/"), ("What is a good rating", "")]),
    )


def handicap_chart_page(css_href: str = "/style.css", image: str = "") -> str:
    """A race chart. The thing people actually want before spotting weight."""
    head = "".join(f'<th class="num">to {r}</th>' for r in RACES)
    rows = ""
    for gap in GAPS:
        p = game_win_prob(gap, 0)
        cells = "".join(
            f'<td class="num">{r}&ndash;{fair_race(gap, 0, r)}</td>' for r in RACES)
        rows += (f'<tr><td class="rank">{gap}</td>'
                 f'<td class="num">{p * 100:.0f}%</td>{cells}</tr>')

    body = f"""
<div class="profile">
  <h1>Pool handicap chart</h1>
  <p class="where">What race to give, for any gap in rating</p>
</div>

<section>
  <div class="prose">
    <p>
      Find the gap between the two ratings down the left, then read across to the
      race length you want to play. The pair of numbers is the fair race: the
      stronger player's target first.
    </p>
  </div>
  <div class="scroller"><table>
    <thead><tr><th>Gap</th><th class="num">Per game</th>{head}</tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <p class="caveat">
    "Per game" is the stronger player's chance of winning any single rack. The
    races beside it are the lengths that make the whole set closest to even.
  </p>
</section>

<section>
  <div class="head"><h2>Why the handicap is smaller than it looks</h2></div>
  <div class="prose">
    <p>
      A 100 point gap is only {game_win_prob(100, 0) * 100:.0f}% per rack, but
      over a race to nine it becomes about
      {race_win_prob(game_win_prob(100, 0), 9, 9) * 100:.0f}% of sets. Longer
      races punish the weaker player, because luck has less room to intervene.
      That is why the same gap needs a bigger spot in a long race than a short
      one.
    </p>
    <p>
      It also means short races are close to a coin flip between players who are
      genuinely far apart, which is worth remembering before reading much into a
      race to three.
    </p>
    <p>
      For two specific players, the <a href="/calculator/">calculator</a> uses
      their real ratings instead of a round-numbered gap.
    </p>
  </div>
</section>
"""
    return shell(
        title="Pool handicap chart - fair races for any rating gap | Ghost",
        description=("A handicap chart for pool. Look up the rating gap and read off "
                     "the fair race for races to 5, 7, 9 or 11, with the per-rack odds "
                     "behind each one."),
        body=body,
        path="/handicap-chart/",
        css_href=css_href,
        image=image,
        breadcrumb=breadcrumbs([("Board", "/"), ("Handicap chart", "")]),
    )


def comparison_page(stats: dict, players: list[dict],
                    css_href: str = "/style.css", image: str = "") -> str:
    """How Ghost and FargoRate differ.

    Written straight. FargoRate's data advantage is enormous and saying so costs
    nothing, because the audience for this page already knows it - and a
    comparison that only flatters its author is worth less than no comparison at
    all. The credible claim is openness, and openness is not a claim you can
    make while shading the facts on the same page.
    """
    d = distribution(players)

    body = f"""
<div class="profile">
  <h1>Ghost and FargoRate</h1>
  <p class="where">How two pool rating systems differ, without the sales pitch</p>
</div>

<section>
  <div class="prose">
    <p>
      FargoRate is the established rating system in pool and the one most players
      mean when they say "what's your rating". Ghost is an independent
      implementation of the same statistics, built from public tournament
      results, with the whole method published.
    </p>
    <p>
      The two agree on far more than they disagree on, starting with the scale
      itself.
    </p>
  </div>
</section>

<section>
  <div class="head"><h2>Where they agree</h2></div>
  <div class="prose">
    <p>
      Both fit a <b>Bradley-Terry model</b> to game-level results, so a match
      score of 9&ndash;5 counts as nine games won and five lost rather than one
      win. Both scale ratings so that <b>100 points means 2:1 odds in a single
      game</b>. Both weight recent play more heavily on a three-year half-life,
      and both treat a rating as provisional until it has roughly 200 games
      behind it.
    </p>
    <p>
      That shared convention is deliberate on our side. A number that means
      something different from the one players already know would be worse than
      useless.
    </p>
  </div>
</section>

<section>
  <div class="head"><h2>Where FargoRate is stronger</h2>
    <p>Which is most of the places that matter to most players.</p></div>
  <div class="prose">
    <p>
      <b>Vastly more data.</b> FargoRate is fed continuously by league operators
      and sanctioned events, and holds millions of games. Ghost has
      {stats["matches"]:,} matches and {stats["games"]:,} games. That is not a
      small gap, and it is the gap that matters most: a rating system is mostly
      its data.
    </p>
    <p>
      <b>Coverage of ordinary players.</b> If you play APA, BCA or a US league,
      FargoRate probably has you and Ghost almost certainly does not. Our archive
      leans heavily on European tournaments because that is what is published
      openly.
    </p>
    <p>
      <b>It is the standard.</b> Tournaments use Fargo ratings for seeding and
      handicapping. Nobody runs an event off a Ghost rating, and saying otherwise
      would be silly.
    </p>
  </div>
</section>

<section>
  <div class="head"><h2>Where Ghost is different</h2></div>
  <div class="prose">
    <p>
      <b>The method is public.</b> Every line of the solver, the decay, the
      calibration and the crawler is on GitHub, and
      <a href="/how-it-works/">how it works</a> explains the whole thing
      including its failures. You can check the arithmetic rather than trust it.
    </p>
    <p>
      <b>It publishes its own uncertainty.</b> Every rating carries how many
      games are behind it, how many countries the opponent list spans, and what
      share of play came from serious long races. Where a rating rests on thin
      evidence the page says so, rather than showing a confident number.
    </p>
    <p>
      <b>Accuracy is measured out loud.</b> Fitted on matches up to a cutoff and
      tested on ones played afterwards, Ghost picks the winner about 69% of the
      time and its stated probabilities land close to the truth. The test is in
      the repository and you can run it.
    </p>
    <p>
      <b>Head-to-head records.</b> Every pairing that has met more than once has
      a page with the full record and a fair race. As far as we know nobody else
      publishes that for pool.
    </p>
    <p>
      <b>Free, with no account.</b> Including
      <a href="/my-rating/">working out your own rating</a> from matches you have
      played.
    </p>
  </div>
</section>

<section>
  <div class="head"><h2>So which number should you use?</h2></div>
  <div class="prose">
    <p>
      If you play in a league that uses FargoRate, use your Fargo rating. It is
      built on more of your own results than we will ever see, and it is what
      your tournament director will ask for.
    </p>
    <p>
      Ghost is worth a look if you want to see how a rating is actually
      calculated, if you want head-to-head records between professionals, or if
      you want to work out a fair race without paying for anything. The
      distribution here runs from about {d["low"]} to {d["high"]}, with the
      middle of the field at {d["at"][50]} - so
      <a href="/what-is-a-good-pool-rating/">a rating means roughly the same
      thing on both scales</a>.
    </p>
    <p>
      Ghost is not affiliated with FargoRate, takes no data from them, and is not
      endorsed by them. FargoRate is their trademark.
    </p>
  </div>
</section>
"""
    return shell(
        title="Ghost vs FargoRate - how the two pool rating systems compare | Ghost",
        description=("An honest comparison of Ghost and FargoRate. Both use the same "
                     "Bradley-Terry maths and the same 100-points-is-2:1 scale. "
                     "FargoRate has far more data; Ghost publishes its method, its "
                     "uncertainty and its accuracy."),
        body=body,
        path="/vs-fargorate/",
        css_href=css_href,
        image=image,
        breadcrumb=breadcrumbs([("Board", "/"), ("Compared to FargoRate", "")]),
    )
