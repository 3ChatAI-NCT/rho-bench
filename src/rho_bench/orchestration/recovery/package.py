"""Route a diagnosed single-variant defect through the existing family author and reviewer."""

import fcntl
from pathlib import Path

from rho_bench.application.family_acceptance import review_generated
from rho_bench.application.family_semantic_repair import execute_revision
from rho_bench.common import digest, read, write
from rho_bench.production.five_condition_seed import ALL_ARMS


def repair_variant(family, arm, template, ticket, output):
    family, template, ticket, output = (Path(p).resolve() for p in (family, template, ticket, output))
    if arm not in ALL_ARMS or output.is_relative_to(family) or family.is_relative_to(output):
        raise ValueError("Use a known variant and a separate revision output")
    request = read(ticket)
    if request.get("status") != "needs_attention" or request.get("action") not in {
        "repair_package_and_replay_reference",
        "review_customer_contract_or_evidence",
        "review_scoring_evidence",
    }:
        raise ValueError("Expected a diagnosed package, customer-contract or scoring repair request")
    original = read(family / arm / "case-package.json")
    binding = request.get("package_hash")
    if binding is None:
        matches = request.get("identity", {}).get("package_hash") == digest(original)
    else:
        matches = (request.get("case_id"), binding) == (original["case_id"], original["content_hash"])
    if not matches:
        raise ValueError("Repair request does not match the source variant")
    evidence = Path(request["evidence"])
    identity = {
        "family": str(family),
        "arm": arm,
        "template": digest(read(template)),
        "ticket": digest(request),
        "evidence": digest(read(evidence)),
        "generation": digest(read(family / "generation-complete.json")),
    }
    output.mkdir(parents=True, exist_ok=True)
    with (output / "repair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reservation = output / "identity.json"
        if reservation.exists():
            if read(reservation) != identity:
                raise ValueError("Revision output belongs to another repair")
        elif any(p.name != "repair.lock" for p in output.iterdir()):
            raise ValueError("Use a new repair output")
        else:
            write(reservation, identity)
        receipt = output / "repair-result.json"
        if receipt.exists():
            return read(receipt)
        revision = output / "revision"
        if not revision.exists():
            findings = output / "findings.json"
            write(findings, {"request": request, "evidence": read(evidence)})
            execute_revision(
                family,
                revision,
                template,
                protected_arms=[a for a in ALL_ARMS if a != arm],
                qa_findings={arm: findings},
            )
        if (revision / "generation-complete.json").exists():
            accepted = review_generated(revision)
            result = {
                "status": "approved" if accepted else "review_required",
                "package": str(revision / arm / "case-package.json") if accepted else None,
                "evidence": str(revision / "result.json"),
            }
        else:
            reason = revision / "repair-result.json"
            result = {
                "status": "abstained" if reason.exists() else "interrupted",
                "package": None,
                "evidence": str(reason if reason.exists() else revision),
            }
        write(receipt, result)
        return result
