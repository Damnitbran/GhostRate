"""Frontier behaviour.

These cover the two failure modes that are invisible from the outside: a crawler
that quietly has nothing to do, and a crawler that works the wrong leads first.
Both look like success in the logs.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost import crawl, db  # noqa: E402


def fresh():
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    return db.connect(tmp.name)


def test_discovery_pages_reopen_but_events_do_not() -> None:
    """Events are immutable once played; organizer pages gain events forever.

    Regression: timestamps are stored as ISO-8601 with a 'T' while SQLite's
    datetime() emits a space, and compared as text 'T' sorts above ' '. That made
    the age check never fire, so discovery pages stayed done forever and the
    crawler silently ran out of work while reporting success.
    """
    conn = fresh()
    db.enqueue(conn, "organizer", "/matchroompool")
    db.enqueue(conn, "browse", "/tournaments/")
    db.enqueue(conn, "event", "16923754")
    for kind, ref in (("organizer", "/matchroompool"),
                      ("browse", "/tournaments/"),
                      ("event", "16923754")):
        db.mark(conn, kind, ref, "done")

    assert crawl.refresh_discovery(conn, hours=6) == 0, "just-visited pages are not stale"

    # Age them, in the exact ISO-8601 form db.now() writes. This is the shape
    # that used to defeat the comparison.
    conn.execute("""UPDATE frontier SET visited_at = '2020-01-01T00:00:00+00:00'
                     WHERE kind IN ('organizer', 'browse', 'event')""")
    conn.commit()

    reopened = crawl.refresh_discovery(conn, hours=6)
    assert reopened == 2, f"expected organizer+browse reopened, got {reopened}"

    pending = {r["kind"] for r in conn.execute(
        "SELECT kind FROM frontier WHERE state = 'pending'")}
    assert pending == {"organizer", "browse"}, pending
    assert conn.execute(
        "SELECT state FROM frontier WHERE kind='event'").fetchone()["state"] == "done", \
        "a played event must never be re-fetched"
    print("  organizer + browse reopen, events stay done")


def test_player_leads_are_ordered_by_who_actually_plays() -> None:
    """Scope is pros first, so the crawl order has to reflect that."""
    conn = fresh()
    for pid, name in ((111, "Journeyman"), (222, "The Pro"), (333, "One Timer")):
        db.upsert_player(conn, {"playerId": pid, "name": name})
        db.enqueue(conn, "player", f"/player/{name.replace(' ', '+')}/{pid}")

    db.upsert_event(conn, {"tournamentId": 1, "name": "Open"})
    match_id = 0
    for pid, count in ((111, 5), (222, 40), (333, 1)):
        for _ in range(count):
            match_id += 1
            db.upsert_player(conn, {"playerId": 999, "name": "Field"})
            db.insert_match(conn, 1, {
                "matchId": match_id, "playerA": {"playerId": pid, "name": "x"},
                "playerB": {"playerId": 999, "name": "Field"},
                "scoreA": 5, "scoreB": 3,
            })
    conn.commit()

    order = [r["ref"] for r in crawl._pending(conn, "player", 10)]
    assert "222" in order[0], f"the pro should be first, got {order}"
    assert "333" in order[-1], f"the one-timer should be last, got {order}"
    print(f"  ordered: {[r.rsplit('/', 1)[0].split('/')[-1] for r in order]}")


def test_organizers_are_harvested_from_event_documents() -> None:
    """Every event names who ran it - free discovery, no HTML request."""
    doc = {
        "tournamentId": 1,
        "organizers": [{"stub": "matchroompool", "name": "Matchroom Pool"}],
        "owner": {"stub": "matchroompool", "name": "Matchroom Pool"},
    }
    assert crawl._organizers(doc) == ["/matchroompool"], "must dedupe owner vs organizers"

    two = crawl._organizers({
        "organizers": [{"stub": "gb9balltour"}],
        "owner": {"stub": "spots8stripes"},
    })
    assert two == ["/gb9balltour", "/spots8stripes"], two
    assert crawl._organizers({}) == []
    print("  organizer stubs harvested and deduped")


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
