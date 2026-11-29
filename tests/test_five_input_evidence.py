from types import SimpleNamespace
import pytest
from rho_bench.common import write
from rho_bench.application.saas_five_input_review import input_evidence


def test_archived_request_verifies_opening_without_equating_system_and_user(tmp_path):
    package = SimpleNamespace(execution={"opening_query": "公开事实：8名销售"})
    episode = {
        "events": [
            {"id": "E0001", "kind": "runtime_context", "content": "客户咨询"},
            {"id": "E0002", "kind": "message", "role": "user", "content": "公开事实：8名销售"},
        ]
    }
    assert input_evidence(tmp_path, package, episode)["status"] == "unavailable"
    path = tmp_path / "agent-calls/0001-agent-fixture.json"
    write(
        path,
        {
            "request": {
                "messages": [
                    {"role": "system", "content": "客户咨询"},
                    {"role": "user", "content": "公开事实：8名销售"},
                ]
            }
        },
    )
    proof = input_evidence(tmp_path, package, episode)
    assert proof["opening_event_id"] == "E0002"
    assert proof["first_request_messages"][0]["role"] == "system"
    episode["events"][1]["content"] = "篡改后的记录"
    with pytest.raises(ValueError, match="does not match"):
        input_evidence(tmp_path, package, episode)


def test_ambiguous_request_archive_is_not_proof(tmp_path):
    for name in ["a", "b"]:
        write(tmp_path / f"agent-calls/0001-agent-{name}.json", {})
    assert input_evidence(tmp_path, None, None)["status"] == "unavailable"
