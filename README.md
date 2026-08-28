# Ghost

An open pool rating system. Live at **[ghostrating.com](https://ghostrating.com)**.

Ratings for 2,299 players built from 73,705 real tournament matches, a handicap
calculator, head to head records, and a tournament simulator. Free, no account,
and the whole method is published here so it can be checked rather than trusted.

- **[The board](https://ghostrating.com)** - who is rated where
- **[Handicap chart](https://ghostrating.com/handicap-chart/)** - fair races for any rating gap
- **[Tournament simulator](https://ghostrating.com/simulator/)** - 10,000 brackets, everyone's real chance of winning
- **[Find your own rating](https://ghostrating.com/my-rating/)** - from matches you have played
- **[How it works](https://ghostrating.com/how-it-works/)** - the method, including where it fails

---

## What it is

Ghost rates pool players from real tournament results. It is a from-scratch
implementation of the same statistics FargoRate is built on — a Bradley-Terry
model fitted by maximum likelihood over game-level data — with the whole
pipeline open, from raw brackets to published leaderboard.

A player's rating is the log of their latent strength, scaled so that:

> **100 rating points = 2:1 game odds.**

A 100-point favourite wins two games out of three. A 200-point favourite wins
four out of five. Everything else follows from that one property.

## Why "Ghost"

In pool, "playing the ghost" means playing an imaginary opponent who never
misses. It is the standard way to measure yourself when there is nobody to play.
A rating is exactly that: your strength measured against a phantom. The name is
the definition.

## Status

Working, verified out of sample, and still crawling.

```
3,865 players   883 events   26,525 matches   191,641 games
results spanning 2020 to today
```

The board, restricted to players whose opponents span at least eight countries:

```
     player                      rating   games  reach   country
  ---------------------------------------------------------------
  1. Aloysius Yapp                  663*    243    20    Singapore
  2. Albin Ouschan                  654*    295    23    Austria
  3. Pijus Labutis                  652*    285    22    Lithuania
  4. Olivér Szolnoki                651*    357    30    Hungary
  5. Joshua Filler                  651*    238    21    Germany
  6. Phil Burford                   650*    275     8    England
  7. Jayson Shaw                    648*    309    24    United Kingdom
  8. Denis Grabe                    647*    298    21    Estonia
```

Nothing in the data identifies any of these people as elite. The model is given
nothing but anonymous score lines and sorts the world's best to the top on its
own.

## How it works

### The model

Each player has a strength `r`. The chance A wins any single game against B is

```
P(A wins a game) = r_A / (r_A + r_B)          where  r = 2 ** (rating / 100)
```

Fitting means finding the ratings that make the observed results most likely.
Ghost solves this with the MM algorithm, which is guaranteed to converge and
runs in ~120 iterations on real data.

Three details matter:

**Time decay.** Games lose weight exponentially with a three-year half-life, the
same figure FargoRate uses — a three-year-old game counts half, six-year-old a
quarter. Nothing ever fully expires, because an old game may be the only thing
anchoring a rarely-seen opponent.

**A prior.** Every player gets a handful of pseudo-games against a fixed virtual
opponent. This stops an undefeated newcomer's rating running off to infinity,
pins the overall scale (Bradley-Terry leaves it undetermined), and keeps the
player graph connected so the fit is always well posed. Once a player has
hundreds of real games the prior is numerically irrelevant.

**Robustness.** The time-weighted count of games behind a rating. Under 200 a
rating is provisional and moves fast; past 200 it is established.

### Verification

The core test invents 60 players with secret true ratings, simulates 6,000 races
to 9 between them, throws the truth away, and asks the solver to reconstruct it:

```
players=60  matches=6000  iters=118
RMSE=7.3 pts   worst=15.3 pts
```

Every player recovered to within ~8 points on average. The suite also pins the
2:1 scale property, the decay curve, race probability coherence, the finiteness
guarantee, and that calibration never reorders anyone.

```sh
python run_tests.py            # everything
python tests/test_model.py     # or just one file
```

### Does it actually predict anything?

Recognising famous names at the top of a board is suggestive, not evidence. The
honest test is out-of-sample — fit on everything up to a cutoff date, then
predict matches played after it:

```sh
python scripts/backtest.py --prior-games 12 --min-robustness 60 --fit-temperature
```

Among players with a reasonable record, Ghost picks the match winner **68%** of
the time and beats a coin flip on per-game log loss, with calibration close to
the diagonal — when it says 70%, the favourite wins about 70%.

The per-game skill score is small (~1.4%), and that is not a defect being
glossed over: a single game of 9-ball between two tournament players genuinely
is near a coin flip. The signal lives in the aggregate over a race, which is
exactly why the model is fitted on game counts and reported as race odds.

Two findings came out of that backtest and changed the model:

**Ranking and prediction want different regularisation.** Light regularisation
ranks best; heavy regularisation calibrates best but wrecks the ranking, because
shrinkage scales with games played and the board reorders toward whoever
competed most rather than whoever played best. Sweeping the prior makes the
trade explicit:

| prior games | skill | picks winner |
| --- | --- | --- |
| 4 | +0.3% | 65.0% |
| 12 | — | 68.5% |
| 64 | +1.2% | 64.1% |

**Raw fitted gaps are too wide.** Unadjusted, a 100-point gap won about 60% of
games rather than the 66.7% the scale promises. Rather than carry a correction
factor at prediction time and publish a scale that does not mean what it says,
the fitted spread is compressed by a constant (`CALIBRATION`, currently 1.40) so
100 points genuinely is 2:1. It is a monotone transform, so nobody changes
places — there is a test asserting exactly that.

That constant is chosen on a validation window and then confirmed on matches it
never saw, because picking it on the same games used to report the score would
be circular. Re-measure it as the archive grows.

## Two ways a leaderboard lies

Both of these were found by looking at a board that had just produced an
implausible world number one, and both are now handled.

### Handicap events

Bradley-Terry assumes every recorded game is an independent trial of who wins a
rack. Handicap formats break that: games get spotted rather than played, and race
targets differ by design.

At 8% of the archive they were not merely noisy — they manufactured a world
number one. A Latvian player whose entire record was a local handicap league sat
44 points clear of the field, and vanished from the top eight the moment those
events were excluded. CueScore flags them structurally (a handicapped tournament
carries a handicap object, an ordinary one an empty list), so detection does not
rely on guessing from event names — which matters, because the backfill found
handicapped events called things like "HALL OF FAME (2) 10BALL OPEN TOURNAMENT".

They are excluded by default. `ghost rate --include-handicap` puts them back.

### Closed circuits

Some circuits barely play anyone else. In this archive, 92% of Latvian matches
and 93% of Lithuanian ones are against their own countrymen. Those players are
genuinely strong, and the model has no way to know whether the pond is deep — the
whole cluster's position on the global scale hangs on the few matches that leave
it.

So every player carries two extra numbers:

- **reach** — how many countries their opponents come from
- **local** — the share of their games against their own countrymen

The difference is stark and immediately readable:

| player | rating | reach | local |
| --- | --- | --- | --- |
| Māris Vartiks | 678 | 2 | 86% |
| Māris Volajs | 658 | 3 | 94% |
| Aloysius Yapp | 665 | 20 | 0% |
| Albin Ouschan | 658 | 23 | 4% |
| Olivér Szolnoki | 653 | 30 | 0% |

The published board defaults to players whose opponents span at least five
countries, because a rating built on two cannot answer "who is best" globally.
The filter is a visible control, not a hidden one, and switching it to "any
circuit" shows everybody with the local-heavy rows flagged.

## Data

Results come from two places.

The bulk is the [CueScore](https://cuescore.com) API, which serves full
tournament documents including per-match game scores. Critically, it exposes a
**stable numeric player ID**, so "S. Van Boening" / "Shane VanBoening" /
"Shane Van Boening" resolve to one person for free — normally the single nastiest
problem in building a rating system from scraped data.

The elite events mostly are not there. Matchroom used CueScore for one season
and left, so the US Open, the World Pool Championship and the rest of the World
Nineball Tour, along with the WPA world championships, come from
[Liquipedia](https://liquipedia.net/lab/Billiards), where editors type every
bracket into a template that carries both names, both flags, the score and the
date. `ghost liquipedia` reads those through the MediaWiki API (batched,
revision-cached, one request every two seconds, as their terms ask) and files
the matches under the same schema. Liquipedia gives names rather than ids, so
each name is resolved against the archive once and the decision is written to
`player_aliases`: an exact name match wins, a conservative fuzzy match (dropped
middle name, nickname, family-name-first order, one substituted letter) wins
only when it points at exactly one person whose nationality does not argue, and
everyone else becomes a new player with a negative id. Matches the two sources
both hold are detected by players, score and date and stored once. Liquipedia
content is CC-BY-SA 3.0 and the site credits it.

There is no search or listing endpoint, so discovery snowballs outward. Leads are
not worth the same, and the ordering is the whole strategy:

| Lead | Cost | Yield |
| --- | --- | --- |
| **Organizer page** | 8s | ~10 events, all from one tour |
| **Browse page** | 8s | ~25 events, whatever is running now |
| **Event document** | 1.5s | hundreds of matches — *and names its own organizer* |
| **Player profile** | 8s | ~5 events, mostly ones we already have |

That third row is the one that matters. Every event document names who ran it, so
tour backbones surface for free without spending a single HTML request. It is how
Matchroom Pool was found — the European Open names them as organizer, and their
page immediately returned a 476-match event. Matchroom run the World
Championship, the US Open and the World Cup, which is exactly the crossover data
the connectivity gap needs.

Player profiles are the expensive, low-yield lead, so they are opt-in and worked
in order of how much a player has actually played. That crawls the pros first by
construction.

Events are immutable once played and are fetched exactly once, ever. Discovery
pages are the opposite — an organizer's page gains a tournament every time they
run one — so those reopen on a timer.

### Crawling politely

CueScore's `robots.txt` asks for an 8-second crawl delay, and Ghost honours it on
every website request. The API is a separate host with no published delay; we use
1.5s there. Everything fetched is mirrored permanently into local SQLite, so a
given match is requested exactly once, ever. Their API is explicitly beta —
"the dataset can change at any time" — which is another reason to keep our own
copy rather than depend on theirs.

This is not just etiquette. A crawler that gets itself blocked stops being a data
source.

## Usage

```sh
python -m ghost seed                        # prime the crawl frontier
python -m ghost crawl --events 200          # pull tournaments into the archive
python -m ghost crawl --pages 8 --players   # discover events, snowball to players
python -m ghost status                      # what's in the archive

python -m ghost rate --min-robustness 150 --min-reach 8
python -m ghost rate --discipline "9-Ball"        # one discipline instead
python -m ghost rate --anchor "Van Boening=800"   # put it on a familiar scale
python -m ghost odds "Ouschan" "Filler" --race 9
python -m ghost connectivity                # can these players be compared at all?
python -m ghost publish --out docs          # regenerate the site
```

`odds` gives the matchup and a fair race:

```
Albin Ouschan  691      Joshua Filler  638
gap 53 points -> Albin Ouschan wins 59.1% of games

fair race: Albin Ouschan to 9, Joshua Filler to 6
```

## Layout

```
ghost/
  model.py           Bradley-Terry solver, decay, race odds   (no dependencies)
  db.py              SQLite archive schema and writes
  cuescore.py        rate-limited, robots-respecting client
  crawl.py           snowball discovery over the frontier
  site.py            static site generation
  cli.py             commands
scripts/
  refresh.py         the whole pipeline: crawl -> rate -> publish
  deep_crawl.py      long-running crawl driver
tests/
  test_model.py      solver verified against known ground truth
  test_crawl.py      frontier ordering and refresh behaviour
  test_db.py         reach and local share, which decide who gets published
  test_site_math.py  the site's JS cross-checked against the engine in node
run_tests.py         all of the above
docs/                the generated site
```

Pure standard library — no pip install, nothing to break. (`test_site_math.py`
needs node, and skips nothing quietly if it is missing — it fails.)

## Roadmap

- [x] Rating engine, verified against known ground truth
- [x] CueScore ingestion with a permanent local archive
- [x] Liquipedia ingestion for the elite events CueScore does not carry
- [x] Snowball crawler with a resumable frontier
- [x] Matchup odds and fair-race handicapping
- [x] Connectivity diagnostic — does this leaderboard mean anything?
- [x] Static site generation, self-contained and free to host
- [x] One-command refresh: crawl, rate, publish
- [x] Out-of-sample backtest, and a scale calibrated to match it
- [x] Handicap events excluded; reach and local share exposed
- [x] Per-discipline ratings — something FargoRate does not offer
- [x] Historical ratings reconstructed by refitting at past dates
- [ ] Per-player pages with match history
- [ ] Rating trajectory charts, not just a trend number
- [ ] Keep crawling — the frontier still has thousands of leads

## Publishing it

```sh
gh auth login
python scripts/publish_to_github.py --name ghostrate
```

That creates the repository, pushes, and turns on GitHub Pages against `docs/`.
The page is one self-contained HTML file with the data inlined, so there is no
build step, no server, and nothing to keep running.

Afterwards, one command refreshes everything:

```sh
python scripts/refresh.py --events 300 --pages 10   # crawl, rate, publish
```

Everything it touches is idempotent — events are fetched once and cached forever,
the fit is deterministic, and the site is regenerated from scratch — so it is
safe to schedule and harmless to run twice.

## On that last point

FargoRate folds 8-ball, 9-ball, 10-ball and one pocket into one number, on the
grounds that the skills correlate too tightly to be worth separating. They are
probably right. But Ghost tags every match with its discipline, so the question
becomes testable rather than assumed — we can fit them separately and find out
who the specialists really are.

## Known limitations

**Split identities.** CueScore player ids are stable, which solves name matching
— but a person who has ended up with two accounts is two players to us, and both
records are thinner than the truth. `Vitalis Buinovskis` currently appears at 4
matches and at 28. Merging on name is not safe (there are three distinct
`Steve Jones`), so these are left alone rather than guessed at.

**Only pocket billiards counts.** The archive also holds Russian pyramid,
snooker, blackball, heyball and straight pool, because the same organisers run
them. They are excluded from the rating — a 100-point pyramid frame is not a
rack of 9-ball — but they are kept in the archive rather than discarded.

**Coverage is uneven.** CueScore is heavily used in some regions and barely in
others, so the field is not a uniform sample of world pool. The reach and local
numbers exist so this is visible rather than implicit.

**One rating, not a ranking of form.** Time decay means the number tracks recent
play, but it is not a season ranking and does not know about injuries, retirement
or who showed up to which event.

## Relationship to FargoRate

Ghost is an independent implementation built from published descriptions of how
rating systems like this work, using publicly available tournament results. It
takes no data from FargoRate and is not affiliated with them. The scale
convention is shared deliberately, so the numbers mean something to people who
already know the sport.

FargoRate is the established system with vastly more data behind it. This is a
hobby project that shows its work.
