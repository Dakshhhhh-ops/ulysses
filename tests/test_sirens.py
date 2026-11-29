"""/sirens: the page renders, and the boundary it embeds is boundary.py's, for the contract engine's rules."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from ulysses import boundary as bd
from ulysses import contract as ct
from ulysses.core import Settings, Ulysses
from ulysses.decision import Observation, evaluate
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.service import sirens
from ulysses.service.app import create_app
from ulysses.signing import Keypair
from ulysses.store import Store


@pytest.fixture(scope="module")
def page() -> str:
    svc = Ulysses(Store(":memory:"), FakeFlagsmith(), Settings(public_url="http://test"))
    r = TestClient(create_app(svc, agent_token="t" * 20)).get("/sirens")
    assert r.status_code == 200
    return r.text


def _embedded(page: str) -> dict:
    m = re.search(r'<script type="application/json" id="sirens-data">(.*?)</script>', page, re.S)
    assert m, "the page embeds its data"
    return json.loads(m.group(1))


def test_route_renders_without_a_login_and_says_it_is_a_simulation(page):
    assert "Hear the sirens" in page
    assert "simulation in your browser" in page
    assert "/static/dist/sirens.js" in page
    assert 'href="/sirens"' in page and 'aria-current="page"' in page


def test_embedded_boundaries_are_boundary_py(page):
    data = _embedded(page)
    plan = data["plan"]
    assert plan == sirens.PLAN
    k = plan["looks"]
    assert set(data["boundaries"]) == {str(j) for j in range(1, k + 1)}
    for j in range(1, k + 1):
        expected = bd.spending_boundaries([i / k for i in range(j, k + 1)], plan["alpha"], final_spends_all=True)
        got = data["boundaries"][str(j)]
        assert len(got) == len(expected)
        for g, e in zip(got, expected):
            assert (g is None) == (e is None)
            if e is not None:
                assert g == pytest.approx(e, abs=1e-6)


def test_embedded_boundaries_are_what_the_decision_engine_applies():
    """Run the real engine on a path that never crosses: each look's boundary is the page's row for look 1,
    and with look 1 'collecting data' the row for a first counted look of 2."""
    p = sirens.PLAN
    k, m = p["looks"], p["per_arm_per_look"]
    a, b = Keypair.generate(), Keypair.generate()
    contract = ct.draft(
        experiment=ct.ExperimentRef(project=0, environment="sim", experiment=0, flag="f", treatment="b"),
        hypothesis="sirens page", primary_metric=ct.Metric(name="buy", direction="increase"),
        horizon=ct.Horizon(identities_per_arm=k * m, looks=k),
        owner=ct.Signer(name="o", public_key=a.public), second_signer=ct.Signer(name="s", public_key=b.public),
        alpha=p["alpha"],
    )
    rows = sirens.boundaries()
    for first in (1, 2):
        prior: list[float] = []
        for look in range(1, k + 1):
            n = m * look
            chance = None if look < first else 0.6
            d = evaluate(contract, prior, Observation(n, n, chance))
            if d.counted:
                prior.append(d.fraction)
            if look < first:
                assert not d.counted
                continue
            want = rows[str(first)][look - first]
            if want is None:
                assert d.boundary_z is None
            else:
                assert d.boundary_z == pytest.approx(want, abs=1e-3)
            assert d.outcome in ("hold", "horizon")


def test_boundary_table_has_no_rounded_up_hundred_percent(page):
    table = page.split('class="sr-btable"', 1)[1].split("</table>", 1)[0]
    assert "100.00%" not in table


def test_no_date_or_time_on_the_page(page):
    body = page.split('<main id="main">', 1)[1]
    assert not re.search(r"\d{4}-\d{2}-\d{2}|\b\d{1,2}:\d{2}\b", body)
