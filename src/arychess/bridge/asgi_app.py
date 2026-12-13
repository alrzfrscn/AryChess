"""Async ASGI application (Starlette + Uvicorn) for scalable web hosting.

Designed for 100-1,000 concurrent users on a single ``--workers 1`` process:
- Homepage boot (``GET /api/info``, ``GET /api/samples``, ``GET /api/drills``,
  ``GET /api/openings/*``, initial ``POST /api/get_game_state`` and archive reads)
  allocates zero :class:`SessionManager` entries.
- Idle sessions and online rooms perform zero server polling.
- Room updates push instantaneously over :class:`RoomHub` WebSockets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import mimetypes
import os
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import anyio
import chess
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from arychess.bridge.api import (
    DEFAULT_PUBLIC_MAX_GAMES,
    AryChessApi,
    is_public_web_env,
    stateless_archive_count,
    stateless_clear_game_archive,
    stateless_complete_external_review,
    stateless_delete_archived_game,
    stateless_delete_tracked_player,
    stateless_explore_openings,
    stateless_export_archive_pgn,
    stateless_export_pgn,
    stateless_fetch_external_player,
    stateless_find_external_confirm_positions,
    stateless_get_api_info,
    stateless_get_drills,
    stateless_get_game_review,
    stateless_get_player_monitor,
    stateless_get_samples,
    stateless_initial_game_state,
    stateless_list_archived_games,
    stateless_list_tracked_players,
    stateless_prepare_external_review,
    stateless_search_openings,
    stateless_set_analysis_options,
)
from arychess.bridge.rooms import DEFAULT_MAX_ROOMS, RoomManager
from arychess.bridge.sessions import (
    SessionManager,
    is_valid_client_id,
    is_valid_session_id,
)
from arychess.bridge.ws_hub import RoomHub
from arychess.engine.game import new_game_id
from arychess.paths import WEB_ROOT

__all__ = [
    "RateLimitMiddleware",
    "SecurityHeadersMiddleware",
    "create_asgi_app",
    "create_public_app",
]

logger = logging.getLogger(__name__)

_DEFAULT_MAX_SESSIONS = 2000
_DEFAULT_IDLE_TTL = 1800.0
_MAINTENANCE_INTERVAL_SECONDS = 600.0
_ARCHIVE_MAX_AGE_DAYS = 60
_WS_HEARTBEAT_SECONDS = 30.0
_MAX_SMALL_BODY_BYTES = 256 * 1024
_MAX_LARGE_BODY_BYTES = 2 * 1024 * 1024

_RATE_LIMIT_GENERAL_PER_MINUTE = 120
_RATE_LIMIT_EXPENSIVE_PER_MINUTE = 20
_RATE_LIMIT_MAX_CLIENTS = 10_000
_EXPENSIVE_RATE_LIMIT_METHODS = frozenset(
    {
        "create_room",
        "load_pgn",
        "complete_client_review",
        "save_current_game",
        "fetch_external_player",
        "complete_external_review",
    }
)

_LARGE_BODY_METHODS = frozenset(
    {
        "complete_client_review",
        "find_review_confirm_positions",
        "complete_external_review",
        "find_external_confirm_positions",
    }
)
_ROOM_BROADCAST_METHODS = frozenset(
    {
        "join_room",
        "make_move",
        "resign_game",
        "offer_or_accept_draw",
        "rematch_room",
    }
)
_PUBLIC_ALLOWED_METHODS = frozenset(
    {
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
        "get_engine_status",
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
        "fetch_external_player",
        "list_tracked_players",
        "get_player_monitor",
        "delete_tracked_player",
        "load_external_game",
        "prepare_external_review",
        "find_external_confirm_positions",
        "complete_external_review",
    }
)
_ALL_API_METHODS = frozenset(
    name
    for name in dir(AryChessApi)
    if not name.startswith("_") and callable(getattr(AryChessApi, name))
)

_ROOM_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'wasm-unsafe-eval'; "
    "worker-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self'; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)

_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
    ("content-security-policy", _CSP_POLICY),
)

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".wasm": "application/wasm",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".pgn": "application/x-chess-pgn",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}

_LONG_CACHE_PREFIXES = ("assets/fonts/", "assets/pieces/", "assets/vendor/")


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {token}")


def _valid_public_client(raw: str) -> bool:
    return is_valid_client_id(raw) and raw.lower() != "local"


def _split_host_port(netloc: str, default_port: int | None) -> tuple[str, int | None] | None:
    text = netloc.strip().lower()
    if not text or "@" in text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return None
        host = text[: end + 1]
        rest = text[end + 1 :]
        if not rest:
            return host, default_port
        if not rest.startswith(":") or not rest[1:].isdigit():
            return None
        return host, int(rest[1:])
    if ":" in text:
        host, port_str = text.rsplit(":", 1)
        if not host or not port_str.isdigit():
            return None
        return host, int(port_str)
    return text, default_port


def _origin_matches_host(origin: str, host: str) -> bool:
    raw_origin = origin.strip()
    raw_host = host.strip().lower()
    if not raw_origin or raw_origin.lower() == "null" or not raw_host:
        return False
    parsed = urlparse(raw_origin)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        return False
    default_port = 80 if scheme == "http" else 443
    origin_hp = _split_host_port(parsed.netloc, default_port)
    host_hp = _split_host_port(raw_host, default_port)
    if origin_hp is None or host_hp is None:
        return False
    return origin_hp == host_hp


def _encode_json(payload: Any) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _bytes_response(
    body: bytes,
    status_code: int = 200,
    *,
    headers: dict[str, str] | None = None,
) -> Response:
    merged_headers = {"Cache-Control": "no-store"}
    if headers:
        merged_headers.update(headers)
    return Response(
        content=body,
        status_code=status_code,
        media_type="application/json; charset=utf-8",
        headers=merged_headers,
    )


def _json_response(
    payload: Any,
    status_code: int = 200,
    *,
    headers: dict[str, str] | None = None,
) -> Response:
    return _bytes_response(_encode_json(payload), status_code=status_code, headers=headers)


def _stamp_initial_state(template_data: dict[str, Any]) -> dict[str, Any]:
    """Shallow-copy the pre-built initial Pass & Play state with a fresh id & timestamp."""

    game_id = new_game_id()
    created_at = (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    state = dict(template_data)
    state["game_id"] = game_id
    state["created_at"] = created_at
    evaluation = dict(template_data["evaluation"])
    token = dict(evaluation["token"])
    token["game_id"] = game_id
    evaluation["token"] = token
    state["evaluation"] = evaluation
    return {"ok": True, "data": state, "error": None}


def _error_response(status_code: int, code: str, message: str) -> Response:
    return _json_response(
        {
            "ok": False,
            "data": None,
            "error": {"code": code, "message": message},
        },
        status_code=status_code,
    )


def _etag_matches(header_value: str | None, etag: str) -> bool:
    if not header_value:
        return False
    for part in header_value.split(","):
        token = part.strip()
        if token == "*" or token.removeprefix("W/").strip() == etag:
            return True
    return False


class SecurityHeadersMiddleware:
    """Attach security headers to every HTTP response without buffering bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in _SECURITY_HEADERS:
                    headers[key] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _ClientBucket:
    """Dual token-bucket state for a single client IP."""

    __slots__ = (
        "general_tokens",
        "general_ts",
        "expensive_tokens",
        "expensive_ts",
    )

    def __init__(self, general_cap: float, expensive_cap: float, now: float) -> None:
        self.general_tokens = general_cap
        self.general_ts = now
        self.expensive_tokens = expensive_cap
        self.expensive_ts = now


class RateLimitMiddleware:
    """Bounded-memory O(1) per-IP token-bucket rate limiter for POST /api/*."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        general_per_minute: int = _RATE_LIMIT_GENERAL_PER_MINUTE,
        expensive_per_minute: int = _RATE_LIMIT_EXPENSIVE_PER_MINUTE,
        max_clients: int = _RATE_LIMIT_MAX_CLIENTS,
    ) -> None:
        self.app = app
        self._general_cap = float(max(1, general_per_minute))
        self._general_rate = self._general_cap / 60.0
        self._expensive_cap = float(max(1, expensive_per_minute))
        self._expensive_rate = self._expensive_cap / 60.0
        self._max_clients = max(1, max_clients)
        self._buckets: OrderedDict[str, _ClientBucket] = OrderedDict()

    @staticmethod
    def _client_ip(scope: Scope) -> str:
        client = scope.get("client")
        if client and len(client) >= 1 and client[0]:
            return str(client[0])
        return "unknown"

    def _evict_idle_bucket(self, now: float, *, exclude: str | None = None) -> bool:
        """Evict one refilled bucket among the 64 oldest, if any."""

        for key in list(self._buckets)[:64]:
            if key == exclude:
                continue
            bucket = self._buckets.get(key)
            if bucket is None:
                continue
            general = min(
                self._general_cap,
                bucket.general_tokens + max(0.0, now - bucket.general_ts) * self._general_rate,
            )
            expensive = min(
                self._expensive_cap,
                bucket.expensive_tokens + max(0.0, now - bucket.expensive_ts) * self._expensive_rate,
            )
            if general >= self._general_cap and expensive >= self._expensive_cap:
                del self._buckets[key]
                return True
        return False

    def _consume(self, client_ip: str, method_name: str, now: float) -> int | None:
        bucket = self._buckets.get(client_ip)
        if bucket is None:
            bucket = _ClientBucket(self._general_cap, self._expensive_cap, now)
            self._buckets[client_ip] = bucket
            while len(self._buckets) > self._max_clients:
                if not self._evict_idle_bucket(now, exclude=client_ip):
                    self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(client_ip)

        elapsed_gen = max(0.0, now - bucket.general_ts)
        bucket.general_tokens = min(
            self._general_cap, bucket.general_tokens + elapsed_gen * self._general_rate
        )
        bucket.general_ts = now

        is_expensive = method_name in _EXPENSIVE_RATE_LIMIT_METHODS
        if is_expensive:
            elapsed_exp = max(0.0, now - bucket.expensive_ts)
            bucket.expensive_tokens = min(
                self._expensive_cap,
                bucket.expensive_tokens + elapsed_exp * self._expensive_rate,
            )
            bucket.expensive_ts = now
            if bucket.expensive_tokens < 1.0:
                deficit = 1.0 - bucket.expensive_tokens
                return max(1, math.ceil(deficit / self._expensive_rate))

        if bucket.general_tokens < 1.0:
            deficit = 1.0 - bucket.general_tokens
            return max(1, math.ceil(deficit / self._general_rate))

        bucket.general_tokens -= 1.0
        if is_expensive:
            bucket.expensive_tokens -= 1.0
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        method = scope.get("method") or ""
        if method == "POST" and path.startswith("/api/"):
            method_name = path[5:].strip("/")
        elif method == "GET" and (
            path.startswith("/api/openings/") or path.startswith("/api/archive/")
        ):
            method_name = ""
        else:
            await self.app(scope, receive, send)
            return
        client_ip = self._client_ip(scope)
        retry_after = self._consume(client_ip, method_name, time.monotonic())
        if retry_after is not None:
            response = _json_response(
                {
                    "ok": False,
                    "data": None,
                    "error": {
                        "code": "rate_limited",
                        "message": "Too many requests. Please slow down.",
                    },
                },
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


async def _read_body_bounded(request: Request, max_bytes: int) -> tuple[bytes | None, str | None]:
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        try:
            declared = int(raw_len)
        except ValueError:
            return None, "invalid_request"
        if declared <= 0:
            return None, "invalid_request"
        if declared > max_bytes:
            return None, "payload_too_large"

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            return None, "payload_too_large"
        chunks.append(chunk)
    if total <= 0:
        return None, "invalid_request"
    return b"".join(chunks), None


async def _maintenance_loop(
    sessions: SessionManager,
    rooms: RoomManager,
    *,
    public_web: bool,
    interval_seconds: float = _MAINTENANCE_INTERVAL_SECONDS,
    hub: RoomHub | None = None,
) -> None:
    try:
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                pruned_rooms = await anyio.to_thread.run_sync(
                    rooms.prune_expired_rooms
                )
                dropped_rooms = len(pruned_rooms)
                dropped_sessions = await anyio.to_thread.run_sync(
                    sessions.prune_expired
                )
                if hub is not None:
                    for room in pruned_rooms:
                        try:
                            await hub.close_room(
                                room.room_id, code=4404, reason="Room expired"
                            )
                        except Exception:
                            logger.debug(
                                "Failed to close expired room sockets", exc_info=True
                            )
                pruned_games = 0
                if public_web:
                    pruned_games = await anyio.to_thread.run_sync(
                        sessions.store.prune_old_games, _ARCHIVE_MAX_AGE_DAYS
                    )
                if dropped_rooms or dropped_sessions or pruned_games:
                    logger.info(
                        "Maintenance pruned %s rooms, %s sessions, %s archived games",
                        dropped_rooms,
                        dropped_sessions,
                        pruned_games,
                    )
            except Exception:  # pragma: no cover - maintenance must never crash loop
                logger.exception("Periodic maintenance iteration failed")
    except asyncio.CancelledError:
        raise


def create_asgi_app(
    *,
    public_web: bool = True,
    engine_path: str | None = None,
    db_path: str | Path | None = None,
    max_sessions: int = _DEFAULT_MAX_SESSIONS,
    idle_ttl: float = _DEFAULT_IDLE_TTL,
    max_rooms: int = DEFAULT_MAX_ROOMS,
    max_games_per_client: int | None = DEFAULT_PUBLIC_MAX_GAMES,
    web_root: Path = WEB_ROOT,
    rate_limit: bool = True,
) -> Starlette:
    """Create the async Starlette application for AryChess."""

    resolved_root = Path(web_root).resolve()
    resolved_public = bool(public_web)
    effective_rate_limit = bool(
        resolved_public
        and rate_limit
        and os.environ.get("ARYCHESS_RATE_LIMIT", "").strip() != "0"
    )
    _sessions_holder: list[SessionManager | None] = [None]

    def _archive_pruned_room(room: Any) -> None:
        try:
            manager = _sessions_holder[0]
            if manager is None:
                return
            session = getattr(room, "session", None)
            if session is None or int(getattr(session, "total_plies", 0) or 0) < 2:
                return
            manager.store.upsert_game(
                {
                    **session.to_archive(),
                    "client_id": getattr(room, "white_client", "") or "local",
                },
                max_games_per_client=max_games_per_client,
            )
        except Exception:
            logger.debug("Failed to archive pruned room game", exc_info=True)

    rooms = RoomManager(
        idle_ttl=idle_ttl, max_rooms=max_rooms, on_prune=_archive_pruned_room
    )
    sessions = SessionManager(
        engine_path=None if resolved_public else engine_path,
        db_path=db_path,
        max_sessions=max_sessions,
        idle_ttl=idle_ttl,
        rooms=rooms,
        public_web=resolved_public,
        max_games_per_client=max_games_per_client,
        max_rooms=max_rooms,
    )
    _sessions_holder[0] = sessions
    hub = RoomHub()
    fallback_api_holder: list[AryChessApi | None] = [None]

    # Pre-serialize invariant homepage-boot JSON payloads once at app creation.
    _CACHED_SAMPLES_BYTES = _encode_json(stateless_get_samples())
    _CACHED_DRILLS_BYTES = _encode_json(stateless_get_drills())
    _CACHED_START_EXPLORE_BYTES = _encode_json(stateless_explore_openings())
    _CACHED_INFO_BYTES: bytes | None = (
        _encode_json(
            stateless_get_api_info(
                public_web=True,
                store=sessions.store,
                worker=None,
                room_websocket=True,
                stateless_get=True,
            )
        )
        if resolved_public
        else None
    )
    _INITIAL_STATE_TEMPLATE: dict[str, Any] | None = (
        stateless_initial_game_state(public_web=True, worker=None)["data"]
        if resolved_public
        else None
    )

    def _get_fallback_api() -> AryChessApi:
        api = fallback_api_holder[0]
        if api is None:
            if sessions._worker is None and not resolved_public:
                from arychess.engine.stockfish import StockfishManager

                sessions._worker = StockfishManager(path=engine_path)
            api = AryChessApi(
                engine_path=engine_path,
                worker=sessions._worker,
                store=sessions.store,
                client_id="local",
                rooms=rooms,
                public_web=False,
                max_games_per_client=max_games_per_client,
            )
            fallback_api_holder[0] = api
        return api

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        task = asyncio.create_task(
            _maintenance_loop(sessions, rooms, public_web=resolved_public, hub=hub),
            name="arychess-maintenance",
        )
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await hub.close_all()
            if fallback_api_holder[0] is not None:
                await anyio.to_thread.run_sync(fallback_api_holder[0]._detach)
                fallback_api_holder[0] = None
            await anyio.to_thread.run_sync(sessions.close)

    # -- stateless GET endpoints -----------------------------------------
    async def api_health(request: Request) -> Response:
        if resolved_public:
            client_raw = (request.headers.get("x-chess-client") or "").strip()
            if client_raw and not _valid_public_client(client_raw):
                return _error_response(
                    400,
                    "invalid_client",
                    "A valid non-local X-Chess-Client header is required.",
                )
            return _json_response({"ok": True, "status": "healthy"})

        payload = stateless_get_api_info(
            public_web=False,
            store=sessions.store,
            worker=sessions._worker,
            room_websocket=True,
            stateless_get=True,
        )
        return _json_response(payload)

    async def api_info(request: Request) -> Response:
        if resolved_public:
            client_raw = (request.headers.get("x-chess-client") or "").strip()
            if client_raw and not _valid_public_client(client_raw):
                return _error_response(
                    400,
                    "invalid_client",
                    "A valid non-local X-Chess-Client header is required.",
                )
            if _CACHED_INFO_BYTES is not None:
                return _bytes_response(_CACHED_INFO_BYTES)
        payload = stateless_get_api_info(
            public_web=resolved_public,
            store=sessions.store,
            worker=sessions._worker,
            room_websocket=True,
            stateless_get=True,
        )
        return _json_response(payload)

    async def api_samples(request: Request) -> Response:
        return _bytes_response(_CACHED_SAMPLES_BYTES)

    async def api_drills(request: Request) -> Response:
        return _bytes_response(_CACHED_DRILLS_BYTES)

    async def api_archive_count(request: Request) -> Response:
        client_raw = (request.headers.get("x-chess-client") or "").strip()
        if resolved_public:
            if not _valid_public_client(client_raw):
                return _error_response(
                    400,
                    "invalid_client",
                    "A valid non-local X-Chess-Client header is required.",
                )
            effective_client = client_raw
        else:
            effective_client = client_raw if is_valid_client_id(client_raw) else "local"
        payload = await anyio.to_thread.run_sync(
            stateless_archive_count, sessions.store, effective_client
        )
        return _json_response(payload)

    async def api_openings_search(request: Request) -> Response:
        query = request.query_params.get("q", "")
        eco = request.query_params.get("eco", "")
        raw_limit = request.query_params.get("limit", "40")
        limit: Any = 40
        if raw_limit != "":
            try:
                limit = int(raw_limit)
            except ValueError:
                return _error_response(
                    400,
                    "invalid_input",
                    "Opening search limit must be a whole number.",
                )
        payload = await anyio.to_thread.run_sync(
            lambda: stateless_search_openings(
                query=query, eco_prefix=eco, limit=limit
            )
        )
        return _json_response(payload, status_code=200 if payload.get("ok") else 400)

    async def api_openings_explore(request: Request) -> Response:
        moves = request.query_params.get("moves", "")
        start_fen = request.query_params.get("start_fen")
        if not moves.strip() and (
            start_fen is None or start_fen.strip() in ("", chess.STARTING_FEN)
        ):
            return _bytes_response(_CACHED_START_EXPLORE_BYTES)
        payload = await anyio.to_thread.run_sync(
            lambda: stateless_explore_openings(moves=moves, start_fen=start_fen)
        )
        return _json_response(payload, status_code=200 if payload.get("ok") else 400)

    async def api_not_found(request: Request) -> Response:
        return _error_response(404, "not_found", "Unknown route.")

    # -- lazy stateful POST /api/{method} --------------------------------
    async def api_post_method(request: Request) -> Response:
        content_type = (
            (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        )
        if content_type != "application/json":
            return _error_response(
                400, "invalid_request", "Content-Type must be application/json."
            )

        if (request.headers.get("sec-fetch-site") or "").strip().lower() == "cross-site":
            return _error_response(
                403, "forbidden_origin", "Cross-origin API requests are not allowed."
            )

        if "origin" in request.headers:
            origin = request.headers.get("origin") or ""
            host = request.headers.get("host") or ""
            if not _origin_matches_host(origin, host):
                return _error_response(
                    403, "forbidden_origin", "Cross-origin API requests are not allowed."
                )

        method_name = request.path_params.get("method", "").strip("/")
        if method_name not in _ALL_API_METHODS:
            return _error_response(
                404, "unknown_method", f"Unknown API method: {method_name}"
            )
        if resolved_public and method_name not in _PUBLIC_ALLOWED_METHODS:
            return _error_response(
                403,
                "forbidden_method",
                f"API method '{method_name}' is disabled in public web mode.",
            )

        max_bytes = (
            _MAX_LARGE_BODY_BYTES
            if method_name in _LARGE_BODY_METHODS
            else _MAX_SMALL_BODY_BYTES
        )
        body, err_code = await _read_body_bounded(request, max_bytes)
        if err_code == "payload_too_large":
            return _error_response(
                413, "payload_too_large", "Request body exceeds the maximum size."
            )
        if err_code is not None or body is None:
            return _error_response(400, "invalid_request", "A JSON body is required.")

        try:
            payload = json.loads(
                body.decode("utf-8"), parse_constant=_reject_json_constant
            )
        except (UnicodeDecodeError, ValueError):
            return _error_response(
                400, "invalid_json", "The request body is not valid JSON."
            )

        args = payload.get("args", []) if isinstance(payload, dict) else []
        kwargs = payload.get("kwargs", {}) if isinstance(payload, dict) else {}
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            return _error_response(
                400, "invalid_request", "Use {args: [], kwargs: {}}."
            )

        session_raw = (request.headers.get("x-chess-session") or "").strip()
        client_raw = (request.headers.get("x-chess-client") or "").strip()

        if resolved_public:
            if not is_valid_session_id(session_raw):
                return _error_response(
                    400, "invalid_session", "Use a 1-64 character session token."
                )
            if not _valid_public_client(client_raw):
                return _error_response(
                    400,
                    "invalid_client",
                    "A valid non-local X-Chess-Client header is required.",
                )
            effective_client = client_raw
        else:
            if session_raw and not is_valid_session_id(session_raw):
                return _error_response(
                    400, "invalid_session", "Use a 1-64 character session token."
                )
            effective_client = (
                client_raw if is_valid_client_id(client_raw) else "local"
            )

        try:
            existing: AryChessApi | None = (
                await anyio.to_thread.run_sync(
                    sessions.peek, session_raw, client_raw or None
                )
                if session_raw
                else fallback_api_holder[0]
            )
        except ValueError as exc:
            code = "invalid_client" if "client" in str(exc).lower() else "invalid_session"
            return _error_response(400, code, str(exc))

        # Zero-session boot & archive path when session doesn't exist yet.
        if existing is None:
            if not args and not kwargs:
                if method_name == "get_game_state" and _INITIAL_STATE_TEMPLATE is not None:
                    return _json_response(_stamp_initial_state(_INITIAL_STATE_TEMPLATE))
                if method_name == "get_samples":
                    return _bytes_response(_CACHED_SAMPLES_BYTES)
                if method_name == "get_drills":
                    return _bytes_response(_CACHED_DRILLS_BYTES)
                if method_name == "get_api_info" and _CACHED_INFO_BYTES is not None:
                    return _bytes_response(_CACHED_INFO_BYTES)
                if method_name == "get_opening_explorer":
                    return _bytes_response(_CACHED_START_EXPLORE_BYTES)
            stateless_result, handled = await _dispatch_stateless(
                method_name,
                args,
                kwargs,
                sessions=sessions,
                client_id=effective_client,
                public_web=resolved_public,
                max_games_per_client=max_games_per_client,
            )
            if handled:
                return _json_response(stateless_result)

        if session_raw:
            try:
                target = await anyio.to_thread.run_sync(
                    sessions.api_for, session_raw, effective_client
                )
            except ValueError as exc:
                code = (
                    "invalid_client"
                    if "client" in str(exc).lower()
                    else "invalid_session"
                )
                return _error_response(400, code, str(exc))
        else:
            target = await anyio.to_thread.run_sync(_get_fallback_api)

        def _invoke_and_check() -> tuple[dict[str, Any], dict[str, Any] | None]:
            prev_timeout = False
            if method_name in ("get_game_state", "engine_poll"):
                with target._lock:
                    room = target._room()
                    if room is not None:
                        prev_timeout = room.session._timeout is not None

            try:
                result = getattr(target, method_name)(*args, **kwargs)
            except TypeError as exc:
                return (
                    {
                        "ok": False,
                        "data": None,
                        "error": {"code": "invalid_request", "message": str(exc)},
                    },
                    None,
                )

            if (
                method_name == "get_api_info"
                and isinstance(result, dict)
                and result.get("ok")
                and isinstance(result.get("data"), dict)
            ):
                caps = result["data"].get("capabilities")
                if isinstance(caps, dict):
                    caps["room_websocket"] = True
                    caps["stateless_get"] = True
                    caps["sse_events"] = False

            broadcast_msg: dict[str, Any] | None = None
            if (
                isinstance(result, dict)
                and result.get("ok")
                and isinstance(result.get("data"), dict)
            ):
                data = result["data"]
                state = data.get("state") if method_name == "engine_poll" else data
                if isinstance(state, dict):
                    room_info = state.get("room")
                    if isinstance(room_info, dict) and room_info.get("room_id"):
                        should_broadcast = False
                        if method_name in _ROOM_BROADCAST_METHODS:
                            should_broadcast = True
                        elif method_name in ("get_game_state", "engine_poll"):
                            status_state = (state.get("status") or {}).get("state")
                            if status_state == "timeout" and not prev_timeout:
                                should_broadcast = True
                                if method_name == "get_game_state":
                                    with target._lock:
                                        target._archive_terminal(state)
                        if should_broadcast:
                            broadcast_msg = {
                                "type": "room_update",
                                "room_id": room_info["room_id"],
                                "revision": state.get("revision"),
                                "room_status": room_info.get("status"),
                            }
            return result, broadcast_msg

        result, broadcast_msg = await anyio.to_thread.run_sync(_invoke_and_check)
        if broadcast_msg is not None:
            await hub.broadcast(broadcast_msg["room_id"], broadcast_msg)
        return _json_response(result)

    # -- WebSocket endpoint ----------------------------------------------
    async def ws_room(websocket: WebSocket) -> None:
        sec_fetch_site = (websocket.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site == "cross-site":
            await websocket.close(code=4403)
            return
        if "origin" in websocket.headers:
            origin = websocket.headers.get("origin") or ""
            host = websocket.headers.get("host") or ""
            if not _origin_matches_host(origin, host):
                await websocket.close(code=4403)
                return

        raw_room_id = str(websocket.path_params.get("room_id") or "").strip()
        code = raw_room_id.lower()
        if not _ROOM_ID_RE.fullmatch(code):
            await websocket.accept()
            await websocket.close(code=4404, reason="Room not found")
            return

        pruned_rooms = await anyio.to_thread.run_sync(rooms.prune_expired_rooms)
        for pruned_room in pruned_rooms:
            try:
                await hub.close_room(
                    pruned_room.room_id, code=4404, reason="Room expired"
                )
            except Exception:
                logger.debug("Failed to close expired room sockets", exc_info=True)
        if rooms.get_room(code) is None:
            await websocket.accept()
            await websocket.close(code=4404, reason="Room not found")
            return

        await websocket.accept()
        if not hub.connect(code, websocket):
            try:
                await websocket.close(
                    code=4429, reason="Room connection limit reached"
                )
            except (RuntimeError, ConnectionError, OSError):
                pass
            return
        missed_pongs = 0
        try:
            await websocket.send_json({"type": "connected", "room_id": code})
            while True:
                try:
                    message = await asyncio.wait_for(
                        websocket.receive(), timeout=_WS_HEARTBEAT_SECONDS
                    )
                except asyncio.TimeoutError:
                    try:
                        await asyncio.wait_for(
                            websocket.send_json({"type": "ping"}), timeout=5.0
                        )
                    except Exception:
                        break
                    missed_pongs += 1
                    if missed_pongs >= 2:
                        break
                    continue

                if message.get("type") == "websocket.disconnect":
                    break
                missed_pongs = 0
                text = message.get("text")
                if text is not None and len(text.encode("utf-8", "ignore")) > 1024:
                    try:
                        await websocket.close(
                            code=1009, reason="Message too large"
                        )
                    except (RuntimeError, ConnectionError, OSError):
                        pass
                    break
                if text is not None:
                    cleaned = text.strip()
                    if cleaned == "ping":
                        await websocket.send_text("pong")
                    elif cleaned.startswith("{"):
                        try:
                            parsed = json.loads(cleaned)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict) and parsed.get("type") == "ping":
                            await websocket.send_json({"type": "pong"})
        except (
            WebSocketDisconnect,
            RuntimeError,
            ConnectionError,
            OSError,
            asyncio.TimeoutError,
        ):
            pass
        finally:
            hub.disconnect(code, websocket)

    # -- static file serving ---------------------------------------------
    async def serve_static(request: Request) -> Response:
        raw_path = request.path_params.get("path", "")
        relative = unquote(raw_path).lstrip("/")
        if not relative:
            relative = "index.html"
        candidate = (resolved_root / relative).resolve()
        try:
            candidate.relative_to(resolved_root)
        except ValueError:
            return Response(status_code=403)
        if candidate.is_dir():
            candidate = (candidate / "index.html").resolve()
            try:
                candidate.relative_to(resolved_root)
            except ValueError:
                return Response(status_code=403)
        if not candidate.is_file():
            return Response(status_code=404)

        rel_posix = candidate.relative_to(resolved_root).as_posix().lower()
        suffix = candidate.suffix.lower()
        content_type = (
            _MIME_TYPES.get(suffix)
            or mimetypes.guess_type(candidate.name)[0]
            or "application/octet-stream"
        )
        cache_control = (
            "public, max-age=604800"
            if suffix in {".wasm", ".woff2"} or rel_posix.startswith(_LONG_CACHE_PREFIXES)
            else "no-cache"
        )
        stat = await anyio.to_thread.run_sync(candidate.stat)
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        headers = {
            "Cache-Control": cache_control,
            "ETag": etag,
        }
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        if request.method == "HEAD":
            return Response(
                status_code=200,
                headers={
                    **headers,
                    "Content-Type": content_type,
                    "Content-Length": str(stat.st_size),
                },
            )
        return FileResponse(
            candidate,
            status_code=200,
            media_type=content_type,
            stat_result=stat,
            headers=headers,
        )

    routes = [
        Route("/api/health", api_health, methods=["GET", "HEAD"]),
        Route("/api/info", api_info, methods=["GET", "HEAD"]),
        Route("/api/samples", api_samples, methods=["GET", "HEAD"]),
        Route("/api/drills", api_drills, methods=["GET", "HEAD"]),
        Route("/api/archive/count", api_archive_count, methods=["GET", "HEAD"]),
        Route("/api/openings/search", api_openings_search, methods=["GET", "HEAD"]),
        Route("/api/openings/explore", api_openings_explore, methods=["GET", "HEAD"]),
        Route("/api/{method:str}", api_post_method, methods=["POST"]),
        Route(
            "/api/{rest:path}",
            api_not_found,
            methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"],
        ),
        WebSocketRoute("/ws/room/{room_id:str}", ws_room),
        Route("/", serve_static, methods=["GET", "HEAD"]),
        Route("/{path:path}", serve_static, methods=["GET", "HEAD"]),
    ]

    app = Starlette(routes=routes, lifespan=lifespan)
    if effective_rate_limit:
        app.add_middleware(RateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.state.sessions = sessions
    app.state.rooms = rooms
    app.state.hub = hub
    app.state.store = sessions.store
    app.state.public_web = resolved_public
    app.state.rate_limit_enabled = effective_rate_limit
    return app


async def _dispatch_stateless(
    method_name: str,
    args: list[Any],
    kwargs: dict[str, Any],
    *,
    sessions: SessionManager,
    client_id: str,
    public_web: bool,
    max_games_per_client: int | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Execute read-only / boot / archive methods without creating a session."""

    try:
        if method_name == "get_api_info":
            def _info() -> dict[str, Any]:
                return stateless_get_api_info(
                    public_web=public_web,
                    store=sessions.store,
                    worker=sessions._worker,
                    room_websocket=True,
                    stateless_get=True,
                )
            return _info(*args, **kwargs), True

        if method_name == "get_samples":
            def _samples() -> dict[str, Any]:
                return stateless_get_samples()
            return _samples(*args, **kwargs), True

        if method_name == "get_drills":
            def _drills() -> dict[str, Any]:
                return stateless_get_drills()
            return _drills(*args, **kwargs), True

        if method_name == "search_openings":
            return (
                await anyio.to_thread.run_sync(
                    lambda: stateless_search_openings(*args, **kwargs)
                )
            ), True

        if method_name == "get_opening_explorer":
            return (
                await anyio.to_thread.run_sync(
                    lambda: stateless_explore_openings(*args, **kwargs)
                )
            ), True

        if method_name == "get_game_state":
            def _state() -> dict[str, Any]:
                return stateless_initial_game_state(
                    public_web=public_web, worker=sessions._worker
                )
            return _state(*args, **kwargs), True

        if method_name == "set_analysis_options" and public_web:
            def _opts(options: Any = None) -> dict[str, Any]:
                return stateless_set_analysis_options(options, public_web=True)
            return _opts(*args, **kwargs), True

        if method_name == "export_pgn":
            def _export() -> dict[str, Any]:
                return stateless_export_pgn()
            return _export(*args, **kwargs), True

        if method_name == "get_game_review":
            def _review(full: bool = True) -> dict[str, Any]:
                return stateless_get_game_review(full=full)
            return _review(*args, **kwargs), True

        if method_name == "list_archived_games":
            def _list(
                limit: int = 50,
                offset: int = 0,
                mode: str | None = None,
                query: str | None = None,
                include_stats: bool = True,
            ) -> dict[str, Any]:
                return stateless_list_archived_games(
                    sessions.store,
                    client_id,
                    limit=limit,
                    offset=offset,
                    mode=mode,
                    query=query,
                    include_stats=include_stats,
                    public_web=public_web,
                )
            return await anyio.to_thread.run_sync(lambda: _list(*args, **kwargs)), True

        if method_name == "delete_archived_game":
            def _delete(game_id: str) -> dict[str, Any]:
                return stateless_delete_archived_game(
                    sessions.store, client_id, game_id, public_web=public_web
                )
            return await anyio.to_thread.run_sync(lambda: _delete(*args, **kwargs)), True

        if method_name == "clear_game_archive":
            def _clear() -> dict[str, Any]:
                return stateless_clear_game_archive(
                    sessions.store, client_id, public_web=public_web
                )
            return await anyio.to_thread.run_sync(lambda: _clear(*args, **kwargs)), True

        if method_name == "export_archive_pgn":
            def _export_arch(game_ids: Any = None) -> dict[str, Any]:
                return stateless_export_archive_pgn(
                    sessions.store, client_id, game_ids=game_ids
                )
            return (
                await anyio.to_thread.run_sync(lambda: _export_arch(*args, **kwargs)),
                True,
            )

        if method_name == "fetch_external_player":
            def _fetch_ext(
                platform: str,
                username: str,
                limit: int = 20,
                time_class: str | None = None,
                offset: int = 0,
            ) -> dict[str, Any]:
                return stateless_fetch_external_player(
                    sessions.store,
                    client_id,
                    platform=platform,
                    username=username,
                    limit=limit,
                    time_class=time_class,
                    offset=offset,
                )
            return (
                await anyio.to_thread.run_sync(lambda: _fetch_ext(*args, **kwargs)),
                True,
            )

        if method_name == "list_tracked_players":
            def _list_players() -> dict[str, Any]:
                return stateless_list_tracked_players(sessions.store, client_id)
            return (
                await anyio.to_thread.run_sync(lambda: _list_players(*args, **kwargs)),
                True,
            )

        if method_name == "get_player_monitor":
            def _monitor(player_key: str) -> dict[str, Any]:
                return stateless_get_player_monitor(
                    sessions.store, client_id, player_key
                )
            return (
                await anyio.to_thread.run_sync(lambda: _monitor(*args, **kwargs)),
                True,
            )

        if method_name == "delete_tracked_player":
            def _del_player(player_key: str) -> dict[str, Any]:
                return stateless_delete_tracked_player(
                    sessions.store, client_id, player_key
                )
            return (
                await anyio.to_thread.run_sync(lambda: _del_player(*args, **kwargs)),
                True,
            )

        if method_name == "prepare_external_review":
            def _prep_ext(
                ext_id: str,
                preset: str = "standard",
                options: Any = None,
            ) -> dict[str, Any]:
                return stateless_prepare_external_review(
                    sessions.store,
                    client_id,
                    ext_id=ext_id,
                    preset=preset,
                    options=options,
                )
            return (
                await anyio.to_thread.run_sync(lambda: _prep_ext(*args, **kwargs)),
                True,
            )

        if method_name == "find_external_confirm_positions":
            def _confirm_ext(
                ext_id: str,
                preset: str = "standard",
                evals_payload: Any = None,
                options: Any = None,
            ) -> dict[str, Any]:
                return stateless_find_external_confirm_positions(
                    sessions.store,
                    client_id,
                    ext_id=ext_id,
                    preset=preset,
                    evals_payload=evals_payload,
                    options=options,
                )
            return (
                await anyio.to_thread.run_sync(lambda: _confirm_ext(*args, **kwargs)),
                True,
            )

        if method_name == "complete_external_review":
            def _complete_ext(
                ext_id: str,
                preset: str = "standard",
                evals_payload: Any = None,
                options: Any = None,
            ) -> dict[str, Any]:
                return stateless_complete_external_review(
                    sessions.store,
                    client_id,
                    ext_id=ext_id,
                    preset=preset,
                    evals_payload=evals_payload,
                    options=options,
                    max_games_per_client=max_games_per_client,
                )
            return (
                await anyio.to_thread.run_sync(lambda: _complete_ext(*args, **kwargs)),
                True,
            )
    except TypeError as exc:
        return (
            {
                "ok": False,
                "data": None,
                "error": {"code": "invalid_request", "message": str(exc)},
            },
            True,
        )

    return None, False


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def create_public_app() -> Starlette:
    """Zero-arg ASGI factory for Uvicorn (``uvicorn arychess.bridge.asgi_app:create_public_app --factory``)."""

    raw_public = os.environ.get("ARYCHESS_PUBLIC")
    if raw_public is None or not raw_public.strip():
        public_web = True
    else:
        public_web = is_public_web_env()

    max_sessions = _env_int("ARYCHESS_MAX_SESSIONS", _DEFAULT_MAX_SESSIONS)
    max_rooms = _env_int("ARYCHESS_MAX_ROOMS", DEFAULT_MAX_ROOMS)
    idle_ttl = _env_float("ARYCHESS_IDLE_TTL", _DEFAULT_IDLE_TTL)
    db_path = os.environ.get("ARYCHESS_DB_PATH") or None
    raw_max_games = os.environ.get("ARYCHESS_MAX_GAMES_PER_CLIENT", "").strip()
    if raw_max_games:
        max_games: int | None = _env_int(
            "ARYCHESS_MAX_GAMES_PER_CLIENT", DEFAULT_PUBLIC_MAX_GAMES
        )
    else:
        max_games = DEFAULT_PUBLIC_MAX_GAMES if public_web else None

    rate_limit = os.environ.get("ARYCHESS_RATE_LIMIT", "").strip() != "0"

    return create_asgi_app(
        public_web=public_web,
        db_path=db_path,
        max_sessions=max_sessions,
        idle_ttl=idle_ttl,
        max_rooms=max_rooms,
        max_games_per_client=max_games,
        rate_limit=rate_limit,
    )
