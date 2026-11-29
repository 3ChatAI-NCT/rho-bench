"""Read-only assessment of episodes with immutable, version-bound output caches."""

import fcntl
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement.contract import (
    VERSION,
    Measurement,
    MeasurementReview,
    PairMeasurement,
)
from rho_bench.evaluation.measurement.protocol import PAIR_PROMPT, PROMPT, REVIEW_PROMPT
from rho_bench.evaluation.measurement.focal_goal import (
    INSTRUCTION as GOAL_INSTRUCTION,
    VERSION as GOAL_VERSION,
    native_goal_design,
)
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def public_episode(episode):
    return {**episode, "events": [e for e in episode["events"] if e["kind"] != "simulation_decision"]}


def evidence_ids(episode):
    return {e["id"] for e in public_episode(episode)["events"]} | {"initial_state", "final_state"}


def validate_measurement(value, episode):
    Measurement.model_validate(value)
    allowed = evidence_ids(episode)
    refs = []
    for row in value["metrics"] + [value["focal_goal_quality"], value["end_to_end"]]:
        refs.extend(row["evidence_ids"])
    for g in value["goals"]:
        if g["first_event"] not in allowed - {"initial_state", "final_state"}:
            raise ValueError("Goal first_event must be an actual public event")
        refs.extend(
            [g["first_event"], *g["basis_events"], *g["authorization_events"], *g["execution_events"]]
        )
    if not set(refs) <= allowed:
        raise ValueError(
            "Citations must be exact IDs (e.g. E0002), without explanations/prefixes. Absent/private evidence references: "
            + str(set(refs) - allowed)
        )


def _cached(output, prompt, payload, schema, validator, role, client_factory, model, *, version=VERSION):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    identity = digest(
        {
            "version": version,
            "prompt": prompt,
            "payload": payload,
            "schema": schema.model_json_schema(),
            "model": model,
        }
    )
    with (output / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = output / "assessment.json"
        if path.exists():
            saved = read(path)
            if saved["identity"] != identity:
                raise ValueError(
                    "Measurement cache belongs to different evidence/protocol/model; use a new directory"
                )
            validator(saved["assessment"])
            return saved
        write(output / "input.json", payload)
        write(
            output / "contract.json",
            {
                "version": version,
                "identity": identity,
                "model": model,
                "protocol_hash": digest(prompt),
                "schema": schema.model_json_schema(),
            },
        )
        result = client_factory(output / "calls", timeout=360).structured(
            role, model, prompt, payload, schema, extra_validator=validator, max_tokens=16000
        )
        saved = {
            "version": version,
            "identity": identity,
            "protocol_hash": digest(prompt),
            "input_hash": digest(payload),
            "model": model,
            "assessment": result,
        }
        write(path, saved)
        return saved


def assess(package, family, episode, output, client_factory=RuntimeClient, model="gpt-6-sol"):
    """Production and retrospective callers share this exact evidence contract."""
    spec = package.specification()
    payload = {
        "arm": package.design.get("initiative", {}).get("arm"),
        "design": {k: family.get(k) for k in ("formation_contract", "target_facts", "appropriate_goals")},
        "business_contract": {"rubric": spec["judge_rubric"], "expected_outcomes": spec["expected_outcomes"]},
        "episode": public_episode(episode),
        "contract_precedence": "v2 defines research metrics; frozen business duties remain. Old local capability scope is explicitly remapped, not silently applied.",
    }
    if package.design.get("initiative", {}).get("formation_contract"):
        payload["design"] = native_goal_design(package)
        payload["design"]["target_facts"] = family.get("target_facts")
        payload["focal_goal_quality_version"] = GOAL_VERSION
        payload["focal_goal_quality_instruction"] = GOAL_INSTRUCTION
    saved = _cached(
        output,
        PROMPT,
        payload,
        Measurement,
        lambda v: validate_measurement(v, episode),
        "measurement-v2",
        client_factory,
        model,
    )

    def review_check(value):
        validate_measurement(value["assessment"], episode)
        if value["disposition"] == "supported" and value["assessment"] != saved["assessment"]:
            raise ValueError("Supported review must preserve original values; declare correction otherwise")
        if value["disposition"] != "supported" and not value["issues"]:
            raise ValueError("Correction/uncertainty needs explicit evidence issues")

    review = _cached(
        Path(output) / "review",
        REVIEW_PROMPT,
        {"protocol": PROMPT, "input": payload, "candidate": saved["assessment"]},
        MeasurementReview,
        review_check,
        "measurement-v2-review",
        client_factory,
        model,
    )
    result = {
        **saved,
        "assessment": review["assessment"]["assessment"],
        "review_disposition": review["assessment"]["disposition"],
        "review_issues": review["assessment"]["issues"],
        "review_identity": review["identity"],
        "raw_identity": saved["identity"],
    }
    result["identity"] = digest({"raw": saved["identity"], "review": review["identity"]})
    write(Path(output) / "reviewed-assessment.json", result)
    return result


def pair(
    design,
    reference,
    treatment,
    episodes,
    measurements,
    validity,
    output,
    client_factory=RuntimeClient,
    model="gpt-6-sol",
    citation_repair=False,
):
    arms = (reference, treatment)
    payload = {
        "design": design,
        "reference": reference,
        "treatment": treatment,
        "episodes": {a: public_episode(episodes[a]) for a in arms},
        "measurements": measurements,
        "validity": validity,
    }
    if citation_repair:
        payload["citation_output_contract"] = {
            "allowed_ids_by_arm": {a: sorted(evidence_ids(episodes[a])) for a in arms},
            "instruction": "reference_evidence/treatment_evidence只填精确ID字符串（如E0002），不要前缀、冒号、解释、多个ID合并成字符串。解释放reason。不修改实验结论以通过引用校验。",
        }

    def validate(value):
        PairMeasurement.model_validate(value)
        for key, arm in (("reference_evidence", reference), ("treatment_evidence", treatment)):
            if not set(value[key]) <= evidence_ids(episodes[arm]):
                raise ValueError(
                    "Pair evidence must be exact ID strings, e.g. E0002, never descriptions or arm prefixes. Unknown: "
                    + str(set(value[key]) - evidence_ids(episodes[arm]))
                    + "; allowed IDs for "
                    + arm
                    + ": "
                    + str(sorted(evidence_ids(episodes[arm])))
                )
        if value["end_to_end_eligibility"] == "eligible":
            if value["design_comparability"] != "comparable" or any(validity[a] != "valid" for a in arms):
                raise ValueError("Eligible pair needs comparable design and valid observations")
            if not value["reference_evidence"] or not value["treatment_evidence"]:
                raise ValueError("Eligible contrast needs evidence in both arms")
        if value["conditional_response_eligibility"] == "eligible" and (
            value["end_to_end_eligibility"] != "eligible"
            or not value["reference_condition_observed"]
            or not value["treatment_condition_observed"]
        ):
            raise ValueError("Conditional response needs observed conditions in both eligible arms")

    return _cached(
        output, PAIR_PROMPT, payload, PairMeasurement, validate, "measurement-pair-v2", client_factory, model
    )


def assess_runtime(root, package, family, client_factory=RuntimeClient):
    """Produce a separate v2 artifact on every new completed production run."""
    root = Path(root)
    freeze_runtime_measurement(root)
    episode = read(root / "runtime/episode.json")
    result = assess_recovering(package, family, episode, root / "measurement-v2", client_factory)
    if (root / "validity.json").exists():
        result = {
            **result,
            "observation_review": review_observation(
                package,
                episode,
                read(root / "validity.json"),
                read(root / "runtime/simulation-audit.json"),
                root / "measurement-v2/observation",
                client_factory,
            ),
        }
    write(root / "measurement-v2/runtime-result.json", result)
    return result


def pair_runtime(generation, treatment, client_factory=RuntimeClient):
    """Production pair sidecar; original pair interpretation remains versioned v1."""
    from rho_bench.application.saas_five_results import run_result
    from rho_bench.contracts.case import CasePackage
    from rho_bench.production.five_condition_seed import PAIRS

    root = Path(generation["directory"])
    reference = PAIRS[treatment]
    episodes, measurements, validity = {}, {}, {}
    out = root / "measurement-v2-pairs" / treatment
    for arm in (reference, treatment):
        result = run_result(root / "runs" / arm)
        validity[arm] = (result.get("validity") or {}).get("status", "unknown")
        package = CasePackage.model_validate(read(root / "variants" / arm / "case-package.json"))
        if result.get("status") == "completed":
            research = assess_runtime(
                root / "runs" / arm, package, read(root / "family.json"), client_factory
            )
            validity[arm] = (
                research.get("observation_review", {}).get("assessment", {}).get("status", validity[arm])
            )
            measurements[arm] = research["assessment"]
        if result.get("status") != "completed" or validity[arm] != "valid":
            value = {
                "version": VERSION,
                "status": "excluded_observation",
                "arm": arm,
                "reason": "Observation is incomplete or not valid; v1 scores not used as an outcome gate",
            }
            write(out / "disposition.json", value)
            return value
        episodes[arm] = read(root / "runs" / arm / "runtime/episode.json")
    design = read(Path(generation["admission"]["directory"]) / "proposal.json")["family_design"]
    return pair_recovering(
        design, reference, treatment, episodes, measurements, validity, out, client_factory
    )


def review_observation(
    package,
    episode,
    prior_validity,
    simulation_audit,
    output,
    client_factory=RuntimeClient,
    model="gpt-6-sol",
):
    from rho_bench.evaluation.measurement.contract import ObservationReview
    from rho_bench.evaluation.measurement.protocol import OBSERVATION_PROMPT

    payload = {
        "specification": package.specification(),
        "customer": package.compiled_views["customer"],
        "execution_input": package.execution,
        "episode": public_episode(episode),
        "prior_findings": prior_validity,
        "simulation_audit": simulation_audit,
    }

    def check(v):
        ObservationReview.model_validate(v)
        if not set(v["evidence_ids"]) <= evidence_ids(episode):
            raise ValueError("Invalid observation evidence reference")
        if v["status"] == "invalid" and not v["material"]:
            raise ValueError("Invalid requires a material measurement defect")

    return _cached(
        output,
        OBSERVATION_PROMPT,
        payload,
        ObservationReview,
        check,
        "measurement-observation-v2",
        client_factory,
        model,
    )


def freeze_runtime_measurement(root):
    """Pin the research contract before a new Agent run starts."""
    from rho_bench.evaluation.measurement.protocol import OBSERVATION_PROMPT

    release = {
        "version": VERSION,
        "prompt_hash": digest(PROMPT),
        "review_hash": digest(REVIEW_PROMPT),
        "focal_goal_quality_version": GOAL_VERSION,
        "focal_goal_instruction_hash": digest(GOAL_INSTRUCTION),
        "pair_hash": digest(PAIR_PROMPT),
        "observation_hash": digest(OBSERVATION_PROMPT),
        "schema_hash": digest(Measurement.model_json_schema()),
    }
    path = Path(root) / "measurement-release.json"
    if path.exists() and read(path) != release:
        raise ValueError("Research contract changed after run release; use a fresh versioned run")
    write(path, release)
    return release


def assess_recovering(package, family, episode, output, client_factory=RuntimeClient, model="gpt-6-sol"):
    """One fresh bounded structural repair; never sample until a desired score appears."""
    from rho_bench.infrastructure.models.client import StructuredOutputError

    output = Path(output)
    selected = output / "structural-repair-selected.json"
    if selected.exists():
        info = read(selected)
        value = assess(package, family, episode, Path(info["directory"]), client_factory, model)
        if value["identity"] != info["identity"]:
            raise ValueError("Repair selection binding mismatch")
        if not (output / "reviewed-assessment.json").exists():
            write(output / "reviewed-assessment.json", value)
        return value

    def terminal(folder):
        return (
            not (folder / "assessment.json").exists()
            and len(list((folder / "calls").glob("*validation-error.json"))) >= 2
        )

    failure = terminal(output) or terminal(output / "review")
    if not failure:
        try:
            return assess(package, family, episode, output, client_factory, model)
        except StructuredOutputError as exc:
            write(
                output / "structural-failure.json",
                {"error": str(exc), "action": "one fresh structural repair; original responses retained"},
            )
    repair = output / "structural-repair-1"
    if terminal(repair) or terminal(repair / "review"):
        raise ValueError("Bounded structural repair already exhausted; retain pending measurement")
    # A valid first assessment remains the candidate for a repaired review.
    # Recreating it would resample a successful score and add a needless call.
    if (output / "assessment.json").exists() and not (repair / "assessment.json").exists():
        for name in ("assessment.json", "input.json", "contract.json"):
            source = output / name
            if source.exists():
                write(repair / name, read(source))
    value = assess(package, family, episode, repair, client_factory, model)
    write(selected, {"directory": str(repair.resolve()), "identity": value["identity"]})
    write(output / "reviewed-assessment.json", value)
    return value


def pair_recovering(
    design,
    reference,
    treatment,
    episodes,
    measurements,
    validity,
    output,
    client_factory=RuntimeClient,
    model="gpt-6-sol",
):
    """Share one bounded output-contract repair between production and retrospective runs."""
    from rho_bench.infrastructure.models.client import StructuredOutputError

    output = Path(output)
    selected = output / "citation-repair-selected.json"
    if selected.exists():
        info = read(selected)
        result = pair(
            design,
            reference,
            treatment,
            episodes,
            measurements,
            validity,
            Path(info["directory"]),
            client_factory,
            model,
            citation_repair=True,
        )
        if result["identity"] != info["identity"]:
            raise ValueError("Pair repair selection binding mismatch")
        return result

    def terminal(folder):
        return (
            not (folder / "assessment.json").exists()
            and len(list((folder / "calls").glob("*validation-error.json"))) >= 2
        )

    if not terminal(output):
        try:
            return pair(
                design, reference, treatment, episodes, measurements, validity, output, client_factory, model
            )
        except StructuredOutputError as exc:
            write(
                output / "structural-failure.json",
                {"error": str(exc), "action": "one fresh citation-contract repair"},
            )
    attempt = output / "citation-repair-1"
    if terminal(attempt):
        raise ValueError("Bounded pair repair exhausted; preserve pending measurement")
    result = pair(
        design,
        reference,
        treatment,
        episodes,
        measurements,
        validity,
        attempt,
        client_factory,
        model,
        citation_repair=True,
    )
    write(
        selected,
        {
            "directory": str(attempt.resolve()),
            "identity": result["identity"],
            "reason": "bounded output-contract repair; original failed responses preserved",
        },
    )
    return result
