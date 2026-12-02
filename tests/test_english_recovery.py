"""Resume reuses the conversation of a terminal attempt but asks every judge again."""

from rho_bench.common import digest, write
from rho_bench.english.recovery import recovered_clients
from rho_bench.infrastructure.models.client import Client


def receipt(directory, counter, role, content):
    request = {"model": "m", "messages": [{"role": "user", "content": role}]}
    key = digest(request)
    path = directory / f"{counter:04}-{role}-{key[:12]}.json"
    write(
        path,
        {"request": request, "request_sha256": key, "message": {"role": "assistant", "content": content}},
    )
    return path.name


def test_resume_copies_dialogue_calls_and_drops_judge_calls(tmp_path):
    previous, output = tmp_path / "attempt-1", tmp_path / "attempt-2"
    write(
        previous / "run/manifest.json",
        {"case_package_hash": "pkg", "config": {"models": {"agent": "m"}}, "status": "failed"},
    )
    dialogue = {
        name: receipt(previous / f"run/{name}-calls", 1, name, "turn")
        for name in ("agent", "customer", "environment")
    }
    # 上次判分的回复格式不合格：续跑若复制它，修复请求会命中同一份缓存，永远失败。
    receipt(previous / "run/assessment/business-final/verdict/calls", 1, "judge", "not json")
    receipt(previous / "run/assessment/audit-calls", 1, "audit", "not json")
    receipt(previous / "core-calls", 1, "judge", "not json")
    receipt(previous / "focal/calls", 1, "judge", "not json")

    create = recovered_clients(Client, previous, output, "pkg", {"agent": "m"})
    for name in dialogue:
        create(output / f"run/{name}-calls")
    for directory in (
        "run/assessment/business-final/verdict/calls",
        "run/assessment/audit-calls",
        "core-calls",
        "focal/calls",
    ):
        create(output / directory)

    copied = sorted(p.relative_to(output).as_posix() for p in output.rglob("*.json"))
    assert copied == sorted(f"run/{name}-calls/{file}" for name, file in dialogue.items())
