"""Phase 4 tests: async Starlette ASGI app, RoomHub WebSockets, zero-session boot, and security."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chess_master import app as app_module
from chess_master.bridge import api as api_module
from chess_master.bridge import sessions as sessions_module
from chess_master.bridge.asgi_app import (
    RateLimitMiddleware,
    create_asgi_app,
    create_public_app,
)
from chess_master.bridge.ws_hub import RoomHub
from chess_master.paths import WEB_ROOT


def _headers(session: str, client: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Chess-Session": session,
        "X-Chess-Client": client,
    }


def _post(
    client: TestClient,
    method: str,
    *args: Any,
    session: str,
    visitor: str,
    **kwargs: Any,
) -> tuple[int, dict[str, Any]]:
    resp = client.post(
        f"/api/{method}",
        content=json.dumps({"args": list(args), "kwargs": kwargs}),
        headers=_headers(session, visitor),
    )
    return resp.status_code, resp.json()


def _assert_security_headers(headers: Any) -> None:
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("x-frame-options") == "DENY"
    assert headers.get("referrer-policy") == "no-referrer"
    csp = headers.get("content-security-policy") or ""
    assert "default-src 'self'" in csp
    assert "'wasm-unsafe-eval'" in csp
    assert "worker-src 'self' blob:" in csp
    assert "img-src 'self' data: blob:" in csp
    assert "connect-src 'self' ws: wss:" in csp
    assert "frame-ancestors 'none'" in csp


# -- 1. Zero-session homepage boot ---------------------------------------


def test_zero_session_homepage_boot(tmp_path: Path, monkeypatch) -> None:
    def fail_stockfish(*args, **kwargs):
        raise AssertionError("StockfishManager must not be created in public_web mode")

    monkeypatch.setattr(api_module, "StockfishManager", fail_stockfish, raising=False)
    monkeypatch.setattr(sessions_module, "StockfishManager", fail_stockfish)

    app = create_asgi_app(
        public_web=True,
        db_path=tmp_path / "boot.db",
        web_root=WEB_ROOT,
    )
    with TestClient(app) as client:
        sessions = app.state.sessions
        assert sessions.active_sessions == 0

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json() == {"ok": True, "status": "healthy"}
        _assert_security_headers(r_health.headers)

        r_head_health = client.head("/api/health")
        assert r_head_health.status_code == 200
        assert r_head_health.content == b""

        r_head_root = client.head("/")
        assert r_head_root.status_code == 200
        assert "text/html" in (r_head_root.headers.get("content-type") or "")
        assert r_head_root.headers.get("cache-control") == "no-cache"
        assert r_head_root.content == b""
        _assert_security_headers(r_head_root.headers)

        r_info = client.get("/api/info")
        assert r_info.status_code == 200
        info = r_info.json()
        assert info["ok"] is True
        caps = info["data"]["capabilities"]
        assert caps["public_web"] is True
        assert caps["server_engine"] is False
        assert caps["room_websocket"] is True
        assert caps["stateless_get"] is True
        assert "path" not in info["data"]["archive"]["db_info"]
        assert "path" not in info["data"]["engine"]

        r_samples = client.get("/api/samples")
        assert r_samples.status_code == 200
        assert r_samples.json()["ok"] is True
        assert len(r_samples.json()["data"]["samples"]) >= 4

        r_drills = client.get("/api/drills")
        assert r_drills.status_code == 200
        assert r_drills.json()["ok"] is True
        assert r_drills.json()["data"]["count"] >= 1

        r_explore = client.get("/api/openings/explore?moves=e2e4%20e7e5")
        assert r_explore.status_code == 200
        explore_data = r_explore.json()["data"]
        assert explore_data["in_book"] is True
        assert explore_data["continuations"]

        r_explore_comma = client.get("/api/openings/explore?moves=e2e4,e7e5")
        assert r_explore_comma.status_code == 200
        assert r_explore_comma.json()["data"]["current"] == explore_data["current"]

        r_search = client.get("/api/openings/search?q=najdorf&eco=B90&limit=5")
        assert r_search.status_code == 200
        assert r_search.json()["data"]["count"] > 0

        status, state_resp = _post(
            client, "get_game_state", session="boot-tab-1", visitor="boot-visitor-1"
        )
        assert status == 200
        assert state_resp["ok"] is True
        state = state_resp["data"]
        assert state["mode"] == "pass_play"
        assert state["total_plies"] == 0
        assert state["room"] is None
        assert state["engine"]["available"] is False
        assert state["evaluation"]["enabled"] is False

        status, opts_resp = _post(
            client,
            "set_analysis_options",
            {"enabled": True, "arrows": False, "depth": 12, "multipv": 2},
            session="boot-tab-1",
            visitor="boot-visitor-1",
        )
        assert status == 200
        assert opts_resp["ok"] is True
        assert opts_resp["data"]["options"]["depth"] == 12

        status, archive_resp = _post(
            client,
            "list_archived_games",
            session="boot-tab-1",
            visitor="boot-visitor-1",
        )
        assert status == 200
        assert archive_resp["ok"] is True
        assert archive_resp["data"]["total"] == 0
        assert "path" not in archive_resp["data"]["db_info"]

        # Full homepage boot leaves zero active sessions in SessionManager!
        assert sessions.active_sessions == 0
        assert app.state.hub.connection_count == 0


def test_stateless_archive_mutations_keep_zero_sessions(tmp_path: Path) -> None:
    app = create_asgi_app(
        public_web=True, db_path=tmp_path / "stateless-archive.db"
    )
    with TestClient(app) as client:
        # First create and save a game on session s1, then check from fresh session s2.
        st, _ = _post(client, "make_move", "e4", session="s1", visitor="alice-1")
        assert st == 200
        st, saved = _post(client, "save_current_game", session="s1", visitor="alice-1")
        assert st == 200 and saved["data"]["saved"] is True
        gid = saved["data"]["game"]["game_id"]

        before_count = app.state.sessions.active_sessions
        assert before_count == 1

        # Fresh tab s2 exports, deletes, and clears without allocating a session.
        st, exported = _post(
            client, "export_archive_pgn", session="s2", visitor="alice-1"
        )
        assert st == 200 and exported["data"]["count"] == 1
        assert app.state.sessions.active_sessions == 1

        st, deleted = _post(
            client, "delete_archived_game", gid, session="s2", visitor="alice-1"
        )
        assert st == 200 and deleted["data"]["deleted"] is True
        assert app.state.sessions.active_sessions == 1

        st, cleared = _post(
            client, "clear_game_archive", session="s2", visitor="alice-1"
        )
        assert st == 200 and cleared["data"]["deleted"] == 0
        assert app.state.sessions.active_sessions == 1


# -- 2. Lazy session creation --------------------------------------------


def test_lazy_session_creation_on_first_mutating_call(tmp_path: Path) -> None:
    app = create_asgi_app(public_web=True, db_path=tmp_path / "lazy.db")
    with TestClient(app) as client:
        sessions = app.state.sessions
        assert sessions.active_sessions == 0
        assert sessions.peek("tab-lazy", "visitor-lazy") is None

        status, moved = _post(
            client, "make_move", "e2e4", session="tab-lazy", visitor="visitor-lazy"
        )
        assert status == 200
        assert moved["ok"] is True
        assert moved["data"]["total_plies"] == 1
        assert moved["data"]["moves"][0]["san"] == "e4"
        assert sessions.active_sessions == 1

        live_api = sessions.peek("tab-lazy", "visitor-lazy")
        assert live_api is not None

        status, state = _post(
            client, "get_game_state", session="tab-lazy", visitor="visitor-lazy"
        )
        assert status == 200
        assert state["data"]["total_plies"] == 1
        assert state["data"]["game_id"] == moved["data"]["game_id"]
        assert sessions.active_sessions == 1


# -- 3. Security, headers, static MIME, and ETag/304 ---------------------


def test_security_allowlist_headers_and_static_caching(tmp_path: Path) -> None:
    app = create_asgi_app(public_web=True, db_path=tmp_path / "sec.db")
    with TestClient(app) as client:
        # Disallowed methods in public_web=True
        for blocked in ("configure_engine_path", "start_game_review", "cancel_game_review"):
            st, payload = _post(client, blocked, session="t1", visitor="v1")
            assert st == 403
            assert payload["ok"] is False
            _assert_security_headers(
                client.post(
                    f"/api/{blocked}",
                    content='{"args":[]}',
                    headers=_headers("t1", "v1"),
                ).headers
            )

        for unknown in ("_shutdown", "_detach", "does_not_exist"):
            st, payload = _post(client, unknown, session="t1", visitor="v1")
            assert st == 404
            assert payload["ok"] is False

        # Reject "local" client
        for bad_client in ("local", "LOCAL"):
            st, payload = _post(
                client, "get_game_state", session="t1", visitor=bad_client
            )
            assert st == 400
            assert payload["error"]["code"] == "invalid_client"

            r_health = client.get("/api/health", headers={"X-Chess-Client": bad_client})
            assert r_health.status_code == 400
            assert r_health.json()["error"]["code"] == "invalid_client"

        # Headerless POST rejected
        r_no_headers = client.post(
            "/api/get_game_state",
            content='{"args":[],"kwargs":{}}',
            headers={"Content-Type": "application/json"},
        )
        assert r_no_headers.status_code == 400
        assert r_no_headers.json()["error"]["code"] == "invalid_session"

        # Origin: null and cross-site Origin rejected
        for bad_origin in ("null", "NULL", "http://evil.example", "https://testserver.evil.com"):
            r_origin = client.post(
                "/api/get_game_state",
                content='{"args":[],"kwargs":{}}',
                headers={**_headers("t1", "v1"), "Origin": bad_origin},
            )
            assert r_origin.status_code == 403
            assert r_origin.json()["error"]["code"] == "forbidden_origin"
            _assert_security_headers(r_origin.headers)

        # Sec-Fetch-Site: cross-site rejected
        r_sfs = client.post(
            "/api/get_game_state",
            content='{"args":[],"kwargs":{}}',
            headers={**_headers("t1", "v1"), "Sec-Fetch-Site": "cross-site"},
        )
        assert r_sfs.status_code == 403
        assert r_sfs.json()["error"]["code"] == "forbidden_origin"

        # Non-JSON Content-Type rejected
        r_ct = client.post(
            "/api/get_game_state",
            content='{"args":[]}',
            headers={"Content-Type": "text/plain", "X-Chess-Session": "t1", "X-Chess-Client": "v1"},
        )
        assert r_ct.status_code == 400
        assert r_ct.json()["error"]["code"] == "invalid_request"

        # NaN / Infinity / -Infinity rejected
        for bad_json in (b'{"args":[NaN]}', b'{"args":[Infinity]}', b'{"args":[-Infinity]}'):
            r_nan = client.post(
                "/api/get_game_state",
                content=bad_json,
                headers=_headers("t1", "v1"),
            )
            assert r_nan.status_code == 400
            assert r_nan.json()["error"]["code"] == "invalid_json"

        # Max body size enforcement (256 KiB normal vs 2 MiB review confirm/complete)
        oversized_normal = json.dumps({"args": ["x" * (260 * 1024)], "kwargs": {}})
        r_big = client.post(
            "/api/load_pgn",
            content=oversized_normal,
            headers=_headers("t1", "v1"),
        )
        assert r_big.status_code == 413
        assert r_big.json()["error"]["code"] == "payload_too_large"

        # Over 256 KiB (300 KiB) passes size gate on complete_client_review (fails validation, not 413)
        assert app.state.sessions.active_sessions == 0
        too_large_review = json.dumps({"args": ["standard", {"0": {"depth": 10}}], "kwargs": {"pad": "x" * (2 * 1024 * 1024 + 100)}})
        r_too_big_review = client.post(
            "/api/complete_client_review",
            content=too_large_review,
            headers=_headers("t1", "v1"),
        )
        assert r_too_big_review.status_code == 413
        assert app.state.sessions.active_sessions == 0

        medium_review = json.dumps({"args": ["standard", {"0": {"depth": 10}}], "kwargs": {"pad": "x" * (300 * 1024)}})
        r_med = client.post(
            "/api/complete_client_review",
            content=medium_review,
            headers=_headers("t1", "v1"),
        )
        assert r_med.status_code != 413

        # Static WASM MIME type, Cache-Control, ETag, and 304 Not Modified
        r_wasm = client.get("/assets/vendor/stockfish/stockfish-lite.wasm")
        assert r_wasm.status_code == 200
        assert r_wasm.headers.get("content-type") == "application/wasm"
        assert r_wasm.headers.get("cache-control") == "public, max-age=604800"
        etag = r_wasm.headers.get("etag")
        assert etag
        _assert_security_headers(r_wasm.headers)

        r_304 = client.get(
            "/assets/vendor/stockfish/stockfish-lite.wasm",
            headers={"If-None-Match": etag},
        )
        assert r_304.status_code == 304
        assert r_304.content == b""
        _assert_security_headers(r_304.headers)

        # Static JS/CSS/HTML caching and MIME types
        r_js = client.get("/assets/js/api.js")
        assert r_js.status_code == 200
        assert "javascript" in (r_js.headers.get("content-type") or "")
        assert r_js.headers.get("cache-control") == "no-cache"

        r_font = client.get("/assets/fonts/FiraCode-Regular.woff2")
        assert r_font.status_code == 200
        assert r_font.headers.get("content-type") == "font/woff2"
        assert r_font.headers.get("cache-control") == "public, max-age=604800"

        # Path traversal blocked
        r_trav = client.get("/%2e%2e/pyproject.toml")
        assert r_trav.status_code in (403, 404)


# -- 4. WebSocket RoomHub tests ------------------------------------------


def test_websocket_room_hub_broadcasts_and_rejects(tmp_path: Path) -> None:
    app = create_asgi_app(public_web=True, db_path=tmp_path / "ws.db")
    with TestClient(app) as client:
        # Create room as White (alice)
        st, created = _post(
            client, "create_room", session="s-alice", visitor="alice-id"
        )
        assert st == 200 and created["ok"] is True
        room_id = created["data"]["room"]["room_id"]

        # Unknown room closes cleanly with 4404
        with client.websocket_connect("/ws/room/unknown99") as bad_ws:
            frame = bad_ws.receive()
            assert frame["type"] == "websocket.close"
            assert frame["code"] == 4404

        # Cross-origin / null / cross-site WebSocket upgrade rejected
        for ws_headers in (
            {"Origin": "http://evil.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(
                    f"/ws/room/{room_id}", headers=ws_headers
                ):
                    pass

        with client.websocket_connect(f"/ws/room/{room_id}") as ws_white:
            hello_w = ws_white.receive_json()
            assert hello_w == {"type": "connected", "room_id": room_id}

            # Ping/pong works
            ws_white.send_text("ping")
            assert ws_white.receive_text() == "pong"
            ws_white.send_json({"type": "ping"})
            assert ws_white.receive_json() == {"type": "pong"}

            # Black joins -> White receives immediate room_update
            st, joined = _post(
                client, "join_room", room_id, session="s-bob", visitor="bob-id"
            )
            assert st == 200 and joined["data"]["room"]["seat"] == "black"
            join_msg = ws_white.receive_json()
            assert join_msg["type"] == "room_update"
            assert join_msg["room_id"] == room_id
            assert join_msg["room_status"] == "active"

            with client.websocket_connect(f"/ws/room/{room_id}") as ws_black:
                hello_b = ws_black.receive_json()
                assert hello_b == {"type": "connected", "room_id": room_id}
                assert app.state.hub.room_connection_count(room_id) == 2

                # White plays e2e4 -> Black immediately receives room_update
                st, moved = _post(
                    client, "make_move", "e2e4", session="s-alice", visitor="alice-id"
                )
                assert st == 200 and moved["data"]["total_plies"] == 1
                msg_b = ws_black.receive_json()
                msg_w = ws_white.receive_json()
                assert msg_b == {
                    "type": "room_update",
                    "room_id": room_id,
                    "revision": moved["data"]["revision"],
                    "room_status": "active",
                }
                assert msg_w == msg_b

                # Draw offer broadcasts immediately
                st, offered = _post(
                    client,
                    "offer_or_accept_draw",
                    "offer",
                    session="s-alice",
                    visitor="alice-id",
                )
                assert st == 200
                draw_msg = ws_black.receive_json()
                assert ws_white.receive_json() == draw_msg
                assert draw_msg["type"] == "room_update"
                assert draw_msg["revision"] == offered["data"]["revision"]
                assert draw_msg["room_status"] == "active"

                # Resign broadcasts immediately with room_status == "finished"
                st, resigned = _post(
                    client, "resign_game", session="s-bob", visitor="bob-id"
                )
                assert st == 200 and resigned["data"]["room"]["status"] == "finished"
                resign_msg = ws_white.receive_json()
                assert ws_black.receive_json() == resign_msg
                assert resign_msg["room_status"] == "finished"
                assert resign_msg["revision"] == resigned["data"]["revision"]

                # Rematch broadcasts immediately with room_status == "active"
                st, rematch = _post(
                    client, "rematch_room", session="s-alice", visitor="alice-id"
                )
                assert st == 200 and rematch["data"]["room"]["status"] == "active"
                rematch_msg = ws_black.receive_json()
                assert ws_white.receive_json() == rematch_msg
                assert rematch_msg["room_status"] == "active"
                assert rematch_msg["revision"] == rematch["data"]["revision"]

        # Disconnecting cleaned up subscriptions
        assert app.state.hub.room_connection_count(room_id) == 0
        assert app.state.hub.connection_count == 0


def test_websocket_broadcasts_on_clock_timeout(tmp_path: Path) -> None:
    app = create_asgi_app(public_web=True, db_path=tmp_path / "timeout-ws.db")
    with TestClient(app) as client:
        st, created = _post(
            client,
            "create_room",
            {"time_control": {"initial_ms": 40, "increment_ms": 0}},
            session="s-w",
            visitor="w-id",
        )
        assert st == 200
        room_id = created["data"]["room"]["room_id"]
        st, _ = _post(client, "join_room", room_id, session="s-b", visitor="b-id")
        assert st == 200

        with client.websocket_connect(f"/ws/room/{room_id}") as ws_black:
            assert ws_black.receive_json()["type"] == "connected"
            time.sleep(0.08)
            st, polled = _post(
                client, "get_game_state", session="s-w", visitor="w-id"
            )
            assert st == 200
            assert polled["data"]["status"]["state"] == "timeout"
            assert polled["data"]["room"]["status"] == "finished"

            msg = ws_black.receive_json()
            assert msg == {
                "type": "room_update",
                "room_id": room_id,
                "revision": polled["data"]["revision"],
                "room_status": "finished",
            }


def test_room_hub_removes_dead_sockets_and_closes_all() -> None:
    class HealthySocket:
        def __init__(self) -> None:
            self.messages: list[str] = []
            self.closed = False

        async def send_text(self, text: str) -> None:
            self.messages.append(text)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed = True

    class DeadSocket:
        async def send_text(self, text: str) -> None:
            raise ConnectionResetError("gone")

        async def close(self, code: int = 1000, reason: str = "") -> None:
            raise RuntimeError("already closed")

    async def scenario() -> None:
        hub = RoomHub()
        healthy = HealthySocket()
        dead = DeadSocket()
        hub.connect("abcd1234", healthy)
        hub.connect("abcd1234", dead)
        assert hub.connection_count == 2
        assert hub.room_connection_count("abcd1234") == 2

        sent = await hub.broadcast("abcd1234", {"type": "room_update"})
        assert sent == 1
        assert len(healthy.messages) == 1
        assert hub.connection_count == 1
        assert hub.room_connection_count("abcd1234") == 1

        closed = await hub.close_all()
        assert closed == 1
        assert healthy.closed is True
        assert hub.connection_count == 0

    asyncio.run(scenario())


def test_create_public_app_reads_env_and_cli_public_web(
    tmp_path: Path, monkeypatch
) -> None:
    db_file = tmp_path / "env-public.db"
    monkeypatch.setenv("CHESS_MASTER_PUBLIC", "1")
    monkeypatch.setenv("CHESS_MASTER_MAX_SESSIONS", "333")
    monkeypatch.setenv("CHESS_MASTER_MAX_ROOMS", "444")
    monkeypatch.setenv("CHESS_MASTER_DB_PATH", str(db_file))

    app = create_public_app()
    with TestClient(app) as client:
        assert app.state.public_web is True
        assert app.state.sessions._max_sessions == 333
        assert app.state.rooms._max_rooms == 444
        assert app.state.store.path == db_file
        assert client.get("/api/health").json() == {"ok": True, "status": "healthy"}

    seen: dict[str, Any] = {}

    def fake_run_server(
        port=8765, *, host="127.0.0.1", engine_path=None, public_web=False
    ) -> int:
        seen.update(
            port=port,
            host=host,
            engine_path=engine_path,
            public_web=public_web,
        )
        return 0

    monkeypatch.delenv("CHESS_MASTER_PUBLIC", raising=False)
    monkeypatch.setattr(app_module, "run_server", fake_run_server)
    assert app_module.main(["--serve", "--public-web", "--port", "8080"]) == 0
    assert seen == {
        "port": 8080,
        "host": "127.0.0.1",
        "engine_path": None,
        "public_web": True,
    }


def test_asgi_dev_mode_allows_health_info_and_zero_session_boot(tmp_path: Path) -> None:
    app = create_asgi_app(
        public_web=False, db_path=tmp_path / "dev.db", max_games_per_client=None
    )
    with TestClient(app) as client:
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        health_data = r_health.json()
        assert health_data["ok"] is True
        assert health_data["data"]["capabilities"]["server_engine"] is True
        assert health_data["data"]["capabilities"]["room_websocket"] is True
        assert health_data["data"]["capabilities"]["stateless_get"] is True

        r_state = client.post(
            "/api/get_game_state",
            content='{"args":[],"kwargs":{}}',
            headers={"Content-Type": "application/json"},
        )
        assert r_state.status_code == 200
        assert r_state.json()["ok"] is True
        assert app.state.sessions.active_sessions == 0


# -- 5. Per-IP rate limiting -----------------------------------------------


def test_rate_limiter_enforces_limits_and_toggles(
    tmp_path: Path, monkeypatch
) -> None:
    app = create_asgi_app(public_web=True, db_path=tmp_path / "rl.db")
    assert app.state.rate_limit_enabled is True
    with TestClient(app) as client:
        # Expensive RPC limit: 20/min on load_pgn; 21st returns 429 rate_limited.
        for idx in range(20):
            resp = client.post(
                "/api/load_pgn",
                content='{"args":["1. e4 e5"],"kwargs":{}}',
                headers=_headers(f"rl-s-{idx}", "rl-v"),
            )
            assert resp.status_code == 200

        blocked = client.post(
            "/api/load_pgn",
            content='{"args":["1. e4 e5"],"kwargs":{}}',
            headers=_headers("rl-s-20", "rl-v"),
        )
        assert blocked.status_code == 429
        assert blocked.json() == {
            "ok": False,
            "data": None,
            "error": {
                "code": "rate_limited",
                "message": "Too many requests. Please slow down.",
            },
        }
        retry_after = int(blocked.headers.get("retry-after") or "0")
        assert retry_after >= 1
        assert blocked.headers.get("cache-control") == "no-store"
        _assert_security_headers(blocked.headers)

        # General POST /api/* limit: 20 tokens already spent above, 100 more pass, 121st -> 429.
        for _ in range(100):
            ok_resp = client.post(
                "/api/get_game_state",
                content='{"args":[],"kwargs":{}}',
                headers=_headers("rl-gen", "rl-v"),
            )
            assert ok_resp.status_code == 200

        general_blocked = client.post(
            "/api/get_game_state",
            content='{"args":[],"kwargs":{}}',
            headers=_headers("rl-gen", "rl-v"),
        )
        assert general_blocked.status_code == 429
        assert general_blocked.json()["error"]["code"] == "rate_limited"

        # Stateless GET endpoints remain unaffected by POST rate limit.
        assert client.get("/api/health").status_code == 200

    # Explicit rate_limit=False disables middleware
    unthrottled = create_asgi_app(
        public_web=True, db_path=tmp_path / "rl-off.db", rate_limit=False
    )
    assert unthrottled.state.rate_limit_enabled is False
    with TestClient(unthrottled) as client:
        for idx in range(25):
            r = client.post(
                "/api/load_pgn",
                content='{"args":["1. e4 e5"],"kwargs":{}}',
                headers=_headers(f"off-{idx}", "off-v"),
            )
            assert r.status_code == 200

    # CHESS_MASTER_RATE_LIMIT=0 disables rate limiting in create_public_app()
    monkeypatch.setenv("CHESS_MASTER_PUBLIC", "1")
    monkeypatch.setenv("CHESS_MASTER_DB_PATH", str(tmp_path / "rl-env.db"))
    monkeypatch.setenv("CHESS_MASTER_RATE_LIMIT", "0")
    env_off = create_public_app()
    assert env_off.state.rate_limit_enabled is False

    # Bounded LRU key cap prevents unbounded memory growth
    async def dummy_app(scope, receive, send):
        return None

    limiter = RateLimitMiddleware(dummy_app, max_clients=3)
    for i in range(10):
        assert limiter._consume(f"10.0.0.{i}", "get_game_state", 100.0) is None
    assert len(limiter._buckets) == 3
    assert list(limiter._buckets.keys()) == ["10.0.0.7", "10.0.0.8", "10.0.0.9"]


def test_archive_count_and_stateless_boot_caches(tmp_path: Path) -> None:
    app = create_asgi_app(
        public_web=True, db_path=tmp_path / "boot-cache.db", rate_limit=False
    )
    with TestClient(app) as client:
        r_bad = client.get("/api/archive/count", headers={"X-Chess-Client": "local"})
        assert r_bad.status_code == 400
        assert r_bad.json()["error"]["code"] == "invalid_client"

        r_count = client.get("/api/archive/count", headers={"X-Chess-Client": "v-cache-1"})
        assert r_count.status_code == 200
        assert r_count.json() == {"ok": True, "data": {"total": 0}, "error": None}

        # Empty-move explorer hits pre-serialized start payload
        r_start = client.get("/api/openings/explore")
        assert r_start.status_code == 200
        assert r_start.json()["data"]["in_book"] is True

        # Stateless initial game state stamps distinct game_id & token.game_id
        st1, s1 = _post(client, "get_game_state", session="c-tab-1", visitor="v-cache-1")
        st2, s2 = _post(client, "get_game_state", session="c-tab-2", visitor="v-cache-1")
        assert st1 == 200 and st2 == 200
        gid1 = s1["data"]["game_id"]
        gid2 = s2["data"]["game_id"]
        assert gid1 != gid2
        assert s1["data"]["evaluation"]["token"]["game_id"] == gid1
        assert s2["data"]["evaluation"]["token"]["game_id"] == gid2
        assert app.state.sessions.active_sessions == 0

        # Save a game and verify /api/archive/count reflects it
        _post(client, "make_move", "e4", session="c-tab-1", visitor="v-cache-1")
        _post(client, "save_current_game", session="c-tab-1", visitor="v-cache-1")
        r_count_after = client.get(
            "/api/archive/count", headers={"X-Chess-Client": "v-cache-1"}
        )
        assert r_count_after.status_code == 200
        assert r_count_after.json()["data"]["total"] == 1
