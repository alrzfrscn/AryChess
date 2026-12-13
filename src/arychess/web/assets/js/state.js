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
  syncedPly: null,
  syncedGameId: null,
  navSyncTimer: null,
  navSyncPromise: null,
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
  if (!game) return "arychess-game.pgn";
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

const PIECE_VALUES = { p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 };

export function roomNavigationBlocked(game) {
  return Boolean(game?.room && game.room.status !== "finished");
}

function materialForPly(fen, moves, target) {
  const totals = { white: 0, black: 0 };
  const placement = String(fen || "").split(" ")[0] || "";
  for (const ch of placement) {
    if (ch === "/" || /\d/.test(ch)) continue;
    const type = ch.toLowerCase();
    const value = PIECE_VALUES[type] || 0;
    if (ch === ch.toUpperCase()) totals.white += value;
    else totals.black += value;
  }
  const captured = { white: [], black: [] };
  for (const rec of (moves || []).slice(0, target)) {
    if (rec?.captured && captured[rec.color]) captured[rec.color].push(rec.captured);
  }
  const byValue = (a, b) => (PIECE_VALUES[a] || 0) - (PIECE_VALUES[b] || 0);
  captured.white.sort(byValue);
  captured.black.sort(byValue);
  const advantage = totals.white - totals.black;
  return {
    white: { total: totals.white, captured: captured.white },
    black: { total: totals.black, captured: captured.black },
    advantage,
    leader: advantage > 0 ? "white" : advantage < 0 ? "black" : null,
  };
}

/**
 * Exact client-side view of `game` at `targetPly`, or null when the game
 * payload lacks start_fen/moves/fen_after (caller falls back to the server).
 * Mirrors GameSession.to_state()/status() + material_summary.
 */
export function projectGameAtPly(game, targetPly) {
  if (!game || !Array.isArray(game.moves) || !game.start_fen) return null;
  const total = Number.isInteger(game.total_plies) ? game.total_plies : game.moves.length;
  const target = Math.max(0, Math.min(game.moves.length, Number(targetPly)));
  if (!Number.isFinite(target)) return null;
  if (target > 0 && !game.moves[target - 1]?.fen_after) return null;

  const fen = target === 0 ? game.start_fen : game.moves[target - 1].fen_after;
  const parts = String(fen).split(" ");
  let check = false;
  let checkSquare = null;
  let viewedTerminal = false;
  try {
    const chess = new Chess(fen);
    check = chess.isCheck();
    if (check) checkSquare = chess.findPiece({ type: "k", color: chess.turn() })[0] || null;
    viewedTerminal =
      chess.isCheckmate() || chess.isStalemate() || chess.isInsufficientMaterial() || chess.isDrawByFiftyMoves();
  } catch {
    check = false;
    checkSquare = null;
  }

  const rec = target > 0 ? game.moves[target - 1] : null;
  const token = { game_id: game.game_id, revision: game.revision, ply: target, fen };
  const oldToken = game.evaluation?.token;
  const tokenFresh =
    oldToken &&
    oldToken.game_id === token.game_id &&
    oldToken.revision === token.revision &&
    oldToken.ply === token.ply &&
    oldToken.fen === token.fen;
  const evaluation = tokenFresh
    ? game.evaluation
    : {
        ...(game.evaluation || {}),
        available: false,
        thinking: false,
        depth: 0,
        multipv: 0,
        score_cp: null,
        mate: null,
        score_text: null,
        win_prob_white: 50,
        best_move: null,
        pv: [],
        pv_san: [],
        lines: [],
        cached: false,
        updated_at: null,
        token,
      };

  return {
    ...game,
    ply: target,
    fen,
    turn: parts[1] === "b" ? "black" : "white",
    move_number: parseInt(parts[5], 10) || game.move_number || 1,
    last_move: rec
      ? {
          ply: rec.ply ?? target,
          move_number: rec.move_number,
          color: rec.color,
          san: rec.san,
          uci: rec.uci,
          from: rec.from,
          to: rec.to,
        }
      : null,
    can_prev: target > 0,
    can_next: target < total,
    is_viewing_live: target === total,
    status: { ...(game.status || {}), check, check_square: checkSquare },
    branch_available:
      !game.room && target < total && game.status?.state !== "timeout" && !viewedTerminal,
    material: materialForPly(fen, game.moves, target),
    evaluation,
  };
}

function cancelNavigateSyncTimer(appState, deps = {}) {
  if (appState?.navSyncTimer == null) return;
  (deps.clearTimeoutFn || clearTimeout)(appState.navSyncTimer);
  appState.navSyncTimer = null;
}

function isSynced(appState) {
  const game = appState?.game;
  return Boolean(
    game && appState.syncedGameId === game.game_id && appState.syncedPly === game.ply,
  );
}

async function performNavigateSync(appState, deps = {}, { propagate = false } = {}) {
  cancelNavigateSyncTimer(appState, deps);
  if (!appState?.game || roomNavigationBlocked(appState.game)) return false;
  if (isSynced(appState)) return true;
  if (appState.navSyncPromise) {
    try {
      await appState.navSyncPromise;
    } catch {
      /* the originating caller handled it */
    }
    if (!appState.game || roomNavigationBlocked(appState.game)) return false;
    if (isSynced(appState)) return true;
  }
  const callNavigate = deps.callNavigate;
  if (!callNavigate) return false;
  const sentGameId = appState.game.game_id;
  const sentTotal = appState.game.total_plies ?? appState.game.moves?.length;
  const sentPly = appState.game.ply;

  const run = (async () => {
    const state = await callNavigate(sentPly);
    if (!state) return false;
    const current = appState.game;
    if (!current || current.game_id !== sentGameId) return false;
    const currentTotal = current.total_plies ?? current.moves?.length;
    if (currentTotal !== sentTotal) return false;
    appState.syncedPly = state.ply;
    appState.syncedGameId = state.game_id;
    const matches = current.ply === sentPly;
    if (deps.onSyncedState) deps.onSyncedState(state, { matches, sentPly });
    else if (matches) deps.applyState?.(state);
    else if (current) current.revision = state.revision;
    return true;
  })();
  appState.navSyncPromise = run;
  try {
    return await run;
  } catch (error) {
    if (propagate) throw error;
    if (deps.onError) deps.onError(error);
    else console.warn("Navigate sync failed", error);
    return false;
  } finally {
    if (appState.navSyncPromise === run) appState.navSyncPromise = null;
  }
}

/** Debounce a background navigate_ply sync; reads the latest ply when it fires. */
export function scheduleNavigateSync(appState, deps = {}) {
  cancelNavigateSyncTimer(appState, deps);
  if (!appState?.game || roomNavigationBlocked(appState.game)) return false;
  const setTimeoutFn = deps.setTimeoutFn || setTimeout;
  appState.navSyncTimer = setTimeoutFn(() => {
    appState.navSyncTimer = null;
    void performNavigateSync(appState, deps);
  }, deps.debounceMs ?? 250);
  return true;
}

/** Cancel any pending debounce and sync the viewed ply now (propagates errors). */
export async function flushPendingNavigateSync(appState, deps = {}) {
  return performNavigateSync(appState, deps, { propagate: true });
}

/**
 * Whether a polled server state may replace the local view. While a local
 * navigation is unsynced, only substantive changes (new game / more plies /
 * status / room) may override it; otherwise the poll is stale.
 */
export function shouldApplyPolledState(current, incoming, syncState) {
  if (!current || !incoming) return true;
  if (incoming.game_id !== current.game_id) return true;
  if (syncState?.syncedGameId === current.game_id && syncState?.syncedPly === current.ply) return true;
  if (syncState?.syncedPly == null && !syncState?.syncedGameId) return true;
  const roomKey = (g) => (g?.room ? [g.room.room_id, g.room.status, g.room.seat].join("|") : "");
  return (
    incoming.total_plies !== current.total_plies ||
    incoming.status?.state !== current.status?.state ||
    roomKey(incoming) !== roomKey(current)
  );
}

/**
 * History navigation coordinator. Projectable games render locally at once
 * (never dropped while a background sync is in flight) and sync debounced;
 * others keep the legacy awaited server round-trip, clearing
 * `appState.navigating` before `applyState` so the board unlocks cleanly.
 */
export async function executeNavigate({
  appState,
  index,
  isRetrying,
  clearPreview,
  clearArrows,
  callNavigate,
  applyState,
  applyLocalState,
  onAfterNavigate,
  onScheduleSync,
  syncDeps,
  debounceMs,
  onError,
  onRender,
  onFlushQueue,
}) {
  if (!appState?.game || appState.busy || appState.pendingPromotion) {
    return false;
  }
  if (isRetrying?.()) return false;
  if (roomNavigationBlocked(appState.game)) return false;
  const total = appState.game.total_plies ?? appState.game.moves?.length ?? 0;
  const target = Math.max(0, Math.min(total, Number(index)));
  if (!Number.isFinite(target) || target === appState.game.ply) return false;

  clearPreview?.();
  clearArrows?.();

  let projected = null;
  try {
    projected = projectGameAtPly(appState.game, target);
  } catch {
    projected = null;
  }
  if (projected) {
    appState.navigating = false;
    let applied = false;
    try {
      (applyLocalState || applyState)?.(projected);
      applied = true;
    } catch (error) {
      onError?.(error);
      return false;
    } finally {
      appState.navigating = false;
      if (!applied && appState.game) onRender?.();
      onFlushQueue?.();
    }
    onAfterNavigate?.(projected);
    if (onScheduleSync) onScheduleSync(target);
    else if (callNavigate || syncDeps) {
      scheduleNavigateSync(appState, {
        debounceMs: debounceMs ?? 250,
        ...(syncDeps || {}),
        callNavigate: syncDeps?.callNavigate || callNavigate,
        applyState,
        onSyncedState:
          syncDeps?.onSyncedState ||
          ((state, info) => {
            if (info.matches) applyState?.(state);
            else if (appState.game) appState.game.revision = state.revision;
          }),
      });
    }
    return true;
  }

  // Legacy server path only: never overlap two awaited round-trips.
  if (appState.navigating) return false;
  appState.navigating = true;
  let applied = false;
  try {
    const state = await callNavigate(target);
    appState.navigating = false;
    if (state) {
      applyState(state);
      appState.syncedPly = state.ply;
      appState.syncedGameId = state.game_id;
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
