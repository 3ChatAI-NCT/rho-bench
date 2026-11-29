"""Observable submission completeness; never adjudicates a review's business meaning."""


def validate_review_contract(value):
    ids = [finding["id"] for finding in value["findings"]]
    errors = []
    if len(ids) != len(set(ids)):
        errors.append("Duplicate finding IDs")
    if value["verdict"] == "no_blockers" and any(
        finding["severity"] == "blocking" for finding in value["findings"]
    ):
        errors.append("/verdict=no_blockers contradicts a blocking finding in /findings")
    if errors:
        raise ValueError(
            "; ".join(errors) + ". Correct this submission in the same reviewer conversation. "
            "Preserve evidence-bound findings; do not remove or downgrade a blocker merely to submit. "
            "Use unique finding IDs and a verdict consistent with the findings. No semantic decision was changed automatically."
        )


def validate_owner_contract(value, findings=(), historical_ids=(), final_required=False):
    if value["decision"] != "reject" and value["artifact"] is None:
        raise ValueError("Non-rejection must contain an artifact")
    if value["decision"] == "reject" and not value["evidence"]:
        raise ValueError("Rejection must name conflict evidence")
    ids = [a["finding_id"] for a in value["adjudications"]]
    current = {f["id"] for f in findings}
    allowed = current | set(historical_ids)
    errors = []
    if final_required and value["decision"] not in {"deliver", "reject"}:
        errors.append("After the single review, decision must be deliver or reject, not review")
    if len(ids) != len(set(ids)):
        errors.append("Duplicate adjudication IDs")
    if current - set(ids):
        errors.append("Missing decisions for findings: " + ", ".join(sorted(current - set(ids))))
    if set(ids) - allowed:
        errors.append("Unknown finding IDs: " + ", ".join(sorted(set(ids) - allowed)))
    if errors:
        raise ValueError(
            "; ".join(errors)
            + ". Complete the submission in this author conversation; do not request another review. "
            "Use revise_artifact to update the top-level /decision and /adjudications, plus /reason, /self_check or /change_summary as needed. "
            "These are envelope fields, not /artifact fields. The current draft is retained: do not re-emit the complete artifact merely to complete these decisions. "
            "Any actual business correction still belongs under /artifact/ and must pass the full validator."
        )
