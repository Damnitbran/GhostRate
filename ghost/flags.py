"""Country flags, downloaded once and served from our own domain.

Emoji flags are not an option: Windows does not render them at all, showing the
two letter code instead, so a large share of visitors would see "AT" where a
flag should be. Hotlinking someone else's flag CDN on every row of a thousand
pages is rude and fragile. So the SVGs are fetched once at build time, cached on
disk, and shipped with the site.

The home nations are deliberately separate. England, Scotland, Wales and
Northern Ireland are not ISO countries, but a pool player from Glasgow is
Scottish and would notice a Union Jack.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path

SOURCE = "https://flagcdn.com/{code}.svg"
USER_AGENT = "ghost-rating/0.1 (self-hosting flags; +https://ghostratepool.web.app)"

# Country name as CueScore reports it -> the code its flag is filed under.
# Anything absent simply renders without a flag, which is the correct outcome
# for entries like the neutral-athlete designation that has no flag at all.
FLAG_CODE = {
    "Albania": "al", "Algeria": "dz", "Antarctica": "aq", "Australia": "au",
    "Austria": "at", "Bangladesh": "bd", "Belgium": "be",
    "Bosnia and Herzegovina": "ba", "British Virgin Islands": "vg",
    "Bulgaria": "bg", "Canada": "ca", "Central African Republic": "cf",
    "China": "cn", "Chinese Taipei": "tw", "Croatia": "hr", "Cyprus": "cy",
    "Czech Republic": "cz", "Democratic Republic of the Congo": "cd",
    "Denmark": "dk", "Dominican Republic": "do", "England": "gb-eng",
    "Estonia": "ee", "Finland": "fi", "France": "fr", "Germany": "de",
    "Greece": "gr", "Guyana": "gy", "Honduras": "hn", "Hong Kong": "hk",
    "Hungary": "hu", "India": "in", "Indonesia": "id", "Iraq": "iq",
    "Ireland": "ie", "Italy": "it", "Jamaica": "jm", "Japan": "jp",
    "Kosovo": "xk", "Kuwait": "kw", "Latvia": "lv", "Lithuania": "lt",
    "Netherlands": "nl", "New Zealand": "nz", "Niger": "ne",
    "Norfolk Island": "nf", "North Macedonia": "mk",
    "Northern Ireland": "gb-nir", "Norway": "no", "Pakistan": "pk",
    "Palestinian Territory": "ps", "Peru": "pe", "Philippines": "ph",
    "Poland": "pl", "Portugal": "pt", "Romania": "ro", "Russia": "ru",
    "San Marino": "sm", "Saudi Arabia": "sa", "Scotland": "gb-sct",
    "Serbia": "rs", "Singapore": "sg", "Slovakia": "sk", "Slovenia": "si",
    "South Africa": "za", "South Korea": "kr", "Korea": "kr", "Spain": "es",
    "Suriname": "sr", "Sweden": "se", "Switzerland": "ch", "Syria": "sy",
    "Taiwan": "tw", "Thailand": "th", "Turkey": "tr", "Uganda": "ug",
    "Ukraine": "ua", "United Arab Emirates": "ae", "United Kingdom": "gb",
    "United States": "us", "Uruguay": "uy", "Vietnam": "vn",
    "Wales": "gb-wls", "Yemen": "ye", "Israel": "il", "Egypt": "eg",
    "Malaysia": "my", "Mexico": "mx", "Brazil": "br", "Argentina": "ar",
    "Colombia": "co", "Chile": "cl", "Iran": "ir", "Qatar": "qa",
    "Moldova": "md", "Belarus": "by", "Luxembourg": "lu", "Iceland": "is",
    "Malta": "mt", "Kazakhstan": "kz", "Puerto Rico": "pr",
    "Morocco": "ma", "Lebanon": "lb", "Jordan": "jo", "Oman": "om",
    "Venezuela": "ve", "Brunei": "bn", "Mongolia": "mn", "Costa Rica": "cr",
    "Guatemala": "gt", "Trinidad and Tobago": "tt", "Kyrgyzstan": "kg",
    "Botswana": "bw", "Eritrea": "er", "Mauritius": "mu", "Maldives": "mv",
    "Zambia": "zm", "Zimbabwe": "zw", "Bahrain": "bh", "Nepal": "np",
    "Sri Lanka": "lk", "Cambodia": "kh", "Laos": "la", "Myanmar": "mm",
    "Nigeria": "ng", "Kenya": "ke", "Ghana": "gh", "Tunisia": "tn",
    "Libya": "ly", "Panama": "pa", "Ecuador": "ec", "Bolivia": "bo",
    "Paraguay": "py", "Cuba": "cu", "Azerbaijan": "az", "Georgia": "ge",
    "Armenia": "am", "Uzbekistan": "uz", "Montenegro": "me",
    # No flag exists for competitors entered under neutral status, and
    # inventing one would be worse than showing none.
    "Athlete Individuel Neutral": None,
    "Athlete Individual Neutral": None,
    "Individual Neutral Athletes": None,
}


def code_for(country: str | None) -> str | None:
    if not country:
        return None
    return FLAG_CODE.get(country.strip())


def fetch_flags(countries, out_dir: Path, cache: Path) -> dict:
    """Ensure a flag SVG exists for every country we can name.

    Downloads are cached between builds, so a rebuild costs nothing and an
    offline build still works from whatever was fetched before.
    """
    cache.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    wanted, unknown = {}, []
    for country in sorted(set(countries)):
        if country not in FLAG_CODE:
            unknown.append(country)
            continue
        code = FLAG_CODE[country]
        if code:
            wanted[code] = country

    fetched, reused, failed = 0, 0, []
    for code in sorted(wanted):
        cached = cache / f"{code}.svg"
        if not cached.exists():
            try:
                req = urllib.request.Request(SOURCE.format(code=code),
                                             headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=25) as r:
                    body = r.read()
                if not body.lstrip().startswith(b"<svg"):
                    raise ValueError("not an SVG")
                cached.write_bytes(body)
                fetched += 1
            except (urllib.error.URLError, ValueError, OSError) as exc:
                failed.append((code, wanted[code], type(exc).__name__))
                continue
        else:
            reused += 1
        (out_dir / f"{code}.svg").write_bytes(cached.read_bytes())

    return {"fetched": fetched, "reused": reused, "failed": failed,
            "unknown": unknown, "count": len(wanted)}
