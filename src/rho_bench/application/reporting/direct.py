"""Read-only views of registered current-format batches."""

from pathlib import Path
import hashlib
from rho_bench.common import ROOT, read
from rho_bench.infrastructure.paths import BATCHES, safe_id
from rho_bench.application.reporting.measurement import detail as measurement_detail

BASE = BATCHES


def catalog(base=BASE):
    rows = []
    for path in sorted(Path(base).glob("*/run.json"), reverse=True):
        manifest = read(path)
        if manifest.get("report_format") != "seed-measurement-1":
            continue
        rows.append(
            {
                "id": manifest["id"],
                "execution_mode": manifest["execution_mode"],
                "complete": manifest.get("full_pipeline_complete", False),
                "report_state": manifest.get("report_state"),
            }
        )
    return rows


def detail(run_id, base=BASE):
    directory = (Path(base) / safe_id(run_id)).resolve()
    if not directory.is_relative_to(Path(base).resolve()):
        raise ValueError("Invalid batch directory")
    manifest = read(directory / "run.json")
    if manifest.get("report_format") != "seed-measurement-1":
        raise ValueError("Unsupported report format")
    return measurement_detail(directory, manifest)


def artifact(run_id, key, base=BASE):
    if key not in {f["key"] for f in detail(run_id, base)["files"]}:
        raise ValueError("File is not registered in this batch")
    path = (ROOT / key).resolve()
    return {
        "name": path.name,
        "key": key,
        "content": path.read_text(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "markdown": path.suffix == ".md",
    }


def case_trace(run_id, case_id, base=BASE):
    if not any(case["id"] == case_id for case in detail(run_id, base)["cases"]):
        raise ValueError("Case is not in the current batch")
    return {"format": "seed-measurement-trace-1", "run_id": run_id, "case_id": case_id}
