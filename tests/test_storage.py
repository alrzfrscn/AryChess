"""SQLite archive: auto-save, review reports, restore, export and reset."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from arychess.analysis.review import line_signature
from arychess.bridge.api import AryChessApi
from arychess.models.samples import SAMPLES


@pytest.fixture
def api(tmp_path: Path) -> AryChessApi:
    return AryChessApi(db_path=tmp_path / "archive.db")


def _fools_mate(api: AryChessApi, white: str = "White", black: str = "Black") -> dict:
    api.new_game("pass_play", {"white_name": white, "black_name": black})
    for move in ("f3", "e5", "g4", "Qh4#"):
        api.make_move(move)
    return api.get_game_state()["data"]


def _report(game: dict, *, preset: str = "standard") -> dict:
    signature = line_signature(
        game["game_id"], game["start_fen"], [move["uci"] for move in game["moves"]]
    )
    return {
        "available": True,
        "schema_version": 2,
        "phase": 4,
        "status": "complete",
        "game_id": game["game_id"],
        "signature": signature,
        "preset": preset,
        "preset_label": "Standard",
        "engine": {"name": "Stockfish", "depth": 14, "confirm_depth": 16},
        "players": {"white": "White", "black": "Black"},
        "result": "0-1",
        "opening": {"eco": "C20", "name": "King's Pawn Game"},
        "totals": {"plies": len(game["moves"]), "counts": {"brilliant": 1, "blunder": 2}},
        "summary": {
            "accuracy": {"white": 72.5, "black": 88.25},
            "acpl": {"white": 45.0, "black": 18.5},
            "acpl_trimmed": {"white": 40.0, "black": 15.0},
            "estimated_elo": {"white": 1100, "black": 1450},
            "counts": {"brilliant": 1, "blunder": 2},
        },
        "progress": {"done": 4, "total": 4, "phase": "complete", "percent": 100.0},
        "timing": {"started_at": "2026-11-04T10:00:00Z", "finished_at": "2026-11-04T10:00:05Z"},
    }


def test_terminal_game_is_auto_saved(api: AryChessApi) -> None:
    game = _fools_mate(api, "Morphy", "Anderssen")

    archive = api.list_archived_games()["data"]
    assert archive["total"] == 1
    row = archive["games"][0]
    assert row["game_id"] == game["game_id"]
    assert row["termination_state"] == "checkmate"
    assert row["termination_reason"] == "checkmate"
    assert row["winner"] == "black"
    assert row["result"] == "0-1"
    assert row["total_plies"] == 4
    assert row["white_name"] == "Morphy"
    assert "pgn" not in row
    exported = api.export_archive_pgn([row["game_id"]])["data"]["pgn"]
    assert "Qh4#" in exported
    assert archive["stats"]["black_wins"] == 1
    assert archive["db_info"]["path"].endswith("archive.db")
    assert archive["db_info"]["size_bytes"] > 0


def test_pgn_import_is_auto_saved(api: AryChessApi) -> None:
    state = api.load_pgn(SAMPLES[0]["text"])["data"]
    archive = api.list_archived_games()["data"]
    assert archive["total"] == 1
    row = archive["games"][0]
    assert row["game_id"] == state["game_id"]
    assert row["source"] == "pgn"
    assert row["total_plies"] == state["total_plies"]
    assert "pgn" not in row
    exported = api.export_archive_pgn([row["game_id"]])["data"]["pgn"]
    assert "Paul Morphy" in exported


def test_save_current_game_is_idempotent(api: AryChessApi) -> None:
    api.new_game("pass_play", {"white_name": "Solo", "black_name": "Rival"})
    api.make_move("e4")
    api.make_move("e5")
    assert api.save_current_game()["data"]["saved"] is True
    assert api.save_current_game()["data"]["saved"] is True

    archive = api.list_archived_games()["data"]
    assert archive["total"] == 1
    assert archive["games"][0]["total_plies"] == 2


def test_list_filters_search_and_paging(api: AryChessApi) -> None:
    _fools_mate(api, "Alpha", "Beta")
    api.new_game("pass_play", {"white_name": "Gamma", "black_name": "Delta"})
    api.make_move("e4")
    api.make_move("e5")
    api.save_current_game()

    archive = api.list_archived_games()["data"]
    assert archive["total"] == 2

    first_page = api.list_archived_games(limit=1, offset=0)["data"]
    assert len(first_page["games"]) == 1
    second_page = api.list_archived_games(limit=1, offset=1)["data"]
    assert second_page["games"][0]["game_id"] != first_page["games"][0]["game_id"]

    searched = api.list_archived_games(query="Gamma")["data"]
    assert searched["total"] == 1
    assert searched["games"][0]["white_name"] == "Gamma"

    filtered = api.list_archived_games(mode="import")["data"]
    assert filtered["total"] == 0


def test_review_report_persistence_and_restore(api: AryChessApi) -> None:
    game = _fools_mate(api)
    report = _report(game)

    # Simulate a completed Game Review arriving from the coordinator.
    api._engine.restore_review(report, signature=report["signature"], preset="standard")
    payload = api.get_game_review()["data"]
    assert payload["review"]["status"] == "complete"
    assert payload["report"]["summary"]["accuracy"]["white"] == 72.5

    archive = api.list_archived_games()["data"]
    row = archive["games"][0]
    assert row["review_signature"] == report["signature"]
    assert row["review_preset"] == "standard"
    assert row["white_accuracy"] == 72.5
    assert row["black_accuracy"] == 88.25
    assert row["white_acpl"] == 45.0
    assert row["black_acpl"] == 18.5
    assert row["white_estimated_elo"] == 1100
    assert row["black_estimated_elo"] == 1450
    assert row["brilliant_count"] == 1
    assert row["blunder_count"] == 2
    assert row["opening_eco"] == "C20"
    assert row["opening_name"] == "King's Pawn Game"
    assert archive["stats"]["reviewed"] == 1

    # Loading the row resets the coordinator, then restores the stored report.
    loaded = api.load_archived_game(game["game_id"])["data"]
    assert loaded["restored_review"] is True
    assert loaded["game_id"] == game["game_id"]
    assert loaded["total_plies"] == 4
    assert loaded["status"]["state"] == "checkmate"

    restored = api.get_game_review()["data"]
    assert restored["review"]["status"] == "complete"
    assert restored["report"]["signature"] == report["signature"]
    assert restored["report"]["summary"]["accuracy"]["black"] == 88.25
    assert restored["review"]["summary"]["acpl"]["white"] == 45.0


def test_archive_stats_trend_and_eco_search(api: AryChessApi) -> None:
    game = _fools_mate(api, "Trend White", "Trend Black")
    report = _report(game)
    api._engine.restore_review(report, signature=report["signature"], preset="standard")
    api.get_game_review()

    archive = api.list_archived_games()["data"]
    stats = archive["stats"]
    assert stats["avg_accuracy"] == 80.4
    assert stats["peak_elo"] == 1450
    assert stats["reviewed"] == 1

    trend = archive["trend"]
    assert len(trend) == 1
    assert trend[0]["game_id"] == game["game_id"]
    assert trend[0]["accuracy"] == 80.4
    assert trend[0]["estimated_elo"] == 1450

    for query in ("C20", "King's Pawn", "Trend White"):
        found = api.list_archived_games(query=query)["data"]
        assert found["total"] == 1, query
        assert found["games"][0]["game_id"] == game["game_id"]


def test_rearchive_preserves_review_metrics(api: AryChessApi) -> None:
    game = _fools_mate(api, "Keep White", "Keep Black")
    report = _report(game)
    api._engine.restore_review(report, signature=report["signature"], preset="standard")
    api.get_game_review()

    # Opening another game re-archives the current line without review fields.
    api.new_game("pass_play", {"white_name": "Next White", "black_name": "Next Black"})
    api.save_current_game()

    row = api._store.get_game(game["game_id"])
    assert row is not None
    assert row["white_accuracy"] == 72.5
    assert row["black_accuracy"] == 88.25
    assert row["white_estimated_elo"] == 1100
    assert row["black_estimated_elo"] == 1450
    assert row["brilliant_count"] == 1
    assert row["review_signature"] == report["signature"]
    assert api.list_archived_games()["data"]["stats"]["reviewed"] == 1


def test_archived_review_is_available_without_replaying_moves(api: AryChessApi) -> None:
    game = _fools_mate(api)
    report = _report(game)
    api._engine.restore_review(report, signature=report["signature"], preset="standard")
    api.get_game_review()

    # A fresh API on the same database behaves like a relaunch.
    reopened = AryChessApi(db_path=api._store.path)
    try:
        state = reopened.load_archived_game(game["game_id"])["data"]
        assert state["restored_review"] is True
        payload = reopened.get_game_review()["data"]
        assert payload["report"]["game_id"] == game["game_id"]
        assert payload["review"]["status"] == "complete"
    finally:
        reopened._shutdown()


def test_export_archive_pgn_batch(api: AryChessApi) -> None:
    first = _fools_mate(api, "Export One", "Export Two")
    api.new_game("pass_play", {"white_name": "Export Three", "black_name": "Export Four"})
    api.make_move("e4")
    api.make_move("e5")
    api.save_current_game()
    second_id = api.get_game_state()["data"]["game_id"]

    batch = api.export_archive_pgn([first["game_id"], second_id])["data"]
    assert batch["count"] == 2
    assert batch["filename"].startswith("arychess-archive-")
    assert batch["filename"].endswith(".pgn")
    assert "Export One" in batch["pgn"]
    assert "Export Three" in batch["pgn"]

    everything = api.export_archive_pgn()["data"]
    assert everything["count"] == 2


def test_delete_one_game_then_clear_the_archive(api: AryChessApi) -> None:
    first = _fools_mate(api)
    api.new_game("pass_play", {"white_name": "Keep", "black_name": "Me"})
    api.make_move("e4")
    api.make_move("e5")
    api.save_current_game()

    deleted = api.delete_archived_game(first["game_id"])["data"]
    assert deleted["deleted"] is True
    assert api.list_archived_games()["data"]["total"] == 1

    cleared = api.clear_game_archive()["data"]
    assert cleared["deleted"] == 1
    archive = api.list_archived_games()["data"]
    assert archive["total"] == 0
    assert archive["games"] == []
    assert archive["stats"]["total"] == 0


def test_load_missing_archive_returns_structured_error(api: AryChessApi) -> None:
    response = api.load_archived_game("does-not-exist")
    assert response["ok"] is False
    assert response["error"]["code"] == "invalid_input"


def test_cleared_archive_is_not_rearchived_by_new_game(api: AryChessApi) -> None:
    _fools_mate(api)
    assert api.clear_game_archive()["data"]["deleted"] == 1
    assert api.list_archived_games()["data"]["total"] == 0

    api.new_game("pass_play")
    api.engine_poll()
    assert api.list_archived_games()["data"]["total"] == 0


def test_custom_clock_survives_a_timeout_archive(tmp_path: Path) -> None:
    api = AryChessApi(db_path=tmp_path / "clock.db")
    try:
        api.new_game(
            "pass_play",
            {"time_control": {"initial_ms": 120, "increment_ms": 30, "label": "Practice"}},
        )
        time.sleep(0.3)
        polled = api.engine_poll()["data"]
        assert polled["state"]["status"]["state"] == "timeout"

        row = api.list_archived_games()["data"]["games"][0]
        assert row["termination_state"] == "timeout"
        loaded = api.load_archived_game(row["game_id"])["data"]
        assert loaded["status"]["state"] == "timeout"
        assert loaded["clocks"]["enabled"] is True
        assert loaded["clocks"]["initial_ms"] == 120
        assert loaded["clocks"]["increment_ms"] == 30
        assert loaded["clocks"]["running"] is False
        assert loaded["clocks"]["white_ms"] == 0
    finally:
        api._shutdown()


def test_reset_game_generates_new_id_and_does_not_overwrite_archive(tmp_path: Path) -> None:
    api = AryChessApi(db_path=tmp_path / "reset.db")
    try:
        first = _fools_mate(api, "First White", "First Black")
        old_id = first["game_id"]
        report = _report(first)
        api._engine.restore_review(report, signature=report["signature"], preset="standard")
        api.get_game_review()

        reset_state = api.reset_game()["data"]
        new_id = reset_state["game_id"]
        assert new_id != old_id
        assert api.get_game_review()["data"]["review"]["status"] == "idle"

        for move in ("e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6", "Qxf7#"):
            api.make_move(move)

        archive = api.list_archived_games()["data"]
        assert archive["total"] == 2
        by_id = {row["game_id"]: row for row in archive["games"]}
        assert old_id in by_id
        assert new_id in by_id
        assert by_id[old_id]["white_name"] == "First White"
        assert by_id[old_id]["review_signature"] == report["signature"]
        assert by_id[new_id]["review_signature"] is None
    finally:
        api._shutdown()


def test_migrate_upgrades_pre_client_id_schema_with_proper_types(tmp_path: Path) -> None:
    import sqlite3
    from arychess.storage.db import GAME_COLUMNS, GameStore

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE games (
            game_id TEXT PRIMARY KEY,
            created_at TEXT,
            updated_at TEXT,
            mode TEXT,
            result TEXT,
            pgn TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO games (game_id, created_at, updated_at, mode, result, pgn) "
        "VALUES ('old1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'pass_play', '1-0', '1. e4 *')"
    )
    conn.commit()
    conn.close()

    store = GameStore(db_path)
    try:
        cols = {row[1]: row[2] for row in store._conn.execute("PRAGMA table_info(games)")}
        assert set(GAME_COLUMNS).issubset(cols)
        assert cols["bot_elo"] == "INTEGER"
        assert cols["total_plies"] == "INTEGER"
        assert cols["white_accuracy"] == "REAL"
        assert cols["black_acpl"] == "REAL"
        assert cols["white_estimated_elo"] == "INTEGER"
        assert cols["brilliant_count"] == "INTEGER"
        assert cols["client_id"] == "TEXT"

        indexes = {row[1] for row in store._conn.execute("PRAGMA index_list(games)")}
        assert "games_client_updated" in indexes

        rows, total = store.list_games(client_id="local")
        assert total == 1
        assert rows[0]["game_id"] == "old1"
        assert rows[0]["client_id"] == "local"
    finally:
        store.close()


def test_compressed_review_round_trip_and_legacy_plain_json(tmp_path: Path) -> None:
    import json
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "reviews.db")
    try:
        store.upsert_game({"game_id": "g1", "client_id": "local", "pgn": "1. e4 *"})
        store.upsert_game({"game_id": "g2", "client_id": "local", "pgn": "1. d4 *"})

        large_report = {"game_id": "g1", "signature": "sig1", "moves": [{"ply": i} for i in range(1, 60)]}
        store.save_review(
            "g1",
            signature="sig1",
            preset="standard",
            schema_version=2,
            report=large_report,
            client_id="local",
        )
        raw_stored = store._conn.execute(
            "SELECT report_json FROM reviews WHERE game_id = 'g1'"
        ).fetchone()[0]
        assert isinstance(raw_stored, bytes)
        assert len(raw_stored) < len(json.dumps(large_report).encode("utf-8"))

        decoded = store.get_review("g1")
        assert decoded is not None
        assert decoded["report"] == large_report

        legacy_report = {"game_id": "g2", "signature": "sig2", "moves": [{"ply": 1}]}
        store._conn.execute(
            "INSERT INTO reviews (game_id, signature, preset, schema_version, completed_at, report_json) "
            "VALUES ('g2', 'sig2', 'fast', 2, '2026-01-01T00:00:00Z', ?)",
            (json.dumps(legacy_report),),
        )
        store._conn.commit()
        decoded_legacy = store.get_review("g2")
        assert decoded_legacy is not None
        assert decoded_legacy["report"] == legacy_report
    finally:
        store.close()


def test_export_archive_pgn_bulk_query_respects_client_id(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "bulk.db")
    api_a = AryChessApi(store=store, client_id="client-a")
    api_b = AryChessApi(store=store, client_id="client-b")
    try:
        g_a1 = _fools_mate(api_a, "A1 White", "A1 Black")["game_id"]
        g_b1 = _fools_mate(api_b, "B1 White", "B1 Black")["game_id"]
        g_a2 = _fools_mate(api_a, "A2 White", "A2 Black")["game_id"]

        exported = api_a.export_archive_pgn([g_a1, g_b1, g_a2, "missing"])["data"]
        assert exported["count"] == 2
        assert "A1 White" in exported["pgn"]
        assert "A2 White" in exported["pgn"]
        assert "B1 White" not in exported["pgn"]
    finally:
        api_a._detach()
        api_b._detach()
        store.close()


def test_api_responses_strip_client_id_and_conflict_returns_none(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "ownership.db")
    alice = AryChessApi(store=store, client_id="alice-secret")
    bob = AryChessApi(store=store, client_id="bob-visitor")
    try:
        game = _fools_mate(alice, "Alice", "Rival")
        saved = alice.save_current_game()["data"]
        assert saved["saved"] is True
        assert "client_id" not in saved["game"]

        listed = alice.list_archived_games()["data"]
        assert listed["total"] == 1
        assert "client_id" not in listed["games"][0]

        # Direct GameStore conflict returns None and never returns Alice's row.
        conflict = store.upsert_game(
            {"game_id": game["game_id"], "client_id": "bob-visitor", "pgn": "1. e4 *"}
        )
        assert conflict is None

        # Visitor opening Alice's shared game and saving sees no client_id and doesn't overwrite.
        bob.load_archived_game(game["game_id"])
        bob_save = bob.save_current_game()["data"]
        assert bob_save["saved"] is False
        assert bob_save["game"] is None
        row = store.get_game(game["game_id"])
        assert row is not None
        assert row["client_id"] == "alice-secret"
    finally:
        alice._detach()
        bob._detach()
        store.close()


def test_quota_prunes_oldest_games_with_cascading_reviews(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "quota.db", max_games_per_client=2)
    try:
        for idx, stamp in enumerate(
            ("2026-01-01T00:00:01Z", "2026-01-01T00:00:02Z", "2026-01-01T00:00:03Z"),
            start=1,
        ):
            gid = f"g{idx}"
            row = store.upsert_game(
                {
                    "game_id": gid,
                    "client_id": "client-a",
                    "updated_at": stamp,
                    "created_at": stamp,
                    "pgn": "1. e4 *",
                }
            )
            assert row is not None
            store.save_review(
                gid,
                signature=f"sig-{idx}",
                preset="fast",
                schema_version=2,
                report={"game_id": gid, "signature": f"sig-{idx}"},
                client_id="client-a",
            )

        # Other client's games remain untouched by client-a's quota.
        other = store.upsert_game(
            {"game_id": "other-1", "client_id": "client-b", "pgn": "1. d4 *"}
        )
        assert other is not None

        rows_a, total_a = store.list_games(client_id="client-a")
        assert total_a == 2
        assert [r["game_id"] for r in rows_a] == ["g3", "g2"]
        assert store.get_game("g1") is None
        assert store.get_review("g1") is None
        assert store.get_review("g2") is not None
        assert store.list_games(client_id="client-b")[1] == 1
    finally:
        store.close()


def test_prune_old_games_and_clear(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "retention.db")
    api = AryChessApi(store=store, client_id="client-a")
    try:
        store.upsert_game(
            {
                "game_id": "stale-1",
                "client_id": "client-a",
                "updated_at": "2020-01-01T00:00:00Z",
                "created_at": "2020-01-01T00:00:00Z",
                "pgn": "1. e4 *",
            }
        )
        store.save_review(
            "stale-1",
            signature="sig-stale",
            preset="fast",
            schema_version=2,
            report={"game_id": "stale-1"},
            client_id="client-a",
        )
        store.upsert_game(
            {"game_id": "fresh-1", "client_id": "client-a", "pgn": "1. d4 *"}
        )
        removed = store.prune_old_games(max_age_days=60)
        assert removed == 1
        assert store.get_game("stale-1") is None
        assert store.get_review("stale-1") is None
        assert store.get_game("fresh-1") is not None

        cleared = api.clear_game_archive()["data"]
        assert cleared["deleted"] == 1
        assert not hasattr(store, "vacuum")
    finally:
        api._detach()
        store.close()


def test_list_games_search_escapes_like_wildcards(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "like.db")
    try:
        store.upsert_game({"game_id": "g-percent", "client_id": "c1", "white_name": "100% Hero", "pgn": "1. e4 *"})
        store.upsert_game({"game_id": "g-plain", "client_id": "c1", "white_name": "1000 Hero", "pgn": "1. e4 *"})
        store.upsert_game({"game_id": "g-under", "client_id": "c1", "white_name": "A_B", "pgn": "1. e4 *"})
        store.upsert_game({"game_id": "g-x", "client_id": "c1", "white_name": "AXB", "pgn": "1. e4 *"})

        rows, total = store.list_games(query="%", client_id="c1")
        assert total == 1
        assert [row["game_id"] for row in rows] == ["g-percent"]

        rows, total = store.list_games(query="_", client_id="c1")
        assert total == 1
        assert [row["game_id"] for row in rows] == ["g-under"]
    finally:
        store.close()


def test_prune_oldest_games_global_cap_cascades_reviews(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "caps.db")
    try:
        for i in range(1, 6):
            stamp = f"2026-01-0{i}T00:00:00Z"
            store.upsert_game(
                {
                    "game_id": f"g{i}",
                    "client_id": f"client-{i}",
                    "created_at": stamp,
                    "updated_at": stamp,
                    "pgn": "1. e4 *",
                }
            )
            store.save_review(
                f"g{i}",
                signature=f"sig-{i}",
                preset="fast",
                schema_version=2,
                report={"game_id": f"g{i}"},
                client_id=f"client-{i}",
            )

        assert store.prune_oldest_games(2) == 3
        assert store.get_game("g1") is None
        assert store.get_game("g3") is None
        assert store.get_game("g4") is not None
        assert store.get_game("g5") is not None
        assert store.get_review("g2") is None
        assert store.get_review("g5") is not None
        assert store.list_games(limit=10)[1] == 2
    finally:
        store.close()


def test_prune_tracked_players_global_caps_cascade_external_games(tmp_path: Path) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "player-caps.db")
    try:
        old = store.upsert_tracked_player(
            {"platform": "chesscom", "username": "OldHero"},
            client_id="client-a",
            max_players_per_client=None,
        )
        fresh = store.upsert_tracked_player(
            {"platform": "chesscom", "username": "NewHero"},
            client_id="client-b",
            max_players_per_client=None,
        )
        store.upsert_external_games(
            old["player_key"],
            [{"platform": "chesscom", "username": "OldHero", "external_id": "e-old", "pgn": "1. e4 *"}],
            client_id="client-a",
        )
        store.upsert_external_games(
            fresh["player_key"],
            [{"platform": "chesscom", "username": "NewHero", "external_id": "e-new", "pgn": "1. e4 *"}],
            client_id="client-b",
        )
        with store._lock:
            store._conn.execute(
                "UPDATE tracked_players SET last_synced_at = '2020-01-01T00:00:00Z', "
                "created_at = '2020-01-01T00:00:00Z' WHERE player_key = ?",
                (old["player_key"],),
            )
            store._conn.commit()

        assert store.prune_old_tracked_players(60) == 1
        assert store.get_tracked_player(old["player_key"]) is None
        assert store.list_external_games(old["player_key"]) == []
        assert store.get_tracked_player(fresh["player_key"]) is not None
        assert len(store.list_external_games(fresh["player_key"])) == 1

        third = store.upsert_tracked_player(
            {"platform": "lichess", "username": "ThirdHero"},
            client_id="client-c",
            max_players_per_client=None,
        )
        assert store.prune_oldest_tracked_players(1) == 1
        remaining = [
            store.get_tracked_player(fresh["player_key"]),
            store.get_tracked_player(third["player_key"]),
        ]
        assert sum(row is not None for row in remaining) == 1
    finally:
        store.close()


def test_count_games_and_lightweight_list_skip_stats(tmp_path: Path, monkeypatch) -> None:
    from arychess.storage.db import GameStore

    store = GameStore(tmp_path / "count.db")
    api = AryChessApi(store=store, client_id="visitor-1")
    try:
        assert store.count_games(client_id="visitor-1") == 0
        _fools_mate(api, "Alice", "Bob")
        assert store.count_games(client_id="visitor-1") == 1
        assert store.count_games(client_id="visitor-2") == 0

        def fail_heavy(*args, **kwargs):
            raise AssertionError("lightweight count query must not run stats or trend")

        monkeypatch.setattr(store, "stats", fail_heavy)
        monkeypatch.setattr(store, "history_trend", fail_heavy)

        res = api.list_archived_games(0, 0, None, None, False)["data"]
        assert res["total"] == 1
        assert res["games"] == []
        assert "stats" not in res
        assert "trend" not in res
    finally:
        api._detach()
        store.close()
