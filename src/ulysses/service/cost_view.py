"""``/cost``: what peeking costs a team, drawn from the committed calibration (``ulysses.cost``).

Public like ``/explain``: no Flagsmith, no contract store, no read capability. The inputs arrive as query
parameters, so the page works without JavaScript and every result has a link.
"""

from __future__ import annotations

import math

from fastapi import Request
from fastapi.responses import HTMLResponse

from .. import cost

ROW_MAX = 100          # hulls drawn per row; above that one hull stands for several experiments
PER_LINE = 20
CELL_W, CELL_H = 30, 30


def _float(v: str | None, default: float) -> float:
    if v is None or str(v).strip() == "":
        return default
    return float(str(v).strip().rstrip("%"))


def _row(red: float, hulls: int) -> dict:
    """A year of do-nothing experiments as hulls; ``red`` of them (fractional) shipped."""
    ships = []
    for i in range(hulls):
        fill = max(0.0, min(1.0, red - i))
        ships.append({"x": (i % PER_LINE) * CELL_W + CELL_W / 2, "y": (i // PER_LINE) * CELL_H + CELL_H - 8,
                      "fill": round(fill, 3), "i": i})
    lines = max(1, math.ceil(hulls / PER_LINE))
    return {"ships": ships, "w": PER_LINE * CELL_W, "h": lines * CELL_H + 2}


def _rows(e: dict) -> dict:
    year_nulls = 4 * e["nulls_quarter"]
    n = math.ceil(year_nulls - 1e-9)
    per = max(1, math.ceil(n / ROW_MAX))
    hulls = math.ceil(n / per) if n else 0
    return {"per_hull": per, "hulls": hulls, "year_nulls": year_nulls,
            "first": _row(e["first"]["per_year"] / per, hulls),
            "contract": _row(e["contract"]["per_year"] / per, hulls)}


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _n(x: float, places: int = 2) -> str:
    return f"{x:,.{places}f}"


def page(params: dict) -> dict:
    d = cost.DEFAULTS
    form = {"experiments": params.get("experiments", d["experiments"]), "looks": params.get("looks", d["looks"]),
            "null_share": params.get("null_share", round(d["null_share"] * 100)),
            "days": params.get("days", d["days_per_change"]), "alpha": params.get("alpha", d["alpha"])}
    error = None
    try:
        data = cost.table()
    except cost.CostError as exc:
        return {"fatal": str(exc), "form": form}
    try:
        share = _float(form["null_share"], d["null_share"] * 100) / 100
        e = cost.estimate(_float(form["experiments"], d["experiments"]), int(_float(form["looks"], d["looks"])),
                          share, _float(form["days"], d["days_per_change"]), form["alpha"] or d["alpha"], data=data)
    except (cost.CostError, ValueError) as exc:
        error = str(exc) if isinstance(exc, cost.CostError) else "Every field takes a number."
        e = cost.estimate(data=data)
    i = e["inputs"]
    if not error:
        form = {"experiments": cost._num(i["experiments"]).replace(",", ""), "looks": i["looks"],
                "null_share": f"{100 * i['null_share']:g}", "days": f"{i['days_per_change']:g}", "alpha": i["alpha"]}
    table_rows = []
    for k, r in e["rows"].items():
        c = r["contract"][i["alpha"]]
        table_rows.append({"looks": k, "selected": k == i["looks"],
                           "first": f"{_pct(r['first']['rate'])}", "first_ci": f"{_pct(r['first']['lo'])}–{_pct(r['first']['hi'])}",
                           "first_n": f"{r['first']['k']:,} of {r['first']['n']:,}",
                           "contract": _pct(c["rate"]), "contract_ci": f"{_pct(c['lo'])}–{_pct(c['hi'])}",
                           "contract_n": f"{c['k']:,} of {c['n']:,}"})

    def side(s: dict) -> dict:
        return {**s, "rate_t": _pct(s["rate"]), "lo_t": _pct(s["lo"]), "hi_t": _pct(s["hi"]),
                "q_t": _n(s["per_quarter"]), "qlo_t": _n(s["lo_quarter"]), "qhi_t": _n(s["hi_quarter"]),
                "y_t": _n(s["per_year"], 1), "ylo_t": _n(s["lo_year"], 1), "yhi_t": _n(s["hi_year"], 1),
                "dq_t": _n(s["days_quarter"], 1), "dy_t": _n(s["days_year"], 1), "about": cost.about(s["per_quarter"])}

    pw = e.get("power")
    power = ({"lift": pw["lift"], "runs": pw["runs"], "first_t": _pct(pw["first"]), "wrong_t": _pct(pw["first_wrong"]),
              "contract_t": _pct(pw["contract"][i["alpha"]])} if pw and i["alpha"] in pw["contract"] else None)
    small = any(s["n"] < 1000 for s in (e["first"], e["contract"]))
    s30 = e["rows"][e["design"]["looks"]]
    return {
        "e": e, "form": form, "error": error, "first": side(e["first"]), "contract": side(e["contract"]),
        "sentence": cost.sentence(e), "rows": _rows(e), "table": table_rows, "small": small,
        "ratio": f"{e['ratio']:.0f}" if e["ratio"] and e["ratio"] >= 2 else (f"{e['ratio']:.1f}" if e["ratio"] else None),
        "nulls_t": f"{e['nulls_quarter']:,.1f}".removesuffix(".0"), "looks_choices": e["choices"], "alphas": cost.ALPHAS,
        "power": power, "d": e["design"], "engine": e["engine"], "command": cost.COMMAND,
        "big30": {"first": _pct(s30["first"]["rate"]), "contract": _pct(s30["contract"][i["alpha"]]["rate"])},
    }


def register(app, templates) -> None:
    @app.get("/cost", response_class=HTMLResponse)
    def cost_page(request: Request):
        """What peeking costs a team: do-nothing ships per quarter, from committed simulation data only."""
        ctx = page(dict(request.query_params))
        return templates.TemplateResponse(request, "cost.html", {"c": ctx, "nav": "cost"},
                                          status_code=500 if ctx.get("fatal") else 200)
