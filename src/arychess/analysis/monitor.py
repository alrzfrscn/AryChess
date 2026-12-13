"""Player monitoring analytics derived from Chess.com / Lichess games and reviews."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from arychess.analysis.metrics import CLASSIFICATION_KEYS

__all__ = ["build_player_monitor", "extract_review_metrics_for_player"]


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if num == num else None


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _avg(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def extract_review_metrics_for_player(
    report: Mapping[str, Any],
    player_color: str,
) -> dict[str, Any]:
    """Extract the tracked player's side metrics from a full Game Review report."""

    side = "black" if str(player_color).lower() == "black" else "white"
    other = "white" if side == "black" else "black"
    summary = report.get("summary") or {}
    side_summary = summary.get(side) if isinstance(summary.get(side), Mapping) else {}
    other_summary = summary.get(other) if isinstance(summary.get(other), Mapping) else {}

    accuracy_map = summary.get("accuracy") or {}
    acpl_map = summary.get("acpl") or {}
    elo_map = summary.get("estimated_elo") or {}

    player_acc = _safe_float(side_summary.get("accuracy", accuracy_map.get(side)))
    opp_acc = _safe_float(other_summary.get("accuracy", accuracy_map.get(other)))
    player_acpl = _safe_float(side_summary.get("acpl", acpl_map.get(side)))

    elo_obj = side_summary.get("estimated_elo")
    if isinstance(elo_obj, Mapping):
        player_elo = _safe_int(elo_obj.get("elo"))
    else:
        player_elo = _safe_int(elo_map.get(side))

    phases = side_summary.get("phases") if isinstance(side_summary.get("phases"), Mapping) else {}
    opening_acc = _safe_float((phases.get("opening") or {}).get("accuracy"))
    middlegame_acc = _safe_float((phases.get("middlegame") or {}).get("accuracy"))
    endgame_acc = _safe_float((phases.get("endgame") or {}).get("accuracy"))

    counts = side_summary.get("counts") if isinstance(side_summary.get("counts"), Mapping) else {}
    opening = report.get("opening") if isinstance(report.get("opening"), Mapping) else {}

    return {
        "analyzed": 1,
        "player_accuracy": player_acc,
        "opponent_accuracy": opp_acc,
        "player_acpl": player_acpl,
        "player_estimated_elo": player_elo,
        "opening_accuracy": opening_acc,
        "middlegame_accuracy": middlegame_acc,
        "endgame_accuracy": endgame_acc,
        "brilliant_count": int(counts.get("brilliant") or 0),
        "great_count": int(counts.get("great") or 0),
        "best_count": int(counts.get("best") or 0),
        "inaccuracy_count": int(counts.get("inaccuracy") or 0),
        "mistake_count": int(counts.get("mistake") or 0),
        "miss_count": int(counts.get("miss") or 0),
        "blunder_count": int(counts.get("blunder") or 0),
        "opening_eco": opening.get("eco") or None,
        "opening_name": opening.get("full_name") or opening.get("name") or None,
        "review_preset": report.get("preset") or None,
        "review_signature": report.get("signature") or None,
    }


def _compute_streak(games_newest_first: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not games_newest_first:
        return None
    first = str(games_newest_first[0].get("player_result") or "")
    if first not in {"win", "loss", "draw"}:
        return None
    count = 0
    for game in games_newest_first:
        if str(game.get("player_result") or "") == first:
            count += 1
        else:
            break
    return {"type": first, "count": count}


def _classify_form(
    *,
    analyzed_chronological: Sequence[Mapping[str, Any]],
    avg_accuracy: float | None,
    accuracy_delta: float | None,
    blunders_per_game: float | None,
    win_rate: float | None,
    streak: Mapping[str, Any] | None,
) -> str:
    if len(analyzed_chronological) < 2 or avg_accuracy is None:
        return "pending"
    recent = analyzed_chronological[-5:]
    recent_accs = [
        _safe_float(g.get("player_accuracy"))
        for g in recent
        if _safe_float(g.get("player_accuracy")) is not None
    ]
    recent_avg = _avg([a for a in recent_accs if a is not None]) or avg_accuracy
    recent_blunders = sum(int(g.get("blunder_count") or 0) for g in recent) / max(
        1, len(recent)
    )
    if (
        streak
        and streak.get("type") == "loss"
        and int(streak.get("count") or 0) >= 3
        and recent_blunders >= 1.5
    ):
        return "tilt_risk"
    if (
        recent_avg >= 84.0
        and recent_blunders <= 0.8
        and (win_rate is None or win_rate >= 52.0)
    ):
        return "peak"
    if accuracy_delta is not None and accuracy_delta >= 2.5:
        return "improving"
    if (
        (accuracy_delta is not None and accuracy_delta <= -3.0)
        or (blunders_per_game is not None and blunders_per_game >= 2.0)
        or recent_avg < 68.0
    ):
        return "needs_focus"
    return "steady"


def _build_insights(
    *,
    analyzed_count: int,
    accuracy_delta: float | None,
    phases: Mapping[str, Mapping[str, Any]],
    by_color: Mapping[str, Mapping[str, Any]],
    blunders_per_game: float | None,
    top_openings: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if analyzed_count == 0:
        return [{"key": "analyze_prompt", "tone": "info", "params": {}}]

    insights: list[dict[str, Any]] = []

    if accuracy_delta is not None:
        if accuracy_delta >= 2.0:
            insights.append(
                {
                    "key": "accuracy_rising",
                    "tone": "positive",
                    "params": {"delta": abs(accuracy_delta)},
                }
            )
        elif accuracy_delta <= -2.0:
            insights.append(
                {
                    "key": "accuracy_dropping",
                    "tone": "warning",
                    "params": {"delta": abs(accuracy_delta)},
                }
            )

    phase_accs = [
        (phase, _safe_float(phases[phase].get("accuracy")))
        for phase in ("opening", "middlegame", "endgame")
        if _safe_float(phases[phase].get("accuracy")) is not None
    ]
    if len(phase_accs) >= 2:
        strongest, strong_acc = max(phase_accs, key=lambda item: item[1] or 0.0)
        weakest, weak_acc = min(phase_accs, key=lambda item: item[1] or 0.0)
        if strong_acc is not None and weak_acc is not None and (strong_acc - weak_acc) >= 5.0:
            insights.append(
                {
                    "key": "phase_gap",
                    "tone": "info",
                    "params": {
                        "strong": strongest,
                        "strong_acc": round(strong_acc, 1),
                        "weak": weakest,
                        "weak_acc": round(weak_acc, 1),
                    },
                }
            )

    w_acc = _safe_float(by_color["white"].get("avg_accuracy"))
    b_acc = _safe_float(by_color["black"].get("avg_accuracy"))
    if w_acc is not None and b_acc is not None and abs(w_acc - b_acc) >= 4.0:
        better = "white" if w_acc > b_acc else "black"
        weaker = "black" if better == "white" else "white"
        insights.append(
            {
                "key": "color_gap",
                "tone": "info",
                "params": {
                    "better": better,
                    "better_acc": round(max(w_acc, b_acc), 1),
                    "weaker": weaker,
                    "weaker_acc": round(min(w_acc, b_acc), 1),
                },
            }
        )

    if blunders_per_game is not None and analyzed_count >= 2:
        if blunders_per_game >= 1.5:
            insights.append(
                {
                    "key": "high_blunders",
                    "tone": "warning",
                    "params": {"rate": round(blunders_per_game, 1)},
                }
            )
        elif blunders_per_game <= 0.5:
            insights.append(
                {
                    "key": "low_blunders",
                    "tone": "positive",
                    "params": {"rate": round(blunders_per_game, 1)},
                }
            )

    best_opening = next(
        (
            op
            for op in top_openings
            if int(op.get("games") or 0) >= 2 and op.get("win_rate") is not None
        ),
        None,
    )
    if best_opening:
        insights.append(
            {
                "key": "top_opening",
                "tone": "info",
                "params": {
                    "opening": best_opening["name"],
                    "eco": best_opening.get("eco") or "",
                    "win_rate": best_opening["win_rate"],
                    "games": best_opening["games"],
                },
            }
        )

    return insights[:4]


def build_player_monitor(
    player: Mapping[str, Any],
    games_newest_first: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compute a player's status, trends, phase splits, and opening report."""

    ratings_raw = player.get("ratings")
    if ratings_raw is None and isinstance(player.get("ratings_json"), str):
        try:
            ratings_raw = json.loads(player["ratings_json"])
        except ValueError:
            ratings_raw = {}
    ratings = dict(ratings_raw) if isinstance(ratings_raw, Mapping) else {}

    total_games = len(games_newest_first)
    wins = sum(1 for g in games_newest_first if g.get("player_result") == "win")
    draws = sum(1 for g in games_newest_first if g.get("player_result") == "draw")
    losses = sum(1 for g in games_newest_first if g.get("player_result") == "loss")
    decided = wins + draws + losses
    win_rate = round((wins / decided) * 100.0, 1) if decided > 0 else None

    analyzed_desc = [g for g in games_newest_first if g.get("analyzed")]
    analyzed_chronological = list(reversed(analyzed_desc))
    analyzed_count = len(analyzed_chronological)

    accuracies = [
        val
        for g in analyzed_chronological
        if (val := _safe_float(g.get("player_accuracy"))) is not None
    ]
    acpls = [
        val
        for g in analyzed_chronological
        if (val := _safe_float(g.get("player_acpl"))) is not None
    ]
    elos = [
        val
        for g in analyzed_chronological
        if (val := _safe_int(g.get("player_estimated_elo"))) is not None
    ]

    avg_accuracy = _avg(accuracies)
    avg_acpl = _avg(acpls)
    avg_elo = round(sum(elos) / len(elos)) if elos else None
    peak_elo = max(elos) if elos else None

    recent_accuracy = _avg(accuracies[-5:]) if accuracies else None
    accuracy_delta: float | None = None
    if len(accuracies) >= 4:
        split = max(2, len(accuracies) // 2)
        earlier_avg = _avg(accuracies[:-split] or accuracies[:split])
        later_avg = _avg(accuracies[-split:])
        if earlier_avg is not None and later_avg is not None:
            accuracy_delta = round(later_avg - earlier_avg, 1)

    by_color: dict[str, dict[str, Any]] = {}
    for color in ("white", "black"):
        subset = [g for g in games_newest_first if g.get("player_color") == color]
        c_accs = [
            val
            for g in subset
            if g.get("analyzed")
            and (val := _safe_float(g.get("player_accuracy"))) is not None
        ]
        by_color[color] = {
            "games": len(subset),
            "wins": sum(1 for g in subset if g.get("player_result") == "win"),
            "draws": sum(1 for g in subset if g.get("player_result") == "draw"),
            "losses": sum(1 for g in subset if g.get("player_result") == "loss"),
            "avg_accuracy": _avg(c_accs),
        }

    phases: dict[str, dict[str, Any]] = {}
    for phase in ("opening", "middlegame", "endgame"):
        col = f"{phase}_accuracy"
        p_vals = [
            val
            for g in analyzed_chronological
            if (val := _safe_float(g.get(col))) is not None
        ]
        phases[phase] = {
            "accuracy": _avg(p_vals),
            "games": len(p_vals),
        }

    phase_pairs = [
        (phase, phases[phase]["accuracy"])
        for phase in ("opening", "middlegame", "endgame")
        if phases[phase]["accuracy"] is not None
    ]
    strongest_phase = (
        max(phase_pairs, key=lambda item: item[1])[0] if phase_pairs else None
    )
    weakest_phase = (
        min(phase_pairs, key=lambda item: item[1])[0] if phase_pairs else None
    )

    counts = {
        key: 0
        for key in (
            "brilliant",
            "great",
            "best",
            "inaccuracy",
            "mistake",
            "miss",
            "blunder",
        )
        if key in CLASSIFICATION_KEYS
    }
    for game in analyzed_chronological:
        for key in counts:
            counts[key] += int(game.get(f"{key}_count") or 0)

    blunders_per_game = (
        round(counts["blunder"] / analyzed_count, 2) if analyzed_count else None
    )
    mistakes_per_game = (
        round(counts["mistake"] / analyzed_count, 2) if analyzed_count else None
    )

    trend: list[dict[str, Any]] = []
    for game in analyzed_chronological:
        player_color = game.get("player_color") or "white"
        opponent = (
            game.get("black_name")
            if player_color == "white"
            else game.get("white_name")
        )
        trend.append(
            {
                "id": game.get("id"),
                "external_id": game.get("external_id"),
                "played_at": game.get("played_at"),
                "opponent": opponent or "Opponent",
                "player_color": player_color,
                "player_result": game.get("player_result"),
                "time_class": game.get("time_class"),
                "accuracy": _safe_float(game.get("player_accuracy")),
                "acpl": _safe_float(game.get("player_acpl")),
                "estimated_elo": _safe_int(game.get("player_estimated_elo")),
                "blunders": int(game.get("blunder_count") or 0),
                "mistakes": int(game.get("mistake_count") or 0),
            }
        )

    opening_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for game in games_newest_first:
        name = str(game.get("opening_name") or "").strip()
        eco = str(game.get("opening_eco") or "").strip()
        if not name and not eco:
            continue
        short_name = name.split(":", 1)[0].strip() if name else eco
        key = (eco, short_name)
        bucket = opening_buckets.setdefault(
            key,
            {
                "eco": eco or None,
                "name": short_name,
                "games": 0,
                "wins": 0,
                "draws": 0,
                "losses": 0,
                "_accs": [],
            },
        )
        bucket["games"] += 1
        res = game.get("player_result")
        if res == "win":
            bucket["wins"] += 1
        elif res == "draw":
            bucket["draws"] += 1
        elif res == "loss":
            bucket["losses"] += 1
        if game.get("analyzed"):
            acc = _safe_float(game.get("player_accuracy"))
            if acc is not None:
                bucket["_accs"].append(acc)

    top_openings: list[dict[str, Any]] = []
    for bucket in sorted(
        opening_buckets.values(),
        key=lambda item: (item["games"], item["wins"]),
        reverse=True,
    )[:6]:
        decided_op = bucket["wins"] + bucket["draws"] + bucket["losses"]
        top_openings.append(
            {
                "eco": bucket["eco"],
                "name": bucket["name"],
                "games": bucket["games"],
                "wins": bucket["wins"],
                "draws": bucket["draws"],
                "losses": bucket["losses"],
                "win_rate": round((bucket["wins"] / decided_op) * 100.0, 1)
                if decided_op > 0
                else None,
                "avg_accuracy": _avg(bucket["_accs"]),
            }
        )

    time_classes: dict[str, dict[str, Any]] = {}
    for game in games_newest_first:
        tc = str(game.get("time_class") or "other")
        tc_bucket = time_classes.setdefault(
            tc,
            {"games": 0, "wins": 0, "draws": 0, "losses": 0, "_accs": []},
        )
        tc_bucket["games"] += 1
        res = game.get("player_result")
        if res == "win":
            tc_bucket["wins"] += 1
        elif res == "draw":
            tc_bucket["draws"] += 1
        elif res == "loss":
            tc_bucket["losses"] += 1
        if game.get("analyzed"):
            acc = _safe_float(game.get("player_accuracy"))
            if acc is not None:
                tc_bucket["_accs"].append(acc)

    tc_summary = {
        tc: {
            "games": b["games"],
            "wins": b["wins"],
            "draws": b["draws"],
            "losses": b["losses"],
            "avg_accuracy": _avg(b["_accs"]),
            "rating": ratings.get(tc),
        }
        for tc, b in time_classes.items()
    }

    streak = _compute_streak(games_newest_first)
    form_status = _classify_form(
        analyzed_chronological=analyzed_chronological,
        avg_accuracy=avg_accuracy,
        accuracy_delta=accuracy_delta,
        blunders_per_game=blunders_per_game,
        win_rate=win_rate,
        streak=streak,
    )
    insights = _build_insights(
        analyzed_count=analyzed_count,
        accuracy_delta=accuracy_delta,
        phases=phases,
        by_color=by_color,
        blunders_per_game=blunders_per_game,
        top_openings=top_openings,
    )

    return {
        "player": {
            "player_key": player.get("player_key"),
            "platform": player.get("platform"),
            "username": player.get("username"),
            "display_name": player.get("display_name") or player.get("username"),
            "title": player.get("title"),
            "profile_url": player.get("profile_url"),
            "ratings": ratings,
            "last_synced_at": player.get("last_synced_at"),
        },
        "summary": {
            "total_games": total_games,
            "analyzed_games": analyzed_count,
            "unanalyzed_games": max(0, total_games - analyzed_count),
            "wins": wins,
            "draws": draws,
            "losses": losses,
            "win_rate": win_rate,
            "avg_accuracy": avg_accuracy,
            "recent_accuracy": recent_accuracy,
            "accuracy_delta": accuracy_delta,
            "avg_acpl": avg_acpl,
            "avg_estimated_elo": avg_elo,
            "peak_estimated_elo": peak_elo,
            "blunders_per_game": blunders_per_game,
            "mistakes_per_game": mistakes_per_game,
        },
        "form": {
            "status": form_status,
            "streak": streak,
            "strongest_phase": strongest_phase,
            "weakest_phase": weakest_phase,
            "insights": insights,
        },
        "by_color": by_color,
        "by_time_class": tc_summary,
        "phases": phases,
        "classifications": counts,
        "top_openings": top_openings,
        "trend": trend,
    }
