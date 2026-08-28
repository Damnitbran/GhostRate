"""Liquipedia ingestion.

Two things can go quietly wrong here and neither shows up as an error: a
bracket that parses to fewer matches than it holds, and a name that resolves
to the wrong person. Both would change ratings without anyone noticing, so
both are pinned down.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost import db, liquipedia as lp  # noqa: E402

PAGE = """{{DISPLAYTITLE:2025 World Pool Championship: Stage 1}}
{{HiddenDataBox
|tournament=Billiards/Matchroom/World Pool Championship/2025
|name=2025 World Pool Championship: Stage 1
}}
==Results==
{{Bracket|Bracket/128-32Q-U-64L32D-32Q|id=xJcUIfvUEb
|R1M1={{Match
    |opponent1={{SoloOpponent|Fedor Gorst|flag=us|score=9}}
    |opponent2={{SoloOpponent|Sam Henderson|flag=us|score=3}}
    |finished=true
    |date=July 21, 2025 - 19:30 {{Abbr/AST}}
    }}
|R1M2={{Match
    |opponent1={{SoloOpponent|Kledio Kaçi|flag=al|score=8}}
    |opponent2={{SoloOpponent|Mohammed Baabad|flag=sa|score=9}}
    |finished=true
    |date=July 21, 2025 - 22:30 {{Abbr/AST}}
    }}
|R1M3={{Match
    |opponent1={{SoloOpponent||flag=|score=}}
    |opponent2={{SoloOpponent||flag=|score=}}
    |finished=true
    |date=June 8, 2022 <!-- Placeholder -->
    }}
|R1M4={{Match
    |opponent1={{SoloOpponent|Walkover Winner|flag=de|score=W}}
    |opponent2={{SoloOpponent|No Show|flag=de|score=FF}}
    |finished=true
    }}
|L1M1={{Match
    |opponent1={{SoloOpponent|Sam Henderson|flag=us|score=9}}
    |opponent2={{SoloOpponent|Kledio Kaçi|flag=al|score=7}}
    |finished=true
    |date=July 22, 2025 - 16:00 {{Abbr/AST}}
    }}
}}
"""

OVERVIEW = """{{Infobox league
|name=2025 World Pool Championship
|organizer=Matchroom
|mode=9-Ball
|sdate=2025-07-21
|edate=2025-07-26
}}
"""


def test_bracket_parses_played_matches_only() -> None:
    matches = lp.parse_matches(PAGE)
    assert len(matches) == 3, [m["key"] for m in matches]
    first = matches[0]
    assert first["a"]["name"] == "Fedor Gorst" and first["a"]["score"] == 9
    assert first["b"]["name"] == "Sam Henderson" and first["b"]["score"] == 3
    assert first["date"] == "2025-07-21T19:30:00Z"
    assert first["round"] == "Round 1"
    assert matches[1]["a"]["name"] == "Kledio Kaçi"  # diacritics survive
    assert matches[2]["round"] == "Loser round 1"
    print("  3 played matches from 5 slots; placeholder and walkover skipped")


def test_infobox_and_event_title() -> None:
    box = lp.parse_infobox(OVERVIEW)
    assert box["mode"] == "9-Ball" and box["sdate"] == "2025-07-21"
    assert lp.event_title("Billiards/Matchroom/World Pool Championship/2025/Stage 1") \
        == "Billiards/Matchroom/World Pool Championship/2025"
    assert lp.event_title("Billiards/Matchroom/World Pool Championship/2025") \
        == "Billiards/Matchroom/World Pool Championship/2025"
    print("  stage pages fold into their overview page")


def test_ids_are_stable_and_negative() -> None:
    a = lp.synthetic_id("player", "fedor gorst")
    assert a < 0 and a == lp.synthetic_id("player", "fedor gorst")
    assert lp.synthetic_id("event", "x") != lp.synthetic_id("player", "x")
    print("  synthetic ids are negative and deterministic")


def _archive():
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    conn = db.connect(tmp.name)
    lp.ensure_schema(conn)
    people = [
        (1, "Fedor Gorst", "Athlete Individuel Neutral"),
        (2, "Alex Kazakis", "Greece"),
        (3, "Emil André Gangfløt", "Norway"),
        (4, "Wu Kun Lin", "Chinese Taipei"),
        (5, "Steve Jones", "England"),
        (6, "Steve Jones", "Wales"),
        (7, "Thorsten Hohmann", "United States"),
        (8, "Joe Spence", "England"),
        (9, "Bashar Hussain", "Iraq"),
    ]
    for pid, name, country in people:
        db.upsert_player(conn, {"playerId": pid, "name": name,
                                "country": {"name": country}})
    db.upsert_event(conn, {"tournamentId": 100, "name": "Somewhere Open"})
    # Give Steve Jones of England a record so he outweighs his namesake.
    for i in range(6):
        db.insert_match(conn, 100, {"matchId": 1000 + i, "playerA": {"playerId": 5, "name": "Steve Jones"},
                                    "playerB": {"playerId": 9, "name": "Bashar Hussain"},
                                    "scoreA": 7, "scoreB": 3})
    conn.commit()
    return conn


def test_names_resolve_conservatively() -> None:
    conn = _archive()
    r = lp.Resolver(conn)
    # Exact name, nationality irrelevant: a neutral athlete flying a US flag.
    assert r.resolve("Fedor Gorst", "us") == 1
    # A player who changed country is still the same full name.
    assert r.resolve("Thorsten Hohmann", "de") == 7
    # Nickname, dropped middle name, family-name-first order.
    assert r.resolve("Alexander Kazakis", "gr") == 2
    assert r.resolve("Emil Gangfløt", "no") == 3
    assert r.resolve("Kun Lin Wu", "tw") == 4
    # One substituted letter is fine; one inserted letter is not.
    assert r.resolve("Bashar Hussein", "iq") == 9
    assert r.resolve("Joseph Spencer", "uk") < 0
    # Two namesakes: the flag decides, and without a flag the record decides.
    assert r.resolve("Steve Jones", "wales") == 6
    r2 = lp.Resolver(conn)
    assert r2.resolve("Steve Jones", "") == 6  # the alias, once written, sticks
    # A nobody becomes a new player with the flag's country.
    new = r.resolve("Nguyễn Anh Tuấn", "vn")
    assert new < 0
    row = conn.execute("SELECT name, country FROM players WHERE player_id = ?", (new,)).fetchone()
    assert row["name"] == "Nguyễn Anh Tuấn" and row["country"] == "Vietnam"
    assert conn.execute("SELECT COUNT(*) FROM player_aliases").fetchone()[0] == 9
    print("  exact, nickname, order and one-letter matches resolve; the rest stay apart")


def test_duplicates_with_cuescore_are_skipped() -> None:
    conn = _archive()
    assert lp._already_archived(conn, 5, 9, 7, 3, "2024-01-01T00:00:00Z") is False  # no date on the archive side
    conn.execute("UPDATE matches SET played_at = '2024-06-01T12:00:00Z'")
    assert lp._already_archived(conn, 9, 5, 3, 7, "2024-06-03T00:00:00Z") is True
    assert lp._already_archived(conn, 5, 9, 7, 3, "2024-06-20T00:00:00Z") is False
    assert lp._already_archived(conn, 5, 9, 7, 4, "2024-06-01T00:00:00Z") is False
    print("  same players, score and week is one match; anything else is two")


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
