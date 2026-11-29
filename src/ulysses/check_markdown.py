"""The ``ulysses check`` report as GitHub-flavoured markdown and as GitHub Actions step outputs.

``--summary-md PATH`` appends :func:`to_markdown` to PATH (in a workflow, ``$GITHUB_STEP_SUMMARY``), and
``--github-output PATH`` appends :func:`github_outputs` to PATH (``$GITHUB_OUTPUT``). Both append, because
GitHub collects every step's lines in the same file. Every name in the report came from Flagsmith, so it is
escaped before it lands in a table cell or an output line.
"""

from __future__ import annotations

from .check import EXIT_GUARDRAIL, EXIT_NO_VERDICT, EXIT_OK, EXIT_TOO_EARLY, CheckReport, _pct

# The one-word verdict the action exposes as ``outputs.verdict``.
VERDICTS = {
    EXIT_TOO_EARLY: "too-early",
    EXIT_GUARDRAIL: "guardrail",
    EXIT_NO_VERDICT: "no-verdict",
}

_WORDS = {"winning_too_early": "too early", "trustworthy": "trustworthy", "not_winning": "not winning",
          "no_result": "no result", "no_verdict": "no verdict"}
_MARK = {"winning_too_early": "❌", "trustworthy": "✅", "not_winning": "➖", "no_result": "➖",
         "no_verdict": "⚠️"}


def verdict(report: CheckReport) -> str:
    """too-early, guardrail, no-verdict, trustworthy (exit 0 and a treatment crosses) or nothing-winning."""
    if report.exit_code in VERDICTS:
        return VERDICTS[report.exit_code]
    return "trustworthy" if report.exit_code == EXIT_OK and report.trustworthy else "nothing-winning"


def cell(x: object) -> str:
    """Text safe inside one markdown table cell: no pipes, no line breaks, no HTML."""
    s = " ".join(str(x).split())
    return (s.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
            .replace("`", "\\`"))


def to_markdown(report: CheckReport) -> str:
    r = report
    e = r.experiment
    head = {
        "too-early": "❌ Too early to trust",
        "guardrail": "❌ Guardrail breach",
        "no-verdict": "⚠️ No verdict",
        "trustworthy": "✅ Trustworthy",
        "nothing-winning": "➖ Nothing is Winning",
    }[verdict(r)]
    lines = [
        f"### Ulysses check: {head}",
        "",
        f"Experiment **{cell(e.get('id'))}** {cell(e.get('name', ''))} ({cell(e.get('status', ''))}), "
        f"flag `{cell(e.get('flag', ''))}`, primary metric `{cell(r.metric)}`.",
        "",
    ]
    if r.planned_per_arm is not None:
        lines += [f"Planned size: {r.planned_per_arm} identities per arm, {cell(r.planned_from)}.", ""]
    lines += [
        "| treatment | Flagsmith's chance to win | Winning? | identities (control / treatment) "
        "| of planned | a stop rule needs | verdict |",
        "|---|---:|:---:|---:|---:|---:|---|",
    ]
    for a in r.arms:
        chance = "n/a" if a.chance_to_win is None else f"{a.chance_to_win * 100:.2f}%"
        winning = "Winning" if a.flagsmith_winning else ("collecting data" if a.chance_to_win is None else "no")
        frac = "-" if a.fraction is None else f"{a.fraction * 100:.0f}%"
        need = ("-" if a.fraction is None else "no stop possible" if a.boundary_chance is None
                else _pct(a.boundary_chance))
        lines.append(f"| {cell(a.arm)} | {chance} | {winning} | {a.identities_control} / {a.identities_treatment} "
                     f"| {frac} | {need} | {_MARK[a.verdict]} {_WORDS[a.verdict]} |")
    lines.append("")
    for a in r.arms:
        lines.append(f"- **{cell(a.arm)}**: {cell(a.message)}")
    if r.guardrails:
        lines += ["", "**Guardrails**", ""]
        for g in r.guardrails:
            lines.append(f"- {g.state}: {cell(g.message)}")
    if r.notes:
        lines += ["", "**Notes**", ""]
        lines += [f"- {cell(n)}" for n in r.notes]
    trusted = ", ".join(cell(x) for x in r.trustworthy) or "none"
    lines += [
        "",
        f"**{cell(r.summary)}** Exit code {r.exit_code}. Trustworthy treatments: {trusted}.",
        "",
        f"<sub>{cell(r.convention)} {cell(r.binding)} {cell(r.read_only)}</sub>",
        "",
    ]
    return "\n".join(lines)


def _one_line(x: str) -> str:
    return " ".join(str(x).replace(",", " ").split())


def github_outputs(report: CheckReport) -> str:
    """``name=value`` lines for ``$GITHUB_OUTPUT``. Values are forced onto one line."""
    trusted = ",".join(_one_line(a) for a in report.trustworthy)
    early = ",".join(_one_line(a) for a in report.too_early)
    return (f"verdict={verdict(report)}\n"
            f"exit-code={report.exit_code}\n"
            f"trustworthy-treatments={trusted}\n"
            f"too-early-treatments={early}\n")


def append(path: str, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
