/** Application entry point: bridge boot, state rendering, input routing. */

import { bridgeMode, call, connect, detailLines, errorMessage, requestedGameId, requestedRoomId, shareRoomUrl, subscribeEvents, subscribeRoom } from "./api.js";
import { BoardController } from "./board.js";
import { EditorPanel } from "./editorPanel.js";
import { OpeningExplorer } from "./explorer.js";
import { HistoryPanel } from "./historyPanel.js";
import {
  applyTranslations,
  getLang,
  setLang,
  t,
  translateColor,
  translateErrorMessage,
  translateTerminationReason,
} from "./i18n.js";
import { ImportPanel } from "./importPanel.js";
import { renderMoves } from "./moves.js";
import { anchorClock, remainingClock, renderClocks, renderPlayers } from "./players.js";
import { ReviewPanel } from "./reviewPanel.js";
import { ScoutPanel } from "./scoutPanel.js";
import { sound } from "./sound.js";
import { WasmEngineClient, MATE_CP } from "./wasmEngine.js";
import {
  app,
  canHumanMove,
  executeNavigate,
  flushPendingNavigateSync,
  modeTitle,
  scheduleNavigateSync,
  shouldApplyPolledState,
  resultLabel,
  resultTone,
  sessionEvent,
  sourceLabel,
  START_FEN,
  titleCase,
} from "./state.js";
import { askConfirm, closeDialog, copyText, openDialog, TabController, toast } from "./ui.js";

const $ = (id) => document.getElementById(id);

const refs = {
  board: $("board"),
  boardLoading: $("board-loading"),
  promotion: $("promotion"),
  promotionOptions: $("promotion-options"),
  topPlayer: $("player-top"),
  bottomPlayer: $("player-bottom"),
  newGameDialog: $("new-game-dialog"),
  settingsDialog: $("settings-dialog"),
  confirmDialog: $("confirm-dialog"),
  bootError: $("boot-error"),
  bootErrorMessage: $("boot-error-message"),
  stageTitle: $("stage-title"),
  stageEvent: $("stage-event"),
  stageResult: $("stage-result"),
  sessionMode: $("session-mode"),
  sessionId: $("session-id"),
  sessionEvent: $("session-event"),
  sessionPlies: $("session-plies"),
  sessionSource: $("session-source"),
  sessionDot: $("session-dot"),
  bridgeDot: $("bridge-dot"),
  bridgeLabel: $("bridge-label"),
  bridgeState: $("bridge-state"),
  appVersion: $("app-version"),
  settingsButton: $("btn-settings"),
  newGameButton: $("btn-new-game"),
  evalRail: $("eval-rail"),
  evalFill: $("eval-fill"),
  evalValue: $("eval-value"),
  evalPhase: $("eval-phase"),
  engineStatusCard: $("engine-status-card"),
  engineStatusDot: $("engine-status-dot"),
  engineStatusTitle: $("engine-status-title"),
  engineStatusCopy: $("engine-status-copy"),
  engineStatusBadge: $("engine-status-badge"),
  reviewCta: $("review-cta"),
  reviewCtaTitle: $("review-cta-title"),
  reviewCtaCopy: $("review-cta-copy-text"),
  reviewCtaButton: $("btn-review-cta"),
  reviewCtaLabel: $("btn-review-cta-label"),
  roomInvite: $("room-invite"),
  waitingOverlay: $("waiting-overlay"),
  waitingRoomCode: $("waiting-room-code"),
  waitingCloseButton: $("btn-waiting-close"),
  copyRoomButton: $("btn-copy-room"),
  rematchRoomButton: $("btn-rematch-room"),
  drawBanner: $("draw-banner"),
  drawBannerText: $("draw-banner-text"),
  acceptDrawButton: $("btn-accept-draw"),
  declineDrawButton: $("btn-decline-draw"),
};

refs.players = { top: refs.topPlayer, bottom: refs.bottomPlayer };

refs.moves = {
  list: $("move-list"),
  empty: $("move-empty"),
  count: $("move-count"),
  head: document.querySelector(".moves-grid-head"),
  branchNote: $("branch-note"),
  nav: {
    first: document.querySelector('[data-nav="first"]'),
    prev: document.querySelector('[data-nav="prev"]'),
    next: document.querySelector('[data-nav="next"]'),
    last: document.querySelector('[data-nav="last"]'),
  },
};

let board = null;
let panel = null;
let reviewPanel = null;
let historyPanel = null;
let scoutPanel = null;
let explorer = null;
let trainingExplorer = null;
let editorPanel = null;
let tabs = null;
let booting = false;
let lastReviewSignature = "";
let wasmEngine = null;
let clientAnalysisTimer = null;

const THEME_KEY = "aryChess.boardTheme";
const THEMES = ["jade", "classic", "walnut", "ice"];
const ENGINE_MODE_KEY = "aryChess.engineMode";

/** Browser engine used by live analysis, bot moves and review on the web. */
function clientEngine() {
  if (!wasmEngine) {
    wasmEngine = new WasmEngineClient({
      onStatus: () => {
        if (app.engineMode !== "client_wasm") return;
        app.engine = wasmEngine.statusPayload();
        renderEngineStatusCard();
        renderEval(app.game);
      },
    });
  }
  return wasmEngine;
}

function storedEngineMode() {
  try {
    return window.localStorage.getItem(ENGINE_MODE_KEY) || window.localStorage.getItem("chessMaster.engineMode");
  } catch {
    return null;
  }
}

function isPublicWebMode() {
  const caps = app.apiInfo?.capabilities;
  return Boolean(caps && (caps.public_web || caps.server_engine === false));
}

function usesRoomWebSocket() {
  const caps = app.apiInfo?.capabilities;
  return Boolean(caps && (caps.room_websocket || caps.public_web || caps.server_engine === false));
}

function shouldPollServerEngine() {
  if (isPublicWebMode()) return false;
  if (app.engineMode === "client_wasm" && usesRoomWebSocket()) return false;
  return true;
}

/* UI color theme: light / dark / system, mirrored to <html class="dark">. */
const UI_THEME_KEY = "aryChess.uiTheme";
const darkMedia = window.matchMedia("(prefers-color-scheme: dark)");

function storedUiTheme() {
  try {
    const value = window.localStorage.getItem(UI_THEME_KEY);
    return value === "light" || value === "dark" || value === "system" ? value : "system";
  } catch {
    return "system";
  }
}

function resolvedUiTheme(mode) {
  return mode === "system" ? (darkMedia.matches ? "dark" : "light") : mode;
}

function syncThemeControls() {
  const mode = storedUiTheme();
  const dark = document.documentElement.classList.contains("dark");
  for (const button of document.querySelectorAll("[data-theme-mode]")) {
    const selected = button.dataset.themeMode === mode;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  const label = t(dark ? "theme.switch_light" : "theme.switch_dark");
  for (const button of document.querySelectorAll("[data-theme-toggle]")) {
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
  }
}

function applyUiTheme(mode, { persist = true } = {}) {
  const next = mode === "light" || mode === "dark" ? mode : "system";
  const dark = resolvedUiTheme(next) === "dark";
  const root = document.documentElement;
  root.classList.toggle("dark", dark);
  root.dataset.themeMode = next;
  if (persist) {
    try {
      window.localStorage.setItem(UI_THEME_KEY, next);
    } catch {
      // Private mode or sandboxed storage.
    }
  }
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", dark ? "dark" : "light");
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? "#0b0e0d" : "#f5f5f0");
  syncThemeControls();
  window.dispatchEvent(new CustomEvent("arychess:theme", { detail: { mode: next, dark } }));
}

function toggleUiTheme() {
  applyUiTheme(document.documentElement.classList.contains("dark") ? "light" : "dark");
}

/* Off-canvas navigation for tablet and mobile (< 1280px). */
const drawerMedia = window.matchMedia("(max-width: 1279px)");

function setDrawerOpen(open) {
  const sidebar = $("sidebar");
  const trigger = $("btn-drawer-open");
  const mobile = drawerMedia.matches;
  const show = Boolean(open) && mobile;
  document.body.classList.toggle("drawer-open", show);
  trigger?.setAttribute("aria-expanded", String(show));
  trigger?.setAttribute("aria-label", t(show ? "common.close" : "nav.menu"));
  if (!sidebar) return;
  if (mobile && !show) sidebar.setAttribute("inert", "");
  else sidebar.removeAttribute("inert");
  if (show) requestAnimationFrame(() => sidebar.querySelector("button")?.focus());
  else if (mobile && sidebar.contains(document.activeElement)) trigger?.focus();
}

function closeDrawer() {
  if (document.body.classList.contains("drawer-open")) setDrawerOpen(false);
}

function wireDrawer() {
  $("btn-drawer-open")?.addEventListener("click", () => setDrawerOpen(!document.body.classList.contains("drawer-open")));
  $("drawer-scrim")?.addEventListener("click", closeDrawer);
  $("sidebar")?.addEventListener("click", (event) => {
    if (event.target.closest("button")) closeDrawer();
  });
  drawerMedia.addEventListener("change", () => setDrawerOpen(false));
  setDrawerOpen(false);
}

function clearUrlParams(...keys) {
  try {
    const url = new URL(window.location.href);
    let changed = false;
    for (const key of keys) {
      if (url.searchParams.has(key)) {
        url.searchParams.delete(key);
        changed = true;
      }
    }
    if (changed) {
      window.history.replaceState({}, "", url.toString());
    }
  } catch {
    // Ignore history restrictions in sandboxed shells.
  }
}

function applyPublicWebChrome() {
  if (!isPublicWebMode()) return;
  const nativeOption = $("engine-native-option");
  if (nativeOption) {
    nativeOption.hidden = true;
    nativeOption.disabled = true;
  }
  const modeField = $("engine-mode-field");
  if (modeField) modeField.hidden = true;
  const modeSelect = $("engine-mode-select");
  if (modeSelect) modeSelect.value = "client_wasm";
  const pathField = $("engine-path-field");
  if (pathField) pathField.hidden = true;
  const desktopNote = $("engine-note-desktop");
  if (desktopNote) desktopNote.hidden = true;
  const nativeActions = $("engine-native-actions");
  if (nativeActions) nativeActions.hidden = true;
  const autoBtn = $("btn-engine-auto");
  if (autoBtn) autoBtn.hidden = true;
  const browserNote = $("engine-note-browser");
  if (browserNote) {
    browserNote.textContent = t("settings.engine_copy");
  }
  const dbLabel = $("history-db-label");
  if (dbLabel) dbLabel.textContent = t("history.saved_archive");
  const dbPath = $("history-db-path");
  if (dbPath) {
    dbPath.hidden = true;
    dbPath.textContent = "";
  }
  const copyPath = $("btn-history-copy-path");
  if (copyPath) copyPath.hidden = true;
  const newEngineWarningText = document.querySelector("#new-engine-warning span");
  if (newEngineWarningText) {
    newEngineWarningText.textContent = t("settings.engine_offline_web");
  }
}

function syncSettingsVisuals() {
  const soundToggle = $("settings-sound-toggle");
  if (soundToggle) soundToggle.setAttribute("aria-pressed", String(!sound.muted));
  const evalToggle = $("settings-eval-toggle");
  if (evalToggle) evalToggle.setAttribute("aria-pressed", String(app.evalVisible));
  const arrowToggle = $("settings-arrows-toggle");
  if (arrowToggle) arrowToggle.setAttribute("aria-pressed", String(app.arrowsEnabled));
  const activeLang = getLang();
  for (const button of document.querySelectorAll("[data-set-lang]")) {
    const selected = button.dataset.setLang === activeLang;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  const aboutVersion = $("settings-about-version");
  if (aboutVersion) {
    const ver = (app.apiInfo && app.apiInfo.version) || "1.0.0";
    aboutVersion.textContent = t("settings.about_version", { version: ver });
  }
}

function applyLanguage(lang) {
  setLang(lang, { persist: true, apply: true });
  applyTranslations(document);
  applyPublicWebChrome();
  renderEngineStatusCard();
  syncSoundButton();
  syncSettingsVisuals();
  syncThemeControls();
  syncNewGameForm();
  panel?.refreshLocale?.();
  editorPanel?.refreshLocale?.();
  reviewPanel?.refreshLocale?.();
  historyPanel?.render?.();
  scoutPanel?.refreshLocale?.();
  explorer?.render?.();
  trainingExplorer?.render?.();
  if (app.game) renderAll();
  requestAnimationFrame(() => tabs?.positionInk?.());
}

function setEngineMode(mode) {
  app.engineMode = isPublicWebMode()
    ? "client_wasm"
    : mode === "server_native"
      ? "server_native"
      : "client_wasm";
  try {
    window.localStorage.setItem(ENGINE_MODE_KEY, app.engineMode);
  } catch {
    /* private mode: keep the choice for this tab only */
  }
  const select = $("engine-mode-select");
  if (select) select.value = app.engineMode;
  if (app.engineMode === "client_wasm") {
    const client = clientEngine();
    app.engine = client.statusPayload();
    client.start().catch((error) => console.warn("Browser engine unavailable", error));
    app.evaluation =
      app.game &&
      (app.game.is_viewing_live ?? app.game.ply === app.game.total_plies) &&
      app.game.status?.state !== "in_progress"
        ? terminalClientEval(app.game)
        : null;
    app.clientEvalKey = "";
  } else {
    app.engine = app.game?.engine || app.engine;
    app.evaluation = null;
    app.clientEvalKey = "";
  }
  renderEngineStatusCard();
  renderAll();
  if (shouldPollServerEngine()) {
    pushAnalysisOptions();
    if (!app.pollTimer) startEnginePolling();
  } else {
    stopEnginePolling();
  }
  scheduleClientAnalysis();
  maybeClientBotMove();
}

/* --------------------------------------------------------------------------
   State rendering
   -------------------------------------------------------------------------- */

function renderAll() {
  const game = app.game;
  if (!game) return;

  const preview = reviewPanel?.previewState() || null;
  app.preview = preview;
  const sandbox =
    reviewPanel?.boardState?.() ||
    (app.activeTab === "editor" ? editorPanel?.boardState?.() : null) ||
    null;
  const interactive =
    !app.busy &&
    !app.navigating &&
    !preview &&
    (sandbox ? Boolean(sandbox.playable) : canHumanMove(game));
  board.render(game, { orientation: app.orientation, canPlay: interactive, preview, sandbox });
  renderPlayers(game, app.orientation, refs.players);
  renderMoves(game, refs.moves);
  explorer?.setGame(game);
  renderHeader(game);
  renderSession(game);
  renderModeNav(game);
  renderEval(game);
  renderRoom(game);

  panel.setGame(game);
  if (app.activeTab === "import") panel.refreshExport();
  reviewPanel?.setGame(game);
  reviewPanel?.update(game.review);
  const reviewSignature = game.review?.status === "complete" ? game.review.signature : "";
  if (reviewSignature && reviewSignature !== lastReviewSignature) {
    lastReviewSignature = reviewSignature;
  }
  syncArrows();
  renderReviewCta(game);

  const evalButton = document.querySelector('[data-action="eval"]');
  if (evalButton) evalButton.setAttribute("aria-pressed", String(app.evalVisible));
  const arrowButton = document.querySelector('[data-action="arrows"]');
  if (arrowButton) arrowButton.setAttribute("aria-pressed", String(app.arrowsEnabled));
  document.body.classList.toggle("eval-hidden", !app.evalVisible);

  const pageEvent = String(game.event || modeTitle(game)).replace(/^(?:AryChess|Chess Master)\s*[—–-]\s*/i, "");
  document.title = t("app.title_pattern", { event: pageEvent });
  const resetButton = document.querySelector('[data-action="reset"]');
  if (resetButton) resetButton.disabled = game.total_plies === 0 || Boolean(game.room);

  window.dispatchEvent(new CustomEvent("arychess:state", { detail: game }));
}

function stateFingerprint(state) {
  if (!state) return "";
  const engine = state.engine || {};
  const evaluation = state.evaluation || {};
  return [
    state.game_id,
    state.revision,
    state.ply,
    state.total_plies,
    state.orientation,
    engine.thinking,
    engine.status,
    engine.available,
    engine.bot_elo,
    evaluation.updated_at,
    evaluation.available,
    evaluation.enabled,
    evaluation.arrows,
    evaluation.score_text,
    state.review ? state.review.status : "",
    state.review && state.review.signature ? state.review.signature : "",
    state.review && state.review.progress ? state.review.progress.done : "",
    state.review && state.review.progress ? state.review.progress.total : "",
    state.room ? state.room.room_id : "",
    state.room ? state.room.status : "",
    state.room ? state.room.seat : "",
    state.room && state.room.seats ? Boolean(state.room.seats.black) : "",
    state.room ? state.room.rematch_available : "",
    state.status ? state.status.state : "",
    state.status ? state.status.draw_offer_by : "",
  ].join("|");
}

function renderModeNav(game) {
  for (const button of document.querySelectorAll("[data-mode]")) {
    const selected = Boolean(game && game.mode === button.dataset.mode);
    button.classList.toggle("is-active", selected);
    if (selected) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
}

function renderEval(game) {
  const rail = refs.evalRail;
  if (!rail) return;
  rail.dataset.orientation = app.orientation;

  const evaluation =
    app.evaluation ||
    (app.engineMode === "client_wasm" ? null : (game && game.evaluation)) ||
    null;
  const engine = app.engine || (game && game.engine) || null;
  const thinking = Boolean(evaluation && evaluation.thinking);
  const available = Boolean(evaluation && evaluation.available) && !isEngineOffline(engine);
  const wasmThinking =
    app.engineMode === "client_wasm" &&
    Boolean(wasmEngine?.ready) &&
    (thinking || Boolean(app.clientEvalKey));

  rail.classList.toggle("is-thinking", thinking || wasmThinking);
  rail.classList.toggle("is-offline", !available && !wasmThinking);
  rail.classList.toggle("is-mate", Boolean(evaluation && Number.isInteger(evaluation.mate)));

  if (!evaluation || !available) {
    if (refs.evalFill) refs.evalFill.style.height = "50%";
    if (refs.evalValue) {
      refs.evalValue.textContent = "—";
      refs.evalValue.dataset.tone = "neutral";
    }
    if (wasmThinking && refs.evalValue) refs.evalValue.textContent = "\u2026";
    if (refs.evalPhase) refs.evalPhase.textContent = wasmThinking ? "\u2026" : "\u2014";
    rail.title = engine && engine.note ? engine.note : t("eval.unavailable");
    return;
  }

  const white = Number(evaluation.win_prob_white);
  const percentage = Number.isFinite(white) ? Math.max(0, Math.min(100, white)) : 50;
  if (refs.evalFill) refs.evalFill.style.height = `${percentage}%`;

  const label =
    evaluation.score_text ||
    (evaluation.mate != null
      ? evaluation.mate === 0
        ? "M0"
        : `${evaluation.mate > 0 ? "M" : "-M"}${Math.abs(evaluation.mate)}`
      : thinking
        ? "…"
        : "0.0");
  if (refs.evalValue) {
    refs.evalValue.textContent = label;
    refs.evalValue.dataset.tone =
      evaluation.mate != null
        ? evaluation.mate === 0
          ? Number(evaluation.score_cp) >= 0
            ? "white"
            : "black"
          : evaluation.mate > 0
            ? "white"
            : "black"
        : Number(evaluation.score_cp) > 20
          ? "white"
          : Number(evaluation.score_cp) < -20
            ? "black"
            : "neutral";
  }

  if (refs.evalPhase) {
    if (evaluation.terminal === "checkmate") refs.evalPhase.textContent = "MATE";
    else if (evaluation.terminal === "draw") refs.evalPhase.textContent = "DRAW";
    else if (evaluation.terminal === "timeout") refs.evalPhase.textContent = "FLAG";
    else if (evaluation.terminal === "resigned") refs.evalPhase.textContent = "RESIGN";
    else if (thinking) refs.evalPhase.textContent = "…";
    else if (evaluation.cached) refs.evalPhase.textContent = "CACHE";
    else if (evaluation.depth) refs.evalPhase.textContent = `d${evaluation.depth}`;
    else refs.evalPhase.textContent = "LIVE";
  }

  const engineName = evaluation.engine || (engine && engine.name) || "Stockfish";
  const depthText = evaluation.depth ? `depth ${evaluation.depth}` : "live";
  rail.title = `${engineName} · ${label} · ${depthText} · White POV`;
}

function isEngineOffline(engine) {
  if (app.engineMode === "client_wasm" && engine?.mode === "client_wasm") {
    return engine.status === "error";
  }
  return Boolean(engine && (!engine.available || engine.status === "error"));
}

function terminalClientEval(game) {
  if (!game || !game.status || game.status.state === "in_progress") return null;
  const state = game.status.state;
  const token = {
    game_id: game.game_id,
    revision: game.revision,
    ply: game.ply,
    fen: game.fen,
  };
  const base = {
    available: true,
    mode: "client_wasm",
    engine: wasmEngine?.name || "Stockfish Lite (WASM)",
    engine_version: wasmEngine?.version || null,
    depth: 0,
    seldepth: 0,
    multipv: 0,
    nodes: 0,
    time_ms: 0,
    cached: false,
    model: "lichess-logistic",
    model_version: 2,
    updated_at: new Date().toISOString(),
    best_move: null,
    pv: [],
    pv_san: [],
    lines: [],
    token,
  };
  if (state === "checkmate") {
    const whiteWins = game.status.winner
      ? game.status.winner === "white"
      : game.turn === "black";
    return {
      ...base,
      score_cp: whiteWins ? MATE_CP : -MATE_CP,
      mate: 0,
      score_text: "M0",
      win_prob_white: whiteWins ? 100 : 0,
      terminal: "checkmate",
    };
  }
  if (state === "draw") {
    return {
      ...base,
      score_cp: 0,
      mate: null,
      score_text: "0.0",
      win_prob_white: 50,
      terminal: "draw",
    };
  }
  if (state === "timeout" || state === "resigned") {
    const whiteWins = game.status.winner === "white";
    return {
      ...base,
      score_cp: whiteWins ? MATE_CP : -MATE_CP,
      mate: null,
      score_text: whiteWins ? "1-0" : "0-1",
      win_prob_white: whiteWins ? 100 : 0,
      terminal: state,
    };
  }
  return null;
}

/** Debounced live analysis on the browser engine. */
function scheduleClientAnalysis() {
  if (app.engineMode !== "client_wasm") return;
  window.clearTimeout(clientAnalysisTimer);
  clientAnalysisTimer = window.setTimeout(runClientAnalysis, 220);
}

async function runClientAnalysis() {
  const game = app.game;
  if (
    app.engineMode !== "client_wasm" ||
    !game ||
    !(app.evalVisible || app.arrowsEnabled) ||
    (game.room && game.room.status !== "finished")
  ) {
    return;
  }
  if ((game.is_viewing_live ?? game.ply === game.total_plies) && game.status?.state !== "in_progress") {
    const terminal = terminalClientEval(game);
    if (terminal) {
      app.evaluation = terminal;
      renderEval(game);
      syncArrows();
    }
    return;
  }
  const token = {
    game_id: game.game_id,
    revision: game.revision,
    ply: game.ply,
    fen: game.fen,
  };
  const key = [token.game_id, token.revision, token.ply, token.fen].join("|");
  if (app.clientEvalKey === key && app.evaluation) return;
  app.clientEvalKey = key;
  const options = game.engine?.analysis || {};
  const moves = (game.moves || []).slice(0, game.ply).map((m) => m.uci);
  try {
    const result = await clientEngine().analyzePosition(
      token,
      game.start_fen,
      moves,
      Number(options.depth) || 12,
      Number(options.multipv) || 3,
    );
    const current = app.game;
    if (
      !result ||
      !current ||
      current.game_id !== token.game_id ||
      current.revision !== token.revision ||
      current.ply !== token.ply
    ) {
      return;
    }
    app.evaluation = result;
    renderEval(current);
    syncArrows();
  } catch (error) {
    app.clientEvalKey = "";
    console.warn("Browser analysis failed", error);
  }
}

/** Let the browser engine answer a bot turn when no native worker exists. */
async function maybeClientBotMove() {
  const game = app.game;
  if (
    app.engineMode !== "client_wasm" ||
    app.clientBotBusy ||
    !game ||
    game.mode !== "stockfish" ||
    game.branch_available ||
    game.ply < game.total_plies ||
    game.status?.state !== "in_progress" ||
    (game.room && game.room.status !== "finished") ||
    !game.engine?.bot_color ||
    game.turn !== game.engine.bot_color ||
    game.engine.available && shouldPollServerEngine()
  ) {
    return;
  }
  const key = `${game.game_id}|${game.revision}|${game.ply}`;
  if (app.clientBotKey === key) return;
  app.clientBotKey = key;
  app.clientBotRetries = 0;
  app.clientBotBusy = true;
  renderPlayers(app.game, app.orientation, refs.players);
  const moves = (game.moves || []).slice(0, game.ply).map((m) => m.uci);
  try {
    const move = await clientEngine().computeBotMove(
      { game_id: game.game_id, revision: game.revision, ply: game.ply, fen: game.fen },
      game.start_fen,
      moves,
      Number(game.engine.bot_elo) || 1400,
      game.engine.bot_pace || "blitz",
      remainingClock(game.engine.bot_color),
    );
    const current = app.game;
    if (
      !move ||
      !current ||
      current.game_id !== game.game_id ||
      current.revision !== game.revision ||
      current.ply !== game.ply ||
      current.turn !== game.engine?.bot_color
    ) {
      if (app.clientBotKey === key) app.clientBotKey = "";
      return;
    }
    app.clientBotBusy = false;
    const committed = await playMove(move);
    if (!committed) {
      app.clientBotKey = "";
      const retries = (app.clientBotRetries || 0) + 1;
      app.clientBotRetries = retries;
      if (retries <= 3) {
        window.setTimeout(() => maybeClientBotMove(), 180 * 2 ** (retries - 1));
      }
    } else {
      app.clientBotRetries = 0;
    }
  } catch (error) {
    if (app.clientBotKey === key) app.clientBotKey = "";
    console.warn("Browser bot move failed", error);
  } finally {
    app.clientBotBusy = false;
    if (app.game) renderPlayers(app.game, app.orientation, refs.players);
  }
}

function applyReviewScene() {
  if (!board) return false;
  const scene = reviewPanel?.boardScene(app.game, app.orientation, app.preview) || null;
  if (scene) {
    board.setArrows(scene.arrows || []);
    board.setReviewOverlay(scene.overlay || null);
    return true;
  }
  board.setReviewOverlay(null);
  return false;
}

function syncArrows() {
  if (!board) return;
  if (applyReviewScene()) return;
  const game = app.game;
  const evaluation =
    app.evaluation ||
    (app.engineMode === "client_wasm" ? null : (game && game.evaluation)) ||
    null;
  if (!app.arrowsEnabled || !game || !evaluation || !evaluation.best_move) {
    board.clearArrows();
    return;
  }
  const token = evaluation.token || {};
  const fresh =
    token.game_id === game.game_id && token.revision === game.revision && token.ply === game.ply;
  if (!fresh) {
    board.clearArrows();
    return;
  }
  board.setEngineArrow(evaluation.best_move);
}

function applyState(state, { autoOrient = false, local = false } = {}) {
  if (!state) return;
  const previous = app.game;
  const gameChanged = previous?.game_id !== state.game_id;
  if (previous?.room && !state.room) clearUrlParams("room", "game");
  const previousEval = app.evaluation;
  app.game = state;
  app.evaluation = state.evaluation || null;
  app.engine = state.engine || null;
  if (app.engineMode === "client_wasm") {
    const token = previousEval?.token;
    const fresh =
      token &&
      token.game_id === state.game_id &&
      token.revision === state.revision &&
      token.ply === state.ply;
    app.evaluation = fresh
      ? previousEval
      : (state.is_viewing_live ?? state.ply === state.total_plies) && state.status?.state !== "in_progress"
        ? terminalClientEval(state)
        : null;
    const client = wasmEngine ? wasmEngine.statusPayload() : null;
    if (client) app.engine = { ...(state.engine || {}), ...client };
  }
  const seat = state.room?.seat;
  if (seat && (autoOrient || gameChanged)) app.orientation = seat;
  else if (autoOrient && state.orientation) app.orientation = state.orientation;
  app.pendingPromotion = null;
  board.clearPromotion();
  hidePromotion();
  anchorClock(state);
  syncRoomSocket(state);
  renderAll();
  if (gameChanged && (state.source === "pgn" || state.status?.state !== "in_progress")) {
  }
  app.stateFingerprint = stateFingerprint(state);
  if (!local) {
    app.syncedPly = state.ply;
    app.syncedGameId = state.game_id;
  }
  scheduleClientAnalysis();
  maybeClientBotMove();
}

function navigateSyncDeps() {
  return {
    callNavigate: (target) => call("navigate_ply", target),
    debounceMs: bridgeMode() === "native" ? 80 : 250,
    onSyncedState: (state, { matches }) => {
      if (matches) {
        applyState(state);
      } else {
        // User scrubbed further while this sync was in flight: keep the
        // local ply, only adopt the server revision/fingerprint.
        if (app.game) app.game.revision = state.revision;
        app.stateFingerprint = stateFingerprint(state);
      }
    },
    onError: (error) => console.warn("Navigate sync failed", error),
  };
}

/** Flush a pending local navigation to the server before server-truth actions. */
async function ensureServerPlySynced() {
  return flushPendingNavigateSync(app, navigateSyncDeps());
}

function renderHeader(game) {
  if (refs.stageTitle) refs.stageTitle.textContent = modeTitle(game);
  if (refs.stageEvent) refs.stageEvent.textContent = game.event || modeTitle(game);
  if (refs.stageResult) {
    refs.stageResult.textContent = resultLabel(game);
    refs.stageResult.className = `result-pill ${resultTone(game)}`;
  }
}

function renderSession(game) {
  if (refs.sessionMode) refs.sessionMode.textContent = game.mode_label || modeTitle(game);
  if (refs.sessionId) refs.sessionId.textContent = `#${String(game.game_id || "").slice(0, 6).toUpperCase()}`;
  if (refs.sessionEvent) refs.sessionEvent.textContent = sessionEvent(game);
  if (refs.sessionPlies) refs.sessionPlies.textContent = `${game.total_plies} ${game.total_plies === 1 ? "ply" : "plies"}`;
  if (refs.sessionSource) refs.sessionSource.textContent = sourceLabel(game);
}

function renderReviewCta(game) {
  if (!refs.reviewCta) return;
  const finished = Boolean(game && game.status?.state && game.status.state !== "in_progress");
  const imported = Boolean(game && game.source === "pgn" && game.total_plies > 0);
  const show = Boolean(game && game.total_plies > 0 && (finished || imported) && app.activeTab !== "review");
  refs.reviewCta.hidden = !show;
  if (!show) return;

  const complete = Boolean(reviewPanel?.report);
  if (refs.reviewCtaTitle) {
    refs.reviewCtaTitle.textContent = finished ? t("cta.complete_title") : t("cta.imported_title");
  }
  if (refs.reviewCtaCopy) {
    refs.reviewCtaCopy.textContent = complete ? t("cta.ready_copy") : t("cta.default_copy");
  }
  if (refs.reviewCtaLabel) {
    refs.reviewCtaLabel.textContent = complete ? t("cta.open_btn") : t("cta.analyze_btn");
  }
}

let dismissedWaitingRoom = null;

function renderRoom(game) {
  const room = game && game.room ? game.room : null;
  const status = (game && game.status) || {};
  const seat = room?.seat || null;
  const live = Boolean(room && room.status === "active" && status.state === "in_progress");
  if (refs.waitingOverlay) {
    refs.waitingOverlay.hidden = !(
      room &&
      room.status === "waiting" &&
      seat &&
      room.room_id !== dismissedWaitingRoom
    );
  }
  const drawButton = document.querySelector('[data-action="draw"]');
  const resignButton = document.querySelector('[data-action="resign"]');
  if (drawButton) drawButton.hidden = !(live && seat);
  if (resignButton) resignButton.hidden = !(live && seat);
  if (refs.rematchRoomButton) {
    refs.rematchRoomButton.hidden = !(room && room.rematch_available && seat);
  }
  if (!room) {
    if (refs.drawBanner) refs.drawBanner.hidden = true;
    return;
  }
  if (refs.waitingRoomCode) refs.waitingRoomCode.textContent = room.room_id;
  if (refs.roomInvite) refs.roomInvite.value = shareRoomUrl(room.room_id);

  const offer = status.draw_offer_by;
  const showOffer = Boolean(offer && seat);
  if (refs.drawBanner) refs.drawBanner.hidden = !showOffer;
  if (showOffer) {
    const mine = offer === seat;
    if (refs.drawBannerText) {
      refs.drawBannerText.textContent = mine
        ? t("room.draw_offer_mine")
        : t("room.draw_offer_theirs");
    }
    if (refs.acceptDrawButton) refs.acceptDrawButton.hidden = mine;
    if (refs.declineDrawButton) refs.declineDrawButton.hidden = mine;
  }
}

function bridgeStatus(status, info = null) {
  const dot = refs.bridgeDot;
  const footerDot = refs.bridgeState ? refs.bridgeState.querySelector(".status-dot") : null;
  const footerText = refs.bridgeState ? refs.bridgeState.querySelector("span:last-child") : null;

  for (const target of [dot, footerDot, refs.sessionDot]) {
    if (!target) continue;
    target.classList.remove("is-pending", "is-error", "is-online");
    target.classList.add(status === "ready" ? "is-online" : status === "error" ? "is-error" : "is-pending");
  }

  if (refs.bridgeLabel) {
    if (status === "ready") {
      refs.bridgeLabel.textContent =
        app.bridgeMode === "native"
          ? "Python bridge · native"
          : isPublicWebMode()
            ? "Python bridge · web"
            : "Python bridge · dev HTTP";
    } else if (status === "error") {
      refs.bridgeLabel.textContent = "Bridge offline";
    } else {
      refs.bridgeLabel.textContent = "Connecting to bridge";
    }
  }

  if (footerText) {
    footerText.textContent =
      status === "ready"
        ? `Bridge ready · v${(info && info.version) || app.apiInfo?.version || "1.0.0"}`
        : status === "error"
          ? "Bridge unavailable"
          : "Bridge handshake";
  }

  if (info && refs.appVersion) {
    refs.appVersion.textContent = `v${info.version || "1.0.0"}`;
  }
}

/* --------------------------------------------------------------------------
   Moves
   -------------------------------------------------------------------------- */

async function playMove(uci) {
  if (!uci || app.busy || app.navigating) return false;
  const previous = app.game;
  const branching = Boolean(previous && previous.branch_available);
  if (reviewPanel?.hasPreview()) reviewPanel.clearPreview();
  app.busy = true;
  board?.clearArrows();
  let applied = false;
  try {
    await ensureServerPlySynced();
    const state = await call("make_move", uci);
    app.busy = false;
    if (state) {
      applyState(state);
      applied = true;
      sound.move(state.last_move, state.status);
      if (branching) {
        toast({
          title: t("toast.branch_title"),
          description: t("toast.branch_copy", { ply: previous.ply }),
          kind: "info",
        });
      }
      announceOutcome(previous, state);
    }
    if (!app.pollTimer) startEnginePolling();
    pollSoon(60);
    return true;
  } catch (error) {
    app.busy = false;
    if (previous) {
      // Local restore must not mark an unsynced ply as server-synced.
      applyState(previous, { local: true });
      applied = true;
    }
    toast({
      title: t("toast.move_rejected"),
      description: composeError(error),
      kind: "error",
    });
    return false;
  } finally {
    app.busy = false;
    if (!applied && app.game) renderAll();
    flushQueuedRoomRefresh();
  }
}

function announceOutcome(previous, next) {
  if (!previous || previous.status.state !== "in_progress" || next.status.state === "in_progress") return;
  if (next.status.state === "timeout") {
    sound.play("timeout");
    toast({
      title: t("toast.timeout_title"),
      description: t("status.won_time", { winner: translateColor(next.status.winner) }),
      kind: "warning",
      duration: 6500,
    });
    return;
  }
  if (next.status.state === "resigned") {
    sound.play("game_over");
    toast({
      title: t("toast.resigned_title"),
      description: t("status.won_resignation", { winner: translateColor(next.status.winner) }),
      kind: "warning",
      duration: 6500,
    });
    return;
  }
  if (next.status.state === "checkmate") {
    sound.play("game_over");
    toast({
      title: t("toast.checkmate_title"),
      description: t("toast.win_desc", { winner: translateColor(next.status.winner) }),
      kind: "success",
      duration: 6500,
    });
  } else {
    sound.play("game_over");
    const reason = translateTerminationReason(next.status.reason || "draw");
    toast({ title: t("toast.draw_title"), description: t("toast.draw_desc", { reason }), kind: "info", duration: 6000 });
  }
}

async function navigateTo(index) {
  await executeNavigate({
    appState: app,
    index,
    isRetrying: () => Boolean(reviewPanel?.isRetrying()),
    clearPreview: () => {
      if (reviewPanel?.hasPreview()) reviewPanel.clearPreview();
    },
    clearArrows: () => board?.clearArrows(),
    callNavigate: (target) => call("navigate_ply", target),
    applyState: (state) => applyState(state),
    applyLocalState: (state) => applyState(state, { local: true }),
    onScheduleSync: () => scheduleNavigateSync(app, navigateSyncDeps()),
    onAfterNavigate: (state) => {
      if (state.last_move) sound.move(state.last_move);
      pollSoon(60);
    },
    onError: (error) => {
      toast({ title: t("toast.nav_failed"), description: composeError(error), kind: "error" });
    },
    onRender: () => renderAll(),
    onFlushQueue: () => flushQueuedRoomRefresh(),
  });
}

async function navigateBy(delta) {
  if (!app.game) return;
  await navigateTo(app.game.ply + delta);
}

/** Load a UCI book line (built by the explorer) as a study game. */
async function studyOpeningLine(pgn, label = "", { stay = false } = {}) {
  if (!pgn && !label) {
    const reset = await withBusy(() => call("load_fen", START_FEN));
    if (reset) {
      clearUrlParams("game", "room");
      tabs.setActive(stay ? "training" : "moves");
    }
    return;
  }
  if (!pgn || app.busy) return;
  const state = await withBusy(() => call("load_pgn", pgn), {
    successTitle: "Opening on the table",
    successDescription: label ? `${label} is loaded for study.` : "The book line is loaded for study.",
  });
  if (state) {
    clearUrlParams("game", "room");
    tabs.setActive(stay ? "training" : "moves");
  }
}

/** Load a shared archive link (`/?game=<game_id>`). */
async function openSharedGame(gameId) {
  try {
    const state = await call("load_archived_game", gameId);
    applyState(state, { autoOrient: true });
    clearUrlParams("game");
    tabs.setActive(state.restored_review ? "review" : "moves");
    if (state.restored_review) {
      toast({
        title: "Shared review opened",
        description: "The stored Game Review is ready to read.",
        kind: "success",
        duration: 6000,
      });
    }
    return state;
  } catch (error) {
    toast({
      title: "Shared game unavailable",
      description: composeError(error),
      kind: "warning",
      duration: 7000,
    });
    return null;
  }
}

async function launchEditorPosition({ mode, fen, playerColor }) {
  if (!fen || app.busy) return;
  const options = {
    start_fen: fen,
    event_name: mode === "stockfish" ? "Board editor - vs Stockfish" : "Board editor - Pass & Play",
  };
  if (mode === "stockfish") {
    options.player_color = playerColor;
    options.bot_pace = "blitz";
  }
  editorPanel?.deactivate();
  const state = await withBusy(() => call("new_game", mode, options), {
    successTitle: mode === "stockfish" ? "Engine match from your position" : "Position on the table",
    successDescription:
      mode === "stockfish"
        ? `You play ${titleCase(playerColor)} from the edited position.`
        : "Pass the device and play the position out.",
    autoOrient: true,
  });
  if (!state) return;
  clearUrlParams("game", "room");
  tabs.setActive("moves");
  if (mode === "stockfish" && isEngineOffline(app.engine)) {
    toast({
      title: "Stockfish is offline",
      description:
        app.engineMode === "client_wasm"
          ? "The position is ready, but the browser engine failed to load."
          : "The position is ready, but the bot cannot move until Engine setup points at a binary.",
      kind: "warning",
      duration: 7000,
    });
  }
  await pushAnalysisOptions();
  if (!app.pollTimer) startEnginePolling();
  pollSoon(80);
}

async function startDrill(drillId) {
  if (!drillId || app.busy) return;
  const state = await withBusy(() => call("start_drill", drillId), {
    successTitle: "Drill ready",
    successDescription: "Play the position out against Stockfish.",
    autoOrient: true,
  });
  if (!state) return;
  clearUrlParams("game", "room");
  tabs.setActive("moves");
  toast({
    title: state.drill?.title || "Drill ready",
    description: state.drill?.goal || "Play the position out against Stockfish.",
    kind: "info",
    duration: 6000,
  });
  if (isEngineOffline(app.engine)) {
    toast({
      title: "Stockfish is offline",
      description:
        app.engineMode === "client_wasm"
          ? "The drill is set up, but the browser engine failed to load."
          : "The drill is set up, but the bot cannot move until Engine setup points at a binary.",
      kind: "warning",
      duration: 7000,
    });
  }
  await pushAnalysisOptions();
  if (!app.pollTimer) startEnginePolling();
  pollSoon(80);
}

/* --------------------------------------------------------------------------
   Promotion
   -------------------------------------------------------------------------- */

const PROMOTIONS = [
  ["q", "Queen"],
  ["r", "Rook"],
  ["b", "Bishop"],
  ["n", "Knight"],
];

function showPromotion({ from, to, color }) {
  app.pendingPromotion = { from, to, color };
  const prefix = color === "black" ? "b" : "w";
  if (refs.promotionOptions) {
    const fragment = document.createDocumentFragment();
    for (const [piece, label] of PROMOTIONS) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "promotion-option";
      button.dataset.promotion = piece;
      button.setAttribute("aria-label", `Promote to ${label}`);
      const img = document.createElement("img");
      img.src = `assets/pieces/${prefix}${piece.toUpperCase()}.svg`;
      img.alt = label;
      button.append(img);
      fragment.append(button);
    }
    refs.promotionOptions.replaceChildren(fragment);
  }
  if (refs.promotion) refs.promotion.hidden = false;
  requestAnimationFrame(() => refs.promotionOptions?.querySelector("button")?.focus());
}

function hidePromotion() {
  if (refs.promotion) refs.promotion.hidden = true;
}

function choosePromotion(piece) {
  const pending = app.pendingPromotion || board?.pendingPromotion;
  if (!pending) return;
  app.pendingPromotion = null;
  hidePromotion();
  board.clearPromotion();
  const uci = `${pending.from}${pending.to}${piece}`;
  if (reviewPanel?.isRetrying()) {
    reviewPanel.handleRetryMove(uci, piece);
    return;
  }
  playMove(uci);
}

function cancelPromotion() {
  app.pendingPromotion = null;
  hidePromotion();
  board.cancelPromotion();
}

/* --------------------------------------------------------------------------
   Game actions
   -------------------------------------------------------------------------- */

async function withBusy(loader, { successTitle, successDescription = "", closeDialogAfter = null, autoOrient = false } = {}) {
  if (app.busy) return null;
  app.busy = true;
  const startButton = $("btn-start-game");
  if (startButton) startButton.disabled = true;
  let applied = false;
  try {
    const state = await loader();
    app.busy = false;
    if (state) {
      applyState(state, { autoOrient });
      applied = true;
    }
    if (closeDialogAfter) closeDialog(closeDialogAfter);
    if (successTitle) toast({ title: successTitle, description: successDescription, kind: "success" });
    return state;
  } catch (error) {
    app.busy = false;
    toast({ title: t("toast.action_failed"), description: composeError(error), kind: "error", duration: 6000 });
    return null;
  } finally {
    app.busy = false;
    if (startButton) startButton.disabled = false;
    if (!applied && app.game) renderAll();
    flushQueuedRoomRefresh();
  }
}

const ELO_BANDS = [
  [800, "newgame.elo_beginner"],
  [1200, "newgame.elo_casual"],
  [1600, "newgame.elo_club"],
  [2000, "newgame.elo_advanced"],
  [2400, "newgame.elo_master"],
  [2800, "newgame.elo_grandmaster"],
  [4000, "newgame.elo_maximum"],
];

function eloLabel(elo) {
  const band = ELO_BANDS.find(([limit]) => Number(elo) < limit);
  return t(band ? band[1] : "newgame.elo_maximum");
}

/** Clock presets pick the matching bot pace; the pills stay clickable after. */
const PACE_BY_TIME_CONTROL = {
  "1+0": "bullet",
  "2+1": "bullet",
  "3+0": "blitz",
  "3+2": "blitz",
  "5+0": "blitz",
  "10+0": "rapid",
  "15+10": "rapid",
};

function openNewGame(mode = null) {
  if (!refs.newGameDialog) return;
  const game = app.game;
  const current = game && (game.mode === "stockfish" || game.mode === "online") ? game.mode : "pass_play";
  const target = mode || current;
  app.newMode = target;

  const whiteInput = $("new-white-name");
  const blackInput = $("new-black-name");
  const humanInput = $("new-human-name");
  if (whiteInput && blackInput) {
    const white = game && game.mode === "pass_play" ? game.players.white.name : t("player.white_default");
    const black = game && game.mode === "pass_play" ? game.players.black.name : t("player.black_default");
    whiteInput.value = white;
    blackInput.value = black;
  }
  if (humanInput) {
    const color = game && game.mode === "stockfish" ? game.engine?.player_color : null;
    humanInput.value = color && game.players[color] ? game.players[color].name : t("player.opponent_label");
  }
  app.newColor = game && game.mode === "stockfish" ? game.engine?.player_color || "white" : "white";
  app.newElo = game && game.mode === "stockfish" ? game.engine?.bot_elo || 1400 : 1400;
  app.newPace =
    game && game.mode === "stockfish" ? game.engine?.bot_pace || "blitz" : "blitz";
  const clocks = game && game.clocks;
  if (clocks && clocks.enabled && clocks.label) app.newTimeControl = clocks.label;

  syncNewGameForm();
  openDialog(refs.newGameDialog);
  // Phones/tablets: focusing a text field here pops the on-screen keyboard before the user taps it.
  if (window.matchMedia("(pointer: coarse)").matches || window.innerWidth <= 767) return;
  requestAnimationFrame(() => {
    const input =
      app.newMode === "online"
        ? $("new-room-code")
        : app.newMode === "stockfish"
          ? humanInput
          : whiteInput;
    input?.focus();
    input?.select?.();
  });
}

function syncNewGameForm() {
  const stockfish = app.newMode === "stockfish";
  const online = app.newMode === "online";
  for (const button of document.querySelectorAll("[data-new-mode]")) {
    const selected = button.dataset.newMode === app.newMode;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  const passFields = $("new-pass-fields");
  const engineFields = $("new-stockfish-fields");
  const onlineFields = $("new-online-fields");
  if (passFields) passFields.hidden = app.newMode !== "pass_play";
  if (engineFields) engineFields.hidden = !stockfish;
  if (onlineFields) onlineFields.hidden = !online;

  for (const button of document.querySelectorAll("#new-time-control [data-time-control]")) {
    const selected = button.dataset.timeControl === app.newTimeControl;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }
  const timeReadout = $("new-time-control-label");
  if (timeReadout) {
    timeReadout.textContent =
      app.newTimeControl === "unlimited" ? t("newgame.time_unlimited") : app.newTimeControl;
  }

  for (const button of document.querySelectorAll("#new-color [data-color]")) {
    const selected = button.dataset.color === app.newColor;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }

  for (const button of document.querySelectorAll("#new-pace [data-pace]")) {
    const selected = button.dataset.pace === app.newPace;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-pressed", String(selected));
  }

  const slider = $("new-elo");
  if (slider) {
    slider.value = String(app.newElo);
    const percentage = ((Number(app.newElo) - 400) / (3000 - 400)) * 100;
    slider.style.setProperty("--fill", `${Math.max(0, Math.min(100, percentage))}%`);
  }
  const value = $("new-elo-value");
  if (value) value.textContent = String(app.newElo);
  const label = $("new-elo-label");
  if (label) label.textContent = eloLabel(app.newElo);
  for (const button of document.querySelectorAll("#new-elo-presets [data-elo]")) {
    button.classList.toggle("is-active", Number(button.dataset.elo) === Number(app.newElo));
  }
  const note = $("new-elo-note");
  if (note) {
    note.textContent =
      Number(app.newElo) >= 3000
        ? t("newgame.elo_full")
        : Number(app.newElo) < 1320
          ? t("newgame.elo_low")
          : t("newgame.elo_calibrated");
  }
  const modeNote = $("new-game-mode-note");
  if (modeNote) {
    modeNote.textContent = online
      ? t("newgame.note_friend")
      : stockfish
        ? t("newgame.note_stockfish")
        : t("newgame.note_pass");
  }
  const warning = $("new-engine-warning");
  if (warning) warning.hidden = !stockfish || !isEngineOffline(app.engine);
  const start = $("btn-start-game");
  if (start) {
    start.textContent = online
      ? t("newgame.create_room")
      : stockfish
        ? t("newgame.start_engine")
        : t("newgame.start");
  }
}

async function startNewGame(event) {
  event.preventDefault();
  if (app.busy) return;
  const mode = app.newMode;
  if (mode === "online") {
    const timeControl = app.newTimeControl === "unlimited" ? null : app.newTimeControl;
    const state = await withBusy(() => call("create_room", { time_control: timeControl }), {
      closeDialogAfter: refs.newGameDialog,
      autoOrient: true,
    });
    if (!state) return;
    clearUrlParams("game", "room");
    tabs.setActive("moves");
    if (!app.pollTimer) startEnginePolling();
    pollSoon(80);
    window.dispatchEvent(new CustomEvent("arychess:newgame"));
    return;
  }
  let options;
  if (mode === "stockfish") {
    const human = ($("new-human-name")?.value || "").trim() || "Player";
    options = {
      player_color: app.newColor,
      bot_elo: Number(app.newElo),
      bot_pace: app.newPace,
      human_name: human,
    };
  } else {
    const white = ($("new-white-name")?.value || "").trim() || "White";
    const black = ($("new-black-name")?.value || "").trim() || "Black";
    options = { white_name: white, black_name: black };
  }
  options.time_control = app.newTimeControl === "unlimited" ? null : app.newTimeControl;

  const state = await withBusy(() => call("new_game", mode, options), {
    closeDialogAfter: refs.newGameDialog,
    autoOrient: true,
  });
  if (!state) return;
  clearUrlParams("game", "room");

  if (mode === "stockfish") {
    const color = translateColor(state.orientation);
    const paceKey = `newgame.pace_${String(state.engine.bot_pace || "blitz").toLowerCase()}`;
    const pace = t(paceKey) === paceKey ? titleCase(state.engine.bot_pace || "blitz") : t(paceKey);
    toast({
      title: t("toast.engine_match_title"),
      description: t("toast.engine_match_copy", { color, elo: state.engine.bot_elo, pace }),
      kind: "success",
    });
    if (isEngineOffline(app.engine)) {
      toast({
        title: t("toast.stockfish_offline_title"),
        description:
          app.engineMode === "client_wasm"
            ? t("toast.stockfish_offline_wasm")
            : t("toast.stockfish_offline_native"),
        kind: "warning",
        duration: 7000,
      });
    }
  } else {
    toast({
      title: t("toast.new_table_title"),
      description: t("toast.new_table_copy", {
        white: state.players.white.name,
        black: state.players.black.name,
      }),
      kind: "success",
    });
  }
  tabs.setActive("moves");
  await pushAnalysisOptions();
  if (!app.pollTimer) startEnginePolling();
  pollSoon(80);
  window.dispatchEvent(new CustomEvent("arychess:newgame"));
}

async function resetGame() {
  if (!app.game || app.busy) return;
  const confirmed = await askConfirm(refs.confirmDialog, {
    eyebrow: t("confirm.default_title"),
    title: t("confirm.reset_title"),
    copy: t("confirm.reset_copy"),
    acceptLabel: t("common.reset_btn"),
  });
  if (!confirmed) return;
  const reset = await withBusy(() => call("reset_game"), {
    successTitle: t("toast.table_reset_title"),
    successDescription: t("toast.table_reset_copy"),
  });
  if (reset) tabs.setActive("moves");
}

function extractRoomCode(input) {
  const raw = String(input || "").trim();
  const match = raw.match(/[?&]room=([a-z0-9_-]+)/i);
  if (match) return match[1].toLowerCase();
  return raw.toLowerCase();
}

async function joinRoom(code) {
  const roomCode = extractRoomCode(code);
  if (!roomCode) {
    toast({ title: t("newgame.join_empty_title"), description: t("newgame.join_empty_copy"), kind: "warning" });
    return null;
  }
  if (app.busy) return null;
  const state = await withBusy(() => call("join_room", roomCode), {
    closeDialogAfter: refs.newGameDialog,
    autoOrient: true,
    successTitle: t("room.joined_title", { code: roomCode.toUpperCase() }),
    successDescription: t("room.status_active"),
  });
  if (state) {
    clearUrlParams("game");
    if (requestedRoomId() && requestedRoomId() !== state.room?.room_id) {
      clearUrlParams("room");
    }
    tabs.setActive("moves");
    if (state.room && state.room.spectator) {
      toast({
        title: t("toast.spectating_title"),
        description: t("toast.spectating_copy"),
        kind: "info",
        duration: 6000,
      });
    }
    if (!app.pollTimer) startEnginePolling();
    pollSoon(60);
    window.dispatchEvent(new CustomEvent("arychess:newgame"));
  }
  return state;
}

async function rematchRoom() {
  if (!app.game || app.busy) return;
  const state = await withBusy(() => call("rematch_room"), {
    autoOrient: true,
    successTitle: t("toast.rematch_title"),
    successDescription: t("toast.rematch_copy"),
  });
  if (state) {
    tabs.setActive("moves");
    pollSoon(60);
  }
}

async function resignGame() {
  if (!app.game || app.busy) return;
  const previous = app.game;
  const confirmed = await askConfirm(refs.confirmDialog, {
    eyebrow: t("toolbar.resign"),
    title: t("confirm.resign_title"),
    copy: t("confirm.resign_copy"),
    acceptLabel: t("common.resign_btn"),
  });
  if (!confirmed) return;
  const state = await withBusy(() => call("resign_game"), {});
  if (state) {
    sound.play("game_over");
    announceOutcome(previous, state);
  }
}

async function drawAction(action) {
  if (!app.game || app.busy) return;
  const previous = app.game;
  const state = await withBusy(() => call("offer_or_accept_draw", action), {});
  if (!state) return;
  if (action === "offer") {
    toast({ title: t("toast.draw_offered_title"), description: t("toast.draw_offered_copy"), kind: "info" });
  } else if (action === "decline") {
    toast({ title: t("toast.draw_declined_title"), description: t("toast.draw_declined_copy"), kind: "info" });
  } else {
    announceOutcome(previous, state);
  }
}

function composeError(error) {
  const details = detailLines(error);
  const base = translateErrorMessage(errorMessage(error));
  return details ? `${base} ${details}` : base;
}

/* --------------------------------------------------------------------------
   Chrome
   -------------------------------------------------------------------------- */

function flipBoard() {
  if (!app.game) return;
  app.orientation = app.orientation === "white" ? "black" : "white";
  renderAll();
}

function applyBoardTheme(name) {
  const theme = THEMES.includes(name) ? name : "jade";
  document.documentElement.dataset.boardTheme = theme;
  for (const button of document.querySelectorAll("[data-board-theme]")) {
    button.setAttribute("aria-pressed", String(button.dataset.boardTheme === theme));
  }
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch (error) {
    console.warn("Could not save the board theme", error);
  }
  return theme;
}

function storedBoardTheme() {
  try {
    return localStorage.getItem(THEME_KEY) || localStorage.getItem("chessMaster.boardTheme") || "jade";
  } catch {
    return "jade";
  }
}

async function toggleEval() {
  app.evalVisible = !app.evalVisible;
  document.body.classList.toggle("eval-hidden", !app.evalVisible);
  const button = document.querySelector('[data-action="eval"]');
  if (button) button.setAttribute("aria-pressed", String(app.evalVisible));
  syncSettingsVisuals();
  renderEval(app.game);
  syncArrows();
  await pushAnalysisOptions();
  scheduleClientAnalysis();
  pollSoon(60);
}

function syncSoundButton() {
  const button = document.querySelector('[data-action="sound"]');
  if (button) {
    button.setAttribute("aria-pressed", String(!sound.muted));
    const use = button.querySelector("use");
    if (use) use.setAttribute("href", sound.muted ? "#i-volume-off" : "#i-volume");
    const label = button.querySelector("span");
    if (label) label.textContent = sound.muted ? t("toolbar.muted") : t("toolbar.sound");
  }
  syncSettingsVisuals();
}

function toggleSound() {
  sound.toggle();
  syncSoundButton();
  if (!sound.muted) sound.play("move");
}

async function toggleArrows() {
  app.arrowsEnabled = !app.arrowsEnabled;
  const button = document.querySelector('[data-action="arrows"]');
  if (button) button.setAttribute("aria-pressed", String(app.arrowsEnabled));
  syncSettingsVisuals();
  syncArrows();
  if (app.arrowsEnabled && isEngineOffline(app.engine)) {
    toast({
      title: t("toast.stockfish_offline_title"),
      description: t("toast.arrows_offline_copy"),
      kind: "warning",
    });
  }
  await pushAnalysisOptions();
  scheduleClientAnalysis();
  pollSoon(60);
}

async function pushAnalysisOptions() {
  if (!shouldPollServerEngine()) return;
  try {
    const result = await call("set_analysis_options", {
      enabled: app.engineMode === "server_native" && Boolean(app.evalVisible || app.arrowsEnabled),
      arrows: app.engineMode === "server_native" && Boolean(app.arrowsEnabled),
    });
    if (result && app.game) {
      if (result.engine) app.game.engine = result.engine;
      if (app.engineMode === "server_native") {
        if (result.evaluation) app.game.evaluation = result.evaluation;
        app.engine = result.engine || app.engine;
        app.evaluation = result.evaluation || app.evaluation;
      }
      renderAll();
    }
  } catch (error) {
    console.warn("Could not update analysis options", error);
  }
}

function pollSoon(delay = 80) {
  if (!shouldPollServerEngine()) return;
  window.setTimeout(() => pollEngine(), delay);
}

async function pollEngine() {
  if (!app.game || app.pollBusy || app.busy || app.navigating || app.pendingPromotion) return;
  // Engine Setup no longer pauses polling: bot moves and room updates keep arriving.
  if (refs.newGameDialog?.open || refs.confirmDialog?.open) return;
  app.pollBusy = true;
  try {
    const result = await call("engine_poll");
    if (!result || !result.state) return;
    const state = result.state;
    if (state.status?.state === "in_progress") app.clockZeroKey = "";
    const fingerprint = stateFingerprint(state);
    if (fingerprint !== app.stateFingerprint && shouldApplyPolledState(app.game, state, app)) {
      const previous = app.game;
      applyState(state);
      if (result.moved) {
        sound.move(state.last_move, state.status);
        window.dispatchEvent(new CustomEvent("arychess:enginemove", { detail: result.moved }));
      } else if (
        previous &&
        state.game_id === previous.game_id &&
        state.total_plies > previous.total_plies &&
        state.last_move
      ) {
        sound.move(state.last_move, state.status);
      }
      announceOutcome(previous, state);
      if (state.engine && state.engine.status === "error" && (!previous || !previous.engine || previous.engine.status !== "error")) {
        toast({
          title: "Stockfish stopped",
          description: state.engine.message || "Open Engine setup to choose another binary.",
          kind: "error",
          duration: 7000,
        });
      }
    } else if (app.game) {
      // Same position, fresher clocks: re-anchor without a full re-render.
      app.game.clocks = state.clocks || app.game.clocks;
      anchorClock(app.game);
      renderClocks(app.game, app.orientation, refs.players);
    }
  } catch (error) {
    console.warn("Engine poll failed", error);
  } finally {
    app.pollBusy = false;
  }
}

const ENGINE_POLL_ACTIVE_MS = 240;
const ENGINE_POLL_IDLE_MS = 1000;

/** SSE pushes an immediate poll on change, so an idle HTTP tab can poll slowly. */
function enginePollDelay() {
  const reviewRunning = ["queued", "running"].includes(app.game?.review?.status);
  const idle =
    app.bridgeMode === "http" &&
    Boolean(app.eventStreamOff) &&
    !app.game?.engine?.thinking &&
    !reviewRunning;
  return idle ? ENGINE_POLL_IDLE_MS : ENGINE_POLL_ACTIVE_MS;
}

function scheduleEnginePoll() {
  if (!shouldPollServerEngine()) {
    stopEnginePolling();
    return;
  }
  window.clearTimeout(app.pollTimer);
  app.pollTimer = window.setTimeout(async () => {
    await pollEngine();
    scheduleEnginePoll();
  }, enginePollDelay());
}

function startEnginePolling() {
  if (!shouldPollServerEngine() || app.pollTimer) return;
  scheduleEnginePoll();
  pollEngine();
}

function stopEnginePolling() {
  if (app.pollTimer) {
    window.clearTimeout(app.pollTimer);
    app.pollTimer = null;
  }
}

let roomRefreshQueued = false;

function flushQueuedRoomRefresh() {
  if (!roomRefreshQueued) return;
  roomRefreshQueued = false;
  window.setTimeout(() => refreshRoomState(), 40);
}

async function refreshRoomState() {
  if (!app.game || app.pendingPromotion) return;
  if (app.roomRefreshBusy || app.busy || app.navigating) {
    roomRefreshQueued = true;
    return;
  }
  app.roomRefreshBusy = true;
  try {
    const state = await call("get_game_state");
    if (!state) return;
    if (state.status?.state === "in_progress") app.clockZeroKey = "";
    const fingerprint = stateFingerprint(state);
    if (fingerprint !== app.stateFingerprint && shouldApplyPolledState(app.game, state, app)) {
      const previous = app.game;
      applyState(state);
      if (
        previous &&
        state.game_id === previous.game_id &&
        state.total_plies > previous.total_plies &&
        state.last_move
      ) {
        sound.move(state.last_move, state.status);
      }
      announceOutcome(previous, state);
    } else if (app.game) {
      app.game.clocks = state.clocks || app.game.clocks;
      anchorClock(app.game);
      renderClocks(app.game, app.orientation, refs.players);
    }
  } catch (error) {
    console.warn("Room refresh failed", error);
  } finally {
    app.roomRefreshBusy = false;
    if (roomRefreshQueued) {
      roomRefreshQueued = false;
      window.setTimeout(() => refreshRoomState(), 40);
    }
  }
}

function syncRoomSocket(game) {
  if (!usesRoomWebSocket()) return;
  const nextRoomId = game?.room?.room_id ? String(game.room.room_id) : "";
  if (nextRoomId === app.roomSocketId) return;
  if (app.roomSocketOff) {
    app.roomSocketOff();
    app.roomSocketOff = null;
  }
  app.roomSocketId = nextRoomId;
  if (!nextRoomId) return;
  app.roomSocketOff = subscribeRoom(nextRoomId, () => {
    refreshRoomState();
  });
}

/** Push stream in legacy HTTP mode: poll at once when the server says state moved. */
function startEventStream() {
  if (usesRoomWebSocket() || app.eventStreamOff) return;
  if (app.apiInfo?.capabilities?.sse_events === false) return;
  app.eventStreamOff = subscribeEvents(() => pollSoon(20), {
    onExpired: async () => {
      app.eventStreamOff = null;
      window.clearTimeout(app.pollTimer);
      app.pollTimer = null;
      try {
        const state = await call("get_game_state");
        if (state) applyState(state);
      } catch (error) {
        console.warn("Could not refresh expired session", error);
      }
      toast({
        title: "Session refreshed",
        description: "Your inactive table expired on the server and was reset.",
        kind: "info",
        duration: 6000,
      });
    },
  });
}

/** 100 ms local interpolation; when the active clock reaches zero, settle at once. */
function startClockTicker() {
  if (app.clockTimer) return;
  app.clockTimer = window.setInterval(() => {
    const game = app.game;
    const clocks = game && game.clocks;
    if (!clocks || !clocks.enabled) return;
    renderClocks(game, app.orientation, refs.players);
    if (!clocks.running || game.status.state !== "in_progress") return;
    if (remainingClock(clocks.active_color) > 0) return;
    const key = `${game.game_id}:${game.revision}:${game.ply}`;
    const now = Date.now();
    if (app.clockZeroKey === key && now - (app.clockZeroCheckedAt || 0) < 250) return;
    app.clockZeroKey = key;
    app.clockZeroCheckedAt = now;
    if (shouldPollServerEngine()) {
      pollEngine();
    } else {
      refreshRoomState();
    }
  }, 100);
}

function scrollToInspectorOnMobile() {
  if (window.matchMedia("(max-width: 1279px)").matches) {
    document.querySelector(".inspector")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function openImport() {
  tabs.setActive("import");
  scrollToInspectorOnMobile();
  requestAnimationFrame(() => panel?.textarea?.focus());
}

function renderEngineStatusCard() {
  const engine = app.engine;
  if (!refs.engineStatusCard) return;
  const client = engine?.mode === "client_wasm";
  const name = (client ? engine.engine : engine?.name) || "Stockfish";
  const offline = isEngineOffline(engine);
  const ready = Boolean(engine && engine.available && engine.status === "ready");
  refs.engineStatusCard.classList.toggle("is-warning", offline);
  refs.engineStatusCard.classList.toggle("is-ready", ready);
  if (refs.engineStatusDot) {
    refs.engineStatusDot.classList.remove("is-online", "is-pending", "is-error");
    refs.engineStatusDot.classList.add(offline ? "is-error" : ready ? "is-online" : "is-pending");
  }
  if (refs.engineStatusTitle) {
    refs.engineStatusTitle.textContent = offline
      ? engine?.status === "error"
        ? t("settings.engine_failed_start")
        : client
          ? t("settings.engine_browser_unavail")
          : t("settings.engine_sf_not_found")
      : ready
        ? client
          ? t("settings.engine_wasm_ready")
          : t("settings.engine_ready_named", { name })
        : client
          ? t("settings.engine_wasm_loading")
          : t("settings.engine_starting_named", { name });
  }
  if (refs.engineStatusCopy) {
    refs.engineStatusCopy.textContent = offline
      ? engine?.message || engine?.note || (client ? t("settings.engine_reload_retry") : t("settings.engine_choose_exe"))
      : client
        ? t("settings.engine_copy")
        : engine?.path || t("settings.engine_one_thread");
  }
  if (refs.engineStatusBadge) {
    refs.engineStatusBadge.textContent = offline
      ? t("settings.engine_badge_missing")
      : ready
        ? t("settings.engine_badge_ready")
        : t("settings.engine_badge_starting");
    refs.engineStatusBadge.dataset.tone = offline ? "error" : ready ? "success" : "info";
  }
}

function openSettingsDialog() {
  if (!refs.settingsDialog) return;
  const input = $("engine-path-input");
  if (input) input.value = app.engine?.path || "";
  const select = $("engine-mode-select");
  if (select) select.value = app.engineMode;
  applyPublicWebChrome();
  syncSettingsVisuals();
  renderEngineStatusCard();
  openDialog(refs.settingsDialog);
  requestAnimationFrame(() => {
    const activeLangBtn = document.querySelector("[data-set-lang].is-active");
    activeLangBtn?.focus();
  });
}

async function configureEngine(event) {
  event?.preventDefault();
  const input = $("engine-path-input");
  if (!input || app.busy) return;
  const mode = $("engine-mode-select")?.value;
  if (mode && mode !== app.engineMode) setEngineMode(mode);
  if (app.engineMode === "client_wasm") {
    toast({
      title: t("toast.engine_browser_title"),
      description: t("toast.engine_browser_copy"),
      kind: "success",
      duration: 5000,
    });
    return;
  }
  const path = input.value.trim();
  app.busy = true;
  const save = $("btn-engine-save");
  if (save) save.disabled = true;
  let rendered = false;
  try {
    const result = await call("configure_engine_path", path || null);
    app.engine = result.engine || app.engine;
    app.evaluation = result.evaluation || app.evaluation;
    if (app.game) {
      app.game.engine = app.engine;
      app.game.evaluation = app.evaluation;
    }
    app.busy = false;
    renderAll();
    rendered = true;
    renderEngineStatusCard();
    if (app.engine?.available) {
      toast({
        title: t("toast.engine_connected"),
        description: `${app.engine.name || "Stockfish"} · ${t("settings.engine_badge_ready")}${app.engine.path ? ` · ${app.engine.path}` : ""}`,
        kind: "success",
        duration: 6000,
      });
      pollSoon(80);
    } else {
      toast({
        title: t("toast.engine_not_found"),
        description: app.engine?.message || t("settings.engine_choose_exe"),
        kind: "error",
        duration: 7000,
      });
    }
  } catch (error) {
    app.busy = false;
    toast({ title: t("toast.engine_failed"), description: composeError(error), kind: "error" });
  } finally {
    app.busy = false;
    if (save) save.disabled = false;
    if (!rendered && app.game) renderAll();
    flushQueuedRoomRefresh();
  }
}

function autoDetectEngine() {
  const input = $("engine-path-input");
  if (input) input.value = "";
  if (app.engineMode !== "server_native") setEngineMode("server_native");
  configureEngine();
}

/* --------------------------------------------------------------------------
   Wiring
   -------------------------------------------------------------------------- */

function wireShell() {
  tabs = new TabController({
    tablist: document.querySelector(".inspector-tabs"),
    ink: $("tab-ink"),
    onChange: (name) => {
      app.activeTab = name;
      if (name === "editor") editorPanel?.setActive(true);
      else if (editorPanel?.isActive()) editorPanel.deactivate();
      if (name !== "review") reviewPanel?.exitRetry();
      if (name === "import") panel?.refreshExport();
      if (name === "history") historyPanel?.refresh();
      if (name === "scout") scoutPanel?.refresh({ silent: true });
      if (name === "training") trainingExplorer?.refresh();
      if (name === "moves") explorer?.refreshIfDirty();
      renderReviewCta(app.game);
    },
  });

  board = new BoardController(refs.board, {
    onMove: (uci) => {
      if (reviewPanel?.isRetrying()) return reviewPanel.handleRetryMove(uci);
      return playMove(uci);
    },
    onPromotion: (pending) => showPromotion(pending),
    loadingElement: refs.boardLoading,
  });

  panel = new ImportPanel({
    onBeforeExport: () => ensureServerPlySynced(),
    onGameChanged: (state) => {
      clearUrlParams("game", "room");
      applyState(state);
    },
    onTabRequested: (name) => tabs.setActive(name),
  });

  editorPanel = new EditorPanel({
    onChange: () => renderAll(),
    onLaunch: (payload) => launchEditorPosition(payload),
    onFlip: () => flipBoard(),
    onStartDrill: (drillId) => startDrill(drillId),
  });

  refs.board.addEventListener("click", (event) => {
    if (!editorPanel?.isActive() || app.activeTab !== "editor") return;
    const square = board?.squareAt(event.clientX, event.clientY);
    if (square) editorPanel.handleSquare(square);
  });

  explorer = new OpeningExplorer({
    onPlay: (uci) => playMove(uci),
    onStudyLine: (pgn, label) => studyOpeningLine(pgn, label),
    onHoverArrow: (arrow) => board?.setArrows([{ ...arrow, brush: "alternative" }]),
    onClearArrow: () => syncArrows(),
  });

  trainingExplorer = new OpeningExplorer({
    standalone: true,
    ids: {
      card: "training-opening-card",
      body: "training-opening-body",
      eco: "training-opening-eco",
      name: "training-opening-name",
      variation: "training-opening-variation",
      continuations: "training-opening-continuations",
      empty: "training-opening-empty",
      form: "training-opening-search-form",
      input: "training-opening-search-input",
      results: "training-opening-results",
      reset: "training-opening-reset",
      back: "training-opening-back",
      lineText: "training-line-text",
    },
    onStudyLine: (pgn, label) => studyOpeningLine(pgn, label, { stay: true }),
    onHoverArrow: (arrow) => board?.setArrows([{ ...arrow, brush: "alternative" }]),
    onClearArrow: () => syncArrows(),
  });

  for (const button of document.querySelectorAll("[data-training-tab]")) {
    button.addEventListener("click", () => {
      const pane = button.dataset.trainingTab;
      for (const item of document.querySelectorAll("[data-training-tab]")) {
        const selected = item === button;
        item.classList.toggle("is-active", selected);
        item.setAttribute("aria-pressed", String(selected));
      }
      const openingsPane = document.getElementById("training-pane-openings");
      const endgamePane = document.getElementById("training-pane-endgame");
      if (openingsPane) openingsPane.hidden = pane !== "openings";
      if (endgamePane) endgamePane.hidden = pane !== "endgame";
      if (pane === "openings") trainingExplorer?.refresh();
    });
  }

  reviewPanel = new ReviewPanel({
    onBeforeExport: () => ensureServerPlySynced(),
    wasm: clientEngine(),
    isClientEngine: () => app.engineMode === "client_wasm",
    onNavigate: (ply) => navigateTo(ply),
    onPreview: (preview) => {
      const previous = app.preview;
      app.preview = preview;
      renderAll();
      if (preview && (!previous || previous.index !== preview.index)) sound.play("move");
    },
    onSceneChange: () => {
      applyReviewScene();
      renderReviewCta(app.game);
      if (reviewPanel?.report && scoutPanel?.activePlayerKey) {
        scoutPanel.refreshActiveMonitor();
      }
    },
    onRetryChange: () => renderAll(),
  });

  scoutPanel = new ScoutPanel({
    wasm: clientEngine(),
    confirmDialog: refs.confirmDialog,
    isClientEngine: () => app.engineMode === "client_wasm",
    onOpen: (state, { review } = {}) => {
      clearUrlParams("game", "room");
      applyState(state, { autoOrient: false });
      if (state.preferred_orientation === "white" || state.preferred_orientation === "black") {
        app.orientation = state.preferred_orientation;
        renderAll();
      }
      if (review) {
        tabs.setActive("review");
        if (!state.restored_review) reviewPanel?.focusOrStart();
      } else {
        tabs.setActive("moves");
      }
    },
  });

  historyPanel = new HistoryPanel({
    isPublicWeb: () => isPublicWebMode(),
    onOpen: (state, { review } = {}) => {
      clearUrlParams("game", "room");
      applyState(state, { autoOrient: true });
      if (review) {
        tabs.setActive("review");
        if (!state.restored_review) reviewPanel?.focusOrStart();
      } else {
        tabs.setActive("moves");
      }
    },
  });

  refs.newGameButton?.addEventListener("click", () => openNewGame());
  for (const button of document.querySelectorAll("[data-new-game]")) {
    button.addEventListener("click", () => openNewGame());
  }
  for (const button of document.querySelectorAll("[data-theme-toggle]")) {
    button.addEventListener("click", toggleUiTheme);
  }
  for (const button of document.querySelectorAll("[data-theme-mode]")) {
    button.addEventListener("click", () => applyUiTheme(button.dataset.themeMode));
  }
  darkMedia.addEventListener("change", () => {
    if (storedUiTheme() === "system") applyUiTheme("system", { persist: false });
  });
  applyUiTheme(storedUiTheme(), { persist: false });
  wireDrawer();
  refs.settingsButton?.addEventListener("click", openSettingsDialog);
  refs.reviewCtaButton?.addEventListener("click", () => {
    tabs.setActive("review");
    reviewPanel?.focusOrStart();
  });
  $("new-game-form")?.addEventListener("submit", startNewGame);
  $("btn-join-room")?.addEventListener("click", () => {
    joinRoom($("new-room-code")?.value || "");
  });
  $("new-room-code")?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    joinRoom(event.target.value || "");
  });
  refs.waitingCloseButton?.addEventListener("click", () => {
    dismissedWaitingRoom = app.game?.room?.room_id || null;
    renderRoom(app.game);
  });
  refs.copyRoomButton?.addEventListener("click", async () => {
    const roomId = app.game?.room?.room_id;
    if (!roomId) return;
    const copied = await copyText(shareRoomUrl(roomId));
    toast({
      title: copied ? t("toast.invite_copied") : t("toast.invite_link_title"),
      description: copied ? t("toast.invite_copy") : shareRoomUrl(roomId),
      kind: copied ? "success" : "info",
      duration: 6000,
    });
  });
  refs.rematchRoomButton?.addEventListener("click", rematchRoom);
  refs.acceptDrawButton?.addEventListener("click", () => drawAction("accept"));
  refs.declineDrawButton?.addEventListener("click", () => drawAction("decline"));
  $("engine-form")?.addEventListener("submit", configureEngine);
  $("btn-engine-auto")?.addEventListener("click", autoDetectEngine);
  $("settings-sound-toggle")?.addEventListener("click", toggleSound);
  $("settings-eval-toggle")?.addEventListener("click", toggleEval);
  $("settings-arrows-toggle")?.addEventListener("click", toggleArrows);
  for (const button of document.querySelectorAll("[data-set-lang]")) {
    button.addEventListener("click", () => applyLanguage(button.dataset.setLang));
  }

  for (const closer of document.querySelectorAll("[data-close-dialog]")) {
    closer.addEventListener("click", () => closeDialog(closer.closest("dialog")));
  }
  for (const dialog of [refs.newGameDialog, refs.settingsDialog]) {
    dialog?.addEventListener("click", (event) => {
      if (event.target === dialog) closeDialog(dialog);
    });
  }

  for (const button of document.querySelectorAll("[data-new-mode]")) {
    button.addEventListener("click", () => {
      app.newMode = button.dataset.newMode;
      syncNewGameForm();
    });
  }
  for (const button of document.querySelectorAll("#new-time-control [data-time-control]")) {
    button.addEventListener("click", () => {
      app.newTimeControl = button.dataset.timeControl;
      app.newPace = PACE_BY_TIME_CONTROL[app.newTimeControl] || app.newPace;
      syncNewGameForm();
    });
  }
  for (const button of document.querySelectorAll("#new-pace [data-pace]")) {
    button.addEventListener("click", () => {
      app.newPace = button.dataset.pace;
      syncNewGameForm();
    });
  }
  for (const button of document.querySelectorAll("#new-color [data-color]")) {
    button.addEventListener("click", () => {
      app.newColor = button.dataset.color;
      syncNewGameForm();
    });
  }
  $("new-elo")?.addEventListener("input", (event) => {
    app.newElo = Number(event.target.value);
    syncNewGameForm();
  });
  for (const button of document.querySelectorAll("#new-elo-presets [data-elo]")) {
    button.addEventListener("click", () => {
      app.newElo = Number(button.dataset.elo);
      syncNewGameForm();
    });
  }

  for (const button of document.querySelectorAll("[data-open-tab]")) {
    button.addEventListener("click", () => {
      tabs.setActive(button.dataset.openTab);
      scrollToInspectorOnMobile();
    });
  }


  for (const button of document.querySelectorAll("[data-mode]")) {
    button.addEventListener("click", () => openNewGame(button.dataset.mode));
  }

  refs.moves.list?.addEventListener("click", (event) => {
    const cell = event.target.closest(".move-cell");
    if (cell && cell.dataset.ply) navigateTo(Number(cell.dataset.ply));
  });

  for (const button of document.querySelectorAll("[data-nav]")) {
    button.addEventListener("click", () => {
      const action = button.dataset.nav;
      if (action === "first") navigateTo(0);
      if (action === "prev") navigateBy(-1);
      if (action === "next") navigateBy(1);
      if (action === "last") navigateTo(app.game?.total_plies ?? 0);
    });
  }

  document.querySelectorAll("[data-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.action;
      if (action === "flip") flipBoard();
      if (action === "reset") resetGame();
      if (action === "draw") drawAction("offer");
      if (action === "resign") resignGame();
      if (action === "eval") toggleEval();
      if (action === "arrows") toggleArrows();
      if (action === "sound") toggleSound();
    });
  });

  applyBoardTheme(storedBoardTheme());
  for (const button of document.querySelectorAll("[data-board-theme]")) {
    button.addEventListener("click", () => applyBoardTheme(button.dataset.boardTheme));
  }

  refs.promotionOptions?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-promotion]");
    if (button) choosePromotion(button.dataset.promotion);
  });
  $("promotion-cancel")?.addEventListener("click", cancelPromotion);

  $("btn-boot-retry")?.addEventListener("click", () => {
    if (refs.bootError) refs.bootError.hidden = true;
    bootstrap();
  });

  document.addEventListener("keydown", onKeyboard);

  document.body.classList.toggle("eval-hidden", !app.evalVisible);
  syncSoundButton();
  syncSettingsVisuals();
  applyTranslations(document);
  const unlockAudio = () => sound.unlock();
  document.addEventListener("pointerdown", unlockAudio, { once: true });
  document.addEventListener("keydown", unlockAudio, { once: true });

  window.aryChess = {
    setArrows: (shapes) => board.setArrows(shapes),
    clearArrows: () => board.clearArrows(),
    getArrows: () => board.autoShapes,
    getState: () => app.game,
    getEvaluation: () => app.evaluation,
    getEngine: () => app.engine,
    pollEngine,
    setAnalysisOptions: (options) => call("set_analysis_options", options),
    configureEngine: (path) => call("configure_engine_path", path),
    startGameReview: (preset, options) => call("start_game_review", preset, options),
    cancelGameReview: () => call("cancel_game_review"),
    getGameReview: (full) => call("get_game_review", full),
    getReviewPanel: () => reviewPanel,
    getReviewReport: () => reviewPanel?.report || null,
    jumpKeyMoment: (direction = 1) => reviewPanel?.jumpKeyMoment(direction),
    showFollowUp: () => reviewPanel?.startPreview(),
    clearFollowUp: () => reviewPanel?.clearPreview(),
    getPreview: () => reviewPanel?.previewState() || null,
    getBoardScene: () => reviewPanel?.boardScene(app.game, app.orientation, app.preview) || null,
    isRetrying: () => reviewPanel?.isRetrying() || false,
    startRetry: () => reviewPanel?.startRetry(),
    exitRetry: () => reviewPanel?.exitRetry(),
    retryMove: (uci) => reviewPanel?.handleRetryMove(uci),
    showRetryHint: () => reviewPanel?.hint(),
    showRetrySolution: () => reviewPanel?.showSolution(),
    getRetryState: () => reviewPanel?.retryState() || null,
    getHistoryPanel: () => historyPanel,
    getScoutPanel: () => scoutPanel,
    getOpeningExplorer: () => explorer,
    getTrainingExplorer: () => trainingExplorer,
    getOpeningData: () => explorer?.data || null,
    getEditorPanel: () => editorPanel,
    getDrills: () => editorPanel?.drills || [],
    startDrill: (drillId) => call("start_drill", drillId),
    createRoom: (options) => call("create_room", options),
    joinRoom,
    rematchRoom,
    resignGame,
    drawAction,
    launchEditorPosition,
    searchOpenings: (query, ecoPrefix, limit) => call("search_openings", query, ecoPrefix, limit),
    studyOpeningLine,
    setBoardTheme: (name) => applyBoardTheme(name),
    setUiTheme: (mode) => applyUiTheme(mode),
    toggleUiTheme,
    getUiTheme: () => ({ mode: storedUiTheme(), resolved: resolvedUiTheme(storedUiTheme()) }),
    openDrawer: () => setDrawerOpen(true),
    closeDrawer,
    getHistoryData: () => historyPanel?.data || null,
    refreshHistory: () => historyPanel?.refresh({ silent: true }),
    listHistory: (limit, offset, mode, query) =>
      call("list_archived_games", limit, offset, mode, query),
    loadArchived: (gameId) => call("load_archived_game", gameId),
    toggleEval,
    toggleArrows,
    startGame: async (mode, options) => {
      const state = await call("new_game", mode, options);
      applyState(state, { autoOrient: true });
      await pushAnalysisOptions();
      pollSoon(40);
      return state;
    },
    playMove,
    flip: flipBoard,
    setLang: applyLanguage,
    getLang,
    openSettings: openSettingsDialog,
    bridge: () => ({ mode: app.bridgeMode, info: app.apiInfo }),
  };
}

function onKeyboard(event) {
  if (event.defaultPrevented) return;

  if (event.key === "Escape" && document.body.classList.contains("drawer-open")) {
    event.preventDefault();
    closeDrawer();
    return;
  }

  if (event.key === "Escape" && reviewPanel?.hasPreview()) {
    event.preventDefault();
    reviewPanel.clearPreview();
    return;
  }

  if (event.key === "Escape" && app.pendingPromotion) {
    event.preventDefault();
    cancelPromotion();
    return;
  }

  if (document.querySelector("dialog[open]")) return;
  if (event.key === "Escape" && refs.waitingOverlay && !refs.waitingOverlay.hidden) {
    event.preventDefault();
    dismissedWaitingRoom = app.game?.room?.room_id || null;
    renderRoom(app.game);
    return;
  }
  const target = event.target;
  if (target && target.closest && target.closest("input, textarea, select, [contenteditable='true']")) return;
  if (event.ctrlKey || event.metaKey || event.altKey) return;

  if (event.key === "Escape" && reviewPanel?.isRetrying()) {
    event.preventDefault();
    reviewPanel.exitRetry();
    return;
  }

  if (event.key === "Escape" && (app.activeTab === "import" || app.activeTab === "history" || app.activeTab === "scout" || app.activeTab === "training" || app.activeTab === "editor")) {
    event.preventDefault();
    tabs.setActive("moves");
    return;
  }

  const keyMoment = event.key === "k" || event.key === "K" || event.key === " ";
  if (keyMoment && !reviewPanel?.isRetrying() && app.activeTab === "review" && reviewPanel?.report) {
    if (event.key === " " && target?.closest?.("button, a, [role='button']")) return;
    event.preventDefault();
    reviewPanel.jumpKeyMoment(event.shiftKey ? -1 : 1);
    return;
  }

  if ((event.key === "r" || event.key === "R") && app.activeTab === "review" && reviewPanel?.report) {
    event.preventDefault();
    if (reviewPanel.isRetrying()) reviewPanel.exitRetry();
    else reviewPanel.startRetry();
    return;
  }

  if (event.key === "h" || event.key === "H") {
    event.preventDefault();
    tabs.setActive("history");
    return;
  }

  if (event.key === "t" || event.key === "T") {
    event.preventDefault();
    tabs.setActive("training");
    return;
  }

  if (event.key === "b" || event.key === "B") {
    event.preventDefault();
    tabs.setActive("editor");
    return;
  }

  switch (event.key) {
    case "ArrowLeft":
      event.preventDefault();
      navigateBy(-1);
      break;
    case "ArrowRight":
      event.preventDefault();
      navigateBy(1);
      break;
    case "Home":
      event.preventDefault();
      navigateTo(0);
      break;
    case "End":
      event.preventDefault();
      navigateTo(app.game?.total_plies ?? 0);
      break;
    case "f":
    case "F":
      event.preventDefault();
      flipBoard();
      break;
    case "e":
    case "E":
      event.preventDefault();
      toggleEval();
      break;
    case "i":
    case "I":
      event.preventDefault();
      openImport();
      break;
    case "a":
    case "A":
      event.preventDefault();
      toggleArrows();
      break;
    case "m":
    case "M":
      event.preventDefault();
      toggleSound();
      break;
    default:
      break;
  }
}

/* --------------------------------------------------------------------------
   Boot
   -------------------------------------------------------------------------- */

async function bootstrap() {
  if (booting) return;
  booting = true;
  bridgeStatus("pending");
  try {
    app.bridgeMode = await connect();
    const [info, state, samples, drills] = await Promise.all([
      call("get_api_info"),
      call("get_game_state"),
      call("get_samples"),
      call("get_drills"),
    ]);

    app.apiInfo = info;
    app.samples = samples && Array.isArray(samples.samples) ? samples.samples : [];
    app.bridgeMode = app.bridgeMode || (window.pywebview ? "native" : "http");
    const publicWeb = isPublicWebMode();
    app.engineMode = publicWeb
      ? "client_wasm"
      : storedEngineMode() || (app.bridgeMode === "native" ? "server_native" : "client_wasm");
    applyPublicWebChrome();

    if (panel) panel.setSamples(app.samples);
    editorPanel?.setDrills(drills && Array.isArray(drills.drills) ? drills.drills : []);
    if (app.engineMode === "client_wasm") {
      clientEngine().start().catch((error) => console.warn("Browser engine unavailable", error));
    }
    if (state) applyState(state);
    if (!publicWeb && app.engineMode === "server_native" && state?.engine?.status === "missing") {
      setEngineMode("client_wasm");
    }
    const sharedGame = requestedGameId();
    if (sharedGame) await openSharedGame(sharedGame);
    const sharedRoom = requestedRoomId();
    if (sharedRoom) await joinRoom(sharedRoom);
    bridgeStatus("ready", info);
    if (shouldPollServerEngine()) {
      await pushAnalysisOptions();
      startEnginePolling();
    }
    if (!usesRoomWebSocket() && app.apiInfo?.capabilities?.sse_events !== false) {
      startEventStream();
    }
    startClockTicker();

    if (refs.bootError) refs.bootError.hidden = true;
    document.body.classList.add("is-ready");
    if (refs.boardLoading) refs.boardLoading.hidden = true;
  } catch (error) {
    console.error("AryChess failed to boot", error);
    bridgeStatus("error");
    if (refs.bootError) refs.bootError.hidden = false;
    if (refs.bootErrorMessage) {
      refs.bootErrorMessage.textContent =
        error && error.name === "BridgeUnavailableError"
          ? error.message
          : `The interface loaded, but the game could not be read. ${composeError(error)}`;
    }
  } finally {
    booting = false;
  }
}

wireShell();
document.body.classList.add("is-ready");
bootstrap();
