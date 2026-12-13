"""Browser-assisted Game Review: plan, parity with the native pipeline and SQLite."""

from __future__ import annotations

import urllib.request

import chess
import pytest

from arychess.analysis.review import ReviewRequest, ReviewSearchResult, run_game_review
from arychess.bridge.api import AryChessApi
from arychess.bridge.web_server import WebAppServer
from arychess.paths import WEB_ROOT


def assert_ok(response: dict) -> dict:
    assert response["ok"] is True, response
    assert response["error"] is None
    return response["data"]


def _first_legal_uci(fen: str) -> str:
    return next(iter(chess.Board(fen).legal_moves)).uci()


def _payload(plan: dict, values: dict[int, int], depth: int, best: dict[int, str] | None = None) -> dict:
    """A browser payload shaped like ``wasmEngine.runReviewSearch`` output."""

    best = best or {}
    terminals = set(plan["terminal_positions"])
    payload = {}
    for index in plan["needed_positions"]:
        if index in terminals:
            continue
        fen = plan["fens"][index]
        payload[str(index)] = {
            "lines": [
                {
                    "rank": 1,
                    "uci": best.get(index, _first_legal_uci(fen)),
                    "score_cp": values[index],
                }
            ],
            "depth": depth,
            "multipv": 1,
            "time_ms": 4,
        }
    return payload


def _slim(report: dict) -> list[tuple]:
    return [
        (move["ply"], move["classification"], round(float(move["cp_loss"]), 6), round(float(move["accuracy"]), 6))
        for move in report["moves"]
    ]


def test_prepare_returns_the_real_work_plan() -> None:
    api = AryChessApi()
    try:
        assert_ok(api.new_game("pass_play"))
        for uci in ("e2e4", "e7e5", "g1f3"):
            assert_ok(api.make_move(uci))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))

        assert plan["base_depth"] == 10
        assert plan["confirm_depth"] == 12
        assert plan["multipv"] == 3
        assert plan["last_book_ply"] == 0
        assert plan["needed_positions"] == [0, 1, 2, 3]
        assert plan["terminal_positions"] == []
        assert len(plan["fens"]) == 4
    finally:
        api._shutdown()


def test_client_report_matches_the_native_pipeline() -> None:
    api = AryChessApi()
    try:
        assert_ok(api.new_game("pass_play"))
        for uci in ("e2e4", "e7e5", "g1f3", "b8c6"):
            assert_ok(api.make_move(uci))
        state = assert_ok(api.get_game_state())
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))
        values = {0: 20, 1: 40, 2: 90, 3: 80, 4: 90}
        evals = _payload(plan, values, plan["base_depth"])

        result = assert_ok(
            api.complete_client_review("fast", evals, {"use_book": False})
        )
        assert result["confirmed"] is False

        by_fen = {
            plan["fens"][index]: ReviewSearchResult(
                lines=[
                    {
                        "rank": 1,
                        "uci": evals[str(index)]["lines"][0]["uci"],
                        "score_cp": values[index],
                    }
                ],
                depth=plan["base_depth"],
                time_ms=4,
            )
            for index in plan["needed_positions"]
        }

        def search(board: chess.Board, depth: int, multipv: int) -> ReviewSearchResult:
            return by_fen[board.fen()]

        direct = run_game_review(
            ReviewRequest(
                game_id=state["game_id"],
                start_fen=state["start_fen"],
                moves=tuple(move["uci"] for move in state["moves"]),
                preset="fast",
                use_book=False,
            ),
            search,
            confirm=False,
        )

        assert _slim(result["report"]) == _slim(direct)
        assert result["report"]["summary"]["counts"] == direct["summary"]["counts"]
        assert result["report"]["summary"]["accuracy"] == direct["summary"]["accuracy"]
        assert result["report"]["summary"]["acpl"] == direct["summary"]["acpl"]
    finally:
        api._shutdown()


def test_pass_two_confirms_brilliant_and_saves_the_review() -> None:
    start = "6k1/8/6p1/8/8/8/8/3Q2K1 w - - 0 1"
    api = AryChessApi()
    try:
        assert_ok(api.load_fen(start))
        assert_ok(api.make_move("d1h5"))
        game_id = assert_ok(api.get_game_state())["game_id"]
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))
        base = _payload(plan, {0: 350, 1: 200}, plan["base_depth"], best={0: "d1h5"})

        confirmation = assert_ok(
            api.find_review_confirm_positions("fast", base, {"use_book": False})
        )
        assert confirmation["confirm_depth"] == 12
        assert confirmation["needed_positions"] == [0, 1]
        assert [item["index"] for item in confirmation["positions"]] == [0, 1]

        deeper = _payload(plan, {0: 300, 1: 150}, plan["confirm_depth"], best={0: "d1h5"})
        result = assert_ok(
            api.complete_client_review(
                "fast",
                base,
                {"use_book": False, "confirm_evals": deeper},
            )
        )

        report = result["report"]
        assert result["confirmed"] is True
        assert report["moves"][0]["classification"] == "brilliant"
        assert report["moves"][0]["confirmed"] is True
        assert report["totals"]["confirmed_positions"] == 2

        stored = api._store.get_review(game_id)
        assert stored is not None
        assert stored["report"]["signature"] == report["signature"]
        assert stored["report"]["summary"]["counts"]["brilliant"] == 1
    finally:
        api._shutdown()


def test_complete_rejects_missing_browser_searches() -> None:
    api = AryChessApi()
    try:
        assert_ok(api.new_game("pass_play"))
        assert_ok(api.make_move("e2e4"))
        response = api.complete_client_review("fast", {}, {"use_book": False})
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_input"
    finally:
        api._shutdown()


def test_confirm_positions_rejects_missing_browser_searches() -> None:
    api = AryChessApi()
    try:
        assert_ok(api.new_game("pass_play"))
        for uci in ("e2e4", "e7e5"):
            assert_ok(api.make_move(uci))
        response = api.find_review_confirm_positions("fast", {}, {"use_book": False})
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_input"
        assert response["error"]["details"]["missing_positions"]
    finally:
        api._shutdown()


def test_wasm_is_served_with_the_right_mime_type() -> None:
    api = AryChessApi()
    server = WebAppServer(WEB_ROOT, api, port=0)
    server.start()
    try:
        with urllib.request.urlopen(
            f"{server.url}assets/vendor/stockfish/stockfish-lite.wasm", timeout=15
        ) as response:
            assert response.status == 200
            assert response.headers.get_content_type() == "application/wasm"
            assert response.read(4) == b"\x00asm"
    finally:
        server.stop()
        api._shutdown()


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"lines": [{"rank": "first", "uci": "e2e4", "score_cp": 15}], "depth": 10},
        {"lines": [{"rank": True, "uci": "e2e4", "score_cp": 15}], "depth": 10},
        {"lines": [{"rank": float("nan"), "uci": "e2e4", "score_cp": 15}], "depth": 10},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15}], "depth": 10, "nodes": "many"},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15}], "depth": 10, "nodes": True},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15}], "depth": 10, "time_ms": "fast"},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15}], "depth": 10, "multipv": False},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15, "win_prob_white": float("nan")}], "depth": 10},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15, "win_prob_white": float("inf")}], "depth": 10},
        {"lines": [{"rank": 1, "uci": "e2e4", "score_cp": 15, "win_prob_white": True}], "depth": 10},
        {
            "lines": [{"rank": idx, "uci": "e2e4", "score_cp": 15} for idx in range(1, 12)],
            "depth": 10,
        },
    ],
)
def test_client_review_rejects_malformed_or_oversized_payloads(bad_entry: dict) -> None:
    api = AryChessApi(db_path=":memory:")
    try:
        assert_ok(api.new_game("pass_play"))
        assert_ok(api.make_move("e2e4"))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))
        payload = _payload(plan, {0: 15, 1: 20}, plan["base_depth"])
        payload["0"] = bad_entry

        response = api.complete_client_review("fast", payload, {"use_book": False})
        assert response["ok"] is False
        assert response["error"]["code"] == "invalid_input"
    finally:
        api._shutdown()


def test_client_review_caps_pv_length_at_32() -> None:
    from arychess.analysis.review import search_results_from_payload

    request = ReviewRequest(
        game_id="pv-cap",
        start_fen=chess.STARTING_FEN,
        moves=("e2e4",),
        preset="fast",
        use_book=False,
    )
    shuttle = ["g1f3", "g8f6", "f3g1", "f6g8"]
    long_pv = (shuttle * 13)[:50]
    parsed = search_results_from_payload(
        request,
        {
            "0": {
                "lines": [{"rank": 1, "uci": "g1f3", "score_cp": 20, "pv_uci": long_pv}],
                "depth": 10,
            }
        },
    )
    assert len(parsed[0].lines[0]["pv_uci"]) == 32


def _request_at_start() -> ReviewRequest:
    return ReviewRequest(
        game_id="forgery-check",
        start_fen=chess.STARTING_FEN,
        moves=("e2e4",),
        preset="fast",
        use_book=False,
    )


def test_client_review_rejects_illegal_best_move() -> None:
    from arychess.analysis.review import search_results_from_payload

    with pytest.raises(ValueError, match="not legal"):
        search_results_from_payload(
            _request_at_start(),
            {"0": {"lines": [{"rank": 1, "uci": "e2e5", "score_cp": 0}], "depth": 10}},
        )


def test_client_review_rejects_illegal_pv_continuation() -> None:
    from arychess.analysis.review import search_results_from_payload

    with pytest.raises(ValueError, match="not legal"):
        search_results_from_payload(
            _request_at_start(),
            {
                "0": {
                    "lines": [
                        {"rank": 1, "uci": "g1f3", "score_cp": 20, "pv_uci": ["g1f3", "g1f3"]}
                    ],
                    "depth": 10,
                }
            },
        )


def test_client_review_win_prob_derived_from_score_not_client() -> None:
    from arychess.analysis.review import search_results_from_payload
    from arychess.analysis.winprob import review_win_probability

    parsed = search_results_from_payload(
        _request_at_start(),
        {
            "0": {
                "lines": [
                    {"rank": 1, "uci": "e2e4", "score_cp": 0, "win_prob_white": 100.0}
                ],
                "depth": 10,
            }
        },
    )
    assert parsed[0].lines[0]["win_prob_white"] == pytest.approx(
        review_win_probability(0)
    )


def test_client_review_rejects_mismatched_expected_signature() -> None:
    api = AryChessApi(db_path=":memory:")
    try:
        assert_ok(api.new_game("pass_play"))
        assert_ok(api.make_move("e2e4"))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))
        evals = _payload(plan, {0: 20, 1: 20}, plan["base_depth"])

        # Game mutates after plan was generated.
        assert_ok(api.make_move("e7e5"))

        confirm_resp = api.find_review_confirm_positions(
            "fast",
            evals,
            {"use_book": False, "expected_signature": plan["signature"]},
        )
        assert confirm_resp["ok"] is False
        assert confirm_resp["error"]["code"] == "invalid_input"
        assert "changed" in confirm_resp["error"]["message"].lower()

        complete_resp = api.complete_client_review(
            "fast",
            evals,
            {"use_book": False, "expected_signature": plan["signature"]},
        )
        assert complete_resp["ok"] is False
        assert complete_resp["error"]["code"] == "invalid_input"
        assert "changed" in complete_resp["error"]["message"].lower()
    finally:
        api._shutdown()


def test_partial_confirm_evals_preserves_round_one_and_never_falsifies_round_two() -> None:
    # 1. Qh5 Kf8: Round 1 confirms ply 1 (positions 0 and 1); deeper eval at
    # position 1 reveals ply 2 (Kf8) as a Great candidate needing position 2,
    # which is intentionally absent from confirm_evals.
    start = "6k1/8/6p1/8/8/8/8/3Q2K1 w - - 0 1"
    api = AryChessApi(db_path=":memory:")
    try:
        assert_ok(api.load_fen(start))
        assert_ok(api.make_move("d1h5"))
        assert_ok(api.make_move("g8f8"))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))

        base_evals = {
            "0": {
                "lines": [{"rank": 1, "uci": "d1h5", "score_cp": 350}],
                "depth": plan["base_depth"],
                "multipv": 1,
                "time_ms": 4,
            },
            "1": {
                "lines": [
                    {"rank": 1, "uci": "g8f8", "score_cp": 200},
                    {"rank": 2, "uci": "g8g7", "score_cp": 195},
                ],
                "depth": plan["base_depth"],
                "multipv": 2,
                "time_ms": 4,
            },
            "2": {
                "lines": [{"rank": 1, "uci": "h5h8", "score_cp": 0}],
                "depth": plan["base_depth"],
                "multipv": 1,
                "time_ms": 4,
            },
        }
        round_one = assert_ok(
            api.find_review_confirm_positions(
                "fast",
                base_evals,
                {"use_book": False, "expected_signature": plan["signature"]},
            )
        )
        assert round_one["needed_positions"] == [0, 1]

        # Supply deeper Pass-2 evals ONLY for positions 0 and 1 (not 2).
        confirm_evals = {
            "0": {
                "lines": [{"rank": 1, "uci": "d1h5", "score_cp": 300}],
                "depth": plan["confirm_depth"],
                "multipv": 1,
                "time_ms": 6,
            },
            "1": {
                "lines": [
                    {"rank": 1, "uci": "g8f8", "score_cp": 0},
                    {"rank": 2, "uci": "g8g7", "score_cp": 250},
                ],
                "depth": plan["confirm_depth"],
                "multipv": 2,
                "time_ms": 6,
            },
        }
        result = assert_ok(
            api.complete_client_review(
                "fast",
                base_evals,
                {
                    "use_book": False,
                    "expected_signature": plan["signature"],
                    "confirm_evals": confirm_evals,
                },
            )
        )
        report = result["report"]
        assert result["confirmed"] is False
        assert report["totals"]["confirmed_positions"] == 2
        # Move 1 was validly confirmed in Round 1 and must stay confirmed.
        assert report["moves"][0]["classification"] == "brilliant"
        assert report["moves"][0]["confirmed"] is True
        # Move 2 surfaced in Round 2 without confirm_evals[2] and must stay unconfirmed.
        assert report["moves"][1]["classification"] == "great"
        assert report["moves"][1]["confirmed"] is False
        assert report["moves"][1]["needs_confirmation"] is True
    finally:
        api._shutdown()


def test_partial_confirm_evals_preserves_round_one_when_round_two_triggers_cancel() -> None:
    # Reverse direction: Round 1 confirms ply 2 (positions 1 and 2); deeper
    # eval at position 1 lifts ply 1 (Qh5) into Brilliant in Round 2, which
    # requests missing position 0 and must preserve ply 2's confirmation.
    start = "6k1/8/6p1/8/8/8/8/3Q2K1 w - - 0 1"
    api = AryChessApi(db_path=":memory:")
    try:
        assert_ok(api.load_fen(start))
        assert_ok(api.make_move("d1h5"))
        assert_ok(api.make_move("g8f8"))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))

        base_evals = {
            "0": {
                "lines": [{"rank": 1, "uci": "d1h5", "score_cp": 300}],
                "depth": plan["base_depth"],
                "multipv": 1,
                "time_ms": 4,
            },
            "1": {
                "lines": [
                    {"rank": 1, "uci": "g8f8", "score_cp": -100},
                    {"rank": 2, "uci": "g8g7", "score_cp": 200},
                ],
                "depth": plan["base_depth"],
                "multipv": 2,
                "time_ms": 4,
            },
            "2": {
                "lines": [{"rank": 1, "uci": "h5h8", "score_cp": -100}],
                "depth": plan["base_depth"],
                "multipv": 1,
                "time_ms": 4,
            },
        }
        round_one = assert_ok(
            api.find_review_confirm_positions("fast", base_evals, {"use_book": False})
        )
        assert round_one["needed_positions"] == [1, 2]

        confirm_evals = {
            "1": {
                "lines": [
                    {"rank": 1, "uci": "g8f8", "score_cp": 0},
                    {"rank": 2, "uci": "g8g7", "score_cp": 250},
                ],
                "depth": plan["confirm_depth"],
                "multipv": 2,
                "time_ms": 6,
            },
            "2": {
                "lines": [{"rank": 1, "uci": "h5h8", "score_cp": 0}],
                "depth": plan["confirm_depth"],
                "multipv": 1,
                "time_ms": 6,
            },
        }
        result = assert_ok(
            api.complete_client_review(
                "fast",
                base_evals,
                {"use_book": False, "confirm_evals": confirm_evals},
            )
        )
        report = result["report"]
        assert result["confirmed"] is False
        assert report["totals"]["confirmed_positions"] == 2
        assert report["moves"][1]["classification"] == "great"
        assert report["moves"][1]["confirmed"] is True
        assert report["moves"][0]["classification"] == "brilliant"
        assert report["moves"][0]["confirmed"] is False
        assert report["moves"][0]["needs_confirmation"] is True
    finally:
        api._shutdown()


def test_partial_round_one_confirm_evals_does_not_falsify_move_one() -> None:
    start = "6k1/8/6p1/8/8/8/8/3Q2K1 w - - 0 1"
    api = AryChessApi(db_path=":memory:")
    try:
        assert_ok(api.load_fen(start))
        assert_ok(api.make_move("d1h5"))
        plan = assert_ok(api.prepare_client_review("fast", {"use_book": False}))
        base = _payload(plan, {0: 350, 1: 200}, plan["base_depth"], best={0: "d1h5"})
        # Provide ONLY position 0 (missing position 1).
        partial = _payload(
            {**plan, "needed_positions": [0]},
            {0: 300},
            plan["confirm_depth"],
            best={0: "d1h5"},
        )
        result = assert_ok(
            api.complete_client_review(
                "fast",
                base,
                {"use_book": False, "confirm_evals": partial},
            )
        )
        assert result["confirmed"] is False
        assert result["report"]["moves"][0]["classification"] == "brilliant"
        assert result["report"]["moves"][0]["confirmed"] is False
        assert result["report"]["moves"][0]["needs_confirmation"] is True
    finally:
        api._shutdown()


def test_client_review_rejects_games_exceeding_400_plies() -> None:
    import chess.pgn

    board = chess.Board()
    game = chess.pgn.Game()
    node = game
    # Build a valid 402-ply game without triggering draws (advance a pawn
    # whenever halfmove_clock nears 50, and prefer non-repeating moves).
    for _ in range(402):
        candidates = list(board.legal_moves)
        chosen = None
        for move in candidates:
            board.push(move)
            is_draw = (
                board.is_game_over(claim_draw=False)
                or board.is_repetition(2)
                or (board.halfmove_clock >= 80)
            )
            board.pop()
            if not is_draw:
                chosen = move
                break
        if chosen is None:
            for move in candidates:
                board.push(move)
                ok = not board.is_game_over(claim_draw=False)
                board.pop()
                if ok:
                    chosen = move
                    break
        assert chosen is not None
        board.push(chosen)
        node = node.add_variation(chosen)

    api = AryChessApi(db_path=":memory:")
    try:
        loaded = assert_ok(api.load_pgn(str(game)))
        assert loaded["total_plies"] == 402
        for resp in (
            api.prepare_client_review("fast"),
            api.start_game_review("fast"),
        ):
            assert resp["ok"] is False
            assert resp["error"]["code"] == "invalid_input"
            assert "400" in resp["error"]["message"]
    finally:
        api._shutdown()
