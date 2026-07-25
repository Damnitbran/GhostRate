"""Archive helpers.

player_reach decides who appears on the published board, so it is worth holding
to the same standard as the model itself.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost import db  # noqa: E402


def fresh():
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    return db.connect(tmp.name)


def build(conn, *, handicap_event=False):
    """A traveller, a local, and the opponents that make them what they are."""
    people = {
        1: ("Traveller", "Austria"),
        2: ("Homebody", "Latvia"),
        10: ("Austrian rival", "Austria"),
        11: ("German", "Germany"),
        12: ("Filipino", "Philippines"),
        13: ("Latvian one", "Latvia"),
        14: ("Latvian two", "Latvia"),
    }
    for pid, (name, country) in people.items():
        db.upsert_player(conn, {"playerId": pid, "name": name,
                                "country": {"name": country}})

    db.upsert_event(conn, {"tournamentId": 1, "name": "Open"})
    if handicap_event:
        conn.execute("UPDATE events SET handicap = 1 WHERE event_id = 1")

    mid = 0
    def play(a, b):
        nonlocal mid
        mid += 1
        db.insert_match(conn, 1, {
            "matchId": mid,
            "playerA": {"playerId": a, "name": people[a][0]},
            "playerB": {"playerId": b, "name": people[b][0]},
            "scoreA": 9, "scoreB": 5,
        })

    # Traveller: one countryman, three foreigners.
    play(1, 10)
    play(1, 11)
    play(1, 12)
    play(11, 1)
    # Homebody: only Latvians.
    play(2, 13)
    play(2, 14)
    play(13, 2)
    conn.commit()


def test_reach_counts_countries_and_local_share() -> None:
    conn = fresh()
    build(conn)
    reach = db.player_reach(conn)

    traveller_reach, traveller_local = reach[1]
    home_reach, home_local = reach[2]

    assert traveller_reach == 3, f"Austria, Germany, Philippines = 3, got {traveller_reach}"
    assert abs(traveller_local - 0.25) < 1e-9, \
        f"1 of 4 opponents is a countryman, got {traveller_local:.2f}"

    assert home_reach == 1, f"only Latvia, got {home_reach}"
    assert abs(home_local - 1.0) < 1e-9, f"every opponent a countryman, got {home_local:.2f}"

    print(f"  traveller reach {traveller_reach} local {traveller_local:.0%}; "
          f"homebody reach {home_reach} local {home_local:.0%}")


def test_reach_ignores_handicap_events_by_default() -> None:
    """Handicap results do not count toward a rating, so they must not count here.

    Otherwise a player whose entire record is handicap events would look well
    connected while contributing nothing the fit can actually use.
    """
    conn = fresh()
    build(conn, handicap_event=True)

    assert db.player_reach(conn) == {}, "handicap events must be excluded by default"

    included = db.player_reach(conn, include_handicap=True)
    assert included[1][0] == 3, "opting in should bring them back"
    print("  handicap events excluded by default, restored on request")


def test_reach_survives_players_with_no_country() -> None:
    """Plenty of CueScore profiles have no country set."""
    conn = fresh()
    for pid in (1, 2):
        db.upsert_player(conn, {"playerId": pid, "name": f"P{pid}"})
    db.upsert_event(conn, {"tournamentId": 1, "name": "Open"})
    db.insert_match(conn, 1, {
        "matchId": 1,
        "playerA": {"playerId": 1, "name": "P1"},
        "playerB": {"playerId": 2, "name": "P2"},
        "scoreA": 9, "scoreB": 3,
    })
    conn.commit()

    reach = db.player_reach(conn)
    assert reach[1] == (0, 0.0), f"unknown countries are not a match, got {reach[1]}"
    print("  players without a country do not count as countrymen")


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
