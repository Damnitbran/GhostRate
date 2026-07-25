"""Snowball crawler.

There is no search or listing endpoint on the API, so discovery works by
snowballing outward from things we already know:

    a known pro event  ->  the players in it
    a player profile   ->  the other events they played
    an organizer page  ->  that tour's whole season
    the browse page    ->  whatever is happening now

Every hop is recorded in the `frontier` table, so a crawl can be stopped and
resumed at any point without losing or repeating work. Starting from pro events
means the graph grows outward from the top of the game, which is exactly the
"pros first, then expand" shape we want.
"""

from __future__ import annotations

import sqlite3

from . import db
from .cuescore import CueScore, finished_matches

# Verified starting points. The European Open is a full 477-match pro bracket,
# which seeds us with a few hundred pro players in a single request.
SEED_EVENTS = [
    (16923754, "European Open 2022 (9-Ball)"),
]
SEED_ORGANIZERS = [
    ("/gb9balltour", "GB9 Ball Tour"),
]


def seed(conn: sqlite3.Connection) -> None:
    for event_id, note in SEED_EVENTS:
        db.enqueue(conn, "event", str(event_id), depth=0, note=note)
    for path, note in SEED_ORGANIZERS:
        db.enqueue(conn, "organizer", path, depth=0, note=note)
    db.enqueue(conn, "browse", "/tournaments/", depth=0, note="current events")
    conn.commit()


def ingest_event(conn: sqlite3.Connection, client: CueScore, event_id: int,
                 *, snowball_depth: int | None = None) -> tuple[int, int]:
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

    # Snowball: every player in this event becomes a discovery lead.
    if snowball_depth is not None:
        for pid in players:
            row = conn.execute(
                "SELECT profile_url FROM players WHERE player_id = ?", (pid,)
            ).fetchone()
            url = row["profile_url"] if row else None
            path = _path_of(url) if url else f"/player/x/{pid}"
            db.enqueue(conn, "player", path, depth=snowball_depth, note=f"via event {event_id}")

    db.mark(conn, "event", str(event_id), "done", f"{new} new / {total} played")
    conn.commit()
    return (new, total)


def run(conn: sqlite3.Connection, client: CueScore, *, events: int = 25,
        pages: int = 0, expand: bool = False) -> dict:
    """Work the frontier. `events` = API fetches, `pages` = HTML discovery hops."""
    counts = {"events": 0, "matches_new": 0, "pages": 0, "discovered": 0}
    depth = 1 if expand else None

    # 1. HTML discovery first, so new events land in the queue before we drain it.
    for kind in ("organizer", "browse", "player"):
        if counts["pages"] >= pages:
            break
        for row in db.take_pending(conn, kind, pages - counts["pages"]):
            found = client.tournament_ids_on(row["ref"])
            counts["pages"] += 1
            for tid in found:
                exists = conn.execute(
                    "SELECT 1 FROM events WHERE event_id = ?", (tid,)
                ).fetchone()
                if not exists:
                    db.enqueue(conn, "event", str(tid), depth=row["depth"] + 1,
                               note=f"via {kind} {row['ref']}")
                    counts["discovered"] += 1
            db.mark(conn, kind, row["ref"], "done", f"{len(found)} tournaments")
            conn.commit()
            client._log(f"  {kind} {row['ref']}: {len(found)} tournaments")

    # 2. Drain queued events through the API.
    for row in db.take_pending(conn, "event", events):
        new, total = ingest_event(conn, client, int(row["ref"]), snowball_depth=depth)
        counts["events"] += 1
        counts["matches_new"] += new
        client._log(f"  event {row['ref']}: +{new} new / {total} played")

    return counts


def _path_of(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).path or url
