"""Ghost command line.

    python -m ghost seed                    prime the crawl frontier
    python -m ghost crawl --events 40       pull tournaments into the archive
    python -m ghost crawl --pages 5 --expand   discover new events, snowball outward
    python -m ghost rate --min-robustness 100  fit ratings and show the board
    python -m ghost odds "Gorst" "Filler"   matchup and fair race
    python -m ghost status                  what's in the archive
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone

from . import crawl, db
from .cuescore import CueScore
from .model import (
    calibrate,
    ESTABLISHED_ROBUSTNESS,
    Observation,
    fair_race,
    fit,
    game_win_prob,
    race_win_prob,
    rescale,
)

# Fargo counts 8-ball, 9-ball, 10-ball and one pocket as one combined rating.
# We store discipline per match, so we can do that - or not.
DEFAULT_DISCIPLINES = ("8-Ball", "9-Ball", "10-Ball", "One Pocket")


def load_observations(conn: sqlite3.Connection, *, disciplines=DEFAULT_DISCIPLINES,
                      include_untagged: bool = True, include_handicap: bool = False,
                      as_of: datetime | None = None,
                      before: datetime | None = None) -> list[Observation]:
    """Matches to fit on.

    Untagged matches count toward the combined rating - throwing away a real
    result because a tournament organiser left a field blank would be worse than
    assuming it was one of the pocket games. When fitting a single discipline
    they are excluded, because there the tag is the whole point.

    Handicap events are excluded by default. The model assumes every recorded
    game is an independent trial of who wins a rack, and handicap formats break
    that by spotting games instead of playing them. Left in, they are actively
    harmful rather than merely noisy: at 8% of the archive they manufactured a
    world number one who does not survive their removal.
    """
    as_of = as_of or datetime.now(timezone.utc)
    placeholders = ",".join("?" * len(disciplines))
    clause = f"(m.discipline IN ({placeholders})"
    if include_untagged:
        clause += " OR m.discipline IS NULL OR m.discipline = ''"
    clause += ")"
    if not include_handicap:
        clause += " AND COALESCE(e.handicap, 0) = 0"
    # A handful of matches arrive without a date. Falling back to when the
    # tournament started is far better than the alternative, which is treating
    # them as played today and giving them full weight forever.
    rows = conn.execute(
        f"""SELECT m.player_a, m.player_b, m.score_a, m.score_b,
                   NULLIF(COALESCE(NULLIF(m.played_at, ''), e.starttime), '') AS played_at
              FROM matches m
              LEFT JOIN events e ON e.event_id = m.event_id
             WHERE {clause}""",
        disciplines,
    ).fetchall()

    out = []
    for r in rows:
        age = 0.0
        if r["played_at"]:
            try:
                played = datetime.fromisoformat(r["played_at"].replace("Z", "+00:00"))
                if played.tzinfo is None:
                    played = played.replace(tzinfo=timezone.utc)
                if before is not None and played >= before:
                    continue  # a rating as of a past date cannot see the future
                age = max(0.0, (as_of - played).total_seconds() / 86400.0)
            except ValueError:
                pass
        out.append(Observation(str(r["player_a"]), str(r["player_b"]),
                               r["score_a"], r["score_b"], age))
    return out


def names_for(conn: sqlite3.Connection, ids) -> dict[str, str]:
    if not ids:
        return {}
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT player_id, name, country FROM players WHERE player_id IN ({placeholders})",
        [int(i) for i in ids],
    ).fetchall()
    return {str(r["player_id"]): (r["name"], r["country"] or "") for r in rows}


def find_player(conn: sqlite3.Connection, query: str) -> sqlite3.Row:
    """Resolve a name fragment. Ties go to whoever has played the most."""
    rows = conn.execute(
        """SELECT p.player_id, p.name,
                  (SELECT COUNT(*) FROM matches m
                    WHERE m.player_a = p.player_id OR m.player_b = p.player_id) AS played
             FROM players p
            WHERE p.name LIKE ?
         ORDER BY (LOWER(p.name) = LOWER(?)) DESC, played DESC
            LIMIT 10""",
        (f"%{query}%", query),
    ).fetchall()
    if not rows:
        sys.exit(f"no player matching {query!r}")
    if len(rows) > 1 and rows[0]["name"].lower() != query.lower():
        others = ", ".join(f"{r['name']} ({r['played']})" for r in rows[1:5])
        print(f"'{query}' matched {len(rows)} - using {rows[0]['name']} "
              f"({rows[0]['played']} matches). Also: {others}")
    return rows[0]


# --- commands --------------------------------------------------------------


def cmd_seed(args, conn):
    crawl.seed(conn)
    s = db.stats(conn)
    print(f"frontier primed - {s['pending']} pending targets")
    print("next: python -m ghost crawl --events 5")


def cmd_crawl(args, conn):
    client = CueScore(api_delay=args.api_delay, web_delay=args.web_delay)
    if not db.stats(conn)["pending"]:
        print("frontier empty - seeding first")
        crawl.seed(conn)
    counts = crawl.run(conn, client, events=args.events, pages=args.pages,
                       players=args.players)
    print(f"\ncrawled {counts['events']} events (+{counts['matches_new']} matches), "
          f"{counts['pages']} pages, {counts['discovered']} new events discovered")
    cmd_status(args, conn)


def cmd_liquipedia(args, conn):
    from . import liquipedia
    counts = liquipedia.sync(conn, liquipedia.Client(), force=args.force)
    print(f"{counts['events']} events, +{counts['matches_new']} matches "
          f"({counts['duplicates']} already held via CueScore); "
          f"{counts['players_matched']} names matched existing players, "
          f"{counts['players_new']} new")


def cmd_status(args, conn):
    s = db.stats(conn)
    print(f"\n  players {s['players']:>8,}    events  {s['events']:>7,}")
    print(f"  matches {s['matches']:>8,}    games   {s['games']:>7,}")
    print(f"  pending {s['pending']:>8,}")
    if s["matches"]:
        print(f"  span    {s['earliest'][:10]} .. {s['latest'][:10]}")
        if s["undated"]:
            print(f"  undated {s['undated']:>8,}    (dated from their event instead)")


def cmd_publish(args, conn):
    from pathlib import Path

    from .site import publish

    index = publish(conn, Path(args.out), fragment=args.fragment,
                    min_robustness=args.min_robustness, limit=args.limit)
    size = index.stat().st_size / 1024
    print(f"  wrote {index}  ({size:.0f} KB, self-contained)")
    print(f"  wrote {index.parent / 'data.json'}")
    print(f"\n  preview: start {index}")
    print("  publish: commit docs/ and enable GitHub Pages on the docs folder")


def cmd_build(args, conn):
    from pathlib import Path

    from .pages import build

    result = build(conn, Path(args.out), base_url=args.base_url,
                   analytics=args.analytics or "",
                   verification=args.google_verification or "")
    mb = result["bytes"] / 1024 / 1024
    print(f"  {result['pages']:,} pages for {result['players']:,} players")
    print(f"  {mb:.1f} MB total in {result['out']}")
    print(f"\n  preview: python -m http.server -d {result['out']} 8000")
    print("  deploy:  firebase deploy --only hosting")


def cmd_connectivity(args, conn):
    """Is the leaderboard meaningful, or are we comparing strangers?

    Bradley-Terry can only compare two players if a chain of matches links them.
    If the field splits into islands that never play each other, their ratings
    are set by the prior rather than by evidence, and ranking one against the
    other is meaningless no matter how confident the numbers look.
    """
    import collections

    adj = collections.defaultdict(set)
    for r in conn.execute("SELECT player_a, player_b FROM matches"):
        adj[r["player_a"]].add(r["player_b"])
        adj[r["player_b"]].add(r["player_a"])

    if not adj:
        sys.exit("no matches in the archive yet")

    seen, components = set(), []
    for start in adj:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        components.append(comp)

    components.sort(key=len, reverse=True)
    total = sum(len(c) for c in components)
    largest = len(components[0])

    print(f"\n  {total:,} players in {len(components)} component(s)")
    print(f"  largest: {largest:,} players ({largest / total:.0%} of the field)")
    if len(components) > 1:
        print(f"  stranded: {', '.join(str(len(c)) for c in components[1:8])}"
              f"{' ...' if len(components) > 8 else ''}")
        print("  -> players in different components cannot be meaningfully ranked "
              "against each other")

    # Bridge players: the ones holding separate circuits together.
    rows = conn.execute(
        """SELECT p.player_id, p.name,
                  COUNT(DISTINCT m.event_id) AS events,
                  COUNT(*) AS played
             FROM players p
             JOIN matches m ON m.player_a = p.player_id OR m.player_b = p.player_id
         GROUP BY p.player_id
           HAVING events > 1
         ORDER BY events DESC, played DESC
            LIMIT ?""",
        (args.top,),
    ).fetchall()

    total_bridges = conn.execute(
        """SELECT COUNT(*) FROM (
             SELECT p.player_id FROM players p
               JOIN matches m ON m.player_a = p.player_id OR m.player_b = p.player_id
              GROUP BY p.player_id HAVING COUNT(DISTINCT m.event_id) > 1)"""
    ).fetchone()[0]

    if not rows:
        print("\n  No player appears in more than one event. Every event is an "
              "island,\n  and ratings are not comparable across them at all.")
        return

    print(f"\n  {total_bridges:,} players appear in more than one event. "
          f"Busiest {len(rows)}:")
    print(f"  {'player':<28} {'events':>7} {'matches':>8}")
    print("  " + "-" * 45)
    for r in rows:
        print(f"  {r['name'][:28]:<28} {r['events']:>7} {r['played']:>8}")
    print("\n  These are what make cross-event comparison possible. The fewer "
          "there are,\n  the more fragile every cross-circuit ranking is.")


def cmd_rate(args, conn):
    if args.discipline:
        disciplines = tuple(d.strip() for d in args.discipline.split(","))
        obs = load_observations(conn, disciplines=disciplines, include_untagged=False,
                                include_handicap=args.include_handicap)
        label = " + ".join(disciplines)
    else:
        obs = load_observations(conn, include_handicap=args.include_handicap)
        label = "all pocket games"
    if args.include_handicap:
        label += ", handicap events included"

    if not obs:
        known = [r["discipline"] for r in conn.execute(
            "SELECT DISTINCT discipline FROM matches WHERE discipline IS NOT NULL"
            " ORDER BY discipline")]
        if args.discipline:
            sys.exit(f"no matches tagged {args.discipline!r}. "
                     f"In the archive: {', '.join(known) or 'nothing yet'}")
        sys.exit("no matches in the archive yet - run: python -m ghost crawl")

    result = fit(obs, prior_rating=args.prior_rating, prior_games=args.prior_games)
    if not result.converged:
        print("warning: solver hit the iteration cap", file=sys.stderr)

    # Raw fitted gaps run wider than reality delivers. Compressing them is a
    # monotone transform, so nobody changes places - but a 100 point gap now
    # means 2:1 out of sample instead of nominally.
    if not args.raw:
        calibrate(result)

    if args.anchor:
        name, _, target = args.anchor.partition("=")
        row = find_player(conn, name.strip())
        rescale(result, str(row["player_id"]), float(target))

    reach = db.player_reach(conn, include_handicap=args.include_handicap)
    ranked = result.table(min_robustness=args.min_robustness)
    if args.min_reach:
        ranked = [p for p in ranked if reach.get(int(p.name), (0, 0))[0] >= args.min_reach]
    board = ranked[: args.top]
    lookup = names_for(conn, [p.name for p in board])

    # Only the combined fit is the published rating; a discipline slice is an
    # experiment and must not overwrite it.
    stamp = "(not saved)"
    if not args.discipline:
        stamp = db.save_ratings(conn, result.table())
        conn.commit()

    print(f"\n  GHOST  -  {label}")
    print(f"  {len(result.players):,} players, {len(obs):,} matches, "
          f"{result.iterations} iterations")
    print(f"  {'':4} {'player':<26} {'rating':>7} {'games':>7} {'reach':>6}   {'country':<16}")
    print("  " + "-" * 76)
    penned = 0
    for i, p in enumerate(board, 1):
        name, country = lookup.get(p.name, (f"#{p.name}", ""))
        mark = "*" if p.established else " "
        r, local = reach.get(int(p.name), (0, 0.0))
        flag = "^" if local >= 0.85 else " "
        penned += local >= 0.85
        print(f"  {i:>3}. {name[:26]:<26} {p.rating:>7.0f}{mark} {p.robustness:>6.0f} "
              f"{r:>5}{flag}   {country[:16]:<16}")

    print(f"\n  * established ({ESTABLISHED_ROBUSTNESS:.0f}+ games)"
          f"   snapshot saved at {stamp}")
    if penned:
        print(f"  ^ {penned} of these played 85%+ of their games against their own "
              f"countrymen.\n    Their rating places them at home; against the wider "
              f"field it rests on far less.\n    Try --min-reach 5 to see only "
              f"internationally anchored records.")


def cmd_odds(args, conn):
    a = find_player(conn, args.player_a)
    b = find_player(conn, args.player_b)
    latest = conn.execute("SELECT MAX(computed_at) FROM ratings").fetchone()[0]
    if not latest:
        sys.exit("no ratings yet - run: python -m ghost rate")

    def rating_of_player(pid):
        row = conn.execute(
            "SELECT rating, robustness FROM ratings WHERE computed_at = ? AND player_id = ?",
            (latest, pid),
        ).fetchone()
        if not row:
            sys.exit(f"no rating for player {pid}")
        return row["rating"], row["robustness"]

    ra, rob_a = rating_of_player(a["player_id"])
    rb, rob_b = rating_of_player(b["player_id"])
    p = game_win_prob(ra, rb)

    print(f"\n  {a['name']}  {ra:.0f}  ({rob_a:.0f} games)")
    print(f"  {b['name']}  {rb:.0f}  ({rob_b:.0f} games)")
    print(f"\n  gap {abs(ra - rb):.0f} points -> {a['name'] if p >= .5 else b['name']} "
          f"wins {max(p, 1 - p) * 100:.1f}% of games")

    print(f"\n  {'race':<12} {a['name'][:18]:<18} {b['name'][:18]:<18}")
    print("  " + "-" * 50)
    for race in (5, 7, 9, 11, 13):
        pa = race_win_prob(p, race, race)
        print(f"  to {race:<9} {pa * 100:>17.1f}% {(1 - pa) * 100:>17.1f}%")

    strong, weak = (a, b) if ra >= rb else (b, a)
    hi, lo = (ra, rb) if ra >= rb else (rb, ra)
    need = fair_race(hi, lo, args.race)
    print(f"\n  fair race: {strong['name']} to {args.race}, {weak['name']} to {need}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ghost", description="Ghost - an open pool rating system")
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("seed").set_defaults(fn=cmd_seed)
    sub.add_parser("status").set_defaults(fn=cmd_status)

    lq = sub.add_parser("liquipedia", help="pull elite brackets from Liquipedia")
    lq.add_argument("--force", action="store_true",
                    help="re-read every page, not just the ones that changed")
    lq.set_defaults(fn=cmd_liquipedia)

    c = sub.add_parser("crawl", help="pull tournaments into the archive")
    c.add_argument("--events", type=int, default=100, help="tournaments to fetch via API")
    c.add_argument("--pages", type=int, default=4, help="HTML pages to visit for discovery")
    c.add_argument("--players", action="store_true",
                   help="also crawl player profiles (slow, low yield, pros first)")
    c.add_argument("--api-delay", type=float, default=1.5)
    c.add_argument("--web-delay", type=float, default=8.0, help="robots.txt asks for 8s")
    c.set_defaults(fn=cmd_crawl)

    r = sub.add_parser("rate", help="fit ratings")
    r.add_argument("--top", type=int, default=40)
    r.add_argument("--min-robustness", type=float, default=0.0)
    r.add_argument("--min-reach", type=int, default=0,
                   help="only show players whose opponents span this many countries")
    r.add_argument("--prior-rating", type=float, default=500.0)
    r.add_argument("--prior-games", type=float, default=12.0)
    r.add_argument("--raw", action="store_true",
                   help="skip calibration and show the unadjusted maximum-likelihood fit")
    r.add_argument("--include-handicap", action="store_true",
                   help="include handicap events, which spot games rather than "
                        "playing them and distort the fit")
    r.add_argument("--anchor", help='pin the scale, e.g. --anchor "Van Boening=800"')
    r.add_argument("--discipline",
                   help='fit one discipline instead of the combined rating, e.g. '
                        '"9-Ball" or "8-Ball,10-Ball". Not saved as the published rating.')
    r.set_defaults(fn=cmd_rate)

    pub = sub.add_parser("publish", help="generate the static site")
    pub.add_argument("--out", default="docs", help="output directory (docs/ for GitHub Pages)")
    # The page filters further at view time; this only decides who is carried in
    # the payload at all, and therefore who search can find.
    pub.add_argument("--min-robustness", type=float, default=50.0)
    pub.add_argument("--limit", type=int, default=500)
    pub.add_argument("--fragment", action="store_true",
                     help="also emit artifact.html for a hosted preview")
    pub.set_defaults(fn=cmd_publish)

    b = sub.add_parser("build", help="generate the multi-page website")
    b.add_argument("--out", default="site", help="output directory")
    b.add_argument("--base-url", required=True,
                   help="the site's real address, e.g. https://ghostratepool.web.app - "
                        "canonical URLs and the sitemap are wrong without it")
    b.add_argument("--analytics", default="",
                   help="Google Analytics 4 measurement id, e.g. G-XXXXXXX. "
                        "Omit for a site that tracks nobody.")
    b.add_argument("--google-verification", default="",
                   help="Search Console ownership token, with or without the "
                        "google-site-verification= prefix")
    b.set_defaults(fn=cmd_build)

    n = sub.add_parser("connectivity", help="can these players actually be compared?")
    n.add_argument("--top", type=int, default=15)
    n.set_defaults(fn=cmd_connectivity)

    o = sub.add_parser("odds", help="matchup between two players")
    o.add_argument("player_a")
    o.add_argument("player_b")
    o.add_argument("--race", type=int, default=9)
    o.set_defaults(fn=cmd_odds)

    args = ap.parse_args(argv)
    conn = db.connect(args.db)
    try:
        args.fn(args, conn)
    finally:
        conn.commit()
        conn.close()


if __name__ == "__main__":
    main()
