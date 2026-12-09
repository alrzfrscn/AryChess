"""Domain errors with stable codes for the JSON bridge."""

from __future__ import annotations

from typing import Any

__all__ = [
    "AryChessError",
    "GameOverError",
    "IllegalMoveError",
    "InvalidFenError",
    "InvalidInputError",
    "InvalidModeError",
    "InvalidPgnError",
    "InvalidPlyError",
    "PromotionRequiredError",
]


class AryChessError(Exception):
    """Base class for errors that are safe to expose to the UI."""

    code = "arychess_error"

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return payload


class InvalidFenError(AryChessError):
    code = "invalid_fen"


class InvalidPgnError(AryChessError):
    code = "invalid_pgn"


class IllegalMoveError(AryChessError):
    code = "illegal_move"


class PromotionRequiredError(AryChessError):
    code = "promotion_required"


class InvalidPlyError(AryChessError):
    code = "invalid_ply"


class GameOverError(AryChessError):
    code = "game_over"


class InvalidModeError(AryChessError):
    code = "invalid_mode"


class InvalidInputError(AryChessError):
    code = "invalid_input"
