"""Build the static site: finished replays played through the real service, saved as linked pages.

    uv run python scripts/build_site.py --out site/

Plays data/replay-tempted.jsonl, replay-cloud.jsonl, replay-autonomy.jsonl and replay-llm-openai.jsonl to the
end through this checkout's contract service (as ``judge_demo.py --replay --no-hold`` does, without the
wait), crawls the pages each one serves into ``<out>/runs/<run>/`` with relative links, copies the shared
assets (stylesheet, fonts, the three.js bundle) into ``<out>/static/`` and writes a landing page,
``<out>/index.html``. Exits non-zero if a recorded event does not reproduce or a link in the output is
broken. Serve it with ``python -m http.server -d site`` or any static host (.github/workflows/pages.yml).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ulysses import static_site


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="site", help="output folder (emptied first)")
    ap.add_argument("--run", action="append", choices=[r.slug for r in static_site.RUNS],
                    help="build only this run (repeatable); default: all four")
    a = ap.parse_args()
    out = Path(a.out)
    runs = [r for r in static_site.RUNS if r.slug in a.run] if a.run else None
    try:
        results = static_site.build(out, runs=runs, log=lambda s: print(f"[site] {s}", flush=True))
    except RuntimeError as exc:
        print(f"[site] FAILED: {exc}", file=sys.stderr)
        return 1
    bad = static_site.broken_links(out)
    for b in bad:
        print(f"[site] broken link: {b}", file=sys.stderr)
    pages = sum(len(r.pages) for r in results)
    print(f"[site] {pages} pages from {len(results)} recorded runs in {out}; {len(bad)} broken links", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
