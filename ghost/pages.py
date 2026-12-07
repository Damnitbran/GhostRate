"""The real website: many small indexable pages instead of one big one.

The single-file build is a fine preview and a terrible website. To a search
engine it is one URL whose content arrives via JavaScript, which is close to
invisible for the queries that actually matter - people search for a player by
name, not for a leaderboard.

So this emits a page per player, each with its own title, description, canonical
URL and structured data, plus the tools and explainers people search for
directly. Player pages are gated on having enough of a record to say something:
a thousand near-empty pages is a penalty, not an asset.

    python -m ghost build --out site/
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from . import db, flags, guides, simulator, social, theme
from .model import (ESTABLISHED_ROBUSTNESS, SCALE, fair_race, game_win_prob,
                    race_win_prob)
from .site import code_for, collect
from .theme import CSS, breadcrumbs, esc, shell, slugify

# A player page needs enough of a record to be worth reading. Below this the
# page would say almost nothing, and a site full of pages that say almost
# nothing ranks worse than a site without them.
MIN_GAMES_FOR_PAGE = 50


MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")


def pretty_date(iso: str) -> str:
    """1990-08-14 -> 14 August 1990. Wikidata also stores year-only dates."""
    parts = (iso or "").split("-")
    try:
        if len(parts) >= 3 and parts[1] != "00" and parts[2] != "00":
            return f"{int(parts[2])} {MONTHS[int(parts[1]) - 1]} {parts[0]}"
        if len(parts) >= 2 and parts[1] != "00":
            return f"{MONTHS[int(parts[1]) - 1]} {parts[0]}"
        return parts[0]
    except (ValueError, IndexError):
        return iso


def _date_bounds(iso: str) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
    """Earliest and latest day a possibly partial date (1990, 1990-08) can mean."""
    try:
        parts = [int(x) for x in iso.split("-")[:3] if x and int(x) != 0]
    except (ValueError, AttributeError):
        return None
    if not parts:
        return None
    y, m, d = (parts + [0, 0])[:3]
    if not m:
        return (y, 1, 1), (y, 12, 31)
    if not d:
        return (y, m, 1), (y, m, 31)
    return (y, m, d), (y, m, d)


def years_since(born: str, until: str | None = None) -> tuple[int, int] | None:
    """Whole years from birth to a date or today, as (youngest, oldest).

    The two agree when the birth date is exact. Wikidata often knows only the
    year, and then the age is one of two numbers; showing a single one would
    be a guess dressed as a fact.
    """
    b = _date_bounds(born)
    if until:
        t = _date_bounds(until)
        if not t or t[0] != t[1]:
            return None
        t = t[0]
    else:
        today = datetime.now(timezone.utc).date()
        t = (today.year, today.month, today.day)
    if not b:
        return None

    def age(birth: tuple[int, int, int]) -> int:
        return t[0] - birth[0] - ((t[1], t[2]) < (birth[1], birth[2]))

    lo, hi = age(b[1]), age(b[0])
    return (lo, hi) if 0 <= lo and hi < 120 else None


def flag(country: str | None, *, lazy: bool = True) -> str:
    """A country flag, or nothing.

    Rendering nothing is the right answer for the neutral-athlete designation and
    for any country we have not mapped - an empty space reads as "no flag", while
    a wrong flag reads as an insult.
    """
    code = flags.code_for(country)
    if not code:
        return ""
    load = ' loading="lazy"' if lazy else ""
    return (f'<img class="flag" src="/flags/{code}.svg" width="20" height="14"'
            f' alt="{esc(country)}" title="{esc(country)}"{load}>')


def assign_slugs(players: list[dict]) -> tuple[dict[int, str], set[int]]:
    """One readable URL per player, disambiguated only where it must be.

    Returns the slugs and the set of players whose name was not unique, because
    those need distinguishing in their page titles too - two people called
    Dimitris Konstantinidis rated 534 apart produce byte-identical titles, and a
    search engine responds by picking one and dropping the other.
    """
    by_slug: dict[str, list[dict]] = {}
    for p in players:
        by_slug.setdefault(slugify(p["name"]), []).append(p)

    slugs, shared = {}, set()
    for slug, group in by_slug.items():
        if len(group) == 1:
            slugs[group[0]["id"]] = slug
        else:
            # Genuinely different people who share a name. Keep the readable
            # stem and append the id rather than renaming anyone arbitrarily.
            countries = [p.get("country") for p in group]
            for p in group:
                slugs[p["id"]] = slugify(p["name"], unique_id=p["id"])
                shared.add(p["id"])
                p["shared_country"] = countries.count(p.get("country")) > 1
    return slugs, shared


def _disambiguator(p: dict, country: str | None, shared_name: bool) -> str:
    """What sets a namesake apart in a title: the country, and if two of them
    share that too (a split CueScore identity, usually), the size of the
    record. Two Dimitris Panagiotakos from Greece once rounded to the same
    rating and produced identical titles."""
    if not shared_name:
        return ""
    parts = [country] if country else []
    if p.get("shared_country"):
        parts.append(f"{round(p['games'])} games")
    return f" ({', '.join(parts)})" if parts else ""


def player_page(p: dict, slugs: dict[int, str], generated: str,
                css_href: str = "/style.css", shared_name: bool = False,
                rivals: list | None = None,
                image: str = "/og/players.png") -> str:
    rating = round(p["rating"])
    games = round(p["games"])
    country = p.get("country") or ""
    where = (f"{flag(country, lazy=False)} {country} &middot; " if country else "")
    est = p["games"] >= ESTABLISHED_ROBUSTNESS

    wins, losses = p.get("form", [0, 0])
    record = f"{wins}W {losses}L" if (wins or losses) else "-"

    rows = []
    for g in p.get("last", []):
        won = g["s"][0] > g["s"][1]
        # Link the opponent when they have a page of their own. This is what
        # turns a thousand orphan pages into a crawlable graph.
        opp_slug = slugs.get(g.get("oid"))
        opponent = (f'<a href="/player/{opp_slug}/">{esc(g["o"])}</a>'
                    if opp_slug else esc(g["o"]))
        rows.append(
            f'<div class="game"><span class="dt">{esc(g["d"])}</span>'
            f'<span class="sc {"w" if won else "l"}">{g["s"][0]}&ndash;{g["s"][1]}</span>'
            f'<span class="ev opp">{opponent} &middot; {esc(g["e"])}</span></div>'
        )
    games_html = "".join(rows) or '<p class="caveat">No match detail stored.</p>'

    local_note = ""
    if p.get("local", 0) >= 0.85:
        local_note = (
            f'<p class="caveat">{esc(p["name"])} has played {round(p["local"] * 100)}% '
            f"of their games against players from their own country. That places them "
            f"confidently at home; comparing them to the rest of the world rests on "
            f"much less evidence.</p>"
        )
    elif not est:
        local_note = (
            f'<p class="caveat">This rating is provisional. Ghost treats a rating as '
            f"established at {ESTABLISHED_ROBUSTNESS:.0f} weighted games; this one has "
            f"{games}.</p>"
        )

    description = (
        f"{p['name']} has a Ghost pool rating of {rating} from {games} weighted games "
        f"against opponents from {p['reach']} "
        f"{'country' if p['reach'] == 1 else 'countries'}. "
        f"Recent form, match history and head-to-head odds."
    )

    # Biography, where Wikidata has it. Only the notable end of the sport is
    # covered, so most pages will not have any of this - which is why it is a
    # line that appears rather than a row of empty fields.
    bio_bits = []
    if p.get("born"):
        born = p["born"]
        bio_bits.append(f"Born {pretty_date(born)}")
        if p.get("birthplace"):
            bio_bits[-1] += f" in {esc(p['birthplace'])}"
        ages = years_since(born, p.get("died"))
        if ages is not None:
            lo, hi = ages
            age = str(lo) if lo == hi else f"{lo} or {hi}"
            bio_bits[-1] += (f", died aged {age}" if p.get("died") else f", age {age}")
    elif p.get("birthplace"):
        bio_bits.append(f"Born in {esc(p['birthplace'])}")
    bio = ""
    if bio_bits:
        source = ""
        if p.get("wd"):
            source = (f' <a class="src" href="https://www.wikidata.org/wiki/{esc(p["wd"])}"'
                      f' rel="noopener nofollow">Wikidata</a>')
        bio = f'<p class="bio">{". ".join(bio_bits)}.{source}</p>'

    structured = {
        "@context": "https://schema.org",
        "@type": "Person",
        "name": p["name"],
        "url": f"{theme.BASE_URL}/player/{slugs[p['id']]}/",
        **({"nationality": {"@type": "Country", "name": country}} if country else {}),
        **({"birthDate": p["born"]} if p.get("born") else {}),
        **({"deathDate": p["died"]} if p.get("died") else {}),
        **({"birthPlace": {"@type": "Place", "name": p["birthplace"]}}
           if p.get("birthplace") else {}),
        **({"sameAs": f"https://www.wikidata.org/wiki/{p['wd']}"} if p.get("wd") else {}),
    }

    c = p.get("career", {})
    career_html = ""
    if c:
        span = ""
        if c.get("first_seen") and c.get("last_seen"):
            y0, y1 = c["first_seen"][:4], c["last_seen"][:4]
            span = y0 if y0 == y1 else f"{y0}&ndash;{y1}"
        win_pct = (c["wins"] / c["matches"] * 100) if c["matches"] else 0
        rack_pct = (c["games_for"] / (c["games_for"] + c["games_against"]) * 100
                    if (c["games_for"] + c["games_against"]) else 0)

        bits = [
            f'<div class="stat"><b>{c["wins"]}&ndash;{c["losses"]}</b>'
            f"<span>career record</span></div>",
            f'<div class="stat"><b>{win_pct:.0f}%</b><span>matches won</span></div>',
            f'<div class="stat"><b>{rack_pct:.0f}%</b><span>racks won</span></div>',
        ]
        if span:
            bits.append(f'<div class="stat"><b>{span}</b><span>competing</span></div>')

        best = c.get("best_win")
        best_html = ""
        if best:
            link = slugs.get(best["id"])
            who = (f'<a href="/player/{link}/">{esc(best["name"])}</a>'
                   if link else esc(best["name"]))
            best_html = (
                f'<p class="bestwin">Best win: <b>{who}</b>, rated '
                f'{best["rating"]} &mdash; {best["score"][0]}&ndash;{best["score"][1]}.</p>'
            )

        career_html = f"""
<section>
  <div class="head"><h2>Career</h2>
    <p>Everything in the archive, handicap events excluded.</p></div>
  <div class="stats">{"".join(bits)}</div>
  {best_html}
</section>"""

    rivals_html = ""
    if rivals:
        items = "".join(
            f'<div class="game"><span class="dt">{n}x</span>'
            f'<span class="sc"><a href="{esc(path)}">v {esc(other["name"])}</a></span>'
            f'<span class="ev">rated {round(other["rating"])}</span></div>'
            for n, other, path in rivals)
        rivals_html = f"""
<section>
  <div class="head"><h2>Rivalries</h2>
    <p>Opponents met more than once.</p></div>
  <div class="games">{items}</div>
</section>"""

    body = f"""
<div class="profile">
  <h1>{esc(p["name"])}</h1>
  <p class="where">{where}Ghost rating from real tournament results</p>
  {bio}

  <div class="stats">
    <div class="stat hero-stat"><b>{rating}</b><span>rating</span></div>
    <div class="stat"><b>{games}</b><span>weighted games</span></div>
    <div class="stat"><b>{p["events"]}</b><span>events</span></div>
    <div class="stat"><b>{p["reach"]}</b><span>countries faced</span></div>
    <div class="stat"><b>{record}</b><span>recent record</span></div>
  </div>
  {local_note}
</div>
{career_html}
{rivals_html}

<section>
  <div class="head"><h2>Recent matches</h2>
    <p>Most recent first. Handicap events are excluded from the rating.</p></div>
  <div class="games">{games_html}</div>
</section>

<section>
  <div class="head"><h2>What this rating means</h2></div>
  <div class="prose">
    <p>
      A gap of 100 rating points means 2:1 odds in a single game. At
      <b>{rating}</b>, {esc(p["name"])} would win about
      {game_win_prob(p["rating"], p["rating"] - 100) * 100:.0f}% of games against a
      {rating - 100} player, and about
      {game_win_prob(p["rating"], p["rating"] + 100) * 100:.0f}% against a
      {rating + 100} one.
    </p>
    <p>
      Over a race to 9 those small per-game edges compound: a 100-point favourite
      takes the set about {race_win_prob(game_win_prob(100, 0), 9, 9) * 100:.0f}% of
      the time. Try any matchup on the <a href="/calculator/">calculator</a>.
    </p>
  </div>
</section>
"""

    crumb = breadcrumbs([("Board", "/"), ("Players", "/players/"), (p["name"], "")])
    return shell(
        # Someone sharing a name needs their country in the title, or two
        # real people end up competing for the same search result.
        title=(f"{p['name']}{_disambiguator(p, country, shared_name)}"
               f" - pool rating {rating} | Ghost"),
        description=description,
        body=body,
        path=f"/player/{slugs[p['id']]}/",
        css_href=css_href,
        structured_data=structured,
        breadcrumb=crumb,
        # Every player page gets a card. The rated few get their own; the rest
        # fall back to the site one, because a share with no image at all is a
        # grey box, and a grey box is where the click stops.
        image=image,
    )


def players_index(players: list[dict], slugs: dict[int, str],
                  css_href: str = "/style.css", index_href: str = "",
                  present: set[str] | None = None) -> str:
    """A lookup, and the front of a directory.

    Listing every rated player as table rows made a 701 KB page that nobody
    wants to scroll and every visitor pays for. So this shows the top few
    hundred and a search box, which loads the shared index only when someone
    actually types.

    Search alone was not enough. A crawler cannot type, so for a long time the
    other two thousand players were reachable only by walking opponent links
    from one profile to the next - some of them sixteen clicks deep, a couple
    of hundred not linked from anywhere at all. The alphabet fixes that: every
    rated player is now two clicks from here, on a page a person might actually
    want to browse.
    """
    shown = players[:200]
    rows = "".join(
        f'<tr><td class="rank">{i}</td>'
        f'<td class="who"><a href="/player/{slugs[p["id"]]}/">{esc(p["name"])}</a></td>'
        f'<td class="cc">{flag(p.get("country"))}{esc(p["cc"])}</td>'
        f'<td class="num rating">{round(p["rating"])}</td>'
        f'<td class="num">{round(p["games"])}</td></tr>'
        for i, p in enumerate(shown, 1)
    )

    body = f"""
<div class="profile">
  <h1>Find a player</h1>
  <p class="where">{len(players):,} rated players. Search by name or country.</p>
</div>

<section>
  <div class="controls">
    <input id="q" type="search" placeholder="Type a name" autocomplete="off"
           aria-label="Search players">
  </div>
  <p class="caveat">Or browse by surname:</p>
  {letter_nav(None, present if present is not None else set(AZ))}
  <p class="caveat" id="status">Showing the {len(shown)} highest rated.
    Start typing to search all {len(players):,}.</p>
  <div class="scroller"><table>
    <thead><tr><th>#</th><th>Player</th><th></th>
      <th class="num">Rating</th><th class="num">Games</th></tr></thead>
    <tbody id="rows">{rows}</tbody>
  </table></div>
</section>
"""

    script = f"""<script>
const INDEX_URL = "{index_href}";
const $ = id => document.getElementById(id);
let INDEX = null, timer = null;

async function load() {{
  if (INDEX) return INDEX;
  const r = await fetch(INDEX_URL);
  INDEX = await r.json();
  return INDEX;
}}

function draw(list, term) {{
  if (!list.length) {{
    $("rows").innerHTML =
      '<tr><td colspan="5" class="empty">Nobody matching that. ' +
      'Only players with enough of a record to rate are listed.</td></tr>';
    $("status").textContent = `No match for "${{term}}".`;
    return;
  }}
  $("rows").innerHTML = list.slice(0, 200).map(([id, name, cc, rating, games, slug], i) =>
    `<tr><td class="rank">${{i + 1}}</td>` +
    `<td class="who"><a href="/player/${{slug}}/">${{name}}</a></td>` +
    `<td class="cc">${{cc}}</td>` +
    `<td class="num rating">${{Math.round(rating)}}</td>` +
    `<td class="num">${{Math.round(games)}}</td></tr>`).join("");
  $("status").textContent = list.length > 200
    ? `${{list.length.toLocaleString()}} match "${{term}}" - showing the first 200.`
    : `${{list.length.toLocaleString()}} matching "${{term}}".`;
}}

$("q").addEventListener("input", e => {{
  const term = e.target.value.trim();
  clearTimeout(timer);
  timer = setTimeout(async () => {{
    if (!term) {{ location.reload(); return; }}
    const idx = await load();
    const needle = term.toLowerCase();
    draw(idx.filter(row => row[1].toLowerCase().includes(needle)
                        || String(row[2]).toLowerCase().includes(needle)), term);
  }}, 120);
}});
</script>"""

    return shell(
        title=f"Find a pool player - {len(players):,} rated | Ghost",
        description=(f"Search {len(players):,} rated pool players by name or country. "
                     f"Every player has a rating, match history and head-to-head odds."),
        body=body,
        path="/players/",
        image="/og/players.png",
        css_href=css_href,
        scripts=script,
        breadcrumb=breadcrumbs([("Board", "/"), ("Players", "")]),
    )


AZ = "abcdefghijklmnopqrstuvwxyz"

# The leftovers page, for names that do not start with a latin letter at all.
OTHER = "other"

# Filing "John Smith Jr." under J would be wrong twice over: nobody looks for
# him there, and it buries him away from the other Smiths.
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "jnr", "snr"}

# Entrants type their own names, and a good few decorate them:
# Grigoris Spithouris "Hall of Fame" is one person, not a Mr Fame.
DECORATION = re.compile(r'"[^"]*"|“[^”]*”|\([^)]*\)|\[[^\]]*\]')


def surname(name: str) -> str:
    """The part of a name a directory files and sorts on."""
    parts = [w for w in DECORATION.sub(" ", name).strip().split() if w]
    while len(parts) > 1 and parts[-1].strip(".").lower() in SUFFIXES:
        parts.pop()
    return parts[-1] if parts else ""


def file_letter(name: str) -> str:
    """The letter a player files under, taken from their surname.

    A directory only works if the letter is the one a reader would guess, so
    accents fold to their base letter first - Bjorn Olafsson belongs under O
    with everyone else, not in a pile of leftovers. Names that fold to nothing
    latin get their own page rather than being scattered by whatever byte
    happened to come first.
    """
    for ch in unicodedata.normalize("NFKD", surname(name)):
        if ch.isascii() and ch.isalpha():
            return ch.lower()
    return OTHER


def file_order(name: str) -> tuple[str, str]:
    """Sort key for a directory listing: by surname, then by the whole name.

    Sorted on the folded form, or the accented names break out of the run of
    their own letter and sit in a clump at the end of the page.
    """
    folded = unicodedata.normalize("NFKD", surname(name))
    key = "".join(c for c in folded if not unicodedata.combining(c))
    return (key.lower(), name.lower())


def letter_nav(current: str | None, present: set[str]) -> str:
    """The A-Z strip. Letters nobody files under are shown but not linked.

    Linking an empty letter would mean generating a page with nothing on it,
    which is a soft 404 to a crawler and a dead end to a reader.
    """
    cells = []
    for letter in AZ:
        if letter == current:
            cells.append(f'<span class="here">{letter}</span>')
        elif letter in present:
            cells.append(f'<a href="/players/{letter}/">{letter}</a>')
        else:
            cells.append(f'<span class="off">{letter}</span>')
    if OTHER in present:
        cells.append(f'<span class="here wide">{OTHER}</span>' if current == OTHER
                     else f'<a class="wide" href="/players/{OTHER}/">{OTHER}</a>')
    return '<nav class="azbar" aria-label="Players by surname">' + "".join(cells) + "</nav>"


def letter_page(letter: str, group: list[dict], slugs: dict[int, str],
                present: set[str], css_href: str = "/style.css") -> str:
    """Every rated player filed under one letter, as plain crawlable links."""
    ordered = sorted(group, key=lambda p: file_order(p["name"]))
    rows = "".join(
        f'<tr><td class="who"><a href="/player/{slugs[p["id"]]}/">{esc(p["name"])}</a></td>'
        f'<td class="cc">{flag(p.get("country"))}{esc(p["cc"])}</td>'
        f'<td class="num rating">{round(p["rating"])}</td>'
        f'<td class="num">{round(p["games"])}</td></tr>'
        for p in ordered
    )

    if letter == OTHER:
        heading = "Players filed elsewhere"
        blurb = ("Names that do not begin with a latin letter, so they would be "
                 "filed under an alphabet this index does not have.")
        title = f"Pool players, other alphabets - {len(ordered):,} rated | Ghost"
        description = (f"{len(ordered):,} rated pool players whose names are not written "
                       f"in the latin alphabet. Every one has a rating, match history "
                       f"and head-to-head odds.")
    else:
        heading = f"Players: {letter.upper()}"
        blurb = f"Every rated player with a surname beginning {letter.upper()}."
        title = (f"Pool players with surnames starting {letter.upper()} - "
                 f"{len(ordered):,} rated | Ghost")
        description = (f"{len(ordered):,} rated pool players with surnames beginning "
                       f"{letter.upper()}. Every one has a rating, match history "
                       f"and head-to-head odds.")

    body = f"""
<div class="profile">
  <h1>{esc(heading)}</h1>
  <p class="where">{esc(blurb)}</p>
</div>

<section>
  {letter_nav(letter, present)}
  <p class="caveat">{len(ordered):,} {'player' if len(ordered) == 1 else 'players'},
    by surname. <a href="/players/">Search all players</a> instead.</p>
  <div class="scroller"><table>
    <thead><tr><th>Player</th><th></th>
      <th class="num">Rating</th><th class="num">Games</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
</section>
"""

    return shell(
        title=title,
        description=description,
        body=body,
        path=f"/players/{letter}/",
        css_href=css_href,
        structured_data={
            "@context": "https://schema.org",
            "@type": "ItemList",
            "name": heading,
            "numberOfItems": len(ordered),
            "itemListElement": [
                {"@type": "ListItem", "position": i,
                 "url": f"{theme.BASE_URL}/player/{slugs[p['id']]}/",
                 "name": p["name"]}
                for i, p in enumerate(ordered, 1)
            ],
        },
        breadcrumb=breadcrumbs([("Board", "/"), ("Players", "/players/"),
                                (letter.upper() if letter != OTHER else "Other", "")]),
    )


def vs_index(entries: list[tuple], css_href: str = "/style.css") -> str:
    """Somewhere for the head-to-head pages to hang off.

    They were only ever reachable from the two player pages involved, which put
    them four or five clicks from anything - and gave the fixtures themselves no
    page to rank on. This is one list of every repeated meeting on record.
    """
    ordered = sorted(entries, key=lambda e: -(e[0]["rating"] + e[1]["rating"]))
    rows = "".join(
        f'<tr><td class="who"><a href="{esc(path)}">{esc(a["name"])} v {esc(b["name"])}</a></td>'
        f'<td class="num">{n}</td>'
        f'<td class="num rating">{round(a["rating"])}</td>'
        f'<td class="num rating">{round(b["rating"])}</td></tr>'
        for a, b, n, path in ordered
    )

    body = f"""
<div class="profile">
  <h1>Head to head</h1>
  <p class="where">{len(ordered):,} fixtures between rated players who have met
    more than once</p>
</div>

<section>
  <p class="caveat">A single meeting says almost nothing, so pairs who have met
    once are left out. Sorted by the strength of the two players.
    Any other matchup can be run on the <a href="/calculator/">calculator</a>.</p>
  <div class="scroller"><table>
    <thead><tr><th>Fixture</th><th class="num">Met</th>
      <th class="num">Rating</th><th class="num">Rating</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
</section>
"""

    return shell(
        title=f"Pool head to head records - {len(ordered):,} fixtures | Ghost",
        description=(f"Head-to-head records for {len(ordered):,} pool fixtures between "
                     f"rated players who have met more than once. Every meeting, "
                     f"current ratings and a fair race."),
        body=body,
        path="/vs/",
        css_href=css_href,
        breadcrumb=breadcrumbs([("Board", "/"), ("Head to head", "")]),
    )


def calculator_page(players: list[dict], css_href: str = "/style.css",
                    index_href: str = "") -> str:
    # No inline player list. The dropdowns are filled from the shared index
    # after load, which keeps this page small and lets the index be cached once
    # for every tool that needs it.

    # Open on two players worth comparing. Sorted by rating alone, the top of
    # the list is whoever has the thinnest record, which is a poor first
    # impression of the tool.
    anchored = [p for p in players
                if p["games"] >= BOARD_MIN_GAMES and p["reach"] >= BOARD_MIN_REACH
                and p.get("deep", 0) >= BOARD_MIN_DEEP_GAMES
                and p.get("intl", 0) >= BOARD_MIN_INTL_GAMES]
    defaults = json.dumps([p["id"] for p in anchored[:2]])

    body = f"""
<div class="profile">
  <h1>Handicap calculator</h1>
  <p class="where">What is a fair race between two players?</p>
</div>

<section>
  <div class="matchup">
    <div class="picker">
      <select id="pa" aria-label="First player"><option>Loading...</option></select>
      <span class="vs">vs</span>
      <select id="pb" aria-label="Second player"><option>Loading...</option></select>
    </div>
    <div class="readout">
      <div class="side side-a"><span id="ra">-</span><small id="na">-</small></div>
      <div class="side side-b"><span id="rb">-</span><small id="nb">-</small></div>
    </div>
    <div class="wire"><div class="beads">
      <div class="group a" id="beadsA"></div><div class="group b" id="beadsB"></div>
    </div></div>
    <p class="verdict" id="verdict"></p>
    <p class="caveat" id="caveat"></p>
  </div>
</section>

<section>
  <div class="head"><h2>Reading the scale</h2>
    <p>What a rating gap buys you, per game.</p></div>
  <div class="scale" id="scale"></div>
</section>
"""
    script = f"""<script>
let P = [], byId = {{}};
const DEFAULTS = {defaults};
const $ = id => document.getElementById(id);

const gameWinProb = (a, b) => 1 / (1 + Math.pow(2, -(a - b) / {SCALE:.0f}));

function raceWinProb(p, n, m) {{
  let total = 0, c = 1;
  for (let k = 0; k < m; k++) {{
    if (k > 0) c = c * (n - 1 + k) / k;
    total += c * Math.pow(p, n) * Math.pow(1 - p, k);
  }}
  return total;
}}

function fairRace(hi, lo, raceA) {{
  const p = gameWinProb(hi, lo);
  let best = raceA, gap = Infinity;
  for (let m = 1; m <= raceA; m++) {{
    const d = Math.abs(raceWinProb(p, raceA, m) - 0.5);
    if (d < gap) {{ gap = d; best = m; }}
  }}
  return best;
}}

function beads(el, n) {{
  el.innerHTML = "";
  for (let i = 0; i < n; i++) {{
    const b = document.createElement("span");
    b.className = "bead";
    b.style.transitionDelay = (i * 22) + "ms";
    el.appendChild(b);
  }}
}}

function render() {{
  const a = byId[$("pa").value], b = byId[$("pb").value];
  if (!a || !b) return;
  $("ra").textContent = Math.round(a.rating);
  $("rb").textContent = Math.round(b.rating);
  $("na").textContent = a.name;
  $("nb").textContent = b.name;

  if (a.id === b.id) {{
    $("verdict").textContent = "Same player. Pick two.";
    beads($("beadsA"), 0); beads($("beadsB"), 0);
    $("caveat").textContent = "";
    return;
  }}

  const p = gameWinProb(a.rating, b.rating);
  const favA = a.rating >= b.rating;
  const hi = favA ? a : b, lo = favA ? b : a;
  const need = fairRace(hi.rating, lo.rating, 9);
  const even = raceWinProb(p, 9, 9);

  beads($("beadsA"), favA ? 9 : need);
  beads($("beadsB"), favA ? need : 9);

  $("verdict").innerHTML =
    `<b>${{hi.name}}</b> wins ${{(Math.max(p, 1 - p) * 100).toFixed(1)}}% of games. ` +
    `In a straight race to 9, ${{a.name}} takes it ${{(even * 100).toFixed(0)}}% of the time. ` +
    `A fair set is <b>${{hi.name}} to 9, ${{lo.name}} to ${{need}}</b>.`;

  const thin = Math.min(a.games, b.games) < 50;
  $("caveat").textContent = thin
    ? `Thin evidence: ${{a.games < b.games ? a.name : b.name}} has only ` +
      `${{Math.round(Math.min(a.games, b.games))}} weighted games behind that rating.`
    : "";
}}

function renderScale() {{
  const gaps = [0, 25, 50, 100, 150, 200, 300];
  $("scale").innerHTML = gaps.map(g => {{
    const p = gameWinProb(g, 0);
    return `<div class="scale-row">
      <span>${{g === 0 ? "level" : "+" + g + " pts"}}</span>
      <span class="bar"><i style="width:${{(p * 100).toFixed(1)}}%"></i></span>
      <span>${{(p * 100).toFixed(1)}}%</span>
    </div>`;
  }}).join("");
}}

renderScale();
fetch("{index_href}").then(r => r.json()).then(rows => {{
  P = rows.map(([id, name, cc, rating, games]) => ({{id, name, rating, games}}));
  byId = Object.fromEntries(P.map(p => [p.id, p]));
  const opts = P.map(p => `<option value="${{p.id}}">${{p.name}} - ${{Math.round(p.rating)}}</option>`).join("");
  $("pa").innerHTML = opts; $("pb").innerHTML = opts;
  if (DEFAULTS.length === 2) {{ $("pa").value = DEFAULTS[0]; $("pb").value = DEFAULTS[1]; }}
  else if (P.length > 1) {{ $("pa").value = P[0].id; $("pb").value = P[1].id; }}
  render();
}});
$("pa").addEventListener("change", render);
$("pb").addEventListener("change", render);
</script>"""

    return shell(
        title="Pool handicap calculator - fair race and game odds | Ghost",
        description=("Work out a fair race between any two pool players. Enter two "
                     "ratings and see the per-game odds, the race-to-9 odds, and the "
                     "handicap that makes the set even."),
        body=body,
        path="/calculator/",
        image="/og/calculator.png",
        css_href=css_href,
        scripts=script,
        breadcrumb=breadcrumbs([("Board", "/"), ("Calculator", "")]),
    )


def my_rating_page(players: list[dict], slugs: dict[int, str],
                   css_href: str = "/style.css", index_href: str = "") -> str:
    """Work out your own rating from matches against players we already rate.

    No account, no server. Opponent ratings are known and held fixed, which
    reduces the fit to a single unknown - the same maths the engine runs, solved
    for one person instead of four thousand.
    """
    # Opponent names come from the shared index after load, not inline.

    anchored = [p for p in players
                if p["games"] >= BOARD_MIN_GAMES and p["reach"] >= BOARD_MIN_REACH
                and p.get("deep", 0) >= BOARD_MIN_DEEP_GAMES
                and p.get("intl", 0) >= BOARD_MIN_INTL_GAMES]
    yardsticks = json.dumps(
        [{"n": p["name"], "r": round(p["rating"], 1)} for p in anchored[:3]],
        ensure_ascii=False, separators=(",", ":"))

    body = f"""
<div class="profile">
  <h1>What's your speed?</h1>
  <p class="where">Work out your own rating, on the same scale as the pros</p>
  <p class="bio">
    You are not in the list, and you do not need to be. List a few matches you
    have played &mdash; who you played and the final score &mdash; and the same
    calculation that rates everyone else works out where you would sit. Your
    opponent has to be someone already rated, because that is what anchors you.
  </p>
</div>

<section>
  <div class="matchup">
    <div class="entry-head">
      <span>Who you played</span>
      <span>Your score</span>
      <span></span>
      <span>Theirs</span>
      <span></span>
    </div>
    <div id="rows"></div>
    <button class="door" id="add" type="button">Add another match</button>

    <div id="verdict-wrap" hidden>
      <div class="readout">
        <div class="side side-a"><span id="myrating">-</span><small>your rating</small></div>
        <div class="side side-b"><span id="mygames">-</span><small>games entered</small></div>
      </div>
      <p class="verdict" id="myverdict"></p>
      <div class="games" id="yardsticks"></div>
      <p class="caveat" id="mycaveat"></p>
    </div>
    <p class="caveat" id="hint">Start typing an opponent's name &mdash; the box
      suggests players as you type &mdash; then put in the score.</p>
  </div>
</section>

<section>
  <div class="head"><h2>How this works</h2></div>
  <div class="prose">
    <p>
      Your opponents already have ratings built from thousands of tournament
      matches. Given those, working out where you sit is a single unknown: the
      rating that makes your results most likely. It is the same calculation the
      full engine runs, solved for one player instead of the whole field.
    </p>
    <p>
      That also means you need at least one opponent who is already rated. A
      result against someone nobody has measured says nothing about where either
      of you stands - which is the same reason a league has to connect to the
      wider game before its ratings mean anything outside it.
    </p>
    <p>
      Nothing you enter is stored or sent anywhere, and none of it affects the
      published board. It is a calculation that happens in your browser.
    </p>
  </div>
</section>

<datalist id="opponents"></datalist>
"""

    script = f"""<script>
let RATED = {{}};
const YARDSTICKS = {yardsticks};
const $ = id => document.getElementById(id);

const gameWinProb = (a, b) => 1 / (1 + Math.pow(2, -(a - b) / {SCALE:.0f}));

function raceWinProb(p, n, m) {{
  let total = 0, c = 1;
  for (let k = 0; k < m; k++) {{
    if (k > 0) c = c * (n - 1 + k) / k;
    total += c * Math.pow(p, n) * Math.pow(1 - p, k);
  }}
  return total;
}}

function fairRace(hi, lo, raceA) {{
  const p = gameWinProb(hi, lo);
  let best = raceA, gap = Infinity;
  for (let m = 1; m <= raceA; m++) {{
    const d = Math.abs(raceWinProb(p, raceA, m) - 0.5);
    if (d < gap) {{ gap = d; best = m; }}
  }}
  return best;
}}

// The same prior the full fit uses, so a clean sweep lands somewhere sensible
// instead of running off to infinity.
const PRIOR_GAMES = 12, PRIOR_RATING = 500;

function rateOne(results) {{
  const slope = R => {{
    let t = 0;
    for (const [opp, won, lost] of results) {{
      const p = gameWinProb(R, opp);
      t += won * (1 - p) - lost * p;
    }}
    const p0 = gameWinProb(R, PRIOR_RATING);
    t += (PRIOR_GAMES / 2) * (1 - p0) - (PRIOR_GAMES / 2) * p0;
    return t;
  }};
  let lo = 100, hi = 1000;
  if (slope(lo) <= 0) return lo;
  if (slope(hi) >= 0) return hi;
  for (let i = 0; i < 60 && hi - lo > 1e-4; i++) {{
    const mid = (lo + hi) / 2;
    if (slope(mid) > 0) lo = mid; else hi = mid;
  }}
  return (lo + hi) / 2;
}}

function parseOpponent(value) {{
  // The datalist offers "Name - 662"; accept a bare name too.
  const name = value.split("\\u2014")[0].trim();
  return RATED[name] ? {{ name, rating: RATED[name][0] }} : null;
}}

function addRow(focus) {{
  const row = document.createElement("div");
  row.className = "entry";
  row.innerHTML =
    '<input class="opp" list="opponents" placeholder="start typing a name" autocomplete="off">' +
    '<input class="mine" type="number" min="0" max="99" placeholder="0">' +
    '<span class="dash">&ndash;</span>' +
    '<input class="theirs" type="number" min="0" max="99" placeholder="0">' +
    '<button class="drop" type="button" aria-label="Remove this match">&times;</button>';
  $("rows").appendChild(row);
  row.querySelectorAll("input").forEach(i => i.addEventListener("input", recompute));
  row.querySelector(".drop").addEventListener("click", () => {{ row.remove(); recompute(); }});
  if (focus) row.querySelector(".opp").focus();
}}

function recompute() {{
  const results = [];
  let games = 0, unknown = 0;
  for (const row of $("rows").querySelectorAll(".entry")) {{
    const oppText = row.querySelector(".opp").value.trim();
    const mine = parseInt(row.querySelector(".mine").value, 10);
    const theirs = parseInt(row.querySelector(".theirs").value, 10);
    if (!oppText) continue;
    const opp = parseOpponent(oppText);
    if (!opp) {{ unknown++; continue; }}
    if (!Number.isFinite(mine) || !Number.isFinite(theirs)) continue;
    if (mine + theirs <= 0) continue;
    results.push([opp.rating, mine, theirs]);
    games += mine + theirs;
  }}

  if (!results.length) {{
    $("verdict-wrap").hidden = true;
    $("hint").hidden = false;
    $("hint").textContent = unknown
      ? "That opponent is not on the board yet, so there is nothing to measure you against."
      : "Pick an opponent and enter the score to see a rating.";
    return;
  }}

  const rating = rateOne(results);
  $("verdict-wrap").hidden = false;
  $("hint").hidden = true;
  $("myrating").textContent = Math.round(rating);
  $("mygames").textContent = games;

  const beat = YARDSTICKS.map(y => {{
    const p = gameWinProb(rating, y.r);
    const strong = rating >= y.r;
    const need = fairRace(strong ? rating : y.r, strong ? y.r : rating, 9);
    const line = strong
      ? `you to 9, ${{y.n}} to ${{need}}`
      : `${{y.n}} to 9, you to ${{need}}`;
    return `<div class="game"><span class="dt">${{Math.round(y.r)}}</span>` +
           `<span class="sc">${{(p * 100).toFixed(0)}}%</span>` +
           `<span class="ev">${{y.n}} &middot; fair set: ${{line}}</span></div>`;
  }}).join("");
  $("yardsticks").innerHTML = beat;

  $("myverdict").innerHTML =
    `On ${{games}} games against rated opposition you come out around ` +
    `<b>${{Math.round(rating)}}</b>. The percentages below are your chance of ` +
    `winning a single game against each of them.`;

  $("mycaveat").textContent = games < 50
    ? `This is provisional. ${{games}} games is a small sample - a rating settles ` +
      `down somewhere past a couple of hundred, and yours will move a lot before then.`
    : "Nothing here is stored or published; it does not affect the board.";
}}

addRow(false); addRow(false);
$("add").addEventListener("click", () => addRow(true));
fetch("{index_href}").then(r => r.json()).then(rows => {{
  RATED = Object.fromEntries(rows.map(([id, name, cc, rating, games]) => [name, [rating, games]]));
  document.getElementById("opponents").innerHTML =
    rows.map(([id, name, cc, rating]) => `<option value="${{name}} — ${{Math.round(rating)}}">`).join("");
  recompute();
}});
recompute();
</script>"""

    return shell(
        title="What's your pool rating? Work it out | Ghost",
        description=("Find your own pool rating. Enter matches you have played "
                     "against rated players and see where you stand, on the same "
                     "scale as the pros, with a fair race for any matchup."),
        body=body,
        path="/my-rating/",
        image="/og/my-rating.png",
        css_href=css_href,
        scripts=script,
        breadcrumb=breadcrumbs([("Board", "/"), ("Your rating", "")]),
    )


def vs_slug(a: dict, b: dict, slugs: dict[int, str]) -> str:
    return f"{slugs[a['id']]}-vs-{slugs[b['id']]}"


def vs_page(a: dict, b: dict, meetings: list, slugs: dict[int, str],
            css_href: str = "/style.css", image: str = "") -> str:
    """One fixture: who has beaten whom, and what a fair set looks like now."""
    a_wins = sum(1 for m in meetings if m["a"] > m["b"])
    b_wins = sum(1 for m in meetings if m["b"] > m["a"])
    a_games = sum(m["a"] for m in meetings)
    b_games = sum(m["b"] for m in meetings)

    ra, rb = a["rating"], b["rating"]
    p = game_win_prob(ra, rb)
    favourite, underdog = (a, b) if ra >= rb else (b, a)
    need = fair_race(max(ra, rb), min(ra, rb), 9)
    even = race_win_prob(p, 9, 9)

    rows = "".join(
        f'<div class="game"><span class="dt">{esc(m["date"])}</span>'
        f'<span class="sc {"w" if m["a"] > m["b"] else "l"}">{m["a"]}&ndash;{m["b"]}</span>'
        f'<span class="ev">{esc(m["event"])}</span></div>'
        for m in meetings
    )

    if a_wins == b_wins:
        lead = f"They are level at {a_wins}&ndash;{b_wins}"
    else:
        leader = a if a_wins > b_wins else b
        lead = (f"{esc(leader['name'])} leads "
                f"{max(a_wins, b_wins)}&ndash;{min(a_wins, b_wins)}")

    body = f"""
<div class="profile">
  <h1>{esc(a["name"])} v {esc(b["name"])}</h1>
  <p class="where">Head to head, from {len(meetings)} meetings on record</p>

  <div class="stats">
    <div class="stat hero-stat"><b>{a_wins}&ndash;{b_wins}</b><span>matches</span></div>
    <div class="stat"><b>{a_games}&ndash;{b_games}</b><span>games</span></div>
    <div class="stat"><b>{round(ra)}</b><span>
      <a href="/player/{slugs[a["id"]]}/">{esc(a["name"])}</a></span></div>
    <div class="stat"><b>{round(rb)}</b><span>
      <a href="/player/{slugs[b["id"]]}/">{esc(b["name"])}</a></span></div>
  </div>
  <p class="bestwin">{lead} across {len(meetings)} meetings, and
    {a_games + b_games} racks between them.</p>
</div>

<section>
  <div class="head"><h2>Every meeting</h2>
    <p>Most recent first, scores from {esc(a["name"])}'s side.</p></div>
  <div class="games">{rows}</div>
</section>

<section>
  <div class="head"><h2>If they played today</h2></div>
  <div class="prose">
    <p>
      On current ratings {esc(favourite["name"])} wins
      <b>{max(p, 1 - p) * 100:.1f}%</b> of individual games. Over a straight race
      to 9 that compounds to about <b>{max(even, 1 - even) * 100:.0f}%</b> of sets.
    </p>
    <p>
      A fair set would be <b>{esc(favourite["name"])} to 9,
      {esc(underdog["name"])} to {need}</b>. Try other matchups on the
      <a href="/calculator/">calculator</a>.
    </p>
  </div>
</section>
"""

    title = (f"{a['name']} v {b['name']} - head to head record | Ghost")
    description = (
        f"{a['name']} and {b['name']} have met {len(meetings)} times. "
        f"{a['name']} {a_wins}, {b['name']} {b_wins}, with {a_games + b_games} "
        f"racks played. Full results, current ratings and a fair race.")

    return shell(
        title=title,
        description=description,
        body=body,
        path=f"/vs/{vs_slug(a, b, slugs)}/",
        css_href=css_href,
        image=image,
        breadcrumb=breadcrumbs([("Board", "/"), ("Head to head", "/vs/"),
                                (f"{a['name']} v {b['name']}", "")]),
    )


def how_it_works_page(stats: dict, css_href: str = "/style.css") -> str:
    body = f"""
<div class="profile">
  <h1>How it works</h1>
  <p class="where">The whole method, with nothing hidden</p>
</div>

<section>
  <div class="prose">
    <h2>The scale</h2>
    <p>
      Every player has a hidden strength. The chance one wins a single game
      against another is their strength divided by the sum of both - the
      Bradley-Terry model. Ratings are the logarithm of that strength, scaled so
      that <b>100 rating points means 2:1 odds in a game</b>. A 100-point
      favourite wins two games in three; a 200-point favourite wins four in five.
    </p>

    <h2>Where the numbers come from</h2>
    <p>
      Ghost reads finished tournament results - {stats["matches"]:,} matches
      across {stats["events"]:,} events, {stats["games"]:,} individual games.
      A match score is game-level data: a 9&ndash;5 win is nine games won and
      five lost. Fitting means finding the set of ratings that makes everything
      that actually happened as likely as possible.
    </p>

    <h2>Recent games count more</h2>
    <p>
      Games lose weight on a three-year half-life. A game from three years ago
      counts half, six years ago a quarter, and so on. Nothing ever fully
      expires, because an old result may be the only thing anchoring a
      rarely-seen opponent.
    </p>

    <h2>What is left out</h2>
    <p>
      Handicap events are excluded. The model assumes every recorded game is an
      honest trial of who wins a rack, and handicap formats spot games rather
      than playing them. Pyramid, snooker, blackball and straight pool are also
      excluded - a 100-point straight pool run is not a rack of nine-ball.
    </p>

    <h2>How much to trust a rating</h2>
    <p>
      <b>Games</b> is the time-weighted count behind a rating. Under
      {ESTABLISHED_ROBUSTNESS:.0f} it is provisional and moves quickly.
    </p>
    <p>
      <b>Reach</b> counts how many countries a player's opponents come from. It
      is useful but easily misread, and we learned that the hard way: a weekly
      tournament in a city like Amsterdam draws forty nationalities without
      anyone leaving the room, so players who had beaten nobody outside their own
      club were scoring higher on reach than world champions.
    </p>
    <p>
      <b>Depth</b> is the share of a player's games in races to
      {db.SERIOUS_RACE} or longer. Serious competition is played over long races;
      club nights are races to three, where one fluke rack is a third of the
      match. It is a blunter signal than reach and a far harder one to fake,
      because it describes the event rather than who happened to turn up.
    </p>
    <p>
      The board therefore asks for a third of a player's games to come from long races. That is measured rather than picked: club records top out near 18% and professionals start near 47%, so the line goes in the gap. That is a
      judgement, not a law of nature - a genuinely excellent player who only
      plays short formats is excluded, and the full list is one click away. But
      the claim "these are the best" needs them to have been tested, and this is
      the most honest test the data supports.
    </p>

    <h2>Does it actually predict anything</h2>
    <p>
      Fitted on matches up to a cutoff date and tested on matches played after
      it, Ghost picks the winner about 68% of the time among players with a real
      record, and its stated probabilities land close to the truth: when it says
      70%, the favourite wins about 70%. The per-game edge over a coin flip is
      small, and honestly so - one game of nine-ball between two tournament
      players really is close to a coin flip. The signal is in the race, not the
      rack.
    </p>

    <h2>Not FargoRate</h2>
    <p>
      Ghost is an independent implementation built from public tournament
      results. It takes no data from FargoRate and is not affiliated with them.
      The 100-points-is-2:1 convention is shared deliberately, so the numbers
      mean something to people who already know the sport.
    </p>
  </div>
</section>
"""
    return shell(
        title="How Ghost pool ratings work - the method in full | Ghost",
        description=("How Ghost rates pool players: a Bradley-Terry model fitted to "
                     "game-level tournament results, with a three-year decay half-life, "
                     "handicap events excluded, and its accuracy measured out of sample."),
        body=body,
        path="/how-it-works/",
        css_href=css_href,
        breadcrumb=breadcrumbs([("Board", "/"), ("How it works", "")]),
    )


def not_found_page(css_href: str = "/style.css") -> str:
    """The page Firebase serves for a URL that is not there.

    Pages do legitimately disappear: a head-to-head is only published while both
    players clear the board's gates, and tightening those gates in July stranded
    a few dozen URLs that search engines had already indexed. A 404 is the honest
    answer for those, and firebase.json deliberately refuses an SPA rewrite that
    would turn them into soft 404s. What is not honest is Firebase's stock page,
    which carries none of the site and offers no way back into it.
    """
    body = """
<div class="profile">
  <h1>No page here</h1>
  <p class="where">The URL is wrong, or what it pointed at has gone</p>
  <div class="card">
    <p>
      Head-to-head pages come and go. Ghost publishes one only while both players
      clear the bar for the board, so a fixture that was here last month may not
      be now. Player pages last as long as the player is in the archive.
    </p>
    <p>
      <a href="/players/">Every rated player</a> is the place to start if you were
      looking for someone. <a href="/vs/">Head to head</a> lists the fixtures that
      currently have a page, and the <a href="/calculator/">calculator</a> will
      give you the odds for any two players whether or not they have ever met.
    </p>
    <p><a href="/">Back to the board</a>.</p>
  </div>
</div>
"""
    return shell(
        title="No page here | Ghost",
        description="That page is not on Ghost. Find any rated pool player, "
                    "the head-to-head records, or work out the odds for any matchup.",
        body=body,
        path="/404.html",
        css_href=css_href,
    )


def sitemap(paths: list[str], lastmod: str, dates: dict | None = None) -> str:
    """Per-URL dates where we know them.

    Stamping every page with today is a claim Google can check and will stop
    believing. A player page genuinely changed when that player last played.
    """
    dates = dates or {}
    urls = "".join(
        f"<url><loc>{theme.BASE_URL}{p}</loc>"
        f"<lastmod>{dates.get(p, lastmod)}</lastmod></url>"
        for p in paths
    )
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{urls}</urlset>")


def build(conn: sqlite3.Connection, out: Path, *, limit: int = 4000,
          base_url: str | None = None, analytics: str = "",
          verification: str = "") -> dict:
    """Emit the whole site. Returns a summary of what was written."""
    if base_url:
        theme.set_base_url(base_url)
    theme.set_analytics(analytics)
    theme.set_verification(verification)
    out.mkdir(parents=True, exist_ok=True)
    data = collect(conn, min_robustness=MIN_GAMES_FOR_PAGE, limit=limit)
    players = data["players"]
    slugs, shared_names = assign_slugs(players)
    today = datetime.now(timezone.utc).date().isoformat()

    # Content-hashed filename. A fixed name forces a choice between caching the
    # stylesheet and shipping changes promptly: a short max-age wastes requests,
    # a long one means visitors see stale styling after every deploy. Hashing the
    # name removes the choice - the URL changes only when the bytes do, so it can
    # be cached forever and still update instantly.
    # The notable players the guides reference: same bar as the board.
    eligible_sorted = [p for p in players
                       if p["games"] >= BOARD_MIN_GAMES and p["reach"] >= BOARD_MIN_REACH
                       and p.get("deep", 0) >= BOARD_MIN_DEEP_GAMES
                       and p.get("intl", 0) >= BOARD_MIN_INTL_GAMES]

    digest = hashlib.sha256(CSS.encode("utf-8")).hexdigest()[:10]
    css_name = f"style.{digest}.css"
    (out / css_name).write_text(CSS, encoding="utf-8")
    css_href = f"/{css_name}"

    # One shared player index rather than a copy embedded in every page that
    # needs one. The board, the calculator and the rating tool each carried
    # their own inline list: 701 KB, 402 KB and 175 KB of the same data, none of
    # it cacheable between pages. As a hashed file it is fetched once and reused
    # everywhere, and a visitor who never opens those tools never downloads it.
    index_payload = json.dumps(
        [[p["id"], p["name"], p["cc"], round(p["rating"], 1), round(p["games"]),
          slugs[p["id"]]] for p in players],
        ensure_ascii=False, separators=(",", ":"))
    index_digest = hashlib.sha256(index_payload.encode("utf-8")).hexdigest()[:10]
    index_name = f"players.{index_digest}.json"
    (out / index_name).write_text(index_payload, encoding="utf-8")
    index_href = f"/{index_name}"

    # Flags are fetched once and cached outside the output directory, so a
    # rebuild costs nothing and an offline build still works.
    flag_report = flags.fetch_flags(
        [p.get("country") for p in players if p.get("country")],
        out / "flags",
        Path(__file__).resolve().parents[1] / ".flagcache",
    )

    written = ["/", "/players/", "/calculator/", "/my-rating/", "/how-it-works/",
               "/what-is-a-good-pool-rating/", "/handicap-chart/",
               "/vs-fargorate/", "/simulator/", "/vs/"]

    def put(path: str, content: str) -> None:
        target = out / path.strip("/") / "index.html" if path != "/" else out / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    # Every share image this build drew. The cleaner used to keep whatever PNGs
    # it found, so a player leaving the notable eighty, or a fixture losing its
    # page, left a card behind to be deployed forever.
    cards: set[Path] = set()

    def share_card(path: Path, **kw) -> str:
        """Render a share image, remember it, and return its site-root URL.

        Not named `card`: the head-to-head loop below binds that to a string.
        """
        social.render(path, **kw)
        cards.add(path.resolve())
        return "/" + path.relative_to(out).as_posix()

    # File every player under a letter before anything is written, so the A-Z
    # strip on each page knows which letters actually lead somewhere.
    by_letter: dict[str, list[dict]] = {}
    for p in players:
        by_letter.setdefault(file_letter(p["name"]), []).append(p)
    present = set(by_letter)

    put("/", board_page(data, slugs, css_href))
    put("/players/", players_index(players, slugs, css_href, index_href, present))
    for letter, group in by_letter.items():
        path = f"/players/{letter}/"
        put(path, letter_page(letter, group, slugs, present, css_href))
        written.append(path)
    put("/calculator/", calculator_page(players, css_href, index_href))
    put("/my-rating/", my_rating_page(players, slugs, css_href, index_href))
    put("/how-it-works/", how_it_works_page(data["stats"], css_href))
    put("/what-is-a-good-pool-rating/",
        guides.good_rating_page(players, eligible_sorted, css_href,
                                "/og/good-rating.png"))
    put("/handicap-chart/",
        guides.handicap_chart_page(css_href, "/og/handicap.png"))
    put("/simulator/",
        simulator.simulator_page(eligible_sorted, slugs, css_href,
                                 index_href, "/og/simulator.png"))
    put("/vs-fargorate/",
        guides.comparison_page(data["stats"], players, css_href,
                               "/og/compared.png"))

    # The players worth their own share card. Rendering 2,400 would be minutes
    # of build time and 180 MB for pages nobody posts; these eighty are the ones
    # that get passed around, and they are also the names people search.
    notable_ids = {p['id'] for p in eligible_sorted[:80]}

    def player_card(p: dict) -> str:
        """Path to this player's share image, rendering it if they warrant one."""
        if p["id"] not in notable_ids:
            return "/og/players.png"
        slug = slugs[p["id"]]
        country = p.get("country") or ""
        return share_card(
            out / "og" / "player" / f"{slug}.png",
            headline=p["name"],
            sub=(f"{country} · " if country else "")
                + f"{round(p['games']):,} weighted games",
            stat=str(round(p["rating"])), stat_label="Ghost rating")

    for p in players:
        path = f"/player/{slugs[p['id']]}/"
        put(path, player_page(p, slugs, today, css_href,
                              shared_name=p['id'] in shared_names,
                              image=player_card(p)))
        written.append(path)

    # Head-to-head pages, for pairs who have actually met more than once.
    # Every pair that has ever met would be 31,744 pages, most of them a single
    # result - thin, formulaic, and exactly what a search engine penalises. A
    # repeated fixture between two measured players is a different thing: it has
    # a record, a trend and an argument attached.
    eligible = {p["id"]: p for p in players
                if p["games"] >= BOARD_MIN_GAMES and p["reach"] >= BOARD_MIN_REACH
                and p.get("deep", 0) >= BOARD_MIN_DEEP_GAMES
                and p.get("intl", 0) >= BOARD_MIN_INTL_GAMES}
    fixtures = db.head_to_head(conn, set(eligible), min_meetings=2)

    rivals: dict[int, list] = {}
    vs_entries: list[tuple] = []
    for (lo, hi), meetings in fixtures.items():
        a, b = eligible[lo], eligible[hi]
        slug = vs_slug(a, b, slugs)
        path = f"/vs/{slug}/"

        # A share card, but only for fixtures anyone would post. Rendering all
        # 3,000 would be minutes of build time and 200 MB for pages nobody
        # shares; the notable ones are the ones that travel.
        card = ""
        if a["id"] in notable_ids and b["id"] in notable_ids:
            aw = sum(1 for m in meetings if m["a"] > m["b"])
            bw = sum(1 for m in meetings if m["b"] > m["a"])
            # Not hi/lo - those name the pair's player ids in this loop, and
            # rebinding them here silently broke the rivalry links.
            stronger, weaker = (a, b) if a["rating"] >= b["rating"] else (b, a)
            need = fair_race(max(a["rating"], b["rating"]),
                             min(a["rating"], b["rating"]), 9)
            pg = game_win_prob(a["rating"], b["rating"])
            vs_card = out / "og" / "vs" / f"{slug}.png"
            cards.add(vs_card.resolve())
            social.render_matchup(
                vs_card,
                a_name=a["name"], a_rating=round(a["rating"]),
                b_name=b["name"], b_rating=round(b["rating"]),
                a_wins=aw, b_wins=bw, meetings=len(meetings),
                fair=f"{stronger['name'].split()[-1]} to 9, "
                     f"{weaker['name'].split()[-1]} to {need}",
                per_game=f"{max(pg, 1 - pg) * 100:.0f}% per rack to "
                         f"{stronger['name'].split()[-1]}")
            card = f"/og/vs/{slug}.png"

        put(path, vs_page(a, b, meetings, slugs, css_href, card))
        written.append(path)
        vs_entries.append((a, b, len(meetings), path))
        rivals.setdefault(lo, []).append((len(meetings), b, path))
        rivals.setdefault(hi, []).append((len(meetings), a, path))

    put("/vs/", vs_index(vs_entries, css_href))

    # Rewrite the player pages that have fixtures, so the new pages are reachable
    # by a crawler rather than only from the sitemap.
    for pid, entries in rivals.items():
        entries.sort(key=lambda e: -e[0])
        p_obj = eligible[pid]
        put(f"/player/{slugs[pid]}/",
            player_page(p_obj, slugs, today, css_href,
                        shared_name=pid in shared_names,
                        rivals=entries[:8],
                        # The card was rendered on the first pass; naming it
                        # again keeps this rewrite from dropping it.
                        image=player_card(p_obj)))

    # Share images for the fixed pages. Players get theirs in player_card, which
    # draws only the notable eighty; everyone else falls back to players.png.
    share_card(out / "og" / "home.png",
                  headline="Every pool player, rated",
                  sub=f"{len(players):,} players from real tournament results",
                  stat=str(round(max(p["rating"] for p in eligible.values())))
                  if eligible else "",
                  stat_label="top rating")
    share_card(out / "og" / "calculator.png",
                  headline="What is a fair race?",
                  sub="Any two players, the odds, and the handicap that evens it up")
    share_card(out / "og" / "my-rating.png",
                  headline="What's your speed?",
                  sub="Work out your own rating on the same scale as the pros")
    share_card(out / "og" / "good-rating.png",
                  headline="What is a good pool rating?",
                  sub="The real spread across every rated player",
                  stat=str(round(sorted(p["rating"] for p in players)[len(players)//2])),
                  stat_label="the middle")
    share_card(out / "og" / "handicap.png",
                  headline="Pool handicap chart",
                  sub="What race to give, for any gap in rating")
    share_card(out / "og" / "simulator.png",
                  headline="Who actually wins?",
                  sub="Ten thousand tournaments, played rack by rack",
                  stat="10,000", stat_label="brackets")
    share_card(out / "og" / "compared.png",
                  headline="Ghost and FargoRate",
                  sub="How two pool rating systems differ, without the sales pitch")
    share_card(out / "og" / "players.png",
                  headline="Find a player",
                  sub=f"Search {len(players):,} rated players",
                  stat=f"{len(players):,}", stat_label="rated")

    # A player page changed when that player last played, not when we happened
    # to rebuild.
    page_dates = {}
    for p in players:
        last = (p.get("career") or {}).get("last_seen") or ""
        if last:
            page_dates[f"/player/{slugs[p['id']]}/"] = last[:10]

    (out / "sitemap.xml").write_text(
        sitemap(written, today, page_dates), encoding="utf-8")
    (out / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {theme.BASE_URL}/sitemap.xml\n", encoding="utf-8")
    (out / "data.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    # Firebase serves this for any miss, with a real 404 status. Deliberately
    # not in `written`: a 404 does not belong in the sitemap.
    (out / "404.html").write_text(not_found_page(css_href), encoding="utf-8")

    # Remove anything left over from a previous build. Renaming a player -
    # which happens whenever a second person turns up with the same name and
    # both slugs gain an id - would otherwise strand the old page on disk, and
    # it would still be deployed, still carry a canonical URL, and still say
    # something out of date.
    keep = {(out / "sitemap.xml").resolve(), (out / "robots.txt").resolve(),
            (out / "data.json").resolve(), (out / "404.html").resolve(),
            (out / css_name).resolve(), (out / index_name).resolve()}
    keep |= {(out / p.strip("/") / "index.html").resolve() if p != "/"
             else (out / "index.html").resolve() for p in written}
    keep |= {f.resolve() for f in (out / "flags").glob("*.svg")}
    keep |= cards

    removed = 0
    for f in out.rglob("*"):
        if f.is_file() and f.resolve() not in keep:
            f.unlink()
            removed += 1
    for d in sorted((d for d in out.rglob("*") if d.is_dir()),
                    key=lambda d: len(d.parts), reverse=True):
        if not any(d.iterdir()):
            d.rmdir()

    total_bytes = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    return {
        "pages": len(written),
        "stale_removed": removed,
        "players": len(players),
        "bytes": total_bytes,
        "out": out,
    }


BOARD_MIN_GAMES = 100
BOARD_MIN_REACH = 5
# Ranking someone as one of the best requires that they have been tested in
# serious competition, not that they are hard to beat on a club night.
#
# 0.35 is measured, not chosen. The club records that caused this top out
# around 18% long races; the professionals bottom out around 47%. That leaves
# an empty band between them, and the threshold belongs in the middle of it.
# At 0.5 it sat on top of the professionals instead, excluding Joshua Filler,
# Shane Van Boening and David Alcaide from a board claiming to rank the best.
BOARD_MIN_DEEP_GAMES = 100
BOARD_MIN_DEEP_SHARE = 0.35
# Games in genuinely international events - see db.international_games.
BOARD_MIN_INTL_GAMES = 60


def board_page(data: dict, slugs: dict[int, str], css_href: str = "/style.css") -> str:
    """The front page: the top of the board, statically rendered so it indexes.

    The same floors the interactive build applies. Without them the top of the
    board fills with players who are excellent at home and barely measured
    against anyone else - a fifty-game record from a two-country circuit will
    out-rank a world champion by variance alone, and it is the most prominent
    thing on the site.
    """
    players = data["players"]
    eligible = [p for p in players
                if p["games"] >= BOARD_MIN_GAMES and p["reach"] >= BOARD_MIN_REACH
                and p.get("deep", 0) >= BOARD_MIN_DEEP_GAMES
                and p.get("intl", 0) >= BOARD_MIN_INTL_GAMES]
    held_back = len(players) - len(eligible)
    top = eligible[:100]
    s = data["stats"]

    rows = "".join(
        f'<tr class="{"penned" if p.get("local", 0) >= 0.85 else ""}">'
        f'<td class="rank {"top" if i <= 3 else ""}">{i:02d}</td>'
        f'<td class="who"><a href="/player/{slugs[p["id"]]}/">{esc(p["name"])}</a></td>'
        f'<td class="cc">{flag(p.get("country"))}{esc(p["cc"])}</td>'
        f'<td class="num rating">{round(p["rating"])}'
        f'{"<span class=\"dot\"></span>" if p["est"] else ""}</td>'
        f'<td class="num">{round(p["games"])}</td>'
        f'<td class="num">{p["events"]}</td>'
        f'<td class="num reach">{p["reach"]}</td></tr>'
        for i, p in enumerate(top, 1)
    )

    # Concrete anchors beat an abstract explanation. A player who sees "the best
    # here is a 670, a regular is around 520" understands the scale immediately;
    # "100 points is 2:1 odds" is page-two material and reads as maths homework.
    #
    # `best` comes from the board actually on screen, not from every rated
    # player. Quoting a number the reader cannot find in the table below reads
    # as an error, and here it would be quoting someone the filter removed.
    best = round(top[0]["rating"]) if top else 0
    ordered = sorted(p["rating"] for p in players)
    typical = round(ordered[len(ordered) // 2] / 10) * 10

    # The top five, rendered beside the pitch. Showing the thing beats describing
    # it, and it fills a hero that was otherwise half empty.
    peek = "".join(
        f'<a class="peek-row" href="/player/{slugs[p["id"]]}/">'
        f'<span class="peek-rank">{i}</span>'
        f'<span class="peek-name">{esc(p["name"])}</span>'
        f'<span class="peek-cc">{flag(p.get("country"), lazy=False)}{esc(p["cc"])}</span>'
        f'<span class="peek-rating">{round(p["rating"])}</span></a>'
        for i, p in enumerate(top[:5], 1)
    )

    body = f"""
<div class="hero">
  <div class="hero-text">
    <h1>Every pool player,<br><em>rated</em></h1>
    <p class="lede">
      {s["matches"]:,} real tournament matches turned into one number per player.
      Look anyone up, compare any two, and work out a fair race.
    </p>
    <p class="lede">
      The rating is a player's <b>speed</b>. The best here is a <b>{best}</b>.
      A solid tournament regular is around <b>{typical}</b>. What matters is the
      gap: <b>100 points means the better player wins about two games in three</b>.
    </p>
    <div class="doors">
      <a class="door primary" href="/calculator/">Get a fair race</a>
      <a class="door" href="/players/">Look up a player</a>
      <a class="door" href="/vs/">Head to head</a>
      <a class="door" href="#board">See the board</a>
    </div>
  </div>

  <aside class="peek" aria-label="Top rated players">
    <p class="peek-head">Top of the board</p>
    {peek}
    <a class="peek-more" href="#board">All {len(top)} ranked &rarr;</a>
  </aside>
</div>

<div class="tally">
  <div><b>{s["players"]:,}</b><span>players</span></div>
  <div><b>{s["matches"]:,}</b><span>matches</span></div>
  <div><b>{s["games"]:,}</b><span>games</span></div>
  <div><b>{s["events"]:,}</b><span>events</span></div>
</div>

<section>
  <div class="head" id="board"><h2>The board</h2>
    <p>The {len(top)} best players measured against the wider field.
       <a href="/players/">All {len(players):,} rated</a>.</p></div>
  <div class="scroller"><table>
    <thead><tr><th>#</th><th>Player</th><th></th>
      <th class="num">Rating</th><th class="num">Games</th>
      <th class="num">Events</th><th class="num">Reach</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <p class="caveat">
    A dot marks an established rating - {ESTABLISHED_ROBUSTNESS:.0f} weighted games
    or more. This board shows players who have been tested in serious
    competition: at least {BOARD_MIN_GAMES} weighted games, opponents spanning
    {BOARD_MIN_REACH} countries, and a third of their play in races to
    {db.SERIOUS_RACE} or longer. {held_back:,} rated players fall outside that -
    many are strong, but a record built on races to three at a club night cannot
    say who is best in the world. <a href="/players/">See all {len(players):,}</a>,
    or <a href="/how-it-works/">how this is decided</a>.
  </p>
</section>

<section>
  <div class="head"><h2>Settle an argument</h2>
    <p>Any two players, a fair race, and the odds behind it.</p></div>
  <p class="lede" style="margin-bottom:1rem">
    Work out what race two players should give each other on the
    <a href="/calculator/">handicap calculator</a>, or read
    <a href="/how-it-works/">how the ratings are built</a>.
  </p>
</section>
"""
    return shell(
        title="Ghost - open pool ratings and handicap calculator",
        description=(f"Open pool ratings from {s['matches']:,} real tournament matches. "
                     f"Player ratings, fair-race handicaps, and head-to-head odds - "
                     f"free, and the whole method is published."),
        body=body,
        path="/",
        image="/og/home.png",
        css_href=css_href,
    )
