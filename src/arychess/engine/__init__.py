"""Authoritative chess rules, notation and game sessions."""

from arychess.engine.errors import (
    AryChessError,
    GameOverError,
    IllegalMoveError,
    InvalidFenError,
    InvalidInputError,
    InvalidModeError,
    InvalidPgnError,
    InvalidPlyError,
    PromotionRequiredError,
)
from arychess.engine.coordinator import EngineCoordinator
from arychess.engine.fen import validate_fen
from arychess.engine.game import VALID_MODES, GameSession
from arychess.engine.material import material_summary
from arychess.engine.pgn_io import build_pgn, parse_pgn
from arychess.engine.stockfish import (
    ELO_PRESETS,
    EngineToken,
    StockfishManager,
    elo_profile,
)
from arychess.engine.status import position_status

__all__ = [
    "AryChessError",
    "ELO_PRESETS",
    "EngineCoordinator",
    "EngineToken",
    "GameOverError",
    "GameSession",
    "IllegalMoveError",
    "InvalidFenError",
    "InvalidInputError",
    "InvalidModeError",
    "InvalidPgnError",
    "InvalidPlyError",
    "PromotionRequiredError",
    "StockfishManager",
    "VALID_MODES",
    "build_pgn",
    "elo_profile",
    "material_summary",
    "parse_pgn",
    "position_status",
    "validate_fen",
]
