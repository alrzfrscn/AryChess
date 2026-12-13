"""Security hardening, public-web isolation, quotas, and HTTP/SSE safety tests."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from arychess.bridge import api as api_module
from arychess.bridge import sessions as sessions_module
from arychess.bridge import web_server as web_server_module
from arychess.bridge.api import AryChessApi, DEFAULT_PUBLIC_MAX_GAMES
from arychess.bridge.rooms import RoomManager
from arychess.bridge.sessions import SessionManager
from arychess.bridge.web_server import WebAppServer
from arychess.engine.pgn_io import MAX_PGN_BYTES
from arychess.paths import WEB_ROOT
from arychess.storage.db import GameStore


def _post_raw(
    server: WebAppServer,
    method: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    raw_body = (
        body
        if body is not None
        else json.dumps({"args": [], "kwargs": {}}).encode("utf-8")
    )
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    request = urllib.request.Request(
        f"{server.url}api/{method}", data=raw_body, method="POST", headers=req_headers
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _post_json(
    server: WebAppServer,
    method: str,
    *args,
    session: str,
    client: str,
    **kwargs,
) -> dict:
    status, payload = _post_raw(
        server,
        method,
        body=json.dumps({"args": list(args), "kwargs": kwargs}).encode("utf-8"),
        headers={"X-Chess-Session": session, "X-Chess-Client": client},
    )
    assert status == 200
    return payload


def _get_json(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _read_sse_event(response) -> tuple[str | None, dict]:
    event_name = None
    data_line = None
    while True:
        raw = response.readline()
        if not raw:
            if data_line is not None:
                return event_name, json.loads(data_line)
            raise EOFError("SSE stream closed")
        line = raw.decode("utf-8").rstrip("\r\n")
        if line == "" and data_line is not None:
            return event_name, json.loads(data_line)
        if line.startswith("event: "):
            event_name = line[len("event: ") :]
        elif line.startswith("data: "):
            data_line = line[len("data: ") :]


def test_shared_game_visitor_never_sees_client_id_or_overwrites_owner_http(
    tmp_path: Path,
) -> None:
    store = GameStore(tmp_path / "public.db")
    template = AryChessApi(store=store, public_web=True)
    server = WebAppServer(
        WEB_ROOT, template, port=0, expose_api=True, public_web=True
    )
    server.start()
    try:
        assert _post_json(
            server, "new_game", "pass_play", session="s-alice", client="alice-id"
        )["ok"] is True
        assert _post_json(
            server, "make_move", "e4", session="s-alice", client="alice-id"
        )["ok"] is True
        assert _post_json(
            server, "make_move", "e5", session="s-alice", client="alice-id"
        )["ok"] is True
        alice_saved = _post_json(
            server, "save_current_game", session="s-alice", client="alice-id"
        )["data"]
        assert alice_saved["saved"] is True
        assert "client_id" not in alice_saved["game"]
        game_id = alice_saved["game"]["game_id"]
        owner_before = store.get_game(game_id)
        assert owner_before is not None

        # Visitor opens Alice's shared game and attempts to save & modify it.
        loaded = _post_json(
            server, "load_archived_game", game_id, session="s-bob", client="bob-id"
        )
        assert loaded["ok"] is True
        assert _post_json(
            server, "make_move", "Nf3", session="s-bob", client="bob-id"
        )["ok"] is True
        bob_save = _post_json(
            server, "save_current_game", session="s-bob", client="bob-id"
        )["data"]
        assert bob_save["saved"] is False
        assert bob_save["game"] is None

        owner_after = store.get_game(game_id)
        assert owner_after is not None
        assert owner_after["pgn"] == owner_before["pgn"]
        assert owner_after["client_id"] == "alice-id"
        assert "client_id" not in json.dumps(
            _post_json(
                server, "list_archived_games", session="s-alice", client="alice-id"
            )["data"]
        )
    finally:
        server.stop()
        template._shutdown()
        store.close()


def test_public_web_disables_native_stockfish_and_filesystem_config(
    tmp_path: Path, monkeypatch
) -> None:
    def fail_stockfish(*args, **kwargs):
        raise AssertionError("StockfishManager must not be created in public_web mode")

    def fail_exists(self):
        raise AssertionError("Path.exists must not be called by configure_engine_path")

    monkeypatch.setattr(api_module, "StockfishManager", fail_stockfish)
    monkeypatch.setattr(sessions_module, "StockfishManager", fail_stockfish)
    monkeypatch.setattr(Path, "exists", fail_exists)

    api = AryChessApi(db_path=tmp_path / "pub.db", public_web=True)
    try:
        cfg = api.configure_engine_path("/etc/passwd")
        assert cfg["ok"] is False
        assert cfg["error"]["code"] == "invalid_input"

        # Playing against Stockfish uses browser WASM, never server subprocesses.
        started = api.new_game("stockfish", {"player_color": "black", "bot_elo": 1200})
        assert started["ok"] is True
        polled = api.engine_poll()
        assert polled["ok"] is True
        assert polled["data"]["moved"] is None
        assert polled["data"]["engine"]["available"] is False
        assert polled["data"]["engine"]["configurable"] is False

        review = api.start_game_review("fast")
        assert review["ok"] is False
        assert review["error"]["code"] == "invalid_input"
        assert "wasm" in review["error"]["message"].lower()
    finally:
        api._shutdown()


def test_public_web_env_flag_activates_hardening(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ARYCHESS_PUBLIC", "1")
    api = AryChessApi(db_path=tmp_path / "env.db")
    try:
        assert api.public_web is True
        info = api.get_api_info()["data"]
        assert info["capabilities"]["public_web"] is True
        assert info["capabilities"]["engine_path_config"] is False
        assert info["capabilities"]["server_engine"] is False
        assert "path" not in info["archive"]["db_info"]
    finally:
        api._shutdown()


def test_public_web_sanitizes_paths_across_info_and_archive_responses(
    tmp_path: Path,
) -> None:
    api = AryChessApi(db_path=tmp_path / "secret-folder" / "chess.db", public_web=True)
    try:
        api.new_game("pass_play")
        api.make_move("e4")
        api.make_move("e5")

        info = api.get_api_info()["data"]
        assert info["capabilities"]["public_web"] is True
        assert info["capabilities"]["engine_path_config"] is False
        assert info["capabilities"]["server_engine"] is False
        assert "path" not in info["archive"]["db_info"]
        assert "path" not in info["engine"]
        assert "candidates" not in info["engine"]
        assert "error" not in info["engine"]
        assert "secret-folder" not in json.dumps(info)

        status = api.get_engine_status()["data"]
        assert "path" not in status["engine"]
        assert "secret-folder" not in json.dumps(status)

        saved = api.save_current_game()["data"]
        assert "path" not in saved["db_info"]
        assert "client_id" not in saved["game"]
        gid = saved["game"]["game_id"]

        listed = api.list_archived_games()["data"]
        assert "path" not in listed["db_info"]
        assert "client_id" not in listed["games"][0]

        deleted = api.delete_archived_game(gid)["data"]
        assert "path" not in deleted["db_info"]

        cleared = api.clear_game_archive()["data"]
        assert "path" not in cleared["db_info"]
    finally:
        api._shutdown()


def test_public_web_http_requires_headers_and_rejects_local_client(
    tmp_path: Path,
) -> None:
    api = AryChessApi(db_path=tmp_path / "http.db", public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, public_web=True
    )
    server.start()
    try:
        # /api/health returns minimal payload only.
        status, health = _get_json(f"{server.url}api/health")
        assert status == 200
        assert health == {"ok": True, "status": "healthy"}

        # Headerless POST is rejected (never falls back to self.api with client_id="local").
        status, payload = _post_raw(server, "get_game_state")
        assert status == 400
        assert payload["error"]["code"] == "invalid_session"

        # Missing X-Chess-Client is rejected.
        status, payload = _post_raw(
            server,
            "get_game_state",
            headers={"X-Chess-Session": "tab-1"},
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_client"

        # "local" client id is rejected on POST and GET API requests.
        for bad_client in ("local", "LOCAL"):
            status, payload = _post_raw(
                server,
                "get_game_state",
                headers={"X-Chess-Session": "tab-1", "X-Chess-Client": bad_client},
            )
            assert status == 400
            assert payload["error"]["code"] == "invalid_client"

            status, payload = _get_json(
                f"{server.url}api/health",
                headers={"X-Chess-Client": bad_client},
            )
            assert status == 400
            assert payload["error"]["code"] == "invalid_client"

        # Missing X-Chess-Session is rejected even with valid client.
        status, payload = _post_raw(
            server,
            "get_game_state",
            headers={"X-Chess-Client": "visitor-1"},
        )
        assert status == 400
        assert payload["error"]["code"] == "invalid_session"

        # Valid session + non-local client succeeds.
        ok = _post_json(
            server, "get_game_state", session="tab-1", client="visitor-1"
        )
        assert ok["ok"] is True

        # Shared template self.api was never mutated by HTTP requests.
        assert api.get_game_state()["data"]["total_plies"] == 0
    finally:
        server.stop()
        api._shutdown()


@pytest.mark.parametrize("bad_origin", ["null", "NULL", "http://evil.example"])
def test_http_rejects_origin_null_and_cross_origin(
    tmp_path: Path, bad_origin: str
) -> None:
    api = AryChessApi(db_path=tmp_path / "csrf.db", public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, public_web=True
    )
    server.start()
    try:
        status, payload = _post_raw(
            server,
            "get_game_state",
            headers={
                "Origin": bad_origin,
                "X-Chess-Session": "tab-1",
                "X-Chess-Client": "visitor-1",
            },
        )
        assert status == 403
        assert payload["ok"] is False
        assert payload["error"]["code"] == "forbidden_origin"
    finally:
        server.stop()
        api._shutdown()


@pytest.mark.parametrize("bad_json", [b'{"args": [NaN]}', b'{"args": [Infinity]}', b'{"args": [-Infinity]}'])
def test_http_rejects_nan_and_infinity_json(tmp_path: Path, bad_json: bytes) -> None:
    api = AryChessApi(db_path=tmp_path / "json.db", public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, public_web=True
    )
    server.start()
    try:
        status, payload = _post_raw(
            server,
            "get_game_state",
            body=bad_json,
            headers={"X-Chess-Session": "tab-1", "X-Chess-Client": "visitor-1"},
        )
        assert status == 400
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_json"
    finally:
        server.stop()
        api._shutdown()


def test_public_web_archive_quota_and_session_validation(tmp_path: Path) -> None:
    manager = SessionManager(
        db_path=tmp_path / "quota-pub.db",
        public_web=True,
        max_games_per_client=3,
    )
    try:
        with pytest.raises(ValueError):
            manager.api_for("sess-1", "local")
        with pytest.raises(ValueError):
            manager.api_for("sess-1")

        client_api = manager.api_for("sess-1", "real-client")
        assert client_api._max_games_per_client == 3

        default_mgr = SessionManager(db_path=":memory:", public_web=True)
        try:
            default_api = default_mgr.api_for("sess-def", "real-client")
            assert default_api._max_games_per_client == DEFAULT_PUBLIC_MAX_GAMES
        finally:
            default_mgr.close()

        for idx in range(4):
            assert client_api.new_game("pass_play", {"white_name": f"P{idx}"})["ok"]
            assert client_api.make_move("e4")["ok"]
            assert client_api.make_move("e5")["ok"]
            assert client_api.save_current_game()["data"]["saved"] is True

        listed = client_api.list_archived_games()["data"]
        assert listed["total"] == 3
        names = {row["white_name"] for row in listed["games"]}
        assert names == {"P1", "P2", "P3"}
    finally:
        manager.close()


def test_public_web_http_enforces_max_rooms_and_rejects_oversized_pgn(
    tmp_path: Path,
) -> None:
    rooms = RoomManager(max_rooms=1)
    sessions = SessionManager(
        db_path=tmp_path / "rooms-http.db", public_web=True, rooms=rooms
    )
    api = AryChessApi(store=sessions.store, rooms=rooms, public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, sessions=sessions, public_web=True
    )
    server.start()
    try:
        first = _post_json(server, "create_room", session="s1", client="c1")
        assert first["ok"] is True

        # A waiting room may be evicted at capacity, but an active one never is:
        # seat Black so the only room is active, then creation must be refused.
        code = first["data"]["room"]["room_id"]
        joined = _post_json(server, "join_room", code, session="s2", client="c2")
        assert joined["ok"] is True

        second = _post_json(server, "create_room", session="s2", client="c2")
        assert second["ok"] is False
        assert second["error"]["code"] == "invalid_input"
        assert "capacity" in second["error"]["message"].lower()

        oversized = "1. e4 e5 {" + ("x" * (MAX_PGN_BYTES + 100)) + "} *"
        pgn_resp = _post_json(
            server, "load_pgn", oversized, session="s2", client="c2"
        )
        assert pgn_resp["ok"] is False
        assert pgn_resp["error"]["code"] == "invalid_pgn"
    finally:
        server.stop()
        sessions.close()


def test_sse_eviction_emits_session_expired_without_eviction_storm(
    tmp_path: Path,
) -> None:
    sessions = SessionManager(
        db_path=tmp_path / "sse.db", max_sessions=1, public_web=True
    )
    api = AryChessApi(store=sessions.store, public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, sessions=sessions, public_web=True
    )
    server.start()
    stream_resp = None
    try:
        assert _post_json(
            server, "get_game_state", session="sess-a", client="client-a"
        )["ok"] is True

        stream_resp = urllib.request.urlopen(
            f"{server.url}api/events?session=sess-a", timeout=10
        )
        event_name, snapshot = _read_sse_event(stream_resp)
        assert event_name == "state"
        assert snapshot["ok"] is True

        # Creating sess-b evicts sess-a (max_sessions=1).
        assert _post_json(
            server, "get_game_state", session="sess-b", client="client-b"
        )["ok"] is True

        # sess-a's stream must emit session_expired and close instead of
        # re-creating sess-a and evicting sess-b.
        expired_event, expired_payload = _read_sse_event(stream_resp)
        assert expired_event == "session_expired"
        assert expired_payload["code"] == "session_expired"
        assert stream_resp.read(1) == b""

        # sess-b remains intact in SessionManager.
        assert "sess-b" in sessions._entries
        assert "sess-a" not in sessions._entries
    finally:
        if stream_resp is not None:
            stream_resp.close()
        server.stop()
        sessions.close()


def test_http_request_socket_timeout_aborts_stalled_post(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(web_server_module, "_REQUEST_TIMEOUT", 0.25)
    api = AryChessApi(db_path=tmp_path / "timeout.db", public_web=True)
    server = WebAppServer(
        WEB_ROOT, api, port=0, expose_api=True, public_web=True
    )
    server.start()
    try:
        sock = socket.create_connection((server.host, server._port), timeout=5.0)
        try:
            sock.sendall(
                b"POST /api/get_game_state HTTP/1.0\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: 500\r\n"
                b"X-Chess-Session: tab-1\r\n"
                b"X-Chess-Client: visitor-1\r\n"
                b"\r\n"
                b'{"args":'
            )
            start = time.monotonic()
            # Server times out the stalled read (~0.25s) and closes socket.
            chunk = sock.recv(1024)
            elapsed = time.monotonic() - start
            assert chunk == b""
            assert elapsed < 3.0
        finally:
            sock.close()
    finally:
        server.stop()
        api._shutdown()
