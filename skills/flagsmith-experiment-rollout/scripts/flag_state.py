#!/usr/bin/env python3
"""The flag's environment state, for complete.sh (save it), rollback.sh (diff and verify) and cleanup.sh.

Python 3.8+, standard library only. The scripts pipe raw Flagsmith bodies in on stdin, one after another;
nothing here talks to the network.

  flag_state.py snapshot --out PATH --experiment X --flag F --environment-key E --environment-name N
      stdin: GET api/v1/features/featurestates/?environment=<id>&feature=<id>, then `flagsmith feature get F --json`,
             then (optional) `flagsmith flag get F --json`
  flag_state.py plan --snapshot PATH      stdin: the featurestates body now. Prints the diff, then one JSON line.
  flag_state.py verify --snapshot PATH    stdin: the featurestates body now, then `flagsmith eval F --identity ..`
  flag_state.py decision                  stdin: the experiment body. One JSON line: status, flag, kept arm.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

VALUE_TYPES = {"unicode": "string", "str": "string", "string": "string",
               "int": "integer", "integer": "integer", "bool": "boolean", "boolean": "boolean"}


def docs(text: str) -> list:
    """Every JSON document in `text`, in order (the CLI prints one body per call)."""
    dec, i, out = json.JSONDecoder(), 0, []
    while True:
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        if i >= len(text):
            return out
        d, i = dec.raw_decode(text, i)
        out.append(d)


def _rows(body) -> list:
    if isinstance(body, dict):
        body = body.get("results") or []
    return [r for r in body or [] if isinstance(r, dict)]


def _value(fsv):
    """feature_state_value -> {"type": string|integer|boolean, "value": ...} or None."""
    if not isinstance(fsv, dict):
        return None if fsv is None else {"type": "string", "value": str(fsv)}
    t = VALUE_TYPES.get(str(fsv.get("type")), "string")
    v = fsv.get({"string": "string_value", "integer": "integer_value", "boolean": "boolean_value"}[t])
    if v is None and "value" in fsv:
        v = fsv["value"]
    return None if v is None else {"type": t, "value": v}


def _weights(row) -> dict:
    return {str(m.get("multivariate_feature_option")): float(m.get("percentage_allocation") or 0)
            for m in row.get("multivariate_feature_state_values") or []}


def _state(row) -> dict:
    return {"enabled": bool(row.get("enabled")), "value": _value(row.get("feature_state_value")),
            "weights": _weights(row)}


def states(body) -> tuple[dict | None, dict]:
    """(environment default, {feature_segment id: override}) from a featurestates list. Identity overrides are left out."""
    rows = [r for r in _rows(body) if r.get("identity") is None]
    defaults = [r for r in rows if r.get("feature_segment") is None]
    default = max(defaults, key=lambda r: (r.get("version") or 0, r.get("id") or 0)) if defaults else None
    segs = {str(r["feature_segment"]): _state(r) for r in rows if r.get("feature_segment") is not None}
    return (_state(default) if default else None), segs


def _options(feature) -> list:
    feature = feature if isinstance(feature, dict) else {}
    opts = feature.get("variants") or feature.get("multivariate_options") or []
    return [{"id": o.get("id"), "key": o.get("key"), "value": o.get("value")} for o in opts if isinstance(o, dict)]


def _fmt(x) -> str:
    return json.dumps(x) if not isinstance(x, float) else ("%g" % x)


def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ------------------------------------------------------------------------------------------------ snapshot

def snapshot(a, inputs: list) -> int:
    if not inputs:
        print(json.dumps({"error": "no featurestates body on stdin"}))
        return 1
    default, segs = states(inputs[0])
    if default is None:
        print(json.dumps({"error": "the featurestates body has no environment default for this flag"}))
        return 1
    snap = {"experiment": int(a.experiment), "flag": a.flag,
            "environment": {"key": a.environment_key, "name": a.environment_name},
            "options": _options(inputs[1] if len(inputs) > 1 else None),
            "environment_default": default, "segment_overrides": segs,
            "raw": {"featurestates": inputs[0], "feature": inputs[1] if len(inputs) > 1 else None,
                    "flag": inputs[2] if len(inputs) > 2 else None}}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=1, sort_keys=True)
    os.replace(tmp, a.out)
    print(json.dumps({"saved": a.out, "environment_default": default, "segment_overrides": len(segs)}))
    return 0


# ------------------------------------------------------------------------------------------------ plan

def _label(snap: dict, oid: str) -> str:
    for o in snap.get("options") or []:
        if str(o.get("id")) == oid:
            return f"{o.get('key') or o.get('value')} (option {oid})"
    return f"option {oid}"


def diff(snap: dict, now_body) -> tuple[list, list, list]:
    """(lines to show, flag update args, things a restore leaves alone)."""
    want = snap["environment_default"]
    have, segs_now = states(now_body)
    if have is None:
        raise SystemExit(json.dumps({"error": "no environment default for this flag now"}))
    lines, args, left = [], [], []
    same = want["enabled"] == have["enabled"]
    lines.append(f"  enabled: {_fmt(have['enabled'])} -> {_fmt(want['enabled'])}" + ("  (same)" if same else ""))
    if not same:
        args.append("--enable" if want["enabled"] else "--disable")
    wv, hv = want.get("value"), have.get("value")
    same = wv == hv
    lines.append(f"  value: {_fmt(hv and hv['value'])} -> {_fmt(wv and wv['value'])}" + ("  (same)" if same else ""))
    if not same and wv is not None:
        v = wv["value"]
        v = ("true" if v else "false") if isinstance(v, bool) else str(v)
        if "\n" in v:
            raise SystemExit(json.dumps({"error": "the saved value has a line break; restore it in the dashboard"}))
        args += ["--value", v, "--type", wv["type"]]
    ids = sorted(set(want["weights"]) | set(have["weights"]), key=lambda s: (len(s), s))
    changed = False
    for oid in ids:
        w, h = want["weights"].get(oid, 0.0), have["weights"].get(oid, 0.0)
        lines.append(f"  weight {_label(snap, oid)}: {_fmt(h)} -> {_fmt(w)}" + ("  (same)" if w == h else ""))
        changed |= w != h
    if changed:
        args += ["--weight", ",".join(f"{oid}={_fmt(want['weights'].get(oid, 0.0))}" for oid in ids)]
    segs_before = snap.get("segment_overrides") or {}
    for sid in sorted(set(segs_before) | set(segs_now)):
        if sid not in segs_now:
            left.append(f"segment override {sid} existed before and is gone now (complete.sh removes the experiment's "
                        "own rollout override): not recreated")
        elif sid not in segs_before:
            left.append(f"segment override {sid} is new since the snapshot: left as it is")
        elif segs_now[sid] != segs_before[sid]:
            left.append(f"segment override {sid} changed since the snapshot: left as it is")
    return lines, args, left


def plan(a, inputs: list) -> int:
    snap = _load(a.snapshot)
    lines, args, left = diff(snap, inputs[0] if inputs else None)
    print(f"diff for flag {snap['flag']} in {snap['environment']['name']} (now -> before the rollout):")
    print("\n".join(lines))
    for x in left:
        print(f"  not restored: {x}")
    print(json.dumps({"changes": len([x for x in lines if not x.endswith("(same)")]), "args": args}))
    return 0


# ------------------------------------------------------------------------------------------------ verify

def expected(snap: dict) -> dict:
    want = snap["environment_default"]
    full = [oid for oid, w in want["weights"].items() if w >= 100]
    if not want["enabled"]:
        return {"enabled": False}
    if full:
        o = next((o for o in snap.get("options") or [] if str(o.get("id")) == full[0]), {})
        return {"enabled": True, "variant": o.get("key"), "value": o.get("value")}
    if all(w == 0 for w in want["weights"].values()):
        return {"enabled": True, "variant": None, "value": (want.get("value") or {}).get("value")}
    return {"enabled": True}  # a split: a single identity cannot show it, the state check above does


def verify(a, inputs: list) -> int:
    snap = _load(a.snapshot)
    now = inputs[0] if inputs else None
    _, args, _ = diff(snap, now)
    got = inputs[1] if len(inputs) > 1 and isinstance(inputs[1], dict) else {}
    exp = expected(snap)
    bad = []
    if args:
        bad.append("the environment default still differs: " + " ".join(args))
    if bool(got.get("enabled")) != exp["enabled"]:
        bad.append(f"eval enabled {got.get('enabled')}, expected {exp['enabled']}")
    if "variant" in exp:
        gv = got.get("variant") or None
        gv = None if gv == "control" else gv
        if gv != exp["variant"]:
            bad.append(f"eval variant {gv or 'none (control)'}, expected {exp['variant'] or 'none (control)'}")
        elif exp.get("value") is not None and str(got.get("value")) != str(exp["value"]):
            bad.append(f"eval value {got.get('value')!r}, expected {exp['value']!r}")
    if bad:
        print("NOT RESTORED: " + "; ".join(bad) + ". Show the person and stop; do not fix it by hand.")
        return 1
    print(f"RESTORED: flag {snap['flag']} in {snap['environment']['name']} serves what it served before the rollout "
          f"(enabled {_fmt(exp['enabled'])}" + (f", variant {exp['variant'] or 'none (control)'}" if "variant" in exp
                                                 else "") + ").")
    return 0


# ------------------------------------------------------------------------------------------------ decision

def decision(_a, inputs: list) -> int:
    exp = inputs[0] if inputs and isinstance(inputs[0], dict) else {}
    feature = exp.get("feature") if isinstance(exp.get("feature"), dict) else {}
    opts = _options(feature)
    dec = exp.get("rollout_decision")
    rv = exp.get("rollout_variant")
    if dec == "variant":
        o = next((o for o in opts if str(o.get("id")) == str(rv)), {})
        kept, lost = (o.get("key") or f"option {rv}"), ["control"] + [p.get("key") for p in opts if p is not o]
    elif dec == "control":
        kept, lost = "control", [p.get("key") for p in opts]
    elif dec == "disable":
        kept, lost = "flag off", ["control"] + [p.get("key") for p in opts]
    else:
        kept, lost = None, []
    print(json.dumps({"status": exp.get("status"), "flag": feature.get("name"), "rollout_decision": dec,
                      "kept": kept, "lost": [x for x in lost if x]}))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    for name in ("--out", "--experiment", "--flag", "--environment-key", "--environment-name"):
        s.add_argument(name, required=True)
    for name in ("plan", "verify"):
        sub.add_parser(name).add_argument("--snapshot", required=True)
    sub.add_parser("decision")
    a = p.parse_args(argv)
    inputs = docs(sys.stdin.read())
    return {"snapshot": snapshot, "plan": plan, "verify": verify, "decision": decision}[a.cmd](a, inputs)


if __name__ == "__main__":
    sys.exit(main())
