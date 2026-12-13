"""Tests for Chess.com / Lichess game extraction, analysis, and player monitoring."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chess
import pytest
from starlette.testclient import TestClient

from arychess.analysis.monitor import build_player_monitor
from arychess.bridge.api import AryChessApi
from arychess.bridge.asgi_app import create_asgi_app
from arychess.engine import external_games
from arychess.engine.errors import InvalidInputError
from arychess.engine.external_games import (
    ExternalFetchError,
    ExternalRateLimitError,
    PlayerNotFoundError,
    fetch_external_player,
    normalize_platform,
    parse_username_input,
)
from arychess.storage.db import GameStore

_SAMPLE_PGN_1 = """[Event "Live Chess"]
[Site "Chess.com"]
[Date "2026.12.10"]
[White "TestHero"]
[Black "RivalOne"]
[Result "1-0"]
[ECO "C50"]
[Opening "Italian Game"]

1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. d3 Nf6 5. O-O O-O 1-0
"""

_SAMPLE_PGN_2 = """[Event "Rated Blitz game"]
[Site "https://lichess.org/abc12345"]
[Date "2026.12.11"]
[White "StrongOpp"]
[Black "TestHero"]
[Result "1-0"]
[ECO "B20"]

1. e4 c5 2. Nf3 d6 3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6 1-0
"""


def _first_legal_uci(fen: str) -> str:
    return next(iter(chess.Board(fen).legal_moves)).uci()


def _eval_payload(plan: dict[str, Any], values: dict[int, int], depth: int) -> dict[str, Any]:
    terminals = set(plan["terminal_positions"])
    payload: dict[str, Any] = {}
    for index in plan["needed_positions"]:
        if index in terminals:
            continue
        fen = plan["fens"][index]
        payload[str(index)] = {
            "lines": [
                {
                    "rank": 1,
                    "uci": _first_legal_uci(fen),
                    "score_cp": values.get(index, 25),
                }
            ],
            "depth": depth,
            "multipv": 1,
            "time_ms": 5,
        }
    return payload


def _mock_chesscom_http(url: str, headers: dict[str, str]) -> tuple[int, str]:
    if url.endswith("/pub/player/testhero"):
        return 200, json.dumps(
            {
                "username": "TestHero",
                "name": "Test Hero",
                "title": "FM",
                "url": "https://www.chess.com/member/TestHero",
            }
        )
    if url.endswith("/pub/player/testhero/stats"):
        return 200, json.dumps(
            {
                "chess_rapid": {"last": {"rating": 1820}},
                "chess_blitz": {"last": {"rating": 1765}},
            }
        )
    if url.endswith("/pub/player/testhero/games/archives"):
        return 200, json.dumps(
            {"archives": ["https://api.chess.com/pub/player/testhero/games/2026/12"]}
        )
    if url.endswith("/games/2026/12"):
        return 200, json.dumps(
            {
                "games": [
                    {
                        "url": "https://www.chess.com/game/live/999002",
                        "pgn": _SAMPLE_PGN_2,
                        "time_control": "180+2",
                        "end_time": 1796900000,
                        "rated": True,
                        "time_class": "blitz",
                        "rules": "chess",
                        "white": {"username": "StrongOpp", "rating": 1800, "result": "win"},
                        "black": {"username": "TestHero", "rating": 1765, "result": "resigned"},
                    },
                    {
                        "url": "https://www.chess.com/game/live/999001",
                        "pgn": _SAMPLE_PGN_1,
                        "time_control": "600",
                        "end_time": 1796800000,
                        "rated": True,
                        "time_class": "rapid",
                        "rules": "chess",
                        "white": {"username": "TestHero", "rating": 1820, "result": "win"},
                        "black": {"username": "RivalOne", "rating": 1790, "result": "checkmated"},
                    },
                    {
                        "url": "https://www.chess.com/game/live/999000",
                        "pgn": _SAMPLE_PGN_1,
                        "time_control": "600",
                        "end_time": 1796700000,
                        "rated": True,
                        "time_class": "rapid",
                        "rules": "chess960",
                        "white": {"username": "TestHero", "rating": 1810, "result": "win"},
                        "black": {"username": "RivalOne", "rating": 1790, "result": "resigned"},
                    },
                ]
            }
        )
    return 404, "{}"


def _mock_lichess_http(url: str, headers: dict[str, str]) -> tuple[int, str]:
    if url.endswith("/api/user/DrNykterstein"):
        return 200, json.dumps(
            {
                "id": "drnykterstein",
                "username": "DrNykterstein",
                "title": "GM",
                "url": "https://lichess.org/@/DrNykterstein",
                "perfs": {
                    "blitz": {"rating": 3120},
                    "bullet": {"rating": 3250},
                },
            }
        )
    if "/api/games/user/DrNykterstein" in url:
        game1 = {
            "id": "liGame01",
            "rated": True,
            "variant": "standard",
            "speed": "blitz",
            "createdAt": 1796800000000,
            "lastMoveAt": 1796800500000,
            "status": "resign",
            "winner": "white",
            "clock": {"initial": 180, "increment": 0},
            "players": {
                "white": {"user": {"name": "DrNykterstein"}, "rating": 3120},
                "black": {"user": {"name": "Challenger"}, "rating": 2950},
            },
            "opening": {"eco": "C50", "name": "Italian Game"},
            "pgn": _SAMPLE_PGN_1,
        }
        variant_game = {
            "id": "liCrazy02",
            "rated": True,
            "variant": "crazyhouse",
            "speed": "blitz",
            "pgn": _SAMPLE_PGN_1,
        }
        return 200, json.dumps(game1) + "\n" + json.dumps(variant_game) + "\n"
    return 404, "{}"


def test_parse_username_and_platform_validation() -> None:
    assert normalize_platform("chess.com") == "chesscom"
    assert normalize_platform("lichess.org") == "lichess"
    assert parse_username_input("chesscom", "https://www.chess.com/member/Hikaru") == "Hikaru"
    assert parse_username_input("lichess", "https://lichess.org/@/DrNykterstein") == "DrNykterstein"
    assert parse_username_input("lichess", "@Magnus") == "Magnus"
    with pytest.raises(InvalidInputError):
        parse_username_input("chesscom", "../etc/passwd")
    with pytest.raises(InvalidInputError):
        normalize_platform("fide")


def test_fetch_chesscom_and_lichess_normalization() -> None:
    cc = fetch_external_player("chesscom", "TestHero", limit=10, http_get=_mock_chesscom_http)
    assert cc["profile"]["username"] == "TestHero"
    assert cc["profile"]["title"] == "FM"
    assert cc["profile"]["ratings"]["rapid"] == 1820
    assert len(cc["games"]) == 2  # chess960 filtered out
    assert cc["games"][0]["external_id"] == "999001" or cc["games"][1]["external_id"] == "999001"
    by_id = {g["external_id"]: g for g in cc["games"]}
    assert by_id["999001"]["player_color"] == "white"
    assert by_id["999001"]["player_result"] == "win"
    assert by_id["999001"]["time_control"] == "10+0"
    assert by_id["999002"]["player_color"] == "black"
    assert by_id["999002"]["player_result"] == "loss"
    assert by_id["999002"]["time_control"] == "3+2"

    cc_rapid = fetch_external_player(
        "chesscom", "TestHero", limit=10, time_class="rapid", http_get=_mock_chesscom_http
    )
    assert len(cc_rapid["games"]) == 1
    assert cc_rapid["games"][0]["time_class"] == "rapid"

    li = fetch_external_player("lichess", "DrNykterstein", limit=10, http_get=_mock_lichess_http)
    assert li["profile"]["title"] == "GM"
    assert li["profile"]["ratings"]["blitz"] == 3120
    assert len(li["games"]) == 1  # crazyhouse filtered out
    assert li["games"][0]["external_id"] == "liGame01"
    assert li["games"][0]["player_result"] == "win"
    assert li["games"][0]["opening_eco"] == "C50"


def _mock_lichess_two_games_http(url: str, headers: dict[str, str]) -> tuple[int, str]:
    if url.endswith("/api/user/DrNykterstein"):
        return _mock_lichess_http(url, headers)
    if "/api/games/user/DrNykterstein" in url:
        base = {
            "rated": True,
            "variant": "standard",
            "speed": "blitz",
            "status": "resign",
            "winner": "white",
            "clock": {"initial": 180, "increment": 0},
            "players": {
                "white": {"user": {"name": "DrNykterstein"}, "rating": 3120},
                "black": {"user": {"name": "Challenger"}, "rating": 2950},
            },
            "opening": {"eco": "C50", "name": "Italian Game"},
            "pgn": _SAMPLE_PGN_1,
        }
        newer = {**base, "id": "liGame01", "createdAt": 1796800000000, "lastMoveAt": 1796800500000}
        older = {**base, "id": "liGame02", "createdAt": 1796700000000, "lastMoveAt": 1796700500000}
        return 200, json.dumps(newer) + "\n" + json.dumps(older) + "\n"
    return 404, "{}"


def test_fetch_offset_pagination() -> None:
    first = fetch_external_player("chesscom", "TestHero", limit=1, offset=0, http_get=_mock_chesscom_http)
    assert [g["external_id"] for g in first["games"]] == ["999001"]
    second = fetch_external_player("chesscom", "TestHero", limit=1, offset=1, http_get=_mock_chesscom_http)
    assert [g["external_id"] for g in second["games"]] == ["999002"]
    assert fetch_external_player("chesscom", "TestHero", limit=1, offset=2, http_get=_mock_chesscom_http)["games"] == []

    li_first = fetch_external_player("lichess", "DrNykterstein", limit=1, offset=0, http_get=_mock_lichess_two_games_http)
    assert [g["external_id"] for g in li_first["games"]] == ["liGame01"]
    li_second = fetch_external_player("lichess", "DrNykterstein", limit=1, offset=1, http_get=_mock_lichess_two_games_http)
    assert [g["external_id"] for g in li_second["games"]] == ["liGame02"]
    assert fetch_external_player("lichess", "DrNykterstein", limit=1, offset=2, http_get=_mock_lichess_two_games_http)["games"] == []

    with pytest.raises(InvalidInputError):
        fetch_external_player("chesscom", "TestHero", offset=-1, http_get=_mock_chesscom_http)


def _mock_chesscom_many_archives_http(count: int, pgn_by_index: dict[int, str] | None = None):
    def http_get(url: str, headers: dict[str, str]) -> tuple[int, str]:
        if url.endswith("/pub/player/testhero"):
            return 200, json.dumps(
                {"username": "TestHero", "url": "https://www.chess.com/member/TestHero"}
            )
        if url.endswith("/pub/player/testhero/stats"):
            return 200, "{}"
        if url.endswith("/pub/player/testhero/games/archives"):
            return 200, json.dumps(
                {
                    "archives": [
                        f"https://api.chess.com/pub/player/testhero/games/m{i}"
                        for i in range(count)
                    ]
                }
            )
        if "/games/m" in url:
            index = int(url.rsplit("/m", 1)[1])
            pgn = (pgn_by_index or {}).get(index, _SAMPLE_PGN_1)
            return 200, json.dumps(
                {
                    "games": [
                        {
                            "url": f"https://www.chess.com/game/live/80000{index}",
                            "pgn": pgn,
                            "time_control": "600",
                            "end_time": 1796800000 + index,
                            "rated": True,
                            "time_class": "rapid",
                            "rules": "chess",
                            "white": {"username": "TestHero", "rating": 1820, "result": "win"},
                            "black": {"username": "RivalOne", "rating": 1790, "result": "checkmated"},
                        }
                    ]
                }
            )
        return 404, "{}"

    return http_get


def test_chesscom_offset_walk_is_capped_and_partial() -> None:
    fetched = fetch_external_player(
        "chesscom",
        "TestHero",
        limit=10,
        offset=10,
        http_get=_mock_chesscom_many_archives_http(20),
    )
    assert fetched["partial"] is True
    assert fetched["skipped_count"] == 0
    # 12 archives scanned: 10 skipped by offset, 2 collected.
    assert len(fetched["games"]) == 2


def test_chesscom_fetch_deadline_returns_partial(monkeypatch) -> None:
    monkeypatch.setattr(external_games, "_FETCH_DEADLINE_SECONDS", -1.0)
    fetched = fetch_external_player(
        "chesscom",
        "TestHero",
        limit=5,
        offset=1,
        http_get=_mock_chesscom_many_archives_http(20),
    )
    assert fetched["partial"] is True
    assert fetched["games"] == []


def test_oversized_commented_pgn_is_stripped_and_counted() -> None:
    from arychess.engine.pgn_io import MAX_PGN_BYTES

    commented = _SAMPLE_PGN_1 + " {" + ("x" * 200_000) + "}"
    assert len(commented.encode()) > MAX_PGN_BYTES
    still_oversized = _SAMPLE_PGN_1 + " " + ("e4 " * 60_000)
    fetched = fetch_external_player(
        "chesscom",
        "TestHero",
        limit=10,
        http_get=_mock_chesscom_many_archives_http(
            2, pgn_by_index={0: commented, 1: still_oversized}
        ),
    )
    assert fetched["skipped_count"] == 1
    assert len(fetched["games"]) == 1
    stored = fetched["games"][0]["pgn"]
    assert len(stored.encode("utf-8", errors="ignore")) <= MAX_PGN_BYTES
    assert "xxxx" not in stored


def test_fetch_external_errors() -> None:
    with pytest.raises(PlayerNotFoundError):
        fetch_external_player("chesscom", "missing", http_get=lambda u, h: (404, "{}"))
    with pytest.raises(ExternalRateLimitError):
        fetch_external_player("lichess", "busy", http_get=lambda u, h: (429, "{}"))
    with pytest.raises(ExternalFetchError):
        external_games._default_http_get("https://evil.example.com/test", {})


def test_store_preserves_analyzed_metrics_on_resync(tmp_path: Path) -> None:
    store = GameStore(tmp_path / "scout.db")
    try:
        fetched = fetch_external_player("chesscom", "TestHero", http_get=_mock_chesscom_http)
        player = store.upsert_tracked_player(fetched["profile"], client_id="alice")
        store.upsert_external_games(player["player_key"], fetched["games"], client_id="alice")

        games = store.list_external_games(player["player_key"], client_id="alice")
        assert len(games) == 2
        target_id = games[0]["id"]
        store.save_external_game_review(
            target_id,
            client_id="alice",
            metrics={
                "player_accuracy": 88.5,
                "opponent_accuracy": 74.2,
                "player_acpl": 22.0,
                "player_estimated_elo": 1950,
                "opening_accuracy": 92.0,
                "middlegame_accuracy": 85.0,
                "endgame_accuracy": None,
                "brilliant_count": 1,
                "blunder_count": 0,
                "review_preset": "fast",
                "review_signature": "sig-1",
            },
            archived_game_id="arch-1",
        )

        # Re-syncing must keep existing analyzed metrics intact.
        store.upsert_external_games(player["player_key"], fetched["games"], client_id="alice")
        reloaded = store.get_external_game(target_id, client_id="alice")
        assert reloaded is not None
        assert reloaded["analyzed"] == 1
        assert reloaded["player_accuracy"] == 88.5
        assert reloaded["brilliant_count"] == 1

        # Client isolation: bob cannot see alice's tracked player.
        assert store.list_tracked_players(client_id="bob") == []
        assert store.get_external_game(target_id, client_id="bob") is None

        monitor = build_player_monitor(player, store.list_external_games(player["player_key"], client_id="alice"))
        assert monitor["summary"]["analyzed_games"] == 1
        assert monitor["summary"]["avg_accuracy"] == 88.5
        assert monitor["summary"]["peak_estimated_elo"] == 1950
        assert len(monitor["trend"]) == 1
    finally:
        store.close()


def test_asgi_public_scout_fetch_review_and_monitor_flow(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(external_games, "_default_http_get", _mock_chesscom_http)

    app = create_asgi_app(public_web=True, db_path=tmp_path / "pub_scout.db")
    headers = {
        "Content-Type": "application/json",
        "X-Chess-Session": "scout-tab-1",
        "X-Chess-Client": "scout-visitor-1",
    }

    def post(method: str, *args: Any) -> tuple[int, dict[str, Any]]:
        with TestClient(app) as client:
            resp = client.post(
                f"/api/{method}",
                content=json.dumps({"args": list(args), "kwargs": {}}),
                headers=headers,
            )
            return resp.status_code, resp.json()

    with TestClient(app) as client:
        # Native server review must remain forbidden in public_web mode.
        r_forbidden = client.post(
            "/api/start_external_review",
            content=json.dumps({"args": ["fake"], "kwargs": {}}),
            headers=headers,
        )
        assert r_forbidden.status_code == 403

        # Fetch player statelessly (allocates zero sessions).
        r_fetch = client.post(
            "/api/fetch_external_player",
            content=json.dumps({"args": ["chesscom", "TestHero", 10, None], "kwargs": {}}),
            headers=headers,
        )
        assert r_fetch.status_code == 200
        fetch_data = r_fetch.json()["data"]
        assert fetch_data["fetched_count"] == 2
        assert "client_id" not in json.dumps(fetch_data)
        assert app.state.sessions.active_sessions == 0

        ext_games = fetch_data["games"]
        assert len(ext_games) == 2

        # Run browser-assisted review for both games and verify monitor updates.
        for g in ext_games:
            r_prep = client.post(
                "/api/prepare_external_review",
                content=json.dumps({"args": [g["id"], "fast", {"use_book": False}], "kwargs": {}}),
                headers=headers,
            )
            assert r_prep.status_code == 200
            plan = r_prep.json()["data"]
            evals = _eval_payload(
                plan,
                {idx: 35 for idx in plan["needed_positions"]},
                plan["base_depth"],
            )
            r_conf = client.post(
                "/api/find_external_confirm_positions",
                content=json.dumps(
                    {
                        "args": [
                            g["id"],
                            "fast",
                            evals,
                            {"use_book": False, "expected_signature": plan["signature"]},
                        ],
                        "kwargs": {},
                    }
                ),
                headers=headers,
            )
            assert r_conf.status_code == 200
            r_comp = client.post(
                "/api/complete_external_review",
                content=json.dumps(
                    {
                        "args": [
                            g["id"],
                            "fast",
                            evals,
                            {"use_book": False, "expected_signature": plan["signature"]},
                        ],
                        "kwargs": {},
                    }
                ),
                headers=headers,
            )
            assert r_comp.status_code == 200
            comp_data = r_comp.json()["data"]
            assert comp_data["external_game"]["analyzed"] == 1

        # Monitor endpoint reflects both analyzed games.
        player_key = fetch_data["player"]["player_key"]
        r_mon = client.post(
            "/api/get_player_monitor",
            content=json.dumps({"args": [player_key], "kwargs": {}}),
            headers=headers,
        )
        assert r_mon.status_code == 200
        mon = r_mon.json()["data"]["monitor"]
        assert mon["summary"]["total_games"] == 2
        assert mon["summary"]["analyzed_games"] == 2
        assert mon["summary"]["avg_accuracy"] is not None
        assert len(mon["trend"]) == 2
        assert mon["form"]["status"] != "pending"

        # Loading an analyzed external game restores its stored Game Review on the board!
        r_load = client.post(
            "/api/load_external_game",
            content=json.dumps({"args": [ext_games[0]["id"]], "kwargs": {}}),
            headers=headers,
        )
        assert r_load.status_code == 200
        load_data = r_load.json()["data"]
        assert load_data["restored_review"] is True
        assert load_data["review"]["status"] == "complete"
        assert load_data["preferred_orientation"] == ext_games[0]["player_color"]


def test_api_load_external_game_and_sync_from_board_review(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(external_games, "_default_http_get", _mock_lichess_http)
    api = AryChessApi(db_path=tmp_path / "sync.db", public_web=True)
    try:
        fetched = api.fetch_external_player("lichess", "DrNykterstein", 5)["data"]
        ext_id = fetched["games"][0]["id"]
        loaded = api.load_external_game(ext_id)["data"]
        assert loaded["total_plies"] == 10
        assert loaded["restored_review"] is False

        # Review on the board using client review -> external game monitor syncs automatically!
        plan = api.prepare_client_review("fast", {"use_book": False})["data"]
        evals = _eval_payload(
            plan,
            {idx: 40 for idx in plan["needed_positions"]},
            plan["base_depth"],
        )
        api.complete_client_review(
            "fast", evals, {"use_book": False, "expected_signature": plan["signature"]}
        )

        mon = api.get_player_monitor(fetched["player"]["player_key"])["data"]["monitor"]
        assert mon["summary"]["analyzed_games"] == 1
        assert mon["summary"]["avg_accuracy"] is not None
    finally:
        api._shutdown()
