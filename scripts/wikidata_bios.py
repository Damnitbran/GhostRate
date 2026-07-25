"""Pull player biographies from Wikidata.

CueScore carries no biography at all - no birthday, no hometown, and the city
field is empty for every professional. Wikidata has it for the notable end of
the sport, under CC0, which means it is free to reuse with attribution to
nobody in particular.

One SPARQL query fetches every human Wikidata knows to be a pool player, which
is a few thousand rows, and matching happens locally. That is a single request
rather than one per player, and it is what the endpoint is for.

Matching is deliberately strict. "Steve Jones" on Wikidata is an English
guitarist, and this archive contains three different Steve Joneses, so a name
that is ambiguous on either side is skipped rather than guessed at. A wrong
birthday on a real person's profile is worse than a blank one.

    python scripts/wikidata_bios.py            # match and store
    python scripts/wikidata_bios.py --dry-run  # show what it would do
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghost import db  # noqa: E402

ENDPOINT = "https://query.wikidata.org/sparql"
# Wikidata asks for a descriptive agent with a contact address, and blocks
# generic ones. Being identifiable is the price of using a free service.
USER_AGENT = "GhostRate/0.1 (https://ghostratepool.web.app; pool ratings project)"

# Q5 human, Q3341285 the sport of pool, Q20540007 the occupation pool player.
QUERY = """
SELECT ?item ?itemLabel ?dob ?dod ?birthplaceLabel ?citizenLabel WHERE {
  ?item wdt:P31 wd:Q5 .
  { ?item wdt:P641 wd:Q3341285 } UNION { ?item wdt:P106 wd:Q20540007 }
  OPTIONAL { ?item wdt:P569 ?dob }
  OPTIONAL { ?item wdt:P570 ?dod }
  OPTIONAL { ?item wdt:P19 ?birthplace }
  OPTIONAL { ?item wdt:P27 ?citizen }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,de,es,fr,nl,pl,fi,lt,lv". }
}
"""


def normalise(name: str) -> str:
    """Fold to something two spellings of the same person share."""
    folded = unicodedata.normalize("NFKD", name)
    ascii_only = folded.encode("ascii", "ignore").decode("ascii")
    return " ".join(ascii_only.lower().split())


def fetch_pool_players() -> list[dict]:
    url = f"{ENDPOINT}?{urllib.parse.urlencode({'query': QUERY, 'format': 'json'})}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/sparql-results+json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.load(r)

    rows = []
    for b in data["results"]["bindings"]:
        qid = b["item"]["value"].rsplit("/", 1)[-1]
        label = b.get("itemLabel", {}).get("value", "")
        if not label or label == qid:
            continue  # unlabelled item, nothing to match on
        rows.append({
            "qid": qid,
            "name": label,
            "dob": (b.get("dob", {}).get("value") or "")[:10],
            "dod": (b.get("dod", {}).get("value") or "")[:10],
            "birthplace": b.get("birthplaceLabel", {}).get("value", ""),
            "citizenship": b.get("citizenLabel", {}).get("value", ""),
        })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--db", default=str(db.DEFAULT_DB))
    args = ap.parse_args()

    print("querying Wikidata for pool players ...", flush=True)
    rows = fetch_pool_players()
    print(f"  {len(rows):,} pool players on Wikidata")

    # Collapse by normalised name. Anything claimed by two different people is
    # unusable - we cannot tell which one our result belongs to.
    by_name: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_name[normalise(r["name"])].append(r)
    ambiguous_wd = {k for k, v in by_name.items() if len({x["qid"] for x in v}) > 1}
    print(f"  {len(ambiguous_wd)} names claimed by more than one Wikidata person")

    conn = db.connect(args.db)
    cols = {c["name"] for c in conn.execute("PRAGMA table_info(players)")}
    for col, decl in (("wikidata_id", "TEXT"), ("born", "TEXT"),
                      ("died", "TEXT"), ("birthplace", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE players ADD COLUMN {col} {decl}")
    conn.commit()

    ours = conn.execute(
        """SELECT p.player_id, p.name, p.country,
                  (SELECT COUNT(*) FROM matches m
                    WHERE m.player_a = p.player_id OR m.player_b = p.player_id) AS played
             FROM players p"""
    ).fetchall()

    # Our own duplicates are just as dangerous as theirs.
    mine: dict[str, list] = defaultdict(list)
    for r in ours:
        mine[normalise(r["name"])].append(r)

    matched, skipped_ambiguous, no_data = 0, 0, 0
    updates = []
    for key, group in mine.items():
        if key not in by_name:
            continue
        if key in ambiguous_wd or len(group) > 1:
            skipped_ambiguous += len(group)
            continue
        wd = by_name[key][0]
        if not (wd["dob"] or wd["birthplace"]):
            no_data += 1
            continue
        row = group[0]
        updates.append((wd["qid"], wd["dob"] or None, wd["dod"] or None,
                        wd["birthplace"] or None, row["player_id"]))
        matched += 1
        if matched <= 12:
            born = wd["dob"] or "?"
            where = wd["birthplace"] or "?"
            print(f"    {row['name'][:26]:<26} born {born:<11} {where[:28]:<28} "
                  f"({row['played']} matches)")

    print(f"\n  matched {matched}, skipped {skipped_ambiguous} as ambiguous, "
          f"{no_data} had no usable facts")

    if args.dry_run:
        print("  dry run, nothing written")
        return 0

    conn.executemany(
        """UPDATE players SET wikidata_id = ?, born = ?, died = ?, birthplace = ?
            WHERE player_id = ?""", updates)
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM players WHERE born IS NOT NULL").fetchone()[0]
    print(f"  stored; {total} players now have a birth date")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
