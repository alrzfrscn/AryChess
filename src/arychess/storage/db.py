"""Local SQLite archive for games and completed Game Review reports.

The store is deliberately small and synchronous: every write happens on the
PyWebView API thread while the API's re-entrant lock is held.  A second lock
here protects callers that use the store directly from multiple threads.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from arychess.paths import DEFAULT_DB_PATH

__all__ = ["GAME_COLUMNS", "GameStore", "default_db_path"]

GAME_COLUMNS: tuple[str, ...] = (
    "game_id",
    "created_at",
    "updated_at",
    "mode",
    "source",
    "event",
    "white_name",
    "black_name",
    "bot_elo",
    "bot_pace",
    "player_color",
    "time_control",
    "result",
    "termination_state",
    "termination_reason",
    "winner",
    "total_plies",
    "start_fen",
    "final_fen",
    "pgn",
    "moves_json",
    "headers_json",
    "opening_eco",
    "opening_name",
    "white_accuracy",
    "black_accuracy",
    "white_acpl",
    "black_acpl",
    "white_estimated_elo",
    "black_estimated_elo",
    "brilliant_count",
    "blunder_count",
    "review_preset",
    "review_signature",
    "client_id",
)

# The archive list ships one row per game to the browser; moves_json and
# headers_json are only needed when a game is actually opened.
_LIST_COLUMNS = tuple(
    column for column in GAME_COLUMNS if column not in {"moves_json", "headers_json"}
)

_EXTERNAL_COLUMNS = (
    "id", "client_id", "player_key", "platform", "username", "external_id",
    "url", "played_at", "time_class", "time_control", "rated", "white_name",
    "black_name", "white_rating", "black_rating", "player_color",
    "player_result", "result", "termination", "opening_eco", "opening_name",
    "total_plies", "pgn", "analyzed", "player_accuracy", "opponent_accuracy",
    "player_acpl", "player_estimated_elo", "opening_accuracy",
    "middlegame_accuracy", "endgame_accuracy", "brilliant_count", "great_count",
    "best_count", "inaccuracy_count", "mistake_count", "miss_count",
    "blunder_count", "review_preset", "review_signature", "archived_game_id",
    "analyzed_at",
)

# A plain re-archive (opening another game) carries no review metrics.  Keep the
# values a completed review already stored instead of overwriting them with NULL.
_REVIEW_COLUMNS = frozenset(
    {
        "white_accuracy",
        "black_accuracy",
        "white_acpl",
        "black_acpl",
        "white_estimated_elo",
        "black_estimated_elo",
        "brilliant_count",
        "blunder_count",
        "review_preset",
        "review_signature",
        "opening_eco",
        "opening_name",
    }
)

_COLUMN_TYPES: dict[str, str] = {
    "bot_elo": "INTEGER",
    "total_plies": "INTEGER",
    "white_accuracy": "REAL",
    "black_accuracy": "REAL",
    "white_acpl": "REAL",
    "black_acpl": "REAL",
    "white_estimated_elo": "INTEGER",
    "black_estimated_elo": "INTEGER",
    "brilliant_count": "INTEGER",
    "blunder_count": "INTEGER",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    game_id TEXT PRIMARY KEY,
    created_at TEXT,
    updated_at TEXT,
    mode TEXT,
    source TEXT,
    event TEXT,
    white_name TEXT,
    black_name TEXT,
    bot_elo INTEGER,
    bot_pace TEXT,
    player_color TEXT,
    time_control TEXT,
    result TEXT,
    termination_state TEXT,
    termination_reason TEXT,
    winner TEXT,
    total_plies INTEGER,
    start_fen TEXT,
    final_fen TEXT,
    pgn TEXT,
    moves_json TEXT,
    headers_json TEXT,
    opening_eco TEXT,
    opening_name TEXT,
    white_accuracy REAL,
    black_accuracy REAL,
    white_acpl REAL,
    black_acpl REAL,
    white_estimated_elo INTEGER,
    black_estimated_elo INTEGER,
    brilliant_count INTEGER,
    blunder_count INTEGER,
    review_preset TEXT,
    review_signature TEXT,
    client_id TEXT NOT NULL DEFAULT 'local'
);
CREATE TABLE IF NOT EXISTS reviews (
    game_id TEXT PRIMARY KEY,
    signature TEXT,
    preset TEXT,
    schema_version INTEGER,
    completed_at TEXT,
    report_json TEXT,
    FOREIGN KEY (game_id) REFERENCES games(game_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS games_updated_at ON games (updated_at DESC);
CREATE TABLE IF NOT EXISTS tracked_players (
    player_key TEXT PRIMARY KEY,
    client_id TEXT NOT NULL DEFAULT 'local',
    platform TEXT NOT NULL,
    username TEXT NOT NULL,
    display_name TEXT,
    title TEXT,
    profile_url TEXT,
    ratings_json TEXT,
    last_synced_at TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS tracked_players_client_sync ON tracked_players (client_id, last_synced_at DESC);
CREATE TABLE IF NOT EXISTS external_games (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL DEFAULT 'local',
    player_key TEXT NOT NULL,
    platform TEXT NOT NULL,
    username TEXT NOT NULL,
    external_id TEXT NOT NULL,
    url TEXT,
    played_at TEXT,
    time_class TEXT,
    time_control TEXT,
    rated INTEGER,
    white_name TEXT,
    black_name TEXT,
    white_rating INTEGER,
    black_rating INTEGER,
    player_color TEXT,
    player_result TEXT,
    result TEXT,
    termination TEXT,
    opening_eco TEXT,
    opening_name TEXT,
    total_plies INTEGER,
    pgn TEXT,
    analyzed INTEGER NOT NULL DEFAULT 0,
    player_accuracy REAL,
    opponent_accuracy REAL,
    player_acpl REAL,
    player_estimated_elo INTEGER,
    opening_accuracy REAL,
    middlegame_accuracy REAL,
    endgame_accuracy REAL,
    brilliant_count INTEGER NOT NULL DEFAULT 0,
    great_count INTEGER NOT NULL DEFAULT 0,
    best_count INTEGER NOT NULL DEFAULT 0,
    inaccuracy_count INTEGER NOT NULL DEFAULT 0,
    mistake_count INTEGER NOT NULL DEFAULT 0,
    miss_count INTEGER NOT NULL DEFAULT 0,
    blunder_count INTEGER NOT NULL DEFAULT 0,
    review_preset TEXT,
    review_signature TEXT,
    archived_game_id TEXT,
    analyzed_at TEXT,
    FOREIGN KEY (player_key) REFERENCES tracked_players(player_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS external_games_player_played ON external_games (player_key, played_at DESC);
CREATE INDEX IF NOT EXISTS external_games_client_sig ON external_games (client_id, review_signature);
"""


def default_db_path() -> Path:
    return DEFAULT_DB_PATH


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class GameStore:
    """Thread-safe access to the two-table local archive."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_games_per_client: int | None = None,
    ) -> None:
        raw = str(path) if path is not None else ""
        self.path: str | Path = raw if raw == ":memory:" else Path(raw or DEFAULT_DB_PATH)
        self.max_games_per_client: int | None = (
            max(1, int(max_games_per_client))
            if max_games_per_client is not None
            else None
        )
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
                self._conn.execute("PRAGMA temp_store = MEMORY")
                self._conn.execute("PRAGMA cache_size = -32000")
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database file was first created."""

        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(games)")}
        if "client_id" not in existing:
            # Existing rows belong to the desktop client, never to a web visitor.
            self._conn.execute(
                "ALTER TABLE games ADD COLUMN client_id TEXT NOT NULL DEFAULT 'local'"
            )
        self._conn.execute("UPDATE games SET client_id = 'local' WHERE client_id IS NULL")
        for column in GAME_COLUMNS:
            if column not in existing and column != "client_id":
                col_type = _COLUMN_TYPES.get(column, "TEXT")
                self._conn.execute(f"ALTER TABLE games ADD COLUMN {column} {col_type}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS games_client_updated "
            "ON games (client_id, updated_at DESC)"
        )

    # -- games -----------------------------------------------------------
    def upsert_game(
        self,
        record: Mapping[str, Any],
        *,
        max_games_per_client: int | None = None,
    ) -> dict[str, Any] | None:
        game_id = str(record.get("game_id") or "").strip()
        if not game_id:
            raise ValueError("An archived game needs a game_id.")
        row = {key: record.get(key) for key in GAME_COLUMNS}
        row["game_id"] = game_id
        row["client_id"] = record.get("client_id") or "local"
        if not row.get("updated_at"):
            row["updated_at"] = _utc_now()
        columns = ", ".join(GAME_COLUMNS)
        placeholders = ", ".join("?" for _ in GAME_COLUMNS)
        updates = ", ".join(
            f"{column} = COALESCE(excluded.{column}, games.{column})"
            if column in _REVIEW_COLUMNS
            else f"{column} = excluded.{column}"
            for column in GAME_COLUMNS
            if column != "game_id" and column != "client_id"
        )
        # The first client to archive a game keeps it, so opening a share link
        # and replaying the game never moves it into the visitor's archive.
        updates = f"{updates}, client_id = games.client_id"
        limit = (
            max_games_per_client
            if max_games_per_client is not None
            else self.max_games_per_client
        )
        with self._lock:
            self._conn.execute(
                f"INSERT INTO games ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT(game_id) DO UPDATE SET {updates} "
                "WHERE games.client_id = excluded.client_id",
                [row[column] for column in GAME_COLUMNS],
            )
            # Only return the row if the caller owns it; never leak another
            # client's row (and client_id) on a game_id conflict.
            stored = self._conn.execute(
                "SELECT * FROM games WHERE game_id = ? AND client_id = ?",
                (game_id, row["client_id"]),
            ).fetchone()
            if stored is not None and limit is not None:
                limit_val = max(1, int(limit))
                victim_rows = self._conn.execute(
                    "SELECT game_id FROM games "
                    "WHERE client_id = ? "
                    "ORDER BY updated_at DESC, created_at DESC, rowid DESC "
                    "LIMIT -1 OFFSET ?",
                    (row["client_id"], limit_val),
                ).fetchall()
                if victim_rows:
                    victim_ids = [victim[0] for victim in victim_rows]
                    victim_placeholders = ", ".join("?" for _ in victim_ids)
                    self._conn.execute(
                        f"DELETE FROM games WHERE game_id IN ({victim_placeholders})",
                        victim_ids,
                    )
            self._conn.commit()
        return dict(stored) if stored is not None else None

    def get_game(self, game_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM games WHERE game_id = ?", (str(game_id),)
            ).fetchone()
        return dict(row) if row is not None else None

    def get_games_by_ids(
        self,
        game_ids: Sequence[str],
        client_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch multiple games in bulk using parameterized IN queries."""

        ordered_ids = list(
            dict.fromkeys(str(gid).strip() for gid in game_ids if str(gid).strip())
        )
        if not ordered_ids:
            return []
        by_id: dict[str, dict[str, Any]] = {}
        chunk_size = 500
        with self._lock:
            for start in range(0, len(ordered_ids), chunk_size):
                chunk = ordered_ids[start : start + chunk_size]
                placeholders = ", ".join("?" for _ in chunk)
                params: list[Any] = list(chunk)
                scope = ""
                if client_id is not None:
                    scope = " AND client_id = ?"
                    params.append(str(client_id))
                rows = self._conn.execute(
                    f"SELECT * FROM games WHERE game_id IN ({placeholders}){scope}",
                    params,
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    by_id[str(item["game_id"])] = item
        return [by_id[gid] for gid in ordered_ids if gid in by_id]

    @staticmethod
    def _filter_clause(
        *,
        client_id: str | None = None,
        mode: str | None = None,
        query: str | None = None,
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if client_id:
            where.append("client_id = ?")
            params.append(str(client_id))
        if mode:
            where.append("mode = ?")
            params.append(mode)
        if query:
            escaped = (
                query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            needle = f"%{escaped}%"
            where.append(
                "(white_name LIKE ? ESCAPE '\\' OR black_name LIKE ? ESCAPE '\\' "
                "OR event LIKE ? ESCAPE '\\' "
                "OR opening_name LIKE ? ESCAPE '\\' OR opening_eco LIKE ? ESCAPE '\\')"
            )
            params.extend([needle, needle, needle, needle, needle])
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        return clause, params

    def count_games(
        self,
        *,
        client_id: str | None = None,
        mode: str | None = None,
        query: str | None = None,
    ) -> int:
        """Return total archived games matching optional filters via indexed COUNT(*)."""

        clause, params = self._filter_clause(
            client_id=client_id, mode=mode, query=query
        )
        with self._lock:
            return int(
                self._conn.execute(
                    f"SELECT COUNT(*) FROM games{clause}", params
                ).fetchone()[0]
            )

    def list_games(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        mode: str | None = None,
        query: str | None = None,
        client_id: str | None = None,
        include_pgn: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        clause, params = self._filter_clause(
            client_id=client_id, mode=mode, query=query
        )
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        columns = _LIST_COLUMNS if include_pgn else tuple(
            column for column in _LIST_COLUMNS if column != "pgn"
        )
        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) FROM games{clause}", params).fetchone()[0]
            )
            rows = self._conn.execute(
                f"SELECT {', '.join(columns)} FROM games{clause} "
                "ORDER BY updated_at DESC, created_at DESC, game_id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [dict(row) for row in rows], total

    def delete_game(self, game_id: str, client_id: str | None = None) -> bool:
        scope = ""
        params: list[Any] = [str(game_id)]
        if client_id is not None:
            scope = " AND client_id = ?"
            params.append(str(client_id))
        with self._lock:
            cursor = self._conn.execute(
                f"DELETE FROM games WHERE game_id = ?{scope}", params
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def clear(self, *, client_id: str | None = None) -> int:
        with self._lock:
            if client_id:
                scope = "client_id = ?"
                count_sql = f"SELECT COUNT(*) FROM games WHERE {scope}"
                deleted = int(
                    self._conn.execute(count_sql, (str(client_id),)).fetchone()[0]
                )
                self._conn.execute(
                    f"DELETE FROM reviews WHERE game_id IN "
                    f"(SELECT game_id FROM games WHERE {scope})",
                    (str(client_id),),
                )
                self._conn.execute(f"DELETE FROM games WHERE {scope}", (str(client_id),))
            else:
                deleted = int(self._conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])
                self._conn.execute("DELETE FROM reviews")
                self._conn.execute("DELETE FROM games")
            self._conn.commit()
        return deleted

    def prune_old_games(self, max_age_days: int = 60) -> int:
        """Delete archived games (and cascading reviews) older than ``max_age_days``."""

        days = int(max_age_days)
        if days < 0:
            raise ValueError("max_age_days must be non-negative.")
        cutoff = (
            (datetime.now(timezone.utc) - timedelta(days=days))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM games WHERE COALESCE(updated_at, created_at, '') < ?",
                (cutoff,),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    def prune_oldest_games(self, max_total_games: int) -> int:
        """Delete the oldest games (cascading reviews) beyond a global cap."""

        cap = max(0, int(max_total_games))
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM games WHERE game_id IN ("
                "SELECT game_id FROM games "
                "ORDER BY COALESCE(updated_at, created_at, '') DESC, rowid DESC "
                "LIMIT -1 OFFSET ?)",
                (cap,),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    def prune_old_tracked_players(self, max_age_days: int = 60) -> int:
        """Delete tracked players (cascading external games) idle too long."""

        days = max(0, int(max_age_days))
        cutoff = (
            (datetime.now(timezone.utc) - timedelta(days=days))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM tracked_players "
                "WHERE COALESCE(last_synced_at, created_at, '') < ?",
                (cutoff,),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    def prune_oldest_tracked_players(self, max_total_players: int) -> int:
        """Delete the oldest tracked players (cascading) beyond a global cap."""

        cap = max(0, int(max_total_players))
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM tracked_players WHERE player_key IN ("
                "SELECT player_key FROM tracked_players "
                "ORDER BY COALESCE(last_synced_at, created_at, '') DESC, rowid DESC "
                "LIMIT -1 OFFSET ?)",
                (cap,),
            )
            self._conn.commit()
            return int(cursor.rowcount)

    # -- reviews ---------------------------------------------------------
    @staticmethod
    def _decode_report(raw: Any) -> Any:
        if raw is None or raw == "" or raw == b"":
            return {}
        if isinstance(raw, (bytes, bytearray, memoryview)):
            blob = bytes(raw)
            try:
                text = zlib.decompress(blob).decode("utf-8")
            except (zlib.error, UnicodeDecodeError):
                text = blob.decode("utf-8")
        elif isinstance(raw, str):
            text = raw
        else:
            return None
        return json.loads(text)

    def save_review(
        self,
        game_id: str,
        *,
        signature: str | None,
        preset: str | None,
        schema_version: int | None,
        report: Mapping[str, Any] | str,
        completed_at: str | None = None,
        client_id: str | None = None,
    ) -> None:
        raw_json = (
            report
            if isinstance(report, str)
            else json.dumps(report, ensure_ascii=False, separators=(",", ":"))
        )
        payload = zlib.compress(raw_json.encode("utf-8"), level=6)
        with self._lock:
            if client_id is not None:
                owner = self._conn.execute(
                    "SELECT 1 FROM games WHERE game_id = ? AND client_id = ?",
                    (str(game_id), str(client_id)),
                ).fetchone()
                if owner is None:
                    # A share-link visitor must not attach a review to the owner's row.
                    return
            self._conn.execute(
                "INSERT INTO reviews "
                "(game_id, signature, preset, schema_version, completed_at, report_json) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(game_id) DO UPDATE SET signature = excluded.signature, "
                "preset = excluded.preset, schema_version = excluded.schema_version, "
                "completed_at = excluded.completed_at, report_json = excluded.report_json",
                (
                    str(game_id),
                    signature,
                    preset,
                    schema_version,
                    completed_at or _utc_now(),
                    payload,
                ),
            )
            self._conn.commit()

    def get_review(self, game_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reviews WHERE game_id = ?", (str(game_id),)
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        try:
            record["report"] = self._decode_report(record.get("report_json"))
        except (ValueError, UnicodeDecodeError):
            record["report"] = None
        return record

    # -- diagnostics -----------------------------------------------------
    def stats(self, *, client_id: str | None = None) -> dict[str, Any]:
        scope = " WHERE client_id = ?" if client_id else ""
        params = (str(client_id),) if client_id else ()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(result = '1-0') AS white_wins, "
                "SUM(result = '0-1') AS black_wins, "
                "SUM(result = '1/2-1/2') AS draws, "
                "SUM(termination_state = 'timeout') AS timeouts, "
                "SUM(review_signature IS NOT NULL) AS reviewed, "
                "AVG(CASE WHEN white_accuracy IS NOT NULL AND black_accuracy IS NOT NULL "
                "THEN (white_accuracy + black_accuracy) / 2.0 END) AS avg_accuracy, "
                "MAX(MAX(COALESCE(white_estimated_elo, 0), "
                "COALESCE(black_estimated_elo, 0))) AS peak_elo "
                f"FROM games{scope}",
                params,
            ).fetchone()
        data = dict(row) if row is not None else {}
        counts = {
            key: int(data.get(key) or 0)
            for key in (
                "total",
                "white_wins",
                "black_wins",
                "draws",
                "timeouts",
                "reviewed",
                "peak_elo",
            )
        }
        counts["avg_accuracy"] = round(float(data.get("avg_accuracy") or 0.0), 1)
        return counts

    def history_trend(
        self, *, limit: int = 12, client_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Reviewed games, oldest first, for the performance sparkline."""

        limit = max(1, min(int(limit), 50))
        scope = " AND client_id = ?" if client_id else ""
        params: tuple[Any, ...] = (str(client_id), limit) if client_id else (limit,)
        with self._lock:
            rows = self._conn.execute(
                "SELECT game_id, updated_at, white_name, black_name, result, "
                "white_accuracy, black_accuracy, white_estimated_elo, black_estimated_elo "
                f"FROM games WHERE review_signature IS NOT NULL{scope} "
                "ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        points: list[dict[str, Any]] = []
        for row in reversed(rows):
            record = dict(row)
            accuracies = [
                float(value)
                for value in (record.get("white_accuracy"), record.get("black_accuracy"))
                if value is not None
            ]
            elos = [
                int(value)
                for value in (
                    record.get("white_estimated_elo"),
                    record.get("black_estimated_elo"),
                )
                if value is not None
            ]
            points.append(
                {
                    "game_id": record["game_id"],
                    "date": record.get("updated_at"),
                    "white_name": record.get("white_name"),
                    "black_name": record.get("black_name"),
                    "result": record.get("result"),
                    "accuracy": round(sum(accuracies) / len(accuracies), 1)
                    if accuracies
                    else None,
                    "estimated_elo": max(elos) if elos else None,
                }
            )
        return points

    # -- tracked external players ----------------------------------------
    @staticmethod
    def make_player_key(client_id: str, platform: str, username: str) -> str:
        return f"{client_id}:{platform.lower()}:{username.strip().lower()}"

    @staticmethod
    def make_external_game_id(
        client_id: str, platform: str, username: str, external_id: str
    ) -> str:
        return f"{client_id}:{platform.lower()}:{username.strip().lower()}:{external_id}"

    def upsert_tracked_player(
        self,
        profile: Mapping[str, Any],
        *,
        client_id: str = "local",
        max_players_per_client: int | None = 20,
    ) -> dict[str, Any]:
        platform = str(profile.get("platform") or "").strip().lower()
        username = str(profile.get("username") or "").strip()
        if not platform or not username:
            raise ValueError("Tracked player requires platform and username.")
        clean_client = str(client_id or "local")
        player_key = self.make_player_key(clean_client, platform, username)
        now = _utc_now()
        ratings_json = json.dumps(
            dict(profile.get("ratings") or {}), ensure_ascii=False
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO tracked_players "
                "(player_key, client_id, platform, username, display_name, title, "
                "profile_url, ratings_json, last_synced_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(player_key) DO UPDATE SET "
                "username = excluded.username, "
                "display_name = COALESCE(excluded.display_name, tracked_players.display_name), "
                "title = excluded.title, "
                "profile_url = COALESCE(excluded.profile_url, tracked_players.profile_url), "
                "ratings_json = excluded.ratings_json, "
                "last_synced_at = excluded.last_synced_at",
                (
                    player_key,
                    clean_client,
                    platform,
                    username,
                    profile.get("display_name") or username,
                    profile.get("title"),
                    profile.get("profile_url"),
                    ratings_json,
                    now,
                    now,
                ),
            )
            if max_players_per_client is not None:
                limit_val = max(1, int(max_players_per_client))
                victims = self._conn.execute(
                    "SELECT player_key FROM tracked_players WHERE client_id = ? "
                    "ORDER BY last_synced_at DESC, rowid DESC LIMIT -1 OFFSET ?",
                    (clean_client, limit_val),
                ).fetchall()
                if victims:
                    keys = [v[0] for v in victims]
                    placeholders = ", ".join("?" for _ in keys)
                    self._conn.execute(
                        f"DELETE FROM tracked_players WHERE player_key IN ({placeholders})",
                        keys,
                    )
            stored = self._conn.execute(
                "SELECT * FROM tracked_players WHERE player_key = ?", (player_key,)
            ).fetchone()
            self._conn.commit()
        return self._decode_player(dict(stored)) if stored else {}

    @staticmethod
    def _decode_player(row: dict[str, Any]) -> dict[str, Any]:
        raw_ratings = row.get("ratings_json")
        ratings: dict[str, Any] = {}
        if isinstance(raw_ratings, str) and raw_ratings.strip():
            try:
                parsed = json.loads(raw_ratings)
                if isinstance(parsed, dict):
                    ratings = parsed
            except ValueError:
                ratings = {}
        row["ratings"] = ratings
        return row

    def list_tracked_players(self, *, client_id: str = "local") -> list[dict[str, Any]]:
        clean_client = str(client_id or "local")
        with self._lock:
            rows = self._conn.execute(
                "SELECT p.*, "
                "COUNT(g.id) AS total_games, "
                "SUM(CASE WHEN g.analyzed = 1 THEN 1 ELSE 0 END) AS analyzed_games, "
                "AVG(CASE WHEN g.analyzed = 1 THEN g.player_accuracy END) AS avg_accuracy, "
                "AVG(CASE WHEN g.analyzed = 1 THEN g.player_estimated_elo END) AS avg_estimated_elo "
                "FROM tracked_players p "
                "LEFT JOIN external_games g ON g.player_key = p.player_key "
                "WHERE p.client_id = ? "
                "GROUP BY p.player_key "
                "ORDER BY p.last_synced_at DESC, p.rowid DESC",
                (clean_client,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = self._decode_player(dict(row))
            item["total_games"] = int(item.get("total_games") or 0)
            item["analyzed_games"] = int(item.get("analyzed_games") or 0)
            avg_acc = item.get("avg_accuracy")
            item["avg_accuracy"] = (
                round(float(avg_acc), 1) if avg_acc is not None else None
            )
            avg_elo = item.get("avg_estimated_elo")
            item["avg_estimated_elo"] = (
                int(round(float(avg_elo))) if avg_elo is not None else None
            )
            items.append(item)
        return items

    def get_tracked_player(
        self, player_key: str, *, client_id: str | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            if client_id is not None:
                row = self._conn.execute(
                    "SELECT * FROM tracked_players WHERE player_key = ? AND client_id = ?",
                    (str(player_key), str(client_id)),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM tracked_players WHERE player_key = ?",
                    (str(player_key),),
                ).fetchone()
        return self._decode_player(dict(row)) if row is not None else None

    def delete_tracked_player(
        self, player_key: str, *, client_id: str | None = None
    ) -> bool:
        scope = " AND client_id = ?" if client_id is not None else ""
        params: list[Any] = [str(player_key)]
        if client_id is not None:
            params.append(str(client_id))
        with self._lock:
            cursor = self._conn.execute(
                f"DELETE FROM tracked_players WHERE player_key = ?{scope}", params
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def upsert_external_games(
        self,
        player_key: str,
        games: Sequence[Mapping[str, Any]],
        *,
        client_id: str = "local",
        max_games_per_player: int | None = 100,
    ) -> int:
        clean_client = str(client_id or "local")
        inserted = 0
        with self._lock:
            for item in games:
                platform = str(item.get("platform") or "").strip().lower()
                username = str(item.get("username") or "").strip()
                external_id = str(item.get("external_id") or "").strip()
                if not platform or not username or not external_id:
                    continue
                row_id = self.make_external_game_id(
                    clean_client, platform, username, external_id
                )
                self._conn.execute(
                    "INSERT INTO external_games "
                    "(id, client_id, player_key, platform, username, external_id, url, "
                    "played_at, time_class, time_control, rated, white_name, black_name, "
                    "white_rating, black_rating, player_color, player_result, result, "
                    "termination, opening_eco, opening_name, total_plies, pgn) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "url = excluded.url, "
                    "played_at = COALESCE(excluded.played_at, external_games.played_at), "
                    "time_class = COALESCE(excluded.time_class, external_games.time_class), "
                    "time_control = COALESCE(excluded.time_control, external_games.time_control), "
                    "white_rating = COALESCE(excluded.white_rating, external_games.white_rating), "
                    "black_rating = COALESCE(excluded.black_rating, external_games.black_rating), "
                    "opening_eco = COALESCE(external_games.opening_eco, excluded.opening_eco), "
                    "opening_name = COALESCE(external_games.opening_name, excluded.opening_name), "
                    "total_plies = excluded.total_plies, "
                    "pgn = excluded.pgn",
                    (
                        row_id,
                        clean_client,
                        player_key,
                        platform,
                        username,
                        external_id,
                        item.get("url"),
                        item.get("played_at"),
                        item.get("time_class"),
                        item.get("time_control"),
                        1 if item.get("rated", True) else 0,
                        item.get("white_name"),
                        item.get("black_name"),
                        item.get("white_rating"),
                        item.get("black_rating"),
                        item.get("player_color"),
                        item.get("player_result"),
                        item.get("result"),
                        item.get("termination"),
                        item.get("opening_eco"),
                        item.get("opening_name"),
                        int(item.get("total_plies") or 0),
                        item.get("pgn"),
                    ),
                )
                inserted += 1
            if max_games_per_player is not None:
                limit_val = max(1, int(max_games_per_player))
                victims = self._conn.execute(
                    "SELECT id FROM external_games WHERE player_key = ? "
                    "ORDER BY analyzed DESC, played_at DESC, rowid DESC LIMIT -1 OFFSET ?",
                    (player_key, limit_val),
                ).fetchall()
                if victims:
                    ids = [v[0] for v in victims]
                    placeholders = ", ".join("?" for _ in ids)
                    self._conn.execute(
                        f"DELETE FROM external_games WHERE id IN ({placeholders})",
                        ids,
                    )
            self._conn.commit()
        return inserted

    def list_external_games(
        self,
        player_key: str,
        *,
        client_id: str | None = None,
        time_class: str | None = None,
        analyzed_only: bool | None = None,
        limit: int = 100,
        include_pgn: bool = True,
    ) -> list[dict[str, Any]]:
        where = ["player_key = ?"]
        params: list[Any] = [str(player_key)]
        if client_id is not None:
            where.append("client_id = ?")
            params.append(str(client_id))
        if time_class:
            where.append("time_class = ?")
            params.append(str(time_class).lower())
        if analyzed_only is True:
            where.append("analyzed = 1")
        elif analyzed_only is False:
            where.append("analyzed = 0")
        clean_limit = max(1, min(int(limit), 200))
        columns = _EXTERNAL_COLUMNS if include_pgn else tuple(
            column for column in _EXTERNAL_COLUMNS if column != "pgn"
        )
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(columns)} FROM external_games "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY COALESCE(played_at, '') DESC, rowid DESC LIMIT ?",
                [*params, clean_limit],
            ).fetchall()
        return [dict(row) for row in rows]

    def get_external_game(
        self, ext_row_id: str, *, client_id: str | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            if client_id is not None:
                row = self._conn.execute(
                    "SELECT * FROM external_games WHERE id = ? AND client_id = ?",
                    (str(ext_row_id), str(client_id)),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM external_games WHERE id = ?",
                    (str(ext_row_id),),
                ).fetchone()
        return dict(row) if row is not None else None

    def save_external_game_review(
        self,
        ext_row_id: str,
        *,
        client_id: str,
        metrics: Mapping[str, Any],
        archived_game_id: str | None = None,
    ) -> dict[str, Any] | None:
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                "UPDATE external_games SET "
                "analyzed = 1, "
                "player_accuracy = ?, "
                "opponent_accuracy = ?, "
                "player_acpl = ?, "
                "player_estimated_elo = ?, "
                "opening_accuracy = ?, "
                "middlegame_accuracy = ?, "
                "endgame_accuracy = ?, "
                "brilliant_count = ?, "
                "great_count = ?, "
                "best_count = ?, "
                "inaccuracy_count = ?, "
                "mistake_count = ?, "
                "miss_count = ?, "
                "blunder_count = ?, "
                "opening_eco = COALESCE(?, opening_eco), "
                "opening_name = COALESCE(?, opening_name), "
                "review_preset = ?, "
                "review_signature = ?, "
                "archived_game_id = COALESCE(?, archived_game_id), "
                "analyzed_at = ? "
                "WHERE id = ? AND client_id = ?",
                (
                    metrics.get("player_accuracy"),
                    metrics.get("opponent_accuracy"),
                    metrics.get("player_acpl"),
                    metrics.get("player_estimated_elo"),
                    metrics.get("opening_accuracy"),
                    metrics.get("middlegame_accuracy"),
                    metrics.get("endgame_accuracy"),
                    int(metrics.get("brilliant_count") or 0),
                    int(metrics.get("great_count") or 0),
                    int(metrics.get("best_count") or 0),
                    int(metrics.get("inaccuracy_count") or 0),
                    int(metrics.get("mistake_count") or 0),
                    int(metrics.get("miss_count") or 0),
                    int(metrics.get("blunder_count") or 0),
                    metrics.get("opening_eco"),
                    metrics.get("opening_name"),
                    metrics.get("review_preset"),
                    metrics.get("review_signature"),
                    archived_game_id,
                    now,
                    str(ext_row_id),
                    str(client_id),
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM external_games WHERE id = ? AND client_id = ?",
                (str(ext_row_id), str(client_id)),
            ).fetchone()
            self._conn.commit()
        return dict(row) if row is not None else None

    def update_external_game_archive_link(
        self, ext_row_id: str, *, client_id: str, archived_game_id: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE external_games SET archived_game_id = ? "
                "WHERE id = ? AND client_id = ?",
                (str(archived_game_id), str(ext_row_id), str(client_id)),
            )
            self._conn.commit()

    def sync_external_games_for_archive(
        self,
        *,
        client_id: str,
        archived_game_id: str,
        report: Mapping[str, Any],
    ) -> None:
        """Update matching external_games rows when a loaded game finishes Review."""
        from arychess.analysis.monitor import extract_review_metrics_for_player

        with self._lock:
            rows = self._conn.execute(
                "SELECT id, player_color FROM external_games "
                "WHERE client_id = ? AND archived_game_id = ?",
                (str(client_id), str(archived_game_id)),
            ).fetchall()
        for row in rows:
            metrics = extract_review_metrics_for_player(
                report, str(row["player_color"] or "white")
            )
            self.save_external_game_review(
                str(row["id"]),
                client_id=str(client_id),
                metrics=metrics,
                archived_game_id=archived_game_id,
            )

    def db_info(self) -> dict[str, Any]:
        path = str(self.path)
        size = 0
        if self.path != ":memory:":
            try:
                size = Path(self.path).stat().st_size
            except OSError:
                size = 0
        return {"path": path, "size_bytes": size}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
