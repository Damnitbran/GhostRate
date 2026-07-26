"""Local archive of everything we pull.

CueScore's API is explicitly beta - "the dataset can change at any time, use at
your own risk" - so we treat it as a source to mirror, not a source to depend
on. Once a match is in here it is ours, and we never ask for it again.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "ghost.sqlite3"

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- A crawl can be running while ratings are being refitted. WAL lets them read
-- concurrently, but two writers still collide, and the loser should wait its
-- turn rather than abandon a fit that took minutes.
PRAGMA busy_timeout = 60000;

CREATE TABLE IF NOT EXISTS players (
    player_id   INTEGER PRIMARY KEY,          -- CueScore playerId, stable across events
    name        TEXT    NOT NULL,
    country     TEXT,
    image       TEXT,
    profile_url TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS events (
    event_id    INTEGER PRIMARY KEY,          -- CueScore tournamentId
    name        TEXT    NOT NULL,
    discipline  TEXT,
    starttime   TEXT,
    status      TEXT,
    url         TEXT,
    tier        TEXT,                         -- our label: pro / open / amateur
    handicap    INTEGER DEFAULT 0,            -- 1 if the event runs a handicap system
    match_count INTEGER DEFAULT 0,
    fetched_at  TEXT
);

CREATE TABLE IF NOT EXISTS matches (
    match_id    INTEGER PRIMARY KEY,          -- CueScore matchId
    event_id    INTEGER NOT NULL REFERENCES events(event_id),
    player_a    INTEGER NOT NULL REFERENCES players(player_id),
    player_b    INTEGER NOT NULL REFERENCES players(player_id),
    score_a     INTEGER NOT NULL,
    score_b     INTEGER NOT NULL,
    discipline  TEXT,
    race_to     INTEGER,
    round_name  TEXT,
    played_at   TEXT,
    status      TEXT
);

CREATE INDEX IF NOT EXISTS idx_matches_event  ON matches(event_id);
CREATE INDEX IF NOT EXISTS idx_matches_a      ON matches(player_a);
CREATE INDEX IF NOT EXISTS idx_matches_b      ON matches(player_b);
CREATE INDEX IF NOT EXISTS idx_matches_played ON matches(played_at);

-- Rating snapshots, so we can chart a player's history over time.
CREATE TABLE IF NOT EXISTS ratings (
    computed_at TEXT    NOT NULL,
    player_id   INTEGER NOT NULL REFERENCES players(player_id),
    rating      REAL    NOT NULL,
    robustness  REAL    NOT NULL,
    games_won   REAL,
    games_lost  REAL,
    PRIMARY KEY (computed_at, player_id)
);

-- Crawl frontier. 'kind' is organizer | player | event | browse.
CREATE TABLE IF NOT EXISTS frontier (
    kind          TEXT NOT NULL,
    ref           TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed
    depth         INTEGER DEFAULT 0,
    note          TEXT,
    discovered_at TEXT,
    visited_at    TEXT,
    PRIMARY KEY (kind, ref)
);

CREATE INDEX IF NOT EXISTS idx_frontier_state ON frontier(state, kind);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str = DEFAULT_DB, *, timeout: float = 120.0) -> sqlite3.Connection:
    # Python's default is 5 seconds, which is far too short when a crawl and a
    # refit overlap. The PRAGMA in SCHEMA says the same thing; both are set
    # because the connect argument is the one that reliably applies from the
    # first statement onward.
    conn = sqlite3.connect(str(path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """Add columns to an archive created by an older version.

    The archive is expensive to rebuild - it represents thousands of polite
    requests to someone else's server - so schema changes extend it in place
    rather than starting over.
    """
    # Biography, filled in by scripts/wikidata_bios.py. Declared here rather
    # than there so the site can read these columns whether or not that script
    # has ever run.
    player_cols = {r["name"] for r in conn.execute("PRAGMA table_info(players)")}
    for col in ("wikidata_id", "born", "died", "birthplace"):
        if col not in player_cols:
            conn.execute(f"ALTER TABLE players ADD COLUMN {col} TEXT")
    conn.commit()

    cols = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
    if "handicap" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN handicap INTEGER DEFAULT 0")
        # Backfill what the event name gives away, so an existing archive gets
        # the fix immediately. scripts/backfill_handicap.py then re-reads the
        # authoritative flag from the API.
        conn.execute(
            """UPDATE events SET handicap = 1
                WHERE LOWER(name) LIKE '%handik%'
                   OR LOWER(name) LIKE '%handic%'
                   OR LOWER(name) LIKE '%hcp%'""")
        conn.commit()


# --- writes ----------------------------------------------------------------


def upsert_player(conn: sqlite3.Connection, player: dict) -> int | None:
    pid = player.get("playerId")
    if not pid:
        return None
    country = (player.get("country") or {}).get("name")
    conn.execute(
        """INSERT INTO players (player_id, name, country, image, profile_url, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(player_id) DO UPDATE SET
               name = excluded.name,
               country = COALESCE(excluded.country, players.country),
               image = COALESCE(excluded.image, players.image),
               profile_url = COALESCE(excluded.profile_url, players.profile_url),
               updated_at = excluded.updated_at""",
        (pid, player.get("name") or f"player {pid}", country,
         player.get("image"), player.get("url"), now()),
    )
    return pid


def is_handicap(event: dict) -> int:
    """Does this event run a handicap system?

    CueScore says so structurally: a handicapped tournament carries a handicap
    object, an ordinary one carries an empty list. That matters because handicap
    formats spot games rather than playing them, and a spotted game is not a
    sample of anyone's ability to win a rack.
    """
    hc = event.get("handicap")
    return 1 if isinstance(hc, dict) and hc.get("handicapId") else 0


def upsert_event(conn: sqlite3.Connection, event: dict, *, tier: str | None = None) -> int:
    eid = event["tournamentId"]
    conn.execute(
        """INSERT INTO events (event_id, name, discipline, starttime, status, url,
                               tier, handicap, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_id) DO UPDATE SET
               name = excluded.name,
               discipline = excluded.discipline,
               starttime = excluded.starttime,
               status = excluded.status,
               url = excluded.url,
               tier = COALESCE(excluded.tier, events.tier),
               handicap = excluded.handicap,
               fetched_at = excluded.fetched_at""",
        (eid, event.get("name") or f"event {eid}", event.get("discipline"),
         event.get("starttime"), event.get("status"), event.get("url"), tier,
         is_handicap(event), now()),
    )
    return eid


def insert_match(conn: sqlite3.Connection, event_id: int, match: dict) -> bool:
    """Store one finished match. Returns True if it was new and usable."""
    a, b = match.get("playerA") or {}, match.get("playerB") or {}
    pid_a, pid_b = upsert_player(conn, a), upsert_player(conn, b)
    if not pid_a or not pid_b or pid_a == pid_b:
        return False

    score_a, score_b = match.get("scoreA"), match.get("scoreB")
    if not isinstance(score_a, (int, float)) or not isinstance(score_b, (int, float)):
        return False
    score_a, score_b = int(score_a), int(score_b)
    if score_a + score_b <= 0:
        return False  # walkover, bye, or unplayed

    cur = conn.execute(
        """INSERT OR IGNORE INTO matches
           (match_id, event_id, player_a, player_b, score_a, score_b,
            discipline, race_to, round_name, played_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (match.get("matchId"), event_id, pid_a, pid_b, score_a, score_b,
         match.get("discipline"), match.get("raceTo"), match.get("roundName"),
         match.get("stoptime") or match.get("starttime"), match.get("matchstatus")),
    )
    return cur.rowcount > 0


def enqueue(conn: sqlite3.Connection, kind: str, ref: str, *, depth: int = 0, note: str | None = None) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO frontier (kind, ref, state, depth, note, discovered_at)
           VALUES (?, ?, 'pending', ?, ?, ?)""",
        (kind, str(ref), depth, note, now()),
    )


def take_pending(conn: sqlite3.Connection, kind: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM frontier WHERE kind = ? AND state = 'pending' ORDER BY depth, discovered_at LIMIT ?",
        (kind, limit),
    ).fetchall()


def mark(conn: sqlite3.Connection, kind: str, ref: str, state: str, note: str | None = None) -> None:
    conn.execute(
        "UPDATE frontier SET state = ?, visited_at = ?, note = COALESCE(?, note) WHERE kind = ? AND ref = ?",
        (state, now(), note, kind, str(ref)),
    )


def save_ratings(conn: sqlite3.Connection, rows: list, computed_at: str | None = None) -> str:
    stamp = computed_at or now()
    conn.executemany(
        """INSERT OR REPLACE INTO ratings
           (computed_at, player_id, rating, robustness, games_won, games_lost)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(stamp, int(r.name), r.rating, r.robustness, r.games_won, r.games_lost) for r in rows],
    )
    return stamp


def player_reach(conn: sqlite3.Connection, *, include_handicap: bool = False) -> dict:
    """How international each player's record is.

    Returns {player_id: (reach, local_share)} where reach is the number of
    distinct countries their opponents come from and local_share is the fraction
    of their games played against their own countrymen.

    A rating only means "how good are they" to the extent it is anchored against
    the wider field. Someone who has played nothing but their own countrymen may
    be excellent, but the model is guessing where their whole circuit sits, and
    these two numbers are what make that visible instead of implicit.
    """
    handicap_clause = "" if include_handicap else "WHERE COALESCE(e.handicap, 0) = 0"
    rows = conn.execute(
        f"""WITH faced AS (
              SELECT m.player_a AS p, m.player_b AS o FROM matches m
                JOIN events e ON e.event_id = m.event_id {handicap_clause}
              UNION ALL
              SELECT m.player_b, m.player_a FROM matches m
                JOIN events e ON e.event_id = m.event_id {handicap_clause}
            )
            SELECT f.p AS player_id,
                   COUNT(DISTINCT po.country) AS reach,
                   AVG(CASE WHEN po.country IS NOT NULL AND po.country = pp.country
                            THEN 1.0 ELSE 0.0 END) AS local_share
              FROM faced f
              JOIN players po ON po.player_id = f.o
              JOIN players pp ON pp.player_id = f.p
          GROUP BY f.p"""
    ).fetchall()
    return {r["player_id"]: (r["reach"], r["local_share"] or 0.0) for r in rows}


def player_career(conn: sqlite3.Connection, player_ids: list[int]) -> dict:
    """Career facts derived from the archive itself.

    CueScore carries no biography - no age, no birthday, no home room, and the
    city field sits empty for every professional. Rather than leave player pages
    thin, this builds the things our own data genuinely knows and nobody else
    publishes: how long they have been competing, their full record, and who the
    best player they ever beat was.
    """
    if not player_ids:
        return {}
    marks = ",".join("?" * len(player_ids))
    latest = conn.execute("SELECT MAX(computed_at) FROM ratings").fetchone()
    latest = latest[0] if latest else None

    rows = conn.execute(
        f"""WITH mine AS (
              SELECT m.player_a AS pid, m.player_b AS opp, m.score_a AS gf,
                     m.score_b AS ga, m.played_at, m.event_id
                FROM matches m JOIN events e ON e.event_id = m.event_id
               WHERE COALESCE(e.handicap,0)=0 AND m.player_a IN ({marks})
              UNION ALL
              SELECT m.player_b, m.player_a, m.score_b, m.score_a,
                     m.played_at, m.event_id
                FROM matches m JOIN events e ON e.event_id = m.event_id
               WHERE COALESCE(e.handicap,0)=0 AND m.player_b IN ({marks})
            )
            SELECT pid,
                   COUNT(*) AS matches,
                   SUM(CASE WHEN gf > ga THEN 1 ELSE 0 END) AS wins,
                   SUM(gf) AS games_for, SUM(ga) AS games_against,
                   MIN(NULLIF(played_at,'')) AS first_seen,
                   MAX(NULLIF(played_at,'')) AS last_seen,
                   COUNT(DISTINCT event_id) AS events
              FROM mine GROUP BY pid""",
        player_ids + player_ids,
    ).fetchall()

    career = {
        r["pid"]: {
            "matches": r["matches"],
            "wins": r["wins"],
            "losses": r["matches"] - r["wins"],
            "games_for": r["games_for"] or 0,
            "games_against": r["games_against"] or 0,
            "first_seen": (r["first_seen"] or "")[:10],
            "last_seen": (r["last_seen"] or "")[:10],
            "events": r["events"],
        }
        for r in rows
    }

    # Best win: the highest-rated opponent they have actually beaten. This is
    # the single most interesting fact on most player pages and exists nowhere
    # else, because it needs both the results and the ratings together.
    if latest:
        best = conn.execute(
            f"""WITH mine AS (
                  SELECT m.player_a AS pid, m.player_b AS opp, m.score_a AS gf, m.score_b AS ga
                    FROM matches m JOIN events e ON e.event_id = m.event_id
                   WHERE COALESCE(e.handicap,0)=0 AND m.player_a IN ({marks})
                  UNION ALL
                  SELECT m.player_b, m.player_a, m.score_b, m.score_a
                    FROM matches m JOIN events e ON e.event_id = m.event_id
                   WHERE COALESCE(e.handicap,0)=0 AND m.player_b IN ({marks})
                )
                SELECT mine.pid, p.name AS opp_name, mine.opp AS opp_id,
                       r.rating AS opp_rating, mine.gf, mine.ga,
                       ROW_NUMBER() OVER (PARTITION BY mine.pid ORDER BY r.rating DESC) AS rn
                  FROM mine
                  JOIN ratings r ON r.player_id = mine.opp AND r.computed_at = ?
                  JOIN players p ON p.player_id = mine.opp
                 WHERE mine.gf > mine.ga""",
            player_ids + player_ids + [latest],
        ).fetchall()
        for r in best:
            if r["rn"] == 1 and r["pid"] in career:
                career[r["pid"]]["best_win"] = {
                    "name": r["opp_name"], "id": r["opp_id"],
                    "rating": round(r["opp_rating"]),
                    "score": [r["gf"], r["ga"]],
                }

    return career


# A race to seven or more. Serious competition - tour stops, national events,
# ranking tournaments - is played over long races. Club nights are races to
# three, where a single fluke rack is a third of the match.
SERIOUS_RACE = 7


def player_depth(conn: sqlite3.Connection, *, include_handicap: bool = False) -> dict:
    """How much of each player's record comes from serious competition.

    Returns {player_id: (games_in_long_races, share_of_all_games)}.

    This exists because `player_reach` turned out to measure the wrong thing.
    Counting opponent nationalities looks like a measure of who someone has been
    tested against, but a weekly tournament in a city like Amsterdam draws forty
    nationalities without ever leaving the room. Players who had beaten nobody
    outside their own club were scoring higher on reach than world champions.

    Race length is a blunter signal and a much harder one to fake: it is a
    property of the event, not of who happened to turn up.
    """
    clause = "" if include_handicap else "WHERE COALESCE(e.handicap,0)=0"
    rows = conn.execute(
        f"""WITH mine AS (
              SELECT m.player_a AS pid, m.race_to AS race,
                     m.score_a + m.score_b AS g
                FROM matches m JOIN events e ON e.event_id = m.event_id {clause}
              UNION ALL
              SELECT m.player_b, m.race_to, m.score_a + m.score_b
                FROM matches m JOIN events e ON e.event_id = m.event_id {clause}
            )
            SELECT pid,
                   SUM(CASE WHEN race >= {SERIOUS_RACE} THEN g ELSE 0 END) AS deep,
                   SUM(g) AS total
              FROM mine GROUP BY pid"""
    ).fetchall()
    return {r["pid"]: (r["deep"] or 0,
                       (r["deep"] or 0) / r["total"] if r["total"] else 0.0)
            for r in rows}


# What makes an event genuinely international: a field drawn from many countries,
# playing long races. Measured, not asserted - the European Open pulls 61
# countries over races to 9, the WPA 8-ball Worlds 35, GB9's main event 23, while
# a club night manages 6 to 15 over races to 3. Across a thousand events the 99th
# percentile is 25 countries, so twenty is a high bar that the real tour clears
# and nothing else does.
TIER_MIN_COUNTRIES = 20
TIER_MIN_RACE = 5


def international_games(conn: sqlite3.Connection) -> dict:
    """Games each player has played in genuinely international events.

    This replaces counting opponent nationalities, which measured the wrong
    thing entirely: a weekly tournament in Amsterdam draws forty nationalities
    without anyone leaving the room, so local players outscored world champions
    on "international reach". Asking whether the *event* was international
    cannot be gamed that way.
    """
    tier = [r["event_id"] for r in conn.execute(
        f"""WITH parts AS (
              SELECT m.event_id, m.player_a AS pid FROM matches m
              UNION SELECT m.event_id, m.player_b FROM matches m
            )
            SELECT e.event_id
              FROM parts
              JOIN events e ON e.event_id = parts.event_id
              JOIN players p ON p.player_id = parts.pid
             WHERE COALESCE(e.handicap,0) = 0
          GROUP BY e.event_id
            HAVING COUNT(DISTINCT p.country) >= {TIER_MIN_COUNTRIES}
               AND (SELECT AVG(race_to) FROM matches mm
                     WHERE mm.event_id = e.event_id) >= {TIER_MIN_RACE}""")]
    if not tier:
        return {}
    marks = ",".join("?" * len(tier))
    rows = conn.execute(
        f"""WITH mine AS (
              SELECT m.player_a AS pid, m.score_a + m.score_b AS g
                FROM matches m WHERE m.event_id IN ({marks})
              UNION ALL
              SELECT m.player_b, m.score_a + m.score_b
                FROM matches m WHERE m.event_id IN ({marks})
            )
            SELECT pid, SUM(g) AS g FROM mine GROUP BY pid""",
        tier + tier).fetchall()
    return {r["pid"]: r["g"] or 0 for r in rows}


def head_to_head(conn: sqlite3.Connection, player_ids: set[int], *,
                 min_meetings: int = 2) -> dict:
    """Every pairing that has met more than once, with the meetings themselves.

    Keyed by an ordered pair so a fixture has exactly one identity - without
    that, A versus B and B versus A become two pages of identical content
    competing with each other.

    One meeting is not a rivalry and makes a thin page, so the default asks for
    two.
    """
    if not player_ids:
        return {}

    rows = conn.execute(
        """SELECT MIN(m.player_a, m.player_b) AS lo,
                  MAX(m.player_a, m.player_b) AS hi,
                  m.player_a, m.player_b, m.score_a, m.score_b,
                  m.played_at, m.discipline, e.name AS event
             FROM matches m JOIN events e ON e.event_id = m.event_id
            WHERE COALESCE(e.handicap, 0) = 0
         ORDER BY m.played_at DESC"""
    ).fetchall()

    pairs: dict[tuple[int, int], list] = {}
    for r in rows:
        lo, hi = r["lo"], r["hi"]
        if lo not in player_ids or hi not in player_ids:
            continue
        # Normalise so the low id is always "a", whichever side actually played.
        if r["player_a"] == lo:
            a_score, b_score = r["score_a"], r["score_b"]
        else:
            a_score, b_score = r["score_b"], r["score_a"]
        pairs.setdefault((lo, hi), []).append({
            "a": a_score, "b": b_score,
            "date": (r["played_at"] or "")[:10],
            "event": r["event"] or "",
            "discipline": r["discipline"] or "",
        })

    return {k: v for k, v in pairs.items() if len(v) >= min_meetings}


def stats(conn: sqlite3.Connection) -> dict:
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "players": q("SELECT COUNT(*) FROM players"),
        "events": q("SELECT COUNT(*) FROM events"),
        "matches": q("SELECT COUNT(*) FROM matches"),
        "games": q("SELECT COALESCE(SUM(score_a + score_b), 0) FROM matches"),
        "pending": q("SELECT COUNT(*) FROM frontier WHERE state = 'pending'"),
        # A single row with an empty date would otherwise win MIN() and blank
        # out the whole span.
        "earliest": q("SELECT COALESCE(MIN(played_at), '-') FROM matches"
                      " WHERE played_at IS NOT NULL AND played_at <> ''"),
        "latest": q("SELECT COALESCE(MAX(played_at), '-') FROM matches"
                    " WHERE played_at IS NOT NULL AND played_at <> ''"),
        "undated": q("SELECT COUNT(*) FROM matches"
                     " WHERE played_at IS NULL OR played_at = ''"),
    }
