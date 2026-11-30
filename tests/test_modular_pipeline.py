"""Cross-module acceptance of portable cases, independent scoring and shared execution."""

from copy import deepcopy
from pathlib import Path
import json
import subprocess
import sys
import threading
import time

import pytest
from rho_bench.common import ROOT, read, write, digest
from rho_bench.contracts.case import CasePackage, seal_package
from rho_bench.contracts.episode import RunConfig, ModelRoles
from rho_bench.production.compilation.package import build_package
from rho_bench.production.compilation.views import compile_views
from rho_bench.runtime.session.runner import run_package
from rho_bench.evaluation.service import rejudge
from rho_bench.production.acceptance.reassessment import reusable_run, reassess_frozen_run
from conftest import require


def test_production_reassessment_preserves_dialogue_and_audit(package, tmp_path, monkeypatch):
    import rho_bench.scenes.registry as registry

    config = RunConfig()
    original = run_package(package, tmp_path / "original", config, ScriptedTransport)
    body = package.model_dump()
    body["evaluation"]["expected_outcomes"] = ["revised measurement"]
    changed = seal_package(body)
    assert reusable_run(changed, tmp_path / "original", config)
    monkeypatch.setattr(registry, "get_scene", lambda *a: pytest.fail("No repeated environment execution"))
    ScriptedTransport.calls = []
    result = reassess_frozen_run(
        changed, tmp_path / "original", tmp_path / "rescored", config, ScriptedTransport
    )
    assert result["status"] == "completed" and result["eligible"]
    assert [role for role, _, _ in ScriptedTransport.calls] == ["judge"]
    assert result["case_package_hash"] == changed.content_hash
    assert result["evaluation_hash"] == changed.evaluation_hash
    assert result["execution_hash"] == original["execution_hash"]
    assert result["episode_hash"] == original["episode_hash"]
    assert read(tmp_path / "rescored/simulation-audit.json") == read(
        tmp_path / "original/simulation-audit.json"
    )
    assert (tmp_path / "rescored/episode.json").read_bytes() == (
        tmp_path / "original/episode.json"
    ).read_bytes()


def test_production_reassessment_rejects_changed_or_invalid_evidence(package, tmp_path):
    config = RunConfig()
    source = tmp_path / "original"
    run_package(package, source, config, ScriptedTransport)
    body = package.model_dump()
    body["execution"]["business_time"] = "2026-10-16T14:00:00+08:00"
    changed = seal_package(body)
    assert not reusable_run(changed, source, config)
    with pytest.raises(ValueError, match="not eligible"):
        reassess_frozen_run(changed, source, tmp_path / "rejected", config, ScriptedTransport)
    assert not (tmp_path / "rejected").exists()
    audit = read(source / "simulation-audit.json")
    audit["status"] = "invalid"
    write(source / "simulation-audit.json", audit)
    assert not reusable_run(package, source, config)
    audit["status"] = "valid"
    write(source / "simulation-audit.json", audit)
    episode = read(source / "episode.json")
    episode["final_state"]["tampered"] = True
    write(source / "episode.json", episode)
    assert not reusable_run(package, source, config)


def test_trial_dispatches_evaluation_revision_to_frozen_reassessment(package, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import rho_bench.production.acceptance.trial as module

    config = RunConfig(
        models=ModelRoles(**{k: "gpt-6-sol" for k in ModelRoles.model_fields}), purpose="production_trial"
    )
    run_package(package, tmp_path / "runtime-1", config, ScriptedTransport)
    write(tmp_path / "case-package.json", package.model_dump())
    body = package.model_dump()
    body["evaluation"]["expected_outcomes"] = ["new measurement"]
    changed = seal_package(body)
    monkeypatch.setattr(
        module, "get_scene", lambda *a: SimpleNamespace(compile_assets=lambda source: package.assets)
    )
    monkeypatch.setattr(module, "build_job_package", lambda *a: changed)
    monkeypatch.setattr(module, "run_package", lambda *a: pytest.fail("Must reuse unchanged execution"))
    monkeypatch.setattr(
        module, "reassess_frozen_run", lambda p, s, o, c: reassess_frozen_run(p, s, o, c, ScriptedTransport)
    )
    write(tmp_path / "persona.json", {})
    job = {"runtime_validation": {"source_snapshot": "unused", "persona": str(tmp_path / "persona.json")}}
    ScriptedTransport.calls = []
    result = module.trial({}, job, tmp_path / "runtime-2")
    assert result["status"] == "completed" and result["reassessment"]["new_dialogue"] is False
    assert [role for role, _, _ in ScriptedTransport.calls] == ["judge"]


class ScriptedTransport:
    calls = []

    def __init__(self, *args, **kwargs):
        self.usage = []
        self.count = 0

    def call(self, role, model, messages, **kwargs):
        self.calls.append((role, model, deepcopy(messages)))
        self.count += 1
        name, args = (
            ("read", {"path": "README.md"})
            if self.count == 1
            else ("respond", {"messages": ["回答了客户的问题。"]})
        )
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": str(self.count),
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    def structured(self, role, model, prompt, payload, schema, **kwargs):
        self.calls.append((role, model, deepcopy(payload)))
        view = {
            "own_facts": ["customer-private"],
            "needs": ["咨询用法"],
            "response_conditions": ["听到解释后理解"],
            "stop_conditions": ["得到回答后结束"],
            "unknown_information": ["库存"],
        }
        if role == "customer-projection":
            return view
        if role == "input-isolation":
            return {"customer": view, "changes": [], "unresolved": []}
        if role == "service-entry":
            return {"context": "客户 CU-V25-TEST 主动咨询"}
        if role == "customer":
            return {
                "messages": [] if payload.get("closing_requested") else ["谢谢，再见"],
                "done": True,
                "reason": "private-reason",
            }
        if role == "judge":
            value = {
                "checks": [
                    {"id": r["id"], "status": "pass", "reason": "observed", "evidence_ids": ["final_state"]}
                    for r in payload["rubric"]
                ],
                "outcome": {
                    "id": "outcome",
                    "status": "pass",
                    "reason": "observed",
                    "evidence_ids": ["final_state"],
                },
                "summary": "ok",
            }
        else:
            value = {"status": "valid", "reason": "observed", "evidence_ids": [payload["dialogue"][0]["id"]]}
        kwargs["extra_validator"](value)
        return value


@pytest.fixture
def package(tmp_path):
    from test_beauty_environment import SOURCE, fixtures
    from rho_bench.scenes.beauty.adapter import BeautyScene

    spec = dict(
        seed_id="portable",
        business_time="2026-10-15T14:00:00+08:00",
        initial_environment=fixtures(),
        runtime_entry="internal-evaluation-entry",
        customer_facts=["customer-private"],
        customer_needs=["咨询用法"],
        opening_query="怎么使用？",
        customer_response_conditions=[],
        customer_stop_conditions=[],
        judge_rubric=[],
        expected_outcomes=["hidden-answer"],
        source_evidence=["private-evidence"],
    )
    ScriptedTransport.calls = []
    raw = build_package(spec, BeautyScene().compile_assets(require(SOURCE)), {})
    return compile_views(raw, tmp_path / "compiler", client_factory=ScriptedTransport)


def test_portable_real_tools_separate_models_and_rejudge(package, tmp_path, monkeypatch):
    import rho_bench.scenes.registry as registry

    transferred = tmp_path / "independent-location/case.json"
    write(transferred, package.model_dump())
    monkeypatch.chdir(transferred.parent)
    roles = ModelRoles(**{key: "model-" + key for key in ModelRoles.model_fields})
    config = RunConfig(models=roles)
    result = run_package(read(transferred), tmp_path / "run", config, ScriptedTransport)
    assert result["status"] == "completed" and result["eligible"]
    episode = read(tmp_path / "run/episode.json")
    assert any(e["kind"] == "tool" for e in episode["events"])
    agent_text = json.dumps([payload for role, _, payload in ScriptedTransport.calls if role == "agent"])
    for hidden in [
        "customer-private",
        "hidden-answer",
        "private-evidence",
        "private-reason",
        "internal-evaluation-entry",
    ]:
        assert hidden not in agent_text
    for role in ["agent", "customer", "judge", "simulation-audit"]:
        target = "audit" if role == "simulation-audit" else role
        assert any(r == role and model == "model-" + target for r, model, _ in ScriptedTransport.calls)
    # Judge-only changes reuse evidence; no environment/tool/Simulator is even constructed.
    body = package.model_dump()
    body["evaluation"]["expected_outcomes"] = ["revised-measurement"]
    changed = seal_package(body)
    assert (
        changed.execution_hash == package.execution_hash
        and changed.evaluation_hash != package.evaluation_hash
    )
    monkeypatch.setattr(
        registry, "get_scene", lambda *a: pytest.fail("Rejudge must not create an environment")
    )
    ScriptedTransport.calls = []
    original = (tmp_path / "run/episode.json").read_bytes()
    scored = rejudge(changed, tmp_path / "run", tmp_path / "rejudge", config, ScriptedTransport)
    assert scored["episode_hash"] == digest(episode)
    assert (tmp_path / "run/episode.json").read_bytes() == original
    assert {c[0] for c in ScriptedTransport.calls} == {"judge", "simulation-audit"}
    assert read(tmp_path / "rejudge/rejudge-provenance.json")["tools_executed"] is False
    body = changed.model_dump()
    body["execution"]["opening_query"] = "Different customer"
    incompatible = seal_package(body)
    with pytest.raises(ValueError, match="Execution contract changed"):
        rejudge(incompatible, tmp_path / "run", tmp_path / "blocked", config, ScriptedTransport)
    episode["termination"] = "TAMPERED"
    write(tmp_path / "run/episode.json", episode)
    with pytest.raises(ValueError, match="evidence changed"):
        rejudge(package, tmp_path / "run", tmp_path / "tampered", config, ScriptedTransport)


def test_package_integrity_checked_even_for_prevalidated_mutable_object(package, tmp_path):
    package.execution["opening_query"] = "mutated after load"
    with pytest.raises(ValueError, match="hash mismatch"):
        run_package(package, tmp_path / "run", client_factory=ScriptedTransport)
    assert not (tmp_path / "run").exists()


def test_production_trial_honors_remaining_simulation_retry_budget(package, tmp_path, monkeypatch):
    import rho_bench.production.acceptance.trial as trial_module
    from test_beauty_environment import SOURCE

    write(tmp_path / "persona.json", {})
    write(tmp_path / "business.json", {"elements": [], "branches": []})
    monkeypatch.setattr(
        trial_module, "compile_views", lambda p, d, m: compile_views(p, d, m, ScriptedTransport)
    )
    monkeypatch.setattr(trial_module, "run_package", lambda p, d, c: run_package(p, d, c, ScriptedTransport))
    job = {
        "files": {"business": str(tmp_path / "business.json")},
        "seed": {"primary_checks": []},
        "runtime_validation": {
            "source_snapshot": str(SOURCE),
            "persona": str(tmp_path / "persona.json"),
            "simulation_retries": 0,
        },
    }
    result = trial_module.trial(package.specification(), job, tmp_path / "trial")
    assert result["status"] == "completed" and result["eligible"]
    assert result["config"]["simulation_retries"] == 0
    assert result["recovery"]["simulation_retry_limit"] == 0
    # A Judge-only repair reruns the public trial with the identical frozen actors.
    ScriptedTransport.calls = []
    revised = package.specification()
    revised["expected_outcomes"] = ["clarified measurement"]
    repeated = trial_module.trial(revised, job, tmp_path / "trial-2")
    assert repeated["status"] == "completed" and repeated["eligible"]
    assert repeated["execution_hash"] == result["execution_hash"]
    assert repeated["evaluation_hash"] != result["evaluation_hash"]
    assert not {"customer-projection", "input-isolation", "service-entry"} & {
        c[0] for c in ScriptedTransport.calls
    }
    assert read(tmp_path / "trial-2-compilation-reuse.json")["execution_inputs_unchanged"]
    from rho_bench.production.compilation.views import reuse_compiled_views

    body = package.model_dump()
    body["execution"]["opening_query"] = "changed authorization context"
    with pytest.raises(ValueError, match="changing execution"):
        reuse_compiled_views(seal_package(body), package)


def test_second_scene_uses_same_runner_and_unknown_scene_is_explicit(package, tmp_path):
    from rho_bench.scenes.registry import register, get_scene

    class TestEnvironment:
        def __init__(self, log):
            self.initial = {"reads": 0}
            self.state = {"reads": 0}
            self.log = log

        def tool_schemas(self):
            return [
                {
                    "type": "function",
                    "function": {
                        "name": "read",
                        "description": "Read public material",
                        "parameters": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                }
            ]

        def call(self, name, args, call_id, turn):
            self.state["reads"] += 1
            result = {"content": "Different scene public instructions"}
            self.log.add("tool_result", turn, call_id=call_id, result=result)
            return result

    class TestScene:
        kind = "test-scene"
        version = "1"

        def create_environment(self, execution, assets, directory, log, clients, model):
            return TestEnvironment(log)

        def agent_view(self, entry, execution):
            return {"role": "test service", "context": entry["context"]}

    register(TestScene())
    assert get_scene("beauty", "v25").kind == "beauty"
    body = package.model_dump()
    body.update(scene_kind="test-scene", scene_version="1", assets={})
    result = run_package(seal_package(body), tmp_path / "other", client_factory=ScriptedTransport)
    assert result["status"] == "completed"
    assert read(tmp_path / "other/episode.json")["final_state"] == {"reads": 1}
    with pytest.raises(ValueError, match="Unknown scene"):
        get_scene("unregistered", "1")


def test_artifacts_are_typed_immutable_and_dependency_checked(tmp_path):
    from rho_bench.infrastructure.artifact_store.local import ArtifactStore

    store = ArtifactStore(tmp_path)
    source = store.put("sources", {"a": 1})
    case = store.put("cases", {"a": 1}, [source])
    assert source != case and source == store.put("sources", {"a": 1})
    assert store.get(case)["dependencies"] == [source]
    with pytest.raises(ValueError):
        store.get({"kind": "../cases", "hash": source["hash"]})
    with pytest.raises(FileNotFoundError):
        store.put("cases", {}, [{"kind": "sources", "hash": "0" * 64}])
    store._path(case).write_text("{}")
    with pytest.raises(ValueError, match="integrity mismatch"):
        store.get(case)


def test_shared_scheduler_limit_and_durable_failure_evidence(tmp_path):
    from rho_bench.orchestration.scheduler import Scheduler

    a, b = Scheduler(tmp_path, 2), Scheduler(tmp_path, 2)
    active = peak = 0
    lock = threading.Lock()

    def task(n):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        time.sleep(0.015)
        with lock:
            active -= 1
        return n

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(x.map, task, list(range(6)), 2) for x in [a, b]]
        assert all(r.result() == list(range(6)) for r in results)
    assert peak == 2
    calls = []

    def work(path):
        calls.append(path)
        if len(calls) == 1:
            raise ValueError("first failed")
        return {"value": 2}

    with pytest.raises(ValueError):
        a.durable("task", {"input": 1}, work)
    assert a.durable("task", {"input": 1}, work) == {"value": 2}
    assert b.durable("task", {"input": 1}, work) == {"value": 2} and len(calls) == 2
    assert read(calls[0] / "status.json")["status"] == "failed"
    with pytest.raises(ValueError, match="different inputs"):
        a.durable("task", {"input": 2}, work)


@pytest.mark.parametrize("with_contract", [False, True])
def test_explicit_batch_preparation_uses_canonical_contract(tmp_path, monkeypatch, with_contract):
    from shutil import copytree, copyfile
    from rho_bench.production.batch import prepare
    from rho_bench.production.compilation.schema import owner_case_schema
    from rho_bench.scenes.registry import get_scene

    base = ROOT / "tests/fixtures/planning"
    copytree(base / "shared", tmp_path / "shared")
    for name in ["integration.json", "selection.json"]:
        copyfile(base / name, tmp_path / name)
    config = {
        "scene_kind": "beauty",
        "scene_version": "v25",
        "persona": {"label": "explicit"},
        "case_prefix": "T",
    }
    contract = "Preserve hidden needs, disclosure triggers, and the winning response conditions."
    if with_contract:
        (tmp_path / "production-contract.md").write_text(contract)
        config["production_contract"] = "production-contract.md"
    prepare(tmp_path, config)
    jobs = read(tmp_path / "jobs.json")
    assert len(jobs) == 5
    assert all((contract in job["task"]) == with_contract for job in jobs)
    assert jobs[0]["runtime_validation"]["persona"] == str(tmp_path / "shared/runtime-persona.json")
    assert read(jobs[0]["runtime_validation"]["persona"]) == config["persona"]
    assert all(job["scene_kind"] == "beauty" for job in jobs)
    assert "beauty-owner-runtime-20261026" not in json.dumps(jobs)
    fixture = get_scene("beauty", "v25").fixture_contract(read(tmp_path / "shared/runtime-assets.json"))
    assert jobs[0]["artifact_schema"] == owner_case_schema(fixture)
    assert jobs[0]["seed"]["measurement"]["expected_result_description"]
    from rho_bench.application.reporting import measurement

    monkeypatch.setattr(measurement, "ROOT", tmp_path.parent)
    report = measurement.detail(tmp_path, read(tmp_path / "run.json"))
    assert len(report["cases"]) == 5
    assert all(not c["runtimes"] for c in report["cases"])
    with pytest.raises(ValueError, match="already frozen"):
        prepare(tmp_path, config)


def test_case_cli_from_another_directory(tmp_path):
    import os

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run(
        [sys.executable, "-m", "rho_bench.application.cli", "--help"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0 and "case-rejudge" in result.stdout


def test_console_export_success_and_duplicate_failure(package, tmp_path):
    import os

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    delivery = {**package.design, **package.execution, **package.evaluation, "seed_id": package.case_id}
    for name, content in [("delivery", delivery), ("assets", package.assets), ("persona", package.persona)]:
        write(tmp_path / f"{name}.json", content)
    command = [
        sys.executable,
        "-c",
        "from rho_bench.application.cli import entrypoint; import sys; sys.exit(entrypoint())",
        "--store",
        str(tmp_path / "store"),
        "case-export",
        "--delivery",
        str(tmp_path / "delivery.json"),
        "--assets",
        str(tmp_path / "assets.json"),
        "--persona",
        str(tmp_path / "persona.json"),
        "--output",
        str(tmp_path / "export.json"),
    ]
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["kind"] == "cases"
    original = (tmp_path / "export.json").read_bytes()
    duplicate = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert duplicate.returncode != 0 and "new output path" in duplicate.stderr
    assert (tmp_path / "export.json").read_bytes() == original


def test_core_import_boundaries():
    import ast

    limits = {
        "runtime/session/runner.py": ("rho_bench.production", "rho_bench.scenes.beauty", "rho_bench.engine"),
        "evaluation/service.py": ("rho_bench.runtime.session", "rho_bench.scenes", "rho_bench.production"),
        "production/author/loop.py": (
            "rho_bench.scenes.beauty",
            "owner_spec_runtime",
            "rho_bench.engine.runtime",
        ),
    }
    for file, forbidden in limits.items():
        for node in ast.walk(ast.parse((ROOT / "src/rho_bench" / file).read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(forbidden)


def test_release_rejects_changes_after_author_publish(tmp_path):
    from rho_bench.planning.release import validate_release

    world = {"business": "original"}
    catalog = {"seeds": ["a"]}
    write(tmp_path / "shared/world.json", world)
    write(tmp_path / "shared/catalog.json", catalog)
    write(tmp_path / "integration.json", {"world_hash": digest(world), "catalog_hash": digest(catalog)})
    validate_release(tmp_path)
    write(tmp_path / "shared/catalog.json", {"seeds": ["changed"]})
    with pytest.raises(ValueError, match="changed after release"):
        validate_release(tmp_path)


def test_compiled_view_schema_cannot_add_hidden_payload(package):
    body = package.model_dump()
    body["compiled_views"]["customer"]["judge_rubric"] = ["secret"]
    with pytest.raises(ValueError):
        seal_package(body)
