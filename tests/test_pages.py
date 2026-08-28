"""The generated website.

SEO failures are silent. A page with a duplicated title, a missing canonical, or
no inbound links does not error - it just never ranks, and you find out months
later. These assert the things that would otherwise fail quietly.

Run `python -m ghost build --out site` first.
"""

from __future__ import annotations

import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SITE = Path(__file__).resolve().parents[1] / "site"


def pages() -> list[Path]:
    return sorted(SITE.rglob("index.html"))


def need_site():
    if not SITE.exists() or not pages():
        raise AssertionError(f"{SITE} not built - run: python -m ghost build --out site")


def tag(html: str, pattern: str) -> str | None:
    m = re.search(pattern, html, re.S | re.I)
    return m.group(1).strip() if m else None


def test_every_page_is_indexable() -> None:
    """Title, description and canonical on all of them, or it will not rank."""
    need_site()
    missing = collections.defaultdict(list)
    for p in pages():
        html = p.read_text(encoding="utf-8")
        rel = p.relative_to(SITE).as_posix()
        if not tag(html, r"<title>(.*?)</title>"):
            missing["title"].append(rel)
        if not tag(html, r'<meta name="description" content="(.*?)"'):
            missing["description"].append(rel)
        if not tag(html, r'<link rel="canonical" href="(.*?)"'):
            missing["canonical"].append(rel)
        if "<h1" not in html:
            missing["h1"].append(rel)

    for what, bad in missing.items():
        assert not bad, f"{len(bad)} pages missing {what}, e.g. {bad[:3]}"
    print(f"  {len(pages()):,} pages all carry title, description, canonical and h1")


def test_titles_and_canonicals_are_unique() -> None:
    """Duplicate titles make search engines pick one page and drop the rest."""
    need_site()
    titles, canons = collections.Counter(), collections.Counter()
    for p in pages():
        html = p.read_text(encoding="utf-8")
        titles[tag(html, r"<title>(.*?)</title>")] += 1
        canons[tag(html, r'<link rel="canonical" href="(.*?)"')] += 1

    dupe_titles = [t for t, n in titles.items() if n > 1]
    dupe_canons = [c for c, n in canons.items() if n > 1]
    assert not dupe_titles, f"{len(dupe_titles)} duplicated titles, e.g. {dupe_titles[:3]}"
    assert not dupe_canons, f"{len(dupe_canons)} duplicated canonicals, e.g. {dupe_canons[:3]}"
    print(f"  {len(titles):,} distinct titles, {len(canons):,} distinct canonical URLs")


def test_player_pages_are_not_thin() -> None:
    """A page that says nothing is worse than no page at all."""
    need_site()
    player_pages = [p for p in pages() if p.parent.parent.name == "player"]
    assert player_pages, "no player pages were generated"

    thin = []
    for p in player_pages:
        html = p.read_text(encoding="utf-8")
        text = re.sub(r"<script.*?</script>", " ", html, flags=re.S)
        text = re.sub(r"<style.*?</style>", " ", text, flags=re.S)
        words = len(re.sub(r"<[^>]+>", " ", text).split())
        if words < 120:
            thin.append((p.relative_to(SITE).as_posix(), words))

    assert not thin, f"{len(thin)} thin player pages, e.g. {thin[:3]}"
    print(f"  {len(player_pages):,} player pages, all with real content")


def test_pages_link_to_each_other() -> None:
    """Orphan pages do not get crawled. Opponents must be links."""
    need_site()
    player_pages = [p for p in pages() if p.parent.parent.name == "player"]

    linked, orphans = 0, []
    for p in player_pages:
        html = p.read_text(encoding="utf-8")
        outbound = set(re.findall(r'href="/player/([^"/]+)/"', html))
        outbound.discard(p.parent.name)
        if outbound:
            linked += 1
        else:
            orphans.append(p.parent.name)

    ratio = linked / len(player_pages)
    assert ratio > 0.5, (f"only {ratio:.0%} of player pages link to another player; "
                         f"the rest are orphans, e.g. {orphans[:3]}")
    print(f"  {ratio:.0%} of player pages link out to other players")


def test_sitemap_matches_what_was_built() -> None:
    need_site()
    sm = SITE / "sitemap.xml"
    assert sm.exists(), "no sitemap.xml"
    locs = re.findall(r"<loc>(.*?)</loc>", sm.read_text(encoding="utf-8"))
    assert locs, "sitemap is empty"

    paths = {re.sub(r"^https?://[^/]+", "", u) for u in locs}
    built = set()
    for p in pages():
        rel = p.relative_to(SITE).parent.as_posix()
        built.add("/" if rel == "." else f"/{rel}/")

    missing = built - paths
    extra = paths - built
    assert not missing, f"{len(missing)} built pages absent from the sitemap, e.g. {list(missing)[:3]}"
    assert not extra, f"{len(extra)} sitemap URLs with no page, e.g. {list(extra)[:3]}"

    robots = (SITE / "robots.txt")
    assert robots.exists() and "Sitemap:" in robots.read_text(encoding="utf-8"), \
        "robots.txt must point at the sitemap"
    print(f"  sitemap lists all {len(locs):,} pages, robots.txt points at it")


def test_stylesheet_is_shared_not_inlined() -> None:
    """The reason for a multi-page build in the first place."""
    need_site()
    sheets = list(SITE.glob("style.*.css"))
    assert sheets, "no shared stylesheet"
    assert len(sheets) == 1, f"more than one stylesheet left behind: {[s.name for s in sheets]}"
    css = sheets[0]

    inlined = [p.relative_to(SITE).as_posix() for p in pages()
               if "<style>" in p.read_text(encoding="utf-8")]
    assert not inlined, f"{len(inlined)} pages inline their own CSS, e.g. {inlined[:3]}"

    sizes = [p.stat().st_size for p in pages()]
    avg = sum(sizes) / len(sizes) / 1024
    assert avg < 40, f"average page is {avg:.0f} KB, which suggests something is inlined"
    print(f"  shared stylesheet {css.name} ({css.stat().st_size / 1024:.0f} KB); "
          f"average page {avg:.1f} KB")


def test_interactive_pages_actually_run() -> None:
    """Parsing is not enough - the script has to execute without throwing.

    Regression: the calculator referenced a DEFAULTS constant that was never
    defined. It parsed perfectly, so a syntax check passed, and every visitor
    got a ReferenceError that killed the whole script. Selecting players did
    nothing at all, and nothing in the build complained.

    So the page's JavaScript is executed here against a small DOM stub. Anything
    that throws on load fails the test.
    """
    import json
    import subprocess
    import tempfile

    need_site()
    interactive = [p for p in pages()
                   if "<script>" in p.read_text(encoding="utf-8")]
    assert interactive, "no interactive pages found"

    # A stub, not a browser. It has to answer everything a real element would,
    # or it reports bugs that do not exist - querySelector was missing at first
    # and blamed the page for it.
    stub = r"""
function el(id) {
  const node = {
    // A plausible value, not an empty string: a real select always has one,
    // and an empty one made pages look broken that were not.
    id, value: "16", textContent: "", innerHTML: "", hidden: false, disabled: false,
    style: {}, dataset: {}, options: [], children: [],
    appendChild() {}, remove() {}, insertAdjacentHTML() {}, focus() {},
    addEventListener() {}, dispatchEvent() {}, closest() { return null; },
    getBoundingClientRect() { return { width: 0, height: 0 }; },
    classList: { add() {}, remove() {}, contains() { return false; } },
  };
  node.querySelector = () => el("stub");
  node.querySelectorAll = () => [];
  return node;
}
globalThis.document = {
  getElementById: el,
  createElement: el,
  querySelector: () => el("stub"),
  querySelectorAll: () => [],
  addEventListener() {},
  body: el("body"),
};
globalThis.window = globalThis;
globalThis.dataLayer = [];
globalThis.Event = class { constructor(t) { this.type = t; } };
globalThis.location = { reload() {} };
globalThis.setTimeout = (fn) => { try { fn(); } catch (e) { throw e; } };
globalThis.clearTimeout = () => {};

// Serve site-relative URLs from the build on disk, so the code that consumes a
// response is exercised too - not just the code that asks for one.
const __fs = await import("node:fs");
const __site = process.env.GHOST_SITE;
globalThis.fetch = async (url) => {
  const file = __site + String(url).split("?")[0];
  const body = __fs.readFileSync(file, "utf-8");
  return { ok: true, json: async () => JSON.parse(body), text: async () => body };
};
"""

    # Every page carries the analytics snippet, and 2,500 player pages carry
    # nothing else. Launching node once per page took 25 minutes and tripped
    # the per-process timeout on a busy machine, so identical scripts run
    # once and the verdict applies to every page that shares them.
    by_script: dict[str, list[Path]] = {}
    for page in interactive:
        html = page.read_text(encoding="utf-8")
        script = html.split("<script>")[-1].split("</script>")[0]
        by_script.setdefault(script, []).append(page)

    failures = []
    for script, sharing in by_script.items():
        page = sharing[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.mjs"
            path.write_text(stub + "\n" + script, encoding="utf-8")
            import os
            env = {**os.environ, "GHOST_SITE": str(SITE)}
            proc = subprocess.run([_node_bin(), str(path)], env=env,
                                  capture_output=True, text=True, timeout=120)
        if proc.returncode:
            first = (proc.stderr or "").strip().splitlines()
            msg = next((l for l in first if "Error" in l), first[0] if first else "?")
            name = page.relative_to(SITE).as_posix()
            if len(sharing) > 1:
                name += f" (and {len(sharing) - 1:,} pages with the same script)"
            failures.append((name, msg.strip()))

    assert not failures, "pages threw on load:\n" + "\n".join(
        f"    {name}: {err}" for name, err in failures)
    print(f"  {len(interactive):,} interactive page(s), "
          f"{len(by_script)} distinct script(s), execute cleanly")


def _node_bin() -> str:
    import subprocess
    for candidate in ("node", "node.exe"):
        try:
            subprocess.run([candidate, "--version"], capture_output=True, check=True)
            return candidate
        except (OSError, subprocess.CalledProcessError):
            continue
    raise AssertionError("node not found")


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
