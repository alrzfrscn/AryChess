"""Structured PyWebView JS API.

Every public method returns the same envelope so JavaScript never has to parse
Python exceptions::

    {"ok": true,  "data": {...}, "error": null}
    {"ok": false, "data": null, "error": {"code": "...", "message": "..."}}

The API owns a re-entrant lock because PyWebView can dispatch JS calls and
window lifecycle callbacks on different threads.  Phase 2 adds a single
Stockfish worker behind :class:`EngineCoordinator`; no method waits for a
search, and every result is checked against ``(game_id, revision, ply, fen)``
before it reaches the UI.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from arychess import __version__
from arychess.analysis.metrics import CLASSIFICATION_KEYS, player_metrics
from arychess.analysis.monitor import (
    build_player_monitor,
    extract_review_metrics_for_player,
)
from arychess.analysis.openings import get_default_book
from arychess.analysis.review import (
    CONFIRM_DEPTH_CAP,
    MAX_CONFIRM_ROUNDS,
    REVIEW_MULTIPV,
    REVIEW_PRESETS,
    REVIEW_SCHEMA_VERSION,
    ReviewCancelled,
    ReviewRequest,
    _PositionEval,
    _apply_evals,
    _base_record,
    _book_record,
    _chart_payload,
    _classify_record,
    _detect_opening,
    _key_moments,
    _replay,
    _store_eval,
    _terminal_result,
    _win_sequence,
    confirm_positions,
    review_plan,
    run_game_review,
    search_results_from_payload,
)
from arychess.analysis.winprob import WINPROB_VERSION, model_info
from arychess.bridge.rooms import Room, RoomManager
from arychess.engine.clock import TIME_CONTROL_PRESETS
from arychess.engine.coordinator import EngineCoordinator
from arychess.engine.errors import (
    AryChessError,
    GameOverError,
    InvalidInputError,
    InvalidModeError,
)
from arychess.engine.external_games import fetch_external_player as fetch_external_games
from arychess.engine.fen import validate_fen
from arychess.engine.pgn_io import MAX_PGN_PLIES
from arychess.engine.game import (
    DEFAULT_BOT_ELO,
    MAX_BOT_ELO,
    MIN_BOT_ELO,
    VALID_MODES,
    GameSession,
)
from arychess.engine.stockfish import (
    AnalysisCache,
    DEFAULT_DEPTH,
    DEFAULT_MULTIPV,
    ELO_PRESETS,
    StockfishManager,
)
from arychess.models.drills import drills_payload, get_drill
from arychess.models.samples import samples_payload
from arychess.storage.db import GameStore

__all__ = [
    "AryChessApi",
    "DEFAULT_PUBLIC_MAX_GAMES",
    "MAX_REVIEW_PLIES",
    "build_api_info",
    "is_public_web_env",
    "stateless_archive_count",
    "stateless_clear_game_archive",
    "stateless_complete_external_review",
    "stateless_delete_archived_game",
    "stateless_delete_tracked_player",
    "stateless_explore_openings",
    "stateless_export_archive_pgn",
    "stateless_export_pgn",
    "stateless_fetch_external_player",
    "stateless_find_external_confirm_positions",
    "stateless_get_api_info",
    "stateless_get_drills",
    "stateless_get_game_review",
    "stateless_get_player_monitor",
    "stateless_get_samples",
    "stateless_initial_game_state",
    "stateless_list_archived_games",
    "stateless_list_tracked_players",
    "stateless_prepare_external_review",
    "stateless_search_openings",
    "stateless_set_analysis_options",
]

logger = logging.getLogger(__name__)

DEFAULT_PUBLIC_MAX_GAMES = 100
MAX_REVIEW_PLIES = 400
_ANALYSIS_DEFAULTS = {
    "enabled": True,
    "arrows": False,
    "depth": DEFAULT_DEPTH,
    "multipv": DEFAULT_MULTIPV,
}


def is_public_web_env() -> bool:
    """Return True when ``ARYCHESS_PUBLIC`` enables public-web hardening."""

    return os.environ.get("ARYCHESS_PUBLIC", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _strip_client_id(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {key: value for key, value in record.items() if key != "client_id"}


def _ok_envelope(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data, "error": None}


def _error_envelope(exc: AryChessError) -> dict[str, Any]:
    return {"ok": False, "data": None, "error": exc.to_dict()}


def _run_stateless(operation: Callable[[], Any]) -> dict[str, Any]:
    try:
        return _ok_envelope(operation())
    except AryChessError as exc:
        logger.info("API rejected request: %s (%s)", exc.message, exc.code)
        return _error_envelope(exc)
    except Exception:  # pragma: no cover - defensive boundary
        logger.exception("Unexpected API failure")
        return {
            "ok": False,
            "data": None,
            "error": {
                "code": "internal_error",
                "message": "The chess backend hit an unexpected error.",
            },
        }


def _db_info_payload(store: GameStore | None, *, public_web: bool) -> dict[str, Any]:
    if store is None:
        return {"size_bytes": 0} if public_web else {"path": "", "size_bytes": 0}
    info = store.db_info()
    if public_web:
        return {"size_bytes": info.get("size_bytes", 0)}
    return info


def _sanitize_engine_payload(
    engine_payload: Mapping[str, Any], *, public_web: bool
) -> dict[str, Any]:
    payload = dict(engine_payload)
    if public_web:
        for hidden_key in ("path", "candidates", "requested", "error"):
            payload.pop(hidden_key, None)
        payload["available"] = False
        payload["configurable"] = False
        payload["status"] = "disabled"
        payload["source"] = "disabled"
        payload["last_error"] = None
        payload["message"] = (
            "Server-side Stockfish is disabled in public web mode. Use browser WASM."
        )
        payload["note"] = (
            "Server-side Stockfish is disabled in public web mode. Use browser WASM."
        )
    return payload


def _parse_analysis_options(
    options: Mapping[str, Any] | None, current: Mapping[str, Any]
) -> dict[str, Any]:
    if options is not None and not isinstance(options, Mapping):
        raise InvalidInputError("Analysis options must be an object.")
    merged = dict(current)
    incoming = options or {}
    if "enabled" in incoming:
        if not isinstance(incoming["enabled"], bool):
            raise InvalidInputError("Analysis enabled must be true or false.")
        merged["enabled"] = incoming["enabled"]
    if "arrows" in incoming:
        if not isinstance(incoming["arrows"], bool):
            raise InvalidInputError("Arrow enabled must be true or false.")
        merged["arrows"] = incoming["arrows"]
    if "depth" in incoming:
        if isinstance(incoming["depth"], bool):
            raise InvalidInputError("Analysis depth must be a number from 8 to 30.")
        try:
            depth = int(incoming["depth"])
        except (TypeError, ValueError) as exc:
            raise InvalidInputError("Analysis depth must be a number from 8 to 30.") from exc
        if depth < 8 or depth > 30:
            raise InvalidInputError(
                "Analysis depth must be from 8 to 30.",
                details={"depth": depth},
            )
        merged["depth"] = depth
    if "multipv" in incoming:
        if isinstance(incoming["multipv"], bool):
            raise InvalidInputError("MultiPV must be from 1 to 5.")
        try:
            multipv = int(incoming["multipv"])
        except (TypeError, ValueError) as exc:
            raise InvalidInputError("MultiPV must be from 1 to 5.") from exc
        if multipv < 1 or multipv > 5:
            raise InvalidInputError("MultiPV must be from 1 to 5.", details={"multipv": multipv})
        merged["multipv"] = multipv
    return merged


class _DisabledEngineWorker:
    """No-op worker substitute when server-side Stockfish is disabled."""

    available = False
    path = None
    name = "Stockfish"
    version = None

    def __init__(self) -> None:
        self.cache = AnalysisCache(max_entries=16)

    def set_listener(self, owner: str, listener: Any) -> None:
        pass

    def release_owner(self, owner: str) -> None:
        pass

    def set_callbacks(self, **kwargs: Any) -> None:
        pass

    def set_active_token(self, token: Any, owner: str = "local") -> None:
        pass

    def ensure_started(self) -> bool:
        return False

    def stop(self, timeout: float = 0.0) -> None:
        pass

    def cancel_review(self, owner: str = "local") -> None:
        pass

    def review_run_id(self, owner: str = "local") -> int | None:
        return None

    def submit_analysis(self, *args: Any, **kwargs: Any) -> str:
        return "unavailable"

    def submit_bot(self, *args: Any, **kwargs: Any) -> str:
        return "unavailable"

    def submit_review(self, *args: Any, **kwargs: Any) -> str:
        return "unavailable"

    def configure_path(self, path: Any) -> dict[str, Any]:
        return self.status_payload()

    def status_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "source": "disabled",
            "available": False,
            "status": "disabled",
            "status_label": "Browser engine mode",
            "message": "Server-side Stockfish is disabled in public web mode. Use browser WASM.",
            "last_error": None,
            "threads": 0,
            "hash_mb": 0,
            "jobs": {"queued": 0, "running": None},
            "cache": self.cache.stats(),
        }


class _ScoutWorkerListener:
    """Adapter routing StockfishManager review callbacks to AryChessApi scout state."""

    def __init__(self, api: "AryChessApi") -> None:
        self._api = api

    def _on_review_progress(self, payload: Mapping[str, Any]) -> None:
        self._api._on_scout_review_progress(payload)

    def _on_review_complete(self, payload: Mapping[str, Any]) -> None:
        self._api._on_scout_review_complete(payload)

    def _on_error(self, message: str) -> None:
        self._api._on_scout_review_error(message)


class AryChessApi:
    """The object exposed to JavaScript as ``window.pywebview.api``."""

    PHASE = 4

    def __init__(
        self,
        *,
        engine_path: str | None = None,
        worker: StockfishManager | None = None,
        db_path: str | Path | None = None,
        store: GameStore | None = None,
        client_id: str = "local",
        session_id: str | None = None,
        rooms: RoomManager | None = None,
        public_web: bool | None = None,
        max_games_per_client: int | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._public_web = is_public_web_env() if public_web is None else bool(public_web)
        if max_games_per_client is not None:
            self._max_games_per_client: int | None = max(1, int(max_games_per_client))
        elif self._public_web:
            self._max_games_per_client = DEFAULT_PUBLIC_MAX_GAMES
        else:
            self._max_games_per_client = None
        self._session = GameSession.new_game("pass_play")
        self._analysis_options = dict(_ANALYSIS_DEFAULTS)
        self._polling_started = False
        if self._public_web:
            # Public web mode never runs or discovers a native server engine.
            self._engine = EngineCoordinator(worker=_DisabledEngineWorker())
        else:
            self._engine = EngineCoordinator(path=engine_path, worker=worker)
        self._engine.bind(self._session)
        # A pooled web session shares the process-wide archive with every other session.
        self._owns_store = store is None
        self._store = (
            store
            if store is not None
            else GameStore(db_path, max_games_per_client=self._max_games_per_client)
        )
        self._client_id = str(client_id or "local")
        self._session_id = str(session_id) if session_id else None
        self._rooms = rooms if rooms is not None else RoomManager()
        self._room_id: str | None = None
        self._room_view_ply: int | None = None
        self._room_view_game_id: str | None = None
        self._saved_reviews: set[str] = set()
        self._saved_terminals: set[tuple[str, int, str]] = set()
        self._cleared_game_id: str | None = None
        self._scout_lock = threading.RLock()
        self._scout_owner = f"scout:{self._engine.owner_id}"
        self._scout_job: dict[str, Any] | None = None
        if getattr(self._engine.worker, "set_listener", None) is not None:
            self._engine.worker.set_listener(
                self._scout_owner,
                _ScoutWorkerListener(self),
            )

    @property
    def public_web(self) -> bool:
        return self._public_web

    @property
    def store(self) -> GameStore:
        return self._store

    @property
    def worker(self) -> StockfishManager:
        return self._engine.worker

    @property
    def client_id(self) -> str:
        return self._client_id

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def _bind_client(self, client_id: str) -> None:
        """Adopt the caller's browser identity when a pooled session is reused."""

        self._client_id = str(client_id or "local")

    # -- envelope helpers ------------------------------------------------
    @staticmethod
    def _ok(data: Any) -> dict[str, Any]:
        return {"ok": True, "data": data, "error": None}

    @staticmethod
    def _error(exc: AryChessError) -> dict[str, Any]:
        return {"ok": False, "data": None, "error": exc.to_dict()}

    def _execute(self, operation: Callable[[], Any]) -> dict[str, Any]:
        try:
            with self._lock:
                room = self._room()
                if room is None:
                    return self._ok(operation())
                # Two tabs share one room session: serialise every room call.
                with self._rooms.lock:
                    return self._ok(operation())
        except AryChessError as exc:
            logger.info("API rejected request: %s (%s)", exc.message, exc.code)
            return self._error(exc)
        except Exception:  # pragma: no cover - defensive boundary
            logger.exception("Unexpected API failure")
            return {
                "ok": False,
                "data": None,
                "error": {
                    "code": "internal_error",
                    "message": "The chess backend hit an unexpected error.",
                },
            }

    # -- rooms and fair play --------------------------------------------
    def _room(self) -> Room | None:
        return self._rooms.get_room(self._room_id)

    def _require_room(self) -> Room:
        room = self._room()
        if room is None:
            raise InvalidInputError("Create or join an online room first.")
        return room

    def _seat(self, room: Room | None = None) -> str | None:
        room = room if room is not None else self._room()
        return room.seat_for(self._client_id, self._session_id) if room is not None else None

    def _fair_play(self) -> bool:
        room = self._room()
        return bool(room is not None and room.status != "finished")

    def _leave_room(self) -> None:
        self._room_id = None
        self._room_view_ply = None
        self._room_view_game_id = None

    def _effective_room_view_ply(self, room: Room | None) -> int | None:
        """Per-tab ply cursor when browsing a finished room; never shared across tabs."""

        if (
            room is None
            or room.status != "finished"
            or self._room_view_ply is None
            or self._room_view_game_id != room.session.game_id
        ):
            self._room_view_ply = None
            self._room_view_game_id = None
            return None
        if self._room_view_ply < 0 or self._room_view_ply > room.session.total_plies:
            self._room_view_ply = None
            self._room_view_game_id = None
            return None
        return self._room_view_ply

    def _db_info(self) -> dict[str, Any]:
        return _db_info_payload(self._store, public_web=self._public_web)

    def _sanitize_engine_payload(self, engine_payload: Mapping[str, Any]) -> dict[str, Any]:
        return _sanitize_engine_payload(engine_payload, public_web=self._public_web)

    # -- engine orchestration -------------------------------------------
    def _sync_engine(self) -> None:
        fair_play = self._fair_play()
        wants_analysis = bool(
            not self._public_web
            and self._polling_started
            and (self._analysis_options["enabled"] or self._analysis_options["arrows"])
            and not fair_play
        )
        self._engine.sync(
            self._session,
            analysis_enabled=wants_analysis,
            arrows=bool(not self._public_web and self._analysis_options["arrows"] and not fair_play),
            depth=int(self._analysis_options["depth"]),
            multipv=int(self._analysis_options["multipv"]),
        )

    def _compose_state(self) -> dict[str, Any]:
        fair_play = self._fair_play()
        room = self._room()
        view_ply = self._effective_room_view_ply(room)
        state = self._session.to_state(view_ply=view_ply)
        state["engine"] = self._sanitize_engine_payload(
            self._engine.engine_payload(self._session)
        )
        state["engine"]["analysis"] = dict(self._analysis_options)
        state["engine"]["analysis"]["enabled"] = bool(
            not self._public_web
            and self._polling_started
            and (self._analysis_options["enabled"] or self._analysis_options["arrows"])
            and not fair_play
        )
        evaluation = self._engine.evaluation(self._session)
        if view_ply is not None and view_ply != self._session.view_ply:
            evaluation["token"] = {
                "game_id": self._session.game_id,
                "revision": self._session.revision,
                "ply": view_ply,
                "fen": state["fen"],
            }
        state["evaluation"] = evaluation
        state["evaluation"]["bars"] = bool(
            not self._public_web and self._analysis_options["enabled"] and not fair_play
        )
        state["evaluation"]["arrows"] = bool(
            not self._public_web and self._analysis_options["arrows"] and not fair_play
        )
        if fair_play or self._public_web:
            state["evaluation"]["enabled"] = False
            state["evaluation"]["arrows"] = False
        invalidate = getattr(self._engine, "_invalidate_review_if_needed", None)
        if callable(invalidate):
            invalidate(self._session)
        state["review"] = self._engine.game_review()
        state["room"] = (
            room.to_state(self._client_id, self._session_id) if room is not None else None
        )
        seat = room.seat_for(self._client_id, self._session_id) if room is not None else None
        if seat:
            state["orientation"] = seat
        return state

    def _bind_session(self, session: GameSession) -> None:
        previous_game_id = self._session.game_id
        self._session = session
        if session.game_id != previous_game_id:
            self._cleared_game_id = None
        self._engine.bind(session)
        if not self._public_web and session.mode == "stockfish" and self._engine.worker.available:
            self._engine.worker.ensure_started()
        self._sync_engine()

    # -- local archive ---------------------------------------------------
    def _archive_current(self, *, force: bool = False) -> dict[str, Any] | None:
        session = self._session
        if self._cleared_game_id == session.game_id:
            return None
        if not force and session.total_plies < 2:
            return None
        return self._store.upsert_game(
            {**session.to_archive(), "client_id": self._client_id},
            max_games_per_client=self._max_games_per_client,
        )

    def _archive_before_replacing(self) -> None:
        if self._session.total_plies >= 2 or self._session.is_over:
            self._archive_current(force=True)

    def _archive_terminal(self, state: Mapping[str, Any]) -> None:
        status = state.get("status") or {}
        if status.get("state") in (None, "in_progress"):
            return
        key = (
            str(state.get("game_id")),
            int(state.get("total_plies") or 0),
            str(status.get("state")),
        )
        if key in self._saved_terminals:
            return
        self._archive_current(force=True)
        self._saved_terminals.add(key)

    def _archive_review(self) -> None:
        compact = self._engine.game_review(full=False)
        signature = compact.get("signature")
        if (
            compact.get("status") != "complete"
            or not signature
            or str(signature) in self._saved_reviews
        ):
            return
        payload = self._engine.game_review(full=True)
        report = payload.get("report")
        if not report:
            return
        record = self._archive_current(force=True)
        if record is None:
            return
        summary = report.get("summary") or {}
        totals = report.get("totals") or {}
        counts = totals.get("counts") or summary.get("counts") or {}
        opening = report.get("opening") or {}
        accuracy = summary.get("accuracy") or {}
        acpl = summary.get("acpl") or {}
        estimated = summary.get("estimated_elo") or {}
        timing = report.get("timing") or {}
        self._store.save_review(
            str(record["game_id"]),
            signature=str(signature),
            preset=report.get("preset"),
            schema_version=report.get("schema_version"),
            report=report,
            completed_at=timing.get("finished_at"),
            client_id=self._client_id,
        )
        self._store.upsert_game(
            {
                **record,
                "opening_eco": opening.get("eco"),
                "opening_name": opening.get("name"),
                "white_accuracy": accuracy.get("white"),
                "black_accuracy": accuracy.get("black"),
                "white_acpl": acpl.get("white"),
                "black_acpl": acpl.get("black"),
                "white_estimated_elo": estimated.get("white"),
                "black_estimated_elo": estimated.get("black"),
                "brilliant_count": int(counts.get("brilliant") or 0),
                "blunder_count": int(counts.get("blunder") or 0),
                "review_preset": report.get("preset"),
                "review_signature": str(signature),
            },
            max_games_per_client=self._max_games_per_client,
        )
        self._saved_reviews.add(str(signature))
        try:
            self._store.sync_external_games_for_archive(
                client_id=self._client_id,
                archived_game_id=str(record["game_id"]),
                report=report,
            )
        except Exception:
            logger.debug("Failed to sync external game review metrics", exc_info=True)

    # -- game lifecycle --------------------------------------------------
    def new_game(self, mode: str = "pass_play", options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Start a fresh game. ``mode`` is ``pass_play`` or ``stockfish``."""

        def operation() -> dict[str, Any]:
            if not isinstance(mode, str):
                raise InvalidInputError("Game mode must be text.")
            session = GameSession.new_game(mode, options)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            return self._compose_state()

        return self._execute(operation)

    def reset_game(self) -> dict[str, Any]:
        """Return the current game to its root position and discard moves."""

        def operation() -> dict[str, Any]:
            if self._room() is not None:
                raise InvalidInputError(
                    "Leave the online room before starting a new game.",
                )
            self._archive_before_replacing()
            self._leave_room()
            self._session.reset()
            self._cleared_game_id = None
            self._bind_session(self._session)
            return self._compose_state()

        return self._execute(operation)

    def load_pgn(self, pgn_str: str) -> dict[str, Any]:
        """Import a PGN main line, preserving headers and comments."""

        def operation() -> dict[str, Any]:
            if not isinstance(pgn_str, str):
                raise InvalidInputError("A PGN must be provided as text.")
            session = GameSession.from_pgn(pgn_str)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            self._archive_current(force=True)
            return self._compose_state()

        return self._execute(operation)

    def load_fen(self, fen_str: str, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Load a legal FEN as a playable position."""

        def operation() -> dict[str, Any]:
            if not isinstance(fen_str, str):
                raise InvalidInputError("A FEN must be provided as text.")
            session = GameSession.from_fen(fen_str, options)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            return self._compose_state()

        return self._execute(operation)

    def start_drill(
        self, drill_id: str, options: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Start a curated drill from its FEN, player color and recommended Elo."""

        def operation() -> dict[str, Any]:
            if not isinstance(drill_id, str) or not drill_id.strip():
                raise InvalidInputError("Choose a drill to practise.")
            drill = get_drill(drill_id.strip())
            if drill is None:
                raise InvalidInputError(
                    "That drill was not found.",
                    details={"drill_id": drill_id},
                )
            if options is not None and not isinstance(options, Mapping):
                raise InvalidInputError("Drill options must be an object.")
            incoming = dict(options or {})
            mode = incoming.pop("mode", "stockfish")
            if mode not in VALID_MODES:
                raise InvalidModeError(
                    "Choose a supported game mode.",
                    details={"mode": mode, "valid_modes": list(VALID_MODES)},
                )
            incoming.setdefault("player_color", drill["player_color"])
            if mode == "stockfish":
                incoming.setdefault("bot_elo", drill["recommended_elo"])
            incoming.setdefault("event_name", f"Drill - {drill['title']}")
            incoming["start_fen"] = drill["fen"]
            session = GameSession.new_game(mode, incoming)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            state = self._compose_state()
            state["drill"] = drill
            return state

        return self._execute(operation)

    # -- online rooms ----------------------------------------------------
    def create_room(self, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Open a shareable online room; the creator hosts the white seat."""

        def operation() -> dict[str, Any]:
            room = self._rooms.create_room(
                self._client_id, options, session_id=self._session_id
            )
            self._archive_before_replacing()
            self._room_id = room.room_id
            self._room_view_ply = None
            self._room_view_game_id = None
            with self._rooms.lock:
                self._bind_session(room.session)
                return self._compose_state()

        return self._execute(operation)

    def join_room(self, room_id: str) -> dict[str, Any]:
        """Join a room by code: the second client takes black, others spectate."""

        def operation() -> dict[str, Any]:
            room = self._rooms.join_room(
                room_id, self._client_id, session_id=self._session_id
            )
            if room.room_id != self._room_id:
                self._archive_before_replacing()
                self._room_view_ply = None
                self._room_view_game_id = None
            self._room_id = room.room_id
            with self._rooms.lock:
                self._bind_session(room.session)
                return self._compose_state()

        return self._execute(operation)

    def rematch_room(self) -> dict[str, Any]:
        """Start a rematch on the same table, swapping the players' colors."""

        def operation() -> dict[str, Any]:
            room = self._require_room()
            snapshot: dict[str, Any] | None = None
            if self._cleared_game_id != self._session.game_id:
                try:
                    snapshot = {
                        **self._session.to_archive(),
                        "client_id": self._client_id,
                    }
                except Exception:
                    logger.debug("Failed to snapshot game before rematch", exc_info=True)
            self._rooms.rematch(room, self._client_id, self._session_id)
            if snapshot is not None:
                try:
                    self._store.upsert_game(
                        snapshot,
                        max_games_per_client=self._max_games_per_client,
                    )
                except Exception:
                    logger.debug("Failed to archive game before rematch", exc_info=True)
            self._room_view_ply = None
            self._room_view_game_id = None
            self._bind_session(room.session)
            return self._compose_state()

        return self._execute(operation)

    def resign_game(self) -> dict[str, Any]:
        """Resign for your seat (or the side on move in a local game)."""

        def operation() -> dict[str, Any]:
            room = self._room()
            seat = self._seat(room)
            if room is not None:
                if room.status == "waiting":
                    raise InvalidInputError("The game has not started yet.")
                if seat is None:
                    raise InvalidInputError("Spectators cannot resign.")
            self._session.resign(seat)
            self._sync_engine()
            state = self._compose_state()
            self._archive_terminal(state)
            return state

        return self._execute(operation)

    def offer_or_accept_draw(self, action: str = "offer") -> dict[str, Any]:
        """Offer a draw, or accept/decline the pending offer."""

        def operation() -> dict[str, Any]:
            if not isinstance(action, str) or action.strip().lower() not in (
                "offer",
                "accept",
                "decline",
            ):
                raise InvalidInputError(
                    "Draw action must be offer, accept or decline.",
                    details={"action": action},
                )
            choice = action.strip().lower()
            room = self._room()
            seat = self._seat(room)
            if room is not None:
                if room.status == "waiting":
                    raise InvalidInputError("The game has not started yet.")
                if seat is None:
                    raise InvalidInputError("Spectators cannot offer or answer a draw.")
            if choice == "offer":
                self._session.offer_draw(seat)
            else:
                self._session.respond_draw(choice == "accept", seat)
            self._sync_engine()
            state = self._compose_state()
            self._archive_terminal(state)
            return state

        return self._execute(operation)

    def make_move(self, move: str) -> dict[str, Any]:
        """Play a move in UCI (``e2e4``) or SAN (``Nf3``) notation."""

        def operation() -> dict[str, Any]:
            room = self._room()
            if room is not None:
                if room.status == "waiting":
                    raise InvalidInputError("Wait for an opponent to join the room.")
                seat = self._seat(room)
                if seat is None:
                    raise InvalidInputError("Spectators cannot move pieces.")
                if room.status == "finished":
                    status = self._session.status()
                    raise GameOverError(
                        "The game is already over in this position.",
                        details={"state": status["state"], "reason": status["reason"]},
                    )
                if seat != self._session.turn:
                    raise InvalidInputError("It is not your turn.")
            self._session.make_move(move)
            self._cleared_game_id = None
            self._sync_engine()
            if room is not None:
                self._rooms.touch(room)
            state = self._compose_state()
            self._archive_terminal(state)
            return state

        return self._execute(operation)

    def navigate_ply(self, ply_index: int) -> dict[str, Any]:
        """Move the read-only view cursor; never mutates the game line."""

        def operation() -> dict[str, Any]:
            if self._fair_play():
                raise InvalidInputError(
                    "Step through the game after it finishes; the live room is fair play only.",
                )
            room = self._room()
            if room is not None:
                # Each viewer tracks its own post-game cursor so players and
                # spectators can step independently without mutating room.session.
                index = room.session.coerce_ply(ply_index)
                self._room_view_ply = index
                self._room_view_game_id = room.session.game_id
                return self._compose_state()
            self._session.navigate_ply(ply_index)
            self._sync_engine()
            return self._compose_state()

        return self._execute(operation)

    def get_game_state(self) -> dict[str, Any]:
        """Return the full serialized game state."""

        def operation() -> dict[str, Any]:
            state = self._compose_state()
            if (state.get("status") or {}).get("state") == "timeout":
                self._archive_terminal(state)
            return state

        return self._execute(operation)

    def _state_fingerprint(self) -> dict[str, Any]:
        """A cheap SSE snapshot: scalar reads only, never the full state."""

        def snapshot() -> dict[str, Any]:
            session = self._session
            status = session.status()
            room = self._room()
            view_ply = self._effective_room_view_ply(room)
            effective_ply = view_ply if view_ply is not None else session.view_ply
            effective_turn = session.turn_at(effective_ply)
            seat = room.seat_for(self._client_id, self._session_id) if room else None
            engine = self._engine.fingerprint_info()
            return {
                "ok": True,
                "game_id": session.game_id,
                "revision": session.revision,
                "ply": effective_ply,
                "total_plies": session.total_plies,
                "status": status.get("state"),
                "turn": effective_turn,
                "draw_offer_by": status.get("draw_offer_by"),
                "room_id": room.room_id if room else None,
                "room_status": room.status if room else None,
                "seat": seat,
                "seats": {"white": True, "black": bool(room.black_client)} if room else None,
                "fair_play": bool(room is not None and room.status != "finished"),
                "rematch_available": bool(
                    room is not None and room.status == "finished" and seat is not None
                ),
                "thinking": bool(engine.get("thinking")),
                "engine_status": "disabled" if self._public_web else engine.get("status"),
                "evaluation_updated_at": engine.get("evaluation_updated_at"),
                "depth": engine.get("depth"),
                "score_text": engine.get("score_text"),
                "review_status": engine.get("review_status"),
                "review_signature": engine.get("review_signature"),
                "review_done": engine.get("review_done"),
                "review_total": engine.get("review_total"),
            }

        with self._lock:
            if self._room() is None:
                return snapshot()
            with self._rooms.lock:
                return snapshot()

    def export_pgn(self) -> dict[str, Any]:
        """Serialize the current main line to PGN."""

        return self._execute(self._session.export_pgn)

    # -- engine surface --------------------------------------------------
    def engine_poll(self) -> dict[str, Any]:
        """Poll for evaluations and a ready bot move.

        This one call powers both PyWebView and the loopback HTTP transport.
        It never waits for a search: it promotes a completed bot move (when its
        token still matches the live revision), queues any missing work, and
        returns the current composed state.
        """

        def operation() -> dict[str, Any]:
            self._polling_started = True
            moved: str | None = None
            if not self._public_web and self._session.mode == "stockfish":
                pending = self._engine.take_pending_bot(self._session)
                if pending:
                    try:
                        self._session.make_move(pending)
                        moved = pending
                    except AryChessError:
                        logger.info("Discarded a bot move that is no longer legal", exc_info=True)
                self._sync_engine()
            else:
                self._sync_engine()
            state = self._compose_state()
            if state["status"]["state"] == "timeout":
                self._engine.clear_pending_bot()
            self._archive_terminal(state)
            self._archive_review()
            return {
                "state": state,
                "moved": moved,
                "thinking": bool(state["engine"]["thinking"]),
                "evaluation": state["evaluation"],
                "engine": state["engine"],
                "review": state["review"],
            }

        return self._execute(operation)

    def set_analysis_options(self, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Persist eval bar / best-move hint preferences and reschedule."""

        def operation() -> dict[str, Any]:
            self._analysis_options = _parse_analysis_options(
                options, self._analysis_options
            )
            self._polling_started = True
            self._sync_engine()
            state = self._compose_state()
            return {
                "options": dict(self._analysis_options),
                "evaluation": state["evaluation"],
                "engine": state["engine"],
            }

        return self._execute(operation)

    def configure_engine_path(self, path: str | None = None) -> dict[str, Any]:
        """Use a custom Stockfish binary (``None`` or ``""`` auto-detects)."""

        def operation() -> dict[str, Any]:
            if self._public_web:
                raise InvalidInputError(
                    "Server engine configuration is disabled in public web mode."
                )
            if path is not None and not isinstance(path, str):
                raise InvalidInputError("The engine path must be text.")
            text = (path or "").strip().strip('"')
            if text and not Path(text).expanduser().exists():
                raise InvalidInputError(
                    f"No file or folder exists at {text}.",
                    details={"path": text},
                )
            self._engine.configure_path(text or None)
            self._sync_engine()
            state = self._compose_state()
            return {
                "engine": state["engine"],
                "evaluation": state["evaluation"],
                "options": dict(self._analysis_options),
            }

        return self._execute(operation)

    def get_engine_status(self) -> dict[str, Any]:
        """Diagnostics for the sidebar/Engine setup and QA automation."""

        def operation() -> dict[str, Any]:
            state = self._compose_state()
            return {
                "engine": state["engine"],
                "evaluation": state["evaluation"],
                "cache": self._engine.cache_stats(),
                "analysis": dict(self._analysis_options),
                "model": model_info(),
            }

        return self._execute(operation)

    # -- game review -----------------------------------------------------
    def _validate_review_options(
        self,
        preset: str,
        options: Mapping[str, Any] | None,
    ) -> tuple[str, int | None, bool, Mapping[str, Any]]:
        """Validate review preset, options, fair-play gate and game ply bounds."""

        if self._fair_play():
            raise InvalidInputError("Game Review unlocks when the online game is over.")
        if not isinstance(preset, str) or preset.strip().lower() not in REVIEW_PRESETS:
            raise InvalidInputError(
                "Choose a review preset: fast, standard or deep.",
                details={"preset": preset, "valid": list(REVIEW_PRESETS)},
            )
        if options is not None and not isinstance(options, Mapping):
            raise InvalidInputError("Review options must be an object.")
        incoming = options or {}
        depth = incoming.get("depth")
        if depth is not None:
            if isinstance(depth, bool):
                raise InvalidInputError("Review depth must be a whole number.")
            try:
                depth = int(depth)
            except (TypeError, ValueError) as exc:
                raise InvalidInputError("Review depth must be a whole number.") from exc
            if depth < 6 or depth > CONFIRM_DEPTH_CAP:
                raise InvalidInputError(
                    f"Review depth must be from 6 to {CONFIRM_DEPTH_CAP}."
                )
        use_book = incoming.get("use_book", True)
        if not isinstance(use_book, bool):
            raise InvalidInputError("Review use_book must be true or false.")
        session = self._session
        if session.total_plies <= 0:
            raise InvalidInputError(
                "Play or import at least one move before running a review."
            )
        if session.total_plies > MAX_REVIEW_PLIES:
            raise InvalidInputError(
                f"Game Review supports up to {MAX_REVIEW_PLIES} half-moves (plies).",
                details={"total_plies": session.total_plies, "max_plies": MAX_REVIEW_PLIES},
            )
        return preset.strip().lower(), depth, use_book, incoming

    def _client_review_request(
        self,
        preset: str,
        options: Mapping[str, Any] | None,
    ) -> ReviewRequest:
        """Validate a browser-assisted review request against the session."""

        clean_preset, depth, use_book, _ = self._validate_review_options(preset, options)
        session = self._session
        state = session.to_state()
        players = state.get("players") or {}
        baseline_white = None
        baseline_black = None
        bot_elo = session.engine_bot_elo
        if session.mode == "stockfish" and bot_elo:
            if session.engine_bot_color == "white":
                baseline_white = int(bot_elo)
            elif session.engine_bot_color == "black":
                baseline_black = int(bot_elo)
        return ReviewRequest(
            game_id=session.game_id,
            start_fen=session.start_fen,
            moves=tuple(session.move_ucis()),
            preset=clean_preset,
            depth=depth,
            white_name=str((players.get("white") or {}).get("name") or "White"),
            black_name=str((players.get("black") or {}).get("name") or "Black"),
            result=str((state.get("status") or {}).get("result") or "*"),
            baseline_white=baseline_white,
            baseline_black=baseline_black,
            use_book=use_book,
            owner=self._engine.owner_id,
        )

    @staticmethod
    def _client_evals(
        request: ReviewRequest, payload: Mapping[str, Any] | None
    ) -> dict[int, Any]:
        try:
            return search_results_from_payload(request, payload)
        except ValueError as exc:
            raise InvalidInputError(str(exc)) from exc

    @staticmethod
    def _check_expected_signature(
        request: ReviewRequest, options: Mapping[str, Any] | None
    ) -> None:
        if not options:
            return
        expected = options.get("expected_signature")
        if expected is None:
            return
        if not isinstance(expected, str) or expected.strip() != request.signature:
            raise InvalidInputError("The game changed while the review was running.")

    def prepare_client_review(
        self,
        preset: str = "standard",
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan the searches a browser WASM engine must run for a review."""

        def operation() -> dict[str, Any]:
            request = self._client_review_request(preset, options)
            return review_plan(request, opening_book=get_default_book())

        return self._execute(operation)

    def find_review_confirm_positions(
        self,
        preset: str = "standard",
        evals_payload: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Pass-1 grading, reduced to the Pass-2 positions worth re-searching."""

        def operation() -> dict[str, Any]:
            request = self._client_review_request(preset, options)
            self._check_expected_signature(request, options)
            evals = self._client_evals(request, evals_payload)
            plan = review_plan(request, opening_book=get_default_book())
            missing = [
                index
                for index in plan["needed_positions"]
                if index not in plan["terminal_positions"] and index not in evals
            ]
            if missing:
                raise InvalidInputError(
                    "Some positions were not searched by the browser engine.",
                    details={"missing_positions": missing},
                )
            confirm_depth, wanted = confirm_positions(
                request, evals, opening_book=get_default_book()
            )
            return {
                "signature": request.signature,
                "confirm_depth": confirm_depth,
                "positions": [
                    {"index": index, "fen": plan["fens"][index]}
                    for index in wanted
                ],
                "needed_positions": wanted,
            }

        return self._execute(operation)

    def complete_client_review(
        self,
        preset: str = "standard",
        evals_payload: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Grade a browser-searched game with the authoritative Python pipeline."""

        def operation() -> dict[str, Any]:
            request = self._client_review_request(preset, options)
            self._check_expected_signature(request, options)
            evals = self._client_evals(request, evals_payload)
            incoming = options or {}
            book = get_default_book()
            plan = review_plan(request, opening_book=book)
            missing = [
                index
                for index in plan["needed_positions"]
                if index not in plan["terminal_positions"] and index not in evals
            ]
            if missing:
                raise InvalidInputError(
                    "Some positions were not searched by the browser engine.",
                    details={"missing_positions": missing},
                )

            confirm_evals: dict[int, Any] = {}
            if request.confirm_depth > request.base_depth:
                try:
                    confirm_evals = search_results_from_payload(
                        request, incoming.get("confirm_evals")
                    )
                except ValueError as exc:
                    raise InvalidInputError(str(exc)) from exc

            report, confirmed = _grade_client_review(
                request, evals, confirm_evals, book
            )
            # Browser searches are self-reported: label them so the archive and
            # API payloads never claim the server engine read those positions.
            report.setdefault("engine", {})
            report["engine"]["source"] = "client_wasm"
            report["engine"]["self_reported"] = True
            self._engine.restore_review(
                report, signature=request.signature, preset=request.preset
            )
            self._archive_review()
            return {
                "review": self._engine.review_payload(full=False),
                "report": report,
                "confirmed": confirmed,
            }

        return self._execute(operation)

    def start_game_review(
        self,
        preset: str = "standard",
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start a two-pass Stockfish review of the current game line.

        ``preset`` is ``fast`` (depth 10), ``standard`` (14) or ``deep`` (16).
        Pass 2 confirms Brilliant/Great candidates at ``depth + 2`` (cap 18).
        """

        def operation() -> dict[str, Any]:
            if self._public_web:
                raise InvalidInputError(
                    "Server-side game review is disabled in public web mode. "
                    "Use browser WASM review (prepare_client_review / complete_client_review)."
                )
            clean_preset, depth, use_book, incoming = self._validate_review_options(
                preset, options
            )
            force = bool(incoming.get("force", False))
            review = self._engine.start_game_review(
                self._session,
                preset=clean_preset,
                depth=depth,
                force=force,
                use_book=use_book,
            )
            return {"review": review, "evaluation": self._engine.evaluation(self._session)}

        return self._execute(operation)

    def cancel_game_review(self) -> dict[str, Any]:
        """Stop the running review; the game and live analysis are untouched."""

        def operation() -> dict[str, Any]:
            review = self._engine.cancel_game_review(self._session, reason="user")
            self._sync_engine()
            return {"review": review}

        return self._execute(operation)

    def get_game_review(self, full: bool = True) -> dict[str, Any]:
        """Return the compact review block and, when complete, the full report."""

        def operation() -> dict[str, Any]:
            payload = self._engine.game_review(full=True)
            self._archive_review()
            report = payload.get("report") if full else None
            compact = {
                key: value
                for key, value in payload.items()
                if key not in {"report", "moves"}
            }
            return {"review": compact, "report": report}

        return self._execute(operation)

    # -- archive ---------------------------------------------------------
    def save_current_game(self) -> dict[str, Any]:
        """Write the live session to SQLite, even mid-game."""

        def operation() -> dict[str, Any]:
            self._cleared_game_id = None
            record = self._archive_current(force=True)
            if record is None:
                return {
                    "saved": False,
                    "game": None,
                    "db_info": self._db_info(),
                }
            return {
                "saved": True,
                "game": _strip_client_id(record),
                "db_info": self._db_info(),
            }

        return self._execute(operation)

    def list_archived_games(
        self,
        limit: int = 50,
        offset: int = 0,
        mode: str | None = None,
        query: str | None = None,
        include_stats: bool = True,
    ) -> dict[str, Any]:
        """Return archived games, aggregate stats and database details."""

        return self._execute(
            lambda: _list_archived_games_data(
                self._store,
                self._client_id,
                limit=limit,
                offset=offset,
                mode=mode,
                query=query,
                include_stats=include_stats,
                public_web=self._public_web,
            )
        )

    def load_archived_game(self, game_id: str) -> dict[str, Any]:
        """Restore a saved game and, when present, its stored review report."""

        def operation() -> dict[str, Any]:
            if not isinstance(game_id, str) or not game_id.strip():
                raise InvalidInputError("Choose an archived game to load.")
            record = self._store.get_game(game_id.strip())
            if record is None:
                raise InvalidInputError(
                    "That archived game was not found.",
                    details={"game_id": game_id},
                )
            saved_review = self._store.get_review(game_id.strip())
            session = GameSession.from_archive(record, saved_review)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            restored = False
            if saved_review and isinstance(saved_review.get("report"), Mapping):
                self._engine.restore_review(
                    saved_review["report"],
                    signature=saved_review.get("signature"),
                    preset=saved_review.get("preset"),
                )
                restored = True
            state = self._compose_state()
            state["restored_review"] = restored
            return state

        return self._execute(operation)

    def delete_archived_game(self, game_id: str) -> dict[str, Any]:
        """Delete one archived game; its review row cascades with it."""

        return self._execute(
            lambda: _delete_archived_game_data(
                self._store,
                self._client_id,
                game_id,
                public_web=self._public_web,
            )
        )

    def clear_game_archive(self) -> dict[str, Any]:
        """Delete every archived game and review for this client."""

        def operation() -> dict[str, Any]:
            result = _clear_game_archive_data(
                self._store,
                self._client_id,
                public_web=self._public_web,
            )
            self._cleared_game_id = self._session.game_id
            self._saved_reviews.clear()
            self._saved_terminals.clear()
            # Keep the live session from being re-archived by the next engine poll.
            payload = self._engine.game_review(full=True)
            signature = payload.get("signature") or (payload.get("report") or {}).get("signature")
            if signature:
                self._saved_reviews.add(str(signature))
            state = self._session.to_state()
            status = state.get("status") or {}
            if status.get("state") not in (None, "in_progress"):
                self._saved_terminals.add(
                    (
                        str(state.get("game_id")),
                        int(state.get("total_plies") or 0),
                        str(status.get("state")),
                    )
                )
            return result

        return self._execute(operation)

    def export_archive_pgn(self, game_ids: Sequence[str] | None = None) -> dict[str, Any]:
        """Concatenate saved PGNs, for every game or a selected subset."""

        return self._execute(
            lambda: _export_archive_pgn_data(
                self._store,
                self._client_id,
                game_ids=game_ids,
            )
        )

    # -- metadata --------------------------------------------------------
    def get_api_info(self) -> dict[str, Any]:
        """Describe the bridge, its phase and the approved analysis model."""

        return self._execute(
            lambda: build_api_info(
                public_web=self._public_web,
                store=self._store,
                engine_payload=self._engine.engine_payload(self._session),
                analysis_options=self._analysis_options,
                phase=self.PHASE,
                sse_events=True,
            )
        )

    def get_samples(self) -> dict[str, Any]:
        """Famous games/positions for the import drawer."""

        return self._execute(lambda: {"samples": samples_payload()})

    def get_drills(self) -> dict[str, Any]:
        """Curated endgame/tactical practice positions."""

        return self._execute(_drills_data)

    # -- opening explorer -------------------------------------------------
    def get_opening_explorer(self) -> dict[str, Any]:
        """Book continuations for the position the table is viewing."""

        def operation() -> dict[str, Any]:
            session = self._session
            view_ply = self._effective_room_view_ply(self._room())
            ply = view_ply if view_ply is not None else session.view_ply
            moves = session.move_ucis(ply)
            return get_default_book().explore(moves, session.start_fen)

        return self._execute(operation)

    def search_openings(
        self, query: str = "", eco_prefix: str = "", limit: int = 40
    ) -> dict[str, Any]:
        """Search the bundled ECO dictionary by name fragment or ECO code."""

        return self._execute(
            lambda: _search_openings_data(
                query=query, eco_prefix=eco_prefix, limit=limit
            )
        )

    # -- external player scout & monitoring -----------------------------
    def fetch_external_player(
        self,
        platform: str,
        username: str,
        limit: int = 20,
        time_class: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch Chess.com or Lichess games for a player and store them locally."""

        return self._execute(
            lambda: _fetch_external_player_data(
                self._store,
                self._client_id,
                platform=platform,
                username=username,
                limit=limit,
                time_class=time_class,
                offset=offset,
            )
        )

    def list_tracked_players(self) -> dict[str, Any]:
        """List all tracked Chess.com / Lichess players for this client."""

        return self._execute(
            lambda: _list_tracked_players_data(self._store, self._client_id)
        )

    def get_player_monitor(self, player_key: str) -> dict[str, Any]:
        """Return a tracked player's games and computed monitoring dashboard."""

        return self._execute(
            lambda: _get_player_monitor_data(
                self._store, self._client_id, player_key
            )
        )

    def delete_tracked_player(self, player_key: str) -> dict[str, Any]:
        """Remove a tracked player and their cached external games."""

        return self._execute(
            lambda: _delete_tracked_player_data(
                self._store, self._client_id, player_key
            )
        )

    def load_external_game(self, ext_id: str) -> dict[str, Any]:
        """Load an external Chess.com/Lichess game onto the board and restore any review."""

        def operation() -> dict[str, Any]:
            if not isinstance(ext_id, str) or not ext_id.strip():
                raise InvalidInputError("Choose an external game to load.")
            clean_id = ext_id.strip()
            row = self._store.get_external_game(clean_id, client_id=self._client_id)
            if row is None:
                raise InvalidInputError(
                    "That external game was not found.",
                    details={"ext_id": clean_id},
                )
            archived_id = str(row.get("archived_game_id") or "").strip()
            arch_row = (
                self._store.get_game(archived_id)
                if archived_id
                else None
            )
            if arch_row is not None and str(arch_row.get("client_id") or "") != self._client_id:
                arch_row = None
            saved_review = (
                self._store.get_review(archived_id)
                if arch_row is not None
                else None
            )
            if arch_row is not None:
                session = GameSession.from_archive(arch_row, saved_review)
            else:
                pgn_text = str(row.get("pgn") or "").strip()
                if not pgn_text:
                    raise InvalidInputError("This external game has no PGN data.")
                session = GameSession.from_pgn(pgn_text)
            self._archive_before_replacing()
            self._leave_room()
            self._bind_session(session)
            self._archive_current(force=True)
            self._store.update_external_game_archive_link(
                clean_id,
                client_id=self._client_id,
                archived_game_id=session.game_id,
            )
            restored = False
            if saved_review and isinstance(saved_review.get("report"), Mapping):
                self._engine.restore_review(
                    saved_review["report"],
                    signature=saved_review.get("signature"),
                    preset=saved_review.get("preset"),
                )
                restored = True
            state = self._compose_state()
            state["restored_review"] = restored
            state["external_game"] = _strip_client_id(row)
            state["preferred_orientation"] = row.get("player_color") or "white"
            return state

        return self._execute(operation)

    def prepare_external_review(
        self,
        ext_id: str,
        preset: str = "standard",
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan browser WASM searches for an external game without replacing the board."""

        return self._execute(
            lambda: _prepare_external_review_data(
                self._store,
                self._client_id,
                ext_id=ext_id,
                preset=preset,
                options=options,
                owner=self._scout_owner,
            )
        )

    def find_external_confirm_positions(
        self,
        ext_id: str,
        preset: str = "standard",
        evals_payload: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compute Pass-2 confirmation positions for an external game."""

        return self._execute(
            lambda: _find_external_confirm_positions_data(
                self._store,
                self._client_id,
                ext_id=ext_id,
                preset=preset,
                evals_payload=evals_payload,
                options=options,
                owner=self._scout_owner,
            )
        )

    def complete_external_review(
        self,
        ext_id: str,
        preset: str = "standard",
        evals_payload: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Grade a browser-searched external game and update player monitoring stats."""

        return self._execute(
            lambda: _complete_external_review_data(
                self._store,
                self._client_id,
                ext_id=ext_id,
                preset=preset,
                evals_payload=evals_payload,
                options=options,
                owner=self._scout_owner,
                max_games_per_client=self._max_games_per_client,
            )
        )

    def start_external_review(
        self,
        ext_id: str,
        preset: str = "standard",
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue a native server Stockfish review for an external game."""

        def operation() -> dict[str, Any]:
            if self._public_web:
                raise InvalidInputError(
                    "Server-side game review is disabled in public web mode. Use browser WASM review."
                )
            if not self._engine.worker.available:
                raise InvalidInputError(
                    "Native Stockfish is not ready. Configure it or use browser WASM."
                )
            request, row = _external_review_request(
                self._store,
                self._client_id,
                ext_id=ext_id,
                preset=preset,
                options=options,
                owner=self._scout_owner,
            )
            plan = review_plan(request, opening_book=get_default_book())
            total = max(1, len(plan["needed_positions"]))
            job = {
                "ext_id": str(row["id"]),
                "player_key": str(row["player_key"]),
                "player_color": str(row.get("player_color") or "white"),
                "game_id": request.game_id,
                "signature": request.signature,
                "preset": request.preset,
                "depth": request.base_depth,
                "status": "queued",
                "run_id": None,
                "progress": {"done": 0, "total": total, "phase": "scan", "percent": 0.0},
                "error": None,
                "persisted": False,
                "external_game": None,
                "monitor": None,
            }
            with self._scout_lock:
                self._scout_job = job
            submitted = self._engine.worker.submit_review(request)
            if submitted == "unavailable":
                with self._scout_lock:
                    if self._scout_job is not None:
                        self._scout_job["status"] = "failed"
                        self._scout_job["error"] = "Stockfish worker is unavailable."
                raise InvalidInputError("Stockfish worker is unavailable.")
            return self._scout_job_snapshot()

        return self._execute(operation)

    def get_external_review_status(self) -> dict[str, Any]:
        """Return progress or completed metrics for the current native external review."""

        def operation() -> dict[str, Any]:
            if self._public_web:
                raise InvalidInputError(
                    "Server-side game review is disabled in public web mode."
                )
            return self._scout_job_snapshot()

        return self._execute(operation)

    def cancel_external_review(self) -> dict[str, Any]:
        """Cancel any active native external review job."""

        def operation() -> dict[str, Any]:
            self._engine.worker.cancel_review(self._scout_owner)
            with self._scout_lock:
                if self._scout_job is not None and self._scout_job.get("status") in {
                    "queued",
                    "running",
                }:
                    self._scout_job["status"] = "cancelled"
                    self._scout_job["progress"] = {
                        **self._scout_job.get("progress", {}),
                        "phase": "cancelled",
                    }
                return self._scout_job_snapshot()

        return self._execute(operation)

    def _scout_job_snapshot(self) -> dict[str, Any]:
        with self._scout_lock:
            if self._scout_job is None:
                return {"status": "idle", "ext_id": None, "progress": None}
            return {
                "ext_id": self._scout_job["ext_id"],
                "player_key": self._scout_job["player_key"],
                "signature": self._scout_job["signature"],
                "preset": self._scout_job["preset"],
                "depth": self._scout_job["depth"],
                "status": self._scout_job["status"],
                "progress": dict(self._scout_job.get("progress") or {}),
                "error": self._scout_job.get("error"),
                "external_game": self._scout_job.get("external_game"),
                "monitor": self._scout_job.get("monitor"),
            }

    def _on_scout_review_progress(self, payload: Mapping[str, Any]) -> None:
        with self._scout_lock:
            job = self._scout_job
            if job is None or payload.get("signature") != job.get("signature"):
                return
            if job.get("run_id") is None and payload.get("run_id") is not None:
                job["run_id"] = int(payload["run_id"])
            if job.get("run_id") is not None and payload.get("run_id") is not None:
                if int(payload["run_id"]) != int(job["run_id"]):
                    return
            job["status"] = "running"
            job["progress"] = {
                "done": int(payload.get("done") or 0),
                "total": int(payload.get("total") or 0),
                "phase": str(payload.get("phase") or "scan"),
                "percent": float(payload.get("percent") or 0.0),
            }

    def _on_scout_review_complete(self, payload: Mapping[str, Any]) -> None:
        with self._scout_lock:
            job = self._scout_job
            if job is None or payload.get("signature") != job.get("signature"):
                return
            if job.get("run_id") is not None and payload.get("run_id") is not None:
                if int(payload["run_id"]) != int(job["run_id"]):
                    return
            status = str(payload.get("status") or "failed")
            if status != "complete":
                job["status"] = "cancelled" if status == "cancelled" else "failed"
                job["error"] = (
                    None
                    if status == "cancelled"
                    else str(payload.get("error") or "The review failed.")
                )
                job["progress"] = {
                    **job.get("progress", {}),
                    "phase": job["status"],
                }
                return

        try:
            saved = _persist_external_review_report(
                self._store,
                self._client_id,
                ext_id=job["ext_id"],
                report=dict(payload),
                max_games_per_client=self._max_games_per_client,
            )
            with self._scout_lock:
                if self._scout_job is job:
                    job["status"] = "complete"
                    job["persisted"] = True
                    job["external_game"] = saved["external_game"]
                    job["monitor"] = saved["monitor"]
                    job["progress"] = {
                        **job.get("progress", {}),
                        "phase": "complete",
                        "percent": 100.0,
                    }
        except Exception as exc:
            logger.exception("Failed to save scout review report")
            with self._scout_lock:
                if self._scout_job is job:
                    job["status"] = "failed"
                    job["error"] = str(exc)

    def _on_scout_review_error(self, message: str) -> None:
        with self._scout_lock:
            job = self._scout_job
            if job is not None and job.get("status") in {"queued", "running"}:
                job["status"] = "failed"
                job["error"] = message
                job["progress"] = {**job.get("progress", {}), "phase": "failed"}

    def _shutdown(self) -> None:
        """Stop the engine worker.  Private so it is not exposed over HTTP."""

        try:
            self._engine.worker.cancel_review(self._scout_owner)
            if getattr(self._engine.worker, "release_owner", None) is not None:
                self._engine.worker.release_owner(self._scout_owner)
        except Exception:
            logger.debug("Failed to release scout worker", exc_info=True)
        self._engine.shutdown()
        if self._owns_store:
            self._store.close()

    def _detach(self) -> None:
        """Release a pooled web session; the shared worker and archive stay alive."""

        with self._lock:
            try:
                if self._room_id is not None:
                    with self._rooms.lock:
                        self._archive_current(force=False)
                else:
                    self._archive_current(force=False)
            except Exception:
                logger.debug("Failed to archive game on detach", exc_info=True)
        try:
            self._engine.worker.cancel_review(self._scout_owner)
            if getattr(self._engine.worker, "release_owner", None) is not None:
                self._engine.worker.release_owner(self._scout_owner)
        except Exception:
            logger.debug("Failed to detach scout owner", exc_info=True)
        try:
            self._engine.detach()
        except Exception:
            logger.debug("Failed to detach engine", exc_info=True)


def _default_engine_payload(*, public_web: bool, worker: Any | None = None) -> dict[str, Any]:
    if public_web:
        status = _DisabledEngineWorker().status_payload()
        note = "Server-side Stockfish is disabled in public web mode. Use browser WASM."
        configurable = False
    elif worker is not None:
        status = worker.status_payload()
        available = bool(status.get("available"))
        note = (
            status.get("message")
            or ("One engine process, one owner thread." if available else "Stockfish was not found.")
        )
        configurable = True
    else:
        from arychess.engine.stockfish import discover_engine

        discovery = discover_engine()
        status = discovery.to_dict()
        status["jobs"] = {"queued": 0, "running": None}
        status["cache"] = {"entries": 0, "max_entries": 256, "hits": 0, "misses": 0}
        note = (
            status.get("message")
            or ("One engine process, one owner thread." if discovery.available else "Stockfish was not found.")
        )
        configurable = True

    payload = {
        **status,
        "enabled": False,
        "available": bool(status.get("available")) and not public_web,
        "thinking": False,
        "analysis": dict(_ANALYSIS_DEFAULTS),
        "player_color": None,
        "bot_color": None,
        "bot_elo": None,
        "bot_pace": None,
        "bot": None,
        "orientation": "white",
        "configurable": configurable,
        "note": note,
    }
    return _sanitize_engine_payload(payload, public_web=public_web)


def _default_evaluation_payload(
    state: Mapping[str, Any], *, public_web: bool
) -> dict[str, Any]:
    evaluation = dict(state.get("evaluation") or {})
    evaluation["available"] = False
    evaluation["enabled"] = False
    evaluation["arrows"] = False
    evaluation["bars"] = False
    evaluation["thinking"] = False
    evaluation["model"] = "lichess-logistic"
    evaluation["model_version"] = WINPROB_VERSION
    return evaluation


def _idle_review_payload() -> dict[str, Any]:
    return {
        "available": False,
        "status": "idle",
        "signature": None,
        "run_id": None,
        "progress": {"done": 0, "total": 0, "phase": "idle", "percent": 0.0},
        "summary": None,
        "opening": None,
        "error": None,
        "reason": None,
    }


def _drills_data() -> dict[str, Any]:
    drills = drills_payload()
    return {"drills": drills, "count": len(drills)}


def _list_archived_games_data(
    store: GameStore,
    client_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
    mode: str | None = None,
    query: str | None = None,
    include_stats: bool = True,
    public_web: bool = False,
) -> dict[str, Any]:
    if isinstance(limit, bool) or isinstance(offset, bool):
        raise InvalidInputError("Archive paging values must be whole numbers.")
    try:
        clean_limit = int(limit)
        clean_offset = int(offset)
    except (TypeError, ValueError) as exc:
        raise InvalidInputError("Archive paging values must be whole numbers.") from exc
    if mode is not None and not isinstance(mode, str):
        raise InvalidInputError("Archive mode filter must be text.")
    if query is not None and not isinstance(query, str):
        raise InvalidInputError("Archive search must be text.")
    if not isinstance(include_stats, bool):
        raise InvalidInputError("include_stats must be true or false.")
    if clean_limit <= 0:
        games = []
        total = store.count_games(
            client_id=client_id,
            mode=mode or None,
            query=query or None,
        )
    else:
        games, total = store.list_games(
            limit=clean_limit,
            offset=clean_offset,
            mode=mode or None,
            query=query or None,
            client_id=client_id,
        )
    payload: dict[str, Any] = {
        "games": [_strip_client_id(game) for game in games],
        "total": total,
    }
    if include_stats:
        payload["stats"] = store.stats(client_id=client_id)
        payload["trend"] = store.history_trend(client_id=client_id)
        payload["db_info"] = _db_info_payload(store, public_web=public_web)
    return payload


def _delete_archived_game_data(
    store: GameStore,
    client_id: str,
    game_id: str,
    *,
    public_web: bool = False,
) -> dict[str, Any]:
    if not isinstance(game_id, str) or not game_id.strip():
        raise InvalidInputError("Choose an archived game to delete.")
    deleted = store.delete_game(game_id.strip(), client_id=client_id)
    return {
        "deleted": deleted,
        "game_id": game_id.strip(),
        "db_info": _db_info_payload(store, public_web=public_web),
    }


def _clear_game_archive_data(
    store: GameStore,
    client_id: str,
    *,
    public_web: bool = False,
) -> dict[str, Any]:
    deleted = store.clear(client_id=client_id)
    return {
        "deleted": deleted,
        "stats": store.stats(client_id=client_id),
        "db_info": _db_info_payload(store, public_web=public_web),
    }


def _export_archive_pgn_data(
    store: GameStore,
    client_id: str,
    *,
    game_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    if game_ids is not None:
        if isinstance(game_ids, (str, bytes)) or not isinstance(game_ids, Sequence):
            raise InvalidInputError("Archive export expects a list of game ids.")
        rows = store.get_games_by_ids(
            [str(game_id) for game_id in game_ids],
            client_id=client_id,
        )
    else:
        rows, _ = store.list_games(limit=500, offset=0, client_id=client_id)
    blocks = [str(row["pgn"]).strip() for row in rows if row and row.get("pgn")]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return {
        "pgn": "\n\n".join(blocks),
        "count": len(blocks),
        "filename": f"arychess-archive-{stamp}.pgn",
    }


def _search_openings_data(
    query: str = "", eco_prefix: str = "", limit: int = 40
) -> dict[str, Any]:
    if query is not None and not isinstance(query, str):
        raise InvalidInputError("Opening search text must be text.")
    if eco_prefix is not None and not isinstance(eco_prefix, str):
        raise InvalidInputError("ECO code must be text.")
    if isinstance(limit, bool):
        raise InvalidInputError("Opening search limit must be a whole number.")
    try:
        clean_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise InvalidInputError("Opening search limit must be a whole number.") from exc
    results = get_default_book().search_openings(
        query=query or "",
        eco_prefix=eco_prefix or "",
        limit=max(1, min(clean_limit, 200)),
    )
    return {"openings": results, "count": len(results)}


def build_api_info(
    *,
    public_web: bool,
    store: GameStore | None = None,
    worker: Any | None = None,
    engine_payload: Mapping[str, Any] | None = None,
    analysis_options: Mapping[str, Any] | None = None,
    phase: int = AryChessApi.PHASE,
    room_websocket: bool = False,
    stateless_get: bool = False,
    sse_events: bool = False,
) -> dict[str, Any]:
    """Build the authoritative API metadata payload without needing a live session."""

    resolved_engine = (
        _sanitize_engine_payload(engine_payload, public_web=public_web)
        if engine_payload is not None
        else _default_engine_payload(public_web=public_web, worker=worker)
    )
    return {
        "name": "AryChess",
        "version": __version__,
        "phase": phase,
        "feature_phase": 6,
        "schema_version": 4,
        "modes": list(VALID_MODES),
        "methods": [
            "new_game",
            "reset_game",
            "load_pgn",
            "load_fen",
            "make_move",
            "navigate_ply",
            "get_game_state",
            "export_pgn",
            "get_api_info",
            "get_samples",
            "get_drills",
            "start_drill",
            "engine_poll",
            "set_analysis_options",
            "configure_engine_path",
            "get_engine_status",
            "start_game_review",
            "cancel_game_review",
            "get_game_review",
            "prepare_client_review",
            "find_review_confirm_positions",
            "complete_client_review",
            "save_current_game",
            "list_archived_games",
            "load_archived_game",
            "delete_archived_game",
            "clear_game_archive",
            "export_archive_pgn",
            "get_opening_explorer",
            "search_openings",
            "create_room",
            "join_room",
            "rematch_room",
            "resign_game",
            "offer_or_accept_draw",
        ],
        "capabilities": {
            "pass_and_play": True,
            "stockfish": True,
            "pgn": True,
            "fen": True,
            "drawable_arrows": True,
            "engine": True,
            "live_evaluation": True,
            "best_move_arrows": True,
            "multi_pv": True,
            "public_web": public_web,
            "engine_path_config": not public_web,
            "server_engine": not public_web,
            "game_review": True,
            "client_review": True,
            "client_wasm": True,
            "review_presets": list(REVIEW_PRESETS),
            "clocks": True,
            "time_controls": list(TIME_CONTROL_PRESETS),
            "sound": True,
            "archive": True,
            "retry_mistake": True,
            "history_dashboard": True,
            "opening_explorer": True,
            "board_themes": True,
            "review_export": True,
            "board_editor": True,
            "drills": True,
            "online_rooms": True,
            "resign": True,
            "draw_offers": True,
            "rematch": True,
            "room_websocket": bool(room_websocket),
            "stateless_get": bool(stateless_get),
            "sse_events": bool(sse_events),
        },
        "archive": {"db_info": _db_info_payload(store, public_web=public_web)},
        "analysis": model_info(),
        "engine": resolved_engine,
        "analysis_options": dict(analysis_options or _ANALYSIS_DEFAULTS),
        "elo": {
            "min": MIN_BOT_ELO,
            "max": MAX_BOT_ELO,
            "default": DEFAULT_BOT_ELO,
            "presets": list(ELO_PRESETS),
            "limit_strength_min": 1320,
        },
    }


def stateless_get_api_info(
    *,
    public_web: bool,
    store: GameStore | None = None,
    worker: Any | None = None,
    room_websocket: bool = False,
    stateless_get: bool = False,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: build_api_info(
            public_web=public_web,
            store=store,
            worker=worker,
            room_websocket=room_websocket,
            stateless_get=stateless_get,
        )
    )


def stateless_get_samples() -> dict[str, Any]:
    return _run_stateless(lambda: {"samples": samples_payload()})


def stateless_get_drills() -> dict[str, Any]:
    return _run_stateless(_drills_data)


def stateless_search_openings(
    query: str = "", eco_prefix: str = "", limit: int = 40
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _search_openings_data(query=query, eco_prefix=eco_prefix, limit=limit)
    )


def stateless_explore_openings(
    moves: Sequence[str] | str = (),
    start_fen: str | None = None,
) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        if isinstance(moves, str):
            move_list = [
                token.strip()
                for token in re.split(r"[\s,]+", moves.strip())
                if token.strip()
            ]
        elif isinstance(moves, Sequence):
            move_list = [str(item).strip() for item in moves if str(item).strip()]
        else:
            raise InvalidInputError("Opening moves must be text or a move list.")
        if len(move_list) > MAX_PGN_PLIES:
            raise InvalidInputError(
                f"Opening explorer accepts at most {MAX_PGN_PLIES} moves.",
                details={"max_moves": MAX_PGN_PLIES},
            )
        fen: str | None = None
        if start_fen is not None:
            if not isinstance(start_fen, str):
                raise InvalidInputError("Starting FEN must be text.")
            cleaned = start_fen.strip()
            if cleaned:
                fen = validate_fen(cleaned).fen()
        return get_default_book().explore(move_list, fen)

    return _run_stateless(operation)


def stateless_initial_game_state(
    *, public_web: bool, worker: Any | None = None
) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        session = GameSession.new_game("pass_play")
        state = session.to_state()
        engine = _default_engine_payload(public_web=public_web, worker=worker)
        engine["analysis"] = dict(_ANALYSIS_DEFAULTS)
        engine["analysis"]["enabled"] = False
        state["engine"] = engine
        state["evaluation"] = _default_evaluation_payload(state, public_web=public_web)
        state["review"] = _idle_review_payload()
        state["room"] = None
        return state

    return _run_stateless(operation)


def stateless_set_analysis_options(
    options: Mapping[str, Any] | None = None,
    *,
    public_web: bool = True,
    worker: Any | None = None,
) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        merged = _parse_analysis_options(options, _ANALYSIS_DEFAULTS)
        state = GameSession.new_game("pass_play").to_state()
        engine = _default_engine_payload(public_web=public_web, worker=worker)
        engine["analysis"] = dict(merged)
        engine["analysis"]["enabled"] = False
        evaluation = _default_evaluation_payload(state, public_web=public_web)
        return {
            "options": merged,
            "evaluation": evaluation,
            "engine": engine,
        }

    return _run_stateless(operation)


def stateless_archive_count(store: GameStore, client_id: str) -> dict[str, Any]:
    return _run_stateless(lambda: {"total": store.count_games(client_id=client_id)})


def stateless_list_archived_games(
    store: GameStore,
    client_id: str,
    limit: int = 50,
    offset: int = 0,
    mode: str | None = None,
    query: str | None = None,
    include_stats: bool = True,
    *,
    public_web: bool = False,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _list_archived_games_data(
            store,
            client_id,
            limit=limit,
            offset=offset,
            mode=mode,
            query=query,
            include_stats=include_stats,
            public_web=public_web,
        )
    )


def stateless_delete_archived_game(
    store: GameStore,
    client_id: str,
    game_id: str,
    *,
    public_web: bool = False,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _delete_archived_game_data(
            store, client_id, game_id, public_web=public_web
        )
    )


def stateless_clear_game_archive(
    store: GameStore,
    client_id: str,
    *,
    public_web: bool = False,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _clear_game_archive_data(store, client_id, public_web=public_web)
    )


def stateless_export_archive_pgn(
    store: GameStore,
    client_id: str,
    game_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _export_archive_pgn_data(store, client_id, game_ids=game_ids)
    )


def stateless_export_pgn() -> dict[str, Any]:
    return _run_stateless(lambda: GameSession.new_game("pass_play").export_pgn())


def stateless_get_game_review(full: bool = True) -> dict[str, Any]:
    return _run_stateless(
        lambda: {
            "review": _idle_review_payload(),
            "report": None,
        }
    )


def _fetch_external_player_data(
    store: GameStore,
    client_id: str,
    *,
    platform: str,
    username: str,
    limit: int = 20,
    time_class: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    fetched = fetch_external_games(
        platform, username, limit=limit, time_class=time_class, offset=offset
    )
    profile = fetched["profile"]
    games = fetched["games"]
    player = store.upsert_tracked_player(profile, client_id=client_id)
    player_key = str(player["player_key"])
    store.upsert_external_games(player_key, games, client_id=client_id)
    stored_games = store.list_external_games(player_key, client_id=client_id)
    monitor = build_player_monitor(player, stored_games)
    players = [
        _strip_client_id(item)
        for item in store.list_tracked_players(client_id=client_id)
    ]
    return {
        "player": _strip_client_id(player),
        "games": [_strip_client_id(g) for g in stored_games],
        "fetched_count": len(games),
        "monitor": monitor,
        "players": players,
    }


def _list_tracked_players_data(store: GameStore, client_id: str) -> dict[str, Any]:
    players = [
        _strip_client_id(item)
        for item in store.list_tracked_players(client_id=client_id)
    ]
    return {"players": players}


def _get_player_monitor_data(
    store: GameStore, client_id: str, player_key: str
) -> dict[str, Any]:
    if not isinstance(player_key, str) or not player_key.strip():
        raise InvalidInputError("Choose a tracked player.")
    clean_key = player_key.strip()
    player = store.get_tracked_player(clean_key, client_id=client_id)
    if player is None:
        raise InvalidInputError(
            "Tracked player was not found.", details={"player_key": clean_key}
        )
    games = store.list_external_games(clean_key, client_id=client_id)
    monitor = build_player_monitor(player, games)
    return {
        "player": _strip_client_id(player),
        "games": [_strip_client_id(g) for g in games],
        "monitor": monitor,
    }


def _delete_tracked_player_data(
    store: GameStore, client_id: str, player_key: str
) -> dict[str, Any]:
    if not isinstance(player_key, str) or not player_key.strip():
        raise InvalidInputError("Choose a tracked player to remove.")
    clean_key = player_key.strip()
    deleted = store.delete_tracked_player(clean_key, client_id=client_id)
    players = [
        _strip_client_id(item)
        for item in store.list_tracked_players(client_id=client_id)
    ]
    return {
        "deleted": deleted,
        "player_key": clean_key,
        "players": players,
    }


def _validate_external_review_options(
    preset: str, options: Mapping[str, Any] | None
) -> tuple[str, int | None, bool, Mapping[str, Any]]:
    if not isinstance(preset, str) or preset.strip().lower() not in REVIEW_PRESETS:
        raise InvalidInputError(
            "Choose a review preset: fast, standard or deep.",
            details={"preset": preset, "valid": list(REVIEW_PRESETS)},
        )
    if options is not None and not isinstance(options, Mapping):
        raise InvalidInputError("Review options must be an object.")
    incoming = options or {}
    depth = incoming.get("depth")
    if depth is not None:
        if isinstance(depth, bool):
            raise InvalidInputError("Review depth must be a whole number.")
        try:
            depth = int(depth)
        except (TypeError, ValueError) as exc:
            raise InvalidInputError("Review depth must be a whole number.") from exc
        if depth < 6 or depth > CONFIRM_DEPTH_CAP:
            raise InvalidInputError(
                f"Review depth must be from 6 to {CONFIRM_DEPTH_CAP}.",
                details={"depth": depth},
            )
    use_book = bool(incoming.get("use_book", True))
    return preset.strip().lower(), depth, use_book, incoming


def _external_archive_game_id(row: Mapping[str, Any]) -> str:
    existing = str(row.get("archived_game_id") or "").strip()
    if existing:
        return existing
    digest = hashlib.sha256(str(row.get("id") or "").encode("utf-8")).hexdigest()[:16]
    return f"ext-{digest}"


def _external_review_request(
    store: GameStore,
    client_id: str,
    *,
    ext_id: str,
    preset: str,
    options: Mapping[str, Any] | None,
    owner: str,
) -> tuple[ReviewRequest, dict[str, Any]]:
    if not isinstance(ext_id, str) or not ext_id.strip():
        raise InvalidInputError("Choose an external game to analyze.")
    clean_id = ext_id.strip()
    row = store.get_external_game(clean_id, client_id=client_id)
    if row is None:
        raise InvalidInputError(
            "That external game was not found.", details={"ext_id": clean_id}
        )
    pgn_text = str(row.get("pgn") or "").strip()
    if not pgn_text:
        raise InvalidInputError("This external game has no PGN data.")
    session = GameSession.from_pgn(pgn_text)
    if session.total_plies <= 0:
        raise InvalidInputError("This external game has no moves to analyze.")
    if session.total_plies > MAX_REVIEW_PLIES:
        raise InvalidInputError(
            f"Game Review supports up to {MAX_REVIEW_PLIES} plies.",
            details={"total_plies": session.total_plies, "max_plies": MAX_REVIEW_PLIES},
        )
    clean_preset, depth, use_book, _ = _validate_external_review_options(
        preset, options
    )
    state = session.to_state()
    players = state.get("players") or {}
    baseline_white = row.get("white_rating")
    baseline_black = row.get("black_rating")
    request = ReviewRequest(
        game_id=_external_archive_game_id(row),
        start_fen=session.start_fen,
        moves=tuple(session.move_ucis()),
        preset=clean_preset,
        depth=depth,
        white_name=str((players.get("white") or {}).get("name") or row.get("white_name") or "White"),
        black_name=str((players.get("black") or {}).get("name") or row.get("black_name") or "Black"),
        result=str((state.get("status") or {}).get("result") or row.get("result") or "*"),
        baseline_white=int(baseline_white) if isinstance(baseline_white, int) else None,
        baseline_black=int(baseline_black) if isinstance(baseline_black, int) else None,
        use_book=use_book,
        owner=owner,
    )
    return request, row


def _prepare_external_review_data(
    store: GameStore,
    client_id: str,
    *,
    ext_id: str,
    preset: str = "standard",
    options: Mapping[str, Any] | None = None,
    owner: str = "scout",
) -> dict[str, Any]:
    request, row = _external_review_request(
        store,
        client_id,
        ext_id=ext_id,
        preset=preset,
        options=options,
        owner=owner,
    )
    plan = review_plan(request, opening_book=get_default_book())
    plan["ext_id"] = str(row["id"])
    return plan


def _find_external_confirm_positions_data(
    store: GameStore,
    client_id: str,
    *,
    ext_id: str,
    preset: str = "standard",
    evals_payload: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
    owner: str = "scout",
) -> dict[str, Any]:
    request, _ = _external_review_request(
        store,
        client_id,
        ext_id=ext_id,
        preset=preset,
        options=options,
        owner=owner,
    )
    AryChessApi._check_expected_signature(request, options)
    evals = AryChessApi._client_evals(request, evals_payload)
    book = get_default_book()
    plan = review_plan(request, opening_book=book)
    missing = [
        index
        for index in plan["needed_positions"]
        if index not in plan["terminal_positions"] and index not in evals
    ]
    if missing:
        raise InvalidInputError(
            "Some positions were not searched by the browser engine.",
            details={"missing_positions": missing},
        )
    confirm_depth, wanted = confirm_positions(request, evals, opening_book=book)
    return {
        "signature": request.signature,
        "confirm_depth": confirm_depth,
        "positions": [
            {"index": index, "fen": plan["fens"][index]} for index in wanted
        ],
        "needed_positions": wanted,
    }


def _persist_external_review_report(
    store: GameStore,
    client_id: str,
    *,
    ext_id: str,
    report: Mapping[str, Any],
    max_games_per_client: int | None = None,
) -> dict[str, Any]:
    row = store.get_external_game(ext_id, client_id=client_id)
    if row is None:
        raise InvalidInputError("That external game was not found.")
    pgn_text = str(row.get("pgn") or "").strip()
    session = GameSession.from_pgn(pgn_text)
    target_game_id = _external_archive_game_id(row)
    existing_arch = store.get_game(target_game_id)
    if existing_arch is not None and str(existing_arch.get("client_id") or "") == client_id:
        pass
    else:
        summary = report.get("summary") or {}
        totals = report.get("totals") or {}
        counts = totals.get("counts") or summary.get("counts") or {}
        opening = report.get("opening") or {}
        accuracy = summary.get("accuracy") or {}
        acpl = summary.get("acpl") or {}
        estimated = summary.get("estimated_elo") or {}
        archive_row = {
            **session.to_archive(),
            "game_id": target_game_id,
            "client_id": client_id,
            "opening_eco": opening.get("eco") or row.get("opening_eco"),
            "opening_name": opening.get("name") or row.get("opening_name"),
            "white_accuracy": accuracy.get("white"),
            "black_accuracy": accuracy.get("black"),
            "white_acpl": acpl.get("white"),
            "black_acpl": acpl.get("black"),
            "white_estimated_elo": estimated.get("white"),
            "black_estimated_elo": estimated.get("black"),
            "brilliant_count": int(counts.get("brilliant") or 0),
            "blunder_count": int(counts.get("blunder") or 0),
            "review_preset": report.get("preset"),
            "review_signature": report.get("signature"),
        }
        store.upsert_game(archive_row, max_games_per_client=max_games_per_client)

    summary = report.get("summary") or {}
    totals = report.get("totals") or {}
    counts = totals.get("counts") or summary.get("counts") or {}
    opening = report.get("opening") or {}
    accuracy = summary.get("accuracy") or {}
    acpl = summary.get("acpl") or {}
    estimated = summary.get("estimated_elo") or {}
    timing = report.get("timing") or {}
    existing_arch_row = store.get_game(target_game_id)
    if existing_arch_row is not None:
        store.upsert_game(
            {
                **existing_arch_row,
                "opening_eco": opening.get("eco") or existing_arch_row.get("opening_eco"),
                "opening_name": opening.get("name") or existing_arch_row.get("opening_name"),
                "white_accuracy": accuracy.get("white"),
                "black_accuracy": accuracy.get("black"),
                "white_acpl": acpl.get("white"),
                "black_acpl": acpl.get("black"),
                "white_estimated_elo": estimated.get("white"),
                "black_estimated_elo": estimated.get("black"),
                "brilliant_count": int(counts.get("brilliant") or 0),
                "blunder_count": int(counts.get("blunder") or 0),
                "review_preset": report.get("preset"),
                "review_signature": report.get("signature"),
            },
            max_games_per_client=max_games_per_client,
        )
    store.save_review(
        target_game_id,
        signature=report.get("signature"),
        preset=report.get("preset"),
        schema_version=report.get("schema_version"),
        report=report,
        completed_at=timing.get("finished_at"),
        client_id=client_id,
    )

    metrics = extract_review_metrics_for_player(
        report, str(row.get("player_color") or "white")
    )
    updated_game = store.save_external_game_review(
        str(row["id"]),
        client_id=client_id,
        metrics=metrics,
        archived_game_id=target_game_id,
    )
    player_key = str(row["player_key"])
    player = store.get_tracked_player(player_key, client_id=client_id)
    all_games = store.list_external_games(player_key, client_id=client_id)
    monitor = (
        build_player_monitor(player, all_games) if player is not None else None
    )
    return {
        "external_game": _strip_client_id(updated_game),
        "monitor": monitor,
    }


def _complete_external_review_data(
    store: GameStore,
    client_id: str,
    *,
    ext_id: str,
    preset: str = "standard",
    evals_payload: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
    owner: str = "scout",
    max_games_per_client: int | None = None,
) -> dict[str, Any]:
    request, row = _external_review_request(
        store,
        client_id,
        ext_id=ext_id,
        preset=preset,
        options=options,
        owner=owner,
    )
    AryChessApi._check_expected_signature(request, options)
    evals = AryChessApi._client_evals(request, evals_payload)
    incoming = options or {}
    book = get_default_book()
    plan = review_plan(request, opening_book=book)
    missing = [
        index
        for index in plan["needed_positions"]
        if index not in plan["terminal_positions"] and index not in evals
    ]
    if missing:
        raise InvalidInputError(
            "Some positions were not searched by the browser engine.",
            details={"missing_positions": missing},
        )
    confirm_evals: dict[int, Any] = {}
    if request.confirm_depth > request.base_depth:
        try:
            confirm_evals = search_results_from_payload(
                request, incoming.get("confirm_evals")
            )
        except ValueError as exc:
            raise InvalidInputError(str(exc)) from exc

    report, confirmed = _grade_client_review(request, evals, confirm_evals, book)
    report.setdefault("engine", {})
    report["engine"]["source"] = "client_wasm"
    report["engine"]["self_reported"] = True
    saved = _persist_external_review_report(
        store,
        client_id,
        ext_id=str(row["id"]),
        report=report,
        max_games_per_client=max_games_per_client,
    )
    return {
        "external_game": saved["external_game"],
        "monitor": saved["monitor"],
        "report": report,
        "confirmed": confirmed,
    }


def stateless_fetch_external_player(
    store: GameStore,
    client_id: str,
    platform: str,
    username: str,
    limit: int = 20,
    time_class: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _fetch_external_player_data(
            store,
            client_id,
            platform=platform,
            username=username,
            limit=limit,
            time_class=time_class,
            offset=offset,
        )
    )


def stateless_list_tracked_players(
    store: GameStore, client_id: str
) -> dict[str, Any]:
    return _run_stateless(lambda: _list_tracked_players_data(store, client_id))


def stateless_get_player_monitor(
    store: GameStore, client_id: str, player_key: str
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _get_player_monitor_data(store, client_id, player_key)
    )


def stateless_delete_tracked_player(
    store: GameStore, client_id: str, player_key: str
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _delete_tracked_player_data(store, client_id, player_key)
    )


def stateless_prepare_external_review(
    store: GameStore,
    client_id: str,
    ext_id: str,
    preset: str = "standard",
    options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _prepare_external_review_data(
            store, client_id, ext_id=ext_id, preset=preset, options=options
        )
    )


def stateless_find_external_confirm_positions(
    store: GameStore,
    client_id: str,
    ext_id: str,
    preset: str = "standard",
    evals_payload: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _find_external_confirm_positions_data(
            store,
            client_id,
            ext_id=ext_id,
            preset=preset,
            evals_payload=evals_payload,
            options=options,
        )
    )


def stateless_complete_external_review(
    store: GameStore,
    client_id: str,
    ext_id: str,
    preset: str = "standard",
    evals_payload: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
    *,
    max_games_per_client: int | None = None,
) -> dict[str, Any]:
    return _run_stateless(
        lambda: _complete_external_review_data(
            store,
            client_id,
            ext_id=ext_id,
            preset=preset,
            evals_payload=evals_payload,
            options=options,
            max_games_per_client=max_games_per_client,
        )
    )


def _grade_client_review(
    request: ReviewRequest,
    evals: Mapping[int, Any],
    confirm_evals: Mapping[int, Any],
    book: Any,
) -> tuple[dict[str, Any], bool]:
    """Run Pass 1 + Pass 2 for browser-supplied evaluations without Pass-1 fallback."""

    plan = review_plan(request, opening_book=book)

    def strict_search(board: Any, depth: int, multipv: int) -> Any:
        index = len(board.move_stack)
        if index < 0 or index >= len(plan["fens"]) or board.fen() != plan["fens"][index]:
            return None
        if int(depth) == request.confirm_depth and request.confirm_depth > request.base_depth:
            # Never substitute shallow Pass-1 evals when Pass 2 asks for confirm_depth.
            return confirm_evals.get(index)
        return evals.get(index)

    if not confirm_evals or request.confirm_depth <= request.base_depth:
        report = run_game_review(
            request,
            strict_search,
            opening_book=book,
            engine_name="Stockfish Lite (WASM)",
            engine_version="19-lite-single",
            confirm=False,
        )
        return report, False

    try:
        report = run_game_review(
            request,
            strict_search,
            opening_book=book,
            engine_name="Stockfish Lite (WASM)",
            engine_version="19-lite-single",
            confirm=True,
        )
        terminal_indices = set(plan["terminal_positions"])
        unconfirmed_candidate = any(
            move.get("classification") in {"brilliant", "great"}
            and not move.get("is_book")
            and (
                (
                    (int(move["ply"]) - 1) not in terminal_indices
                    and (int(move["ply"]) - 1) not in confirm_evals
                )
                or (
                    int(move["ply"]) not in terminal_indices
                    and int(move["ply"]) not in confirm_evals
                )
            )
            for move in report.get("moves", [])
        )
        if unconfirmed_candidate:
            return _grade_partial_client_review(request, evals, confirm_evals, book)
        return report, True
    except ReviewCancelled:
        return _grade_partial_client_review(request, evals, confirm_evals, book)


def _grade_partial_client_review(
    request: ReviewRequest,
    evals: Mapping[int, Any],
    confirm_evals: Mapping[int, Any],
    opening_book: Any,
) -> tuple[dict[str, Any], bool]:
    """Confirm every Pass-2 position present in ``confirm_evals`` and leave gaps unconfirmed."""

    started = time.perf_counter()
    started_at = (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    boards = _replay(request)
    total_plies = len(request.moves)
    opening, last_book_ply = _detect_opening(request, opening_book)
    graded_plies = [ply for ply in range(1, total_plies + 1) if ply > last_book_ply]
    needed_positions = (
        list(range(last_book_ply, total_plies + 1)) if graded_plies else []
    )

    eval_store: dict[int, _PositionEval] = {}
    confirmed_positions: set[int] = set()
    searches = 0
    cache_hits = 0
    search_time_ms = 0
    terminal_positions = 0

    for index in needed_positions:
        terminal = _terminal_result(boards[index])
        if terminal is not None:
            terminal_positions += 1
            _store_eval(eval_store, index, terminal)
            continue
        result = evals.get(index)
        if result is None:
            raise InvalidInputError(
                "Some positions were not searched by the browser engine.",
                details={"missing_positions": [index]},
            )
        searches += 1
        search_time_ms += max(0, int(result.time_ms))
        if result.cached:
            cache_hits += 1
        _store_eval(eval_store, index, result)

    records = [
        _base_record(ply, boards, request, opening, last_book_ply)
        for ply in range(1, total_plies + 1)
    ]

    def reclassify() -> None:
        for idx, record in enumerate(records):
            if record["is_book"]:
                _book_record(record)
                continue
            _apply_evals(record, boards, eval_store)
            ply_num = int(record["ply"])
            prev_rec = records[idx - 1] if idx > 0 else None
            prev2_rec = records[idx - 2] if idx > 1 else None
            # A move is Pass-2 confirmed only when both endpoints were confirmed.
            is_confirmed = ((ply_num - 1) in confirmed_positions) and (
                ply_num in confirmed_positions
            )
            _classify_record(
                record,
                boards,
                eval_store,
                prev_rec,
                prev2_rec,
                confirm_position=is_confirmed,
            )

    reclassify()

    for _round in range(MAX_CONFIRM_ROUNDS):
        pending = [
            record
            for record in records
            if record.get("needs_confirmation") and not record.get("is_book")
        ]
        if not pending:
            break
        wanted: set[int] = set()
        for record in pending:
            ply_num = int(record["ply"])
            wanted.add(ply_num - 1)
            wanted.add(ply_num)
        wanted -= confirmed_positions
        wanted = {
            index
            for index in wanted
            if 0 <= index <= total_plies
            and (_terminal_result(boards[index]) is not None or index in confirm_evals)
        }
        if not wanted:
            break
        for index in sorted(wanted):
            terminal = _terminal_result(boards[index])
            if terminal is not None:
                terminal_positions += 1
                _store_eval(eval_store, index, terminal, confirmed=True)
                confirmed_positions.add(index)
                continue
            result = confirm_evals[index]
            searches += 1
            search_time_ms += max(0, int(result.time_ms))
            if result.cached:
                cache_hits += 1
            _store_eval(eval_store, index, result, confirmed=True)
            confirmed_positions.add(index)
        reclassify()

    for record in records:
        if record.get("needs_confirmation"):
            record["confirmed"] = False

    win_probs_white = _win_sequence(request, total_plies, eval_store)
    white = player_metrics(
        "white", records, win_probs_white, baseline_elo=request.baseline_white
    )
    black = player_metrics(
        "black", records, win_probs_white, baseline_elo=request.baseline_black
    )
    elapsed_ms = int(max(0.0, time.perf_counter() - started) * 1000)
    counts = {key: 0 for key in CLASSIFICATION_KEYS}
    for record in records:
        key = record.get("classification")
        if key in counts:
            counts[key] += 1
    total_steps = max(1, len(needed_positions) + len(confirmed_positions))

    report: dict[str, Any] = {
        "available": True,
        "schema_version": REVIEW_SCHEMA_VERSION,
        "phase": 4,
        "status": "complete",
        "game_id": request.game_id,
        "signature": request.signature,
        "preset": request.preset,
        "preset_label": REVIEW_PRESETS[request.preset]["label"],
        "engine": {
            "name": "Stockfish Lite (WASM)",
            "version": "19-lite-single",
            "depth": request.base_depth,
            "confirm_depth": request.confirm_depth,
            "multipv": REVIEW_MULTIPV,
        },
        "model": model_info(),
        "players": {"white": request.white_name, "black": request.black_name},
        "result": request.result,
        "opening": opening.to_dict(),
        "totals": {
            "plies": total_plies,
            "book_moves": sum(1 for record in records if record["is_book"]),
            "forced_moves": sum(1 for record in records if record["is_forced"]),
            "graded_moves": sum(1 for record in records if not record["is_book"]),
            "searched_positions": len(needed_positions),
            "confirmed_positions": len(confirmed_positions),
            "counts": counts,
        },
        "summary": {
            "white": white,
            "black": black,
            "accuracy": {"white": white["accuracy"], "black": black["accuracy"]},
            "acpl": {"white": white["acpl"], "black": black["acpl"]},
            "acpl_trimmed": {
                "white": white["acpl_trimmed"],
                "black": black["acpl_trimmed"],
            },
            "estimated_elo": {
                "white": white["estimated_elo"]["elo"],
                "black": black["estimated_elo"]["elo"],
            },
            "counts": counts,
        },
        "eval_chart": _chart_payload(request, records, win_probs_white, eval_store),
        "key_moments": _key_moments(records),
        "progress": {
            "done": total_steps,
            "total": total_steps,
            "phase": "complete",
            "percent": 100.0,
        },
        "timing": {
            "started_at": started_at,
            "finished_at": (
                datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            ),
            "elapsed_ms": elapsed_ms,
            "search_time_ms": search_time_ms,
            "searches": searches,
            "cache_hits": cache_hits,
            "terminal_positions": terminal_positions,
            "avg_search_ms": round(search_time_ms / searches, 1) if searches else 0.0,
        },
        "moves": records,
    }
    all_confirmed = bool(confirmed_positions) and not any(
        record.get("needs_confirmation")
        for record in records
        if not record.get("is_book")
    )
    return report, all_confirmed
