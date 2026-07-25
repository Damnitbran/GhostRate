"""A deliberately polite CueScore client.

We are a guest on someone else's server. Their robots.txt asks for an 8 second
crawl delay on the website, so that is what we use for HTML discovery. The API
lives on a separate host and serves one prepared JSON document per request, so
it gets a lighter delay - but still a real one.

Being well behaved is not just etiquette here: a crawler that gets itself
blocked stops being a data source.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.cuescore.com"
WEB = "https://cuescore.com"

USER_AGENT = "ghost-rating/0.1 (open pool rating project; +https://github.com/)"

WEB_DELAY = 8.0   # cuescore.com robots.txt: Crawl-delay: 8
API_DELAY = 1.5   # separate host, no published delay - we pick a courteous one

TOURNAMENT_LINK = re.compile(r"/tournament/([^/\"'?\s]+)/(\d+)")
PLAYER_LINK = re.compile(r"/player/([^/\"'?\s]+)/(\d+)")


class RateLimiter:
    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._last = 0.0

    def wait(self) -> None:
        gap = time.monotonic() - self._last
        if gap < self.delay:
            time.sleep(self.delay - gap)
        self._last = time.monotonic()


class CueScore:
    def __init__(self, *, web_delay: float = WEB_DELAY, api_delay: float = API_DELAY,
                 timeout: float = 30.0, verbose: bool = True) -> None:
        self.api_limit = RateLimiter(api_delay)
        self.web_limit = RateLimiter(web_delay)
        self.timeout = timeout
        self.verbose = verbose

    # --- transport ---------------------------------------------------------

    def _get(self, url: str, limiter: RateLimiter, *, retries: int = 3) -> bytes | None:
        for attempt in range(1, retries + 1):
            limiter.wait()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 503) and attempt < retries:
                    backoff = limiter.delay * (2**attempt)
                    self._log(f"  HTTP {e.code}, backing off {backoff:.0f}s")
                    time.sleep(backoff)
                    continue
                self._log(f"  HTTP {e.code} for {url}")
                return None
            except Exception as e:  # network hiccup
                if attempt < retries:
                    time.sleep(limiter.delay * attempt)
                    continue
                self._log(f"  {type(e).__name__} for {url}")
                return None
        return None

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    # --- API ---------------------------------------------------------------

    def tournament(self, tournament_id: int | str) -> dict | None:
        """Full tournament document, including every match and score."""
        raw = self._get(f"{API}/tournament/?id={tournament_id}", self.api_limit)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or "error" in data:
            return None
        return data

    # --- website (discovery only) ------------------------------------------

    def _page(self, path: str) -> str | None:
        raw = self._get(urllib.parse.urljoin(WEB, path), self.web_limit)
        return raw.decode("utf-8", "replace") if raw else None

    def tournament_ids_on(self, path: str) -> list[int]:
        """Every tournament id linked from a page (organizer, player, browse)."""
        html = self._page(path)
        if not html:
            return []
        seen, out = set(), []
        for _name, tid in TOURNAMENT_LINK.findall(html):
            tid = int(tid)
            if tid not in seen:
                seen.add(tid)
                out.append(tid)
        return out

    def player_ids_on(self, path: str) -> list[int]:
        html = self._page(path)
        if not html:
            return []
        seen, out = set(), []
        for _name, pid in PLAYER_LINK.findall(html):
            pid = int(pid)
            if pid not in seen:
                seen.add(pid)
                out.append(pid)
        return out

    def browse(self) -> list[int]:
        return self.tournament_ids_on("/tournaments/")


def finished_matches(tournament: dict):
    """Yield the matches from a tournament document that actually got played."""
    for m in tournament.get("matches") or []:
        a, b = m.get("scoreA"), m.get("scoreB")
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            continue
        if (a or 0) + (b or 0) <= 0:
            continue
        yield m
