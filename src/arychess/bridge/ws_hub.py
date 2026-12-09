"""Event-driven WebSocket broadcast hub for online rooms.

Zero background polling loops and zero idle CPU: rooms keep only a set of
subscribed WebSockets and push JSON payloads only when a room mutation or
clock-timeout transition occurs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

__all__ = ["RoomHub"]

logger = logging.getLogger(__name__)

_SEND_TIMEOUT_SECONDS = 5.0
_CLOSE_TIMEOUT_SECONDS = 2.0


class RoomHub:
    """Thread-safe / event-loop-local registry of WebSockets per room."""

    def __init__(self, max_per_room: int = 64, max_total: int = 2000) -> None:
        self._rooms: dict[str, set[Any]] = {}
        self._max_per_room = max(0, int(max_per_room))
        self._max_total = max(0, int(max_total))

    @staticmethod
    def _normalize_room(room_id: str) -> str:
        return str(room_id or "").strip().lower()

    @property
    def connection_count(self) -> int:
        """Total WebSocket connections currently subscribed across all rooms."""

        return sum(len(sockets) for sockets in self._rooms.values())

    @property
    def room_count(self) -> int:
        """Number of rooms that currently have at least one subscriber."""

        return len(self._rooms)

    def room_connection_count(self, room_id: str) -> int:
        """Number of active WebSocket subscribers for ``room_id``."""

        key = self._normalize_room(room_id)
        if not key:
            return 0
        return len(self._rooms.get(key, ()))

    def connect(self, room_id: str, ws: Any) -> bool:
        """Subscribe an already-accepted WebSocket; False when full/invalid."""

        key = self._normalize_room(room_id)
        if not key or ws is None:
            return False
        sockets = self._rooms.setdefault(key, set())
        if ws in sockets:
            return True
        if len(sockets) >= self._max_per_room or self.connection_count >= self._max_total:
            if not sockets:
                self._rooms.pop(key, None)
            return False
        sockets.add(ws)
        return True

    def disconnect(self, room_id: str, ws: Any) -> None:
        """Unsubscribe ``ws`` from ``room_id`` and drop empty room sets."""

        key = self._normalize_room(room_id)
        if not key:
            return
        sockets = self._rooms.get(key)
        if not sockets:
            return
        sockets.discard(ws)
        if not sockets:
            self._rooms.pop(key, None)

    async def broadcast(self, room_id: str, payload: Any) -> int:
        """Send JSON ``payload`` concurrently to every subscriber of ``room_id``.

        Dead or stalled sockets are silently disconnected so one client never
        blocks another. Returns the count of successful deliveries.
        """

        key = self._normalize_room(room_id)
        if not key:
            return 0
        sockets = tuple(self._rooms.get(key, ()))
        if not sockets:
            return 0

        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        results = await asyncio.gather(
            *(self._send_one(key, ws, encoded, payload) for ws in sockets),
            return_exceptions=True,
        )
        return sum(1 for item in results if item is True)

    async def close_all(
        self,
        *,
        code: int = 1001,
        reason: str = "Server shutting down",
    ) -> int:
        """Close every tracked WebSocket cleanly (used during server shutdown)."""

        sockets: list[Any] = []
        for group in self._rooms.values():
            sockets.extend(group)
        self._rooms.clear()
        if not sockets:
            return 0
        results = await asyncio.gather(
            *(self._close_one(ws, code=code, reason=reason) for ws in sockets),
            return_exceptions=True,
        )
        return sum(1 for item in results if item is True)

    async def close_room(
        self, room_id: str, *, code: int = 4404, reason: str = "Room closed"
    ) -> int:
        key = self._normalize_room(room_id)
        if not key:
            return 0
        sockets = tuple(self._rooms.pop(key, ()))
        if not sockets:
            return 0
        results = await asyncio.gather(
            *(self._close_one(ws, code=code, reason=reason) for ws in sockets),
            return_exceptions=True,
        )
        return sum(1 for item in results if item is True)

    async def _send_one(
        self, room_id: str, ws: Any, encoded: str, raw_payload: Any
    ) -> bool:
        try:
            send_text = getattr(ws, "send_text", None)
            if callable(send_text):
                await asyncio.wait_for(
                    send_text(encoded), timeout=_SEND_TIMEOUT_SECONDS
                )
            else:
                await asyncio.wait_for(
                    ws.send_json(raw_payload), timeout=_SEND_TIMEOUT_SECONDS
                )
            return True
        except Exception:
            logger.debug(
                "Removing dead WebSocket from room %s during broadcast",
                room_id,
                exc_info=True,
            )
            self.disconnect(room_id, ws)
            return False

    @staticmethod
    async def _close_one(ws: Any, *, code: int, reason: str) -> bool:
        try:
            try:
                await asyncio.wait_for(
                    ws.close(code=code, reason=reason), timeout=_CLOSE_TIMEOUT_SECONDS
                )
            except TypeError:
                await asyncio.wait_for(
                    ws.close(code=code), timeout=_CLOSE_TIMEOUT_SECONDS
                )
            return True
        except Exception:
            return False
