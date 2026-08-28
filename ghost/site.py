"""Static site generation.

Ratings only change when new results land, so there is nothing to compute per
visitor. This renders the whole board to one self-contained HTML file with the
data inlined, which can be dropped on GitHub Pages for free and will outlive any
server we might have run.

    python -m ghost publish --out docs/
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .model import ESTABLISHED_ROBUSTNESS

# Enough to tag the countries that actually show up in pool results. Anything
# unmapped falls back to the first three letters, which is honest if inelegant.
COUNTRY_CODE = {
    "United States": "USA", "United Kingdom": "GBR", "England": "ENG",
    "Scotland": "SCO", "Wales": "WAL", "Ireland": "IRL", "Northern Ireland": "NIR",
    "Germany": "GER", "Austria": "AUT", "Poland": "POL", "Spain": "ESP",
    "Netherlands": "NED", "Belgium": "BEL", "France": "FRA", "Italy": "ITA",
    "Portugal": "POR", "Greece": "GRE", "Finland": "FIN", "Sweden": "SWE",
    "Norway": "NOR", "Denmark": "DEN", "Estonia": "EST", "Latvia": "LAT",
    "Lithuania": "LTU", "Russia": "RUS", "Ukraine": "UKR", "Belarus": "BLR",
    "Czech Republic": "CZE", "Slovakia": "SVK", "Hungary": "HUN",
    "Croatia": "CRO", "Serbia": "SRB", "Slovenia": "SLO", "Romania": "ROU",
    "Bulgaria": "BUL", "Switzerland": "SUI", "Turkey": "TUR", "Israel": "ISR",
    "Syria": "SYR", "Qatar": "QAT", "Kuwait": "KUW", "Saudi Arabia": "KSA",
    "United Arab Emirates": "UAE", "Egypt": "EGY", "Philippines": "PHI",
    "Taiwan": "TPE", "China": "CHN", "Hong Kong": "HKG", "Japan": "JPN",
    "Singapore": "SGP", "Malaysia": "MAS", "Indonesia": "INA", "Vietnam": "VIE",
    "Australia": "AUS", "New Zealand": "NZL", "Canada": "CAN", "Mexico": "MEX",
    "Brazil": "BRA", "Argentina": "ARG", "Colombia": "COL", "Chile": "CHI",
    "South Africa": "RSA", "India": "IND", "Iran": "IRI", "Albania": "ALB",
    "Bosnia and Herzegovina": "BIH", "North Macedonia": "MKD", "Cyprus": "CYP",
    "Luxembourg": "LUX", "Iceland": "ISL", "Malta": "MLT", "Moldova": "MDA",
    "Chinese Taipei": "TPE", "Korea": "KOR", "South Korea": "KOR",
    "Thailand": "THA", "Kazakhstan": "KAZ", "Puerto Rico": "PUR",
    # Competitors entered under the neutral-athlete designation.
    "Athlete Individual Neutral": "AIN", "Individual Neutral Athletes": "AIN",
}


def code_for(country: str | None) -> str:
    if not country:
        return ""
    return COUNTRY_CODE.get(country, country[:3].upper())


def reference_snapshot(conn: sqlite3.Connection, latest: str, min_days: int = 120) -> str | None:
    """The most recent stored snapshot that is meaningfully older than `latest`.

    Used to show which way a rating is moving. Returns None until
    scripts/backfill_history.py has reconstructed some past dates, in which case
    the site simply omits the trend rather than inventing one.
    """
    row = conn.execute(
        """SELECT computed_at FROM ratings
            WHERE julianday(?) - julianday(computed_at) >= ?
         GROUP BY computed_at
         ORDER BY computed_at DESC LIMIT 1""",
        (latest[:10], min_days),
    ).fetchone()
    return row["computed_at"] if row else None


def collect(conn: sqlite3.Connection, *, min_robustness: float = 0.0, limit: int = 500) -> dict:
    latest = conn.execute("SELECT MAX(computed_at) FROM ratings").fetchone()[0]
    if not latest:
        raise SystemExit("no ratings yet - run: python -m ghost rate")

    since = reference_snapshot(conn, latest)
    then = {}
    if since:
        then = {r["player_id"]: r["rating"] for r in conn.execute(
            "SELECT player_id, rating FROM ratings WHERE computed_at = ?", (since,))}

    reach = db.player_reach(conn)
    depth = db.player_depth(conn)
    intl = db.international_games(conn)

    rows = conn.execute(
        """SELECT r.player_id, r.rating, r.robustness, p.name, p.country,
                  p.born, p.died, p.birthplace, p.wikidata_id,
                  (SELECT COUNT(*) FROM matches m
                    WHERE m.player_a = r.player_id OR m.player_b = r.player_id) AS matches,
                  (SELECT COUNT(DISTINCT m.event_id) FROM matches m
                    WHERE m.player_a = r.player_id OR m.player_b = r.player_id) AS events
             FROM ratings r
             JOIN players p ON p.player_id = r.player_id
            WHERE r.computed_at = ? AND r.robustness >= ?
         ORDER BY r.rating DESC
            LIMIT ?""",
        (latest, min_robustness, limit),
    ).fetchall()

    players = [
        {
            "id": r["player_id"],
            "name": r["name"],
            "cc": code_for(r["country"]),
            "country": r["country"] or "",
            "rating": round(r["rating"], 1),
            "games": round(r["robustness"], 1),
            "matches": r["matches"],
            "events": r["events"],
            "reach": reach.get(r["player_id"], (0, 0.0))[0],
            "local": round(reach.get(r["player_id"], (0, 0.0))[1], 3),
            "deep": depth.get(r["player_id"], (0, 0.0))[0],
            "deep_share": round(depth.get(r["player_id"], (0, 0.0))[1], 3),
            "intl": intl.get(r["player_id"], 0),
            "est": r["robustness"] >= ESTABLISHED_ROBUSTNESS,
            **({"born": r["born"]} if r["born"] else {}),
            **({"died": r["died"]} if r["died"] else {}),
            **({"birthplace": r["birthplace"]} if r["birthplace"] else {}),
            **({"wd": r["wikidata_id"]} if r["wikidata_id"] else {}),
            **({"trend": round(r["rating"] - then[r["player_id"]], 1)}
               if r["player_id"] in then else {}),
        }
        for r in rows
    ]

    # Recent form for everyone on the board. Capped hard: this is the only part
    # of the payload that grows with both players and history, and the page has
    # to stay a single file small enough to open instantly.
    ids = [p["id"] for p in players]
    players_by_id = {p["id"]: p for p in players}
    if ids:
        placeholders = ",".join("?" * len(ids))
        recent = conn.execute(
            f"""SELECT * FROM (
                  SELECT m.player_a AS pid, m.player_b AS opp, m.score_a AS gf,
                         m.score_b AS ga, m.played_at, e.name AS event,
                         ROW_NUMBER() OVER (PARTITION BY m.player_a
                                            ORDER BY m.played_at DESC) AS rn
                    FROM matches m JOIN events e ON e.event_id = m.event_id
                   WHERE COALESCE(e.handicap, 0) = 0 AND m.player_a IN ({placeholders})
                  UNION ALL
                  SELECT m.player_b, m.player_a, m.score_b, m.score_a,
                         m.played_at, e.name,
                         ROW_NUMBER() OVER (PARTITION BY m.player_b
                                            ORDER BY m.played_at DESC)
                    FROM matches m JOIN events e ON e.event_id = m.event_id
                   WHERE COALESCE(e.handicap, 0) = 0 AND m.player_b IN ({placeholders})
                ) WHERE rn <= 40""",
            ids + ids,
        ).fetchall()

        names = {r["player_id"]: r["name"] for r in conn.execute("SELECT player_id, name FROM players")}
        buckets: dict[int, list] = {}
        for r in recent:
            buckets.setdefault(r["pid"], []).append(r)
        for pid, rows_ in buckets.items():
            rows_.sort(key=lambda r: r["played_at"] or "", reverse=True)
            players_by_id[pid]["last"] = [
                {
                    "o": names.get(r["opp"], "?"),
                    # Opponent id travels with the row so player pages can link
                    # to each other. Internal links are most of what a search
                    # engine has to go on when deciding a page is worth crawling.
                    "oid": r["opp"],
                    "s": [r["gf"], r["ga"]],
                    "d": (r["played_at"] or "")[:10],
                    "e": r["event"][:48],
                }
                for r in rows_[:8]
            ]
            wins = sum(1 for r in rows_ if r["gf"] > r["ga"])
            players_by_id[pid]["form"] = [wins, len(rows_) - wins]

    for pid, facts in db.player_career(conn, ids).items():
        if pid in players_by_id:
            players_by_id[pid]["career"] = facts

    s = db.stats(conn)
    top_event = conn.execute(
        "SELECT name, starttime FROM events WHERE match_count > 0 ORDER BY match_count DESC LIMIT 1"
    ).fetchone()

    return {
        "players": players,
        "generated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "computed_at": latest,
        "trend_since": since,
        "stats": {
            "players": s["players"], "matches": s["matches"],
            "games": s["games"], "events": s["events"],
            "span": [s["earliest"][:10], s["latest"][:10]],
        },
        "biggest_event": dict(top_event) if top_event else None,
    }


def publish(conn: sqlite3.Connection, out: Path, *, fragment: bool = False, **kw) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    data = collect(conn, **kw)

    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    # Deliberately not string.Template or str.format: the page is full of
    # JavaScript, and both `$` and `{}` are load-bearing in JS syntax.
    fields = {
        "DATA": json.dumps(data, ensure_ascii=False, separators=(",", ":")),
        "PLAYERS": f"{data['stats']['players']:,}",
        "MATCHES": f"{data['stats']['matches']:,}",
        "GAMES": f"{data['stats']['games']:,}",
        "EVENTS": f"{data['stats']['events']:,}",
        "SPAN_FROM": data["stats"]["span"][0],
        "SPAN_TO": data["stats"]["span"][1],
        "GENERATED": data["generated"].replace("T", " ").replace("+00:00", " UTC"),
        "ESTABLISHED": f"{ESTABLISHED_ROBUSTNESS:.0f}",
        # The trend column exists only once past dates have been reconstructed.
        "TRENDHEAD": ('<th class="num">Trend</th>' if data.get("trend_since") else ""),
    }
    html = PAGE
    for key, value in fields.items():
        html = html.replace("<!--" + key + "-->", str(value))
    index = out / "index.html"
    index.write_text(html, encoding="utf-8")

    if fragment:
        # Hosted-preview build: the host supplies the document skeleton, so ship
        # the styles and body only.
        style = html.split("<style>", 1)[1].split("</style>", 1)[0]
        body = html.split("<body>", 1)[1].split("</body>", 1)[0]
        (out / "artifact.html").write_text(
            f"<style>{style}</style>\n{body}", encoding="utf-8")

    return index


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ghost - open pool ratings</title>
<meta name="description" content="An open rating system for pool. Every rating answers one question: how would you do against the ghost?">
<style>
/* A pool room is a dark room with a lit table in it. This page commits to that
   world in both themes on purpose - inverting it to a white page would throw
   away the one thing the palette is built from. */
:root, :root[data-theme="dark"], :root[data-theme="light"] {
  /* Drawn from the table itself: slate under tournament cloth, chalk, ivory. */
  --ink:      #081417;
  --slate:    #0C1B20;
  --cloth:    #113039;
  --cloth-hi: #1C4855;
  --chalk:    #62B4CE;
  --chalk-lo: #2F6E82;
  --ivory:    #E9E6DD;
  --muted:    #7D949C;
  --gold:     #D7A23F;

  --display: "Bahnschrift", "Arial Narrow", "Helvetica Neue Condensed",
             "Liberation Sans Narrow", "Roboto Condensed", sans-serif;
  --mono: ui-monospace, "Cascadia Mono", "Segoe UI Mono", Consolas, "SF Mono", Menlo, monospace;
  --body: "Segoe UI", -apple-system, BlinkMacSystemFont, system-ui, sans-serif;

  --gap: clamp(1.25rem, 4vw, 3rem);
}

* { box-sizing: border-box; }

/* Digits line up in columns all over this page. */
.num, .rank, .tally b, .readout .side, .scale { font-variant-numeric: tabular-nums; }
h1, h2 { text-wrap: balance; }

body {
  margin: 0;
  background: var(--ink);
  color: var(--ivory);
  font-family: var(--body);
  font-size: 16px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
  /* The nap of the cloth, barely there. */
  background-image: repeating-linear-gradient(
    45deg, rgba(255,255,255,.011) 0 1px, transparent 1px 3px);
}

.wrap { max-width: 1080px; margin: 0 auto; padding: 0 var(--gap); }

/* --- rail ------------------------------------------------------------ */
/* The diamonds are the sights inlaid on a table's rail. They mark position
   along a scale, which is exactly what they do here too. */
.rail {
  position: sticky; top: 0; z-index: 20;
  background: rgba(8,20,23,.93);
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--cloth-hi);
}
.rail-in { display: flex; align-items: center; gap: 1rem; height: 58px; }
.mark {
  font-family: var(--display);
  font-size: 1.4rem; letter-spacing: .22em; text-transform: uppercase;
  font-weight: 700; margin: 0;
}
.mark span { color: var(--chalk); }
.diamonds { display: flex; gap: .55rem; margin-left: auto; }
.diamonds i {
  width: 7px; height: 7px; background: var(--cloth-hi);
  transform: rotate(45deg); display: block;
}
.diamonds i:nth-child(4) { background: var(--chalk); }

/* --- hero ------------------------------------------------------------ */
.hero { padding: clamp(2.5rem, 8vw, 5rem) 0 clamp(2rem, 5vw, 3rem); }
.hero h1 {
  font-family: var(--display);
  font-weight: 700;
  font-size: clamp(2.6rem, 9vw, 5.5rem);
  line-height: .94;
  letter-spacing: -.01em;
  text-transform: uppercase;
  margin: 0 0 1rem;
}
.hero h1 em { font-style: normal; color: var(--chalk); }
.lede { max-width: 46ch; color: var(--muted); font-size: 1.05rem; margin: 0 0 2rem; }
.lede b { color: var(--ivory); font-weight: 600; }

.tally { display: flex; flex-wrap: wrap; gap: 1.75rem; font-family: var(--mono); font-size: .8rem; }
.tally div { display: flex; flex-direction: column; gap: .15rem; }
.tally b { font-size: 1.35rem; font-weight: 600; color: var(--ivory); letter-spacing: -.02em; }
.tally span { color: var(--muted); text-transform: uppercase; letter-spacing: .12em; font-size: .68rem; }

/* --- sections -------------------------------------------------------- */
section { padding: clamp(2rem, 6vw, 3.5rem) 0; border-top: 1px solid var(--cloth); }
.head { display: flex; align-items: baseline; gap: .75rem; margin-bottom: 1.5rem; flex-wrap: wrap; }
.head h2 {
  font-family: var(--display); text-transform: uppercase; letter-spacing: .16em;
  font-size: 1rem; font-weight: 700; margin: 0;
}
/* A rail diamond. Written as a CSS escape rather than the literal character,
   which a shell rewrite already mangled once into visible garbage. */
.head h2::before { content: "\25C6"; color: var(--chalk); margin-right: .6rem; font-size: .7em; vertical-align: .15em; }
.head p { margin: 0; color: var(--muted); font-size: .85rem; }

/* --- matchup (the signature) ----------------------------------------- */
.matchup { background: var(--slate); border: 1px solid var(--cloth); padding: clamp(1.25rem, 4vw, 2rem); }
.picker { display: grid; grid-template-columns: 1fr auto 1fr; gap: 1rem; align-items: center; }
.picker select {
  width: 100%; background: var(--cloth); color: var(--ivory);
  border: 1px solid var(--cloth-hi); border-radius: 2px;
  padding: .7rem .8rem; font-family: var(--body); font-size: .95rem;
  appearance: none; cursor: pointer;
}
.picker select:focus-visible { outline: 2px solid var(--chalk); outline-offset: 2px; }
.vs { font-family: var(--display); text-transform: uppercase; letter-spacing: .18em; color: var(--muted); font-size: .8rem; }

.readout { display: flex; justify-content: space-between; gap: 1rem; margin: 1.75rem 0 .5rem; font-family: var(--mono); }
.readout .side { font-size: 2rem; font-weight: 600; letter-spacing: -.03em; }
.readout .side:last-child { text-align: right; }
.readout .side small { display: block; font-size: .68rem; letter-spacing: .12em;
  text-transform: uppercase; color: var(--muted); font-family: var(--body); }
.side-a { color: var(--chalk); }
.side-b { color: var(--gold); }

/* The bead wire: what players actually slide to count a race. */
.wire { position: relative; margin: 1.25rem 0 1rem; padding: 1.1rem 0; }
.wire::before {
  content: ""; position: absolute; left: 0; right: 0; top: 50%;
  height: 1px; background: var(--cloth-hi);
}
.beads { position: relative; display: flex; justify-content: space-between; }
.beads .group { display: flex; gap: 5px; }
.beads .group.b { flex-direction: row-reverse; }
.bead {
  width: 13px; height: 13px; border-radius: 50%;
  background: var(--chalk); border: 1px solid rgba(0,0,0,.35);
  transition: transform .38s cubic-bezier(.34,1.4,.5,1), opacity .25s;
}
.group.b .bead { background: var(--gold); }
.bead.ghost { background: transparent; border: 1px solid var(--cloth-hi); }

.verdict { font-size: .95rem; color: var(--muted); margin: 0; }
.verdict b { color: var(--ivory); font-weight: 600; }
.caveat { margin: 1rem 0 0; font-size: .8rem; color: var(--chalk-lo); }

/* --- board ----------------------------------------------------------- */
.controls { display: flex; gap: .75rem; margin-bottom: 1rem; flex-wrap: wrap; }
.controls input, .controls select {
  background: var(--slate); color: var(--ivory); border: 1px solid var(--cloth);
  border-radius: 2px; padding: .55rem .75rem; font-family: var(--body); font-size: .9rem;
}
.controls input { flex: 1; min-width: 200px; }
.controls input::placeholder { color: var(--muted); }
.controls input:focus-visible, .controls select:focus-visible {
  outline: 2px solid var(--chalk); outline-offset: 1px; border-color: var(--chalk-lo);
}

.scroller { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .92rem; min-width: 540px; }
thead th {
  text-align: left; font-family: var(--display); text-transform: uppercase;
  letter-spacing: .14em; font-size: .68rem; font-weight: 700; color: var(--muted);
  padding: .5rem .6rem; border-bottom: 1px solid var(--cloth-hi); white-space: nowrap;
}
tbody td { padding: .6rem; border-bottom: 1px solid rgba(28,72,85,.35); }
tbody tr:hover { background: rgba(28,72,85,.18); }
.rank { font-family: var(--mono); color: var(--muted); width: 3.2rem; font-size: .85rem; }
.rank.top { color: var(--gold); }
.who { font-weight: 500; }
.cc { font-family: var(--mono); font-size: .72rem; color: var(--muted); letter-spacing: .06em; }
.num { font-family: var(--mono); text-align: right; white-space: nowrap; }
.rating { font-size: 1.05rem; font-weight: 600; letter-spacing: -.02em; }
.dot { display: inline-block; width: 5px; height: 5px; border-radius: 50%;
  background: var(--gold); margin-left: .4rem; vertical-align: .18em; }
.reach { color: var(--muted); }
tr.penned .reach { color: var(--gold); }
.trend { color: var(--muted); font-size: .85rem; }
.trend.up { color: var(--chalk); }
.trend.down { color: #C97A6D; }

tbody tr.row { cursor: pointer; }
tbody tr.row:focus-visible { outline: 2px solid var(--chalk); outline-offset: -2px; }
tr.open { background: rgba(28,72,85,.28); }
tr.detail > td { padding: 0 .6rem 1rem; border-bottom: 1px solid rgba(28,72,85,.35); }
.form { font-family: var(--mono); font-size: .8rem; color: var(--muted); margin: .2rem 0 .6rem; }
.form b { color: var(--ivory); }
.games { display: grid; gap: .15rem; font-family: var(--mono); font-size: .8rem; }
.game { display: grid; grid-template-columns: 5.5rem 3.2rem 1fr; gap: .6rem;
  padding: .2rem 0; align-items: baseline; }
.game .sc { font-weight: 600; }
.game .sc.w { color: var(--chalk); }
.game .sc.l { color: #C97A6D; }
.game .ev { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.game .dt { color: var(--muted); }
.empty { padding: 2rem .6rem; color: var(--muted); }

/* --- scale explainer -------------------------------------------------- */
.scale { display: grid; gap: .1rem; font-family: var(--mono); font-size: .85rem; }
.scale-row { display: grid; grid-template-columns: 5.5rem 1fr 4rem; gap: .75rem; align-items: center;
  padding: .45rem 0; border-bottom: 1px solid rgba(28,72,85,.3); }
.scale-row span:first-child { color: var(--muted); }
.bar { height: 7px; background: var(--cloth); position: relative; overflow: hidden; }
.bar i { position: absolute; inset: 0 auto 0 0; background: var(--chalk); display: block; }
.scale-row span:last-child { text-align: right; }

footer { border-top: 1px solid var(--cloth); padding: 2.5rem 0 3.5rem; color: var(--muted); font-size: .85rem; }
footer p { margin: 0 0 .6rem; max-width: 62ch; }
footer a { color: var(--chalk); }

@media (max-width: 620px) {
  .picker { grid-template-columns: 1fr; }
  .vs { text-align: center; }
  .readout .side { font-size: 1.5rem; }
}

@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; animation: none !important; }
}
</style>
</head>
<body>

<header class="rail">
  <div class="wrap rail-in">
    <p class="mark">Gh<span>o</span>st</p>
    <div class="diamonds" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>
  </div>
</header>

<main>
<div class="wrap">

  <div class="hero">
    <h1>How would you<br>do against<br><em>the ghost?</em></h1>
    <p class="lede">
      An open rating system for pool, built from real tournament results.
      <b>100 rating points means 2:1 game odds</b> - a hundred-point favourite
      wins two games out of three. Everything else follows from that.
    </p>
    <div class="tally">
      <div><b><!--PLAYERS--></b><span>players</span></div>
      <div><b><!--MATCHES--></b><span>matches</span></div>
      <div><b><!--GAMES--></b><span>games</span></div>
      <div><b><!--EVENTS--></b><span>events</span></div>
    </div>
  </div>

  <section>
    <div class="head">
      <h2>Settle it</h2>
      <p>Pick two players. The beads show the fair race.</p>
    </div>

    <div class="matchup">
      <div class="picker">
        <select id="pa" aria-label="First player"></select>
        <span class="vs">vs</span>
        <select id="pb" aria-label="Second player"></select>
      </div>

      <div class="readout">
        <div class="side side-a"><span id="ra">-</span><small id="na">-</small></div>
        <div class="side side-b"><span id="rb">-</span><small id="nb">-</small></div>
      </div>

      <div class="wire">
        <div class="beads">
          <div class="group a" id="beadsA"></div>
          <div class="group b" id="beadsB"></div>
        </div>
      </div>

      <p class="verdict" id="verdict"></p>
      <p class="caveat" id="caveat"></p>
    </div>
  </section>

  <section>
    <div class="head">
      <h2>The board</h2>
      <p>Click any player for their recent form. A dot marks an established
         rating - <!--ESTABLISHED--> games or more.</p>
    </div>

    <div class="controls">
      <input id="q" type="search" placeholder="Search a player or country" autocomplete="off">
      <select id="minGames" aria-label="Minimum games">
        <option value="100" selected>100+ games</option>
        <option value="0">Any number of games</option>
        <option value="25">25+ games</option>
        <option value="50">50+ games</option>
        <option value="200">200+ games (established)</option>
      </select>
      <select id="minReach" aria-label="How international a record">
        <option value="5" selected>Faced 5+ countries</option>
        <option value="0">Any circuit, including closed ones</option>
        <option value="10">Faced 10+ countries</option>
        <option value="20">Faced 20+ countries</option>
      </select>
    </div>

    <div class="scroller">
      <table>
        <thead>
          <tr>
            <th>#</th><th>Player</th><th></th>
            <th class="num">Rating</th><!--TRENDHEAD-->
            <th class="num">Games</th>
            <th class="num">Events</th><th class="num">Reach</th>
          </tr>
        </thead>
        <tbody id="board"></tbody>
      </table>
    </div>
    <p class="caveat" id="reachNote"></p>
  </section>

  <section>
    <div class="head">
      <h2>Reading the scale</h2>
      <p>What a rating gap actually buys you, per game.</p>
    </div>
    <div class="scale" id="scale"></div>
  </section>

</div>
</main>

<footer>
  <div class="wrap">
    <p>
      Ghost fits a Bradley-Terry model to game-level results by maximum
      likelihood. Games lose weight on a three-year half-life, so recent play
      drives a rating while old play fades without ever fully expiring.
    </p>
    <p>
      Ratings only compare players connected by a chain of matches. Circuits that
      rarely meet are ranked against each other on thin evidence, and the numbers
      will not warn you when that happens - <code>ghost connectivity</code> will.
    </p>
    <p>
      Independent of FargoRate and not affiliated with them. Results sourced from
      <a href="https://cuescore.com">CueScore</a> and, for the elite events, from
      <a href="https://liquipedia.net/lab/Billiards">Liquipedia</a>
      (<a href="https://creativecommons.org/licenses/by-sa/3.0/">CC-BY-SA 3.0</a>).
      Generated <!--GENERATED--> from data spanning <!--SPAN_FROM--> to <!--SPAN_TO-->.
    </p>
  </div>
</footer>

<script>
const DATA = <!--DATA-->;
const P = DATA.players;

/* --- the model, client side ------------------------------------------ */
const gameWinProb = (a, b) => 1 / (1 + Math.pow(2, -(a - b) / 100));

function raceWinProb(p, n, m) {          // A reaches n before B reaches m
  let total = 0, c = 1;                  // c = C(n-1+k, k), built up as k grows
  for (let k = 0; k < m; k++) {
    if (k > 0) c = c * (n - 1 + k) / k;
    total += c * Math.pow(p, n) * Math.pow(1 - p, k);
  }
  return total;
}

function fairRace(hi, lo, raceA) {       // underdog's race, closest to 50/50
  const p = gameWinProb(hi, lo);
  let best = raceA, gap = Infinity;
  for (let m = 1; m <= raceA; m++) {
    const d = Math.abs(raceWinProb(p, raceA, m) - 0.5);
    if (d < gap) { gap = d; best = m; }
  }
  return best;
}

/* --- matchup ---------------------------------------------------------- */
const $ = id => document.getElementById(id);
const byId = Object.fromEntries(P.map(p => [p.id, p]));

function fillPickers() {
  const opts = P.map(p => `<option value="${p.id}">${p.name} - ${Math.round(p.rating)}</option>`).join("");
  $("pa").innerHTML = opts;
  $("pb").innerHTML = opts;
  if (P.length > 1) { $("pa").value = P[0].id; $("pb").value = P[1].id; }
}

function beads(el, n, cls) {
  el.innerHTML = "";
  for (let i = 0; i < n; i++) {
    const b = document.createElement("span");
    b.className = "bead";
    b.style.transitionDelay = (i * 22) + "ms";
    el.appendChild(b);
  }
}

function renderMatchup() {
  const a = byId[$("pa").value], b = byId[$("pb").value];
  if (!a || !b) return;

  $("ra").textContent = Math.round(a.rating);
  $("rb").textContent = Math.round(b.rating);
  $("na").textContent = a.name;
  $("nb").textContent = b.name;

  if (a.id === b.id) {
    $("verdict").innerHTML = "Same player. Pick two.";
    beads($("beadsA"), 0); beads($("beadsB"), 0);
    $("caveat").textContent = "";
    return;
  }

  const p = gameWinProb(a.rating, b.rating);
  const favA = a.rating >= b.rating;
  const hi = favA ? a : b, lo = favA ? b : a;
  const need = fairRace(hi.rating, lo.rating, 9);
  const even = raceWinProb(gameWinProb(a.rating, b.rating), 9, 9);

  beads($("beadsA"), favA ? 9 : need);
  beads($("beadsB"), favA ? need : 9);

  $("verdict").innerHTML =
    `<b>${hi.name}</b> wins ${(Math.max(p, 1 - p) * 100).toFixed(1)}% of games. ` +
    `In a straight race to 9, ${a.name} takes it ${(even * 100).toFixed(0)}% of the time. ` +
    `A fair set is <b>${hi.name} to 9, ${lo.name} to ${need}</b>.`;

  const notes = [];
  const thinner = a.games < b.games ? a : b;
  if (thinner.games < 50) {
    notes.push(`${thinner.name} has only ${Math.round(thinner.games)} weighted games behind that rating.`);
  }
  const penned = [a, b].filter(x => x.local >= LOCAL_HEAVY);
  if (penned.length && penned.length < 2) {
    notes.push(`${penned[0].name} played ${Math.round(penned[0].local * 100)}% of their games `
      + `against their own countrymen, so comparing them across circuits rests on thin evidence.`);
  }
  $("caveat").textContent = notes.join(" ");
}

/* --- board ------------------------------------------------------------ */
const LOCAL_HEAVY = 0.85;   // this share of games against countrymen is a closed pond

// Trend appears only once past dates have been reconstructed by
// scripts/backfill_history.py. Until then the column is simply absent, rather
// than present and empty.
const HAS_TREND = !!DATA.trend_since;

function trendText(p) {
  if (p.trend === undefined) return "-";
  const n = Math.round(p.trend);
  if (n === 0) return "0";
  return (n > 0 ? "+" : "") + n;
}

function trendClass(p) {
  if (p.trend === undefined) return "flat";
  if (p.trend >= 5) return "up";
  if (p.trend <= -5) return "down";
  return "flat";
}

function renderBoard() {
  const q = $("q").value.trim().toLowerCase();
  const min = +$("minGames").value;
  const minReach = +$("minReach").value;
  const rows = P
    .filter(p => p.games >= min)
    .filter(p => p.reach >= minReach)
    .filter(p => !q || p.name.toLowerCase().includes(q) || p.country.toLowerCase().includes(q));

  const board = $("board");
  if (!rows.length) {
    board.innerHTML = `<tr><td colspan="${HAS_TREND ? 8 : 7}" class="empty">No player matches that. Try a shorter search, or loosen the filters.</td></tr>`;
    $("reachNote").textContent = "";
    return;
  }

  board.innerHTML = rows.map((p, i) => {
    const penned = p.local >= LOCAL_HEAVY;
    return `
    <tr class="row${penned ? " penned" : ""}" data-id="${p.id}" tabindex="0">
      <td class="rank ${i < 3 ? "top" : ""}">${String(i + 1).padStart(2, "0")}</td>
      <td class="who">${p.name}</td>
      <td class="cc">${p.cc}</td>
      <td class="num rating">${Math.round(p.rating)}${p.est ? '<span class="dot"></span>' : ""}</td>
      ${HAS_TREND ? `<td class="num trend ${trendClass(p)}">${trendText(p)}</td>` : ""}
      <td class="num">${Math.round(p.games)}</td>
      <td class="num">${p.events}</td>
      <td class="num reach" title="${penned ? Math.round(p.local * 100) + "% of games against their own countrymen" : ""}">${p.reach}${penned ? " △" : ""}</td>
    </tr>`;
  }).join("");

  const penned = rows.filter(p => p.local >= LOCAL_HEAVY).length;
  const thin = P.filter(p => p.games < min).length;
  const hidden = P.filter(p => p.games >= min && p.reach < minReach).length;
  const notes = [];
  if (min > 0 && thin) {
    notes.push(`${thin} players are below ${min} games and not shown. A rating built `
      + `on a handful of matches can sit anywhere, and this board is sorted by rating.`);
  }
  if (minReach > 0 && hidden) {
    notes.push(`Another ${hidden} are held back for playing too few countries - they may be `
      + `very strong, but their record is too local to place against the rest of the world. `
      + `Switch to "Any circuit" to see them.`);
  }
  if (penned) {
    notes.push(`△ ${penned} shown here played most of their games against their own countrymen.`);
  }
  $("reachNote").textContent = notes.join(" ");
}

/* --- scale ------------------------------------------------------------ */
function renderScale() {
  const gaps = [0, 25, 50, 100, 150, 200, 300];
  $("scale").innerHTML = gaps.map(g => {
    const p = gameWinProb(g, 0);
    return `<div class="scale-row">
      <span>${g === 0 ? "level" : "+" + g + " pts"}</span>
      <span class="bar"><i style="width:${(p * 100).toFixed(1)}%"></i></span>
      <span>${(p * 100).toFixed(1)}%</span>
    </div>`;
  }).join("");
}

fillPickers();
renderMatchup();
renderBoard();
renderScale();

/* --- expand a row to show recent form ---------------------------------- */
function detailRow(p) {
  const cols = HAS_TREND ? 8 : 7;
  if (!p.last || !p.last.length) {
    return `<tr class="detail"><td colspan="${cols}"><p class="form">No match detail stored for this player.</p></td></tr>`;
  }
  const [w, l] = p.form || [0, 0];
  const games = p.last.map(g => {
    const won = g.s[0] > g.s[1];
    return `<div class="game">
      <span class="dt">${g.d}</span>
      <span class="sc ${won ? "w" : "l"}">${g.s[0]}&ndash;${g.s[1]}</span>
      <span class="ev">${g.o} &middot; ${g.e}</span>
    </div>`;
  }).join("");
  return `<tr class="detail"><td colspan="${cols}">
    <p class="form">Last ${w + l} matches: <b>${w}W ${l}L</b>
      &middot; faced ${p.reach} ${p.reach === 1 ? "country" : "countries"}
      &middot; ${p.events} events</p>
    <div class="games">${games}</div>
  </td></tr>`;
}

function toggleRow(tr) {
  const next = tr.nextElementSibling;
  if (next && next.classList.contains("detail")) {
    next.remove();
    tr.classList.remove("open");
    return;
  }
  document.querySelectorAll("tr.detail").forEach(n => n.remove());
  document.querySelectorAll("tr.open").forEach(n => n.classList.remove("open"));
  const p = P.find(x => String(x.id) === tr.dataset.id);
  if (!p) return;
  tr.insertAdjacentHTML("afterend", detailRow(p));
  tr.classList.add("open");
}

$("board").addEventListener("click", e => {
  const tr = e.target.closest("tr.row");
  if (tr) toggleRow(tr);
});
$("board").addEventListener("keydown", e => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const tr = e.target.closest("tr.row");
  if (tr) { e.preventDefault(); toggleRow(tr); }
});

$("pa").addEventListener("change", renderMatchup);
$("pb").addEventListener("change", renderMatchup);
$("q").addEventListener("input", renderBoard);
$("minGames").addEventListener("change", renderBoard);
$("minReach").addEventListener("change", renderBoard);
</script>
</body>
</html>
"""
