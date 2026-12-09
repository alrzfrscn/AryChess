"""Targeted regression tests for the production-hardening pass (P0/P1)."""

from __future__ import annotations

import asyncio
import http.client
import json
import time
from pathlib import Path

import chess
import pytest

from chess_master.analysis.review import ReviewRequest, search_results_from_payload
from chess_master.bridge.api import ChessMasterApi, stateless_explore_openings
from chess_master.bridge.asgi_app import RateLimitMiddleware
from chess_master.bridge.rooms import RoomManager
from chess_master.bridge.sessions import SessionManager
from chess_master.bridge.web_server import WebAppServer
from chess_master.bridge.ws_hub import RoomHub
from chess_master.engine.errors import InvalidPgnError
from chess_master.engine.game import GameSession
from chess_master.engine.pgn_io import parse_pgn
from chess_master.paths import WEB_ROOT
from chess_master.storage.db import GameStore


def _ok(result) -> dict:
    assert result["ok"] is True, result
    return result["data"]


def test_session_eviction_archives_two_ply_game(tmp_path: Path) -> None:
    manager = SessionManager(db_path=tmp_path / "evict.db", max_sessions=1)
    try:
        api_a = manager.api_for("sess-a", "client-a")
        _ok(api_a.make_move("e4"))
        _ok(api_a.make_move("e5"))
        manager.api_for("sess-b", "client-b")  # evicts sess-a (LRU, max=1)
        assert manager.store.count_games(client_id="client-a") == 1
    finally:
        manager.close()


def test_session_eviction_skips_short_and_cleared_games(tmp_path: Path) -> None:
    manager = SessionManager(db_path=tmp_path / "short.db", max_sessions=1)
    try:
        api_a = manager.api_for("sess-a", "client-a")
        _ok(api_a.make_move("e4"))  # only 1 ply
        manager.api_for("sess-b", "client-b")
        assert manager.store.count_games(client_id="client-a") == 0

        api_c = manager.api_for("sess-c", "client-c")
        _ok(api_c.make_move("e4"))
        _ok(api_c.make_move("e5"))
        _ok(api_c.clear_game_archive())
        manager.api_for("sess-d", "client-d")
        assert manager.store.count_games(client_id="client-c") == 0
    finally:
        manager.close()


def test_room_prune_callback_archives_only_finished_lines() -> None:
    store = GameStore(":memory:")
    now = [0.0]
    pruned: list = []

    def on_prune(room) -> None:
        pruned.append(room)
        if room.session.total_plies >= 2:
            store.upsert_game(
                {**room.session.to_archive(), "client_id": room.white_client}
            )

    rooms = RoomManager(clock=lambda: now[0], idle_ttl=10, on_prune=on_prune)
    room = rooms.create_room("client-a", {})
    room.session.make_move("e2e4")
    room.session.make_move("e7e5")
    short = rooms.create_room("client-b", {})
    short.session.make_move("e2e4")
    rooms.touch(room)
    rooms.touch(short)
    now[0] = 11.0
    removed = rooms.prune_expired_rooms()
    assert {id(r) for r in removed} == {id(room), id(short)}
    assert {id(r) for r in pruned} == {id(room), id(short)}
    assert store.count_games(client_id="client-a") == 1
    assert store.count_games(client_id="client-b") == 0


class _FakeSocket:
    def __init__(self) -> None:
        self.closed: tuple[int, str] | None = None

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)

    async def send_json(self, payload) -> None:  # pragma: no cover - unused here
        raise AssertionError("unused")


def test_room_hub_limits_and_close_room() -> None:
    hub = RoomHub(max_per_room=1, max_total=10)
    first, second = _FakeSocket(), _FakeSocket()
    assert hub.connect("room1", first) is True
    assert hub.connect("room1", second) is False
    assert hub.room_connection_count("room1") == 1
    closed = asyncio.run(hub.close_room("room1", code=4404, reason="Room expired"))
    assert closed == 1
    assert first.closed == (4404, "Room expired")
    assert hub.connection_count == 0


def test_local_timeout_archived_via_get_game_state(tmp_path: Path) -> None:
    api = ChessMasterApi(db_path=tmp_path / "timeout.db")
    try:
        _ok(
            api.new_game(
                "pass_play",
                {"time_control": {"initial_ms": 20, "increment_ms": 0}},
            )
        )
        _ok(api.make_move("e4"))
        time.sleep(0.05)
        state = _ok(api.get_game_state())
        assert state["status"]["state"] == "timeout"
        assert api._store.count_games(client_id=api._client_id) >= 1
    finally:
        api._shutdown()


def test_rematch_invalidates_opponent_stale_review() -> None:
    rooms = RoomManager()
    alice = ChessMasterApi(client_id="alice", rooms=rooms)
    bob = ChessMasterApi(client_id="bob", rooms=rooms)
    try:
        _ok(alice.create_room({}))
        room_id = alice._room_id
        _ok(bob.join_room(room_id))
        _ok(alice.make_move("e4"))
        _ok(bob.make_move("e5"))
        _ok(alice.resign_game())
        bob._engine.restore_review({}, signature="stale-old-signature")
        assert bob._engine.game_review()["status"] == "complete"
        _ok(bob.rematch_room())
        state = _ok(alice.get_game_state())
        assert state["review"]["status"] != "complete"
    finally:
        alice._shutdown()
        bob._shutdown()


def test_rearchive_preserves_opening_metadata() -> None:
    store = GameStore(":memory:")
    session = GameSession.new_game("pass_play", {})
    reviewed = {
        **session.to_archive(),
        "client_id": "local",
        "opening_eco": "B00",
        "opening_name": "King Pawn Opening",
        "white_accuracy": 90.0,
    }
    store.upsert_game(reviewed)
    store.upsert_game({**session.to_archive(), "client_id": "local"})
    row = store.get_game(session.game_id)
    assert row is not None
    assert row["opening_eco"] == "B00"
    assert row["opening_name"] == "King Pawn Opening"
    assert row["white_accuracy"] == 90.0


_SINGLE_PGN = (
    '[Event "Test"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n'
)


def test_multi_game_pgn_rejected() -> None:
    assert parse_pgn(_SINGLE_PGN).moves
    with pytest.raises(InvalidPgnError):
        parse_pgn(_SINGLE_PGN + "\n" + _SINGLE_PGN)


def test_client_review_payload_bounds() -> None:
    request = ReviewRequest(
        game_id="bounds",
        start_fen=chess.STARTING_FEN,
        moves=("e2e4",),
        preset="fast",
        use_book=False,
    )

    def payload(line: dict, depth: int = 10) -> dict:
        return {"0": {"lines": [line], "depth": depth}}

    with pytest.raises(ValueError):
        search_results_from_payload(
            request, payload({"rank": 1, "uci": "e2e4", "score_cp": 20}, depth=31)
        )
    with pytest.raises(ValueError):
        search_results_from_payload(
            request, payload({"rank": 1, "uci": "e2e4", "mate": 501})
        )
    with pytest.raises(ValueError):
        search_results_from_payload(
            request, payload({"rank": 1, "uci": "e2e4", "score_cp": 100_001})
        )


def test_stateless_explore_rejects_overlong_move_list() -> None:
    result = stateless_explore_openings(["e4"] * 601)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_input"


async def _dummy_app(scope, receive, send) -> None:  # pragma: no cover - stub
    return None


def test_rate_limit_general_cap_and_idle_eviction() -> None:
    middleware = RateLimitMiddleware(
        _dummy_app, general_per_minute=2, expensive_per_minute=1, max_clients=2
    )
    assert middleware._consume("1.1.1.1", "", 100.0) is None
    assert middleware._consume("1.1.1.1", "", 100.0) is None
    assert middleware._consume("1.1.1.1", "", 100.0) is not None

    idle_first = RateLimitMiddleware(
        _dummy_app, general_per_minute=2, expensive_per_minute=1, max_clients=2
    )
    idle_first._consume("ip-old-idle", "", 100.0)
    idle_first._consume("ip-active", "", 100.0)
    # Oldest bucket is fully refilled (idle); newest is drained (active).
    idle_first._buckets["ip-old-idle"].general_tokens = 2.0
    idle_first._buckets["ip-old-idle"].expensive_tokens = 1.0
    idle_first._buckets["ip-active"].general_tokens = 0.0
    idle_first._buckets["ip-active"].expensive_tokens = 0.0
    idle_first._consume("ip-new", "", 100.0)
    assert "ip-old-idle" not in idle_first._buckets
    assert "ip-active" in idle_first._buckets


def test_web_server_rejects_origin_when_host_header_missing(tmp_path: Path) -> None:
    api = ChessMasterApi(db_path=tmp_path / "nohost.db", public_web=True)
    server = WebAppServer(WEB_ROOT, api, port=0, expose_api=True, public_web=True)
    server.start()
    try:
        port = server._port
        body = json.dumps({"args": [], "kwargs": {}}).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.putrequest(
            "POST", "/api/get_game_state", skip_host=True, skip_accept_encoding=True
        )
        conn.putheader("Origin", f"http://127.0.0.1:{port}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Chess-Session", "tab-1")
        conn.putheader("X-Chess-Client", "visitor-1")
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        assert response.status == 403
        assert payload["error"]["code"] == "forbidden_origin"
    finally:
        server.stop()
        api._shutdown()


def test_new_game_ids_have_96_bits_of_entropy() -> None:
    first = GameSession.new_game("pass_play", {})
    second = GameSession.new_game("pass_play", {})
    assert len(first.game_id) == 24
    int(first.game_id, 16)
    assert first.game_id != second.game_id
