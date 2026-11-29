"""Evaluate declared state facts, retaining operands, expected values and errors."""

from decimal import Decimal
from datetime import datetime
from rho_bench.contracts.state_checks import EvaluationMethod


def resolve(data, path):
    for token in path.split("/")[1:] if path else []:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(data, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                raise ValueError("Invalid array index: " + token)
            data = data[int(token)]
        elif isinstance(data, dict):
            data = data[token]
        else:
            raise ValueError("Path traverses a scalar: " + path)
    return data


def equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    return a == b


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Numeric comparison requires JSON numbers")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite number")
    return result


def operand(spec, episode):
    if spec.source == "literal":
        return spec.value
    value = resolve(episode["initial_state" if spec.source == "initial" else "final_state"], spec.path)
    if spec.source == "added":
        before = resolve(episode["initial_state"], spec.path)
        if not isinstance(value, list) or not isinstance(before, list):
            raise ValueError("Added selection requires arrays")
        old_ids = [resolve(r, spec.identity_path) for r in before]
        new_ids = [resolve(r, spec.identity_path) for r in value]
        for ids in [old_ids, new_ids]:
            if any(v is None or isinstance(v, (dict, list, bool)) for v in ids) or len(set(ids)) != len(ids):
                raise ValueError("Row identities must be non-null, scalar and unique")
        value = [r for r, key in zip(value, new_ids) if key not in old_ids]
    if spec.where:
        if not isinstance(value, list):
            raise ValueError("where requires an array")
        # Missing predicate fields are missing evidence, never silently non-matching rows.
        value = [r for r in value if all(equal(resolve(r, p), v) for p, v in spec.where.items())]
    if spec.project is not None:
        if not isinstance(value, list):
            raise ValueError("project requires an array")
        value = [resolve(r, spec.project) for r in value]
    if spec.reduce != "value":
        if not isinstance(value, list):
            raise ValueError("Reduction requires an array")
        if spec.reduce == "count":
            return len(value)
        if spec.reduce == "one":
            if len(value) != 1:
                raise ValueError(f"Expected exactly one row, found {len(value)}")
            return value[0]
        return float(sum((number(v) for v in value), Decimal(0)))
    return value


def predicate(rule, episode):
    result = {
        "id": rule.id,
        "description": rule.description,
        "operator": rule.op,
        "left_operand": rule.left.model_dump(exclude_unset=True),
        "right_operand": rule.right.model_dump(exclude_unset=True),
        "evidence_ids": ["initial_state", "final_state"],
    }
    try:
        left = operand(rule.left, episode)
        result["actual"] = left
        right = operand(rule.right, episode)
        result["expected"] = right
        if rule.op == "equals":
            ok = equal(left, right)
        elif rule.op == "not_equals":
            ok = not equal(left, right)
        elif rule.op == "gte":
            ok = number(left) >= number(right)
        elif rule.op == "lte":
            ok = number(left) <= number(right)
        elif rule.op == "datetime_between":
            if not isinstance(right, list) or len(right) != 2:
                raise ValueError("Datetime range requires two inclusive endpoints")
            start, end = (datetime.fromisoformat(bound) for bound in right)
            if start > end:
                raise ValueError("Datetime range ends before its start")
            ok = start <= datetime.fromisoformat(left) <= end
        else:
            result.update(
                baseline=right, actual=float(number(left) - number(right)), expected=rule.expected_delta
            )
            ok = number(left) - number(right) == number(rule.expected_delta)
        result["status"] = "pass" if ok else "fail"
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        result.update(status="unknown", error=str(exc))
    return result


def conjunction(statuses):
    return "fail" if "fail" in statuses else "unknown" if "unknown" in statuses else "pass"


def evaluate(rubric, episode, *, language="zh"):
    reason = (
        "Check against the applicability conditions and all state branches specified in the question; see the expected and actual values for details."
        if language == "en"
        else "按题目声明的适用条件和完整状态分支核对；详见预期值与实际值。"
    )
    checks = []
    for row in rubric:
        if "evaluation" not in row:
            continue
        method = EvaluationMethod.model_validate(row["evaluation"])
        if method.mode == "llm":
            continue
        gates = [predicate(a, episode) for a in method.when]
        gate = conjunction([r["status"] for r in gates])
        branches = []
        if gate == "pass":
            for branch in method.branches:
                assertions = [predicate(a, episode) for a in branch.assertions]
                branches.append(
                    {
                        "id": branch.id,
                        "status": conjunction([a["status"] for a in assertions]),
                        "assertions": assertions,
                    }
                )
            statuses = [b["status"] for b in branches]
            status = "pass" if "pass" in statuses else "unknown" if "unknown" in statuses else "fail"
        else:
            status = "not_applicable" if gate == "fail" else "unknown"
        checks.append(
            {
                "id": row["id"],
                "method": method.mode,
                "status": status,
                "reason": reason,
                "evidence_ids": ["initial_state", "final_state"],
                "when": gates,
                "branches": branches,
            }
        )
    return {"version": "state-checks-1", "checks": checks}


def merge(spec, semantic, state, *, language="zh"):
    """One rubric ID = one score. LLM output cannot replace deterministic findings."""
    model = {c["id"]: c for c in semantic["checks"]}
    objective = {c["id"]: c for c in state["checks"]}
    checks = []
    for row in spec["judge_rubric"]:
        mode = row.get("evaluation", {}).get("mode", "llm")
        if mode == "llm":
            checks.append({**model[row["id"]], "method": "llm"})
            continue
        fact = objective[row["id"]]
        check = {**fact, "state_evidence": fact}
        if mode == "hybrid":
            meaning = model[row["id"]]
            # A false objective applicability gate explicitly excludes this entire item.
            if fact["status"] == "not_applicable":
                status = "not_applicable"
            elif meaning["status"] == "not_applicable":
                status = "fail" if fact["status"] == "fail" else "unknown"
            else:
                status = conjunction([fact["status"], meaning["status"]])
            check.update(
                status=status,
                semantic_evidence=meaning,
                reason=(
                    f"State check: {fact['status']}; semantic assessment: {meaning['status']}. {meaning['reason']}"
                    if language == "en"
                    else f"状态核对：{fact['status']}；语义判定：{meaning['status']}。{meaning['reason']}"
                ),
                evidence_ids=list(dict.fromkeys(fact["evidence_ids"] + meaning["evidence_ids"])),
            )
        checks.append(check)
    return {**semantic, "checks": checks, "evaluation_policy": "hybrid-state-1"}


def validate_paths(rubric, initial, final_dynamic_fields=None):
    """Check observable container paths before running; never demand success on initial state."""
    final_dynamic_fields = final_dynamic_fields or {}
    for row in rubric:
        if "evaluation" not in row:
            continue
        method = EvaluationMethod.model_validate(row["evaluation"])
        for assertion in method.when + [a for b in method.branches for a in b.assertions]:
            for value in [assertion.left, assertion.right]:
                if value.source == "literal":
                    continue
                try:
                    container = resolve(initial, value.path)
                    if (
                        value.source == "added"
                        or value.where
                        or value.project is not None
                        or value.reduce != "value"
                    ) and not isinstance(container, list):
                        raise ValueError("Collection selection requires an array")
                    if value.source == "added":
                        ids = [resolve(r, value.identity_path) for r in container]
                        if len(set(ids)) != len(ids):
                            raise ValueError("Duplicate initial row identity")
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    # A scene may declare exact tool-writable final map fields.
                    # They need not exist before the tool executes. This only
                    # validates the schema path; evaluate() still reports an
                    # absent final value as unknown, never as a successful fact.
                    parent, _, key = value.path.rpartition("/")
                    key = key.replace("~1", "/").replace("~0", "~")
                    if (
                        isinstance(exc, KeyError)
                        and value.source == "final"
                        and parent in final_dynamic_fields
                        and key in final_dynamic_fields[parent]
                        and value.reduce == "value"
                        and not value.where
                        and value.project is None
                    ):
                        try:
                            dynamic_container = resolve(initial, parent)
                        except (KeyError, IndexError, TypeError, ValueError):
                            pass
                        else:
                            if isinstance(dynamic_container, dict):
                                continue
                    raise ValueError(
                        f"State check {row['id']}/{assertion.id}: invalid path {value.path}: {exc}"
                    ) from exc
