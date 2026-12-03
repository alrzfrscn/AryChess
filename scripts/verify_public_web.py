"""Self-contained public-web load & smoke verification script for Chess Master."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import ctypes
import ctypes.wintypes
import json
import math
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from typing import Any

import httpx
import uvicorn
import websockets

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from chess_master.bridge.asgi_app import create_asgi_app  # noqa: E402


def _process_rss_mb() -> float:
    """Return current process resident set size (MB) using OS-safe stdlib/ctypes."""
    if sys.platform == "win32":
        class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.wintypes.DWORD),
                ("PageFaultCount", ctypes.wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()

        get_mem_info = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if get_mem_info is None:
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            get_mem_info = psapi.GetProcessMemoryInfo

        get_mem_info.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            ctypes.wintypes.DWORD,
        ]
        get_mem_info.restype = ctypes.wintypes.BOOL
        if get_mem_info(handle, ctypes.byref(counters), counters.cb):
            return counters.WorkingSetSize / (1024.0 * 1024.0)
        return 0.0

    status_path = Path("/proc/self/status")
    if status_path.is_file():
        for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) / 1024.0

    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return usage / (1024.0 * 1024.0)
        return usage / 1024.0
    except Exception:
        return 0.0


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def _assert_security_headers(headers: httpx.Headers, context: str) -> None:
    assert headers.get("x-content-type-options") == "nosniff", (
        f"{context}: missing X-Content-Type-Options"
    )
    assert headers.get("x-frame-options") == "DENY", (
        f"{context}: missing X-Frame-Options"
    )
    assert headers.get("referrer-policy") == "no-referrer", (
        f"{context}: missing Referrer-Policy"
    )
    csp = headers.get("content-security-policy") or ""
    assert "default-src 'self'" in csp, f"{context}: missing CSP default-src"


def _bind_ephemeral_socket() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(512)
    sock.setblocking(False)
    port = int(sock.getsockname()[1])
    return sock, port


def _api_headers(session_id: str, client_id: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Chess-Session": session_id,
        "X-Chess-Client": client_id,
    }


async def _timed_request(
    client: httpx.AsyncClient,
    latencies_ms: list[float],
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    t0 = time.perf_counter()
    resp = await client.request(method, url, **kwargs)
    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    return resp


async def _run_checks(
    app: Any,
    base_url: str,
    ws_base: str,
) -> tuple[list[tuple[str, str]], list[float]]:
    results: list[tuple[str, str]] = []
    latencies_ms: list[float] = []

    limits = httpx.Limits(max_connections=300, max_keepalive_connections=120)
    async with httpx.AsyncClient(
        base_url=base_url, limits=limits, timeout=15.0
    ) as client:
        # Wait until Uvicorn has finished starting up
        for _ in range(50):
            try:
                probe = await client.get("/api/health")
                if probe.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)

        # 1. Health, HEAD /, and security headers
        r_health = await _timed_request(client, latencies_ms, "GET", "/api/health")
        assert r_health.status_code == 200, f"GET /api/health -> {r_health.status_code}"
        assert r_health.json() == {"ok": True, "status": "healthy"}
        _assert_security_headers(r_health.headers, "GET /api/health")

        r_head = await _timed_request(client, latencies_ms, "HEAD", "/")
        assert r_head.status_code == 200, f"HEAD / -> {r_head.status_code}"
        assert r_head.content == b""
        _assert_security_headers(r_head.headers, "HEAD /")
        results.append(("Health, HEAD / & security headers", "PASS"))

        # 2. stockfish-lite.wasm MIME check
        r_wasm = await _timed_request(
            client,
            latencies_ms,
            "GET",
            "/assets/vendor/stockfish/stockfish-lite.wasm",
        )
        assert r_wasm.status_code == 200, f"GET wasm -> {r_wasm.status_code}"
        assert r_wasm.headers.get("content-type") == "application/wasm", (
            f"Unexpected WASM Content-Type: {r_wasm.headers.get('content-type')}"
        )
        assert len(r_wasm.content) > 0
        results.append(("WASM static delivery (application/wasm)", "PASS"))

        # 3. Origin: null and forbidden method rejection
        r_origin = await _timed_request(
            client,
            latencies_ms,
            "POST",
            "/api/get_game_state",
            content='{"args":[],"kwargs":{}}',
            headers={**_api_headers("sec-s", "sec-c"), "Origin": "null"},
        )
        assert r_origin.status_code == 403
        assert r_origin.json()["error"]["code"] == "forbidden_origin"

        r_method = await _timed_request(
            client,
            latencies_ms,
            "POST",
            "/api/configure_engine_path",
            content='{"args":[],"kwargs":{}}',
            headers=_api_headers("sec-s", "sec-c"),
        )
        assert r_method.status_code == 403
        assert r_method.json()["error"]["code"] == "forbidden_method"
        results.append(("Origin: null & method allowlist rejection", "PASS"))

        # 4. 200 concurrent homepage boots -> zero active sessions
        async def _boot_one(idx: int) -> None:
            hdrs = _api_headers(f"boot-s-{idx}", f"boot-v-{idx}")
            r1 = await _timed_request(client, latencies_ms, "GET", "/api/info")
            r2 = await _timed_request(client, latencies_ms, "GET", "/api/samples")
            r3 = await _timed_request(client, latencies_ms, "GET", "/api/drills")
            r4 = await _timed_request(
                client, latencies_ms, "GET", "/api/openings/explore?moves=e2e4%20e7e5"
            )
            r5 = await _timed_request(
                client,
                latencies_ms,
                "POST",
                "/api/get_game_state",
                content='{"args":[],"kwargs":{}}',
                headers=hdrs,
            )
            r6 = await _timed_request(
                client,
                latencies_ms,
                "POST",
                "/api/list_archived_games",
                content='{"args":[],"kwargs":{}}',
                headers=hdrs,
            )
            for tag, resp in (
                ("info", r1),
                ("samples", r2),
                ("drills", r3),
                ("explore", r4),
                ("get_game_state", r5),
                ("list_archived_games", r6),
            ):
                assert resp.status_code == 200, (
                    f"boot {idx} {tag} status={resp.status_code}"
                )
                assert resp.json().get("ok") is True, f"boot {idx} {tag} not ok"

        await asyncio.gather(*(_boot_one(i) for i in range(200)))
        assert app.state.sessions.active_sessions == 0, (
            f"Expected 0 active sessions after 200 boots, got {app.state.sessions.active_sessions}"
        )
        results.append(
            ("200 concurrent homepage boots (active_sessions == 0)", "PASS")
        )

        # 5. 20 concurrent online rooms (40 WebSockets) + move broadcasts
        room_count = 20
        rooms_meta: list[tuple[str, dict[str, str], dict[str, str]]] = []
        for idx in range(room_count):
            w_hdrs = _api_headers(f"room-ws-w-{idx}", f"visitor-w-{idx}")
            b_hdrs = _api_headers(f"room-ws-b-{idx}", f"visitor-b-{idx}")
            r_create = await _timed_request(
                client,
                latencies_ms,
                "POST",
                "/api/create_room",
                content='{"args":[],"kwargs":{}}',
                headers=w_hdrs,
            )
            assert r_create.status_code == 200 and r_create.json()["ok"] is True
            room_id = r_create.json()["data"]["room"]["room_id"]

            r_join = await _timed_request(
                client,
                latencies_ms,
                "POST",
                "/api/join_room",
                content=json.dumps({"args": [room_id], "kwargs": {}}),
                headers=b_hdrs,
            )
            assert r_join.status_code == 200 and r_join.json()["ok"] is True
            rooms_meta.append((room_id, w_hdrs, b_hdrs))

        async with AsyncExitStack() as stack:
            ws_pairs: list[tuple[str, Any, Any]] = []
            for room_id, _, _ in rooms_meta:
                ws_w = await stack.enter_async_context(
                    websockets.connect(f"{ws_base}/ws/room/{room_id}")
                )
                hello_w = json.loads(await asyncio.wait_for(ws_w.recv(), timeout=5.0))
                assert hello_w == {"type": "connected", "room_id": room_id}

                ws_b = await stack.enter_async_context(
                    websockets.connect(f"{ws_base}/ws/room/{room_id}")
                )
                hello_b = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=5.0))
                assert hello_b == {"type": "connected", "room_id": room_id}
                ws_pairs.append((room_id, ws_w, ws_b))

            assert app.state.hub.connection_count == room_count * 2, (
                f"Expected {room_count * 2} connections, got {app.state.hub.connection_count}"
            )

            async def _play_and_verify(idx: int) -> None:
                room_id, w_hdrs, _ = rooms_meta[idx]
                _, _, ws_b = ws_pairs[idx]
                r_move = await _timed_request(
                    client,
                    latencies_ms,
                    "POST",
                    "/api/make_move",
                    content='{"args":["e2e4"],"kwargs":{}}',
                    headers=w_hdrs,
                )
                assert r_move.status_code == 200
                move_payload = r_move.json()
                assert move_payload["ok"] is True
                expected_rev = move_payload["data"]["revision"]

                raw = await asyncio.wait_for(ws_b.recv(), timeout=5.0)
                msg = json.loads(raw)
                assert msg == {
                    "type": "room_update",
                    "room_id": room_id,
                    "revision": expected_rev,
                    "room_status": "active",
                }, f"Room {room_id} got unexpected WS payload: {msg}"

            await asyncio.gather(*(_play_and_verify(i) for i in range(room_count)))

        # Wait briefly for all 40 disconnects to propagate on the server loop
        for _ in range(40):
            if app.state.hub.connection_count == 0:
                break
            await asyncio.sleep(0.05)
        assert app.state.hub.connection_count == 0, (
            f"Expected 0 hub connections after close, got {app.state.hub.connection_count}"
        )
        results.append(
            ("20 concurrent rooms / 40 WebSockets (hub.connection_count == 0)", "PASS")
        )

    return results, latencies_ms


def main() -> int:
    t_start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="chess-master-verify-") as tmpdir:
        tmp_db = Path(tmpdir) / "verify.db"
        app = create_asgi_app(public_web=True, db_path=tmp_db, rate_limit=False)
        sock, port = _bind_ephemeral_socket()

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            workers=1,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run,
            kwargs={"sockets": [sock]},
            daemon=True,
        )
        thread.start()

        try:
            deadline = time.monotonic() + 10.0
            while not server.started and time.monotonic() < deadline:
                if not thread.is_alive():
                    raise RuntimeError("Uvicorn server thread exited prematurely")
                time.sleep(0.02)
            if not server.started:
                raise TimeoutError("Timed out waiting for Uvicorn server startup")

            base_url = f"http://127.0.0.1:{port}"
            ws_base = f"ws://127.0.0.1:{port}"
            results, latencies_ms = asyncio.run(_run_checks(app, base_url, ws_base))
        finally:
            server.should_exit = True
            thread.join(timeout=10.0)
            sock.close()

    elapsed_s = time.perf_counter() - t_start
    p50_ms = _percentile(latencies_ms, 50)
    p95_ms = _percentile(latencies_ms, 95)
    rss_mb = _process_rss_mb()

    print("=== Chess Master Public-Web Verification ===")
    for label, status in results:
        print(f"[{status}] {label}")
    print(f"Total HTTP requests: {len(latencies_ms)}")
    print(f"HTTP latency p50: {p50_ms:.2f} ms | p95: {p95_ms:.2f} ms")
    print(f"Process RSS memory: {rss_mb:.2f} MB")
    print(f"Elapsed time: {elapsed_s:.2f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
