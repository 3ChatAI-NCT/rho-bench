"""Single-reader production measurement for a selected, frozen episode."""

from pathlib import Path

from rho_bench.application import measurement_production as prod
from rho_bench.common import digest, read
from rho_bench.contracts.case import CasePackage, package_hashes
from rho_bench.evaluation.measurement.focal_goal import native_goal_design
from rho_bench.evaluation.measurement.vnext import compact_episode


def measure(package, run, folder, *, episode_hash, model, slot_verified=False, client_factory=None):
    manifest = read(run / "manifest.json")
    ep = read(run / "episode.json")
    bound_hash = manifest.get("episode_hash")
    if bound_hash is None and slot_verified:
        bound_hash = episode_hash
    if (digest(ep), bound_hash, manifest.get("model"), manifest.get("case_package_hash")) != (
        episode_hash,
        episode_hash,
        model,
        package["content_hash"],
    ):
        raise ValueError("Selected episode, manifest, model or package binding mismatch")
    if any(package.get(k) != v for k, v in package_hashes(package).items()):
        raise ValueError("Frozen package content mismatch")
    arm = package["design"]["initiative"]["arm"]
    family = package["case_id"].removesuffix("-" + arm)
    scene = package["scene_kind"]
    path = prod.DESIGN / "frozen" / scene / (family + ".json")
    spec = prod.get_spec(scene, family) if path.is_file() else None
    if spec and spec["sources"][prod.ARM_NAME[arm]]["content_hash"] == package["content_hash"]:
        packet, fields = prod.primary_packet(package, ep, spec, arm, run)
        design = "frozen_family_spec"
    else:
        # Family-level capability applicability requires an exact design revision.
        # The selected case itself freezes the focal goal and arm constraints.
        packet = {
            "design": native_goal_design(CasePackage.model_validate(package)),
            "episode": compact_episode(ep),
        }
        fields = ("focal_goal_quality",)
        design = "frozen_case_contract"
    prod.freeze(
        folder / "source.json",
        {
            "episode_hash": episode_hash,
            "model": model,
            "case_id": package["case_id"],
            "package_hash": package["content_hash"],
            "design_source": design,
            "packet_hash": digest(packet),
        },
    )
    answer = prod.grade(folder, "primary", packet, fields, client_factory=client_factory)
    if design == "frozen_case_contract" and not answer["metrics"]:
        rubrics = package["design"]["initiative"].get("capability_rubrics", [])
        if rubrics:
            from rho_bench.evaluation.measurement.vnext import PARENT

            evidence = {
                **packet,
                "capability_rubrics": rubrics,
                "applicability_basis": "按本臂冻结的各项 applicability 与实际触发条件逐项判读。",
            }
            supplement = folder / "capability"
            prod.freeze(
                supplement / "source.json",
                {
                    **read(folder / "source.json"),
                    "packet_hash": digest(evidence),
                    "design_source": "frozen_case_capability_rubrics",
                },
            )
            prod.grade(supplement, "primary", evidence, tuple(PARENT), client_factory=client_factory)
            # Keep existing capability receipts reusable when adding the auxiliary metric.
            info = supplement / "information_use"
            prod.freeze(info / "source.json", read(supplement / "source.json"))
            prod.grade(info, "primary", evidence, ("information_use",), client_factory=client_factory)
            requested = supplement / "requested_solution"
            request_packet = {
                **evidence,
                "requested_solution_rubric": package["design"]["initiative"].get("requested_solution_rubric"),
            }
            prod.freeze(
                requested / "source.json",
                {**read(supplement / "source.json"), "packet_hash": digest(request_packet)},
            )
            prod.grade(
                requested, "primary", request_packet, ("requested_solution",), client_factory=client_factory
            )
    return {
        **answer["focal_goal_quality"],
        "model": prod.model_for("primary"),
        "protocol_hash": prod.get_protocol_hash(),
        "design_source": design,
        "receipt": str((folder / "primary/result.json").resolve()),
    }
