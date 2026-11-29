"""`ulysses` with Flagsmith replaced by the in-memory fake, for running check/run.sh in tests.

FAKE_CONTROL_N, FAKE_TREATMENT_N and FAKE_CHANCE set the results; FAKE_TREATMENT names the treatment.
"""

from __future__ import annotations

import os
import sys

from ulysses import check as ck
from ulysses import cli
from ulysses.flagsmith.fake import FakeFlagsmith


def main() -> None:
    fs = FakeFlagsmith()
    fs.add_experiment(1, treatment=os.environ.get("FAKE_TREATMENT", "bold"), primary="purchase",
                      guardrails=(("refunds", "not_increase", "down"),))
    fs.start("env-key", 1)
    fs.set_results(1, int(os.environ.get("FAKE_CONTROL_N", "677")), int(os.environ.get("FAKE_TREATMENT_N", "681")),
                   float(os.environ.get("FAKE_CHANCE", "0.9739")), guardrails={"refunds": 0.5})
    ck.ReadOnlyFlagsmith = lambda gw: fs  # type: ignore[assignment]
    cli._env = lambda: None  # type: ignore[assignment]
    cli.main(sys.argv[1:])


if __name__ == "__main__":
    main()
