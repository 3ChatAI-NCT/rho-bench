"""Attach hash-bound quality dispositions without changing original trial evidence."""

from rho_bench.common import digest


def apply_quality_closeout(cases, directory, load):
    audit = load(directory / "quality-closeout.json", "本批质量收尾")
    if not audit:
        return None

    def stale(reason):
        # A changed snapshot must not restore the default permission to count scores.
        for case in cases:
            case["quality_closeout"] = {
                "case_id": case["id"],
                "status": "pending_closeout",
                "reason": reason,
                "disposition": "质量结论待更新，暂不计入有效成绩。",
            }
        return {"status": "stale", "reason": reason}

    rows = {row["case_id"]: row for row in audit["cases"]}
    if len(rows) != len(cases) or set(rows) != {c["id"] for c in cases}:
        return stale("题目集合已变化，需要重新核验质量结论。")
    for case in cases:
        row = rows[case["id"]]
        if row["result_hash"] != digest(case["result"]) or row["specification_hash"] != digest(
            case["specification"]
        ):
            return stale("题目版本已变化，需要重新核验质量结论。")
        for evidence in row["evidence"]:
            path = (directory / evidence["path"]).resolve()
            if not path.is_relative_to(directory.resolve()) or digest(load(path)) != evidence["hash"]:
                return stale("复核证据已变化，需要重新核验质量结论。")
    for case in cases:
        case["quality_closeout"] = rows[case["id"]]
    return audit
