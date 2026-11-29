"""Join the primary case owner to reviewed family generation and runtime."""

from pathlib import Path
import shutil
from threading import Lock

_budget = None
_budget_lock = Lock()


def family_client(output):
    """One shared model-call ceiling across concurrent primary families."""
    global _budget
    from rho_bench.application.initiative_factory import CallBudget
    from rho_bench.infrastructure.models.runtime_client import RuntimeClient

    with _budget_lock:
        if _budget is None:
            _budget = CallBudget(50, Path(output).parent / "family-concurrency.json")
    return _budget.client(RuntimeClient)


from concurrent.futures import ThreadPoolExecutor, as_completed
from rho_bench.common import read, write, digest
from rho_bench.production.family_policy import FamilyPolicy


def complete_family(job, output, base_result):
    output = Path(output)
    policy = FamilyPolicy.model_validate(job["family_generation"])
    if (output / "family-result.json").exists():
        return read(output / "family-result.json")
    if base_result["status"] != "runtime_validated":
        result = {
            **base_result,
            "base_status": base_result["status"],
            "family_status": "blocked_by_base",
            "full_pipeline_complete": False,
        }
        write(output / "family-result.json", result)
        return result
    if job.get("scene_kind") != "saas":
        raise ValueError(
            "Family compiler currently supports SaaS; do not silently use SaaS fixtures for other scenes"
        )
    from rho_bench.application.saas_family_expansion import generate
    from rho_bench.application.saas_variant_pilot import run_condition
    from rho_bench.contracts.case import CasePackage

    package = CasePackage.model_validate(read(output / "case-package.json"))
    client = family_client(output)
    family = generate(
        package.case_id,
        output / "case-package.json",
        output / "family",
        client=client,
        policy=policy,
        owner_plan=base_result.get("author", {}).get("family_plan"),
    )
    family = {**family, "primary_owner_directory": str(output.resolve())}
    rows = []
    if family["status"] == "ready":
        # Distinct members execute separately. The generator has already checked
        # the minimum count, source semantics, and executable reference branches.
        # Reuse the primary owner's validated base dialogue, never run it again
        # merely to acquire the new family label/capability assessment.
        previous = Path(base_result["runtime_attempts"][-1]["directory"])
        base = CasePackage.model_validate(
            read(Path(family["directory"]) / "variants/Natural-Base/case-package.json")
        )
        manifest = read(previous / "manifest.json")
        if (
            manifest["execution_hash"] != base.execution_hash
            or manifest["evaluation_hash"] != base.evaluation_hash
        ):
            raise ValueError("Primary validated Run does not match family base")
        target = Path(family["directory"]) / "runs/Natural-Base/runtime"
        if not target.exists():
            target.mkdir(parents=True)
            for name in [
                "episode.json",
                "judge.json",
                "simulation-audit.json",
                "simulation-disposition.json",
                "agent-visible.json",
                "customer-visible.json",
                "input-isolation.json",
                "service-entry.json",
            ]:
                if (previous / name).exists():
                    shutil.copyfile(previous / name, target / name)
            write(
                target / "manifest.json",
                {
                    **manifest,
                    "case_package_hash": base.content_hash,
                    "case_hash": digest(base.specification()),
                    "reuse": {
                        "source": str(previous),
                        "reason": "validated primary-owner observation; new capability assessment follows",
                    },
                },
            )
        elif not (target / "manifest.json").exists():
            raise ValueError(
                "Incomplete observation reuse; preserve directory and recover in a fresh attempt"
            )
        with ThreadPoolExecutor(max_workers=50) as pool:
            fs = {pool.submit(run_condition, family, a, client): a for a in family["arms"]}
            for f in as_completed(fs):
                try:
                    r = f.result()
                except Exception as e:
                    r = {"arm": fs[f], "status": "error", "error": str(e)}
                rows.append(r)
                write(output / "family/runs.json", rows)
    complete = (
        family["status"] == "ready"
        and len(rows) == len(family["arms"])
        and all(
            r["status"] == "completed" and (r.get("validity") or {}).get("status") == "valid" for r in rows
        )
    )
    result = {
        **base_result,
        "base_status": base_result["status"],
        "status": "family_validated" if complete else "family_needs_attention",
        "full_pipeline_complete": complete,
        "family_status": "validated" if complete else "needs_attention",
        "family": family,
        "family_runs": rows,
    }
    write(output / "family-result.json", result)
    write(output / "result.json", result)
    return result
