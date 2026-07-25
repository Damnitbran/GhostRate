"""Cross-check: does the website compute the same numbers as the engine?

The published page reimplements the model in JavaScript so the matchup tool works
without a server. Two implementations of the same maths is two chances to be
wrong, and a silent divergence would mean the site quotes different odds than the
CLI for the same two players.

This extracts the real functions out of the generated page, runs them in node,
and compares against Python across a grid of ratings and race lengths.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ghost.model import fair_race, game_win_prob, race_win_prob  # noqa: E402

DOCS = Path(__file__).resolve().parents[1] / "docs"
PAGE = DOCS / "index.html"
FRAGMENT = DOCS / "artifact.html"

HARNESS = """
%s
const cases = %s;
const out = cases.map(c => {
  if (c.fn === "game")  return gameWinProb(c.a, c.b);
  if (c.fn === "race")  return raceWinProb(c.p, c.n, c.m);
  if (c.fn === "fair")  return fairRace(c.a, c.b, c.n);
});
console.log(JSON.stringify(out));
"""


def extract_functions(html: str) -> str:
    """Pull the three model functions out of the page, verbatim."""
    wanted = ("gameWinProb", "raceWinProb", "fairRace")
    script = html.split("<script>")[-1].split("</script>")[0]

    # Grab from each declaration up to the blank line before the next section.
    chunks = []
    for name in wanted:
        m = re.search(rf"^(const {name} =.*?;|function {name}\(.*?\n\}})",
                      script, re.S | re.M)
        if not m:
            raise AssertionError(f"could not find {name}() in the generated page")
        chunks.append(m.group(1))
    return "\n".join(chunks)


def test_page_javascript_parses() -> None:
    """The whole script block must be valid JavaScript.

    A syntax error here does not fail loudly - the browser stops at the broken
    statement and the page renders an empty board, which looks like "no data"
    rather than "broken". node --check parses without executing, so DOM
    references are fine.
    """
    if not PAGE.exists():
        raise AssertionError(f"{PAGE} missing - run: python -m ghost publish")

    html = PAGE.read_text(encoding="utf-8")
    script = html.split("<script>")[-1].split("</script>")[0]
    assert len(script) > 500, "script block looks truncated"

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.js"
        path.write_text(script, encoding="utf-8")
        proc = subprocess.run([_node(), "--check", str(path)],
                              capture_output=True, text=True)
    if proc.returncode:
        raise AssertionError(f"page JavaScript does not parse:\n{proc.stderr.strip()}")

    # Unresolved template placeholders would render as literal text on the page.
    leftovers = re.findall(r"<!--[A-Z_]+-->", html)
    assert not leftovers, f"unsubstituted placeholders in the page: {set(leftovers)}"

    print(f"  {len(script):,} chars of JavaScript parse; no stray placeholders")


def test_hosted_fragment_is_complete() -> None:
    """The hosted preview is a different build and was going untested.

    artifact.html is cut out of the full page by string splitting, so a change to
    the document scaffolding could silently ship a fragment missing its styles or
    its script - and only the hosted copy would break, not the one being tested.
    """
    if not FRAGMENT.exists():
        raise AssertionError(f"{FRAGMENT} missing - run: python -m ghost publish --fragment")

    frag = FRAGMENT.read_text(encoding="utf-8")

    for tag in ("<!doctype", "<html", "<head>", "<body>"):
        assert tag not in frag.lower(), \
            f"fragment must not carry its own {tag} - the host supplies the skeleton"

    assert frag.lstrip().startswith("<style>"), "fragment should lead with its styles"
    for needed in ("</style>", "<script>", "</script>", 'id="board"', 'id="pa"'):
        assert needed in frag, f"fragment is missing {needed}"

    script = frag.split("<script>")[-1].split("</script>")[0]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "frag.js"
        path.write_text(script, encoding="utf-8")
        proc = subprocess.run([_node(), "--check", str(path)],
                              capture_output=True, text=True)
    if proc.returncode:
        raise AssertionError(f"fragment JavaScript does not parse:\n{proc.stderr.strip()}")

    assert not re.findall(r"<!--[A-Z_]+-->", frag), "unsubstituted placeholders in the fragment"
    print(f"  fragment is {len(frag) / 1024:.0f} KB, self-contained, parses")


def test_js_matches_python() -> None:
    if not PAGE.exists():
        raise AssertionError(f"{PAGE} missing - run: python -m ghost publish")

    js = extract_functions(PAGE.read_text(encoding="utf-8"))

    cases, expected = [], []
    for a in (400, 500, 620, 700, 812):
        for b in (400, 555, 700, 790):
            cases.append({"fn": "game", "a": a, "b": b})
            expected.append(game_win_prob(a, b))

    for p in (0.5, 0.55, 0.667, 0.8, 0.93):
        for n, m in ((5, 5), (9, 9), (9, 6), (11, 3), (13, 13), (7, 1)):
            cases.append({"fn": "race", "p": p, "n": n, "m": m})
            expected.append(race_win_prob(p, n, m))

    for a in (700, 812):
        for b in (450, 600, 690):
            for n in (5, 9, 13):
                cases.append({"fn": "fair", "a": a, "b": b, "n": n})
                expected.append(float(fair_race(a, b, n)))

    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "harness.mjs"
        script.write_text(HARNESS % (js, json.dumps(cases)), encoding="utf-8")
        proc = subprocess.run([_node(), str(script)], capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(f"node failed:\n{proc.stderr.strip()}")

    got = json.loads(proc.stdout)
    assert len(got) == len(expected), f"{len(got)} results for {len(cases)} cases"

    worst, worst_case = 0.0, None
    for case, want, have in zip(cases, expected, got):
        diff = abs(want - have)
        if diff > worst:
            worst, worst_case = diff, (case, want, have)
        assert diff < 1e-9, f"{case}: python {want!r} vs js {have!r}"

    print(f"  {len(cases)} cases cross-checked against node, max divergence {worst:.2e}")
    if worst_case:
        case, want, have = worst_case
        print(f"  worst: {case['fn']} -> py {want:.12f} / js {have:.12f}")


def _node() -> str:
    for candidate in ("node", "node.exe"):
        try:
            subprocess.run([candidate, "--version"], capture_output=True, check=True)
            return candidate
        except (OSError, subprocess.CalledProcessError):
            continue
    raise AssertionError("node not found - cannot cross-check the site maths")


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
