"""Source-bound scope for compiling the shared primary customer, without fact heuristics."""

from rho_bench.common import digest

PRIMARY_ARMS = ["Natural-Base", "Known-Need", "Explicit-Request"]

CONDITION_SCOPE = """
customer_condition_scope 明确本次编译客户卡的条件身份，不能仅凭相同开场猜测条件。
这张共同客户卡仅用于 active_arms，即 Natural-Base、Known-Need、Explicit-Request。
根据原客户设定中明确对应这些条件的固定事实与意愿编译确定的客户；其他条件的替代事实或局部拒绝由其各自客户卡承载，不能保留为本卡未定的二选一事实。
这只是源设定的作用域解释，不允许从目标或评价推导新事实，不允许选择有利情境。若原文不能确定共同事实或存在真实矛盾，报告 unresolved。
三个开场的公开披露及请求差异仍以实际对话判断；私有固定事实不等于已经公开，请求讨论不等于购买、建单、提醒或联系授权。
保留所有适用的响应触发、优先级、次数、披露顺序、拒绝范围和退出条件。条件身份及对照说明仅为编译上下文，不可放入客户可见角色卡或发言。
"""


def bind_primary_scope(spec, scope, allowed_openings):
    seed = scope["seed"]
    if digest(seed) != scope["seed_hash"] or digest(spec) != scope["source_candidate_hash"]:
        raise ValueError("Customer condition scope source hash mismatch")
    if scope["active_arms"] != PRIMARY_ARMS:
        raise ValueError("Only the declared shared primary condition scope is supported")
    if spec["seed_id"] != "FIVE-" + seed["source_seed_id"]:
        raise ValueError("Customer condition scope Seed identity mismatch")
    conditions = seed["family_design"]["conditions"]
    selected = []
    for arm in PRIMARY_ARMS:
        matches = [c for c in conditions if c["arm"] == arm]
        if len(matches) != 1:
            raise ValueError("Customer condition scope requires unique declared conditions")
        selected.append(matches[0])
    openings = [c["opening"] for c in selected]
    if openings != allowed_openings or spec["opening_query"] != openings[0]:
        raise ValueError("Customer condition scope opening binding mismatch")
    return {
        "active_arms": list(PRIMARY_ARMS),
        "allowed_openings": openings,
        "source_candidate_hash": scope["source_candidate_hash"],
        "seed_hash": scope["seed_hash"],
    }
