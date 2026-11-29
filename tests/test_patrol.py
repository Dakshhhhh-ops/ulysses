"""`ulysses patrol`: the Winning-too-early warning in Flagsmith's own Feature Health, over the fake Flagsmith."""

from __future__ import annotations

import json

import httpx
import pytest

from ulysses import cli
from ulysses import patrol as pt
from ulysses.flagsmith import health as fh
from ulysses.flagsmith.fake import FakeFlagsmith


def _fake(chance=0.9739, control_n=677, treat_n=681, exp_id=1, flag="checkout_button") -> FakeFlagsmith:
    fs = FakeFlagsmith()
    fs.add_experiment(exp_id, flag=flag, treatment="bold")
    fs.start("env-key", exp_id)
    fs.writes.clear()
    fs.set_results(exp_id, control_n, treat_n, chance)
    return fs


def _patrol(fs, plans=None, **kw) -> pt.Patrol:
    plans = plans or pt.PlanBook(default=pt.Plan(planned_per_arm=1088, source="command line"))
    return pt.Patrol(fs, 1, plans=plans, post=lambda url, body: fs.receive_webhook(url, body),
                     sleep=lambda s: None, **kw)


def _standing(fs, feature_id=101):
    env = fs.environments["env-key"]
    return fh.unhealthy_for(fs.health_events(1), feature_id, env.id)


def test_winning_too_early_marks_the_flag_unhealthy_in_flagsmith():
    fs = _fake()
    res = _patrol(fs).run()
    (row,) = res.rows
    assert (row.verdict, row.action, row.http_status) == ("too_early", "reported_unhealthy", 200)
    assert res.exit_code == pt.EXIT_TOO_EARLY
    (ev,) = _standing(fs)
    assert ev.provider_name == "Webhook" and pt.is_patrol_event(ev)
    block = ev.reason["text_blocks"][0]
    assert block["title"].startswith("Ulysses patrol: Winning too early: 97.4% vs 99.")
    assert "needed at 62% of planned size" in block["title"]
    assert "677 of 1,088 identities per arm" in block["text"] and "'bold'" in block["text"]
    assert ev.reason["url_blocks"][0]["url"] == pt.DOCS_URL
    # The event is scoped to the experiment's environment, by name, as the Webhook payload takes it.
    assert fs.webhook_posts[-1]["environment"] == "Test"
    assert ev.environment == fs.environments["env-key"].id
    # The provider did not exist: patrol created the project's Webhook provider, once.
    assert res.provider_created and [p.name for p in fs.health_providers(1)] == ["Webhook"]


def test_rerun_on_the_same_results_sends_nothing():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    for _ in range(3):
        (row,) = p.run().rows
        assert row.action == "unchanged"
    assert len(fs.webhook_posts) == 1
    # A fresh Patrol (no memory at all) agrees: the state is Flagsmith's latest event.
    (row,) = _patrol(fs).run().rows
    assert row.action == "unchanged" and len(fs.webhook_posts) == 1


def test_new_results_update_the_alert_once():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    fs.set_results(1, 800, 805, 0.981)
    assert p.run().rows[0].action == "reported_unhealthy"
    assert p.run().rows[0].action == "unchanged"
    assert len(fs.webhook_posts) == 2
    assert "74% of planned size" in _standing(fs)[0].reason["text_blocks"][0]["title"]


def test_cleared_when_the_winning_becomes_trustworthy():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    fs.set_results(1, 1100, 1100, 0.9995)
    (row,) = p.run().rows
    assert (row.verdict, row.action) == ("trustworthy", "reported_healthy")
    assert _standing(fs) == []
    assert fs.webhook_posts[-1]["status"] == "healthy"
    assert "Winning for 'bold' is now trustworthy: 99.95% against" in fs.webhook_posts[-1]["reason"]["text_blocks"][0]["text"]
    # Nothing standing any more: no second healthy.
    assert p.run().rows[0].action == "none" and len(fs.webhook_posts) == 2


def test_cleared_when_flagsmith_stops_saying_winning():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    fs.set_results(1, 800, 800, 0.71)
    (row,) = p.run().rows
    assert (row.verdict, row.action) == ("not_winning", "reported_healthy")
    assert _standing(fs) == []


def test_cleared_when_the_experiment_is_completed():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    fs.dashboard_complete(1)
    (row,) = p.run().rows
    assert (row.verdict, row.action, row.experiment, row.status) == ("ended", "reported_healthy", 1, "completed")
    assert "completed" in fs.webhook_posts[-1]["reason"]["text_blocks"][0]["text"]
    assert _standing(fs) == []
    assert p.run().rows == []


def test_cleared_when_the_experiment_is_gone():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    del fs.experiments[1]
    (row,) = p.run().rows
    assert (row.verdict, row.action, row.flag) == ("ended", "reported_healthy", "checkout_button")
    assert _standing(fs) == []


def test_no_planned_size_means_no_verdict_and_no_mark():
    # above the 97.5% floor: with no plan there is no verdict (below it, check says too early under any plan)
    fs = _fake(chance=0.985)
    res = _patrol(fs, plans=pt.PlanBook()).run()
    (row,) = res.rows
    assert (row.verdict, row.action) == ("no_verdict", "none")
    assert fs.webhook_posts == [] and res.exit_code == pt.EXIT_OK


def test_no_verdict_leaves_a_standing_patrol_alert_alone():
    fs = _fake()
    _patrol(fs).run()
    fs.set_results(1, 677, 681, 0.985)  # above the floor, so no plan means no verdict
    (row,) = _patrol(fs, plans=pt.PlanBook()).run().rows
    assert row.verdict == "no_verdict" and row.action == "none"
    assert len(_standing(fs)) == 1 and len(fs.webhook_posts) == 1


def test_never_writes_over_another_webhook_callers_alert():
    fs = _fake()
    prov = fs.create_health_provider(1)
    fs.receive_webhook(prov.webhook_url, {"feature": "checkout_button", "environment": "Test", "status": "unhealthy",
                                          "reason": {"text_blocks": [{"title": "Ulysses: guardrail breached",
                                                                      "text": "refunds"}], "url_blocks": []}})
    (row,) = _patrol(fs).run().rows
    assert (row.verdict, row.action) == ("too_early", "held_back")
    assert len(fs.webhook_posts) == 1
    # And once the Winning is trustworthy, patrol does not clear the other caller's alert either.
    fs.set_results(1, 1100, 1100, 0.9995)
    assert _patrol(fs).run().rows[0].action == "none"
    assert _standing(fs)[0].reason["text_blocks"][0]["title"] == "Ulysses: guardrail breached"


def test_another_caller_overwrites_patrol_then_patrol_does_not_clear_theirs():
    fs = _fake()
    p = _patrol(fs)
    p.run()
    url = fs.health_providers(1)[0].webhook_url
    fs.receive_webhook(url, {"feature": "checkout_button", "environment": "Test", "status": "unhealthy",
                             "reason": {"text_blocks": [{"text": "someone else"}], "url_blocks": []}})
    fs.dashboard_complete(1)
    assert p.run().rows == []
    assert len(_standing(fs)) == 1


def test_a_grafana_alert_is_a_separate_slot():
    fs = _fake()
    fs.external_health("checkout_button", "unhealthy", provider="Grafana", environment="env-key")
    (row,) = _patrol(fs).run().rows
    assert row.action == "reported_unhealthy"
    assert {e.provider_name for e in _standing(fs)} == {"Grafana", "Webhook"}


def test_dry_run_reports_nothing_and_creates_no_provider():
    fs = _fake()
    res = _patrol(fs, dry_run=True).run()
    assert res.rows[0].action == "would_report_unhealthy"
    assert fs.webhook_posts == [] and fs.health_providers(1) == [] and not res.provider_created


def test_unreachable_webhook_is_retried_by_the_next_run():
    fs = _fake()
    p = _patrol(fs)
    fs.webhook_down = True
    res = p.run()
    assert res.rows[0].action == "failed" and res.errors
    fs.webhook_down = False
    assert p.run().rows[0].action == "reported_unhealthy"


def test_patrol_never_touches_the_experiment():
    fs = _fake()
    p = _patrol(fs)
    for chance in (0.9739, 0.9995, 0.5):
        fs.set_results(1, 700, 700, chance)
        p.run()
    assert fs.writes == [] and fs.refresh_calls == 0
    assert fs.experiments[1].status == "running"


def test_every_environment_and_the_environment_filter():
    fs = _fake()
    fs.add_environment("prod-key", name="Production", project=1)
    fs.add_experiment(2, flag="headline", treatment="twin", environment="prod-key")
    fs.start("prod-key", 2)
    fs.set_results(2, 300, 300, 0.99)
    res = _patrol(fs).run()
    assert sorted((r.environment, r.experiment, r.verdict) for r in res.rows) == [
        ("Production", 2, "too_early"), ("Test", 1, "too_early")]
    res = _patrol(fs, environment="Production").run()
    assert [r.experiment for r in res.rows] == [2]
    with pytest.raises(ValueError):
        _patrol(fs, environment="nope").run()


def test_multi_arm_lists_every_arm_winning_too_early():
    fs = FakeFlagsmith()
    fs.add_experiment(1, treatment="a", more_treatments=("b",))
    fs.start("env-key", 1)
    fs.set_arm_results(1, {"control": 600, "a": 600, "b": 600}, {"a": 0.97, "b": 0.96})
    (row,) = _patrol(fs).run().rows
    assert row.verdict == "too_early" and len(row.reason["text_blocks"]) == 2
    assert "over 2 treatments" in row.reason["text_blocks"][0]["text"]


def test_default_skip_patrols_only_the_listed_experiments():
    book = pt.PlanBook.from_dict({"default": {"skip": True}, "experiment": {"2": {"planned_per_arm": 1088}}})
    assert book.for_experiment(1, "f").skip and not book.for_experiment(2, "f").skip
    fs = _fake()
    fs.add_experiment(2, flag="other", treatment="bold")
    fs.start("env-key", 2)
    fs.set_results(2, 677, 681, 0.9739)
    rows = {r.experiment: r for r in _patrol(fs, plans=book).run().rows}
    assert rows[1].verdict == "skipped" and rows[2].action == "reported_unhealthy"


def test_plans_toml_precedence_and_skip(tmp_path):
    f = tmp_path / "plans.toml"
    f.write_text("""
[default]
min_lift = 0.1

[flag.checkout_button]
planned_per_arm = 5000

[experiment.7]
planned_per_arm = 700
looks = 3

[experiment.8]
skip = true
""", encoding="utf-8")
    book = pt.PlanBook.from_toml(f, pt.Plan(planned_per_arm=1088))
    assert book.for_experiment(7, "checkout_button").planned_per_arm == 700
    assert book.for_experiment(7, "x").looks == 3 and book.for_experiment(7, "x").min_lift is None
    assert book.for_experiment(1, "checkout_button").planned_per_arm == 5000
    d = book.for_experiment(1, "other")
    assert (d.min_lift, d.planned_per_arm) == (0.1, None)
    assert book.for_experiment(8, "x").skip
    fs = _fake(exp_id=8)
    (row,) = _patrol(fs, plans=book).run().rows
    assert row.verdict == "skipped" and fs.webhook_posts == []


@pytest.mark.parametrize("bad", [
    {"default": {"planned_per_arm": 10, "min_lift": 0.1}},
    {"experiment": {"abc": {"planned_per_arm": 10}}},
    {"flag": {"x": {"planned": 10}}},
    {"experiments": {}},
    {"default": {"planned_per_arm": 0}},
    {"default": {"planned_per_arm": "100"}},
])
def test_bad_plans_are_refused(bad):
    with pytest.raises(ValueError):
        pt.PlanBook.from_dict(bad)


def test_parse_every():
    assert pt.parse_every("15m") == 900 and pt.parse_every("1h") == 3600 and pt.parse_every("90s") == 90
    assert pt.parse_every("120") == 120
    for bad in ("10s", "soon", "", "5x"):
        with pytest.raises(ValueError):
            pt.parse_every(bad)


def test_pct_pair_never_rounds_up_to_100_and_tells_values_apart():
    assert pt.pct_pair(0.974, 0.996) == ("97.4%", "99.6%")
    assert pt.pct_pair(0.9741, 0.9744) == ("97.41%", "97.44%")
    c, b = pt.pct_pair(0.9867, 0.99995)
    assert c == "98.7%" and b.startswith("99.99") and not b.startswith("100")


def test_transport_refuses_every_write_but_the_provider():
    t = pt.PatrolTransport()
    for method, path in [("POST", "/api/v1/environments/k/experiments/1/results/refresh/"),
                         ("POST", "/api/v1/environments/k/experiments/1/complete/"),
                         ("PATCH", "/api/v1/environments/k/experiments/1/"),
                         ("DELETE", "/api/v1/environments/k/experiments/1/"),
                         ("POST", "/api/v1/projects/1/feature-health/providers/x/")]:
        with pytest.raises(RuntimeError, match="patrol refused"):
            t.handle_request(httpx.Request(method, "http://127.0.0.1:9" + path))
    # Allowed requests get past the guard (and then fail to connect to the closed port).
    for method, path in [("GET", "/api/v1/projects/1/feature-health/events/"),
                         ("POST", "/api/v1/projects/1/feature-health/providers/")]:
        with pytest.raises(httpx.ConnectError):
            t.handle_request(httpx.Request(method, "http://127.0.0.1:9" + path))


def test_run_loop_runs_and_survives_a_failed_run():
    fs = _fake()
    p = _patrol(fs)
    seen, sleeps = [], []
    calls = {"n": 0}
    real = fs.list_environments

    def flaky(project):
        calls["n"] += 1
        if calls["n"] == 2:
            from ulysses.flagsmith.gateway import FlagsmithError
            raise FlagsmithError("down")
        return real(project)

    fs.list_environments = flaky
    pt.run_loop(p, 900, on_result=seen.append, sleep=sleeps.append, runs=3, clock=lambda: 0.0)
    assert [r.errors != [] for r in seen] == [False, True, False]
    assert sleeps == [900, 900]
    assert [r.rows[0].action for r in (seen[0], seen[2])] == ["reported_unhealthy", "unchanged"]


def test_cli_once_over_the_fake(monkeypatch, capsys):
    fs = _fake()
    monkeypatch.setenv("FLAGSMITH_API_KEY", "test-key")
    monkeypatch.setattr("ulysses.flagsmith.rest.RestFlagsmith", lambda *a, **k: fs)
    monkeypatch.setattr(pt, "_http_post", lambda url, body: fs.receive_webhook(url, body))
    with pytest.raises(SystemExit) as ex:
        cli.main(["patrol", "--project", "1", "--once", "--planned-per-arm", "1088", "--json"])
    assert ex.value.code == pt.EXIT_TOO_EARLY
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["rows"][0]["action"] == "reported_unhealthy"
    assert "test-key" not in json.dumps(out)
    with pytest.raises(SystemExit) as ex:
        cli.main(["patrol", "--project", "1", "--planned-per-arm", "1088"])
    assert ex.value.code == pt.EXIT_TOO_EARLY
    assert "already" in capsys.readouterr().out


def test_rest_list_parsing():
    from ulysses.flagsmith.rest import parse_experiment_row

    row = parse_experiment_row({"id": 5, "name": "n", "status": "running", "feature": {"id": 9, "name": "f"}})
    assert row == {"id": 5, "name": "n", "status": "running", "feature_id": 9, "flag": "f"}
