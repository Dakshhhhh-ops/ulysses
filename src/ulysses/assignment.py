"""Which arm each identity got, worked out again with Flagsmith's own evaluation engine.

Flagsmith decides an identity's variation itself: the experiment's rollout segment (a percentage split on
``$.identity.key``, plus any audience rules) carries a segment override of the flag with the variations'
percentage allocations, and the identity is placed by hashing (``flag_engine.utils.hashing``: MD5 of the
feature state's id and the identity key). The same code, ``flagsmith-flag-engine``, runs inside Flagsmith's
API and inside its SDKs' local evaluation. Flagsmith 2.295.2 locks ``flagsmith-flag-engine`` 11.1.2
(``api/uv.lock`` of that release; ``api/pyproject.toml`` asks for ``>=11.1.0,<12``), and so does this project
(through the ``flagsmith`` SDK it depends on, and pinned in ``pyproject.toml``).

Given an environment document (what ``GET /api/v1/environments/<key>/document/`` returns, the same document
the SDK's local evaluation reads), ``evaluate`` maps it to an evaluation context with the SDK's own mapper and
asks the engine for the flag, with no network. ``check_exposures`` compares that with a recorded list of
identities and the variation Flagsmith served each of them, and ``check_read_back`` checks the read-back the
service records after it completes an experiment: a fresh identity, never part of the experiment, evaluated by
Flagsmith after the ``complete`` call, which must get the shipped variation.

Nothing here can say more than the data recorded. A bundle without identities says "not recorded in this
bundle"; it is not counted as a pass.
"""

from __future__ import annotations

import json
import re
import secrets
from importlib import metadata
from pathlib import Path
from typing import Any, Callable

ENGINE_DIST = "flagsmith-flag-engine"
FLAGSMITH_RELEASE = "2.295.2"
FLAGSMITH_RELEASE_ENGINE = "11.1.2"  # api/uv.lock of Flagsmith 2.295.2
CONTROL = "control"
READBACK_PREFIX = "ulysses-readback-"
INFO = "INFO"  # a line that reports what a bundle holds; it is neither a pass nor a failure

_TIME_KEY = re.compile(r"^(as_of|time|timestamp|date|datetime)$|_at$|_date$", re.IGNORECASE)


def engine_version() -> str | None:
    try:
        return metadata.version(ENGINE_DIST)
    except metadata.PackageNotFoundError:
        return None


def engine_label(version: str | None = None) -> str:
    v = version or engine_version() or "not installed"
    return f"{ENGINE_DIST} {v}"


def fresh_identity() -> str:
    """An identifier no experiment traffic uses (the demo's are visitor-..., aa-..., verify-...)."""
    return READBACK_PREFIX + secrets.token_hex(6)


# ============================================================================ the document


def _fs_for(feature_states: list[dict] | None, flag: str) -> list[dict]:
    keep = ("feature", "enabled", "django_id", "featurestate_uuid", "feature_state_value",
            "multivariate_feature_state_values", "feature_segment", "metadata")
    out = []
    for fs in feature_states or []:
        if (fs.get("feature") or {}).get("name") != flag:
            continue
        row = {k: fs[k] for k in keep if k in fs}
        row["feature"] = {k: fs["feature"][k] for k in ("id", "name") if k in fs["feature"]}
        out.append(row)
    return out


def _no_time_keys(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _no_time_keys(x) for k, x in v.items() if not (isinstance(k, str) and _TIME_KEY.search(k))}
    if isinstance(v, list):
        return [_no_time_keys(x) for x in v]
    return v


def prune_document(doc: dict, flag: str) -> dict:
    """The part of an environment document that decides ``flag`` for an identity, and nothing else.

    Kept: the environment's client key and name (the hashing uses the client key in the identity key), the
    flag's environment default, every segment that overrides the flag with its rules and that override, and
    the identity overrides of the flag. Dropped: other flags, integration configs (they can hold third-party
    keys) and every time field, so the result can go into a bundle."""
    segments = []
    for s in (doc.get("project") or {}).get("segments") or []:
        fss = _fs_for(s.get("feature_states"), flag)
        if fss:
            segments.append({"id": s.get("id"), "name": s.get("name"), "rules": s.get("rules") or [],
                             "feature_states": fss})
    overrides = []
    for o in doc.get("identity_overrides") or []:
        fss = _fs_for(o.get("identity_features"), flag)
        if fss:
            overrides.append({"identifier": o.get("identifier"), "identity_features": fss})
    out = {
        "api_key": doc.get("api_key"),
        "name": doc.get("name"),
        "project": {"id": (doc.get("project") or {}).get("id"), "name": (doc.get("project") or {}).get("name"),
                    "segments": segments},
        "feature_states": _fs_for(doc.get("feature_states"), flag),
        "identity_overrides": overrides,
    }
    return _no_time_keys(out)


# ============================================================================ evaluation


def evaluate(doc: dict, flag: str, identifier: str, traits: dict | None = None) -> dict:
    """The flag for one identity, from the document alone, by Flagsmith's engine.

    Returns ``variant`` (the variation key; ``control`` when the identity falls in no named variation, None
    when the flag has no variations for it), ``value``, ``enabled``, ``reason`` (the engine's own, for example
    ``TARGETING_MATCH; segment=experiment-12-rollout``) and ``found`` (False if the document has no such flag).
    """
    from flag_engine import engine
    from flagsmith.mappers import (
        map_context_and_identity_data_to_context,
        map_environment_document_to_context,
        map_environment_document_to_identity_overrides_segments,
    )

    ctx = map_environment_document_to_context(doc)
    ctx = map_context_and_identity_data_to_context(ctx, identifier, traits or {})
    own = map_environment_document_to_identity_overrides_segments(doc).get(identifier)
    if own is not None:
        ctx["segments"] = {**(ctx.get("segments") or {}), own["key"]: own}
    flags = engine.get_evaluation_result(ctx)["flags"]
    r = flags.get(flag)
    if r is None:
        return {"found": False, "variant": None, "value": None, "enabled": None, "reason": None}
    return {"found": True, "variant": r.get("variant"), "value": r.get("value"), "enabled": r.get("enabled"),
            "reason": r.get("reason")}


def served_key(value: Any, variant: str | None, options: dict[str, Any]) -> str | None:
    """The variation key a flag result stands for: the engine's or Flagsmith's ``variant`` when it gave one,
    else the variation whose value it serves (``options`` maps key -> value; control's value under ``control``)."""
    if variant:
        return variant
    hits = [k for k, v in options.items() if v == value]
    return hits[0] if len(hits) == 1 else None


# ============================================================================ recording


def exposure_log_path(db: str | Path, environment: str, experiment_id: int) -> Path:
    """Where traffic scripts write which identity Flagsmith served which variation (next to the store)."""
    return Path(db).parent / "exposures" / f"{environment}-{int(experiment_id)}.jsonl"


class ExposureLog:
    """Append-only record of identity -> variation, one JSON line each, plus the environment document the
    identities were evaluated against (written first). No times are written."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def document(self, doc: dict, flag: str, source: str) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"environment_document": prune_document(doc, flag), "flag": flag,
                                "source": source}) + "\n")

    def served(self, identity: str, variant: str | None, traits: dict | None = None) -> None:
        row: dict[str, Any] = {"identity": identity, "served": variant}
        if traits:
            row["traits"] = traits
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


def load_exposures(path: str | Path, max_identities: int | None = None) -> dict | None:
    """The bundle's ``assignments`` section from an exposure log, or None when there is no log (or no identity).

    A log can hold more than one document: a recorder writes a new one whenever the flag's part of the document
    changes (an experiment's weights moved, or it completed). Each identity is then checked against the document
    recorded before it (``document``: its index in ``environment_documents``). ``max_identities`` keeps an evenly
    spaced subset, to keep a bundle small; ``identities_recorded`` says how many there were."""
    p = Path(path)
    if not p.exists():
        return None
    docs: list[dict] = []
    flag = source = None
    rows: list[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if "environment_document" in row:
            if not docs or docs[-1] != row["environment_document"]:
                docs.append(row["environment_document"])
            flag, source = row.get("flag") or flag, row.get("source") or source
        elif "identity" in row:
            r = {k: row[k] for k in ("identity", "served", "traits") if k in row}
            if docs:
                r["document"] = len(docs) - 1
            rows.append(r)
    if not rows:
        return None
    total = len(rows)
    if max_identities and total > max_identities:
        step = total / max_identities
        rows = [rows[int(i * step)] for i in range(max_identities)]
    out: dict[str, Any] = {"flag": flag, "source": source, "identities_recorded": total, "exposures": rows,
                           "recorded_with": engine_label()}
    if len(docs) == 1:
        out["environment_document"] = docs[0]
        for r in rows:
            r.pop("document", None)
    else:
        out["environment_documents"] = docs
    return out


class SdkExposureRecorder:
    """Records, from an app's own ``flagsmith`` SDK client in local evaluation, which variation each identity was
    served and the environment document the SDK evaluated it with (the exact one it fetched, pruned to the flag).

    Opt-in: wrap a client with ``SdkExposureRecorder(sdk, flag, log)`` and call ``served(identity, variant)``
    after each ``get_experiment_flag``. The client's document fetch is wrapped so the recorder sees what the SDK
    sees; a new document row is written only when the flag's part of it changes."""

    def __init__(self, sdk: Any, flag: str, log: ExposureLog, source: str):
        import threading

        self.sdk, self.flag, self.log, self.source = sdk, flag, log, source
        self._lock = threading.Lock()
        self._doc: dict | None = None
        self._written: dict | None = None
        fetch = sdk._get_json_response

        def recording_fetch(url, method, *args, **kw):
            data = fetch(url, method, *args, **kw)
            if url == getattr(sdk, "environment_url", None) and isinstance(data, dict):
                self._doc = data
            return data

        sdk._get_json_response = recording_fetch
        if not getattr(sdk, "offline_mode", False):
            sdk.update_environment()  # the first fetch ran before the wrap

    def served(self, identity: str, variant: str | None, traits: dict | None = None) -> None:
        with self._lock:
            if self._doc is not None:
                pruned = prune_document(self._doc, self.flag)
                if pruned != self._written:
                    self.log.document(self._doc, self.flag, self.source)
                    self._written = pruned
            self.log.served(identity, variant, traits)


# ============================================================================ checks


def _options(doc: dict | None, flag: str) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    for fs in (doc or {}).get("feature_states") or []:
        if (fs.get("feature") or {}).get("name") == flag:
            opts[CONTROL] = fs.get("feature_state_value")
            for mv in fs.get("multivariate_feature_state_values") or []:
                o = mv.get("multivariate_feature_option") or {}
                if o.get("key"):
                    opts[o["key"]] = o.get("value")
    return opts


def check_exposures(section: Any, flag: str | None, add: Callable[[str, str, str], None]) -> None:
    """One line: how many recorded identities the engine places in the arm Flagsmith served them."""
    name = "identity assignment"
    label = engine_label()
    if not isinstance(section, dict) or not section.get("exposures"):
        add(INFO, name, "not recorded in this bundle: it holds Flagsmith's identity counts per arm at each look, "
                        "not which identity was served which arm, so Flagsmith's assignment cannot be re-derived "
                        f"with {label} from it")
        return
    docs = section.get("environment_documents")
    doc = section.get("environment_document")
    if not isinstance(docs, list) or not docs:
        docs = [doc] if isinstance(doc, dict) else []
    flag = section.get("flag") or flag
    rows = section["exposures"]
    if not docs or not all(isinstance(d, dict) for d in docs) or not flag:
        add(INFO, name, f"{len(rows)} identities are recorded but no environment document, so the engine has "
                        "nothing to evaluate them against")
        return
    if engine_version() is None:
        add("SKIP", name, f"{ENGINE_DIST} is not installed here")
        return
    mismatches, counts = [], {}
    for r in rows:
        i = r.get("document", 0)
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(docs):
            mismatches.append((r.get("identity"), r.get("served"), "no such recorded document"))
            continue
        got = evaluate(docs[i], flag, str(r.get("identity")), r.get("traits"))
        arm = got["variant"]
        counts[arm] = counts.get(arm, 0) + 1
        if arm != r.get("served"):
            mismatches.append((r.get("identity"), r.get("served"), arm))
    n = len(rows)
    split = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0])))
    what = "the recorded environment document" if len(docs) == 1 else f"the {len(docs)} recorded environment documents"
    where = f"Flagsmith's own engine ({label}, offline, from {what})"
    total = section.get("identities_recorded")
    if isinstance(total, int) and not isinstance(total, bool) and total > n:
        where += f"; the bundle keeps an evenly spaced {n} of the {total} identities recorded"
    if mismatches:
        shown = "; ".join(f"{i}: Flagsmith served {s!r}, engine gives {e!r}" for i, s, e in mismatches[:10])
        more = f" (and {len(mismatches) - 10} more)" if len(mismatches) > 10 else ""
        add("FAIL", name, f"{n - len(mismatches)} of {n} identities match {where}; mismatches: {shown}{more}")
    else:
        add("PASS", name, f"{n} of {n} identities match {where}: {split}")


def bundle_assignment_check(bundle: dict, add: Callable[[str, str, str], None]) -> None:
    """The ``identity assignment`` line for ``ulysses verify --bundle``: the bundle's ``assignments`` section
    (written by ``export_bundle`` when the run recorded an exposure log), checked by ``check_exposures``."""
    if "assignments" not in bundle:
        return  # no line at all: a bundle without recorded identities prints exactly what it printed before
    final = bundle.get("flagsmith_final") if isinstance(bundle.get("flagsmith_final"), dict) else {}
    check_exposures(bundle.get("assignments"), final.get("flag"), add)


def check_read_back(add: Callable[[str, str, str], None], name: str, ship: str, flag: str, result: dict | None,
                    seen: set[str] | None = None) -> None:
    """The service's read-back after ``complete``: a fresh identity must be served what the action ships."""
    rb = (result or {}).get("read_back")
    line = f"{name} read back"
    if not isinstance(rb, dict):
        add(INFO, line, "not recorded in this bundle (the service did not yet read the flag back after "
                        "completing when this outcome was executed)")
        return
    ident = rb.get("identity") or "?"
    if seen and ident in seen:
        add("FAIL", line, f"the read-back identity {ident} is one of the experiment's own identities, not a "
                          "fresh one")
        return
    served = rb.get("served")
    if rb.get("state") != "read" or served is None:
        add("SKIP", line, f"the service could not read the flag back: {rb.get('detail') or rb.get('state')}")
        return
    if served != ship:
        add("FAIL", line, f"after complete, Flagsmith served {served!r} to new identity {ident}; the action "
                          f"ships {ship!r}")
        return
    add("PASS", line, f"after complete, Flagsmith served {served!r} on flag {flag} to new identity {ident}, "
                      f"never part of the experiment ({rb.get('source') or 'Flagsmith flag evaluation'})")
    doc = rb.get("environment_document")
    if isinstance(doc, dict):
        if engine_version() is None:
            add("SKIP", f"{line} (engine)", f"{ENGINE_DIST} is not installed here")
            return
        got = evaluate(doc, flag, ident)
        opts = _options(doc, flag)
        key = served_key(got["value"], got["variant"], opts) if got["found"] else None
        if key != ship:
            add("FAIL", f"{line} (engine)", f"{engine_label()} on the environment document recorded after "
                                            f"complete gives {key!r} for {ident}; the action ships {ship!r}")
        else:
            add("PASS", f"{line} (engine)", f"{engine_label()}, offline on the environment document recorded "
                                            f"after complete, also gives {ship!r} for {ident} ({got['reason']})")


# ============================================================================ the read-back itself


def read_back(gateway: Any, environment: str, flag: str, ship: str, *, identity: str | None = None,
              tries: int = 6, wait: Callable[[float], None] | None = None) -> dict:
    """Ask Flagsmith what ``flag`` serves a fresh identity, after ``complete``.

    ``gateway.identity_flag(environment, identifier, flag)`` returns ``{"enabled", "value", "variant"}`` as
    Flagsmith's flag evaluation answers for that identity (transient: Flagsmith stores no identity). Flagsmith
    Cloud serves flags from its edge, which can lag a write by seconds, so a read that does not show ``ship``
    yet is repeated up to ``tries`` times. When the gateway can also read the environment document, it is kept
    (pruned to this flag) so a verifier can evaluate the same identity offline with the engine."""
    import time

    identity = identity or fresh_identity()
    wait = wait or time.sleep
    if not hasattr(gateway, "identity_flag"):
        return {"state": "not read", "identity": identity, "flag": flag, "expected": ship,
                "detail": "this Flagsmith gateway cannot evaluate a flag for an identity"}
    served = got = None
    attempts = 0
    err = None
    doc, doc_error = None, None
    if hasattr(gateway, "environment_document"):
        try:
            doc = prune_document(gateway.environment_document(environment), flag)
        except Exception as exc:  # noqa: BLE001
            doc_error = f"{type(exc).__name__}"[:80]
    opts = _options(doc, flag)
    for attempts in range(1, max(1, tries) + 1):
        try:
            got = gateway.identity_flag(environment, identity, flag)
            err = None
        except Exception as exc:  # noqa: BLE001 - the read-back never undoes or blocks the executed action
            got, err = None, f"{type(exc).__name__}: {exc}"[:200]
        if got is not None:
            served = got.get("variant") or served_key(got.get("value"), None, got.get("options") or opts)
        if served == ship:
            break
        if attempts < tries:
            wait(min(2.0 * attempts, 5.0))
    out: dict[str, Any] = {"identity": identity, "flag": flag, "expected": ship, "attempts": attempts,
                           "source": "Flagsmith's flag evaluation for an identity (POST /api/v1/identities/, "
                                     "transient), after the complete call"}
    if got is None:
        out.update(state="error", detail=err or "no answer")
        return out
    if doc is not None:
        out["environment_document"], out["engine"] = doc, engine_label()
    elif doc_error:
        out["environment_document_error"] = doc_error
    out.update(state="read", served=served, value=got.get("value"), enabled=got.get("enabled"),
               matches=served == ship)
    return out


def read_back_words(rb: dict | None, flag: str) -> str | None:
    """'Read back: a new visitor now gets bold' for the card and the voyage, or None."""
    if not isinstance(rb, dict):
        return None
    if rb.get("state") != "read":
        return f"Read back: could not read flag {flag} for a new visitor ({rb.get('detail') or rb.get('state')})"
    if rb.get("matches"):
        return f"Read back: a new visitor now gets {rb.get('served')}"
    return (f"Read back: a new visitor gets {rb.get('served')!s}, not {rb.get('expected')} "
            f"(after {rb.get('attempts')} reads)")
