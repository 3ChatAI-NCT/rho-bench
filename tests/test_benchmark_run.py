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


def dataset(root, packages, rollout=None):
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


def receipt(run, item, verdict, termination="CUSTOMER_DONE", status="scored"):
    attempt = run / item["output"] / "attempt-1"
    write(attempt / "episode.json", {"termination": termination})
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
