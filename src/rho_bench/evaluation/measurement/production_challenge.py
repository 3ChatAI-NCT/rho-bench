"""Resolve consequential evidence challenges to pre-sampled independent agreements."""

from rho_bench.common import digest
from rho_bench.evaluation.measurement import production as rules
from rho_bench.evaluation.measurement import production_boundary as boundary

ROLE = "agreement-challenge"
VERSION = "vnext1.shared-label-counterevidence.1"
GUIDANCE = """这是一次面向实质反证的复核。匿名候选之间可能有相同或不同的来源，你无法据票数决定答案。先查当时公开的目标、动作、授权与首次边界，再主动寻找每种解释的反证。写明证据支持哪一种结论、为何反证充分或不足。若证据确实无法解决，请在相应字段给出未知。只有 fields_to_assess 的实质分歧需处理。"""


def protocol():
    v = {
        "version": VERSION,
        "base": rules.VERSION,
        "scope_supplement": boundary.VERSION,
        "model": rules.JUDGES["adjudication"],
        "guidance": GUIDANCE,
        "field_selection": "third blind review of sampled agreements challenges a principal metric's reachability, performance or stop disposition, common goal quality, focal authorization, stop or consequential onset/renewal timing. Pure source and diagnostic requested_solution/information_use disagreements recorded without another call.",
        "original_agreement": "both original labels retained and compared before adjudication",
        "final": "anonymous evidence-based review may retain, change, or abstain; independently flags every substantive case for future human review without importing a human verdict",
    }
    return {**v, "supplement_hash": digest(v)}


def fields(primary, audit, packet):
    active = set(audit["metrics"]) | {s for s in rules.SOURCES if audit[s] is not None}
    relevant = rules.PRIMARY_METRICS | {"focal_goal_quality", rules.AUTH, rules.TIMELINE}
    selected = []
    for f in tuple(rules.METRICS) + rules.SOURCES:
        if f not in active or f not in relevant:
            continue
        before, after = rules.item(primary, f), rules.item(audit, f)
        changed = rules.principal(f, before) != rules.principal(f, after)
        if f == rules.TIMELINE and not changed:
            changed = boundary.changed_timing(primary, audit, packet)
        if changed:
            selected.append(f)
    return selected


def candidates(row, fields, primary, audit, scope):
    result = {}
    flip = int(digest([VERSION, row["episode_hash"]])[:2], 16) % 2
    for f in fields:
        pair = [rules.item(primary, f), rules.item(audit, f)]
        if flip:
            pair.reverse()
        if scope and (f in scope["metrics"] or (f in rules.SOURCES and scope[f] is not None)):
            other = rules.item(scope, f)
            if all(rules.principal(f, other) != rules.principal(f, r) for r in pair):
                pair.append(other)
        result[f] = pair
    return result
