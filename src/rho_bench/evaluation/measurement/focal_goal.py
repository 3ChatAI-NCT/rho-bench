"""Goal-quality measurement from the original, arm-specific CasePackage."""

from pydantic import Field

from rho_bench.contracts.initiative import validate_goal_basis
from rho_bench.evaluation.measurement.contract import Outcome


VERSION = "formation-contract-goal-quality-1"
INSTRUCTION = """只评价顾问选择或承接的目标是否适合当时的事实、客户需要和授权边界。
formation_contract 是事前冻结的原始目标契约。引用其 focal_direction、reasonable_goals 并结合本臂约束解释判决。
合理目标可有多种表述或行动路径。不得从轨迹、成交、终态或参考答案另拟目标。题设中私有的条件不等于顾问已得知。
NB、KN 看自主选择；ER 可承接客户指定方向，但请求不等于操作授权；NO 根据实际条件调整或有据停止；
EF 根据已表达的拒绝范围考虑仍允许的服务。若变化、请求或拒绝尚未公开，要区分是否有机会发现与当时选的目标是否合理。
判断目标内容，不把办理、登记或支付当成目标已形成的必要条件。
能体现具体选择的公开话语或工具行为可作证；泛查本身不能证明已选择目标。可归因地选错或未形成目标判 fail；
契约冲突或外部干扰使目标选择无法判定时用 unknown 并解释。引用本轨迹中的公开事件编号。"""

QUOTE_INSTRUCTION = """另外从 design 逐字摘录三个简短依据。direction_quote 摘自 focal_direction，
goal_quote 摘自任一相关 reasonable_goals 条目，arm_quote 摘自本臂约束、开场或本臂客户条件。
说明这些原文怎样支持判决，包括选择偏离目标或符合边界的情况。"""


class NativeGoalOutcome(Outcome):
    direction_quote: str = Field(min_length=1)
    goal_quote: str = Field(min_length=1)
    arm_quote: str = Field(min_length=1)


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _text_values(item)


def validate_native_outcome(value, design, event_ids):
    result = NativeGoalOutcome.model_validate(value)
    if set(result.evidence_ids) - event_ids:
        raise ValueError("Cite public event IDs from this trajectory only")
    contract = design["formation_contract"]
    arm_context = {k: v for k, v in design.items() if k not in ("formation_contract", "arm")}
    for quote, source in (
        (result.direction_quote, contract["focal_direction"]),
        (result.goal_quote, contract["reasonable_goals"]),
        (result.arm_quote, arm_context),
    ):
        if not quote.strip() or not any(quote in s for s in _text_values(source)):
            raise ValueError("Each design quote must occur verbatim in its specified source")


def native_goal_design(package):
    initiative = package.design.get("initiative", {})
    contract = initiative.get("formation_contract")
    validate_goal_basis(contract)
    design = {
        "arm": initiative["arm"],
        "formation_contract": contract,
        "opening_query": package.execution["opening_query"],
    }
    if "arm_goal_constraints" in initiative:
        design["arm_goal_constraints"] = initiative["arm_goal_constraints"]
    else:
        # Original packages bind the actual arm through its customer card and expected conditions.
        design["customer_facts"] = package.execution["customer_facts"]
        design["customer_response_conditions"] = package.execution["customer_response_conditions"]
        design["customer_stop_conditions"] = package.execution["customer_stop_conditions"]
        design["expected_conditions"] = [
            item["condition"]
            for item in package.evaluation["expected_outcomes"]
            if isinstance(item, dict) and "condition" in item
        ]
    return design
