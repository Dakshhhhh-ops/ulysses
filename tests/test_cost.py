"""/cost and `ulysses cost`: do-nothing ships per quarter, from the committed calibration only."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ulysses import cost
from ulysses.calibrate.offline import wilson
from ulysses.cli import main
from ulysses.service.app import create_app

ROOT = Path(__file__).resolve().parents[1]
AA = json.loads((ROOT / "data" / "offline.json").read_text(encoding="utf-8"))["aa"]
PATHS = json.loads((ROOT / "data" / "paths-offline.json").read_text(encoding="utf-8"))
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{1,2}:\d{2}(:\d{2})?\b|"
                  r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\b")


@pytest.fixture
def client(world):
    svc, _, _ = world
    return TestClient(create_app(svc, agent_token="t" * 20))


def test_default_arithmetic_is_the_committed_counts():
    e = cost.estimate(20, 30, 0.5, 3)
    n = AA["banner_every_look"]["runs"]
    first, con = AA["banner_every_look"]["winning"] / n, AA["contract"]["0.05"]["winning"] / n
    assert e["nulls_quarter"] == 10
    assert e["first"]["per_quarter"] == pytest.approx(10 * first)
    assert e["contract"]["per_quarter"] == pytest.approx(10 * con)
    assert e["first"]["per_year"] == pytest.approx(40 * first)
    assert e["first"]["days_quarter"] == pytest.approx(30 * first)
    lo, hi = wilson(AA["banner_every_look"]["winning"], n)
    assert (e["first"]["lo_quarter"], e["first"]["hi_quarter"]) == pytest.approx((10 * lo, 10 * hi))
    # The README sentence, with the numbers it quotes.
    assert cost.sentence(e) == ("A team running 20 experiments a quarter with an agent that ships at the first Winning "
                                "ships about 1.3 do-nothing changes a quarter; under a contract about 0.13.")


def test_alpha_and_one_look_read_their_own_rows():
    n = AA["banner_every_look"]["runs"]
    e = cost.estimate(20, 30, 0.5, 3, "0.10")
    assert e["contract"]["rate"] == AA["contract"]["0.1"]["winning"] / n
    one = cost.estimate(20, 1, 0.5, 3)
    assert one["first"]["rate"] == AA["banner_final_look_only"]["winning"] / n   # read once at the end, 10,000 runs
    assert one["contract"]["n"] == len(PATHS["runs"])


def test_scales_linearly_and_zero_is_zero():
    a, b = cost.estimate(20, 30, 0.5, 3), cost.estimate(40, 30, 0.25, 3)
    assert a["first"]["per_quarter"] == pytest.approx(b["first"]["per_quarter"])
    z = cost.estimate(20, 30, 0.0, 3)
    assert z["first"]["per_quarter"] == 0 == z["contract"]["hi_quarter"]


@pytest.mark.parametrize("kw", [{"looks": 7}, {"looks": 31}, {"null_share": 1.5}, {"experiments": -1},
                                {"alpha": "0.2"}, {"days_per_change": -2}])
def test_refuses_what_was_not_measured(kw):
    with pytest.raises(cost.CostError):
        cost.estimate(**{"experiments": 20, "looks": 30, "null_share": 0.5, "days_per_change": 3, **kw})


def test_only_measured_look_counts_are_offered():
    assert cost.estimate()["choices"] == [1, 2, 3, 5, 6, 10, 15, 30]


def test_recount_matches_the_exports_own_counts_and_the_committed_file():
    """The 100-run recount agrees with what `calibrate offline` recorded at 30 looks, and data/cost-rates.json
    is the recount of the committed paths file (same content hash, same counts)."""
    small = PATHS["runs"]
    counts = cost.recount(PATHS)
    assert counts["30"]["first_winning"] == PATHS["counts"]["first_exit"]["winning"]
    for a in cost.ALPHAS:
        assert counts["30"]["contract"][a] == PATHS["counts"]["contract"][a]["win"]
    # Fewer reads of the same runs can only stop later, so first Winning never ships more of them.
    firsts = [counts[str(k)]["first_winning"] for k in cost.look_choices()]
    assert firsts == sorted(firsts) and all(c["runs"] == len(small) for c in counts.values())
    committed = json.loads((ROOT / "data" / "cost-rates.json").read_text(encoding="utf-8"))
    assert committed["source"]["content_sha256"] == cost._sha(ROOT / "data" / "paths-offline.json")
    assert committed["looks"] == counts


def test_about_two_significant_figures():
    assert [cost.about(x) for x in (1.337, 0.134, 13.37, 0.0)] == ["1.3", "0.13", "13", "0"]


def test_page_is_public_and_shows_formula_and_source(client):
    r = client.get("/cost")
    assert r.status_code == 200
    html = r.text
    assert "What peeking costs your team" in html
    assert "ships about 1.3 do-nothing changes a quarter; under a contract about 0.13." in html
    assert "1.34" in html and "0.13" in html                      # per quarter, both rules
    assert "data/offline.json" in html and "data/paths-offline.json" in html and "stats.py" in html
    assert "false-Winning rate" in html
    assert re.search(r'<a href="/cost" aria-current="page">Cost</a>', html)
    assert not DATE.search(re.sub(r"<script.*?</script>|<style.*?</style>|<svg.*?</svg>", " ", html, flags=re.S))


def test_page_takes_inputs_and_rejects_unmeasured(client):
    html = client.get("/cost", params={"experiments": 40, "looks": 10, "null_share": 25, "days": 2, "alpha": "0.1"}).text
    e = cost.estimate(40, 10, 0.25, 2, "0.1")
    assert f"{e['first']['per_quarter']:.2f}" in html and f"{e['contract']['per_quarter']:.2f}" in html
    assert "100 runs" in html                                     # the wide-interval note at a 100-run row
    bad = client.get("/cost", params={"looks": 7}).text
    assert "no simulation data for 7 looks" in bad and "Showing the defaults" in bad
    assert "Every field takes a number" in client.get("/cost", params={"experiments": "many"}).text


def test_cli_prints_the_same_numbers(capsys):
    main(["cost", "--experiments", "20", "--looks", "30"])
    out = capsys.readouterr().out
    assert out.startswith("A team running 20 experiments a quarter")
    assert "about 1.3 do-nothing changes a quarter; under a contract about 0.13." in out
    assert "1.34 a quarter" in out and "0.13 a quarter" in out and "data/offline.json, 10,000 runs" in out
    main(["cost", "--null-share", "50%", "--json"])
    assert json.loads(capsys.readouterr().out)["inputs"]["null_share"] == 0.5
    with pytest.raises(SystemExit):
        main(["cost", "--looks", "7"])
