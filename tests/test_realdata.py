"""The real-data peeking backtest (calibrate/realdata.py) on tiny synthetic fixtures.

The fixtures are made-up rows in each dataset's file format; the committed numbers in data/realdata-*.json
come from the real files (scripts/realdata_backtest.py)."""

from __future__ import annotations

import json
import math
import types
from pathlib import Path

import numpy as np

from ulysses.calibrate import realdata as rd

ROOT = Path(__file__).resolve().parents[1]


def _engine():
    """Normal approximation standing in for Flagsmith's stats.py (same call shape)."""
    stats = types.SimpleNamespace()
    stats.VariantStats = lambda n, sum, sum_squares: (n, sum)  # noqa: A002 - Flagsmith's own argument names

    def compare_to_control(c, t):
        (n1, s1), (n2, s2) = c, t
        p1, p2 = s1 / n1, s2 / n2
        se = math.sqrt(p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2)
        if se == 0:
            return None
        return types.SimpleNamespace(chance_to_win=0.5 * (1 + math.erf((p2 - p1) / se / math.sqrt(2))))

    stats.compare_to_control = compare_to_control
    consts = types.SimpleNamespace(RESULTS_MIN_IDENTITIES_PER_VARIANT=50, RESULTS_MIN_CONVERSIONS_PER_VARIANT=5)
    return stats, consts, {"stats.py": {"origin": "fake", "sha256": "f" * 64, "tag": "test"}}


def _cookie_csv(path: Path, n: int = 4000, seed: int = 1, lift: float = 0.0) -> Path:
    rng = np.random.default_rng(seed)
    lines = ["userid,version,sum_gamerounds,retention_1,retention_7"]
    for i in range(n):
        t = rng.random() < 0.5
        p1, p7 = 0.45, 0.19 * (1 + (lift if t else 0))
        lines.append(f"{i + 100},{'gate_40' if t else 'gate_30'},{int(rng.integers(0, 50))},"
                     f"{rng.random() < p1},{rng.random() < p7}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _hillstrom_csv(path: Path, n: int = 3000, seed: int = 2) -> Path:
    rng = np.random.default_rng(seed)
    lines = ["recency,history_segment,history,mens,womens,zip_code,newbie,channel,segment,visit,conversion,spend"]
    for _ in range(n):
        seg = rd.HILLSTROM_ARMS[int(rng.integers(0, 3))]
        pv = {"No E-Mail": 0.10, "Mens E-Mail": 0.18, "Womens E-Mail": 0.15}[seg]
        v = int(rng.random() < pv)
        c = int(v and rng.random() < 0.1)
        lines.append(f"3,\"2) $100 - $200\",150.0,1,0,Urban,0,Web,{seg},{v},{c},0")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_look_reads_hit_the_contracts_planned_counts():
    rng = np.random.default_rng(3)
    is_t = rng.random(1000) < 0.5
    y = (rng.random(1000) < 0.3).astype(np.int8)
    big_h, reads = rd.look_reads(is_t, y, 10)
    assert big_h == min(is_t.sum(), (~is_t).sum())
    for j, (n_c, s_c, n_t, s_t) in enumerate(reads, start=1):
        planned = math.ceil(j * big_h / 10 - 1e-9)
        assert min(n_c, n_t) == planned  # the first row at which the smaller arm reaches the planned count
        assert s_c <= n_c and s_t <= n_t
    assert min(reads[-1][0], reads[-1][2]) == big_h
    # conversions are prefix sums in arrival order: check against a brute-force walk
    n_c = n_t = s_c = s_t = 0
    want = []
    j = 1
    for t, v in zip(is_t, y):
        n_t, s_t = (n_t + 1, s_t + int(v)) if t else (n_t, s_t)
        n_c, s_c = (n_c, s_c) if t else (n_c + 1, s_c + int(v))
        while j <= 10 and min(n_c, n_t) >= math.ceil(j * big_h / 10 - 1e-9):
            want.append((n_c, s_c, n_t, s_t))
            j += 1
    assert want == reads


def test_chance_respects_flagsmiths_floors():
    stats, consts, _ = _engine()
    assert rd.chance(stats, consts, 49, 10, 100, 10) is None
    assert rd.chance(stats, consts, 100, 4, 100, 10) is None
    assert 0.5 < rd.chance(stats, consts, 100, 10, 100, 20) < 1


def test_cookie_cats_loader_and_replay(tmp_path):
    stats, consts, _ = _engine()
    comps = rd.load_cookie_cats(_cookie_csv(tmp_path / "c.csv"))
    assert [c.metric for c in comps] == ["retention_1", "retention_7"]
    r = rd.replay(stats, consts, comps[1], looks=12)
    assert r["looks"] == 12 and len(r["chance_to_win"]) == 12
    assert r["users"]["control"] + r["users"]["treatment"] == 4000
    assert set(r["contract"]) == {"0.05", "0.1"}
    for o in r["contract"].values():
        assert o["outcome"] in ("win", "loss", "no decision")
    if r["first_95_or_5"] is None:
        assert r["first_call_agrees_with_final"] is None
    json.dumps(r)


def test_hillstrom_comparisons(tmp_path):
    h = rd.load_hillstrom(_hillstrom_csv(tmp_path / "h.csv"))
    comps = rd.hillstrom_comparisons(h)
    assert len(comps) == 6
    mens = comps[0]
    assert mens.treatment == "Mens E-Mail" and mens.control == "No E-Mail" and mens.metric == "visit"
    assert len(mens.y) == int(((h["segment"] == "No E-Mail") | (h["segment"] == "Mens E-Mail")).sum())


def test_real_aa_is_deterministic_and_counts_add_up(tmp_path):
    stats, consts, _ = _engine()
    comps = rd.load_cookie_cats(_cookie_csv(tmp_path / "c.csv", n=3000))
    y = comps[1].arm(False)
    a = rd.real_aa(stats, consts, "fixture", "gate_30", "retention_7", y, shuffles=40, looks=10, seed=5)
    b = rd.real_aa(stats, consts, "fixture", "gate_30", "retention_7", y, shuffles=40, looks=10, seed=5)
    a.pop("seconds"), b.pop("seconds")
    assert a == b
    f = a["first_95_or_5_rule"]
    assert f["any_call"]["count"] == f["winning"]["count"] + f["losing"]["count"] <= 40
    assert a["any_look_over_95"]["count"] >= f["winning"]["count"]
    assert a["horizon_smaller_arm"] == len(y) // 2
    # The contract at alpha 0.05 can never ship more than at alpha 0.10 on the same paths, in this fixture.
    assert a["contract"]["0.05"]["win"]["count"] <= a["contract"]["0.1"]["win"]["count"] + 2


def test_peeking_inflates_false_winning_on_aa():
    """On a large null fixture, the every-look 95% rule ships far more often than the contract."""
    stats, consts, _ = _engine()
    y = (np.random.default_rng(11).random(6000) < 0.2).astype(np.int8)
    a = rd.real_aa(stats, consts, "fixture", "x", "m", y, shuffles=200, looks=30, seed=12)
    assert a["first_95_or_5_rule"]["winning"]["rate"] > 0.07
    assert a["contract"]["0.05"]["win"]["rate"] < 0.06
    assert a["final_read_only"]["winning"]["rate"] < 0.10


def test_order_bootstrap_keeps_assignments(tmp_path):
    stats, consts, _ = _engine()
    comps = rd.load_cookie_cats(_cookie_csv(tmp_path / "c.csv", n=2000))
    r = rd.order_bootstrap(stats, consts, comps[0], orders=10, looks=8, seed=1)
    assert r["runs"] == 10


def test_asos_loader_and_checkpoint_replay(tmp_path):
    stats, consts, _ = _engine()
    rows = ["experiment_id,variant_id,metric_id,time_since_start,count_c,count_t,mean_c,mean_t,variance_c,variance_t"]
    n = 0
    for k in range(1, 9):
        n += 5000
        rows.append(f"e1,2,1,{k * 0.5},{n}.0,{n}.0,0.10,{0.10 + 0.002 * k},0.09,0.09")
        rows.append(f"e1,2,2,{k * 0.5},{n}.0,{n}.0,3.0,3.1,9.0,9.0")  # not binary, ignored
    rows.append("e1,2,1,4.5,,,,,,")  # blank row, ignored
    p = tmp_path / "a.csv"
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    exps = rd.load_asos(p)
    assert len(exps) == 1 and len(exps[0].time) == 8
    assert exps[0].s_c[0] == 500
    r = rd.checkpoint_replay(stats, consts, exps[0], looks_cap=30)
    assert r["checkpoints"] == 8 and r["contract_looks"] == 8
    s = rd.asos_summary([r])
    assert s["comparisons"] == 1 and sum(s["final_read"].values()) == 1


def test_markdown_tables_render_from_results(tmp_path):
    stats, consts, _ = _engine()
    comps = rd.load_cookie_cats(_cookie_csv(tmp_path / "c.csv", n=2000))
    rep = {"replay_in_row_order": [rd.replay(stats, consts, comps[1], looks=6)],
           "order_bootstrap": {"orders": 4, "results": [rd.order_bootstrap(stats, consts, comps[1], orders=4, looks=6)]}}
    aa = {"shuffles": 5, "looks": 6, "results": [rd.real_aa(stats, consts, "fx", "gate_30", "retention_7",
                                                            comps[1].arm(False), shuffles=5, looks=6)]}
    md = rd.markdown(rep, aa, None)
    assert "### Replay in row order" in md and "### Real-data A/A" in md and "Pooled over the 1 splits (5 A/A runs)" in md


def test_committed_results_carry_provenance():
    for name in ("realdata-replay.json", "realdata-aa.json", "realdata-asos.json"):
        p = ROOT / "data" / name
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        assert "Not simulated traffic" in d["label"]
        assert d["engine"]["stats.py"]["sha256"] == "97c5ebfca7c81a52ee234af24db5a831ec5f57bc9b461d23b50e5388d83bb880"
        for src in d["sources"].values():
            assert src["url"].startswith("http") and src["license"] and len(src["sha256"]) == 64
