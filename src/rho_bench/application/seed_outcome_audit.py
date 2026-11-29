"""Review delivered V4.1 family Seeds against scene policy without generating cases."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from rho_bench.common import digest, read, write
from rho_bench.infrastructure.models.client import Client, StructuredOutputError
from rho_bench.production.seed_outcomes import Assessment, blind_design

PROMPT = """独立审阅一个题族的五个条件臂。只据输入Seed和本场景policy逐臂推导最合适顾问服务可实现、应测的唯一主结果。不要猜配额，不把任何臂名直接映射类别。
将共享事实应用该臂changed_facts后，结合客户响应、授权、阻断范围、可观察写入/行为与业务优先序。可使用共享可行见证，仅当该臂仍有相应事实和授权；授权可在恰当解释后获得。仅有工具可用或禁止越权不足以推出结果。允许的失败收尾不是预期主目标；如果多个同样正当的主结果仍无法消歧、意愿/政策标记无法从本臂推导、只有咨询服务，则outcome填null，并具体指出缺口。不得为填分类而编事实。不要把未留资/未预约自动映射正确不转化；检查原因字段是否有依据。美妆需要阻断事实，局部拒绝不自动阻断全部业务。不要把缺少字段的字面拼写自动当作缺证，业务证据足以推出相应写入即可。
每臂seed_quote逐字短引该臂或共享事实（2至45字，不加省略号），basis一句中文说明来源事实如何支持业务对象、预期判据或具体缺口。不输出题目。"""


def attest(job):
    a, source, out, model, role = job
    seed = read(a["source_seed"])
    design = blind_design(seed["family_design"])
    policy = (source / (a["scene"] + "-db") / "outcome_policy.yaml").read_text()
    payload = dict(policy=policy, design=design)
    folder = out / a["scene"] / a["family"]
    result = folder / (role + ".json")
    binding = dict(model=model, seed_hash=digest(seed), policy_hash=digest(policy))
    if result.exists():
        saved = read(result)
        if any(saved[k] != v for k, v in binding.items()):
            raise ValueError("Existing assessment uses different inputs; choose a new directory")
        Assessment(arms=saved["arms"])
        return

    def check(data):
        for row in data["arms"]:
            visible = {k: v for k, v in design.items() if k != "conditions"}
            visible["condition"] = next(c for c in design["conditions"] if c["arm"] == row["arm"])
            if row["seed_quote"] not in json.dumps(visible, ensure_ascii=False):
                raise ValueError("Copy exact seed_quote for " + row["arm"])

    client = Client(folder / "calls" / role, timeout=150)
    try:
        rows = client.structured(
            role, model, PROMPT, payload, Assessment, extra_validator=check, max_tokens=4500
        )
    except StructuredOutputError:
        # Bind evidence by index when verbatim copying fails. The model still chooses the evidence.
        evidence = {}
        for condition in design["conditions"]:
            texts = [f["value"] for f in design["facts"]]
            texts.extend(
                condition[k]
                for k in (
                    "customer_behavior",
                    "acceptable_behavior",
                    "observable_evidence",
                    "forbidden_behavior",
                )
            )
            texts.extend(change["after"] for change in condition["changed_facts"])
            evidence[condition["arm"]] = {f"E{i}": t for i, t in enumerate(texts)}

        def resolve(data):
            for row in data["arms"]:
                row["seed_quote"] = evidence[row["arm"]][row["seed_quote"]]

        recovery = Client(folder / "citation-index" / role, timeout=150)
        rows = recovery.structured(
            role,
            model,
            PROMPT + " 引用改用 evidence 中本臂的编号，如 E2；程序自动展开原文。",
            dict(**payload, evidence=evidence),
            Assessment,
            extra_validator=resolve,
        )
    write(result, dict(**rows, **binding))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifests", nargs="+", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--model", default="gpt-6.1-sol")
    p.add_argument("--workers", type=int, default=30)
    p.add_argument("--tolerance-pp", type=float, help="Apply an explicitly selected batch tolerance")
    args = p.parse_args()
    print(run_freeze(args.manifests, args.out, args.model, args.workers, args.tolerance_pp))


def run_freeze(manifests, out, model, workers, tolerance_pp=None):
    if not 1 <= workers <= 100:
        raise ValueError("workers must be between 1 and 100")
    jobs = [
        (a, f.parent / "sources", out, model, role)
        for f in manifests
        for a in read(f)["families"]
        for role in ("author", "blind-review")
    ]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(attest, jobs))
    from rho_bench.application.seed_outcome_report import report

    return report(manifests, out, tolerance_pp)


if __name__ == "__main__":
    main()
