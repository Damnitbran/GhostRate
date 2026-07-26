"""Tournament simulator.

The model turns two ratings into the chance of winning a rack. A knockout
bracket is that same question asked a few hundred times, so once the rating
scale is calibrated the tournament follows for free - and nothing else in pool
publishes it.

Ten thousand brackets run in the browser in well under a second, so there is no
server and no waiting. The interesting part is not the winner: it is how flat
the distribution is. Pool has enough variance that the best player in a 32-man
field is usually against the field, and seeing that as a number surprises people
who watch a lot of pool.
"""

from __future__ import annotations

import json

from .model import SCALE
from .theme import breadcrumbs, esc, shell

FIELD_SIZES = (8, 16, 32, 64)
RACES = (5, 7, 9, 11, 13)


def simulator_page(players: list[dict], slugs: dict[int, str],
                   css_href: str = "/style.css", index_href: str = "",
                   image: str = "") -> str:
    seeded = [
        {"id": p["id"], "n": p["name"], "r": round(p["rating"], 1),
         "c": p["cc"], "s": slugs.get(p["id"], "")}
        for p in players[:64]
    ]

    body = f"""
<div class="profile">
  <h1>Tournament simulator</h1>
  <p class="where">Who actually wins, over ten thousand brackets</p>
  <p class="bio">
    Every match is played rack by rack using the same probabilities the rest of
    the site quotes, then the whole bracket is replayed ten thousand times. The
    result is not a prediction of one tournament &mdash; it is what would happen
    if this field played the same event ten thousand times over.
  </p>
</div>

<section>
  <div class="matchup">
    <div class="controls">
      <select id="size" aria-label="Field size">
        {''.join(f'<option value="{n}"{" selected" if n == 16 else ""}>Top {n} field</option>' for n in FIELD_SIZES)}
      </select>
      <select id="race" aria-label="Race length">
        {''.join(f'<option value="{r}"{" selected" if r == 9 else ""}>Race to {r}</option>' for r in RACES)}
      </select>
      <button class="door primary" id="run" type="button">Run 10,000 tournaments</button>
    </div>
    <p class="caveat" id="simstatus">Seeded 1 v 16, 2 v 15 and so on, like a real draw.</p>
    <div id="results"></div>
  </div>
</section>

<section>
  <div class="head"><h2>Why the favourite's number is so low</h2></div>
  <div class="prose">
    <p>
      A player who wins <b>60%</b> of racks against everyone in the field still
      has to win five straight matches to take a 32-man event. Even at 70% per
      match that is 0.7<sup>5</sup>, or about one time in six.
    </p>
    <p>
      This is not the model being uncertain. It is pool being pool: the gap
      between the best player in the world and the fiftieth is real but small per
      rack, and a knockout format multiplies small edges into coin flips. It is
      why upsets in this sport are normal rather than remarkable, and why the
      same handful of names do not win everything.
    </p>
    <p>
      Longer races favour the better player. Run the same field at a race to 5
      and then at 13 to see how much.
    </p>
  </div>
</section>
"""

    script = f"""<script>
const SEEDED = {json.dumps(seeded, ensure_ascii=False, separators=(',', ':'))};
const $ = id => document.getElementById(id);
const gameWinProb = (a, b) => 1 / (1 + Math.pow(2, -(a - b) / {SCALE:.0f}));

// One race, rack by rack. Simulating the race rather than using a closed form
// keeps this honest about what is being modelled: a sequence of independent
// racks, which is exactly what the ratings are fitted on.
function playRace(ra, rb, target) {{
  const p = gameWinProb(ra, rb);
  let a = 0, b = 0;
  while (a < target && b < target) {{ Math.random() < p ? a++ : b++; }}
  return a === target;
}}

// Standard seeding: 1 plays the lowest seed, 2 the next lowest, and so on, so
// the bracket looks like a real draw rather than a random pairing.
function seedOrder(n) {{
  let order = [0];
  for (let size = 1; size < n; size *= 2) {{
    const next = [];
    for (const s of order) {{ next.push(s, size * 2 - 1 - s); }}
    order = next;
  }}
  return order;
}}

function simulate(field, race, runs) {{
  const wins = new Array(field.length).fill(0);
  const finals = new Array(field.length).fill(0);
  const semis = new Array(field.length).fill(0);
  const order = seedOrder(field.length);

  for (let run = 0; run < runs; run++) {{
    let alive = order.map(i => i);
    while (alive.length > 1) {{
      if (alive.length <= 4) for (const i of alive) semis[i]++;
      if (alive.length <= 2) for (const i of alive) finals[i]++;
      const next = [];
      for (let i = 0; i < alive.length; i += 2) {{
        const x = alive[i], y = alive[i + 1];
        next.push(playRace(field[x].r, field[y].r, race) ? x : y);
      }}
      alive = next;
    }}
    wins[alive[0]]++;
  }}
  return {{wins, finals, semis}};
}}

function run() {{
  // Fall back rather than trust the control: a select with no value would
  // otherwise simulate an empty field and fail on the first result.
  const n = +$("size").value || 16, race = +$("race").value || 9, runs = 10000;
  const field = SEEDED.slice(0, n);
  if (!field.length || field.length < n) {{
    $("simstatus").textContent = `Only ${{field.length}} rated players available.`;
    return;
  }}
  $("simstatus").textContent = "Running...";
  $("run").disabled = true;

  // Yield first so the button actually repaints before the loop blocks.
  setTimeout(() => {{
    const t0 = performance.now();
    const {{wins, finals, semis}} = simulate(field, race, runs);
    const ms = Math.round(performance.now() - t0);

    const rows = field.map((p, i) => ({{...p, w: wins[i], f: finals[i], s: semis[i]}}))
      .sort((a, b) => b.w - a.w);
    const best = rows[0].w || 1;

    $("results").innerHTML =
      '<div class="scroller"><table><thead><tr><th>#</th><th>Player</th><th></th>' +
      '<th class="num">Wins it</th><th class="num">Final</th><th class="num">Semi</th>' +
      '</tr></thead><tbody>' +
      rows.map((p, i) => {{
        const pct = (p.w / runs * 100);
        return `<tr><td class="rank">${{i + 1}}</td>` +
          `<td class="who">${{p.s ? `<a href="/player/${{p.s}}/">${{p.n}}</a>` : p.n}}</td>` +
          `<td class="cc">${{p.c}}</td>` +
          `<td class="num rating">${{pct < 1 ? pct.toFixed(1) : Math.round(pct)}}%` +
          `<span class="simbar" style="width:${{(p.w / best * 46).toFixed(1)}}px"></span></td>` +
          `<td class="num">${{Math.round(p.f / runs * 100)}}%</td>` +
          `<td class="num">${{Math.round(p.s / runs * 100)}}%</td></tr>`;
      }}).join("") + '</tbody></table></div>';

    const fav = rows[0];
    $("simstatus").innerHTML =
      `${{runs.toLocaleString()}} tournaments in ${{ms}} ms. ` +
      `<b>${{fav.n}}</b> is the most likely winner at ` +
      `<b>${{(fav.w / runs * 100).toFixed(1)}}%</b> &mdash; which means the field ` +
      `beats the favourite ${{(100 - fav.w / runs * 100).toFixed(1)}}% of the time.`;
    $("run").disabled = false;
  }}, 20);
}}

$("run").addEventListener("click", run);
$("size").addEventListener("change", run);
$("race").addEventListener("change", run);
run();
</script>"""

    return shell(
        title="Pool tournament simulator - who actually wins? | Ghost",
        description=("Simulate a pool tournament ten thousand times. Pick a field and "
                     "a race length and see every player's real chance of winning it, "
                     "built from ratings fitted to 70,000 tournament matches."),
        body=body,
        path="/simulator/",
        css_href=css_href,
        image=image,
        scripts=script,
        breadcrumb=breadcrumbs([("Board", "/"), ("Simulator", "")]),
    )
