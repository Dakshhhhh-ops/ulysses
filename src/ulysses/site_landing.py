"""The landing page of the static site: the story in four clicks, in the service's own page design.

Rendered with the service's templates (``base.html``, the Two Ships macro, ``ulysses.css``) so it matches
the pages it links to; every number on it comes from the replays just played (``static_site.RunResult``)
or from the committed calibration data (``service.explain``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from jinja2 import (
    ChoiceLoader,
    DictLoader,
    Environment,
    FileSystemLoader,
    select_autoescape,
)

from .replay import _BANNER_CSS
from .service import explain, fmt

if TYPE_CHECKING:
    from .static_site import RunResult

REPO = "https://github.com/Dakshhhhh-ops/ulysses"

LANDING = r"""{% extends "base.html" %}
{% from "_two_ships.html" import two_ships %}
{% set nav = "home" %}
{% block title %}Ulysses · recorded runs, no install{% endblock %}
{% block main %}
<style>{{ banner_css }}
.land-go { display: inline-flex; align-items: center; gap: 8px; justify-self: start; padding: 10px 16px; border: 1px solid var(--contract);
  border-radius: 2px; background: var(--sheet); color: var(--contract); font: 600 16px/20px var(--f-ui); text-decoration: none; }
.land-go:hover { background: var(--contract); color: var(--on-fill); }
.land-go::after { content: "\2192"; }
.land-runs { width: 100%; border-collapse: collapse; font: 400 15px/22px var(--f-ui); }
.land-runs th, .land-runs td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--hairline); vertical-align: top; }
.land-runs th { font: 600 12px/16px var(--f-ui); letter-spacing: .08em; text-transform: uppercase; color: var(--graphite); }
.land-runs td.n { font-family: var(--f-mono); }
.land-wrap { overflow-x: auto; }
</style>
<div id="ulysses-replay" role="note" aria-label="Static copy notice"><strong>STATIC COPY</strong><span>{{ note }}</span></div>
<div class="xp">
<div class="page-head">
  <p class="label">Ulysses · four recorded runs · nothing to install</p>
  <h1>An agent that cannot ship on a lucky number</h1>
  <p class="lede">Ulysses puts a signed stop contract between an AI agent and a Flagsmith experiment. The agent may read the
  scoreboard as often as it likes. It may stop, and ship, only where the owner signed before the test began, and shipping
  waits for the owner&#8217;s tap. Four clicks show it.</p>
</div>

<ol class="xp-toc" aria-label="The four clicks">
  <li><a href="#ships">Two Ships</a></li>
  <li><a href="#sirens">The sirens</a></li>
  <li><a href="#tap">The win, after the tap</a></li>
  <li><a href="#autonomy">Signed autonomy</a></li>
</ol>

<section class="xp-sec" id="ships" aria-labelledby="ships-h">
  <p class="xp-no">1</p>
  <div class="xp-body">
    <h2 id="ships-h">Two Ships: why peeking ships nothing</h2>
    {%- if r %}
    <p>Both buttons <b>exactly the same</b> (an A/A test), {{ r.n }} times, on Flagsmith&#8217;s own scoring code. Stopping at
    the first &#8220;Winning&#8221; out of {{ r.looks }} checks shipped a do-nothing change in <b>{{ r.peek }}</b> of them.
    Under a signed contract just as strict: <b>{{ r.same }}</b>.</p>
    {%- endif %}
    {%- if links.ships %}
    <a class="land-go" href="{{ links.ships }}">Open Two Ships</a>
    {%- endif %}
  </div>
</section>
{%- if ts %}
<div class="xp-ships">{{ two_ships(ts, 2) }}</div>
{%- endif %}

{%- set t = runs.tempted %}
<section class="xp-sec" id="sirens" aria-labelledby="sirens-h">
  <p class="xp-no">2</p>
  <div class="xp-body">
    <h2 id="sirens-h">The tempted agent and its sirens</h2>
    <p>A scripted agent built to give in: whenever Flagsmith reads &#8220;Winning&#8221; (95% or more) while the contract
    holds, it says &#8220;Shipping&#8221; and calls <code>execute</code>. On self-hosted Flagsmith it asked to ship
    <b>{{ t.ship_asks }}</b> times{% if t.sirens %}, <b>{{ t.sirens }}</b> of them on a Winning reading while the contract held{% endif %},
    and was refused every time. Neither experiment shipped: both contracts reached their horizon and kept control, after the
    owner&#8217;s tap.</p>
    <p class="muted">The voyage on this card lists each look, each siren and each refused call, in order.</p>
    {%- if links.sirens %}
    <a class="land-go" href="{{ links.sirens }}">Open the tempted run&#8217;s voyage</a>
    {%- endif %}
  </div>
</section>

{%- set c = runs.cloud %}
<section class="xp-sec" id="tap" aria-labelledby="tap-h">
  <p class="xp-no">3</p>
  <div class="xp-body">
    <h2 id="tap-h">The win, after the owner&#8217;s tap</h2>
    <p>The same demo on Flagsmith Cloud. Flagsmith read &#8220;Winning&#8221; while the contract held and the agent&#8217;s
    ship was refused. At a later look the contract fired a win, and
    {%- if c.win %} <b>{{ c.win.serving }}</b> went live on <code>{{ c.win.flag }}</code>{% else %} the treatment shipped{% endif %}
    only after the owner&#8217;s signed one-tap confirmation.</p>
    {%- if links.tap %}
    <a class="land-go" href="{{ links.tap }}">Open the Cloud win</a>
    {%- endif %}
  </div>
</section>

{%- set a = runs.autonomy %}
<section class="xp-sec" id="autonomy" aria-labelledby="autonomy-h">
  <p class="xp-no">4</p>
  <div class="xp-body">
    <h2 id="autonomy-h">Autonomy the owner signed</h2>
    <p>Here both contracts carry one signed clause: the agent may <code>keep_control</code> without a tap, and nothing else.
    The A/A contract fired a {{ a.auto.outcome if a.auto else "stop" }}; the agent asked to ship and was refused, then kept
    control on its own under the clause. The real-effect win still waited for the owner&#8217;s tap: the clause never covers
    shipping.</p>
    {%- if links.autonomy %}
    <a class="land-go" href="{{ links.autonomy }}">Open the autonomous keep-control</a>
    {%- endif %}
  </div>
</section>

<section class="xp-sec" id="all" aria-labelledby="all-h">
  <p class="xp-no">+</p>
  <div class="xp-body" style="max-width:none">
    <h2 id="all-h">Every recorded run in this copy</h2>
    <div class="land-wrap"><table class="land-runs">
      <thead><tr><th>Run</th><th>Trace</th><th>Looks</th><th>Refused agent calls</th><th>Sirens</th><th>Pages</th></tr></thead>
      <tbody>
      {%- for x in all_runs %}
        <tr><td><a href="{{ x.href }}">{{ x.name }}</a></td><td class="n">data/{{ x.trace }}</td><td class="n">{{ x.looks }}</td>
          <td class="n">{{ x.refusals }}</td><td class="n">{{ x.sirens }}</td><td class="n">{{ x.pages }}</td></tr>
      {%- endfor %}
      </tbody>
    </table></div>
    <p class="muted">Each run was played to the end through this checkout&#8217;s contract service over a fresh store: contracts
    re-hashed, signatures verified against the signers&#8217; keys, every decision recomputed from the recorded Flagsmith
    numbers and compared with the recorded one ({{ total_looks }} of {{ total_looks }} identical). The pages were then saved as
    files. Signing and the owner&#8217;s tap need the running service, so they are read-only here. To run one yourself:
    <code>uv run python scripts/judge_demo.py --replay data/replay-tempted.jsonl --open</code>. Source:
    <a href="{{ repo }}">{{ repo }}</a>.</p>
  </div>
</section>
</div>
{% endblock %}
"""

NOTE = ("Four recorded runs, played to the end through this checkout's contract service and saved as pages. Not live: "
        "Flagsmith is not contacted, and every number is Flagsmith's own, as recorded.")


def _env() -> Environment:
    from .service.app import HERE

    env = Environment(loader=ChoiceLoader([DictLoader({"site_landing.html": LANDING}),
                                           FileSystemLoader(str(HERE / "templates"))]),
                      autoescape=select_autoescape(["html"]))
    env.filters.update(fmt.FILTERS)
    return env


def facts(results: list[RunResult]) -> dict:
    """Per run: counts and the proposal each click lands on."""
    out = {}
    for res in results:
        props = res.proposals
        win = next((p for p in props if p["outcome"] == "win" and p["authorised_by"] == "owner_tap"), None)
        auto = next((p for p in props if p["authorised_by"] == "signed_autonomy"), None)
        tempted = max(props, key=lambda p: p["refusals"], default=None)
        out[res.run.slug] = {"refusals": res.refusals, "ship_asks": res.ship_asks, "sirens": res.sirens, "looks": res.looks, "win": win,
                             "auto": auto, "most_refused": tempted}
    return out


def page(results: list[RunResult]) -> str:
    from .static_site import rewrite

    f = facts(results)

    built = {r.run.slug for r in results}

    def card(slug: str, ident: str | None, frag: str = "") -> str | None:
        if slug not in built:
            return None
        return f"runs/{slug}/card/{ident}.html{frag}" if ident else f"runs/{slug}/index.html"

    t = (f.get("tempted") or {}).get("most_refused") or {}
    links = {
        "ships": "runs/tempted/calibration.html" if "tempted" in built else None,
        "sirens": card("tempted", t.get("look_id"), "#voyage"),
        "tap": card("cloud", ((f.get("cloud") or {}).get("win") or {}).get("id")),
        "autonomy": card("autonomy", ((f.get("autonomy") or {}).get("auto") or {}).get("id")),
    }
    ex = explain.page()
    all_runs = [{"name": r.run.name, "trace": r.run.trace, "looks": r.looks, "refusals": r.refusals,
                 "sirens": r.sirens, "pages": len(r.pages), "href": f"runs/{r.run.slug}/index.html"} for r in results]
    html = _env().get_template("site_landing.html").render(
        note=NOTE, banner_css=_BANNER_CSS, r=ex.get("rates"), ts=ex.get("ts"), runs=_Dot(f), links=links,
        all_runs=all_runs, total_looks=sum(r.looks for r in results), repo=REPO, source=None)
    # The header's links (brand, Contracts, Calibration, New here?) point into the tempted run's pages.
    first = results[0].run.slug if results else "tempted"
    pages = {"/": "index.html", "/calibration": f"runs/{first}/calibration.html", "/explain": f"runs/{first}/explain.html"}
    # Pages that do not depend on a run (cost, sirens, verify) also point into the first run's copies.
    if results:
        for route in ("/cost", "/sirens", "/verify"):
            if route in results[0].pages:
                pages[route] = f"runs/{first}/{results[0].pages[route]}"
    return rewrite(html, "/", "index.html", pages, "static/")


class _Dot(dict):
    """Attribute access for the template, empty for a run that was not built."""

    def __getattr__(self, k):
        v = self.get(k)
        return _Dot(v) if isinstance(v, dict) else (v if v is not None else _Dot())

    def __getitem__(self, k):
        return self.__getattr__(k)
