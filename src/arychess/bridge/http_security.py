"""Shared, dependency-free HTTP security helpers for both transports.

Stdlib only: the desktop build ships ``web_server.py`` without the ``[web]``
extras (no Starlette/Uvicorn), so nothing here may import them.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

__all__ = [
    "CLIENT_MISMATCH_MESSAGE",
    "PUBLIC_ALLOWED_METHODS",
    "origin_matches_host",
    "reject_json_constant",
    "session_error",
    "valid_public_client",
]

CLIENT_MISMATCH_MESSAGE = "Session is bound to a different client id."

_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

PUBLIC_ALLOWED_METHODS = frozenset(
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


def reject_json_constant(token: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {token}")


def valid_public_client(raw: str) -> bool:
    text = (raw or "").strip() if isinstance(raw, str) else ""
    return bool(_ID_PATTERN.fullmatch(text)) and text.lower() != "local"


def _split_host_port(
    netloc: str, default_port: int | None
) -> tuple[str, int | None] | None:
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


def origin_matches_host(origin: str, host: str) -> bool:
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


def session_error(exc: ValueError) -> tuple[int, str, str]:
    """Map a SessionManager ``ValueError`` to ``(http_status, error_code, message)``."""

    text = str(exc)
    message = text.lower()
    if "different client" in message:
        return 403, "session_client_mismatch", text
    if "client" in message:
        return 400, "invalid_client", text
    return 400, "invalid_session", text
