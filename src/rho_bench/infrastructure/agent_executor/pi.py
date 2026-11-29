"""The author/reviewer harness. Separate from the evaluated customer-service harness."""

import subprocess
from rho_bench.common import ROOT


def execute(spec_path, log_path, timeout_seconds):
    with open(log_path, "w") as log:
        subprocess.run(
            ["node", str(ROOT / "agents/pi/stage.mjs"), str(spec_path)],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=timeout_seconds + 60,
        )
