/** Shared UI state and small pure helpers. */

import { Chess } from "../vendor/chess.js/chess.js";
import { t, translateColor, translateTerminationReason } from "./i18n.js";

export const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

export const app = {
  game: null,
  apiInfo: null,
  samples: [],
  orientation: "white",
  evalVisible: true,
  arrowsEnabled: false,
  evaluation: null,
  engine: null,
  activeTab: "moves",
  preview: null,
  bridgeMode: null,
  busy: false,
  navigating: false,
  pendingPromotion: null,
  lastMoveWasBranch: false,
  pollBusy: false,
  pollTimer: null,
  eventStreamOff: null,
  roomSocketOff: null,
  roomSocketId: "",
  roomRefreshBusy: false,
  stateFingerprint: "",
  newMode: "pass_play",
  newColor: "white",
  newElo: 1400,
  newTimeControl: "unlimited",
  newPace: "blitz",
  clockAnchor: null,
  clockTimer: null,
  clockZeroKey: "",
  engineMode: "client_wasm",
  clientEvalKey: "",
  clientBotKey: "",
  clientBotBusy: false,
  clientBotRetries: 0,
  clockZeroCheckedAt: 0,
};

export function setGame(game) {
  app.game = game;
}

export function player(game, color) {
  const fallback = color === "white" ? t("player.white_default") : t("player.black_default");
  if (!game || !game.players) return { color, name: fallback };
  return game.players[color] || { color, name: fallback };
}

export function sideToMove(game) {
  if (!game) return "white";
  return game.turn === "black" ? "black" : "white";
}

export function titleCase(value) {
  if (!value) return "";
  return value.charAt(0).toUpperCase() + value.slice(1);
}

export function initials(name, color) {
  const text = String(name || "").trim();
  if (!text) return color === "black" ? "B" : "W";
  const words = text.split(/\s+/).filter(Boolean);
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return (words[0][0] + words[words.length - 1][0]).toUpperCase();
}

export function playerAvatarText(name, color, isEngine = false) {
  const text = String(name || "").trim();
  if (isEngine || /^stockfish\b/i.test(text)) return "SF";
  return initials(text, color);
}

/** A Map of legal destinations, ready for Chessground. */
export function legalDests(fen) {
  const dests = new Map();
  try {
    const chess = new Chess(fen);
    for (const move of chess.moves({ verbose: true })) {
      const list = dests.get(move.from);
      if (list) {
        if (!list.includes(move.to)) list.push(move.to);
      } else {
        dests.set(move.from, [move.to]);
      }
    }
  } catch (error) {
    console.error("Could not read legal moves for", fen, error);
  }
  return dests;
}

/** True when a move from→to would need a promotion piece. */
export function isPromotion(fen, from, to) {
  try {
    const chess = new Chess(fen);
    const piece = chess.get(from);
    if (!piece || piece.type !== "p") return false;
    if (to[1] !== "8" && to[1] !== "1") return false;
    return chess.moves({ verbose: true }).some((move) => move.from === from && move.to === to);
  } catch {
    return false;
  }
}

export function modeTitle(game) {
  if (!game) return t("mode.pass_play");
  if (game.mode === "stockfish") return t("mode.stockfish");
  if (game.mode === "online") return t("mode.online");
  if (game.mode === "import") {
    if (game.source === "fen") return t("mode.position_study");
    return t("mode.imported_study");
  }
  return t("mode.pass_play");
}

/** In an engine game the human may only move on their own turn. */
export function canHumanMove(game) {
  if (!game || !game.status) return false;
  const room = game.room;
  if (room) {
    if (game.status.state !== "in_progress") return false;
    if (room.status !== "active" || !room.seat) return false;
    return game.turn === room.seat;
  }
  const branchable = Boolean(game.branch_available && game.status.state !== "timeout");
  if (game.status.state !== "in_progress" && !branchable) return false;
  if (game.mode !== "stockfish") return true;
  const bot = game.engine && game.engine.bot_color;
  return !bot || game.turn !== bot;
}

export function sourceLabel(game) {
  if (!game) return t("source.local");
  if (game.source === "pgn") return t("source.pgn");
  if (game.source === "fen") return t("source.fen");
  return t("source.local");
}

export function resultLabel(game) {
  if (!game) return t("status.live");
  const result =
    game.status && game.status.state !== "in_progress"
      ? game.status.result
      : (game.headers && game.headers.Result) || "*";
  if (result === "1-0") return "1–0";
  if (result === "0-1") return "0–1";
  if (result === "1/2-1/2") return "½–½";
  return t("status.live");
}

export function resultTone(game) {
  if (!game) return "is-live";
  const result =
    game.status && game.status.state !== "in_progress"
      ? game.status.result
      : (game.headers && game.headers.Result) || "*";
  if (result === "1-0") return "is-white";
  if (result === "0-1") return "is-black";
  if (result === "1/2-1/2") return "is-draw";
  return "is-live";
}

export function positionTitle(game) {
  if (!game) return t("status.white_to_move");
  const status = game.status || {};
  if (status.state === "checkmate") {
    return t("status.checkmate", { winner: translateColor(status.winner) });
  }
  if (status.state === "timeout") {
    return t("status.timeout", { winner: translateColor(status.winner) });
  }
  if (status.state === "resigned") {
    return t("status.resigned", { winner: translateColor(status.winner) });
  }
  if (status.state === "draw") {
    return translateTerminationReason(status.reason);
  }
  const turn = translateColor(sideToMove(game));
  return status.check ? t("status.color_to_move_check", { color: turn }) : t("status.color_to_move", { color: turn });
}

export function turnDescription(game) {
  if (!game) return t("status.white_to_move");
  if (game.status.state === "checkmate") {
    return t("status.won_checkmate", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "timeout") {
    return t("status.won_time", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "resigned") {
    return t("status.won_resignation", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "draw") {
    return game.status.reason === "agreement" ? t("status.players_agreed_draw") : t("status.game_drawn");
  }
  if (game.engine && game.engine.thinking) return t("status.thinking");
  const turn = translateColor(game.turn);
  return game.status.check ? t("status.color_to_move_check", { color: turn }) : t("status.color_to_move", { color: turn });
}

export function positionSubtitle(game) {
  if (!game) return `${t("status.start_of_game")} · ${t("status.plies_progress", { ply: 0, total: 0 })}`;
  if (!game.total_plies) {
    const prefix = game.ply === 0 ? t("status.start_of_game") : t("status.initial_position");
    return `${prefix} · ${t("status.plies_progress", { ply: 0, total: 0 })}`;
  }
  const move = game.last_move;
  const after = move
    ? t("status.after_move", {
        num: move.move_number,
        sep: move.color === "white" ? "." : "...",
        san: move.san,
      })
    : t("status.initial_position");
  return `${after} · ${t("status.plies_progress", { ply: game.ply, total: game.total_plies })}`;
}

export function sessionEvent(game) {
  if (!game) return t("status.quiet_table");
  if (game.branch_available) {
    return t("status.branch_session", { ply: game.ply });
  }
  if (game.status.state === "checkmate") {
    return t("status.won_checkmate", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "timeout") {
    return t("status.won_time", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "resigned") {
    return t("status.won_resignation", { winner: translateColor(game.status.winner) });
  }
  if (game.status.state === "draw") {
    return game.status.reason === "agreement"
      ? t("status.players_agreed_draw")
      : t("status.ended_draw");
  }
  if (game.ply < game.total_plies) {
    return t("status.reviewing_ply", { ply: game.ply, total: game.total_plies });
  }
  if (game.engine && game.engine.thinking) {
    return t("status.thinking");
  }
  return t("status.turn_at_table", { color: translateColor(game.turn) });
}

export function exportFilename(game) {
  if (!game) return "chess-master-game.pgn";
  const white = player(game, "white").name || "White";
  const black = player(game, "black").name || "Black";
  const date = (game.headers && game.headers.Date) || "";
  const clean = (value) =>
    String(value)
      .normalize("NFKD")
      .replace(/[^\w\s.-]/g, "")
      .trim()
      .replace(/\s+/g, "-")
      .slice(0, 40);
  const stamp = date.replace(/\./g, "-").replace(/\?/g, "x") || game.game_id || "game";
  return `${clean(white) || "White"}-vs-${clean(black) || "Black"}-${stamp}.pgn`;
}

/**
 * Pure async coordinator for history navigation. Clears `appState.navigating`
 * before `applyState` runs so `renderAll()` unlocks Chessground cleanly, and
 * re-renders in `finally` if navigation throws or returns empty state.
 */
export async function executeNavigate({
  appState,
  index,
  isRetrying,
  clearPreview,
  clearArrows,
  callNavigate,
  applyState,
  onAfterNavigate,
  onError,
  onRender,
  onFlushQueue,
}) {
  if (!appState?.game || appState.busy || appState.navigating || appState.pendingPromotion) {
    return false;
  }
  if (isRetrying?.()) return false;
  const total = appState.game.total_plies;
  const target = Math.max(0, Math.min(total, Number(index)));
  if (!Number.isFinite(target) || target === appState.game.ply) return false;

  clearPreview?.();
  appState.navigating = true;
  clearArrows?.();
  let applied = false;
  try {
    const state = await callNavigate(target);
    appState.navigating = false;
    if (state) {
      applyState(state);
      applied = true;
      onAfterNavigate?.(state);
      return true;
    }
    return false;
  } catch (error) {
    onError?.(error);
    return false;
  } finally {
    appState.navigating = false;
    if (!applied && appState.game) onRender?.();
    onFlushQueue?.();
  }
}
