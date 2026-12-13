"""Online rooms: a shareable code over one authoritative game session.

A room seats two browser clients around the same :class:`GameSession`; anyone
else who opens the link becomes a read-only spectator.  The manager owns the
rooms and one re-entrant lock, which the bridge also takes around every room
game read or write so two tabs never mutate the same session at once.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

from arychess.engine.errors import InvalidInputError
from arychess.engine.game import GameSession

__all__ = [
    "DEFAULT_IDLE_TTL",
    "DEFAULT_MAX_ROOMS",
    "DEFAULT_MAX_WAITING_PER_CLIENT",
    "ROOM_CODE_LENGTH",
    "Room",
    "RoomManager",
    "archive_room_game",
]

ROOM_CODE_LENGTH = 8
DEFAULT_IDLE_TTL = 2 * 60 * 60.0
DEFAULT_MAX_ROOMS = 1000
DEFAULT_MAX_WAITING_PER_CLIENT = 5
# No 0/o or 1/l: room codes are read out loud and typed by hand.
_CODE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"


class Room:
    """One shared table with up to two seated clients.

    Each seat remembers both the browser's stable ``client_id`` (reconnects
    across tabs/devices) and the tab's ``session_id`` (so two tabs of one
    browser are two different players).
    """

    def __init__(
        self,
        room_id: str,
        session: GameSession,
        host: str,
        now: float,
        host_session: str | None = None,
    ) -> None:
        self.room_id = room_id
        self.session = session
        self.white_client = host
        self.white_session = host_session
        self.black_client: str | None = None
        self.black_session: str | None = None
        self.created_at = now
        self.updated_at = now

    @property
    def status(self) -> str:
        if self.session.is_over:
            return "finished"
        return "active" if self.black_client else "waiting"

    def seat_for(self, client_id: str | None, session_id: str | None = None) -> str | None:
        client = str(client_id or "")
        tab = str(session_id or "")
        # A tab that already sat down reconnects to its own seat first.
        if tab:
            if tab == self.white_session:
                return "white"
            if self.black_session and tab == self.black_session:
                return "black"
        if client == self.white_client:
            # A second tab of the same browser has the same client but a new
            # tab id: while Black is open it must take that seat, not White.
            if not tab or self.white_session in (None, tab) or self.black_client:
                return "white"
        if self.black_client and client == self.black_client:
            if (
                not tab
                or self.black_session in (None, tab)
                or self.black_client != self.white_client
            ):
                return "black"
        return None

    def to_state(
        self, client_id: str | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        seat = self.seat_for(client_id, session_id)
        status = self.status
        return {
            "room_id": self.room_id,
            "status": status,
            "seat": seat,
            "spectator": seat is None,
            "seats": {"white": True, "black": bool(self.black_client)},
            "invite_url": f"/?room={self.room_id}",
            # No engine help while the room is waiting or live; the finished
            # game unlocks evaluation and Game Review.
            "fair_play": status != "finished",
            "rematch_available": status == "finished" and seat is not None,
        }


def archive_room_game(
    store: Any,
    room: Room,
    *,
    max_games_per_client: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Archive a room game for both seated players; return rows by client id.

    White keeps the session's own game id. Black gets a deterministic
    derived id so both players own a copy without colliding. Games with
    fewer than two plies are not worth archiving.
    """

    session = room.session
    if session is None or session.total_plies < 2:
        return {}
    rows: dict[str, dict[str, Any]] = {}
    white_row = store.upsert_game(
        {**session.to_archive(), "client_id": room.white_client},
        max_games_per_client=max_games_per_client,
    )
    if white_row is not None:
        rows[room.white_client] = white_row
    if room.black_client and room.black_client != room.white_client:
        black_row = store.upsert_game(
            {
                **session.to_archive(),
                "game_id": f"{session.game_id}-b",
                "client_id": room.black_client,
            },
            max_games_per_client=max_games_per_client,
        )
        if black_row is not None:
            rows[room.black_client] = black_row
    return rows


class RoomManager:
    """Thread-safe room registry with code generation and an idle TTL."""

    def __init__(
        self,
        *,
        clock: Any = time.monotonic,
        idle_ttl: float = DEFAULT_IDLE_TTL,
        max_rooms: int = DEFAULT_MAX_ROOMS,
        on_prune: Callable[[Room], None] | None = None,
        max_waiting_per_client: int = DEFAULT_MAX_WAITING_PER_CLIENT,
    ) -> None:
        self.lock = threading.RLock()
        self._clock = clock
        self._idle_ttl = float(idle_ttl)
        self._max_rooms = max(1, int(max_rooms))
        self._max_waiting_per_client = max(1, int(max_waiting_per_client))
        self._on_prune = on_prune
        self._rooms: dict[str, Room] = {}

    def create_room(
        self,
        client_id: str,
        options: Mapping[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> Room:
        if options is not None and not isinstance(options, Mapping):
            raise InvalidInputError("Room options must be an object.")
        pruned: list[Room] = []
        error: Exception | None = None
        room: Room | None = None
        with self.lock:
            now = self._clock()
            pruned = self._prune(now)
            client_str = str(client_id)
            waiting = sorted(
                (
                    room
                    for room in self._rooms.values()
                    if room.status == "waiting" and room.white_client == client_str
                ),
                key=lambda room: (room.updated_at, room.created_at),
            )
            excess = len(waiting) - (self._max_waiting_per_client - 1)
            for room in waiting[: max(0, excess)]:
                pruned.append(self._rooms.pop(room.room_id))
            while len(self._rooms) >= self._max_rooms:
                evictable = sorted(
                    (
                        room
                        for room in self._rooms.values()
                        if room.status in {"finished", "waiting"}
                    ),
                    key=lambda room: (
                        0 if room.status == "finished" else 1,
                        room.updated_at,
                        room.created_at,
                    ),
                )
                if not evictable:
                    break
                pruned.append(self._rooms.pop(evictable[0].room_id))
            if len(self._rooms) >= self._max_rooms:
                error = InvalidInputError(
                    "Server room capacity reached. Please try again shortly."
                )
            else:
                session = GameSession.new_game("online", options)
                if session.clock is not None:
                    # The clock runs only once both players are seated.
                    session.clock.stop()
                room = Room(
                    self._new_code(),
                    session,
                    str(client_id),
                    now,
                    host_session=str(session_id) if session_id else None,
                )
                self._rooms[room.room_id] = room
        self._notify_pruned(pruned)
        if error is not None:
            raise error
        assert room is not None
        return room

    def join_room(
        self, room_id: Any, client_id: str, *, session_id: str | None = None
    ) -> Room:
        if not isinstance(room_id, str) or not room_id.strip():
            raise InvalidInputError("Enter a room code to join.")
        code = room_id.strip().lower()
        pruned: list[Room] = []
        room: Room | None = None
        missing = False
        with self.lock:
            now = self._clock()
            pruned = self._prune(now)
            room = self._rooms.get(code)
            if room is None:
                missing = True
            else:
                client = str(client_id)
                tab = str(session_id) if session_id else None
                if room.seat_for(client, tab) is None and room.black_client is None:
                    room.black_client = client
                    room.black_session = tab
                    if room.session.clock is not None:
                        room.session.clock.start()
                # A returning seated client keeps its seat; anyone else spectates.
                room.updated_at = now
        self._notify_pruned(pruned)
        if missing:
            raise InvalidInputError(
                "That room was not found or has expired.",
                details={"room_id": code},
            )
        assert room is not None
        return room

    def get_room(self, room_id: str | None) -> Room | None:
        if not room_id:
            return None
        code = str(room_id).strip().lower()
        if not code:
            return None
        with self.lock:
            return self._rooms.get(code)

    @property
    def room_count(self) -> int:
        with self.lock:
            return len(self._rooms)

    def prune_expired(self) -> int:
        """Evict rooms that have been idle past ``idle_ttl``."""

        return len(self.prune_expired_rooms())

    def prune_expired_rooms(self) -> list[Room]:
        with self.lock:
            pruned = self._prune(self._clock())
        self._notify_pruned(pruned)
        return pruned

    def _notify_pruned(self, rooms: list[Room]) -> None:
        if self._on_prune is None:
            return
        for room in rooms:
            try:
                self._on_prune(room)
            except Exception:
                logger.debug("Could not archive pruned room %s", room.room_id, exc_info=True)

    def touch(self, room: Room) -> None:
        with self.lock:
            room.updated_at = self._clock()

    def rematch(
        self, room: Room, client_id: str | None, session_id: str | None = None
    ) -> Room:
        with self.lock:
            if room.seat_for(client_id, session_id) is None:
                raise InvalidInputError("Only the players can start a rematch.")
            if room.status != "finished":
                raise InvalidInputError("Finish the game before a rematch.")
            if not room.black_client:
                raise InvalidInputError("Wait for an opponent before a rematch.")
            # Colors swap for the next game: the seats move with the players.
            room.white_client, room.black_client = room.black_client, room.white_client
            room.white_session, room.black_session = (
                room.black_session,
                room.white_session,
            )
            room.session.rematch_swap()
            room.updated_at = self._clock()
            return room

    # -- internals -------------------------------------------------------
    def _new_code(self) -> str:
        while True:
            code = "".join(
                secrets.choice(_CODE_ALPHABET) for _ in range(ROOM_CODE_LENGTH)
            )
            if code not in self._rooms:
                return code

    def _prune(self, now: float) -> list[Room]:
        if self._idle_ttl <= 0:
            return []
        pruned: list[Room] = []
        for code, room in list(self._rooms.items()):
            if now - room.updated_at >= self._idle_ttl:
                popped = self._rooms.pop(code, None)
                if popped is not None:
                    pruned.append(popped)
        return pruned
