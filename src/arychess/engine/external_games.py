"""Fetch and normalize player profiles and games from Chess.com and Lichess."""

from __future__ import annotations

import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import chess.pgn

from arychess.analysis.openings import get_default_book
from arychess.engine.errors import AryChessError, InvalidInputError
from arychess.engine.pgn_io import MAX_PGN_BYTES, MAX_PGN_PLIES

__all__ = [
    "ExternalFetchError",
    "ExternalRateLimitError",
    "PlayerNotFoundError",
    "VALID_PLATFORMS",
    "VALID_TIME_CLASSES",
    "fetch_external_player",
    "normalize_platform",
    "parse_username_input",
]

VALID_PLATFORMS: frozenset[str] = frozenset({"chesscom", "lichess"})
VALID_TIME_CLASSES: frozenset[str] = frozenset(
    {"bullet", "blitz", "rapid", "classical", "daily"}
)
_ALLOWED_HOSTS: frozenset[str] = frozenset({"api.chess.com", "lichess.org"})
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CHESSCOM_URL_RE = re.compile(
    r"^https?://(?:www\.)?chess\.com/(?:member|players)/([A-Za-z0-9_-]{1,64})(?:[/?#].*)?$",
    re.IGNORECASE,
)
_LICHESS_URL_RE = re.compile(
    r"^https?://(?:www\.)?lichess\.org/@/([A-Za-z0-9_-]{1,64})(?:[/?#].*)?$",
    re.IGNORECASE,
)
_MAX_HTTP_BYTES = 10 * 1024 * 1024
_HTTP_TIMEOUT_SECONDS = 15.0
_MAX_ARCHIVES_SCAN = 12
_FETCH_DEADLINE_SECONDS = 20.0
_USER_AGENT = "AryChess/1.0 (+https://arychess.ir)"

HttpGetter = Callable[[str, dict[str, str]], tuple[int, str]]


class PlayerNotFoundError(AryChessError):
    code = "player_not_found"


class ExternalRateLimitError(AryChessError):
    code = "external_rate_limited"


class ExternalFetchError(AryChessError):
    code = "external_fetch_failed"


def normalize_platform(raw: Any) -> str:
    if not isinstance(raw, str):
        raise InvalidInputError("Choose Chess.com or Lichess.")
    cleaned = raw.strip().lower()
    if cleaned in {"chesscom", "chess.com", "chess_com"}:
        return "chesscom"
    if cleaned in {"lichess", "lichess.org"}:
        return "lichess"
    raise InvalidInputError(
        "Platform must be chesscom or lichess.",
        details={"platform": raw, "valid": sorted(VALID_PLATFORMS)},
    )


def parse_username_input(platform: str, raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidInputError("Enter a Chess.com or Lichess username.")
    text = raw.strip()
    if platform == "chesscom":
        match = _CHESSCOM_URL_RE.match(text)
        if match:
            text = match.group(1)
    elif platform == "lichess":
        match = _LICHESS_URL_RE.match(text)
        if match:
            text = match.group(1)
    text = text.lstrip("@").strip()
    if not _USERNAME_RE.fullmatch(text):
        raise InvalidInputError(
            "Username must be 1-64 letters, numbers, hyphens or underscores.",
            details={"username": raw},
        )
    return text


def _normalize_time_class(raw: Any) -> str | None:
    if raw is None or raw == "" or raw == "all":
        return None
    if not isinstance(raw, str):
        raise InvalidInputError("Time class filter must be text.")
    cleaned = raw.strip().lower()
    if cleaned == "all":
        return None
    if cleaned not in VALID_TIME_CLASSES:
        raise InvalidInputError(
            "Unsupported time control category.",
            details={"time_class": raw, "valid": sorted(VALID_TIME_CLASSES)},
        )
    return cleaned


def _coerce_limit(raw: Any, default: int = 20) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise InvalidInputError("Game limit must be a whole number from 1 to 50.")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidInputError("Game limit must be a whole number from 1 to 50.") from exc
    if value < 1 or value > 50:
        raise InvalidInputError(
            "Game limit must be between 1 and 50.", details={"limit": value}
        )
    return value


def _coerce_offset(raw: Any) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool):
        raise InvalidInputError("Game offset must be a whole number from 0 to 500.")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidInputError("Game offset must be a whole number from 0 to 500.") from exc
    if value < 0 or value > 500:
        raise InvalidInputError(
            "Game offset must be between 0 and 500.", details={"offset": value}
        )
    return value


def _default_http_get(url: str, headers: dict[str, str]) -> tuple[int, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise ExternalFetchError("Blocked request to untrusted external host.")
    req_headers = {"User-Agent": _USER_AGENT, **headers}
    request = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            raw = resp.read(_MAX_HTTP_BYTES + 1)
            if len(raw) > _MAX_HTTP_BYTES:
                raise ExternalFetchError("External response exceeded size limit.")
            return status, raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(4096).decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return int(exc.code), body
    except urllib.error.URLError as exc:
        raise ExternalFetchError(
            "Could not reach the external chess server.",
            details={"reason": str(exc.reason)},
        ) from exc
    except OSError as exc:
        raise ExternalFetchError(
            "Network error while fetching external games.",
            details={"reason": str(exc)},
        ) from exc


def _get_json(url: str, http_get: HttpGetter, headers: dict[str, str] | None = None) -> Any:
    status, text = http_get(url, {"Accept": "application/json", **(headers or {})})
    if status == 404:
        raise PlayerNotFoundError("Player account was not found.")
    if status == 429:
        raise ExternalRateLimitError(
            "Rate limited by external API. Please wait a moment and try again."
        )
    if status >= 400:
        raise ExternalFetchError(
            f"External API returned HTTP {status}.",
            details={"status": status},
        )
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ExternalFetchError("External API returned invalid JSON.") from exc


def _iso_from_epoch(seconds: float | int | None) -> str | None:
    if seconds is None:
        return None
    try:
        dt = datetime.fromtimestamp(float(seconds), tz=timezone.utc)
        return dt.isoformat(timespec="seconds").replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return None


def _format_time_control(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if "/" in text:
        return text
    if "+" in text:
        base, inc = text.split("+", 1)
        if base.isdigit() and inc.isdigit():
            return f"{max(1, int(base) // 60) if int(base) >= 60 else base}+{inc}" if int(base) >= 60 and int(base) % 60 == 0 else f"{base}s+{inc}"
        return text
    if text.isdigit():
        sec = int(text)
        if sec >= 60 and sec % 60 == 0:
            return f"{sec // 60}+0"
        return f"{sec}s"
    return text


def _usable_external_pgn(pgn_text: str) -> str | None:
    """Return a PGN that fits ``MAX_PGN_BYTES``, stripping comments if needed.

    Stored external games must stay parseable by the strict importer, so a
    bulky commented PGN is stored comment-free instead of being dropped.
    Returns ``None`` when even the stripped text is too large.
    """

    raw = (pgn_text or "").strip()
    if not raw:
        return None
    if len(raw.encode("utf-8", errors="ignore")) <= MAX_PGN_BYTES:
        return raw
    stripped = re.sub(r"\{[^}]*\}", "", raw)
    stripped = re.sub(r"[ \t]+", " ", stripped)
    stripped = re.sub(r"\n{3,}", "\n\n", stripped).strip()
    if len(stripped.encode("utf-8", errors="ignore")) <= MAX_PGN_BYTES:
        return stripped
    return None


def _pgn_stats_and_opening(pgn_text: str) -> tuple[int, str | None, str | None, dict[str, str]]:
    if not pgn_text or len(pgn_text.encode("utf-8", errors="ignore")) > MAX_PGN_BYTES:
        return 0, None, None, {}
    try:
        game = chess.pgn.read_game(io.StringIO(pgn_text))
    except Exception:
        return 0, None, None, {}
    if game is None:
        return 0, None, None, {}
    headers = dict(game.headers)
    ucis: list[str] = []
    node = game
    while node.variations:
        node = node.variations[0]
        ucis.append(node.move.uci())
        if len(ucis) > MAX_PGN_PLIES:
            return 0, None, None, headers
    eco = (headers.get("ECO") or "").strip() or None
    opening_name = (headers.get("Opening") or "").strip() or None
    if not opening_name:
        eco_url = (headers.get("ECOUrl") or "").strip()
        if "/openings/" in eco_url:
            slug = eco_url.split("/openings/", 1)[1].split("?", 1)[0]
            opening_name = slug.replace("-", " ").strip() or None
    if (not eco or not opening_name) and ucis and not headers.get("FEN"):
        try:
            detected = get_default_book().detect(ucis)
            if detected.found:
                eco = eco or detected.eco
                opening_name = opening_name or detected.full_name
        except Exception:
            pass
    return len(ucis), eco, opening_name, headers


def _chesscom_result_to_pgn(white_res: str, black_res: str, pgn_result: str) -> str:
    if pgn_result in {"1-0", "0-1", "1/2-1/2"}:
        return pgn_result
    if white_res == "win":
        return "1-0"
    if black_res == "win":
        return "0-1"
    draw_codes = {
        "agreed",
        "repetition",
        "stalemate",
        "insufficient",
        "50move",
        "timevsinsufficient",
    }
    if white_res in draw_codes or black_res in draw_codes:
        return "1/2-1/2"
    return "*"


def _player_outcome(result: str, player_color: str) -> str:
    if result == "1-0":
        return "win" if player_color == "white" else "loss"
    if result == "0-1":
        return "win" if player_color == "black" else "loss"
    if result == "1/2-1/2":
        return "draw"
    return "unknown"


def _chesscom_game_id(item: dict[str, Any], index: int) -> str:
    url = str(item.get("url") or "").strip()
    if url:
        tail = url.rstrip("/").rsplit("/", 1)[-1]
        if tail:
            return tail
    uuid_val = str(item.get("uuid") or "").strip()
    if uuid_val:
        return uuid_val
    return f"cc-{item.get('end_time') or index}-{index}"


def _fetch_chesscom(
    username: str,
    *,
    limit: int,
    time_class: str | None,
    http_get: HttpGetter,
    offset: int = 0,
) -> dict[str, Any]:
    slug = username.lower()
    encoded = urllib.parse.quote(slug, safe="")
    profile_raw = _get_json(f"https://api.chess.com/pub/player/{encoded}", http_get)
    if not isinstance(profile_raw, dict):
        raise ExternalFetchError("Unexpected Chess.com profile payload.")

    ratings: dict[str, int] = {}
    try:
        stats_raw = _get_json(
            f"https://api.chess.com/pub/player/{encoded}/stats", http_get
        )
    except AryChessError:
        stats_raw = {}
    if isinstance(stats_raw, dict):
        for api_key, label in (
            ("chess_bullet", "bullet"),
            ("chess_blitz", "blitz"),
            ("chess_rapid", "rapid"),
            ("chess_daily", "daily"),
        ):
            rating = ((stats_raw.get(api_key) or {}).get("last") or {}).get("rating")
            if isinstance(rating, (int, float)):
                ratings[label] = int(rating)

    archives_raw = _get_json(
        f"https://api.chess.com/pub/player/{encoded}/games/archives", http_get
    )
    archive_urls = [
        str(u)
        for u in (archives_raw.get("archives") if isinstance(archives_raw, dict) else [])
        if isinstance(u, str)
        and urllib.parse.urlparse(u).scheme == "https"
        and urllib.parse.urlparse(u).hostname == "api.chess.com"
    ]

    games: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    skipped = 0
    skipped_count = 0
    partial = False
    started_at = time.monotonic()
    archives_scanned = 0
    # Fetch monthly archives from newest to oldest until limit is met.
    # First fetches only scan the newest 6 months; an offset (Fetch more)
    # may have to walk further back to find older games, but never without
    # bound: at most _MAX_ARCHIVES_SCAN archives and one overall deadline.
    candidates = list(reversed(archive_urls if offset else archive_urls[-6:]))
    for position, archive_url in enumerate(candidates):
        if len(games) >= limit:
            break
        if archives_scanned >= _MAX_ARCHIVES_SCAN or (
            time.monotonic() - started_at > _FETCH_DEADLINE_SECONDS
        ):
            partial = len(games) < limit and position < len(candidates)
            break
        archives_scanned += 1
        month_raw = _get_json(archive_url, http_get)
        items = month_raw.get("games") if isinstance(month_raw, dict) else []
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(reversed(items)):
            if len(games) >= limit:
                break
            if not isinstance(item, dict):
                continue
            if item.get("rules") and item.get("rules") != "chess":
                continue
            pgn = str(item.get("pgn") or "").strip()
            if not pgn:
                continue
            item_tc = str(item.get("time_class") or "").lower() or None
            if time_class and item_tc != time_class:
                continue
            usable_pgn = _usable_external_pgn(pgn)
            if usable_pgn is None:
                skipped_count += 1
                continue
            pgn = usable_pgn

            white = item.get("white") if isinstance(item.get("white"), dict) else {}
            black = item.get("black") if isinstance(item.get("black"), dict) else {}
            white_name = str(white.get("username") or "White")
            black_name = str(black.get("username") or "Black")
            player_color = (
                "white"
                if white_name.lower() == slug
                else ("black" if black_name.lower() == slug else "white")
            )

            plies, eco, opening_name, headers = _pgn_stats_and_opening(pgn)
            if plies <= 0:
                skipped_count += 1
                continue

            pgn_result = str(headers.get("Result") or "*")
            result = _chesscom_result_to_pgn(
                str(white.get("result") or ""),
                str(black.get("result") or ""),
                pgn_result,
            )
            ext_id = _chesscom_game_id(item, idx)
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)
            if skipped < offset:
                skipped += 1
                continue

            loser_res = (
                str(black.get("result") or "")
                if result == "1-0"
                else (
                    str(white.get("result") or "")
                    if result == "0-1"
                    else str(white.get("result") or black.get("result") or "")
                )
            )
            games.append(
                {
                    "external_id": ext_id,
                    "platform": "chesscom",
                    "username": str(profile_raw.get("username") or username),
                    "url": str(item.get("url") or ""),
                    "played_at": _iso_from_epoch(item.get("end_time")),
                    "time_class": item_tc,
                    "time_control": _format_time_control(item.get("time_control")),
                    "rated": bool(item.get("rated", True)),
                    "white_name": white_name,
                    "black_name": black_name,
                    "white_rating": int(white["rating"])
                    if isinstance(white.get("rating"), (int, float))
                    else None,
                    "black_rating": int(black["rating"])
                    if isinstance(black.get("rating"), (int, float))
                    else None,
                    "player_color": player_color,
                    "player_result": _player_outcome(result, player_color),
                    "result": result,
                    "termination": loser_res or None,
                    "opening_eco": eco,
                    "opening_name": opening_name,
                    "total_plies": plies,
                    "pgn": pgn,
                }
            )

    canonical_user = str(profile_raw.get("username") or username)
    profile = {
        "platform": "chesscom",
        "username": canonical_user,
        "display_name": str(profile_raw.get("name") or canonical_user),
        "title": profile_raw.get("title") or None,
        "profile_url": str(
            profile_raw.get("url") or f"https://www.chess.com/member/{canonical_user}"
        ),
        "ratings": ratings,
    }
    return {
        "profile": profile,
        "games": games,
        "partial": partial,
        "skipped_count": skipped_count,
    }


def _lichess_result(item: dict[str, Any]) -> str:
    winner = item.get("winner")
    if winner == "white":
        return "1-0"
    if winner == "black":
        return "0-1"
    status = str(item.get("status") or "").lower()
    if status in {"draw", "stalemate", "insufficient", "outoftime", "repetition"}:
        return "1/2-1/2"
    return "*"


def _lichess_time_control(item: dict[str, Any]) -> str | None:
    clock = item.get("clock")
    if isinstance(clock, dict):
        initial = clock.get("initial")
        inc = clock.get("increment")
        if isinstance(initial, (int, float)) and isinstance(inc, (int, float)):
            sec = int(initial)
            inc_i = int(inc)
            if sec >= 60 and sec % 60 == 0:
                return f"{sec // 60}+{inc_i}"
            return f"{sec}s+{inc_i}"
    days = item.get("daysPerTurn")
    if isinstance(days, (int, float)):
        return f"1/{int(days)}d"
    return None


def _fetch_lichess(
    username: str,
    *,
    limit: int,
    time_class: str | None,
    http_get: HttpGetter,
    offset: int = 0,
) -> dict[str, Any]:
    encoded = urllib.parse.quote(username, safe="")
    profile_raw = _get_json(f"https://lichess.org/api/user/{encoded}", http_get)
    if not isinstance(profile_raw, dict):
        raise ExternalFetchError("Unexpected Lichess profile payload.")

    ratings: dict[str, int] = {}
    perfs = profile_raw.get("perfs")
    if isinstance(perfs, dict):
        for perf_key in ("bullet", "blitz", "rapid", "classical", "correspondence"):
            perf = perfs.get(perf_key)
            if isinstance(perf, dict) and isinstance(perf.get("rating"), (int, float)):
                label = "daily" if perf_key == "correspondence" else perf_key
                ratings[label] = int(perf["rating"])

    params: dict[str, str] = {
        "max": str(limit + offset),
        "pgnInJson": "true",
        "opening": "true",
        "clocks": "false",
        "evals": "false",
    }
    if time_class:
        perf_map = {"daily": "correspondence"}
        params["perfType"] = perf_map.get(time_class, time_class)
    else:
        params["perfType"] = "ultraBullet,bullet,blitz,rapid,classical,correspondence"

    query = urllib.parse.urlencode(params)
    url = f"https://lichess.org/api/games/user/{encoded}?{query}"
    status, ndjson_text = http_get(url, {"Accept": "application/x-ndjson"})
    if status == 404:
        raise PlayerNotFoundError("Player account was not found on Lichess.")
    if status == 429:
        raise ExternalRateLimitError(
            "Rate limited by Lichess API. Please wait a moment and try again."
        )
    if status >= 400:
        raise ExternalFetchError(
            f"Lichess API returned HTTP {status}.", details={"status": status}
        )

    canonical_user = str(profile_raw.get("username") or username)
    slug = canonical_user.lower()
    games: list[dict[str, Any]] = []
    skipped_count = 0
    for line in ndjson_text.splitlines():
        if len(games) >= limit + offset:
            break
        cleaned = line.strip()
        if not cleaned:
            continue
        try:
            item = json.loads(cleaned)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if item.get("variant") and item.get("variant") != "standard":
            continue
        pgn = str(item.get("pgn") or "").strip()
        if not pgn:
            continue
        usable_pgn = _usable_external_pgn(pgn)
        if usable_pgn is None:
            skipped_count += 1
            continue
        pgn = usable_pgn

        players = item.get("players") if isinstance(item.get("players"), dict) else {}
        w_info = players.get("white") if isinstance(players.get("white"), dict) else {}
        b_info = players.get("black") if isinstance(players.get("black"), dict) else {}
        w_user = w_info.get("user") if isinstance(w_info.get("user"), dict) else {}
        b_user = b_info.get("user") if isinstance(b_info.get("user"), dict) else {}
        white_name = str(w_user.get("name") or w_user.get("id") or "White")
        black_name = str(b_user.get("name") or b_user.get("id") or "Black")
        player_color = (
            "white"
            if white_name.lower() == slug
            else ("black" if black_name.lower() == slug else "white")
        )

        plies, pgn_eco, pgn_opening, headers = _pgn_stats_and_opening(pgn)
        if plies <= 0:
            skipped_count += 1
            continue

        opening_obj = item.get("opening") if isinstance(item.get("opening"), dict) else {}
        eco = str(opening_obj.get("eco") or pgn_eco or "").strip() or None
        opening_name = str(opening_obj.get("name") or pgn_opening or "").strip() or None

        result = _lichess_result(item)
        if result == "*" and headers.get("Result") in {"1-0", "0-1", "1/2-1/2"}:
            result = headers["Result"]

        speed = str(item.get("speed") or "").lower() or None
        if speed == "correspondence":
            speed = "daily"
        elif speed == "ultrabullet":
            speed = "bullet"

        ext_id = str(item.get("id") or "").strip()
        if not ext_id:
            continue
        ts_ms = item.get("lastMoveAt") or item.get("createdAt")
        played_at = _iso_from_epoch(ts_ms / 1000.0) if isinstance(ts_ms, (int, float)) else None

        games.append(
            {
                "external_id": ext_id,
                "platform": "lichess",
                "username": canonical_user,
                "url": f"https://lichess.org/{ext_id}",
                "played_at": played_at,
                "time_class": speed,
                "time_control": _lichess_time_control(item),
                "rated": bool(item.get("rated", True)),
                "white_name": white_name,
                "black_name": black_name,
                "white_rating": int(w_info["rating"])
                if isinstance(w_info.get("rating"), (int, float))
                else None,
                "black_rating": int(b_info["rating"])
                if isinstance(b_info.get("rating"), (int, float))
                else None,
                "player_color": player_color,
                "player_result": _player_outcome(result, player_color),
                "result": result,
                "termination": str(item.get("status") or "") or None,
                "opening_eco": eco,
                "opening_name": opening_name,
                "total_plies": plies,
                "pgn": pgn,
            }
        )

    games = games[offset : offset + limit]
    profile = {
        "platform": "lichess",
        "username": canonical_user,
        "display_name": canonical_user,
        "title": profile_raw.get("title") or None,
        "profile_url": str(
            profile_raw.get("url") or f"https://lichess.org/@/{canonical_user}"
        ),
        "ratings": ratings,
    }
    return {
        "profile": profile,
        "games": games,
        "partial": False,
        "skipped_count": skipped_count,
    }


def fetch_external_player(
    platform: str,
    username: str,
    *,
    limit: int = 20,
    time_class: str | None = None,
    http_get: HttpGetter | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Fetch a player's profile and standard games from Chess.com or Lichess.

    ``offset`` skips that many newest matching games (Fetch more = next slice).
    """

    clean_platform = normalize_platform(platform)
    clean_username = parse_username_input(clean_platform, username)
    clean_limit = _coerce_limit(limit, default=20)
    clean_tc = _normalize_time_class(time_class)
    clean_offset = _coerce_offset(offset)
    getter = http_get or _default_http_get

    if clean_platform == "chesscom":
        return _fetch_chesscom(
            clean_username,
            limit=clean_limit,
            time_class=clean_tc,
            http_get=getter,
            offset=clean_offset,
        )
    return _fetch_lichess(
        clean_username,
        limit=clean_limit,
        time_class=clean_tc,
        http_get=getter,
        offset=clean_offset,
    )
