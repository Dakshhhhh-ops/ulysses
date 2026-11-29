"""A static copy of finished replays: the real pages, crawled into a folder any web host can serve.

Each recorded run (``data/replay-*.jsonl``) is played to the end through the real contract service over a
fresh store (``replay.Replayer``, the same machinery as ``scripts/judge_demo.py --replay --no-hold``); then
the pages that service serves are fetched in-process and written to ``<out>/runs/<slug>/``, with every
internal link and asset rewritten to a relative path so the folder works from a sub-path such as GitHub
Pages. Every page keeps the amber REPLAY bar, which here says it is a static copy of a recorded run, and
the signing surface (sign, decline, confirm) is shown read-only: its buttons are disabled with a note that
there is no service behind a static copy. ``<out>/index.html`` is a landing page that tells the story in
four clicks.

New pages are one line: add the route to ``ROUTES`` (crawled for every run; a route the service does not
serve is skipped and listed in ``site.json``).
"""

from __future__ import annotations

import html as _html
import json
import posixpath
import re
import secrets
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from .replay import ReplayBanner, Replayer, load_trace

ROOT = Path(__file__).resolve().parents[2]
SERVICE = Path(__file__).resolve().parent / "service"
# The live calibration batch the README reports (judge_demo.REPLAY_CALIBRATION_TRACE).
CALIBRATION_TRACE = "live-72e1bc.jsonl"

# Routes crawled for every run, besides whatever the pages link to. One line per page.
ROUTES = [
    "/",
    "/calibration",
    "/calibration?tab=lab",
    "/calibration?tab=live",
    "/explain",
    "/cost",
    "/sirens",
    "/verify",
]
# Path prefixes that are pages (followed by the crawler); everything else internal is an API or an action.
PAGE_PREFIXES = ("/card/", "/sign/", "/calibration", "/explain", "/cost", "/sirens", "/verify")
# Query parameters dropped from crawled URLs (the read capability is not part of a static page's address).
DROP_QUERY = {"cap", "arrived", "tour"}


@dataclass(frozen=True)
class Run:
    slug: str
    trace: str  # file name under data/
    name: str  # short name on the landing page


RUNS = [
    Run("tempted", "replay-tempted.jsonl", "The tempted agent"),
    Run("cloud", "replay-cloud.jsonl", "Flagsmith Cloud"),
    Run("autonomy", "replay-autonomy.jsonl", "Signed autonomy"),
    Run("llm-openai", "replay-llm-openai.jsonl", "A language model as the agent"),
]

STATIC_NOTE = ("Static copy of a recorded run (data/{trace}), played to the end through this checkout's contract "
               "service and saved as pages; not live. Flagsmith is not contacted: every number is Flagsmith's own, "
               "as recorded. Signing and the owner's tap need the running service, so they are read-only here.")

READ_ONLY_CSS = (
    ".static-note{border:1px solid var(--amber);background:var(--hatch-amber),var(--sheet);padding:8px 12px;"
    "margin:12px 0;font:500 13px/18px var(--f-mono);color:var(--ink)}"
    ".static-note span{background:var(--sheet);padding:1px 4px}"
)


@dataclass
class RunResult:
    run: Run
    pages: dict[str, str] = field(default_factory=dict)  # url -> file (relative to the run folder)
    skipped: dict[str, int] = field(default_factory=dict)  # url -> status the service gave
    events: int = 0
    looks: int = 0
    mismatches: list[str] = field(default_factory=list)
    refusals: int = 0
    sirens: int = 0
    ship_asks: int = 0  # refused execute calls (asks to ship or to act) replayed from the trace
    # What the landing page links to: every proposal (id, look_id, outcome, action, authorised_by, serving,
    # flag, refusals on its contract), in the order the run made them.
    proposals: list[dict] = field(default_factory=list)
    title: str = ""


# ---- URLs and files -----------------------------------------------------------------------------


def canonical(url: str, base: str = "/") -> str | None:
    """The internal page URL ``url`` (as written on the page at ``base``) names, without capability/tour
    parameters; None if it is not a crawlable page."""
    if not url or url.startswith(("#", "mailto:", "data:", "javascript:")):
        return None
    parts = urlsplit(urljoin("http://testserver" + base, url))
    if (parts.scheme or parts.netloc) and parts.netloc not in ("127.0.0.1", "testserver", "localhost"):
        return None
    path = parts.path or "/"
    if not path.startswith("/"):
        return None
    if path != "/" and not path.startswith(PAGE_PREFIXES):
        return None
    if path in ("/card/", "/sign/"):
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in DROP_QUERY]
    return path + (("?" + urlencode(sorted(query))) if query else "")


def file_for(url: str) -> str:
    """Where a page URL is written, relative to the run folder: ``/`` -> index.html, ``/card/L-1`` ->
    card/L-1.html, ``/calibration?tab=lab`` -> calibration--tab-lab.html."""
    parts = urlsplit(url)
    path = parts.path.strip("/") or "index"
    stem = re.sub(r"[^A-Za-z0-9._/-]", "_", path)
    if parts.query:
        q = "-".join(f"{k}-{v}" for k, v in parse_qsl(parts.query, keep_blank_values=True))
        stem += "--" + re.sub(r"[^A-Za-z0-9._-]", "_", q)
    return stem + ".html"


def rel(from_file: str, to_file: str) -> str:
    """Relative link from one file to another, both relative to the same root."""
    return posixpath.relpath(to_file, posixpath.dirname(from_file) or ".")


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if k in ("href", "src", "action", "data-href") and v:
                self.urls.append(v)


def links(page: str) -> list[str]:
    p = _Links()
    p.feed(page)
    return p.urls


_ATTR = re.compile(r'''(\s(?:href|src|action|data-href)=)(["'])([^"']*)\2''')


def rewrite(page: str, this_url: str, this_file: str, pages: dict[str, str], static_prefix: str) -> str:
    """Rewrite internal links of ``page`` (written at ``this_file`` in the run folder) to relative files.

    ``static_prefix`` is the relative path from the run folder to the shared ``static/`` folder. A link to an
    internal page that was not crawled becomes a dead-end ``#`` with a title saying so (there are none in a
    full build; the crawl test asserts it).
    """
    up = rel(this_file, "x")[:-1]  # "../" * depth, or ""

    def sub(m: re.Match) -> str:
        pre, q, url = m.group(1), m.group(2), _html.unescape(m.group(3))
        if url.startswith("/static/"):
            return f"{pre}{q}{up}{static_prefix}{url[len('/static/'):]}{q}"
        frag = ""
        if "#" in url:
            url, frag = url.split("#", 1)
            frag = "#" + frag
            if not url:
                return m.group(0)
        c = canonical(url, this_url)
        if c is None:
            return m.group(0)
        if c in pages:
            return f"{pre}{q}{_html.escape(rel(this_file, pages[c]))}{_html.escape(frag)}{q}"
        return f'{pre}{q}#{q} data-static-missing="{_html.escape(c)}"'

    out = _ATTR.sub(sub, page)
    # The card page polls itself for a later card while a look holds; a static copy has nothing to poll.
    out = re.sub(r'\sdata-poll="[^"]*"', "", out)
    # Inline module scripts import the shared helpers from the site root.
    out = re.sub(r'''(\bfrom\s*|\bimport\s*\(\s*)(["'])/static/''', lambda m: f"{m.group(1)}{m.group(2)}{up}{static_prefix}",
                 out)
    return out


# The signing surface's write controls; everything else on a page (the bell's controls, copy buttons) works.
_ACTION_IDS = ("sign-btn", "confirm-btn", "decline-btn", "role")
_SIGNING_SCRIPT = re.compile(r'<script type="module">(?:(?!</script>).)*?postJson(?:(?!</script>).)*?</script>', re.DOTALL)


def read_only(page: str) -> str:
    """Disable the signing surface's actions (sign, decline, the owner's tap) and say why, without hiding
    what the page shows. The browser-key scripts behind them are dropped: there is no service to post to."""
    page = _SIGNING_SCRIPT.sub("", page)
    if not any(f'id="{i}"' in page for i in _ACTION_IDS):
        return page
    for i in _ACTION_IDS:
        page = page.replace(f'id="{i}"', f'id="{i}" disabled aria-disabled="true" '
                            'title="Static copy of a recorded run: no contract service to sign with"')
    note = ('<div class="static-note" role="note"><span>Static copy of a recorded run: there is no contract '
            'service behind this page, so signing, declining and the owner\'s tap are shown read-only. In the '
            'recorded run they were made with the signatures this page lists.</span></div>')
    page = page.replace("</head>", f"<style>{READ_ONLY_CSS}</style></head>", 1)
    i = page.find('<main id="main">')
    if i >= 0:
        j = i + len('<main id="main">')
        page = page[:j] + note + page[j:]
    return page


def back_link(page: str, this_file: str) -> str:
    """Add a link from the REPLAY bar back to the site's landing page (two folders above the run folder)."""
    i = page.find('id="ulysses-replay"')
    j = page.find("</div>", i) if i >= 0 else -1
    if j < 0:
        return page
    href = rel(this_file, "x")[:-1] + "../../index.html"
    return page[:j] + f' <a href="{href}" class="replay-home">All recorded runs</a>' + page[j:]


# ---- building -----------------------------------------------------------------------------------


def _play(run: Run, data: Path, work: Path) -> tuple[Replayer, dict]:
    header, events = load_trace(data / run.trace)
    run_dir = work / run.slug
    cal = data / CALIBRATION_TRACE
    if cal.exists():
        (run_dir / "calibration").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cal, run_dir / "calibration" / cal.name)
    span = float(header.get("recorded_span_s") or 0.0)
    # The clock is the replay clock; no wall-clock time reaches the pages beyond what a replay shows.
    r = Replayer(header, events, run_dir, public_url="http://testserver", speed=max(span / 120.0, 1.0), base=0.0)
    for _ in r.steps():
        pass
    return r, header


def build_run(run: Run, out: Path, *, data: Path, work: Path, routes: list[str] | None = None,
              log: Callable[[str], None] = lambda s: None) -> RunResult:
    from fastapi.testclient import TestClient

    from .service.app import create_app

    r, header = _play(run, data, work)
    res = RunResult(run, events=len(r.events), looks=sum(1 for e in r.events if e["event"] == "look"),
                    mismatches=[m.text for m in r.mismatches],
                    refusals=sum(1 for e in r.events if e["event"] == "attempt"), sirens=len(r.sirens),
                    ship_asks=sum(1 for e in r.events if e["event"] == "attempt" and e.get("call") == "execute"
                                  and e.get("action") == "ship_treatment"))
    label = STATIC_NOTE.format(trace=run.trace)
    res.title = header.get("title") or ""
    refused: dict[str, int] = {}
    for row in r.store.refusals():
        refused[row["contract_hash"]] = refused.get(row["contract_hash"], 0) + 1
    for row in r.store._db.execute("SELECT id, contract_hash, look_id, outcome, action, result FROM proposals "
                                   "ORDER BY rowid"):
        result = json.loads(row["result"] or "{}")
        res.proposals.append({"id": row["id"], "look_id": row["look_id"], "outcome": row["outcome"],
                              "action": row["action"], "authorised_by": result.get("authorised_by"),
                              "serving": result.get("serving"), "flag": result.get("flag"),
                              "refusals": refused.get(row["contract_hash"], 0)})

    def status() -> dict:
        return {"played": r.done, "total": len(r.events), "finished": True, "speed": r.speed,
                "trace": run.trace, "label": label}

    app = ReplayBanner(create_app(r.svc, agent_token=secrets.token_urlsafe(24)), status)
    client = TestClient(app, base_url="http://testserver")
    # The overview link carries the read capability; the cookie it leaves lets the crawler read every page.
    first = client.get(urlsplit(r.svc.overview_link()).path + "?" + urlsplit(r.svc.overview_link()).query)
    if first.status_code != 200:
        raise RuntimeError(f"{run.slug}: the overview answered {first.status_code}")

    queue = list(routes if routes is not None else ROUTES)
    # Every look's and proposal's card, linked or not (a proposal card shows the owner's tap).
    for table in ("looks", "proposals"):
        queue += [f"/card/{row[0]}" for row in r.store._db.execute(f"SELECT id FROM {table} ORDER BY rowid")]
    seen: set[str] = set()
    bodies: dict[str, str] = {}
    while queue:
        url = canonical(queue.pop(0))
        if url is None or url in seen:
            continue
        seen.add(url)
        resp = client.get(url)
        ctype = resp.headers.get("content-type", "")
        if resp.status_code != 200 or not ctype.startswith("text/html"):
            res.skipped[url] = resp.status_code
            continue
        bodies[url] = resp.text
        res.pages[url] = file_for(url)
        for link in links(resp.text):
            c = canonical(link.split("#", 1)[0], url) if not link.startswith("#") else None
            if c and c not in seen:
                queue.append(c)
    run_out = out / "runs" / run.slug
    for url, body in bodies.items():
        f = res.pages[url]
        page = rewrite(body, url, f, res.pages, "../../static/")
        if url.startswith(("/sign/", "/card/")):
            page = read_only(page)
        page = back_link(page, f)
        dest = run_out / f
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(page, encoding="utf-8")
    log(f"{run.slug}: {len(res.pages)} pages, {len(res.skipped)} routes not served "
        f"({', '.join(sorted(res.skipped)) or 'none'}); {res.looks} looks replayed, "
        f"{len(res.mismatches)} did not reproduce")
    client.close()
    r.store._db.close()
    return res


def copy_static(out: Path) -> None:
    dest = out / "static"
    shutil.copytree(SERVICE / "static", dest, dirs_exist_ok=True)
    css = dest / "ulysses.css"
    # The stylesheet names its fonts from the site root; make them relative to the stylesheet.
    css.write_text(css.read_text(encoding="utf-8").replace('url("/static/', 'url("'), encoding="utf-8")


def build(out: Path, *, data: Path | None = None, runs: list[Run] | None = None, routes: list[str] | None = None,
          log: Callable[[str], None] = print) -> list[RunResult]:
    """Build the whole site into ``out`` (emptied first). Raises if any recorded event did not reproduce."""
    data = data or ROOT / "data"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for child in out.iterdir():  # empty it, but keep the folder (a server may be serving it)
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    copy_static(out)
    results: list[RunResult] = []
    with tempfile.TemporaryDirectory(prefix="ulysses-site-", ignore_cleanup_errors=True) as tmp:
        for run in runs or RUNS:
            results.append(build_run(run, out, data=data, work=Path(tmp), routes=routes, log=log))
    bad = [m for r in results for m in r.mismatches]
    if bad:
        raise RuntimeError("a recorded event did not reproduce: " + "; ".join(bad))
    from . import site_landing

    (out / "index.html").write_text(site_landing.page(results), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    (out / "site.json").write_text(json.dumps({
        "runs": [{"slug": r.run.slug, "trace": r.run.trace, "pages": sorted(r.pages.values()),
                  "routes_not_served": r.skipped, "looks": r.looks, "refusals": r.refusals,
                  "did_not_reproduce": len(r.mismatches)} for r in results]}, indent=2), encoding="utf-8")
    return results


# ---- checking ------------------------------------------------------------------------------------


def broken_links(out: Path) -> list[str]:
    """Every href/src in every .html file under ``out`` that does not resolve to a file in ``out``.

    External links (http, https, mailto) and pure fragments are not checked; a ``data-static-missing``
    placeholder counts as broken.
    """
    out = Path(out)
    bad: list[str] = []
    for f in sorted(out.rglob("*.html")):
        text = f.read_text(encoding="utf-8")
        here = f.relative_to(out).as_posix()
        if here.startswith("static/"):  # assets and templates copied as they are, not pages
            continue
        for m in re.finditer(r'data-static-missing="([^"]*)"', text):
            bad.append(f"{here}: link to a page that was not exported: {m.group(1)}")
        for m in re.finditer(r'''(?:\bfrom\s*|\bimport\s*\(\s*)["'](/[^"']*)''', text):
            bad.append(f"{here}: script imports {m.group(1)} from the site root (breaks under a sub-path)")
        for url in links(text):
            parts = urlsplit(url)
            if parts.scheme in ("http", "https", "mailto", "data", "javascript") or url.startswith("#"):
                continue
            if url.startswith("/"):
                bad.append(f"{here}: absolute link {url} (breaks under a sub-path)")
                continue
            target = (f.parent / parts.path).resolve()
            if not target.is_file():
                bad.append(f"{here}: {url} does not exist")
    return bad
