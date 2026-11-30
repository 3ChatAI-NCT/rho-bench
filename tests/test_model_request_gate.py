"""Actual Python+Node clients share one socket-owned request limit."""

import os
from concurrent.futures import ThreadPoolExecutor
import subprocess
import threading
import time

from rho_bench.infrastructure.models.request_gate import Gate, model_request_slot


def test_cross_language_clients_share_cap_and_release_after_errors(monkeypatch):
    with Gate(2) as gate:
        thread = threading.Thread(target=gate.serve_forever, daemon=True)
        thread.start()
        address = f"127.0.0.1:{gate.server_address[1]}"
        monkeypatch.setenv("RHO_BENCH_MODEL_GATE", address)
        ready = threading.Event()
        finish = threading.Event()

        def hold():
            with model_request_slot():
                ready.set()
                assert finish.wait(5)

        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(hold)
            assert ready.wait(3)
            script = """
                import {acquireModelSlot,gatedFetch} from './agents/pi/request-gate.mjs';
                await Promise.all(Array.from({length:6},async()=>{
                  const release=await acquireModelSlot();
                  await new Promise(r=>setTimeout(r,30));release();
                }));
                const controller=new AbortController();controller.abort();
                await acquireModelSlot(undefined,controller.signal).catch(()=>{});
                await gatedFetch(async()=>{throw Error('transport failed')},'x',{}).catch(()=>{});
                const response=await gatedFetch(async()=>new Response('hello'),'x',{});
                if(await response.text()!=='hello')throw Error('body changed');
            """
            result = subprocess.run(
                ["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15
            )
            finish.set()
            one.result(timeout=2)
        assert result.returncode == 0, result.stderr
        deadline = time.monotonic() + 2
        while gate.stats()["active"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.stats()["peak"] == 2
        assert gate.stats()["active"] == 0
        gate.shutdown()


def test_terminated_client_releases_permit(monkeypatch):
    with Gate(1) as gate:
        thread = threading.Thread(target=gate.serve_forever, daemon=True)
        thread.start()
        address = f"127.0.0.1:{gate.server_address[1]}"
        monkeypatch.setenv("RHO_BENCH_MODEL_GATE", address)
        process = subprocess.Popen(
            [
                "node",
                "--input-type=module",
                "-e",
                "import {acquireModelSlot} from './agents/pi/request-gate.mjs'; await acquireModelSlot(); console.log('ready'); await new Promise(()=>{});",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert process.stdout.readline().strip() == "ready"
        process.terminate()
        process.wait(timeout=5)
        with model_request_slot():
            assert gate.stats()["active"] == 1
        gate.shutdown()


def test_400_capacity_and_old_requests_reserve_slots_until_drain():
    with Gate(400, inherited_reservations=200, reservation_seconds=3600) as gate:
        assert gate.stats()["limit"] == 400
        assert all(gate.permits.acquire(blocking=False) for _ in range(200))
        assert not gate.permits.acquire(blocking=False)
        gate.release_inherited()
        assert gate.stats()["inherited_reservations"] == 0
        assert all(gate.permits.acquire(blocking=False) for _ in range(200))
        assert not gate.permits.acquire(blocking=False)


def test_active_python_request_survives_gate_peer_closure(monkeypatch):
    import socket

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    monkeypatch.setenv("RHO_BENCH_MODEL_GATE", f"127.0.0.1:{listener.getsockname()[1]}")
    closed = threading.Event()

    def grant_then_close():
        peer, _ = listener.accept()
        peer.recv(32)
        peer.sendall(b"granted\n")
        peer.close()
        closed.set()

    t = threading.Thread(target=grant_then_close)
    t.start()
    with model_request_slot():
        assert closed.wait(3)
    t.join()
    listener.close()


def test_live_gate_increases_limit_without_replacing_active_requests(tmp_path, monkeypatch):
    import json
    from rho_bench.infrastructure.models.request_gate import resize_gate

    state = tmp_path / "gate.json"
    with Gate(2) as gate:
        thread = threading.Thread(target=gate.serve_forever, daemon=True)
        thread.start()
        write_state = {
            "pid": os.getpid(),
            "address": f"127.0.0.1:{gate.server_address[1]}",
            "limit": 2,
            "admin_token": gate.token,
        }
        state.write_text(json.dumps(write_state))
        monkeypatch.setenv("RHO_BENCH_MODEL_GATE", write_state["address"])
        acquired = threading.Event()
        release = threading.Event()

        def hold():
            with model_request_slot():
                acquired.set()
                assert release.wait(5)

        from rho_bench.infrastructure.models.request_gate import model_request_slot

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(hold)
            assert acquired.wait(3)
            before = gate.stats()["active"]
            result = resize_gate(state, 400)
            assert result["active"] == before == 1 and result["limit"] == 400
            assert gate.permits.acquire(blocking=False)  # one old free slot plus 398 newly added
            for _ in range(398):
                assert gate.permits.acquire(blocking=False)
            assert not gate.permits.acquire(blocking=False)
            for _ in range(399):
                gate.permits.release()
            release.set()
            future.result(timeout=3)
        # 服务端在连接关闭后异步释放名额；等它归零，不要假定同步。
        deadline = time.monotonic() + 3
        while gate.stats()["active"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.stats()["active"] == 0 and gate.stats()["limit"] == 400
        gate.shutdown()


def test_live_downsize_preserves_inflight_and_blocks_new_until_debt_drains(tmp_path, monkeypatch):
    import json
    from rho_bench.infrastructure.models.request_gate import resize_gate

    with Gate(3) as gate:
        server = threading.Thread(target=gate.serve_forever, daemon=True)
        server.start()
        address = f"127.0.0.1:{gate.server_address[1]}"
        state = tmp_path / "gate.json"
        state.write_text(json.dumps({"address": address, "admin_token": gate.token, "limit": 3}))
        monkeypatch.setenv("RHO_BENCH_MODEL_GATE", address)
        ready = [threading.Event() for _ in range(3)]
        release = [threading.Event() for _ in range(3)]
        fourth = threading.Event()

        def hold(i):
            with model_request_slot():
                ready[i].set()
                assert release[i].wait(5)

        def next_request():
            with model_request_slot():
                fourth.set()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(hold, i) for i in range(3)]
            assert all(event.wait(2) for event in ready)
            assert resize_gate(state, 1)["active"] == 3
            queued = pool.submit(next_request)
            for i in range(2):
                release[i].set()
                futures[i].result(2)
                assert not fourth.wait(0.05)
            release[2].set()
            futures[2].result(2)
            assert fourth.wait(2)
            queued.result(2)
        assert gate.stats()["limit"] == 1
        gate.shutdown()
