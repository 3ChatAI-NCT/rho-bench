from pathlib import Path

import pytest

from rho_bench.common import write
from rho_bench.evaluation.measurement.production_review import compare_human
from rho_bench.evaluation.measurement.production_study import ASTRA, DEEPSEEK, common_pairs
from rho_bench.evaluation.measurement.vnext import ARMS, KN


def test_paired_denominator_preserves_unknown_and_budget():
    groups = {}
    for name in ("known", "unresolved"):
        family = {}
        for model in (ASTRA, DEEPSEEK):
            for arm in ARMS:
                status = "unknown" if (name, model, arm) == ("unresolved", ASTRA, KN) else "pass"
                budget = (name, model, arm) == ("known", DEEPSEEK, KN)
                core = {
                    "status": "fail" if budget else status,
                    "expected": "留住机会",
                    "model_budget_failure": budget,
                }
                family[model, arm] = {
                    "focal_goal_quality": {"status": status},
                    "core": core,
                    "design_contrasts": dict.fromkeys(("NB_KN", "KN_ER", "NB_NO", "NB_EF"), "eligible"),
                }
        groups["saas", name] = family
    result = next(r for r in common_pairs(groups) if (r["contrast"], r["scale"]) == ("NB_KN", "core"))
    assert result["design_n"] == 2
    assert result["joint"][ASTRA] == {"pass": 1, "fail": 0, "unknown": 1}
    assert result["both_models_known"]["n"] == 1
    assert result["both_models_known"]["models"][DEEPSEEK]["after_budget"] == 1
    assert result["four_nonbudget"]["n"] == 0


def test_human_accuracy_requires_real_import_and_valid_citations(tmp_path: Path):
    key = {
        "hash": "test",
        "items": {
            "one": {
                "expected": {"performance": "pass", "reachability": "reached"},
                "evidence_ids": ["E0002"],
                "stratum": ["saas", "test", "agree"],
            }
        },
    }
    assert compare_human(tmp_path, key)["judged"] == 0
    label = {
        "id": "one",
        "performance": "pass",
        "reachability": "reached",
        "evidence_ids": ["E0002"],
        "reason": "测试数据",
    }
    returned = {"origin": "independent-human", "reviewer": "fixture", "manifest": "test", "labels": [label]}
    file = tmp_path / "one.json"
    write(file, returned)
    assert compare_human(tmp_path, key, file)["matched"] == 1
    write(file, {**returned, "labels": [{**label, "evidence_ids": ["E9999"]}]})
    with pytest.raises(ValueError, match="citations"):
        compare_human(tmp_path, key, file)
