"""``/verify`` (the in-browser verifier) and ``/badge/<contract id>.svg`` (the bound-to-the-mast badge).

The page is the same self-contained file ``ulysses verify-page`` writes, with the committed bundles as examples;
it holds no service state and makes no request back. A badge is drawn from a committed bundle when one holds the
contract (those are public files), otherwise from the service's store, which needs the same read grant as the
contract's pages.
"""

from __future__ import annotations

import functools

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import verify_page as vp


@functools.lru_cache(maxsize=1)
def _page() -> str:
    return vp.page_html(vp.committed_bundles(), served=True)


def register(app, svc, *, granted, scope_of_contract) -> None:
    """``granted(request, scope)`` and ``scope_of_contract(hash)`` are the service's read checks (app.py)."""

    @app.get("/verify", response_class=HTMLResponse)
    def verify_page():
        return HTMLResponse(_page(), headers={"Cache-Control": "no-cache"})

    @app.get("/badge/{cid}.svg")
    def badge(request: Request, cid: str):
        h = vp.normalise_contract_id(cid)
        if h is None:
            raise HTTPException(status_code=404, detail="a contract id is sha256:<64 hex> or the 64 hex digits")
        bundle = vp.committed_bundle_for(h)
        if bundle is not None:
            fields = {**vp.badge_fields(bundle), "contract": h}
        else:
            scope = scope_of_contract(h)
            if scope is None or not granted(request, scope):
                # The same answer for "unknown" and "not yours to read", so the badge does not reveal what exists.
                raise HTTPException(status_code=404, detail="no badge for that contract here")
            fields = vp.store_badge_fields(svc.store, h)
        return Response(vp.badge_svg(fields), media_type="image/svg+xml",
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})
