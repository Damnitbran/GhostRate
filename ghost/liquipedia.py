"""Elite events from Liquipedia, the second source the board needed.

CueScore is where regional pool publishes, and it is why the archive can rank
the Dutch tour to two decimal places while the players who actually win world
championships have fifty matches between them. Matchroom used CueScore for one
season, 2022, and then left. Since then the US Open, the World Pool
Championship, the UK, European and Hanoi Opens, Premier League Pool and the
Mosconi Cup have been published nowhere machine readable - except on
Liquipedia, whose editors type every bracket into a MediaWiki template:

    {{Match
        |opponent1={{SoloOpponent|Fedor Gorst|flag=us|score=9}}
        |opponent2={{SoloOpponent|Sam Henderson|flag=us|score=3}}
        |finished=true
        |date=July 21, 2025 - 19:30 {{Abbr/AST}}
    }}

That is a match record with everything the model wants: two names, a
nationality each, a race score, a date. This module pulls every such match on
the wiki into the archive under the same schema as CueScore's.

Two things make it more than a parser.

Identity. CueScore hands us a stable player id, which is why name matching was
never a problem before. Liquipedia hands us a name. So each name is resolved
against the archive once, the decision is written down in `player_aliases`, and
after that the person is one person whichever source a match came from. The
rules are deliberately conservative: a name matches only if exactly one
CueScore player carries it and their countries do not disagree. Anyone else
becomes a new player with a negative id, which is how the rest of the code can
tell the two sources apart without a column.

Politeness. Liquipedia's API terms ask for gzip, a contact address in the
user agent, one request every two seconds, and caching. So wikitext is fetched
in batches of fifty through `prop=revisions` (the cheap endpoint; `parse` is
limited to one call per thirty seconds and never used) and only when a page's
revision id has changed since the last run. A steady-state nightly is a dozen
requests for the revision ids and none for content.

Liquipedia content is CC-BY-SA 3.0. The site footer credits it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from . import db
from .flags import FLAG_CODE

API = "https://liquipedia.net/lab/api.php"
PAGE_URL = "https://liquipedia.net/lab/"
USER_AGENT = "GhostRating/1.0 (https://ghostrating.com; brandonwillistcw@gmail.com)"
PREFIX = "Billiards/"
SOURCE = "liquipedia"

# What the wiki calls the game, and what CueScore calls it. Anything not here
# (snooker, English billiards, carom) is skipped at import: the rating ignores
# those disciplines anyway, and a snooker world champion with no pool record
# should not get a player page.
MODES = {
    "9-ball": "9-Ball", "9 ball": "9-Ball", "nine-ball": "9-Ball",
    "10-ball": "10-Ball", "10 ball": "10-Ball", "ten-ball": "10-Ball",
    "8-ball": "8-Ball", "8 ball": "8-Ball", "eight-ball": "8-Ball",
    "one pocket": "Onepocket", "one-pocket": "Onepocket",
    "straight pool": "Straightpool", "14.1": "Straightpool",
    "heyball": "Heyball", "chinese 8-ball": "Heyball", "chinese eight-ball": "Heyball",
    "bank pool": "Bank Pool", "pool": "9-Ball",
}

# Liquipedia flag codes to CueScore's country names. FLAG_CODE goes the other
# way and is inverted below; these are the codes it cannot recover from because
# the wiki spells them differently or several names share one code.
FLAG_OVERRIDES = {
    "uk": "United Kingdom", "gb": "United Kingdom", "england": "England",
    "uken": "England", "scotland": "Scotland", "uksc": "Scotland",
    "wales": "Wales", "ukwa": "Wales", "northern ireland": "Northern Ireland",
    "ukni": "Northern Ireland", "tw": "Chinese Taipei", "kr": "South Korea",
    "ain": None, "neutral": None, "world": None, "asia": None, "europe": None,
    "unknown": None, "": None,
}

# Countries whose disagreement with a flag means nothing: the neutral entries
# are a status, and the home nations share a passport with the UK.
UK_FAMILY = {"United Kingdom", "England", "Scotland", "Wales", "Northern Ireland"}
NEUTRAL = {c for c, code in FLAG_CODE.items() if code is None}


# --- client ----------------------------------------------------------------


class Client:
    def __init__(self, *, delay: float = 2.0, verbose: bool = True):
        self.delay = delay
        self.verbose = verbose
        self._last = 0.0
        self.requests = 0

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    def get(self, params: dict) -> dict:
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        url = API + "?" + urllib.parse.urlencode({**params, "format": "json"})
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                self._last = time.monotonic()
                self.requests += 1
                return json.loads(raw)
            except Exception as exc:  # noqa: BLE001 - retried, then raised
                self._last = time.monotonic()
                if attempt == 2:
                    raise
                self._log(f"  liquipedia: {exc}; retrying")
                time.sleep(self.delay * (2 ** attempt))
        raise RuntimeError("unreachable")

    def pages(self, prefix: str = PREFIX) -> list[str]:
        """Every page title under the prefix, following continuation."""
        titles, cont = [], {}
        while True:
            data = self.get({"action": "query", "list": "allpages",
                             "apprefix": prefix, "aplimit": "500", **cont})
            titles += [p["title"] for p in data["query"]["allpages"]]
            cont = data.get("continue")
            if not cont:
                return titles

    def revisions(self, titles: list[str], *, content: bool) -> dict[str, dict]:
        """{title: {"revid": int, "text": str|None}} for up to fifty titles."""
        props = "ids|content" if content else "ids"
        data = self.get({"action": "query", "prop": "revisions", "rvprop": props,
                         "rvslots": "main", "titles": "|".join(titles)})
        out = {}
        for page in data["query"]["pages"].values():
            revs = page.get("revisions")
            if not revs:
                continue
            slot = revs[0].get("slots", {}).get("main", {})
            out[page["title"]] = {"revid": revs[0]["revid"],
                                  "text": slot.get("*") or slot.get("content")}
        return out


# --- parsing ---------------------------------------------------------------


def _template_end(text: str, start: int) -> int:
    """Index just past the `}}` that closes the template opening at `start`."""
    depth, i = 0, start
    while i < len(text) - 1:
        pair = text[i:i + 2]
        if pair == "{{":
            depth += 1
            i += 2
        elif pair == "}}":
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return len(text)


def _templates(text: str, name: str) -> list[tuple[int, str]]:
    """Every top-level-ish `{{name ...}}` block, with its start offset."""
    out, i = [], 0
    needle = "{{" + name
    while True:
        i = text.find(needle, i)
        if i < 0:
            return out
        after = text[i + len(needle):i + len(needle) + 1]
        if after and after not in "|\n }":
            i += len(needle)
            continue
        end = _template_end(text, i)
        out.append((i, text[i:end]))
        i = end


def _params(block: str) -> tuple[list[str], dict[str, str]]:
    """Split a template body into positional and named parameters.

    Nested templates are kept intact, which is what lets the caller read
    `|opponent1={{SoloOpponent|...}}` as one value.
    """
    inner = block[2:-2]
    parts, depth, cur = [], 0, []
    for ch in inner:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    positional, named = [], {}
    for p in parts[1:]:
        if "=" in p and p.split("=", 1)[0].strip().replace("_", "").isalnum():
            k, v = p.split("=", 1)
            named[k.strip().lower()] = v.strip()
        else:
            positional.append(p.strip())
    return positional, named


def _opponent(value: str) -> dict | None:
    if "{{SoloOpponent" not in value:
        return None
    positional, named = _params(value.strip())
    name = re.sub(r"\s+", " ", positional[0]).strip() if positional else ""
    name = re.sub(r"\[\[([^|\]]*\|)?([^\]]*)\]\]", r"\2", name)
    if not name or name.lower() in {"tbd", "bye", "tba"}:
        return None
    score = named.get("score", "")
    try:
        score_n = int(score)
    except ValueError:
        return None  # W, FF, - : a walkover or a match never played
    return {"name": name, "flag": named.get("flag", "").strip().lower(),
            "score": score_n}


MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}


def _date(value: str | None) -> str | None:
    """'July 21, 2025 - 19:30 {{Abbr/AST}}' to an ISO timestamp.

    The zone is dropped: the model weighs matches by age in days, and being
    a few hours out is noise against a half-life measured in years.
    """
    if not value:
        return None
    m = re.search(r"([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})(?:\s*-\s*(\d{1,2}):(\d{2}))?", value)
    if not m:
        m2 = re.search(r"(\d{4})-(\d{2})-(\d{2})", value)
        return f"{m2.group(0)}T00:00:00Z" if m2 else None
    month = MONTHS.get(m.group(1).lower())
    if not month:
        return None
    hh, mm = int(m.group(4) or 0), int(m.group(5) or 0)
    try:
        return datetime(int(m.group(3)), month, int(m.group(2)), hh, mm,
                        tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _round_name(key: str) -> str:
    m = re.match(r"([RL])(\d+)M\d+", key)
    if not m:
        return key
    side = "Loser round " if m.group(1) == "L" else "Round "
    return f"{side}{int(m.group(2))}"


def parse_matches(text: str) -> list[dict]:
    """Every finished, played, two-person match in a page's wikitext."""
    out = []
    for offset, block in _templates(text, "Match"):
        positional, named = _params(block)
        a = _opponent(named.get("opponent1", ""))
        b = _opponent(named.get("opponent2", ""))
        if not a or not b:
            continue
        if a["score"] + b["score"] <= 0 or a["score"] == b["score"]:
            continue  # unplayed, or a draw the templates use for "in progress"
        if named.get("finished", "").lower() not in {"true", "1", "yes", ""}:
            continue
        # The bracket slot this match sits in, e.g. |R1M7=, is the line before.
        before = text[max(0, offset - 40):offset]
        slot = re.findall(r"\|\s*([RL]\d+M\d+|[A-Za-z0-9_]+)\s*=\s*$", before)
        key = slot[0] if slot else f"m{len(out) + 1}"
        out.append({"key": key, "a": a, "b": b, "date": _date(named.get("date")),
                    "round": _round_name(key)})
    return out


def parse_infobox(text: str) -> dict:
    """The fields the archive keeps about the event, from `{{Infobox league}}`."""
    boxes = _templates(text, "Infobox league") or _templates(text, "HiddenDataBox")
    if not boxes:
        return {}
    _, named = _params(boxes[0][1])
    return {k: v for k, v in named.items()
            if k in {"name", "mode", "sdate", "edate", "organizer", "series",
                     "liquipediatier", "tournament", "country"}}


def event_title(title: str) -> str:
    """Stage pages belong to their overview page: strip `/Stage 1` and friends."""
    return re.sub(r"/(Stage[ _]\d+|Group[ _]Stage|Groups?|Playoffs?|Bracket|"
                  r"League|Final|Finals|Main Event|Qualifiers?|Men|Women)$",
                  "", title, flags=re.I)


# --- identity --------------------------------------------------------------


def normalize(name: str) -> str:
    stripped = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in stripped if not unicodedata.combining(c))
    stripped = re.sub(r"[^a-z0-9 ]+", " ", stripped.lower())
    return re.sub(r"\s+", " ", stripped).strip()


def _country_names() -> dict[str, str | None]:
    inverse: dict[str, str | None] = {}
    for country, code in FLAG_CODE.items():
        if code and code not in inverse:
            inverse[code] = country
        # Editors sometimes write the country out: |flag=vietnam
        inverse.setdefault(country.lower(), country)
    inverse.update(FLAG_OVERRIDES)
    return inverse


COUNTRY_FOR_FLAG = _country_names()


def compatible(country: str | None, flag_country: str | None) -> bool:
    """Could these two nationalities describe the same person?"""
    if not country or not flag_country:
        return True
    if country in NEUTRAL or flag_country in NEUTRAL:
        return True
    if country == flag_country:
        return True
    if country in UK_FAMILY and flag_country in UK_FAMILY:
        return True
    return FLAG_CODE.get(country) == FLAG_CODE.get(flag_country) is not None


def synthetic_id(kind: str, key: str) -> int:
    """A negative id that is the same every run. Negative is the tell."""
    digest = hashlib.sha1(f"{kind}:{key}".encode("utf-8")).digest()
    return -(int.from_bytes(digest[:7], "big") + 1)


NICKNAMES = {
    "alex": "alexander", "max": "maximilian", "maximillian": "maximilian",
    "jeff": "jeffrey", "nick": "nikos", "nikolaos": "nikos", "mike": "michael",
    "chris": "christopher", "tom": "thomas", "dan": "daniel", "danny": "daniel",
    "joe": "joseph", "josh": "joshua", "matt": "matthew", "sam": "samuel",
    "ben": "benjamin", "alexandros": "alexander", "kostas": "konstantinos",
    "dave": "david", "rob": "robert", "bob": "robert", "jimmy": "james",
    "jim": "james", "tony": "anthony", "will": "william", "bill": "william",
    "ed": "edward", "eddie": "edward", "fran": "francisco", "paco": "francisco",
}


# Spellings the rules above refuse to merge and a person has checked. The
# key is how Liquipedia writes the name, the value how CueScore does.
KNOWN_ALIASES = {
    "lee vann corteza": "lee van corteza",
}


def _tokens(name: str) -> list[str]:
    return [NICKNAMES.get(t, t) for t in normalize(name).split()]


def _same_person_loosely(a: str, b: str) -> bool:
    """Could two spellings be one name? Conservative on purpose.

    Accepts a dropped middle name or second surname ("Emil Gangfløt" and
    "Emil André Gangfløt", "Jonas Souto" and "Jonás Souto Comino"), a
    nickname ("Alex Kazakis"), the Asian convention of writing family name
    first ("Chang Yu Lung" and "Yu Lung Chang"), and one letter of spelling
    drift in a single token ("Hussain" and "Hussein"). Rejects everything
    else, because one wrong merge is worse than ten missed ones.
    """
    ta, tb = _tokens(a), _tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if ta == tb or sorted(ta) == sorted(tb):
        return True
    sa, sb = set(ta), set(tb)
    if (sa <= sb or sb <= sa) and ta[0] == tb[0] and ta[-1] == tb[-1]:
        return True
    if len(ta) == len(tb):
        diffs = [(x, y) for x, y in zip(ta, tb) if x != y]
        if len(diffs) == 1:
            return _edit1(*diffs[0])
    return False


def _edit1(x: str, y: str) -> bool:
    """One substituted letter in a token of five or more: Hussain and Hussein.

    Insertions are not allowed. "Spence" is one letter from "Spencer" and a
    different person, and that merge happened before this was strict.
    """
    if len(x) != len(y) or len(x) < 5:
        return False
    return sum(1 for p, q in zip(x, y) if p != q) == 1


class Resolver:
    """Names to player ids, deciding each once and remembering it."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.aliases: dict[str, int] = {
            r["alias"]: r["player_id"] for r in conn.execute(
                "SELECT alias, player_id FROM player_aliases WHERE source = ?", (SOURCE,))}
        self.people = conn.execute(
            """SELECT p.player_id, p.name, p.country,
                      (SELECT COUNT(*) FROM matches m
                        WHERE m.player_a = p.player_id OR m.player_b = p.player_id) AS n
                 FROM players p WHERE p.player_id > 0""").fetchall()
        self.by_name: dict[str, list] = {}
        self.by_token: dict[str, list] = {}
        for r in self.people:
            toks = _tokens(r["name"])
            self.by_name.setdefault(" ".join(toks), []).append(r)
            for t in set(toks):
                self.by_token.setdefault(t, []).append(r)
        self.created = 0
        self.matched = 0
        self.fuzzy: list[tuple[str, str]] = []
        self.ambiguous: list[tuple[str, str]] = []
        self.unknown_flags: set[str] = set()

    def _pick(self, candidates: list, flag_country: str | None, name: str):
        """One person out of several who share a name, or None."""
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        exact = [c for c in candidates if c["country"] and c["country"] == flag_country]
        if len(exact) == 1:
            return exact[0]
        compat = [c for c in candidates if compatible(c["country"], flag_country)]
        if len(compat) == 1:
            return compat[0]
        pool = compat or candidates
        # The same person twice on CueScore (a known split identity), or two
        # namesakes: either way the record with the games is the one the
        # elite result belongs with, and the smaller one was never findable.
        pool = sorted(pool, key=lambda c: -c["n"])
        if pool[0]["n"] >= 3 * max(1, pool[1]["n"]):
            return pool[0]
        self.ambiguous.append((name, flag_country or "?"))
        return None

    def resolve(self, name: str, flag: str) -> int:
        key = normalize(name)
        if key in self.aliases:
            return self.aliases[key]
        if key in KNOWN_ALIASES:
            name = KNOWN_ALIASES[key]
        if flag and flag not in COUNTRY_FOR_FLAG:
            self.unknown_flags.add(flag)
        flag_country = COUNTRY_FOR_FLAG.get(flag)

        # 1. The exact name. Nationality is not required to agree: an elite
        #    player who moved (Hohmann, Bustamante) is still one person.
        chosen = self._pick(self.by_name.get(" ".join(_tokens(name)), []),
                            flag_country, name)
        # 2. A looser spelling, but only if it points at exactly one person
        #    whose nationality does not argue.
        if chosen is None and name not in [a for a, _ in self.ambiguous]:
            seen, loose = set(), []
            for t in _tokens(name):
                for c in self.by_token.get(t, []):
                    if c["player_id"] in seen:
                        continue
                    seen.add(c["player_id"])
                    if (_same_person_loosely(name, c["name"])
                            and compatible(c["country"], flag_country)):
                        loose.append(c)
            if loose:
                chosen = self._pick(loose, flag_country, name)
                if chosen is not None:
                    self.fuzzy.append((name, chosen["name"]))

        if chosen is not None:
            pid = chosen["player_id"]
            self.matched += 1
        else:
            pid = synthetic_id("player", key)
            self.conn.execute(
                """INSERT INTO players (player_id, name, country, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(player_id) DO UPDATE SET
                       country = COALESCE(players.country, excluded.country)""",
                (pid, name, flag_country, db.now()))
            self.created += 1
        self.conn.execute(
            "INSERT OR IGNORE INTO player_aliases (source, alias, player_id, decided_at) "
            "VALUES (?, ?, ?, ?)", (SOURCE, key, pid, db.now()))
        self.aliases[key] = pid
        return pid


# --- sync ------------------------------------------------------------------


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS player_aliases (
        source     TEXT NOT NULL,
        alias      TEXT NOT NULL,          -- normalized name as the source spells it
        player_id  INTEGER NOT NULL REFERENCES players(player_id),
        decided_at TEXT,
        PRIMARY KEY (source, alias)
    );
    CREATE TABLE IF NOT EXISTS liquipedia_pages (
        title      TEXT PRIMARY KEY,
        revid      INTEGER NOT NULL,
        event_id   INTEGER,
        matches    INTEGER DEFAULT 0,
        fetched_at TEXT
    );
    """)
    conn.commit()


def _pool_pages(titles: list[str]) -> list[str]:
    """Titles that could hold a pool bracket: not player bios, not snooker.

    The mode check happens after fetching, from the infobox; this only trims
    the obvious so the revision query stays small.
    """
    out = []
    for t in titles:
        rest = t[len(PREFIX):]
        if "/" not in rest:
            continue  # a player biography or a series landing page
        low = rest.lower()
        if "snooker" in low or "/results" in low or "player appearances" in low:
            continue
        out.append(t)
    return out


def sync(conn: sqlite3.Connection, client: Client | None = None, *,
         force: bool = False) -> dict:
    """Bring the archive up to date with the wiki. Returns counts."""
    client = client or Client()
    ensure_schema(conn)
    counts = {"pages": 0, "fetched": 0, "events": 0, "matches_new": 0,
              "duplicates": 0, "players_new": 0, "players_matched": 0,
              "players_fuzzy": 0, "skipped_mode": 0}

    titles = _pool_pages(client.pages())
    counts["pages"] = len(titles)
    known = {r["title"]: r["revid"] for r in conn.execute(
        "SELECT title, revid FROM liquipedia_pages")}

    # Which pages changed. Fifty titles a request, ids only.
    changed: list[str] = []
    current: dict[str, int] = {}
    for i in range(0, len(titles), 50):
        for title, rev in client.revisions(titles[i:i + 50], content=False).items():
            current[title] = rev["revid"]
            if force or known.get(title) != rev["revid"]:
                changed.append(title)

    # An overview page holds the discipline; its stage pages hold the matches.
    # Fetch both whenever either moved, so a match is never filed under an
    # event whose mode we have not read.
    need = set(changed)
    for t in changed:
        need.add(event_title(t))
    need = [t for t in need if t in current]
    texts: dict[str, str] = {}
    for i in range(0, len(need), 50):
        for title, rev in client.revisions(need[i:i + 50], content=True).items():
            if rev["text"]:
                texts[title] = rev["text"]
    counts["fetched"] = len(texts)

    resolver = Resolver(conn)
    by_event: dict[str, list[str]] = {}
    for t in changed:
        by_event.setdefault(event_title(t), []).append(t)

    for ev_title, pages in sorted(by_event.items()):
        overview = texts.get(ev_title, "")
        box = parse_infobox(overview)
        mode = MODES.get((box.get("mode") or "").strip().lower())
        if not mode:
            counts["skipped_mode"] += 1
            for t in pages:
                _remember(conn, t, current[t], None, 0)
            continue
        start = box.get("sdate")
        # Every page of the event, not just the changed ones, so a match that
        # moved between pages does not survive twice.
        pages_all = sorted({*pages, *[t for t in current if event_title(t) == ev_title]})
        parsed = {t: parse_matches(texts[t]) for t in pages_all if t in texts}
        if not any(parsed.values()):
            # Team events and league tables use templates this does not read.
            # An event with no matches would only be clutter on the site.
            for t in pages_all:
                _remember(conn, t, current[t], None, 0)
            counts["skipped_mode"] += 1
            continue
        eid = _upsert_event(conn, ev_title, box, mode)
        counts["events"] += 1
        new_total = 0
        for t, matches in parsed.items():
            new = 0
            for m in matches:
                pa = resolver.resolve(m["a"]["name"], m["a"]["flag"])
                pb = resolver.resolve(m["b"]["name"], m["b"]["flag"])
                if pa == pb:
                    continue
                when = m["date"] or (f"{start}T00:00:00Z" if start else None)
                if _already_archived(conn, pa, pb, m["a"]["score"], m["b"]["score"], when):
                    counts["duplicates"] += 1
                    continue
                mid = synthetic_id("match", f"{t}#{m['key']}#{normalize(m['a']['name'])}#{normalize(m['b']['name'])}")
                cur = conn.execute(
                    """INSERT OR IGNORE INTO matches
                       (match_id, event_id, player_a, player_b, score_a, score_b,
                        discipline, race_to, round_name, played_at, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'finished')""",
                    (mid, eid, pa, pb, m["a"]["score"], m["b"]["score"], mode,
                     max(m["a"]["score"], m["b"]["score"]), m["round"],
                     when))
                new += cur.rowcount
            _remember(conn, t, current[t], eid, len(matches))
            new_total += new
        conn.execute("UPDATE events SET match_count = (SELECT COUNT(*) FROM matches "
                     "WHERE event_id = ?) WHERE event_id = ?", (eid, eid))
        counts["matches_new"] += new_total
        conn.commit()
        if new_total:
            client._log(f"  {box.get('name') or ev_title}: +{new_total} matches")

    counts["players_new"] = resolver.created
    counts["players_matched"] = resolver.matched
    counts["players_fuzzy"] = len(resolver.fuzzy)
    for lp_name, cs_name in resolver.fuzzy:
        client._log(f"  matched {lp_name} to CueScore's {cs_name}")
    if resolver.ambiguous:
        client._log(f"  {len(resolver.ambiguous)} name(s) shared by several CueScore "
                    f"players were kept separate: "
                    + ", ".join(f"{n} ({f})" for n, f in resolver.ambiguous[:8]))
    if resolver.unknown_flags:
        client._log(f"  flag codes with no country: {sorted(resolver.unknown_flags)}")
    conn.commit()
    return counts


def _upsert_event(conn: sqlite3.Connection, title: str, box: dict, mode: str) -> int:
    eid = synthetic_id("event", title)
    name = box.get("name") or title.split("/")[-2] + " " + title.split("/")[-1]
    start = box.get("sdate")
    conn.execute(
        """INSERT INTO events (event_id, name, discipline, starttime, status, url,
                               tier, handicap, fetched_at)
           VALUES (?, ?, ?, ?, 'finished', ?, 'pro', 0, ?)
           ON CONFLICT(event_id) DO UPDATE SET
               name = excluded.name, discipline = excluded.discipline,
               starttime = COALESCE(excluded.starttime, events.starttime),
               url = excluded.url, fetched_at = excluded.fetched_at""",
        (eid, name, mode, f"{start}T00:00:00Z" if start else None,
         PAGE_URL + urllib.parse.quote(title.replace(" ", "_")), db.now()))
    return eid


def _already_archived(conn: sqlite3.Connection, pa: int, pb: int,
                      sa: int, sb: int, when: str | None) -> bool:
    """Is this the same match CueScore already gave us?

    A few elite events are on both sources (the Qatar World Cup, the 2021
    Mosconi Cup). Same two people, same score, within a few days of each
    other is the same rack of games, and counting it twice would weigh one
    tournament double.
    """
    if pa > 0 and pb > 0 and when:
        row = conn.execute(
            """SELECT 1 FROM matches
                WHERE match_id > 0
                  AND ((player_a = ? AND player_b = ? AND score_a = ? AND score_b = ?)
                    OR (player_a = ? AND player_b = ? AND score_a = ? AND score_b = ?))
                  AND ABS(julianday(played_at) - julianday(?)) <= 5
                LIMIT 1""",
            (pa, pb, sa, sb, pb, pa, sb, sa, when)).fetchone()
        return row is not None
    return False


def _remember(conn: sqlite3.Connection, title: str, revid: int,
              event_id: int | None, matches: int) -> None:
    conn.execute(
        """INSERT INTO liquipedia_pages (title, revid, event_id, matches, fetched_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(title) DO UPDATE SET revid = excluded.revid,
               event_id = excluded.event_id, matches = excluded.matches,
               fetched_at = excluded.fetched_at""",
        (title, revid, event_id, matches, db.now()))
