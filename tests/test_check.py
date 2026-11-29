"""`ulysses check` and the `check_winner` MCP tool: read only, no contract."""

from __future__ import annotations

import json
from pathlib import Path

import anyio
import httpx
import pytest

from ulysses import boundary as bd
from ulysses import check as ck
from ulysses import cli
from ulysses.flagsmith.fake import FakeFlagsmith
from ulysses.flagsmith.gateway import ResultsSnapshot
from ulysses.mcp_server import ServiceClient, build_server, check_winner_result

DATA = Path(__file__).resolve().parents[1] / "data"


def _fake(control_n=677, treat_n=681, chance=0.9739, refunds=0.5) -> FakeFlagsmith:
    fs = FakeFlagsmith()
    fs.add_experiment(1, treatment="bold", primary="purchase", guardrails=(("refunds", "not_increase", "down"),))
    fs.start("env-key", 1)
    fs.writes.clear()
    fs.set_results(1, control_n, treat_n, chance, guardrails={"refunds": refunds})
    return fs


def _run(fs, **kw) -> ck.CheckReport:
    return ck.check(fs, "env-key", 1, **kw)


def test_winning_too_early():
    r = _run(_fake(), planned_per_arm=1088)
    a = r.arms[0]
    assert a.flagsmith_winning and a.verdict == "winning_too_early" and a.crosses is False
    assert r.exit_code == ck.EXIT_TOO_EARLY == 3
    assert "Flagsmith says Winning (97.39%). Too early to trust" in a.message
    assert "62% of the planned size" in a.message and "alpha 0.05" in a.message
    assert a.boundary_chance > 0.995


def test_trustworthy_crosses_the_boundary():
    r = _run(_fake(control_n=1000, treat_n=1000, chance=0.9995), planned_per_arm=1000)
    assert r.arms[0].verdict == "trustworthy" and r.arms[0].crosses
    assert "Trustworthy: crosses the boundary" in r.arms[0].message
    assert r.exit_code == ck.EXIT_OK and r.trustworthy == ["bold"]


def test_not_winning():
    r = _run(_fake(chance=0.62), planned_per_arm=1088)
    assert r.arms[0].verdict == "not_winning" and r.arms[0].message.startswith("Not winning (62.00%)")
    assert r.exit_code == ck.EXIT_OK


def test_missing_planned_size_refuses_a_verdict():
    # Above the universal floor (97.5%), with no plan and no baseline: the verdict depends on the plan.
    r = _run(_fake(chance=0.99))
    a = r.arms[0]
    assert a.verdict == "no_verdict" and a.boundary_chance is None and a.fraction is None
    assert "No verdict" in a.message and r.exit_code == ck.EXIT_NO_VERDICT
    assert "Trustworthy only if you planned at most" in a.message and a.max_planned_per_arm > 677
    assert any("planned size per arm is unknown" in n for n in r.notes)
    # A guardrail reading below its own floor passes under any plan.
    assert all(g.state == "pass" and "under any plan" in g.message for g in r.guardrails)
    assert r.headline.startswith("Can't tell yet")


def test_planned_size_from_min_lift_uses_controls_baseline():
    fs = _fake()
    snap = fs.results[1]
    raw = {"results": {"payload": {"metrics": [
        {"metric_id": 1, "variants": {"control": {"n": 677, "sum": 68.0, "sum_squares": 68.0}}}]}}}
    fs.results[1] = ResultsSnapshot(identities=snap.identities, metrics=snap.metrics, raw=raw)
    r = _run(fs, min_lift=0.5)
    assert r.planned_per_arm and r.planned_per_arm > 677 and "horizon helper" in r.planned_from
    assert r.arms[0].verdict == "winning_too_early"
    # No baseline in the payload: say so, no verdict.
    r2 = _run(_fake(chance=0.99), min_lift=0.5)
    assert r2.planned_per_arm is None and r2.exit_code == ck.EXIT_NO_VERDICT


def test_guardrail_reading_and_breach():
    r = _run(_fake(chance=0.6, refunds=0.4), planned_per_arm=1088)
    g = r.guardrails[0]
    assert g.name == "refunds" and g.state == "pass" and abs(g.chance_worse - 0.6) < 1e-9
    r = _run(_fake(chance=0.6, refunds=0.00001), planned_per_arm=1088)
    assert r.guardrails[0].state == "breach" and r.exit_code == ck.EXIT_GUARDRAIL


def test_no_result_yet():
    fs = _fake()
    fs.results.clear()
    r = _run(fs, planned_per_arm=1000)
    assert r.arms[0].verdict == "no_result" and r.exit_code == ck.EXIT_OK


def test_sample_ratio_check():
    r = _run(_fake(control_n=1000, treat_n=1300, chance=0.6), planned_per_arm=2000)
    assert r.sample_ratio["state"] == "mismatch"
    assert _run(_fake(), planned_per_arm=1088).sample_ratio["state"] == "ok"


def test_check_writes_nothing_to_flagsmith():
    fs = _fake()
    _run(fs, planned_per_arm=1088)
    assert fs.writes == [] and fs.refresh_calls == 0


def test_more_looks_only_raise_the_boundary():
    t = 0.4
    one = ck.win_boundary(t, 1, 0.05)
    assert all(ck.win_boundary(t, k, 0.05) >= one - 1e-9 for k in (2, 3, 10, 30))
    # Past the planned size: the final look spends all of alpha (1.96 for a single look).
    assert abs(ck.win_boundary(1.3, 1, 0.05) - 1.959964) < 1e-4


def test_replay_tempted_look_3_is_flagged_too_early():
    rows = [json.loads(line) for line in (DATA / "replay-tempted.jsonl").open(encoding="utf-8")]
    contract = next(r for r in rows if r.get("event") == "contract" and r["canonical"]["experiment"]["treatment"] == "bold")
    planned = contract["canonical"]["horizon"]["identities_per_arm"]
    look = next(r for r in rows if r.get("event") == "look" and r["hash"] == contract["hash"]
                and r["decision"]["look_number"] == 3)
    d, fsm = look["decision"], look["flagsmith"]
    ctw = fsm["metrics"]["ulysses_purchase"]["chance_to_win"]
    assert round(ctw * 100, 2) == 97.39 and round(d["boundary_chance"] * 100, 2) == 99.57
    for k in (1, 3):
        r = ck.evaluate(fsm["identities"], {"bold": ctw}, planned_per_arm=planned, looks=k)
        assert r.arms[0].verdict == "winning_too_early" and r.exit_code == 3
    # Read as look 3 of 3, the post-hoc boundary matches what the signed contract applied.
    r3 = ck.evaluate(fsm["identities"], {"bold": ctw}, planned_per_arm=planned, looks=3)
    assert abs(r3.arms[0].boundary_chance - d["boundary_chance"]) < 2e-4


# ---- CLI ---------------------------------------------------------------------------------------


def _cli(monkeypatch, fs, argv):
    monkeypatch.setattr(ck, "ReadOnlyFlagsmith", lambda gw: fs)
    monkeypatch.setenv("FLAGSMITH_API_KEY", "k")
    with pytest.raises(SystemExit) as ex:
        cli.main(["check", "--environment", "env-key", "--experiment", "1", *argv])
    return ex.value.code


def test_cli_exit_codes_and_text(monkeypatch, capsys):
    assert _cli(monkeypatch, _fake(), ["--planned-per-arm", "1088"]) == 3
    out = capsys.readouterr().out
    assert "Too early to trust" in out and "only a stop rule signed before the data" in out
    assert _cli(monkeypatch, _fake(chance=0.6), ["--planned-per-arm", "1088"]) == 0
    assert _cli(monkeypatch, _fake(chance=0.99), []) == 5
    assert _cli(monkeypatch, _fake(), []) == 3  # 97.39% is under the 97.5% floor: too early under any plan


def test_cli_json(monkeypatch, capsys):
    assert _cli(monkeypatch, _fake(), ["--planned-per-arm", "1088", "--json"]) == 3
    d = json.loads(capsys.readouterr().out)
    assert d["winning_too_early"] == ["bold"] and d["exit_code"] == 3
    assert d["arms"][0]["verdict"] == "winning_too_early" and d["guardrails"][0]["name"] == "refunds"
    assert "most lenient" in d["convention"]


def test_cli_without_key_fails(monkeypatch):
    for k in ("FLAGSMITH_API_KEY", "FLAGSMITH_ADMIN_KEY", "FLAGSMITH_API_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cli, "_env", lambda: None)
    with pytest.raises(SystemExit) as ex:
        cli.main(["check", "--environment", "e", "--experiment", "1"])
    assert ex.value.code == 1


def test_rest_path_sends_get_only():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.method)
        if req.url.path.endswith("/results/"):
            return httpx.Response(200, json={"results": None})
        return httpx.Response(200, json={"id": 1, "name": "x", "status": "running", "feature": {
            "id": 2, "name": "f", "multivariate_options": [{"id": 3, "key": "bold"}]},
            "metrics": [{"metric": 1, "metric_name": "purchase", "direction": "up", "expected_direction": "increase"}]})

    from ulysses.flagsmith.rest import RestFlagsmith

    fs = RestFlagsmith("http://fs.test", "k", transport=httpx.MockTransport(handler))
    r = ck.check(fs, "env", 1, planned_per_arm=100)
    assert set(seen) == {"GET"} and r.arms[0].verdict == "no_result"
    with pytest.raises(RuntimeError):
        cli._GetOnly().handle_request(httpx.Request("POST", "http://fs.test/api/v1/x"))


# ---- MCP ---------------------------------------------------------------------------------------


def test_mcp_check_winner_tool():
    server = build_server(ServiceClient(base_url="http://nowhere.invalid", token="t"))
    from .test_mcp import _result

    out = _result(anyio.run(lambda: server.call_tool("check_winner", {
        "chance_to_win": {"bold": 0.9739}, "identities": {"control": 677, "bold": 681},
        "planned_per_arm": 1088, "guardrail_chance_to_win": {"refunds": {"bold": 0.06}}})))
    assert out["ok"] and out["exit_code"] == 3 and out["winning_too_early"] == ["bold"]
    assert out["guardrails"][0]["chance_worse"] == pytest.approx(0.94)
    assert "holds no key" in out["read_only"]
    assert not any("key" in k.lower() for k in out if k != "read_only")


def test_mcp_check_winner_without_plan_and_bad_input():
    out = check_winner_result({"bold": 0.97}, {"control": 500, "bold": 500})
    assert out["exit_code"] == 3 and out["arms"][0]["any_plan"]
    out = check_winner_result({"bold": 0.99}, {"control": 500, "bold": 500})
    assert out["exit_code"] == 5 and out["arms"][0]["verdict"] == "no_verdict"
    assert check_winner_result({"bold": 0.97}, {"control": 1, "bold": 1}, alpha=2)["ok"] is False
    assert bd.z_to_chance(1.96) > 0.97


# ---- no setup: positional id, environment discovery, verdicts with no plan ------------------------------------


def test_universal_floor_holds_for_every_look_and_plan():
    """b_k >= Phi^-1(1 - alpha/2) at every look of every plan: P0(|Z_k| > b_k) <= P0(stop by look k) <= alpha."""
    from scipy.special import ndtri

    for alpha in (0.05, 0.1):
        floor = float(ndtri(1 - alpha / 2))
        assert abs(ck.win_floor(alpha) - floor) < 1e-12
        for k in (1, 2, 3, 10):
            for t in (0.1, 0.5, 0.9, 1.0, 1.4):
                fr, final = ck.posthoc_fractions(t, k)
                for b in bd.spending_boundaries(fr, alpha, final_spends_all=final):
                    assert b is None or b >= floor - 1e-7
    # Bonferroni over 2 treatments: 98.75%; equality is reached at or past the plan with one look.
    assert abs(bd.z_to_chance(ck.win_floor(0.05, 2)) - 0.9875) < 1e-12
    assert abs(ck.win_boundary(1.0, 1, 0.05) - ck.win_floor(0.05)) < 1e-6


def test_below_the_floor_is_too_early_under_any_plan():
    r = _run(_fake(chance=0.9739))  # no plan, no baseline
    a = r.arms[0]
    assert a.verdict == "winning_too_early" and a.any_plan and r.exit_code == ck.EXIT_TOO_EARLY
    assert "Too early to trust under any plan" in a.message and "97.50%" in a.message
    assert r.headline.startswith("Not yet: don't ship bold") and "whatever sample size" in r.headline
    assert r.floor_chance == pytest.approx(0.975)


def test_trustworthy_only_if_planned_at_most_n_is_exact():
    z = bd.chance_to_z(0.99)
    n = 677
    cap = ck.max_planned_per_arm(z, n, 1, 0.05)
    assert cap and cap > n
    # Crosses at the cap, not one above it: the same function the verdict uses.
    assert ck.evaluate({"control": n, "bold": n}, {"bold": 0.99}, planned_per_arm=cap).arms[0].verdict == "trustworthy"
    assert ck.evaluate({"control": n, "bold": n}, {"bold": 0.99},
                       planned_per_arm=cap + 1).arms[0].verdict == "winning_too_early"
    r = ck.evaluate({"control": n, "bold": n}, {"bold": 0.99}, planned_per_arm=None)
    assert r.arms[0].max_planned_per_arm == cap and f"at most {cap} identities per arm" in r.arms[0].message
    assert r.exit_code == ck.EXIT_NO_VERDICT
    assert ck.max_planned_per_arm(bd.chance_to_z(0.97), n, 1, 0.05) is None


def test_assumed_default_plan_is_labelled():
    fs = _fake(chance=0.99)
    snap = fs.results[1]
    raw = {"results": {"payload": {"metrics": [
        {"metric_id": 1, "variants": {"control": {"n": 677, "sum": 68.0, "sum_squares": 68.0}}}]}}}
    fs.results[1] = ResultsSnapshot(identities=snap.identities, metrics=snap.metrics, raw=raw)
    r = _run(fs, default_min_lift=ck.DEFAULT_MIN_LIFT)
    assert r.planned_assumed and r.planned_from.startswith("ASSUMED")
    a = r.arms[0]
    assert a.verdict == "winning_too_early" and r.exit_code == ck.EXIT_TOO_EARLY
    assert "assuming the plan was" in a.message and "only if you planned at most" in a.message
    assert "assumed size" in r.headline
    # The library default assumes nothing.
    assert _run(fs).planned_per_arm is None


class _Discover:
    """A fake Flagsmith with organisations, projects and environments; experiments live in given envs."""

    def __init__(self, fs, homes):
        self.fs, self.homes = fs, homes
        self.envs = {1: [{"name": "Dev", "api_key": "env-a"}, {"name": "Prod", "api_key": "env-key"}],
                     2: [{"name": "Other", "api_key": "env-b"}]}

    def list_organisations(self):
        return [{"id": 7, "name": "acme"}]

    def list_projects(self, organisation):
        return [{"id": 1, "name": "shop"}, {"id": 2, "name": "blog"}]

    def list_environments(self, project):
        return self.envs[project]

    def get_experiment(self, environment, experiment_id):
        from ulysses.flagsmith.gateway import FlagsmithError

        if environment not in self.homes:
            raise FlagsmithError("not found", status=404)
        return self.fs.get_experiment("env-key", experiment_id)

    def get_results(self, environment, experiment_id):
        return self.fs.get_results("env-key", experiment_id)


def _cli_bare(monkeypatch, gw, argv):
    monkeypatch.setattr(ck, "ReadOnlyFlagsmith", lambda _: gw)
    monkeypatch.setenv("FLAGSMITH_API_KEY", "k")
    monkeypatch.delenv("FLAGSMITH_ENVIRONMENT", raising=False)
    monkeypatch.setattr(cli, "_env", lambda: None)
    with pytest.raises(SystemExit) as ex:
        cli.main(["check", *argv])
    return ex.value.code


def test_positional_id_and_one_environment_found(monkeypatch, capsys):
    gw = _Discover(_fake(), {"env-key"})
    assert _cli_bare(monkeypatch, gw, ["1"]) == 3
    out = capsys.readouterr().out
    assert out.lstrip().startswith("Not yet: don't ship bold")
    assert "Found experiment 1 in environment 'Prod' (env-key), project 'shop'" in " ".join(out.split())
    assert _cli_bare(monkeypatch, gw, ["--experiment", "1", "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["arms"][0]["any_plan"] is True


def test_environment_discovery_none_or_several(monkeypatch, capsys):
    assert _cli_bare(monkeypatch, _Discover(_fake(), set()), ["1"]) == 1
    c = capsys.readouterr()
    assert "no environment this key can see holds experiment 1" in " ".join((c.out + c.err).split())
    assert _cli_bare(monkeypatch, _Discover(_fake(), {"env-a", "env-b"}), ["1"]) == 1
    c = capsys.readouterr()
    out = " ".join((c.out + c.err).split())
    assert "is in 2 environments" in out and "--environment" in out
    # --environment skips discovery.
    assert _cli_bare(monkeypatch, _Discover(_fake(), {"env-key"}), ["1", "--environment", "env-key"]) == 3


def test_missing_key_says_where_to_get_one(monkeypatch, capsys):
    for k in ("FLAGSMITH_API_KEY", "FLAGSMITH_ADMIN_KEY", "FLAGSMITH_API_TOKEN", "FLAGSMITH_API_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cli, "_env", lambda: None)
    with pytest.raises(SystemExit) as ex:
        cli.main(["check", "385"])
    assert ex.value.code == 1
    c = capsys.readouterr()
    out = " ".join((c.out + c.err).split())
    assert "Organisation Settings > API Access" in out and "Create API Key" in out


def test_host_scoped_key_like_the_flagsmith_cli(monkeypatch):
    assert cli._host_key_name("https://flagsmith.corp-internal.io:8000") == \
        "FLAGSMITH_API_KEY_flagsmith_corp__internal_io_8000"
    assert cli._host_key_name("http://localhost:8000") == "FLAGSMITH_API_KEY_localhost_8000"
    monkeypatch.delenv("FLAGSMITH_API_KEY", raising=False)
    monkeypatch.setenv("FLAGSMITH_API_KEY_localhost_8000", "scoped")
    assert cli._check_key("http://localhost:8000") == "scoped"


def test_rest_discovery_lists_are_get_only():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.url.query.decode()))
        p = req.url.path
        if p.endswith("/organisations/"):
            return httpx.Response(200, json={"results": [{"id": 3, "name": "o"}], "next": None})
        if p.endswith("/projects/"):
            return httpx.Response(200, json=[{"id": 4, "name": "p"}])
        if p.endswith("/environments/"):
            return httpx.Response(200, json={"results": [{"name": "e", "api_key": "k1"}, {"name": "f", "api_key": "k2"}]})
        if "/environments/k2/experiments/9/" in p:
            return httpx.Response(200, json={"id": 9, "name": "x", "status": "running", "feature": {"id": 2},
                                             "metrics": []})
        return httpx.Response(404, json={"detail": "Not found."})

    from ulysses.flagsmith.rest import RestFlagsmith

    fs = RestFlagsmith("http://fs.test", "k", transport=httpx.MockTransport(handler))
    found, skipped = ck.find_environments(fs, 9)
    assert [m.environment_key for m in found] == ["k2"] and not skipped
    assert {m for m, _, _ in seen} == {"GET"}
    assert ("GET", "/api/v1/projects/", "organisation=3") in seen
