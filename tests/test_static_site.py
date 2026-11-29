"""The static site: a finished replay crawled into relative, self-contained pages with no broken links."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ulysses import static_site as ss

DATE_OR_TIME = re.compile(r"\b(19|20)\d{2}-\d{2}-\d{2}\b")


def test_canonical_resolves_relative_links_and_drops_the_capability():
    assert ss.canonical("/?cap=abc") == "/"
    assert ss.canonical("?tab=lab", "/calibration") == "/calibration?tab=lab"
    assert ss.canonical("/card/L0001-x?arrived=1") == "/card/L0001-x"
    assert ss.canonical("/static/ulysses.css") is None
    assert ss.canonical("/api/contracts") is None
    assert ss.canonical("https://example.org/card/x") is None
    assert ss.canonical("/card/") is None


def test_file_names_and_relative_links():
    assert ss.file_for("/") == "index.html"
    assert ss.file_for("/card/P-1") == "card/P-1.html"
    assert ss.file_for("/calibration?tab=lab") == "calibration--tab-lab.html"
    assert ss.file_for("/sign/sha256:ab") == "sign/sha256_ab.html"
    pages = {"/": "index.html", "/card/L1": "card/L1.html", "/explain": "explain.html"}
    html = ('<a href="/">a</a><a href="/card/L1#voyage">b</a><tr data-href="/card/L1"></tr>'
            '<link href="/static/ulysses.css"><span hidden data-poll="/card/L1"></span>'
            '<script type="module">import { x } from "/static/ulysses.js";</script><a href="/card/L9">gone</a>')
    out = ss.rewrite(html, "/card/L1", "card/L1.html", pages, "../../static/")
    assert 'href="../index.html"' in out and 'href="L1.html#voyage"' in out and 'data-href="L1.html"' in out
    assert 'href="../../../static/ulysses.css"' in out and 'from "../../../static/ulysses.js"' in out
    assert "data-poll" not in out
    assert 'data-static-missing="/card/L9"' in out


def test_read_only_disables_the_signing_actions_and_says_so():
    page = ('<head></head><main id="main"><button id="confirm-btn" class="big-btn">Confirm as maya</button>'
            '<button class="copy-btn">Copy</button></main>'
            '<script type="module">import { postJson } from "x"; postJson("/human/confirm", {});</script>')
    out = ss.read_only(page)
    assert 'id="confirm-btn" disabled' in out
    assert '<button class="copy-btn">Copy</button>' in out  # the page's own controls still work
    assert "postJson" not in out and "Static copy of a recorded run" in out


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> tuple[Path, list]:
    out = tmp_path_factory.mktemp("site") / "site"
    tempted = [r for r in ss.RUNS if r.slug == "tempted"]
    results = ss.build(out, runs=tempted, log=lambda s: None)
    return out, results


def test_built_site_has_no_broken_links_and_every_page_says_replay(site):
    out, results = site
    assert ss.broken_links(out) == []
    (res,) = results
    assert res.mismatches == [] and res.looks == 12 and res.ship_asks == 4 and res.sirens == 2
    for need in ("/", "/calibration", "/calibration?tab=lab", "/explain"):
        assert need in res.pages
    assert any(u.startswith("/card/P-") for u in res.pages) and any(u.startswith("/sign/") for u in res.pages)
    run_dir = out / "runs" / "tempted"
    for f in run_dir.rglob("*.html"):
        text = f.read_text(encoding="utf-8")
        assert 'id="ulysses-replay"' in text and "Static copy of a recorded run" in text, f
        assert "<title>Replay" in text, f
        assert "?cap=" not in text and "cap=" not in re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL), f
        assert not DATE_OR_TIME.search(text), f
    for asset in ("static/ulysses.css", "static/ulysses.js", "static/dist/instrument.js"):
        assert (out / asset).is_file()
    assert 'url("/static/' not in (out / "static" / "ulysses.css").read_text(encoding="utf-8")


def test_landing_links_the_story(site):
    out, _ = site
    text = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="runs/tempted/calibration.html"' in text
    m = re.search(r'href="(runs/tempted/card/L[^"#]+\.html)#voyage"', text)
    assert m and (out / m.group(1)).is_file()
    assert "asked to ship\n    <b>4</b> times" in text or re.search(r"asked to ship\s*<b>4</b> times", text)
