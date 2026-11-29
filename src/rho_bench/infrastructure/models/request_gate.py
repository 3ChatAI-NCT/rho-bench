"""Local cross-process model request semaphore. Socket lifetime owns the permit."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import secrets
import socket
import socketserver
import threading
import time
from rho_bench.common import write


@contextmanager
def model_request_slot():
    address = os.environ.get("RHO_BENCH_MODEL_GATE")
    if not address:
        yield
        return
    host, port = address.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=10) as connection:
        connection.settimeout(None)
        connection.sendall(b"acquire\n")
        with connection.makefile("rb") as stream:
            if stream.readline() != b"granted\n":
                raise RuntimeError("Model concurrency gate closed without granting a slot")
            try:
                yield
            finally:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


def resize_gate(state_file, new_limit, timeout=10):
    state = json.loads(Path(state_file).read_text())
    host, port = state["address"].rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=timeout) as connection:
        connection.sendall(f"resize {state['admin_token']} {new_limit}\n".encode())
        response = json.loads(connection.makefile("rb").readline())
    if not response.get("ok"):
        raise RuntimeError("Model gate resize failed: " + response.get("error", "unknown error"))
    state["limit"] = new_limit
    write(state_file, state)
    return response


class ResizableSemaphore:
    """A lower capacity creates permit debt; in-flight owners finish normally."""

    def __init__(self, capacity):
        self.available = capacity
        self.condition = threading.Condition()

    def acquire(self, blocking=True, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.condition:
            while self.available <= 0:
                if not blocking:
                    return False
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self.condition.wait(remaining)
            self.available -= 1
            return True

    def release(self):
        with self.condition:
            self.available += 1
            self.condition.notify_all()

    def resize_by(self, delta):
        with self.condition:
            self.available += delta
            self.condition.notify_all()


class Gate(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, limit, port=0, inherited_reservations=0, reservation_seconds=1260):
        if not 1 <= limit <= 400 or not 0 <= inherited_reservations <= limit:
            raise ValueError("Invalid model request capacity")
        self.permits = ResizableSemaphore(limit - inherited_reservations)
        self.token = secrets.token_hex(24)
        self.inherited_reservations = inherited_reservations
        self.reservation_deadline = time.time() + reservation_seconds if inherited_reservations else None
        self.limit, self.active, self.peak, self.waiting = limit, 0, 0, 0
        self.mutex = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        if inherited_reservations:
            timer = threading.Timer(reservation_seconds, self.release_inherited)
            timer.daemon = True
            timer.start()

    def release_inherited(self):
        with self.mutex:
            count = self.inherited_reservations
            self.inherited_reservations = 0
        for _ in range(count):
            self.permits.release()

    def stats(self):
        with self.mutex:
            return dict(
                limit=self.limit,
                active=self.active,
                peak=self.peak,
                waiting=self.waiting,
                inherited_reservations=self.inherited_reservations,
                reservation_deadline=self.reservation_deadline,
            )

    def resize(self, token, new_limit):
        if token != self.token:
            raise ValueError("Invalid gate administration token")
        if type(new_limit) is not int or not 1 <= new_limit <= 400:
            raise ValueError("Gate capacity must be 1..400")
        with self.mutex:
            delta = new_limit - self.limit
            self.permits.resize_by(delta)
            self.limit = new_limit
            return dict(ok=True, limit=self.limit, active=self.active, peak=self.peak, waiting=self.waiting)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        command = self.rfile.readline(256)
        if command == b"status\n":
            self.wfile.write(json.dumps(self.server.stats()).encode() + b"\n")
            return
        if command.startswith(b"resize "):
            try:
                _, token, limit = command.decode().strip().split()
                result = self.server.resize(token, int(limit))
            except Exception as error:
                result = {"ok": False, "error": str(error)}
            self.wfile.write(json.dumps(result).encode() + b"\n")
            return
        if command != b"acquire\n":
            return
        with self.server.mutex:
            self.server.waiting += 1
        queued = True
        try:
            while not self.server.permits.acquire(timeout=0.2):
                if select.select([self.request], [], [], 0)[0] and not self.request.recv(1, socket.MSG_PEEK):
                    return
            with self.server.mutex:
                self.server.waiting -= 1
                queued = False
                self.server.active += 1
                self.server.peak = max(self.server.peak, self.server.active)
            try:
                self.wfile.write(b"granted\n")
                self.wfile.flush()
                self.rfile.read(1)  # EOF releases on success, error, cancellation or process death.
            finally:
                with self.server.mutex:
                    self.server.active -= 1
                self.server.permits.release()
        finally:
            if queued:
                with self.server.mutex:
                    self.server.waiting -= 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--inherited-reservations", type=int, default=0)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.limit <= 400:
        parser.error("limit must be 1..400")
    with Gate(args.limit, args.port, args.inherited_reservations) as server:
        write(
            args.state,
            {
                "pid": os.getpid(),
                "address": f"127.0.0.1:{server.server_address[1]}",
                "limit": args.limit,
                "admin_token": server.token,
            },
        )
        server.serve_forever()
