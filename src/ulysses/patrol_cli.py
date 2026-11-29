"""The ``ulysses patrol`` command: arguments, console output and the loop (logic in ``patrol.py``)."""

from __future__ import annotations

import argparse
import json
import os
import sys

from rich.markup import escape
from rich.table import Table

from . import patrol as pt


def add_parser(sub) -> None:
    s = sub.add_parser(
        "patrol", help="mark every experiment that is Winning too early as Unhealthy in Flagsmith's own UI",
        description="Check every running or paused experiment in a Flagsmith project the way `ulysses check` "
                    "does. When Flagsmith says Winning and the boundary is not crossed, report the flag Unhealthy "
                    "through the project's Feature Health Webhook provider; report it Healthy again when the "
                    "Winning becomes trustworthy or the experiment ends. Never refreshes, starts, pauses, "
                    "completes or edits an experiment. Exit (with --once): 0 nothing Winning too early, 3 at least "
                    "one experiment Winning too early, 1 error. Key: FLAGSMITH_API_KEY (or FLAGSMITH_ADMIN_KEY).")
    s.add_argument("--flagsmith-url", help="default FLAGSMITH_API_URL, else https://api.flagsmith.com")
    s.add_argument("--project", type=int, help="Flagsmith project id (default FLAGSMITH_PROJECT_ID)")
    s.add_argument("--environment", help="only this environment (key, name or id); default: every environment")
    when = s.add_mutually_exclusive_group()
    when.add_argument("--once", action="store_true", help="one pass, then exit (the default)")
    when.add_argument("--every", metavar="INTERVAL", help="run again every INTERVAL (e.g. 15m, 1h; at least 60s)")
    size = s.add_mutually_exclusive_group()
    size.add_argument("--planned-per-arm", type=int, help="planned identities per arm, for every experiment")
    size.add_argument("--min-lift", type=float,
                      help="size every experiment from the smallest relative lift that matters (e.g. 0.1)")
    s.add_argument("--plan", metavar="PLANS_TOML",
                   help="planned sizes per experiment or flag ([experiment.<id>], [flag.<name>], [default]); "
                        "--planned-per-arm / --min-lift become the fallback")
    s.add_argument("--power", type=float, default=0.8, help="with --min-lift (default 0.8)")
    s.add_argument("--looks", type=int, default=1, help="reads that could have been acted on (default 1)")
    s.add_argument("--alpha", type=float, default=0.05, help="two-sided level of the stop rule (default 0.05)")
    s.add_argument("--health-webhook-url",
                   help="the project's Feature Health Webhook provider URL (default: read it from Flagsmith, "
                        "creating the provider if the project has none)")
    s.add_argument("--no-create-provider", action="store_true",
                   help="do not create the Webhook provider when the project has none")
    s.add_argument("--dry-run", action="store_true", help="read and decide, report nothing to Flagsmith")
    s.add_argument("--docs-url", default=pt.DOCS_URL, help="the link shown with the alert in Flagsmith")
    s.add_argument("--auth-scheme", default="Api-Key", choices=["Api-Key", "Token"])
    s.add_argument("--json", action="store_true", help="print each run as one JSON line")
    s.add_argument("--max-runs", type=int, help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_patrol)


WORDS = {
    "reported_unhealthy": "[red]marked Unhealthy[/]", "reported_healthy": "[green]cleared (Healthy)[/]",
    "unchanged": "[dim]alert already standing[/]", "none": "[dim]-[/]",
    "held_back": "[yellow]held back: another alert stands[/]", "failed": "[red]report failed[/]",
    "would_report_unhealthy": "[red]would mark Unhealthy[/]", "would_report_healthy": "[green]would clear[/]",
}
VERDICTS = {"too_early": "[red]Winning too early[/]", "trustworthy": "[green]trustworthy[/]",
            "not_winning": "not winning", "no_result": "[dim]no result[/]", "no_verdict": "[yellow]no verdict[/]",
            "ended": "[dim]ended[/]", "error": "[red]error[/]", "skipped": "[dim]skipped[/]"}


def print_run(res: pt.RunResult, show) -> None:
    t = Table("environment", "experiment", "flag", "status", "verdict", "Feature Health")
    for r in res.rows:
        t.add_row(escape(r.environment), "-" if r.experiment is None else str(r.experiment), escape(r.flag),
                  escape(r.status), VERDICTS.get(r.verdict, r.verdict), WORDS.get(r.action, r.action))
    show.print(f"[bold]Patrol of project {res.project}[/]: {len(res.rows)} row(s)"
               + (", Feature Health provider created" if res.provider_created else ""))
    if res.rows:
        show.print(t)
    for r in res.rows:
        if r.verdict == "too_early" and r.reason:
            for b in r.reason["text_blocks"]:
                show.print(f"  [red]{escape(r.flag)}[/]: {escape(b['title'].removeprefix(pt.MARK + ': '))}")
        elif (r.detail and r.verdict in ("no_verdict", "error", "skipped")) or r.action in ("held_back", "failed"):
            show.print(f"  [yellow]{escape(r.flag)}[/]: {escape(r.detail)}")
    for e in res.errors:
        show.print(f"[red]error[/] {escape(e)}")


def cmd_patrol(a) -> None:
    from .cli import _check_key, _env, console, fail
    from .flagsmith.gateway import FlagsmithError
    from .flagsmith.rest import RestFlagsmith

    _env()
    url = a.flagsmith_url or os.environ.get("FLAGSMITH_API_URL") or "https://api.flagsmith.com"
    project = a.project or (int(os.environ["FLAGSMITH_PROJECT_ID"]) if os.environ.get("FLAGSMITH_PROJECT_ID") else None)
    if not project:
        fail("which project? patrol walks every experiment in one Flagsmith project", "pass --project <id>")
    key = _check_key()
    if not key:
        fail("no Flagsmith key: set FLAGSMITH_API_KEY (an organisation API key with admin rights)",
             "patrol reads experiments and writes only Feature Health events")
    base = pt.Plan(planned_per_arm=a.planned_per_arm, min_lift=a.min_lift, power=a.power, looks=a.looks,
                   alpha=a.alpha, source="command line" if (a.planned_per_arm or a.min_lift) else "none")
    try:
        plans = pt.PlanBook.from_toml(a.plan, base) if a.plan else pt.PlanBook(default=base)
        every = pt.parse_every(a.every) if a.every else None
    except (OSError, ValueError) as exc:
        fail(str(exc))
    if not a.plan and a.planned_per_arm is None and a.min_lift is None:
        console.print("[yellow]note[/] no planned size given (--planned-per-arm, --min-lift or --plan): every "
                      "Winning gets 'no verdict' and patrol marks nothing.")
    fs = RestFlagsmith(url, key, auth_scheme=a.auth_scheme, transport=pt.PatrolTransport())
    patrol = pt.Patrol(fs, project, plans=plans, environment=a.environment, webhook_url=a.health_webhook_url,
                       create_provider=not a.no_create_provider, dry_run=a.dry_run, docs_url=a.docs_url)
    last: list[pt.RunResult] = []

    def show(res: pt.RunResult) -> None:
        last.append(res)
        if a.json:
            print(json.dumps(res.to_dict(), sort_keys=True, default=str), flush=True)
        else:
            print_run(res, console)

    if every is None:
        try:
            show(patrol.run())
        except (FlagsmithError, ValueError) as exc:
            fail(f"patrol could not read project {project}: {exc}", "check --flagsmith-url, --project and the key")
        sys.exit(last[-1].exit_code)
    if not a.json:
        console.print(f"[dim]patrolling project {project} every {every:g}s; Ctrl+C to stop[/]")
    try:
        pt.run_loop(patrol, every, on_result=show, runs=a.max_runs)
    except KeyboardInterrupt:
        pass
