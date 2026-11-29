"""Verification in a browser: the ``/verify`` page, ``ulysses verify-page`` and the bound-to-the-mast badge.

The page is one self-contained HTML file. It inlines ``service/static/verify/verify-core.js`` (a second, independent
implementation of ``verify.verify_bundle`` in plain JavaScript) and ``verify-app.js`` (the page itself), and it can
carry decision bundles as examples. Opened from disk, from GitHub Pages or from the service, it makes no request:
the bundle is read in the browser and every check runs there. ``tests/test_verify_page.py`` runs the JavaScript
under Node over every committed ``data/verify-*.json`` and a set of tampered copies and requires the same lines and
the same result as the Python verifier.

The badge is an SVG naming a contract's hash prefix, its owner and the outcome the bundle records. ``badge_svg``
here and ``badgeSvg`` in verify-core.js draw the same bytes from the same fields (the test holds them to it). A
badge states what a bundle records, not that anyone verified it; the page beside it is what backs it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import contract as ct
from .canonical import short_hash

VERIFY_DIR = Path(__file__).resolve().parent / "service" / "static" / "verify"
_REPO_DATA = Path(__file__).resolve().parents[2] / "data"
BUNDLE_GLOB = "verify-*.json"
_PLACEHOLDER = re.compile(r"__(SERVED|HOME|NAV|EXAMPLES|CORE|APP)__")


def data_dir() -> Path:
    return _REPO_DATA


def committed_bundles(directory: Path | None = None) -> list[Path]:
    """The decision bundles committed in ``data/`` (none when the package runs without the repository)."""
    d = directory or data_dir()
    if not d.is_dir():
        return []
    # The browser verifier checks Ed25519 signatures only; bundles signed with a passkey (webauthn:)
    # are checked by `ulysses verify`, so the page does not offer them as examples.
    return sorted(b for b in d.glob(BUNDLE_GLOB) if "webauthn:" not in b.read_text(encoding="utf-8"))


def _script(text: str) -> str:
    if re.search(r"</script", text, re.IGNORECASE):
        raise ValueError("inline script would close its <script> element")
    return text


def page_html(bundles: list[Path] | None = None, *, served: bool = False) -> str:
    """The verify page with ``bundles`` embedded as examples (their exact bytes, so floats keep their form)."""
    examples = [{"name": p.name, "text": p.read_text(encoding="utf-8")} for p in (bundles or [])]
    nav = ('<a href="/">Contracts</a><a href="/verify" aria-current="page">Verify</a><a href="/explain">New here?</a>'
           if served else '<a href="https://github.com/Dakshhhhh-ops/ulysses">Source</a>')
    values = {
        "SERVED": "1" if served else "0",
        "HOME": "/" if served else "#",
        "NAV": nav,
        # JSON inside <script type="application/json">: only "</" needs escaping.
        "EXAMPLES": json.dumps(examples, ensure_ascii=False).replace("</", "<\\/"),
        "CORE": _script((VERIFY_DIR / "verify-core.js").read_text(encoding="utf-8")),
        "APP": _script((VERIFY_DIR / "verify-app.js").read_text(encoding="utf-8")),
    }
    template = (VERIFY_DIR / "page.html").read_text(encoding="utf-8")
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)


def write_page(out: Path, bundles: list[Path] | None = None) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page_html(bundles, served=False), encoding="utf-8", newline="\n")
    return out


# ---- the badge --------------------------------------------------------------------------------------------

BADGE_COLOURS = {"win": "#1E6B3A", "loss": "#A3361F", "guardrail_breach": "#A3361F", "horizon": "#4B525A",
                 "expired": "#4B525A", "amendment": "#1F4E8C", "open": "#9A4F00"}


def badge_fields(bundle: dict) -> dict[str, Any]:
    """Hash of the last contract in the chain, its owner and the executed outcome (``open`` when none)."""
    entries = bundle.get("contracts") or []
    last = entries[-1] if entries else None
    owner = None
    if last:
        try:
            owner = ct.from_toml(last.get("toml") or "").owner.name
        except Exception:  # noqa: BLE001 - an unreadable contract draws as "unknown"; verify says why
            owner = None
    executed = [p for p in bundle.get("outcomes") or [] if isinstance(p, dict) and p.get("state") == "executed"]
    p = executed[-1] if executed else None
    return {
        "contract": (last or {}).get("hash") or "",
        "owner": owner or "unknown",
        "outcome": (p.get("outcome") or "open") if p else "open",
        "action": (p.get("action") or None) if p else None,
        "serving": ((p.get("result") or {}).get("serving") or None) if p else None,
    }


def _xml(s: Any) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def badge_svg(fields: dict[str, Any]) -> str:
    left = "bound to the mast"
    outcome = (fields.get("outcome") or "open").replace("_", " ")
    tail = f" → {fields['serving']}" if fields.get("serving") else ""
    right = f"{short_hash(fields.get('contract') or '', 12)} · {fields.get('owner')} · {outcome}{tail}"
    colour = BADGE_COLOURS.get(fields.get("outcome") or "", BADGE_COLOURS["open"])
    lw, rw = len(left) * 7 + 34, len(right) * 7 + 20
    w = lw + rw
    title = f"Ulysses stop contract {fields.get('contract') or ''}, owner {fields.get('owner')}, outcome {outcome}{tail}"
    return "".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="22" viewBox="0 0 {w} 22" role="img" '
        f'aria-label="{_xml(title)}">',
        f"<title>{_xml(title)}</title>",
        f'<rect width="{w}" height="22" fill="#121518"/>',
        f'<rect x="{lw}" width="{rw}" height="22" fill="{colour}"/>',
        '<path d="M9 4v14M5 8h8M6 18c1.5-2 4.5-2 6 0" fill="none" stroke="#F4F2EC" stroke-width="1.4" '
        'stroke-linecap="round"/>',
        '<g fill="#F4F2EC" font-family="ui-monospace,Consolas,Menlo,monospace" font-size="11.5">',
        f'<text x="24" y="15">{_xml(left)}</text>',
        f'<text x="{lw + 10}" y="15">{_xml(right)}</text>',
        "</g></svg>",
    ])


def normalise_contract_id(cid: str) -> str | None:
    """``sha256:<64 hex>`` from either that or the bare hex; None for anything else."""
    cid = cid.strip().lower()
    if cid.startswith("sha256:"):
        cid = cid[7:]
    return "sha256:" + cid if re.fullmatch(r"[0-9a-f]{64}", cid) else None


def committed_bundle_for(contract_hash: str, directory: Path | None = None) -> dict | None:
    """The committed bundle whose chain holds ``contract_hash`` (public data: these files are in the repository)."""
    for path in committed_bundles(directory):
        try:
            b = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(isinstance(c, dict) and c.get("hash") == contract_hash for c in b.get("contracts") or []):
            return b
    return None


def store_badge_fields(store, contract_hash: str) -> dict[str, Any] | None:
    """Badge fields for a contract the service holds: its owner and the executed outcome on its experiment."""
    row = store.contract_row(contract_hash)
    if not row:
        return None
    owner = ((row.get("canonical") or {}).get("owner") or {}).get("name") or "unknown"
    executed = []
    for r in store.contracts_for(row["environment"], row["experiment_id"]):
        executed += [p for p in store.proposals_for(r["hash"]) if p.get("state") == "executed"]
    p = executed[-1] if executed else None
    result = json.loads(p["result"]) if p and p.get("result") else {}
    return {"contract": contract_hash, "owner": owner, "outcome": (p or {}).get("outcome") or "open",
            "action": (p or {}).get("action"), "serving": result.get("serving") or None}
