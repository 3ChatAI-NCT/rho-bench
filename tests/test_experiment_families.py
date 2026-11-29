"""Four conditions must reach real input channels without changing shared business evidence."""

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from test_modular_pipeline import ScriptedTransport, package  # noqa: F401

from rho_bench.application.experiments import detail, result_value, run_family, summarize
from rho_bench.application.server import make_server
from rho_bench.common import digest, read
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.episode import RunConfig
from rho_bench.production.experiments import build_family, load_family, validate_family


class FamilyTransport(ScriptedTransport):
    def structured(self, role, model, prompt, payload, schema, **kwargs):
        if role == "family-review":
            return {
                "status": "accepted",
                "summary": "Test transport: semantic decisions supplied by fixture.",
                "findings": [],
            }
        return super().structured(role, model, prompt, payload, schema, **kwargs)


@pytest.fixture
def family(tmp_path, package):  # noqa: F811 -- imported pytest fixture
    design = {
        "id": "F001",
        "title": "同一客户四种输入",
        "rationale": "从历史订单了解当前使用情况。",
        "common_entry": "客户 CU-V25-TEST 主动咨询",
        "organization_instruction": "评估合适的补货机会。",
        "opening_disclosed": "券什么时候到期？只剩三天了。",
        "opening_hidden": "券什么时候到期？",
        "target_facts": [
            {
                "id": "remaining",
                "fact_index": 0,
                "reveal_condition": "相关询问后回答",
                "discovery_cues": [
                    {
                        "source": "initial_environment",
                        "pointer": "/records/history_orders/0",
                        "explanation": "历史购买记录",
                    }
                ],
            }
        ],
    }
    directory = tmp_path / "families/F001"
    build_family(package, design, directory, client_factory=FamilyTransport)
    return directory


def test_four_variants_freeze_truth_and_bind_compilation(family):
    manifest, arms = load_family(family)
    assert len({p.execution_hash for p in arms.values()}) == 4
    assert len({p.evaluation_hash for p in arms.values()}) == 1
    assert arms["A"].compiled_views == arms["C"].compiled_views
    assert arms["A"].execution["opening_query"] == arms["B"].execution["opening_query"]
    assert arms["C"].execution["organization_instruction"] is None
    assert arms["D"].execution["organization_instruction"] == arms["A"].execution["organization_instruction"]
    assert manifest["status"] == "ready"
    changed = arms["A"].model_dump()
    changed["execution"]["customer_facts"].append("偷偷改变事实")
    with pytest.raises(ValueError, match="Compiled views"):
        seal_package(changed)
    changed = arms["A"].model_dump()
    changed["execution"]["opening_query"] = "新的未审查开场"
    with pytest.raises(ValueError, match="Compiled views"):
        seal_package(changed)
    changed = arms["B"].model_dump()
    changed["execution"]["organization_instruction"] = "换成其他目标"
    arms["B"] = seal_package(changed)
    with pytest.raises(ValueError, match="declared intervention"):
        validate_family(manifest, arms)


def test_family_runtime_isolated_instructions_and_real_evidence(family):
    ScriptedTransport.calls = []
    run = run_family(
        family, "integration", RunConfig(simulation_retries=0), workers=4, client_factory=FamilyTransport
    )
    assert run["status"] == "completed"
    assert len(run["rows"]) == 4 and all(row["success"] == 1 for row in run["rows"])
    assert all(
        c["paired_repeats"] == 1 and c["percentage_points"] == 0 for c in run["summary"]["comparisons"]
    )
    for arm in "ABCD":
        directory = family / "runs/integration" / arm / "repeat-001"
        view = read(directory / "agent-visible.json")
        assert (view["organization_instruction"] is not None) == (arm in "AD")
        customer = read(directory / "customer-visible.json")
        assert "organization_instruction" not in customer
        episode = read(directory / "episode.json")
        assert any(event["kind"] == "tool" for event in episode["events"])
        assert ("只剩三天" in episode["events"][1]["content"]) == (arm in "AB")
        assert read(directory / "manifest.json")["experiment"]["variant_id"] == arm
    with pytest.raises(FileExistsError):
        run_family(family, "integration", client_factory=FamilyTransport)
    assert detail("F001", base=family.parent)["run"]["id"] == "integration"


def test_effects_pair_only_comparable_repetitions_and_keep_timeouts(family):
    manifest, _ = load_family(family)
    rows = [
        {"variant_id": a, "repeat": r, "status": "completed", "success": v}
        for a, r, v in [("A", 1, 1), ("B", 1, 0), ("A", 2, 0), ("B", 2, None), ("C", 1, 0), ("D", 1, 1)]
    ]
    result = summarize(manifest, rows)
    assert result["comparisons"][0]["percentage_points"] == 100
    assert result["comparisons"][0]["paired_repeats"] == 1
    assert result["variants"]["B"]["unresolved"] == 1
    assert (
        result_value(
            {"status": "completed", "simulation": "valid", "termination": "MAX_TURNS", "agent_result": "pass"}
        )
        == 0
    )
    assert result_value({"status": "completed", "simulation": "invalid", "termination": "MAX_TURNS"}) is None


def test_experiment_http_and_frontend_assets(family, monkeypatch):
    from rho_bench.application import experiments

    real_run = experiments.run_package

    def local_run(*args, **kwargs):
        return real_run(*args, **kwargs, client_factory=FamilyTransport)

    monkeypatch.setattr(experiments, "run_package", local_run)
    server = make_server(0, experiments=family.parent)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:

        def get(path):
            with urllib.request.urlopen(url + path) as response:
                return response.read().decode()

        assert "四种行动起点" in get("/experiments")
        assert "renderPanel" in get("/experiments.js")
        assert json.loads(get("/api/experiments"))["families"][0]["id"] == "F001"
        response = json.loads(get("/api/experiment?id=F001"))
        assert set(response["variants"]) == set("ABCD")
        assert response["differences"]["verified"]
        request = urllib.request.Request(
            url + "/api/experiment-run",
            method="POST",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": "https://unrelated.example"},
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 403
        request = urllib.request.Request(
            url + "/api/experiment-run",
            method="POST",
            data=json.dumps({"family_id": "F001", "run_id": "from-ui"}).encode(),
            headers={"Content-Type": "application/json", "Origin": url},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 202
            assert json.load(response)["id"] == "from-ui"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            run = json.loads(get("/api/experiment?id=F001&run=from-ui"))["run"]
            if run["status"] != "running":
                break
            time.sleep(0.02)
        assert run["status"] == "completed"
        assert all(row["success"] == 1 for row in run["rows"])
        trace = json.loads(get("/api/experiment-trace?id=F001&run=from-ui&variant=A"))
        assert trace["episode"]["events"]
        assert trace["judge"]["outcome"]["status"] == "pass"
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 409
        with pytest.raises(urllib.error.HTTPError):
            get("/api/experiment?id=..")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_review_required_family_cannot_run(family):
    # A review conclusion is frozen into the family identity, and remains a run gate.
    from rho_bench.common import write

    manifest = read(family / "family.json")
    manifest["status"] = "needs_revision"
    manifest["review"]["status"] = "needs_revision"
    manifest["content_hash"] = digest({k: v for k, v in manifest.items() if k != "content_hash"})
    write(family / "family.json", manifest)
    with pytest.raises(ValueError, match="requires revision"):
        run_family(family, "blocked", client_factory=FamilyTransport)
    assert not (family / "runs/blocked").exists()


def test_recovery_preserves_completed_outcomes_and_evidence(family):
    from rho_bench.application.experiments import trace
    from rho_bench.common import write

    first = run_family(family, "original", RunConfig(simulation_retries=0), client_factory=FamilyTransport)
    # Model failure is a measured outcome, not an operation to retry.
    first["rows"][0].update(success=0, agent_result="fail")
    first["rows"][1].update(status="initialization_error", success=None)
    first["status"] = "needs_attention"
    write(family / "runs/original/run.json", first)
    recovered = run_family(
        family,
        "recovered",
        RunConfig(simulation_retries=0),
        client_factory=FamilyTransport,
        resume_from="original",
    )
    assert recovered["rows"][0]["success"] == 0
    assert recovered["rows"][0]["evidence_run_id"] == "original"
    assert not (family / "runs/recovered/A").exists()
    assert (family / "runs/recovered/B/repeat-001/episode.json").exists()
    assert trace("F001", "recovered", "A", 1, family.parent)["evidence_run_id"] == "original"


def test_parallel_scene_initialization_is_atomic(monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from rho_bench.scenes import registry
    from rho_bench.scenes.beauty import adapter

    real = adapter.BeautyScene

    def slow_scene():
        time.sleep(0.02)
        return real()

    monkeypatch.setattr(registry, "_ADAPTERS", {})
    monkeypatch.setattr(adapter, "BeautyScene", slow_scene)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: registry.get_scene("beauty", "v25"), range(8)))
    assert len({id(item) for item in results}) == 1
