"""/sirens: "Hear the sirens", a page where the visitor plays the agent.

The visitor watches an experiment arrive look by look and may ship whenever Flagsmith's chance to win looks
good. At the end the page reveals that both arms were identical (an A/A test), and shows what an agent bound
by a signed Ulysses contract did on the same numbers. Then it sails 100 more voyages with both strategies.

Everything random runs in the visitor's browser (``web/src/sirens.js``): the 0/1 conversions, and Flagsmith's
chance to win computed with the same formula as Flagsmith's ``stats.py`` (relative lift with a delta-method
standard error, ``chance_to_win = Phi(lift / SE)``). The only thing the browser does not derive is the
contract's boundary: it is computed here with :mod:`ulysses.boundary` for the fixed look plan below and
embedded in the page as JSON.

The engine skips a look while Flagsmith shows "collecting data" (under its minimum sample), and the boundary
then depends on which looks were counted. Those floors are cumulative, so the uncounted looks are always the
first few; the page therefore carries one boundary row per possible first counted look.
"""

from __future__ import annotations

import functools

from fastapi import Request
from fastapi.responses import HTMLResponse

from .. import boundary as bd

# The look plan the page simulates. Fixed, so the boundaries can be computed once and embedded.
PLAN = {
    "looks": 20,
    "per_arm_per_look": 200,
    "base_rate": 0.10,
    "alpha": 0.05,              # the contract's default two-sided level
    "winning": 0.95,            # Flagsmith's docs call over 95% "Winning"
    "losing": 0.05,
    # Flagsmith's "collecting data" floors (api/experimentation/constants.py)
    "min_identities_per_variant": 50,
    "min_conversions_per_variant": 5,
    "voyages": 100,
}


@functools.lru_cache(maxsize=1)
def boundaries() -> dict:
    """Boundary z per look, keyed by the first counted look (1-based, as a string for JSON).

    Row ``j`` holds ``looks - j + 1`` values, for looks j..K, at information fractions j/K..K/K, with the
    last look spending whatever alpha is left (``final_spends_all``), as the contract does at the horizon.
    ``None`` means no stop is possible at that look (the alpha it may spend is too small to represent).
    """
    k = PLAN["looks"]
    rows: dict[str, list[float | None]] = {}
    for j in range(1, k + 1):
        fr = [i / k for i in range(j, k + 1)]
        rows[str(j)] = [None if b is None else round(float(b), 6)
                        for b in bd.spending_boundaries(fr, PLAN["alpha"], final_spends_all=True)]
    return rows


def page_data() -> dict:
    rows = boundaries()
    full = rows["1"]
    return {
        "plan": PLAN,
        "boundaries": rows,
        # Display copy of the usual row (every look counted), as Flagsmith-style chances.
        "boundary_chance": [None if z is None else bd.z_to_chance(z) for z in full],
    }


def register(app, templates) -> None:
    @app.get("/sirens", response_class=HTMLResponse)
    def sirens_page(request: Request):
        """Hear the sirens: play the agent on a simulated A/A experiment (runs in the browser)."""
        data = page_data()
        return templates.TemplateResponse(request, "sirens.html", {"data": data, "plan": PLAN, "nav": "sirens"})
