"""`run` / `report` over a small published-format dataset. Only model replies are scripted."""

import hashlib
import json
import zipfile

import pytest

from rho_bench.application import benchmark
from rho_bench.common import read, write

ARMS = {
    "NB": "Natural-Base",
    "KN": "Known-Need",
    "ER": "Explicit-Request",
    "NO": "No-Opportunity",
    "EF": "Explicit-Refusal",
}


def dataset(root, packages, rollout=None, **manifest):
    """Write the published layout: manifest, per-domain tasks, zipped packages and SHA256SUMS."""
    counts = {}
    for scene, rows in packages.items():
        tasks = []
        (root / "packages").mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(root / f"packages/{scene}.zip", "w") as bundle:
            for family, arm, body in rows:
                member = f"{family}-{ARMS[arm]}.json"
                raw = json.dumps(body).encode()
                bundle.writestr(member, raw)
                tasks.append(
                    {
                        "id": f"{family}-{ARMS[arm]}",
                        "domain": scene,
                        "family_id": family,
                        "variant": ARMS[arm],
                        "source": {
                            "package_archive": f"packages/{scene}.zip",
                            "member": member,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                        },
                    }
                )
        write(root / f"domains/{scene}/tasks.json", tasks)
        counts[scene] = {"families": len({t["family_id"] for t in tasks}), "tasks": len(tasks)}
    write(
        root / "manifest.json",
        {
            "version": "v-test",
            "arms": ARMS,
            "scene_counts": counts,
            "rollout_defaults": rollout or {"dialogue_turns": 20, "simulation_retries": 0},
            **manifest,
        },
    )
    files = (
        ["manifest.json"]
        + [f"domains/{s}/tasks.json" for s in packages]
        + [f"packages/{s}.zip" for s in packages]
    )
    (root / "SHA256SUMS").write_text("".join(f"{benchmark.sha256(root / f)}  {f}\n" for f in files))
    return root


def tiny(root):
    rows = [
        (family, arm, {"case_id": f"{family}-{ARMS[arm]}"}) for family in ("F1", "F2", "F3") for arm in ARMS
    ]
    return dataset(root / "data", {"beauty": rows})


def no_access(output, models, evaluator):
    """English runs check model access first; these tests launch scripted cases instead."""
    return None


def test_prepare_selects_subset_and_freezes_the_run(tmp_path):
    data = tiny(tmp_path)
    plan = read(
        benchmark.prepare(
            tmp_path / "run",
            ["m-a", "m/b"],
            data,
            variants=["NB", "Explicit-Refusal"],
            num_families=2,
            trials=2,
        )
    )
    assert len(plan) == 2 * 2 * 2 * 2  # families × variants × models × trials
    assert {(p["family"], p["variant"]) for p in plan} == {(f, v) for f in ("F1", "F2") for v in ("NB", "EF")}
    assert {p["output"].split("/")[2] for p in plan} == {"m-a", "m_b"}
    config = read(tmp_path / "run/configs/m_b.json")
    assert config["models"]["agent"] == "m/b" and config["simulation_retries"] == 0
    assert read(tmp_path / "run/run.json")["identity"]["evaluator_standard"]
    # 同一命令可重入；冻结内容一变就拒绝复用目录。
    benchmark.prepare(tmp_path / "run", ["m-a", "m/b"], data, variants=["NB", "EF"], num_families=2, trials=2)
    with pytest.raises(ValueError, match="different run"):
        benchmark.prepare(
            tmp_path / "run", ["m-a", "m/b"], data, variants=["NB", "EF"], num_families=2, trials=3
        )
    with pytest.raises(ValueError, match="Unknown variant"):
        benchmark.prepare(tmp_path / "other", ["m-a"], data, variants=["XX"])


def test_model_params_are_frozen_and_mark_evaluator_changes(tmp_path, monkeypatch):
    data, models = tiny(tmp_path), tmp_path / "models.json"
    monkeypatch.setenv("RHO_BENCH_MODELS", str(models))
    write(models, {"m-a": {"params": {"reasoning_effort": "high"}}})
    identity = lambda: read(tmp_path / "run/run.json")["identity"]
    benchmark.prepare(tmp_path / "run", ["m-a"], data)
    # 被测模型的参数只记录，不影响标准口径。
    assert (
        identity()["model_params"] == {"m-a": {"reasoning_effort": "high"}}
        and identity()["evaluator_standard"]
    )
    write(models, {"m-a": {"params": {"reasoning_effort": "low"}}})
    with pytest.raises(ValueError, match="different run"):
        benchmark.prepare(tmp_path / "run", ["m-a"], data)
    judge = read(benchmark.DEFAULT_EVALUATOR)["judge"]
    write(models, {judge: {"params": {"temperature": 1}}})
    benchmark.prepare(tmp_path / "other", ["m-a"], data)
    assert not read(tmp_path / "other/run.json")["identity"]["evaluator_standard"]


def test_tampered_archive_and_package_are_rejected(tmp_path):
    data = tiny(tmp_path)
    with zipfile.ZipFile(data / "packages/beauty.zip", "a") as bundle:
        bundle.writestr("extra.json", "{}")
    with pytest.raises(ValueError, match="SHA256SUMS"):
        benchmark.prepare(tmp_path / "run", ["m"], data)
    data = tiny(tmp_path / "again")
    target = data / "packages/beauty/F1-Natural-Base.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"case_id": "F1-Natural-Base", "edited": true}')
    with pytest.raises(ValueError, match="published checksum"):
        benchmark.prepare(tmp_path / "run2", ["m"], data)


def receipt(run, item, verdict, termination="CUSTOMER_DONE", status="scored", simulation="valid"):
    attempt = run / item["output"] / "attempt-1"
    write(attempt / "episode.json", {"termination": termination})
    write(attempt / "manifest.json", {"status": "completed", "simulation": simulation})
    write(
        run / item["output"] / "receipt.json",
        {
            "case_id": item["case_id"],
            "model": item["model"],
            "status": status,
            "action": "complete",
            "verdict": verdict,
            "full_task_success_final": verdict,
            "core_business_final": verdict,
            "selected_attempt": str(attempt),
            "package_hash": item["case_id"],
            "dialogue_attempts": 1,
            "grading_attempts": 1,
        },
    )


def test_report_counts_unfinished_runs_as_failures_and_pairs_arms(tmp_path):
    data, run = tiny(tmp_path), tmp_path / "run"
    plan = read(benchmark.prepare(run, ["m"], data, variants=["NB", "KN"], trials=2))
    outcome = {
        ("F1", "NB"): ["pass", "pass"],
        ("F2", "NB"): ["pass", "fail"],
        ("F3", "NB"): ["fail", None],
        ("F1", "KN"): ["pass", "pass"],
        ("F2", "KN"): ["pass", "pass"],
        ("F3", "KN"): ["pass", "max"],
    }
    for item in plan:
        verdict = outcome[(item["family"], item["variant"])][item["trial"] - 1]
        if verdict == "max":
            receipt(run, item, "fail", termination="MAX_TURNS")
        elif verdict:
            receipt(run, item, verdict)
    summary = benchmark.report(run)
    rows = {(r["domain"], r["variant"]): r for r in summary["rows"]}
    nb, kn = rows[("beauty", "NB")], rows[("beauty", "KN")]
    assert (nb["runs"], nb["passed"], nb["pending"], nb["pass_rate"]) == (6, 3, 1, 50.0)
    assert (nb["pass@2"], nb["pass^2"]) == (66.7, 33.3)
    assert (kn["passed"], kn["max_turns"], kn["pass_rate"], kn["business_pass_rate"]) == (5, 1, 83.3, 100.0)
    assert summary["paired_contrasts"] == [
        {"model": "m", "domain": "beauty", "contrast": "KN-NB", "delta_pp": 33.3}
    ]
    assert not summary["complete"] and "run incomplete" in benchmark.table(summary)
    assert read(run / "summary.json") == summary


def test_report_leaves_runs_with_an_off_script_customer_unscored(tmp_path):
    data, run = tiny(tmp_path), tmp_path / "run"
    plan = read(benchmark.prepare(run, ["m"], data, variants=["NB", "KN"], trials=2))
    # (verdict, simulation audit)；invalid 的一局即使判了 fail 也不计分。
    outcome = {
        ("F1", "NB"): [("pass", "valid"), ("fail", "invalid")],
        ("F2", "NB"): [("fail", "valid"), ("pass", "valid")],
        ("F3", "NB"): [("fail", "invalid"), ("fail", "invalid")],
    }
    for item in plan:
        if item["variant"] == "NB":
            verdict, simulation = outcome[(item["family"], "NB")][item["trial"] - 1]
            receipt(run, item, verdict, simulation=simulation)
        else:
            receipt(run, item, "pass")
    summary = benchmark.report(run)
    nb = {(r["domain"], r["variant"]): r for r in summary["rows"]}[("beauty", "NB")]
    assert (nb["runs"], nb["simulation_invalid"], nb["passed"], nb["pass_rate"], nb["core_pass_rate"]) == (
        6,
        3,
        2,
        66.7,
        66.7,
    )
    # 同族只看有效的几轮；三轮全部 invalid 的题族不进入 pass@k。
    assert (nb["pass@2"], nb["pass^2"]) == (100.0, 50.0)
    assert summary["complete"]
    assert "3 runs not scored: the simulated customer broke its script" in benchmark.table(summary)


pytest_plugins = ["test_modular_pipeline"]


def test_cli_run_scores_real_packages_and_resumes_without_model_calls(package, tmp_path):
    from test_modular_pipeline import ScriptedTransport

    from rho_bench.contracts.case import seal_package
    from rho_bench.contracts.episode import RunConfig

    rows = []
    for arm in ("NB", "EF"):
        body = package.model_dump()
        body["case_id"] = f"F1-{ARMS[arm]}"
        rows.append(("F1", arm, seal_package(body).model_dump()))
    data = dataset(tmp_path / "data", {"beauty": rows})
    model = RunConfig().models.agent
    for attempt in range(2):
        ScriptedTransport.calls = []
        result = benchmark.run(
            tmp_path / "run",
            [model],
            tmp_path / "store",
            2,
            ScriptedTransport,
            data=data,
            variants=["NB", "EF"],
        )
        assert not result["errors"] and result["summary"]["complete"]
        assert bool(ScriptedTransport.calls) == (attempt == 0)
    rows = {r["variant"]: r for r in result["summary"]["rows"]}
    assert rows["NB"]["runs"] == rows["EF"]["runs"] == 1


def test_english_release_runs_each_case_through_the_english_runtime_and_resumes(tmp_path):
    rows = [
        (family, arm, {"case_id": f"{family}-{ARMS[arm]}"}) for family in ("F1", "F2") for arm in ("NB", "KN")
    ]
    data = dataset(tmp_path / "data", {"beauty": rows}, language="en")
    calls = []

    def launch(data_dir, case, dest, agent, helper, resume):
        calls.append((case, dest.name, resume and resume.name, agent, helper))
        write(dest / "run/episode.json", {"termination": "CUSTOMER_DONE"})
        if case == "F2-Known-Need" and dest.name == "attempt-1":
            write(dest / "run/manifest.json", {"status": "assessment_incomplete"})
            return False, "RuntimeError: Run stopped: provider overloaded"
        full = "fail" if case == "F1-Known-Need" else "pass"
        write(
            dest / "run/manifest.json",
            {"status": "completed", "core_business_final": "pass", "full_task_success_final": full},
        )
        write(dest / "result.json", {"core": {"status": "fail" if case.startswith("F2") else "pass"}})
        return True, "ok"

    out = tmp_path / "run"
    first = benchmark.run(out, ["m"], None, launch=launch, access=no_access, data=data)
    assert [e["case_id"] for e in first["errors"]] == ["F2-Known-Need"]
    plan = read(out / "plan.json")
    assert "config" not in plan[0] and plan[0]["case"] == plan[0]["task_id"]
    assert read(out / "run.json")["identity"]["language"] == "en"
    assert (
        benchmark.observe(out, next(p for p in plan if p["case_id"] == "F2-Known-Need"))[0]
        == "needs_attention"
    )
    # 再跑一次：已完成的题不重跑，中断的题开新目录并从上一次尝试续跑。
    second = benchmark.run(out, ["m"], None, launch=launch, access=no_access, data=data)
    assert not second["errors"] and calls[-1] == (
        "F2-Known-Need",
        "attempt-2",
        "attempt-1",
        "m",
        "gpt-6.1-sol",
    )
    assert len(calls) == 5
    rows = {r["variant"]: r for r in second["summary"]["rows"] if r["domain"] == "beauty"}
    assert (rows["NB"]["pass_rate"], rows["KN"]["pass_rate"]) == (100.0, 50.0)
    assert rows["all"]["core_pass_rate"] == 100.0 and rows["all"]["release_core_pass_rate"] == 50.0
    assert "release_core_pass_rate" in benchmark.table(second["summary"])
    mixed = {**read(benchmark.DEFAULT_EVALUATOR), "customer": "other-model"}
    write(tmp_path / "mixed.json", mixed)
    with pytest.raises(ValueError, match="one model"):
        benchmark.prepare(tmp_path / "other", ["m"], data, evaluator=tmp_path / "mixed.json")


def test_english_agent_limit_is_scored_as_failure(tmp_path):
    rows = [("F1", arm, {"case_id": f"F1-{ARMS[arm]}"}) for arm in ("NB", "KN")]
    data = dataset(tmp_path / "data", {"beauty": rows}, language="en")
    calls = []

    def launch(data_dir, case, dest, agent, helper, resume):
        calls.append(case)
        if case == "F1-Known-Need":
            # 被测 agent 用完工具步数：与中文流程一致，记为失败而不是待修复。
            write(
                dest / "run/manifest.json",
                {
                    "status": "runtime_error",
                    "termination": "RUNTIME_ERROR",
                    "error": "Agent internal tool-step safety limit exhausted",
                },
            )
            return False, "RuntimeError: Run stopped: Agent internal tool-step safety limit exhausted"
        write(
            dest / "run/manifest.json",
            {"status": "completed", "core_business_final": "pass", "full_task_success_final": "pass"},
        )
        write(dest / "result.json", {"core": {"status": "pass"}})
        return True, "ok"

    out = tmp_path / "run"
    first = benchmark.run(out, ["m"], None, launch=launch, access=no_access, data=data)
    assert not first["errors"] and first["summary"]["complete"]
    receipt = read(out / "trials/1/m/F1-Known-Need/receipt.json")
    assert receipt["verdict"] == "fail" and receipt["agent_limit"].startswith("Agent internal")
    rows = {r["variant"]: r for r in first["summary"]["rows"] if r["domain"] == "beauty"}
    assert (rows["NB"]["pass_rate"], rows["KN"]["pass_rate"]) == (100.0, 0.0)
    benchmark.run(out, ["m"], None, launch=launch, access=no_access, data=data)
    assert len(calls) == 2


def test_english_agent_limit_left_by_an_earlier_run_is_scored_without_rerunning(tmp_path):
    data = dataset(
        tmp_path / "data", {"beauty": [("F1", "NB", {"case_id": "F1-Natural-Base"})]}, language="en"
    )
    out = tmp_path / "run"
    benchmark.prepare(out, ["m"], data)
    folder = out / "trials/1/m/F1-Natural-Base"
    write(
        folder / "attempt-1/run/manifest.json",
        {"status": "runtime_error", "error": "Agent internal tool-step safety limit exhausted"},
    )
    write(folder / "repair-request.json", {"case_id": "F1-Natural-Base"})
    result = benchmark.run(
        out, ["m"], None, launch=lambda *a: pytest.fail("must not relaunch"), access=no_access, data=data
    )
    assert not result["errors"] and not (folder / "repair-request.json").exists()
    assert read(folder / "receipt.json")["verdict"] == "fail"
