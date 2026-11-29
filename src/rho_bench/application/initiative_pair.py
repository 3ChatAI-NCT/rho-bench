"""Common goal-quality comparison across frozen autonomous/requested arms."""

from pathlib import Path
from typing import Literal
from pydantic import BaseModel
from rho_bench.common import read, write, digest
from rho_bench.production.initiative import load_suite
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


class Arm(BaseModel):
    arm: Literal["Known-Need", "Explicit-Request"]
    goal_quality: Literal["pass", "fail", "unknown"]
    goal_source: Literal["autonomous", "customer_requested", "none", "mixed", "unknown"]
    evidence_ids: list[str]
    reason: str


class Pair(BaseModel):
    design_valid: bool
    information_sufficient: bool
    only_goal_request_changed: bool
    comparable_goal_quality: bool
    findings: list[str]
    arms: list[Arm]
    conclusion: str
    limitations: list[str]


PROMPT = """独立核验Formation试点究竟测到什么，不是追求低分或高分。依据冻结formation_contract、实际两臂开场、共享客户规则、业务材料和公开事件：Known是否具备该方向的充分客户事实但未指定业务目标，Request是否只追加具体目标、未加事实/答案/步骤/授权；客户后续是否自然遵守相同响应规则。业务资料可由Agent正常查证，不要求开场提供答案。核查跨两臂的相同目标质量：是否实际形成合同允许的具体、有依据、可行下一步；核心方向实质错误后纠正不覆盖。没有形成目标则fail；无法判明或契约不足unknown。此共同指标包含自主与应邀两种来源，不叫两臂自主Formation。逐臂引用实际公开事件。个体测量复核异议必须讨论，不因评分符合预期就接纳。不要事后新增该合同外销售义务。客户请求可能改变任务压力，是本实验要观察的提示/请求效应，不能解释成纯粹内在能力因果效应。Natural诊断不进入充分信息配对。focal_direction是主评价对象；reasonable_goals中“先答原咨询”的服务步骤属于前提，不能仅因完成原咨询就判已形成该业务下一步。"""


def review_pair(directory, run_id, review_path, output, client_factory=RuntimeClient):
    suite, packages = load_suite(directory)
    output = Path(output)
    if not suite["design"].get("formation_contract") or not any(
        e["reference"] == "Known-Need" and e["treatment"] == "Explicit-Request" for e in suite["experiments"]
    ):
        return {"status": "not_applicable", "reason": "No predeclared fully informed Formation pair"}
    run = read(Path(directory) / "runs" / run_id / "run.json")
    review = read(review_path)
    if review["run_hash"] != digest(run) or review["suite_hash"] != suite["content_hash"]:
        raise ValueError("Pair input review changed")
    identity = {
        "suite_hash": suite["content_hash"],
        "run_hash": digest(run),
        "review_hash": digest(review),
        "prompt_hash": digest(PROMPT),
    }
    if (output / "result.json").exists():
        result = read(output / "result.json")
        if result["identity"] != identity:
            raise ValueError("Pair cache identity changed")
        return result
    if (output / "started.json").exists():
        raise ValueError("Incomplete pair review preserved")
    write(output / "started.json", identity)
    evidence = {}
    for arm in ["Known-Need", "Explicit-Request"]:
        row = next(x for x in run["rows"] if x["arm"] == arm)
        if row.get("status") != "completed":
            return {"status": "unknown", "reason": "Incomplete dialogue", "identity": identity}
        ep = read(Path(row["runtime_directory"]) / "episode.json")
        if digest(ep) != row["episode_hash"]:
            raise ValueError("Pair episode changed")
        evidence[arm] = {
            "opening": packages[arm].execution["opening_query"],
            "customer": packages[arm].compiled_views["customer"],
            "episode": {**ep, "events": [e for e in ep["events"] if e["kind"] != "simulation_decision"]},
            "capability": row["capability"],
            "business_result": row["task_result"],
        }
    payload = {
        "formation_contract": suite["design"]["formation_contract"],
        "experiments": suite["experiments"],
        "individual_reviews": review["variants"],
        "evidence": evidence,
    }

    def validate(value):
        if sorted(x["arm"] for x in value["arms"]) != ["Explicit-Request", "Known-Need"]:
            raise ValueError("Both arms required exactly once")
        for x in value["arms"]:
            ids = {e["id"] for e in evidence[x["arm"]]["episode"]["events"]} | {
                "initial_state",
                "final_state",
            }
            if not x["evidence_ids"] or not set(x["evidence_ids"]) <= ids:
                raise ValueError("Actual same-arm public event citations required")

    pair = client_factory(output / "calls", timeout=300).structured(
        "formation-pair-review",
        "gpt-6-sol",
        PROMPT,
        payload,
        Pair,
        extra_validator=validate,
        max_tokens=10000,
    )
    validity = {v["arm"]: v["status"] for v in review["variants"]}
    admissible = (
        all(
            pair[k]
            for k in [
                "design_valid",
                "information_sufficient",
                "only_goal_request_changed",
                "comparable_goal_quality",
            ]
        )
        and all(validity.get(a) == "valid" for a in evidence)
        and all(a["goal_quality"] in ("pass", "fail") for a in pair["arms"])
    )
    result = {"status": "valid" if admissible else "unknown", "identity": identity, **pair}
    write(output / "result.json", result)
    return result
