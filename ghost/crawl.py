"""Snowball crawler.

There is no search or listing endpoint on the API, so discovery works by
snowballing outward from things we already know. Not all leads are worth the
same, and the ordering below is the whole strategy:

    organizer pages  8s each, ~10 events, all from one tour   <- best by far
    the browse page  8s, ~25 events, whatever is running now
    event documents  1.5s each, hundreds of matches, and they
                     name their own organizer for free
    player profiles  8s each, ~5 events, mostly ones we have  <- worst

Every event we fetch tells us who ran it, so tour backbones surface on their own
without spending a single HTML request. Player profiles are the expensive,
low-yield lead, so they are opt-in and ordered by how much a player has actually
played - which crawls the pros first, by construction.

Every hop is recorded in the `frontier` table, so a crawl can be stopped and
resumed at any point without losing or repeating work.
"""

from __future__ import annotations

import sqlite3
from urllib.parse import urlsplit

from . import db
from .cuescore import CueScore, finished_matches

# Verified starting points. The European Open is a full 477-match pro bracket
# that seeds us with a few hundred pro players in one request - and names
# Matchroom as its organizer, which opens the elite circuit.
SEED_EVENTS = [
    (16923754, "European Open 2022 (9-Ball)"),
]
# Probed rather than guessed. Most elite promoters turn out not to publish to
# CueScore at all - worldpoolchampionship, usopenpool, mosconicup, derbycity,
# the Asian opens and the national federations all return nothing - which is the
# real reason this archive leans European: the events that do publish here are
# the regional ones.
SEED_ORGANIZERS = [
    ("/matchroompool", "Matchroom Pool - World Championship, US Open, World Cup"),
    ("/predator", "Predator - pro tour events"),
    ("/gb9balltour", "GB9 Ball Tour"),
    ("/ultimatepool", "Ultimate Pool - mostly blackball, filtered by discipline"),
    ("/bca", "BCA"),
    ("/wpa", "World Pool Association"),
    ("/cuesports", "Cuesports"),
]

# Leads are worked in this order within a round.
KIND_PRIORITY = ("organizer", "browse", "player")


def seed(conn: sqlite3.Connection) -> None:
    for event_id, note in SEED_EVENTS:
        db.enqueue(conn, "event", str(event_id), depth=0, note=note)
    for path, note in SEED_ORGANIZERS:
        db.enqueue(conn, "organizer", path, depth=0, note=note)
    db.enqueue(conn, "browse", "/tournaments/", depth=0, note="current events")
    conn.commit()


def ingest_event(conn: sqlite3.Connection, client: CueScore, event_id: int,
                 *, snowball_players: bool = False) -> tuple[int, int]:
    """Fetch one tournament and store every played match. Returns (new, total)."""
    doc = client.tournament(event_id)
    if doc is None or "tournamentId" not in doc:
        db.mark(conn, "event", str(event_id), "failed", "not available")
        conn.commit()
        return (0, 0)

    db.upsert_event(conn, doc)
    new = total = 0
    players: set[int] = set()

    for m in finished_matches(doc):
        total += 1
        if db.insert_match(conn, doc["tournamentId"], m):
            new += 1
        for side in ("playerA", "playerB"):
            pid = (m.get(side) or {}).get("playerId")
            if pid:
                players.add(pid)

    conn.execute("UPDATE events SET match_count = ? WHERE event_id = ?", (total, event_id))

    # Free discovery: the document names whoever ran the event, and an organizer
    # page lists that tour's whole catalogue.
    for org in _organizers(doc):
        db.enqueue(conn, "organizer", org, depth=0, note=f"via event {event_id}")

    if snowball_players:
        for pid in players:
            row = conn.execute(
                "SELECT profile_url FROM players WHERE player_id = ?", (pid,)
            ).fetchone()
            path = _path_of(row["profile_url"]) if row and row["profile_url"] else None
            if path:
                db.enqueue(conn, "player", path, depth=1, note=str(pid))

    db.mark(conn, "event", str(event_id), "done", f"{new} new / {total} played")
    conn.commit()
    return (new, total)


def refresh_discovery(conn: sqlite3.Connection, hours: float = 6.0) -> int:
    """Re-open organizer and browse pages that we visited a while ago.

    Events are immutable once played, so an event is fetched exactly once ever.
    Discovery pages are the opposite: an organizer's page gains a tournament
    every time they run one. Marking them done forever means never seeing
    another event, so they go back in the queue on a timer.
    """
    # We store ISO-8601 ("2026-07-25T13:15:53+00:00"); SQLite's datetime() emits
    # "2026-07-25 13:15:53". Compared as text the 'T' sorts above a space, so the
    # two formats must be reconciled before any comparison means anything.
    cur = conn.execute(
        """UPDATE frontier SET state = 'pending'
            WHERE kind IN ('organizer', 'browse')
              AND state = 'done'
              AND (visited_at IS NULL
                   OR replace(substr(visited_at, 1, 19), 'T', ' ')
                      < datetime('now', ?))""",
        (f"-{hours} hours",),
    )
    conn.commit()
    return cur.rowcount


def run(conn: sqlite3.Connection, client: CueScore, *, events: int = 200,
        pages: int = 6, players: bool = False, refresh_hours: float = 6.0) -> dict:
    """Work the frontier. `events` = API fetches, `pages` = HTML discovery hops."""
    counts = {"events": 0, "matches_new": 0, "pages": 0, "discovered": 0}
    refresh_discovery(conn, refresh_hours)

    # 1. HTML discovery first, best leads first, so new events land in the queue
    #    before we drain it.
    for kind in KIND_PRIORITY:
        if counts["pages"] >= pages:
            break
        if kind == "player" and not players:
            continue
        for row in _pending(conn, kind, pages - counts["pages"]):
            found = client.tournament_ids_on(row["ref"])
            counts["pages"] += 1
            for tid in found:
                known = conn.execute(
                    "SELECT 1 FROM events WHERE event_id = ?", (tid,)
                ).fetchone()
                if not known:
                    db.enqueue(conn, "event", str(tid), depth=row["depth"] + 1,
                               note=f"via {kind} {row['ref']}")
                    counts["discovered"] += 1
            db.mark(conn, kind, row["ref"], "done", f"{len(found)} tournaments")
            conn.commit()
            client._log(f"  {kind} {row['ref']}: {len(found)} tournaments")

    # 2. Drain queued events through the API.
    # ingest_event commits per event on purpose: a write transaction must never
    # stay open across a network call, or every other reader of the archive
    # blocks on HTTP latency.
    for row in db.take_pending(conn, "event", events):
        new, total = ingest_event(conn, client, int(row["ref"]),
                                  snowball_players=players)
        counts["events"] += 1
        counts["matches_new"] += new
        if total:
            client._log(f"  event {row['ref']}: +{new} new / {total} played")

    return counts


def _pending(conn: sqlite3.Connection, kind: str, limit: int) -> list[sqlite3.Row]:
    """Pending leads of one kind, best first.

    Player profiles are ordered by how many matches that player already has, so
    the pros - the people whose results connect circuits together - get crawled
    before the long tail of one-tournament amateurs.
    """
    if limit <= 0:
        return []
    if kind != "player":
        return db.take_pending(conn, kind, limit)

    # The player id is the trailing number of the profile path, e.g.
    # /player/Shane+Van+Boening/1105066. Stripping the trailing digits and then
    # subtracting that prefix leaves the id, which beats trusting a note field
    # that older rows were written without.
    return conn.execute(
        """WITH lead AS (
             SELECT f.*,
                    CAST(replace(f.ref, rtrim(f.ref, '0123456789'), '') AS INTEGER) AS pid
               FROM frontier f
              WHERE f.kind = 'player' AND f.state = 'pending'
           )
           SELECT lead.*,
                  (SELECT COUNT(*) FROM matches m
                    WHERE m.player_a = lead.pid OR m.player_b = lead.pid) AS played
             FROM lead
         ORDER BY played DESC, lead.discovered_at
            LIMIT ?""",
        (limit,),
    ).fetchall()


def _organizers(doc: dict) -> list[str]:
    """Organizer page paths named by an event document."""
    out, seen = [], set()
    candidates = list(doc.get("organizers") or [])
    if doc.get("owner"):
        candidates.append(doc["owner"])
    for org in candidates:
        stub = (org or {}).get("stub")
        if stub and stub not in seen:
            seen.add(stub)
            out.append(f"/{stub}")
    return out


def _path_of(url: str) -> str:
    return urlsplit(url).path or url
