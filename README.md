# Ghost

An open pool rating system.

Every rating answers one question: **how would you do against the ghost?**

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

The engine is built and verified. Data collection is running.

```
GHOST  -  256 players, 477 matches, 145 iterations

  1. Albin Ouschan          691    56 games   Austria
  2. Shane Van Boening      677    58 games   United States
  3. Mario He               673    52 games   Austria
  ...
 11. Joshua Filler          638    40 games   Germany
 13. Darren Appleton        636    26 games   United Kingdom
```

That board came from a single tournament's raw scores. Nothing identified these
players as elite — the model sorted the world's best to the top on its own.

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

Every player recovered to within ~7 points on average. The suite also pins the
2:1 scale property, the decay curve, race probability coherence, and the
finiteness guarantee.

```sh
python tests/test_model.py
```

## Data

Results come from the [CueScore](https://cuescore.com) API, which serves full
tournament documents including per-match game scores. Critically, it exposes a
**stable numeric player ID**, so "S. Van Boening" / "Shane VanBoening" /
"Shane Van Boening" resolve to one person for free — normally the single nastiest
problem in building a rating system from scraped data.

There is no search or listing endpoint, so discovery snowballs outward:

```
a known pro event  ->  the players in it
a player profile   ->  the other events they played
an organizer page  ->  that tour's whole season
the browse page    ->  whatever is happening now
```

Starting from pro brackets means the graph grows outward from the top of the
game.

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
python -m ghost crawl --events 40           # pull tournaments into the archive
python -m ghost crawl --pages 5 --expand    # discover events, snowball to players
python -m ghost status                      # what's in the archive

python -m ghost rate --top 40 --min-robustness 100
python -m ghost rate --anchor "Van Boening=800"   # put it on a familiar scale
python -m ghost odds "Ouschan" "Filler" --race 9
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
  model.py      Bradley-Terry solver, decay, race odds   (no dependencies)
  db.py         SQLite archive schema and writes
  cuescore.py   rate-limited, robots-respecting client
  crawl.py      snowball discovery over the frontier
  cli.py        commands
tests/
  test_model.py verification suite
```

Pure standard library — no pip install, nothing to break.

## Roadmap

- [x] Rating engine, verified against known ground truth
- [x] CueScore ingestion with a permanent local archive
- [x] Snowball crawler with a resumable frontier
- [x] Matchup odds and fair-race handicapping
- [ ] Scale the crawl — full tour histories, thousands of events
- [ ] Static site generation, published free on GitHub Pages
- [ ] Rating history charts from the snapshot table
- [ ] Per-discipline ratings — something FargoRate does not offer

## On that last point

FargoRate folds 8-ball, 9-ball, 10-ball and one pocket into one number, on the
grounds that the skills correlate too tightly to be worth separating. They are
probably right. But Ghost tags every match with its discipline, so the question
becomes testable rather than assumed — we can fit them separately and find out
who the specialists really are.

## Relationship to FargoRate

Ghost is an independent implementation built from published descriptions of how
rating systems like this work, using publicly available tournament results. It
takes no data from FargoRate and is not affiliated with them. The scale
convention is shared deliberately, so the numbers mean something to people who
already know the sport.

FargoRate is the established system with vastly more data behind it. This is a
hobby project that shows its work.
