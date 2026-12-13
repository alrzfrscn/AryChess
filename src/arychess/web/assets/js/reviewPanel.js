/** Game Review dashboard: advantage curve, coach, PV sandbox, player summaries
 * and the classification matrix. All chess facts arrive in the report payload,
 * so this module never needs an engine call to step through a line. */

import { bridgeMode, call, errorMessage, shareGameUrl } from "./api.js";
import { t, translateClassification, translateCoachExplanation, translateColor, translateErrorMessage, translatePhase } from "./i18n.js";
import { Chess } from "../vendor/chess.js/chess.js";
import { sound } from "./sound.js";
import { playerAvatarText } from "./state.js";
import { copyText, el, svgEl, toast } from "./ui.js";

const PRESET_DEPTH = { fast: 10, standard: 14, deep: 16 };

const CLASS_META = {
  brilliant: { label: "Brilliant", symbol: "!!", order: 0 },
  great: { label: "Great", symbol: "!", order: 1 },
  best: { label: "Best", symbol: "★", order: 2 },
  excellent: { label: "Excellent", symbol: "✓", order: 3 },
  good: { label: "Good", symbol: "○", order: 4 },
  book: { label: "Book", symbol: "▤", order: 5 },
  inaccuracy: { label: "Inaccuracy", symbol: "?!", order: 6 },
  mistake: { label: "Mistake", symbol: "?", order: 7 },
  miss: { label: "Miss", symbol: "✕", order: 8 },
  blunder: { label: "Blunder", symbol: "??", order: 9 },
};

const CLASS_ORDER = Object.keys(CLASS_META).sort(
  (a, b) => CLASS_META[a].order - CLASS_META[b].order,
);

const KEY_MOMENT_CLASSES = new Set([
  "brilliant",
  "great",
  "inaccuracy",
  "mistake",
  "miss",
  "blunder",
]);

const RETRY_CLASSES = new Set(["inaccuracy", "mistake", "miss", "blunder"]);

const PHASE_LABEL = {
  queued: "Queued",
  scan: "Scanning positions",
  confirm: "Confirming Brilliant / Great",
  aggregate: "Scoring the game",
  complete: "Complete",
  cancelled: "Cancelled",
  failed: "Failed",
};

const CHART = { width: 320, height: 140, padL: 10, padR: 10, padT: 12, padB: 18 };

function number(value, digits = 1) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric.toFixed(digits) : null;
}

function percent(value, digits = 1) {
  const numeric = number(value, digits);
  return numeric === null ? "—" : `${numeric}%`;
}

/** White-POV evaluation in the compact Chess.com form. */
function formatEval(cp, mate) {
  if (mate !== null && mate !== undefined) {
    const value = Number(mate);
    if (Number.isFinite(value)) {
      if (value === 0) return Number(cp) > 0 ? "+#" : "-#";
      return `${value > 0 ? "+" : "-"}M${Math.abs(value)}`;
    }
  }
  if (cp === null || cp === undefined) return "—";
  const numeric = Number(cp) / 100;
  if (!Number.isFinite(numeric)) return "—";
  return `${numeric > 0 ? "+" : ""}${numeric.toFixed(1)}`;
}

function phaseLabel(phase) {
  const key = `review.phase_${String(phase || "").toLowerCase()}`;
  const value = t(key);
  return value === key ? PHASE_LABEL[phase] || t("review.phase_running") : value;
}

function tierLabel(tier) {
  return translateClassification(tier) || CLASS_META[tier]?.label || tier || "";
}

function evalTransition(move) {
  if (!move) return "—";
  if (move.is_book) return tierLabel("book");
  const before = formatEval(move.eval_before, move.mate_before);
  const after = formatEval(move.eval_after, move.mate_after);
  if (before === "—" && after === "—") return "—";
  return `${before} → ${after}`;
}

function moveLabel(move) {
  if (!move) return "Start";
  return `${move.move_number}${move.color === "white" ? "." : "…"} ${move.san || move.uci}`;
}

function sameUci(left, right) {
  return String(left || "").toLowerCase() === String(right || "").toLowerCase();
}

/** Apply a UCI move to a FEN, returning the attempt descriptor or null. */
function applyUci(fen, uci, promotion = null) {
  const text = String(uci || "");
  if (text.length < 4) return null;
  try {
    const chess = new Chess(fen);
    const move = chess.move({
      from: text.slice(0, 2),
      to: text.slice(2, 4),
      promotion: promotion || text.slice(4, 5) || undefined,
    });
    if (!move) return null;
    return {
      uci: `${move.from}${move.to}${move.promotion || ""}`,
      san: move.san,
      from: move.from,
      to: move.to,
      fen: chess.fen(),
    };
  } catch {
    return null;
  }
}

/** Win probability for the side that owns the move. */
function moverWin(winWhite, color) {
  const value = Number(winWhite);
  if (!Number.isFinite(value)) return null;
  return color === "black" ? 100 - value : value;
}

function bookGlyph() {
  const node = svgEl("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
  node.append(
    svgEl("path", { d: "M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5Z" }),
    svgEl("path", { d: "M4 5.5v15A2.5 2.5 0 0 0 6.5 23H20" }),
  );
  return node;
}

function gameLineKey(game) {
  if (!game) return "";
  return `${game.game_id || ""}|${game.start_fen || ""}|${(game.moves || []).map((m) => m.uci).join(",")}`;
}

export class ReviewPanel {
  constructor({ onNavigate, onPreview, onSceneChange, onRetryChange, onBeforeExport, wasm = null, isClientEngine = () => false } = {}) {
    this.onBeforeExport = onBeforeExport || null;
    this.onNavigate = onNavigate || (() => {});
    this.onPreview = onPreview || (() => {});
    this.onSceneChange = onSceneChange || (() => {});
    this.onRetryChange = onRetryChange || (() => {});
    this.wasm = wasm;
    this.isClientEngine = isClientEngine;
    this.clientActive = false;
    this.clientCancelled = false;
    this.clientRunId = 0;
    this.game = null;
    this.gameId = null;
    this.lineKey = "";
    this.preset = "standard";
    this.review = null;
    this.report = null;
    this.loadedSignature = null;
    this.failedSignature = null;
    this.loadingReport = false;
    this.busy = false;
    this.lastKey = "";
    this.filter = null;
    this.currentMove = null;
    this.preview = null;
    this.retry = null;
    this.playTimer = null;

    this.refs = {
      chip: document.getElementById("review-state-chip"),
      hero: document.getElementById("review-hero"),
      dashboard: document.getElementById("review-dashboard"),
      heroTitle: document.getElementById("review-hero-title"),
      heroCopy: document.getElementById("review-hero-copy"),
      presets: [
        document.getElementById("review-presets"),
        document.getElementById("review-presets-compact"),
      ].filter(Boolean),
      run: document.getElementById("btn-run-review"),
      runLabel: document.getElementById("review-run-label"),
      cancel: document.getElementById("btn-cancel-review"),
      reviewAgain: document.getElementById("btn-review-again"),
      exportCard: document.getElementById("btn-export-card"),
      share: document.getElementById("btn-share-link"),
      progress: document.getElementById("review-progress"),
      progressPhase: document.getElementById("review-progress-phase"),
      progressCount: document.getElementById("review-progress-count"),
      progressFill: document.getElementById("review-progress-fill"),
      model: document.getElementById("review-model-label"),
      dashboardPreset: document.getElementById("review-dashboard-preset"),
      dashboardSub: document.getElementById("review-dashboard-sub"),
      chart: document.getElementById("review-chart"),
      chartWrap: document.getElementById("review-chart-wrap"),
      chartTooltip: document.getElementById("review-chart-tooltip"),
      chartPly: document.getElementById("review-chart-ply"),
      chartEval: document.getElementById("review-chart-eval"),
      coach: document.getElementById("review-coach"),
      coachNumber: document.getElementById("coach-number"),
      coachSan: document.getElementById("coach-san"),
      coachPill: document.getElementById("coach-pill"),
      coachForced: document.getElementById("coach-forced"),
      coachAccuracy: document.getElementById("coach-accuracy"),
      coachEval: document.getElementById("coach-eval"),
      coachBody: document.getElementById("coach-body"),
      coachBest: document.getElementById("coach-best"),
      showFollowup: document.getElementById("btn-show-followup"),
      retryButton: document.getElementById("btn-retry-mistake"),
      retryPanel: document.getElementById("retry-panel"),
      retryPrompt: document.getElementById("retry-prompt"),
      retryFeedback: document.getElementById("retry-feedback"),
      retryHint: document.getElementById("btn-retry-hint"),
      retrySolution: document.getElementById("btn-retry-solution"),
      retryTryBest: document.getElementById("btn-retry-trybest"),
      retryContinue: document.getElementById("btn-retry-continue"),
      retryCancel: document.getElementById("btn-retry-cancel"),
      pvControls: document.getElementById("pv-controls"),
      pvBanner: document.getElementById("pv-banner"),
      pvProgress: document.getElementById("pv-progress"),
      pvPlay: document.getElementById("pv-play"),
      prevKey: document.getElementById("btn-prev-key"),
      nextKey: document.getElementById("btn-next-key"),
      keyCount: document.getElementById("keymoment-count"),
      players: document.getElementById("review-players"),
      matrix: document.getElementById("review-matrix"),
      moves: document.getElementById("review-moves"),
      moveList: document.getElementById("review-move-list"),
      filter: document.getElementById("review-move-filter"),
      filterLabel: document.getElementById("review-filter-label"),
      filterClear: document.getElementById("review-filter-clear"),
      opening: document.getElementById("review-opening"),
      openingEco: document.getElementById("review-opening-eco"),
      openingName: document.getElementById("review-opening-name"),
      openingMeta: document.getElementById("review-opening-meta"),
      note: document.getElementById("review-note"),
      noteCopy: document.getElementById("review-note-copy"),
    };

    this.wire();
    this.renderPreset();
  }

  wire() {
    for (const container of this.refs.presets) {
      container.addEventListener("click", (event) => {
        const button = event.target.closest("[data-review-preset]");
        if (!button || this.isRunning()) return;
        this.preset = button.dataset.reviewPreset;
        this.renderPreset();
      });
    }
    this.refs.run?.addEventListener("click", () => this.start());
    this.refs.cancel?.addEventListener("click", () => this.cancel());
    this.refs.reviewAgain?.addEventListener("click", () => this.start());
    this.refs.exportCard?.addEventListener("click", () => this.exportCard());
    this.refs.share?.addEventListener("click", () => this.shareGame());
    this.refs.moveList?.addEventListener("click", (event) => {
      const row = event.target.closest("[data-review-ply]");
      if (!row) return;
      this.onNavigate(Number(row.dataset.reviewPly));
    });
    this.refs.showFollowup?.addEventListener("click", () => this.startPreview());
    this.refs.retryButton?.addEventListener("click", () => this.startRetry());
    this.refs.retryHint?.addEventListener("click", () => this.hint());
    this.refs.retrySolution?.addEventListener("click", () => this.showSolution());
    this.refs.retryTryBest?.addEventListener("click", () => this.retryAgain());
    this.refs.retryContinue?.addEventListener("click", () => this.continueReview());
    this.refs.retryCancel?.addEventListener("click", () => this.exitRetry());
    this.refs.pvControls?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-pv]");
      if (!button) return;
      const action = button.dataset.pv;
      if (action === "prev") this.stepPreview(-1);
      if (action === "next") this.stepPreview(1);
      if (action === "play") this.togglePlayback();
      if (action === "exit") this.clearPreview();
    });
    this.refs.prevKey?.addEventListener("click", () => this.jumpKeyMoment(-1));
    this.refs.nextKey?.addEventListener("click", () => this.jumpKeyMoment(1));
    this.refs.matrix?.addEventListener("click", (event) => this.handleMatrix(event));
    this.refs.matrix?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const row = event.target.closest(".matrix-row");
      if (!row) return;
      event.preventDefault();
      this.handleMatrix(event, row);
    });
    this.refs.filterClear?.addEventListener("click", () => this.setFilter(null));
  }

  isRunning() {
    return Boolean(this.review && ["queued", "running"].includes(this.review.status));
  }

  hasPreview() {
    return Boolean(this.preview);
  }

  setGame(game) {
    const nextLineKey = gameLineKey(game);
    const changed = this.gameId !== (game?.game_id || null) || this.lineKey !== nextLineKey;
    const plyChanged = Boolean(this.game && game && this.game.ply !== game.ply);
    this.game = game;
    this.gameId = game?.game_id || null;
    this.lineKey = nextLineKey;
    if (changed && this.clientActive) {
      this.clientCancelled = true;
      this.clientActive = false;
      this.wasm?.stop();
    }
    if (changed) {
      this.resetLocal();
    } else if (this.preview && plyChanged) {
      // Main move-list navigation always leaves the temporary PV sandbox.
      this.stopPlayback();
      this.preview = null;
    }
    if (this.retry && (changed || plyChanged)) this.clearRetryLocal();
    if (this.refs.run) {
      this.refs.run.disabled = this.busy || this.isRunning() || !game || !game.total_plies;
    }
  }

  resetLocal() {
    this.stopPlayback();
    this.clearRetryLocal();
    this.review = null;
    this.report = null;
    this.loadedSignature = null;
    this.failedSignature = null;
    this.lastKey = "";
    this.filter = null;
    this.currentMove = null;
    this.preview = null;
  }

  clearRetryLocal() {
    if (this.retry?.timer) window.clearTimeout(this.retry.timer);
    this.retry = null;
  }

  update(review) {
    // Local WASM progress owns the panel until it hands the report to Python.
    if (this.clientActive) return;
    this.review = review || null;
    const key = [
      this.gameId,
      this.game?.ply,
      this.preview?.index,
      this.preview?.playing,
      this.report ? "report" : "",
      review?.signature,
      review?.status,
      review?.progress?.done,
      review?.progress?.total,
      review?.progress?.phase,
      this.retry?.phase,
      this.retry?.hint,
      review?.summary ? JSON.stringify(review.summary) : "",
    ].join("|");
    if (key !== this.lastKey) {
      this.lastKey = key;
      this.render();
    }
    if (
      review?.status === "complete" &&
      review.signature !== this.loadedSignature &&
      review.signature !== this.failedSignature &&
      !this.loadingReport
    ) {
      this.loadReport(review.signature);
    }
  }

  setClientReview(review) {
    this.review = review;
    this.lastKey = "";
    this.render();
  }

  refreshLocale() {
    this.render();
    if (this.report) this.renderDashboard();
  }

  renderPreset() {
    for (const button of document.querySelectorAll("[data-review-preset]")) {
      const active = button.dataset.reviewPreset === this.preset;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
      button.disabled = this.isRunning();
    }
    if (this.refs.model) {
      const depth = PRESET_DEPTH[this.preset] || 14;
      const confirm = Math.min(depth + 2, 18);
      const engine = this.isClientEngine() ? `${t("review.browser_wasm_tag")} · ` : "";
      this.refs.model.textContent = t("review.model_line", { engine, depth, confirm });
    }
  }

  render() {
    const review = this.review;
    const status = review?.status || "idle";
    const running = status === "queued" || status === "running";
    const complete = status === "complete";
    const hasReport = Boolean(this.report);
    const progress = review?.progress || { done: 0, total: 0, percent: 0, phase: status };
    const pct = Math.max(0, Math.min(100, Number(progress.percent) || 0));

    if (this.refs.hero) this.refs.hero.hidden = hasReport;
    if (this.refs.dashboard) this.refs.dashboard.hidden = !hasReport;
    if (this.refs.run) {
      this.refs.run.disabled = this.busy || running || !this.game?.total_plies;
    }
    if (this.refs.cancel) this.refs.cancel.hidden = !running;
    if (this.refs.runLabel) {
      this.refs.runLabel.textContent = running
        ? t("review.btn_reviewing")
        : complete
          ? t("review.rerun_btn")
          : status === "failed"
            ? t("review.btn_retry_review")
            : t("review.start_btn");
    }
    this.renderPreset();

    if (this.refs.chip) {
      this.refs.chip.textContent = running
        ? t("review.chip_reviewing")
        : complete
          ? t("review.chip_complete")
          : status === "cancelled"
            ? t("review.chip_cancelled")
            : status === "failed"
              ? t("review.chip_failed")
              : t("moves.explorer_ready");
      this.refs.chip.classList.toggle("panel-chip-warm", running || complete);
      this.refs.chip.classList.toggle("is-error", status === "failed");
    }

    if (this.refs.progress) this.refs.progress.hidden = !running;
    if (this.refs.progressPhase) {
      this.refs.progressPhase.textContent = phaseLabel(progress.phase);
    }
    if (this.refs.progressCount) {
      this.refs.progressCount.textContent = `${progress.done || 0} / ${progress.total || 0}`;
    }
    if (this.refs.progressFill) this.refs.progressFill.style.width = `${pct}%`;

    if (this.refs.heroTitle) {
      this.refs.heroTitle.textContent = running
        ? t("review.hero_running_title")
        : complete
          ? t("review.hero_complete_title")
          : status === "cancelled"
            ? t("review.hero_cancelled_title")
            : status === "failed"
              ? t("review.hero_failed_title")
              : t("review.title");
    }
    if (this.refs.heroCopy) {
      const client = this.isClientEngine();
      this.refs.heroCopy.textContent = running
        ? client
          ? t("review.hero_running_client")
          : t("review.hero_running_server")
        : complete
          ? t("review.hero_complete_copy")
          : status === "cancelled"
            ? t("review.hero_cancelled_copy")
            : status === "failed"
              ? translateErrorMessage(review?.error) || t("review.hero_failed_copy")
              : client
                ? t("review.hero_idle_client")
                : t("review.hero_idle_server");
    }

    if (hasReport) {
      this.renderDashboard();
    } else {
      this.currentMove = null;
      this.renderNote(status, review, progress);
    }
  }

  renderDashboard() {
    const report = this.report;
    if (!report) return;
    const presetKey = `review.preset_${String(report.preset || this.preset || "standard").toLowerCase()}`;
    const presetName = t(presetKey) === presetKey ? report.preset_label || "Standard" : t(presetKey);
    if (this.refs.dashboardPreset) {
      this.refs.dashboardPreset.textContent = `${presetName} · ${t("review.preset_depth", { depth: report.engine?.depth || 14 })}${report.engine?.self_reported === true || report.engine?.source === "client_wasm" ? ` · ${t("review.self_reported")}` : ""}`;
    }
    if (this.refs.dashboardSub) {
      const keyCount = report.key_moments?.length || 0;
      const keyUnit = keyCount === 1 ? t("review.key_unit_one") : t("review.key_unit_other");
      this.refs.dashboardSub.textContent = t("review.dashboard_sub", {
        plies: report.totals?.plies || 0,
        keys: keyCount,
        keyUnit,
        confirmed: report.totals?.confirmed_positions || 0,
      });
    }
    this.renderOpening(report.opening);
    this.renderChart();
    this.renderCoach();
    this.renderKeyMoments();
    this.renderPlayers();
    this.renderMatrix();
    this.renderFilter();
    this.renderMoves();
    this.renderPreviewUI();
    this.renderNote("complete", this.review, report.progress);
  }

  /* --------------------------------------------------------------------
     Advantage chart
     -------------------------------------------------------------------- */

  renderChart() {
    const chart = this.refs.chart;
    const points = this.report?.eval_chart?.points || [];
    if (!chart) return;
    chart.replaceChildren();
    if (points.length < 2) {
      if (this.refs.chartPly) this.refs.chartPly.textContent = t("review.no_curve");
      if (this.refs.chartEval) this.refs.chartEval.textContent = "—";
      return;
    }

    const { width, height, padL, padR, padT, padB } = CHART;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const midY = padT + plotH / 2;
    const total = points.length - 1;
    const x = (index) => padL + (total ? (index / total) * plotW : plotW / 2);
    const y = (win) => padT + (1 - Math.max(0, Math.min(100, Number(win))) / 100) * plotH;

    const defs = svgEl("defs");
    for (const [id, top] of [
      ["review-chart-top", 0],
      ["review-chart-bottom", 1],
    ]) {
      const clip = svgEl("clipPath", { id });
      clip.append(
        svgEl("rect", {
          x: 0,
          y: top ? midY : padT,
          width,
          height: plotH / 2,
        }),
      );
      defs.append(clip);
    }
    chart.append(defs);

    for (const value of [0, 25, 50, 75, 100]) {
      chart.append(
        svgEl("line", {
          x1: padL,
          x2: padL + plotW,
          y1: y(value),
          y2: y(value),
          class: value === 50 ? "review-chart-mid" : "review-chart-grid",
        }),
      );
    }

    const curve = points
      .map((point, index) => `${index ? "L" : "M"}${x(index).toFixed(2)},${y(point.win_prob_white).toFixed(2)}`)
      .join(" ");
    const band = `${curve} L${x(total).toFixed(2)},${midY.toFixed(2)} L${x(0).toFixed(2)},${midY.toFixed(2)} Z`;

    const whiteArea = svgEl("path", {
      d: band,
      class: "review-chart-area-white",
      "clip-path": "url(#review-chart-top)",
    });
    const blackArea = svgEl("path", {
      d: band,
      class: "review-chart-area-black",
      "clip-path": "url(#review-chart-bottom)",
    });
    chart.append(whiteArea, blackArea);
    chart.append(svgEl("path", { d: curve, class: "review-chart-line" }));

    points.forEach((point, index) => {
      if (!KEY_MOMENT_CLASSES.has(point.classification)) return;
      const dot = svgEl("circle", {
        cx: x(index),
        cy: y(point.win_prob_white),
        r: 3.6,
        class: `review-chart-dot review-class-${point.classification}`,
      });
      const title = svgEl("title");
      title.textContent = `${moveLabel(point)} · ${formatEval(point.eval_cp, point.mate)} · ${CLASS_META[point.classification]?.label || point.classification}`;
      dot.append(title);
      chart.append(dot);
    });

    const currentIndex = Math.max(0, Math.min(total, Number(this.game?.ply) || 0));
    const currentPoint = points[currentIndex] || points[0];
    const currentX = x(currentIndex);
    chart.append(
      svgEl("line", {
        x1: currentX,
        x2: currentX,
        y1: padT,
        y2: padT + plotH,
        class: "review-chart-playhead",
      }),
      svgEl("circle", {
        cx: currentX,
        cy: y(currentPoint.win_prob_white),
        r: 3.2,
        class: "review-chart-playhead-dot",
      }),
    );

    // Transparent per-ply hit areas power hover tooltips and click-to-jump.
    // Each point owns half of the gap on either side, including both ends.
    for (let index = 0; index <= total; index += 1) {
      const left = index === 0 ? x(0) : (x(index - 1) + x(index)) / 2;
      const right = index === total ? x(total) : (x(index) + x(index + 1)) / 2;
      const hit = svgEl("rect", {
        x: left,
        y: padT,
        width: Math.max(1, right - left),
        height: plotH,
        class: "review-chart-hit",
        "data-ply": points[index].ply,
        "data-index": index,
      });
      chart.append(hit);
    }

    chart.onpointermove = (event) => {
      const hit = event.target.closest?.("rect[data-ply]");
      if (!hit) return;
      const index = Math.max(0, Math.min(total, Number(hit.dataset.index) || 0));
      this.showChartTooltip(points[index], x(index));
    };
    chart.onpointerleave = () => this.hideChartTooltip();
    chart.onclick = (event) => {
      const hit = event.target.closest?.("rect[data-ply]");
      if (!hit) return;
      this.hideChartTooltip();
      this.onNavigate(Number(hit.dataset.ply));
      this.revealCoach();
    };
    chart.onkeydown = (event) => {
      const ply = Number(this.game?.ply) || 0;
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        this.onNavigate(Math.max(0, ply - 1));
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        this.onNavigate(Math.min(total, ply + 1));
      } else if (event.key === "Home") {
        event.preventDefault();
        this.onNavigate(0);
      } else if (event.key === "End") {
        event.preventDefault();
        this.onNavigate(total);
      }
    };

    this.renderChartFoot(currentPoint);
  }

  showChartTooltip(point, x) {
    const tooltip = this.refs.chartTooltip;
    const wrap = this.refs.chartWrap;
    if (!tooltip || !wrap) return;
    const head = el("strong", "chart-tooltip-move", moveLabel(point));
    const meta = el(
      "span",
      "chart-tooltip-meta",
      `${formatEval(point.eval_cp, point.mate)} · ${point.classification ? CLASS_META[point.classification]?.label || point.classification : "Starting position"}`,
    );
    tooltip.replaceChildren(head, meta);
    tooltip.hidden = false;
    const rect = wrap.getBoundingClientRect();
    const ratio = CHART.width ? rect.width / CHART.width : 1;
    const left = Math.max(64, Math.min(rect.width - 64, x * ratio));
    tooltip.style.left = `${left}px`;
  }

  hideChartTooltip() {
    if (this.refs.chartTooltip) this.refs.chartTooltip.hidden = true;
  }

  renderChartFoot(point) {
    if (!point) return;
    const move = this.report?.moves?.find((item) => item.ply === point.ply);
    if (this.refs.chartPly) {
      this.refs.chartPly.textContent =
        point.ply === 0 ? "Starting position" : moveLabel(move || point);
    }
    if (this.refs.chartEval) {
      this.refs.chartEval.textContent = `${formatEval(point.eval_cp, point.mate)}${
        point.classification ? ` · ${CLASS_META[point.classification]?.label || point.classification}` : ""
      }`;
    }
  }

  /* --------------------------------------------------------------------
     Coach and PV sandbox
     -------------------------------------------------------------------- */

  renderCoach() {
    const coach = this.refs.coach;
    if (!coach) return;
    const ply = Number(this.game?.ply) || 0;
    coach.className = "review-coach";

    if (ply === 0) {
      this.currentMove = null;
      if (this.refs.coachNumber) this.refs.coachNumber.textContent = "—";
      if (this.refs.coachSan) this.refs.coachSan.textContent = t("status.initial_position");
      if (this.refs.coachPill) this.refs.coachPill.hidden = true;
      if (this.refs.coachForced) this.refs.coachForced.hidden = true;
      if (this.refs.coachAccuracy) this.refs.coachAccuracy.textContent = "—";
      if (this.refs.coachEval) {
        const point = this.report?.eval_chart?.points?.[0];
        this.refs.coachEval.textContent = point ? formatEval(point.eval_cp, point.mate) : "—";
      }
      if (this.refs.coachBody) {
        this.refs.coachBody.textContent = t("review.starting_point_body");
      }
      if (this.refs.coachBest) this.refs.coachBest.hidden = true;
      this.renderPreviewUI();
      this.renderRetryUI();
      return;
    }

    const move = this.report?.moves?.find((item) => item.ply === ply) || null;
    this.currentMove = move;
    if (!move) return;

    const meta = CLASS_META[move.classification] || { label: "Move", symbol: "•" };
    const labelText = tierLabel(move.classification) || meta.label;
    coach.classList.add(`review-class-${move.classification || "unknown"}`);
    if (this.refs.coachNumber) {
      this.refs.coachNumber.textContent = `${move.move_number}${move.color === "white" ? "." : "…"}`;
    }
    if (this.refs.coachSan) {
      this.refs.coachSan.textContent = `${move.san || move.uci}${move.symbol && !move.is_book ? move.symbol : ""}`;
    }
    if (this.refs.coachPill) {
      this.refs.coachPill.hidden = false;
      this.refs.coachPill.textContent = labelText;
      this.refs.coachPill.className = `coach-pill review-class-${move.classification || "unknown"}`;
    }
    if (this.refs.coachForced) this.refs.coachForced.hidden = !move.is_forced;
    if (this.refs.coachAccuracy) {
      this.refs.coachAccuracy.textContent = move.is_book
        ? t("review.coach_book_label")
        : move.accuracy === null || move.accuracy === undefined
          ? "—"
          : t("review.accuracy_pct", { acc: Math.round(Number(move.accuracy)) });
    }
    if (this.refs.coachEval) this.refs.coachEval.textContent = evalTransition(move);
    if (this.refs.coachBody) {
      this.refs.coachBody.textContent =
        translateCoachExplanation(move.explanation) ||
        (move.is_book ? t("review.coach_book_fallback") : t("review.coach_no_explanation"));
    }
    if (this.refs.coachBest) {
      const best = move.best_move;
      if (best && !best.is_played && !move.is_book) {
        this.refs.coachBest.hidden = false;
        this.refs.coachBest.textContent = t("review.best_was", {
          san: best.san,
          eval: formatEval(best.score_cp, best.mate),
        });
      } else {
        this.refs.coachBest.hidden = true;
      }
    }
    this.renderPreviewUI();
    this.renderRetryUI();
  }

  renderPreviewUI() {
    const followup = this.currentMove?.pv_followup;
    const canFollow = Boolean(followup?.moves?.length);
    if (this.refs.showFollowup) {
      this.refs.showFollowup.hidden = !canFollow || Boolean(this.preview) || Boolean(this.retry);
      this.refs.showFollowup.disabled = !canFollow;
    }
    if (this.refs.pvControls) this.refs.pvControls.hidden = !this.preview || Boolean(this.retry);

    if (this.retry) {
      if (this.refs.pvBanner) this.refs.pvBanner.hidden = true;
      return;
    }
    if (!this.preview) {
      if (this.refs.pvBanner) this.refs.pvBanner.hidden = true;
      this.refs.coach?.classList.remove("is-previewing");
      return;
    }

    const state = this.previewState();
    if (!state) return;
    this.refs.coach?.classList.add("is-previewing");
    if (this.refs.pvBanner) {
      this.refs.pvBanner.hidden = false;
      this.refs.pvBanner.textContent = state.banner;
    }
    if (this.refs.pvProgress) {
      this.refs.pvProgress.textContent = t("review.pv_step_of", { index: state.index, total: state.total });
    }
    const prev = this.refs.pvControls?.querySelector('[data-pv="prev"]');
    const next = this.refs.pvControls?.querySelector('[data-pv="next"]');
    if (prev) prev.disabled = state.index <= 0;
    if (next) next.disabled = state.index >= state.total;
    if (this.refs.pvPlay) {
      this.refs.pvPlay.textContent = this.preview.playing
        ? t("review.pv_pause")
        : state.index >= state.total
          ? t("review.pv_replay")
          : t("review.pv_play");
    }
  }

  previewState() {
    if (!this.preview) return null;
    const line = this.preview.line;
    const moves = line?.moves || [];
    const total = moves.length;
    const index = Math.max(0, Math.min(total, Number(this.preview.index) || 0));
    const move = index > 0 ? moves[index - 1] : null;
    return {
      active: true,
      basePly: Number(this.preview.basePly) || 0,
      index,
      total,
      fen: move ? move.fen_after : line.start_fen,
      lastMove: move ? { from: move.from, to: move.to } : null,
      move: move
        ? {
            from: move.from,
            to: move.to,
            san: move.san,
            uci: move.uci,
            color: move.color,
            move_number: move.move_number,
          }
        : null,
      banner: t("review.preview_banner", { index: Math.max(1, index), total }),
    };
  }

  startPreview() {
    const followup = this.currentMove?.pv_followup;
    if (!followup?.moves?.length || !this.currentMove) return;
    this.stopPlayback();
    this.preview = {
      index: 1,
      basePly: Number(this.currentMove.ply) || 0,
      line: followup,
      playing: false,
    };
    this.renderPreviewUI();
    this.onPreview(this.previewState());
  }

  setPreviewIndex(index) {
    if (!this.preview) return;
    const total = this.preview.line?.moves?.length || 0;
    this.preview.index = Math.max(0, Math.min(total, Number(index) || 0));
    this.renderPreviewUI();
    this.onPreview(this.previewState());
  }

  stepPreview(delta) {
    if (!this.preview) return;
    this.stopPlayback();
    this.setPreviewIndex(this.preview.index + delta);
  }

  togglePlayback() {
    if (!this.preview) return;
    if (this.preview.playing) {
      this.stopPlayback();
      this.renderPreviewUI();
      return;
    }
    const total = this.preview.line?.moves?.length || 0;
    if (this.preview.index >= total) this.preview.index = 0;
    this.preview.playing = true;
    this.renderPreviewUI();
    this.playTimer = window.setInterval(() => {
      if (!this.preview) return;
      if (this.preview.index >= total) {
        this.stopPlayback();
        this.renderPreviewUI();
        return;
      }
      this.setPreviewIndex(this.preview.index + 1);
    }, 850);
  }

  stopPlayback() {
    if (this.playTimer) window.clearInterval(this.playTimer);
    this.playTimer = null;
    if (this.preview) this.preview.playing = false;
  }

  clearPreview() {
    if (!this.preview && !this.playTimer) return;
    this.stopPlayback();
    this.preview = null;
    this.renderPreviewUI();
    this.onPreview(null);
  }

  /* --------------------------------------------------------------------
     Retry mistake sandbox
     -------------------------------------------------------------------- */

  moveAtPly(ply) {
    return this.report?.moves?.find((item) => item.ply === Number(ply)) || null;
  }

  canRetry(move) {
    const best = move?.best_move;
    return Boolean(
      move &&
        RETRY_CLASSES.has(move.classification) &&
        best?.from &&
        best?.to &&
        best?.uci &&
        !move.is_book &&
        !sameUci(best.uci, move.uci),
    );
  }

  isRetrying() {
    return Boolean(this.retry);
  }

  retryState() {
    if (!this.retry) return null;
    const board = this.boardState();
    return {
      ply: this.retry.ply,
      phase: this.retry.phase,
      fen: board?.fen || null,
      playable: Boolean(board?.playable),
      hint: Boolean(this.retry.hint),
      attempt: this.retry.attempt
        ? { uci: this.retry.attempt.uci, san: this.retry.attempt.san }
        : null,
      best: this.retry.move?.best_move
        ? {
            uci: this.retry.move.best_move.uci,
            san: this.retry.move.best_move.san,
            from: this.retry.move.best_move.from,
            to: this.retry.move.best_move.to,
          }
        : null,
    };
  }

  /** Board override consumed by app.js and board.js while the sandbox is open. */
  boardState() {
    if (!this.retry) return null;
    const retry = this.retry;
    const move = retry.move;
    let fen = move.fen_before;
    let lastMove = null;
    let playable = retry.phase === "awaiting";
    if (["correct", "alternative", "wrong", "solution"].includes(retry.phase)) {
      fen = retry.fen || move.fen_before;
      lastMove = retry.attempt
        ? { from: retry.attempt.from, to: retry.attempt.to }
        : null;
      playable = false;
    }
    return { fen, color: move.color, lastMove, playable };
  }

  startRetry() {
    if (!this.report) return false;
    const ply = Number(this.game?.ply) || 0;
    const move = this.moveAtPly(ply);
    if (!this.canRetry(move)) {
      toast({
        title: t("review.retry_none_title"),
        description: move?.is_book
          ? t("review.retry_book")
          : move?.best_move?.is_played
            ? t("review.retry_best")
            : t("review.retry_none"),
        kind: "info",
        duration: 2800,
      });
      return false;
    }
    this.stopPlayback();
    this.clearPreview();
    this.clearRetryLocal();
    this.retry = {
      ply: move.ply,
      move,
      phase: "awaiting",
      hint: false,
      attempt: null,
      fen: move.fen_before,
      timer: null,
    };
    this.renderRetryUI();
    this.renderPreviewUI();
    this.onRetryChange();
    this.revealCoach();
    return true;
  }

  exitRetry() {
    if (!this.retry) return false;
    this.clearRetryLocal();
    this.renderRetryUI();
    this.renderPreviewUI();
    this.onRetryChange();
    return true;
  }

  continueReview() {
    if (!this.retry) return false;
    const ply = this.retry.ply;
    this.exitRetry();
    // Key-moment navigation wraps; after the final moment resume on the next ply instead.
    const hasNextMoment = (this.report?.key_moments || []).some((moment) => moment.ply > ply);
    if (hasNextMoment && this.jumpKeyMoment(1)) return true;
    this.onNavigate(Math.min((Number(this.game?.total_plies) || 0), ply + 1));
    return true;
  }

  retryAgain() {
    if (!this.retry) return false;
    const move = this.retry.move;
    if (this.retry.timer) window.clearTimeout(this.retry.timer);
    this.retry = {
      ply: move.ply,
      move,
      phase: "awaiting",
      hint: false,
      attempt: null,
      fen: move.fen_before,
      timer: null,
    };
    this.renderRetryUI();
    this.onRetryChange();
    return true;
  }

  hint() {
    if (!this.retry || !["awaiting", "wrong"].includes(this.retry.phase)) return;
    this.retry.hint = true;
    this.renderRetryUI();
    this.onRetryChange();
  }

  showSolution() {
    if (!this.retry) return;
    const move = this.retry.move;
    const best = move.best_move;
    if (!best?.uci) return;
    const applied = applyUci(move.fen_before, best.uci);
    if (!applied) return;
    if (this.retry.timer) window.clearTimeout(this.retry.timer);
    this.retry.phase = "solution";
    this.retry.attempt = applied;
    this.retry.fen = applied.fen;
    this.retry.hint = true;
    sound.play("move");
    this.renderRetryUI();
    this.onRetryChange();
  }

  handleRetryMove(uci, promotion = null) {
    if (!this.retry || !["awaiting", "wrong"].includes(this.retry.phase)) return false;
    const retry = this.retry;
    const move = retry.move;
    const applied = applyUci(move.fen_before, uci, promotion);
    if (!applied) return false;
    if (retry.timer) {
      window.clearTimeout(retry.timer);
      retry.timer = null;
    }

    const best = move.best_move;
    if (best?.uci && sameUci(applied.uci, best.uci)) {
      retry.phase = "correct";
      retry.attempt = applied;
      retry.fen = applied.fen;
      sound.play("retry_correct");
      this.renderRetryUI();
      this.onRetryChange();
      return true;
    }

    const bestWin = moverWin(best?.win_prob_white, move.color);
    const alternative = (move.multi_pv || []).find(
      (line) =>
        Number(line.rank || 0) > 1 &&
        sameUci(line.uci, applied.uci) &&
        bestWin !== null &&
        moverWin(line.win_prob_white, move.color) !== null &&
        bestWin - moverWin(line.win_prob_white, move.color) < 2.0,
    );
    if (alternative) {
      retry.phase = "alternative";
      retry.attempt = applied;
      retry.fen = applied.fen;
      sound.play("retry_correct");
      this.renderRetryUI();
      this.onRetryChange();
      return true;
    }

    retry.phase = "wrong";
    retry.attempt = applied;
    retry.fen = applied.fen;
    sound.play("retry_wrong");
    this.renderRetryUI();
    this.onRetryChange();
    retry.timer = window.setTimeout(() => {
      if (!this.retry || this.retry !== retry || retry.phase !== "wrong") return;
      retry.timer = null;
      retry.phase = "awaiting";
      retry.attempt = null;
      retry.fen = move.fen_before;
      this.renderRetryUI();
      this.onRetryChange();
    }, 450);
    return true;
  }

  renderRetryUI() {
    const refs = this.refs;
    const retry = this.retry;
    refs.coach?.classList.toggle("is-retrying", Boolean(retry));
    if (refs.retryButton) {
      refs.retryButton.hidden =
        Boolean(retry) || Boolean(this.preview) || !this.canRetry(this.currentMove);
    }
    if (!refs.retryPanel) return;
    refs.retryPanel.hidden = !retry;
    if (!retry) {
      refs.retryPanel.classList.remove("is-correct", "is-wrong");
      return;
    }

    const move = retry.move;
    const best = move.best_move;
    const label = tierLabel(move.classification) || move.label || t("class.mistake");
    const side = translateColor(move.color === "black" ? "black" : "white");
    const attemptSan = retry.attempt?.san || "—";
    let prompt = "";
    let feedback = "";

    if (retry.phase === "correct") {
      prompt = t("review.retry_correct_prompt", { san: best?.san || "—" });
      feedback = t("review.retry_correct_feedback");
    } else if (retry.phase === "alternative") {
      prompt = t("review.retry_alt_prompt", { san: attemptSan, best: best?.san || "—" });
      feedback = t("review.retry_alt_feedback");
    } else if (retry.phase === "wrong") {
      prompt = t("review.retry_wrong_prompt", { san: attemptSan });
    } else if (retry.phase === "solution") {
      prompt = t("review.retry_solution_prompt", { san: best?.san || "—" });
      feedback = t("review.retry_solution_feedback");
    } else {
      prompt = t("review.retry_ask_prompt", { san: move.san, tier: label, color: side });
      feedback = retry.hint ? t("review.retry_hint_text", { square: best?.from || "" }) : "";
    }

    refs.retryPanel.classList.toggle(
      "is-correct",
      ["correct", "alternative", "solution"].includes(retry.phase),
    );
    refs.retryPanel.classList.toggle("is-wrong", retry.phase === "wrong");
    if (refs.retryPrompt) refs.retryPrompt.textContent = prompt;
    if (refs.retryFeedback) {
      refs.retryFeedback.hidden = !feedback;
      refs.retryFeedback.textContent = feedback;
    }

    const canTry = ["awaiting", "wrong"].includes(retry.phase);
    if (refs.retryHint) refs.retryHint.hidden = !canTry;
    if (refs.retrySolution) refs.retrySolution.hidden = !canTry;
    if (refs.retryTryBest) refs.retryTryBest.hidden = retry.phase !== "alternative";
    if (refs.retryContinue) {
      refs.retryContinue.hidden = !["correct", "alternative", "solution"].includes(retry.phase);
    }
    if (refs.retryCancel) refs.retryCancel.hidden = false;
  }

  revealCoach() {
    this.refs.coach?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  /* --------------------------------------------------------------------
     Key moments
     -------------------------------------------------------------------- */

  renderKeyMoments() {
    const moments = this.report?.key_moments || [];
    const ply = Number(this.game?.ply) || 0;
    const index = moments.findIndex((moment) => moment.ply === ply);
    if (this.refs.keyCount) {
      this.refs.keyCount.textContent = moments.length ? `${index >= 0 ? index + 1 : 0} / ${moments.length}` : "0 / 0";
    }
    if (this.refs.prevKey) this.refs.prevKey.disabled = moments.length === 0;
    if (this.refs.nextKey) this.refs.nextKey.disabled = moments.length === 0;
  }

  jumpKeyMoment(direction) {
    const moments = this.report?.key_moments || [];
    if (!moments.length) return false;
    const ply = Number(this.game?.ply) || 0;
    let target;
    if (direction > 0) {
      target = moments.find((moment) => moment.ply > ply) || moments[0];
    } else {
      target = [...moments].reverse().find((moment) => moment.ply < ply) || moments[moments.length - 1];
    }
    if (!target) return false;
    this.onNavigate(target.ply);
    this.revealCoach();
    return true;
  }

  /* --------------------------------------------------------------------
     Player summary
     -------------------------------------------------------------------- */

  renderPlayers() {
    const container = this.refs.players;
    if (!container) return;
    container.replaceChildren();
    const summary = this.report?.summary || {};
    const reportPlayers = this.report?.players || {};
    const gamePlayers = this.game?.players || {};
    const white = summary.white || {};
    const black = summary.black || {};
    const whiteAccuracy = Number(white.accuracy);
    const blackAccuracy = Number(black.accuracy);
    const leader =
      Number.isFinite(whiteAccuracy) && Number.isFinite(blackAccuracy)
        ? whiteAccuracy === blackAccuracy
          ? null
          : whiteAccuracy > blackAccuracy
            ? "white"
            : "black"
        : null;

    for (const color of ["white", "black"]) {
      const player = summary[color] || {};
      const rawName =
        reportPlayers[color] ||
        gamePlayers[color]?.name ||
        (color === "white" ? "White" : "Black");
      const displayName =
        rawName === "White" || rawName === "Black" ? translateColor(color) : rawName;
      const isEngine = Boolean(gamePlayers[color]?.is_engine);
      const accuracy = player.accuracy === null || player.accuracy === undefined ? "—" : percent(player.accuracy);

      const card = el("article", `review-player review-player-${color}`);
      if (leader === color) card.classList.add("is-leader");

      const head = el("div", "review-player-head");
      const avatar = el("span", "review-avatar", playerAvatarText(rawName, color, isEngine));
      const identity = el("div", "review-player-id");
      identity.append(
        el("strong", null, displayName),
        el(
          "span",
          null,
          `${translateColor(color)} · ${player.moves || 0} ${t("review.moves_word")}`,
        ),
      );
      const elo = el(
        "span",
        "review-elo",
        player.estimated_elo?.elo ? `≈ ${player.estimated_elo.elo}` : "—",
      );
      head.append(avatar, identity, elo);

      const accuracyRow = el("div", "review-accuracy-row");
      accuracyRow.append(
        el("span", "review-accuracy-label", t("review.accuracy")),
        el("strong", "review-accuracy-value", accuracy),
      );

      const stats = el("div", "review-player-stats");
      for (const [label, value] of [
        [t("review.acpl_short"), player.acpl === null || player.acpl === undefined ? "—" : number(player.acpl, 1)],
        [t("review.graded_short"), String(player.graded_moves ?? 0)],
        [t("review.best_short"), String(player.counts?.best ?? 0)],
      ]) {
        const cell = el("span");
        cell.append(el("span", null, label), el("b", null, value));
        stats.append(cell);
      }

      const phases = el("div", "review-phases");
      for (const key of ["opening", "middlegame", "endgame"]) {
        const phase = player.phases?.[key] || {};
        const phaseMoves = Number(phase.moves || 0);
        const phaseAccuracy = phaseMoves > 0 ? percent(phase.accuracy) : "—";
        const row = el("div", "review-phase");
        const copy = el("span", "review-phase-copy");
        copy.append(el("span", null, translatePhase(key)), el("b", null, phaseAccuracy));
        const bar = el("span", "review-phase-bar");
        const fill = el("i");
        fill.style.width = `${phaseMoves > 0 ? Math.max(0, Math.min(100, Number(phase.accuracy) || 0)) : 0}%`;
        bar.append(fill);
        row.append(copy, bar);
        phases.append(row);
      }

      card.append(head, accuracyRow, stats, phases);
      container.append(card);
    }
  }

  /* --------------------------------------------------------------------
     Shareable review card
     -------------------------------------------------------------------- */

  /** Browser: the archive URL. Desktop: no URL exists, so copy the PGN. */
  async shareGame() {
    const gameId = this.game?.game_id;
    if (!gameId) return;
    if (bridgeMode() === "native") {
      try {
        if (this.onBeforeExport) await this.onBeforeExport();
        const payload = await call("export_pgn");
        const text = (payload && payload.pgn) || this.game?.fen || "";
        const copied = await copyText(text);
        toast({
          title: copied ? t("import.pgn_copied") : t("import.copy_unavailable"),
          description: copied ? t("review.share_desktop_ok") : t("review.share_desktop_fail"),
          kind: copied ? "success" : "warning",
        });
      } catch (error) {
        toast({ title: t("import.copy_unavailable"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
      }
      return;
    }
    const url = shareGameUrl(gameId);
    const copied = await copyText(url);
    toast({
      title: copied ? t("review.share_title") : t("import.copy_unavailable"),
      description: `${url} ${t("review.share_copy")}`,
      kind: copied ? "success" : "warning",
    });
  }

  async exportCard() {
    if (!this.report) return;
    const button = this.refs.exportCard;
    if (button) button.disabled = true;
    try {
      if (document.fonts?.ready) await document.fonts.ready;
      const canvas = this.drawCard();
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (!blob) throw new Error("The canvas could not be exported.");
      const filename = `arychess-review-${this.game?.game_id || this.report.signature || "game"}.png`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast({ title: t("review.exported_title"), description: t("review.exported_copy", { filename }), kind: "success" });
    } catch (error) {
      toast({ title: t("review.failed_title"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
    } finally {
      if (button) button.disabled = false;
    }
  }

  /** Draw a self-contained 1200×630 card: header, players, curve, counts. */
  drawCard() {
    const width = 1200;
    const height = 630;
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) return canvas;

    const report = this.report || {};
    const summary = report.summary || {};
    const counts = report.totals?.counts || summary.counts || {};
    const opening = report.opening || {};
    const cardPlayers = report.players || {};
    const gamePlayers = this.game?.players || {};
    const mono = '"Fira Code", ui-monospace, monospace';
    const sans = '"Fira Sans", system-ui, sans-serif';
    const styles = getComputedStyle(document.documentElement);
    const classColor = (key) =>
      (styles.getPropertyValue(`--class-${key}`) || "").trim() || "#8d99a5";
    const clamp = (value) => Math.max(0, Math.min(100, Number(value) || 0));

    const round = (x, y, w, h, r, fill, stroke) => {
      ctx.beginPath();
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + w, y, x + w, y + h, r);
      ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r);
      ctx.arcTo(x, y, x + w, y, r);
      ctx.closePath();
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1;
        ctx.stroke();
      }
    };
    const write = (value, x, y, size, weight, color, align = "left", family = sans) => {
      ctx.font = `${weight} ${size}px ${family}`;
      ctx.fillStyle = color;
      ctx.textAlign = align;
      ctx.textBaseline = "alphabetic";
      ctx.fillText(String(value ?? ""), x, y);
    };

    const bg = ctx.createLinearGradient(0, 0, width, height);
    bg.addColorStop(0, "#0a0f13");
    bg.addColorStop(0.55, "#0b1418");
    bg.addColorStop(1, "#0d1a16");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, width, height);
    const glow = ctx.createRadialGradient(940, 0, 30, 940, 0, 620);
    glow.addColorStop(0, "rgba(95, 215, 164, 0.16)");
    glow.addColorStop(1, "rgba(95, 215, 164, 0)");
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, width, height);
    ctx.fillStyle = "#5fd7a4";
    ctx.fillRect(0, 0, width, 6);

    write("ARYCHESS", 60, 62, 15, 600, "#5fd7a4", "left", mono);
    write("Game Review", 60, 104, 36, 700, "#e8edf1");
    const game = this.game || {};
    const date = String(game.created_at || game.headers?.Date || new Date().toISOString())
      .slice(0, 10)
      .replace(/-/g, ".");
    write(date, 1140, 58, 13, 500, "#b2bcc6", "right", mono);
    write(game.mode_label || "AryChess game", 1140, 82, 13, 500, "#8d99a5", "right", mono);
    if (report.engine?.self_reported === true || report.engine?.source === "client_wasm") {
      write(t("review.self_reported"), 1140, 106, 13, 600, "#e8c15a", "right", mono);
    }

    round(60, 124, 1080, 52, 12, "rgba(95, 215, 164, 0.06)", "rgba(95, 215, 164, 0.18)");
    write(opening.eco || "—", 82, 157, 16, 600, "#5fd7a4", "left", mono);
    write(opening.full_name || opening.name || "Unknown opening", 142, 157, 17, 500, "#e8edf1");
    write("OPENING", 1120, 157, 10, 600, "#5e6b77", "right", mono);

    const boxes = [
      { x: 60, color: "white", label: "WHITE" },
      { x: 622, color: "black", label: "BLACK" },
    ];
    for (const box of boxes) {
      const side = summary[box.color] || {};
      const name =
        cardPlayers[box.color] ||
        gamePlayers[box.color]?.name ||
        (box.color === "white" ? "White" : "Black");
      const isEngine = Boolean(gamePlayers[box.color]?.is_engine);
      round(box.x, 196, 518, 200, 14, "rgba(255, 255, 255, 0.025)", "rgba(255, 255, 255, 0.07)");
      round(
        box.x + 24,
        220,
        42,
        42,
        12,
        box.color === "white" ? "#e8edf1" : "#141b22",
        "rgba(255, 255, 255, 0.14)",
      );
      write(
        playerAvatarText(name, box.color, isEngine),
        box.x + 45,
        247,
        16,
        700,
        box.color === "white" ? "#0a0f13" : "#e8edf1",
        "center",
      );
      write(name, box.x + 80, 240, 19, 600, "#e8edf1");
      write(box.label, box.x + 80, 262, 11, 600, "#5e6b77", "left", mono);
      write("ACCURACY", box.x + 24, 306, 11, 600, "#8d99a5", "left", mono);
      write(percent(side.accuracy), box.x + 24, 358, 40, 700, "#e8edf1");
      const elo = side.estimated_elo?.elo;
      write(`EST. ELO ${elo ? `≈ ${elo}` : "—"}`, box.x + 24, 382, 12, 600, "#b2bcc6", "left", mono);
      write(
        `ACPL ${side.acpl === null || side.acpl === undefined ? "—" : number(side.acpl, 1)}`,
        box.x + 250,
        382,
        12,
        600,
        "#b2bcc6",
        "left",
        mono,
      );
    }

    const chart = { x: 60, y: 416, w: 620, h: 152 };
    round(chart.x, chart.y, chart.w, chart.h, 14, "rgba(255, 255, 255, 0.022)", "rgba(255, 255, 255, 0.07)");
    write("ADVANTAGE CURVE", chart.x + 22, chart.y + 26, 10, 600, "#8d99a5", "left", mono);
    const points = report.eval_chart?.points || [];
    const plot = { x: chart.x + 22, y: chart.y + 40, w: chart.w - 44, h: chart.h - 62 };
    const midY = plot.y + plot.h / 2;
    ctx.strokeStyle = "rgba(255, 255, 255, 0.10)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(plot.x, midY);
    ctx.lineTo(plot.x + plot.w, midY);
    ctx.stroke();
    if (points.length >= 2) {
      const xAt = (index) => plot.x + (index / (points.length - 1)) * plot.w;
      const yAt = (value) => plot.y + (1 - clamp(value) / 100) * plot.h;
      ctx.beginPath();
      ctx.moveTo(xAt(0), midY);
      points.forEach((point, index) => ctx.lineTo(xAt(index), yAt(point.win_prob_white)));
      ctx.lineTo(xAt(points.length - 1), midY);
      ctx.closePath();
      const area = ctx.createLinearGradient(0, plot.y, 0, plot.y + plot.h);
      area.addColorStop(0, "rgba(95, 215, 164, 0.42)");
      area.addColorStop(0.5, "rgba(95, 215, 164, 0.04)");
      area.addColorStop(1, "rgba(224, 104, 104, 0.34)");
      ctx.fillStyle = area;
      ctx.fill();
      ctx.beginPath();
      points.forEach((point, index) => {
        const x = xAt(index);
        const y = yAt(point.win_prob_white);
        if (index) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      });
      ctx.strokeStyle = "#e8edf1";
      ctx.lineWidth = 2;
      ctx.stroke();
    } else {
      write("No curve available", chart.x + 22, plot.y + plot.h / 2 + 4, 12, 500, "#5e6b77");
    }

    const panel = { x: 700, y: 416, w: 440, h: 152 };
    round(panel.x, panel.y, panel.w, panel.h, 14, "rgba(255, 255, 255, 0.022)", "rgba(255, 255, 255, 0.07)");
    write("MOVE CLASSIFICATION", panel.x + 22, panel.y + 26, 10, 600, "#8d99a5", "left", mono);
    CLASS_ORDER.forEach((key, index) => {
      const meta = CLASS_META[key];
      const symbol = key === "book" ? "≡" : meta.symbol;
      const x = panel.x + 22 + (index < 5 ? 0 : 202);
      const y = panel.y + 52 + (index % 5) * 21;
      write(symbol, x, y, 12, 600, classColor(key), "left", mono);
      write(meta.label, x + 26, y, 12, 500, "#b2bcc6");
      write(String(counts[key] || 0), x + 160, y, 12, 600, "#e8edf1", "right", mono);
    });

    write(`Result ${report.result || "*"}`, 60, 604, 11, 500, "#5e6b77", "left", mono);
    write("Generated by AryChess · Stockfish Game Review", 1140, 604, 11, 500, "#5e6b77", "right", mono);
    return canvas;
  }

  /* --------------------------------------------------------------------
     Classification matrix
     -------------------------------------------------------------------- */

  renderMatrix() {
    const container = this.refs.matrix;
    if (!container) return;
    container.replaceChildren();
    const white = this.report?.summary?.white?.counts || {};
    const black = this.report?.summary?.black?.counts || {};

    for (const key of CLASS_ORDER) {
      const meta = CLASS_META[key];
      const labelText = tierLabel(key) || meta.label;
      const whiteCount = Number(white[key] || 0);
      const blackCount = Number(black[key] || 0);
      const total = whiteCount + blackCount;
      const row = el("div", `matrix-row review-class-${key}`);
      row.dataset.matrixTier = key;
      row.setAttribute("role", "button");
      row.tabIndex = total ? 0 : -1;
      if (!total) row.setAttribute("aria-disabled", "true");
      if (this.filter?.tier === key) row.classList.add("is-filtered");

      const whiteButton = el("button", "matrix-count matrix-count-white", String(whiteCount));
      whiteButton.type = "button";
      whiteButton.dataset.matrixColor = "white";
      whiteButton.dataset.matrixTier = key;
      whiteButton.disabled = whiteCount === 0;
      whiteButton.setAttribute(
        "aria-label",
        `${whiteCount} ${labelText} · ${translateColor("white")}`,
      );

      const tier = el("span", "matrix-tier");
      const icon = el("span", "matrix-icon");
      if (key === "book") icon.append(bookGlyph());
      else icon.textContent = meta.symbol;
      tier.append(icon, el("span", "matrix-label", labelText));

      const blackButton = el("button", "matrix-count matrix-count-black", String(blackCount));
      blackButton.type = "button";
      blackButton.dataset.matrixColor = "black";
      blackButton.dataset.matrixTier = key;
      blackButton.disabled = blackCount === 0;
      blackButton.setAttribute(
        "aria-label",
        `${blackCount} ${labelText} · ${translateColor("black")}`,
      );

      row.append(whiteButton, tier, blackButton);
      container.append(row);
    }
  }

  handleMatrix(event, explicitRow = null) {
    const row = explicitRow || event.target.closest(".matrix-row");
    if (!row) return;
    const colorButton = event.target.closest?.("[data-matrix-color]");
    const color = colorButton?.dataset.matrixColor || null;
    const tier = row.dataset.matrixTier;
    if (!tier) return;

    const counts = {
      white: this.report?.summary?.white?.counts || {},
      black: this.report?.summary?.black?.counts || {},
    };
    const total = color ? Number(counts[color]?.[tier] || 0) : Number(counts.white[tier] || 0) + Number(counts.black[tier] || 0);
    if (!total) {
      toast({
        title: t("review.no_tier_moves", { tier: tierLabel(tier) }),
        description: color ? t("review.no_tier_color", { color: translateColor(color) }) : t("review.no_tier_none"),
        kind: "info",
        duration: 2600,
      });
      return;
    }

    const same = this.filter?.tier === tier && this.filter?.color === color;
    this.setFilter(same ? null : { tier, color });
    if (!same) this.jumpToTier(tier, color);
  }

  setFilter(filter) {
    this.filter = filter || null;
    this.renderMatrix();
    this.renderFilter();
    this.renderMoves();
  }

  renderFilter() {
    const filter = this.filter;
    if (!this.refs.filter) return;
    this.refs.filter.hidden = !filter;
    if (!filter) return;
    const count = (this.report?.moves || []).filter(
      (move) => move.classification === filter.tier && (!filter.color || move.color === filter.color),
    ).length;
    if (this.refs.filterLabel) {
      const color = filter.color ? ` · ${translateColor(filter.color)}` : "";
      this.refs.filterLabel.textContent = t("review.filtering", {
        tier: tierLabel(filter.tier),
        color,
        count,
      });
    }
  }

  jumpToTier(tier, color) {
    const pool = (this.report?.moves || []).filter(
      (move) => move.classification === tier && (!color || move.color === color),
    );
    if (!pool.length) return false;
    const ply = Number(this.game?.ply) || 0;
    const next = pool.find((move) => move.ply > ply) || pool[0];
    if (!next) return false;
    this.onNavigate(next.ply);
    this.revealCoach();
    return true;
  }

  /* --------------------------------------------------------------------
     Move list and shared pieces
     -------------------------------------------------------------------- */

  renderOpening(opening) {
    if (!this.refs.opening) return;
    const found = Boolean(opening && opening.eco);
    this.refs.opening.hidden = !found;
    if (!found) return;
    if (this.refs.openingEco) this.refs.openingEco.textContent = opening.eco;
    if (this.refs.openingName) {
      const variation = opening.variation ? `: ${opening.variation}` : "";
      this.refs.openingName.textContent = `${opening.name || "Opening"}${variation}`;
    }
    if (this.refs.openingMeta) {
      const plies = Number(opening.last_book_ply) || 0;
      const unit = plies === 1 ? t("review.ply_unit_one") : t("review.ply_unit_other");
      this.refs.openingMeta.textContent = plies
        ? t("review.book_ends", { count: plies, unit })
        : t("review.no_book_matched");
    }
  }

  renderMoves() {
    if (!this.refs.moves || !this.refs.moveList) return;
    const all = this.report?.moves || [];
    const moves = this.filter
      ? all.filter(
          (move) =>
            move.classification === this.filter.tier &&
            (!this.filter.color || move.color === this.filter.color),
        )
      : all;
    this.refs.moves.hidden = all.length === 0;
    this.refs.moveList.replaceChildren();
    const current = Number(this.game?.ply) || 0;

    for (const move of moves) {
      const meta = CLASS_META[move.classification] || {
        label: move.label || move.classification || "—",
        symbol: move.symbol || "•",
      };
      const labelText = tierLabel(move.classification) || meta.label;
      const row = document.createElement("button");
      row.type = "button";
      row.className = `review-move-row review-class-${move.classification || "unknown"}`;
      row.dataset.reviewPly = String(move.ply);
      row.title = translateCoachExplanation(move.explanation) || `${labelText} — ${move.san}`;
      if (move.is_book) row.classList.add("is-book");
      if (move.is_forced) row.classList.add("is-forced");
      if (move.ply === current) row.classList.add("is-current");

      const index = el(
        "span",
        "review-move-index",
        move.color === "white" ? `${move.move_number}.` : `${move.move_number}…`,
      );
      const san = el("strong", "review-move-san", move.san || move.uci || "—");
      const forcedTag = move.is_forced ? ` · ${t("class.forced")}` : "";
      const grade = el(
        "span",
        "review-move-grade",
        `${meta.symbol} ${labelText}${forcedTag}`,
      );
      const loss = el(
        "span",
        "review-move-loss",
        move.is_book || move.win_loss === null || move.win_loss === undefined
          ? "—"
          : `${Number(move.win_loss).toFixed(1)}%`,
      );
      row.append(index, san, grade, loss);
      this.refs.moveList.append(row);
    }

    const currentRow = this.refs.moveList.querySelector(".is-current");
    if (currentRow) {
      // Keep the long inspector still; only the move list gets its own scroll.
      const listRect = this.refs.moveList.getBoundingClientRect();
      const rowRect = currentRow.getBoundingClientRect();
      if (rowRect.top < listRect.top) {
        this.refs.moveList.scrollTop -= listRect.top - rowRect.top + 6;
      } else if (rowRect.bottom > listRect.bottom) {
        this.refs.moveList.scrollTop += rowRect.bottom - listRect.bottom + 6;
      }
    }
  }

  renderNote(status, review, progress) {
    if (!this.refs.note) return;
    const running = status === "queued" || status === "running";
    let message = null;
    if (running) {
      const depth = review?.depth || PRESET_DEPTH[this.preset] || 14;
      message = `Depth ${depth}. Navigating or browsing the move list will not cancel the review.`;
    } else if (status === "cancelled") {
      message = "The review was cancelled. The game line and live evaluation are unchanged.";
    } else if (status === "failed") {
      message = review?.error || "Stockfish did not finish the review. Check the engine and try again.";
    } else if (status === "complete" && this.report?.timing) {
      const timing = this.report.timing;
      const seconds = Math.max(0.1, Number(timing.elapsed_ms || 0) / 1000);
      message = `${timing.searches || 0} searches · ${timing.cache_hits || 0} cache hits · ${seconds.toFixed(1)}s. Pass 2 confirmed ${this.report.totals?.confirmed_positions || 0} positions.`;
    } else if (status === "complete" && progress?.done) {
      message = "The review is complete. The full move list is loading.";
    }
    this.refs.note.hidden = !message;
    this.refs.note.classList.toggle("is-complete", status === "complete");
    if (this.refs.noteCopy && message) this.refs.noteCopy.textContent = message;
  }

  /* --------------------------------------------------------------------
     Board scene
     -------------------------------------------------------------------- */

  retryScene(orientation) {
    const retry = this.retry;
    if (!retry) return null;
    const move = retry.move;
    const best = move.best_move;
    if (retry.phase === "awaiting") {
      return {
        arrows:
          move.from && move.to
            ? [{ orig: move.from, dest: move.to, brush: "retry" }]
            : [],
        overlay: {
          tint: { square: move.to, classification: move.classification || "mistake" },
          ring: retry.hint && best?.from ? { square: best.from } : null,
          banner: null,
          orientation,
        },
      };
    }
    if (retry.phase === "correct" || retry.phase === "solution") {
      const meta = CLASS_META.best;
      return {
        arrows: best?.from && best?.to ? [{ orig: best.from, dest: best.to, brush: "best" }] : [],
        overlay: {
          badge: best?.to
            ? {
                square: best.to,
                classification: "best",
                symbol: meta.symbol,
                label: meta.label,
                san: best.san,
              }
            : null,
          tint: best?.to ? { square: best.to, classification: "best" } : null,
          banner: null,
          orientation,
        },
      };
    }
    if (retry.phase === "wrong" && retry.attempt) {
      return {
        arrows: [{ orig: retry.attempt.from, dest: retry.attempt.to, brush: "miss" }],
        overlay: {
          tint: { square: retry.attempt.to, classification: "miss" },
          banner: null,
          orientation,
        },
      };
    }
    if (retry.phase === "alternative" && retry.attempt) {
      return {
        arrows: [{ orig: retry.attempt.from, dest: retry.attempt.to, brush: "good" }],
        overlay: {
          tint: { square: retry.attempt.to, classification: "good" },
          banner: null,
          orientation,
        },
      };
    }
    return null;
  }

  boardScene(game, orientation, preview) {
    if (this.retry) return this.retryScene(orientation);
    if (!this.report || !game) return null;
    if (preview?.active) {
      return {
        arrows: preview.move
          ? [{ orig: preview.move.from, dest: preview.move.to, brush: "pv" }]
          : [],
        overlay: { banner: preview.banner, preview: true },
      };
    }
    const ply = Number(game.ply) || 0;
    if (ply < 1) return null;
    const move = this.report.moves?.find((item) => item.ply === ply);
    if (!move) return null;

    const arrows = [];
    const best = move.best_move;
    if (best?.from && best?.to && best.uci && best.uci !== move.uci && !move.is_book) {
      arrows.push({ orig: best.from, dest: best.to, brush: "alternative" });
    }
    if (move.from && move.to) {
      arrows.push({ orig: move.from, dest: move.to, brush: move.classification || "best" });
    }

    const meta = CLASS_META[move.classification] || { label: move.label, symbol: move.symbol };
    const labelText = tierLabel(move.classification) || meta.label;
    return {
      arrows,
      overlay: {
        badge: {
          square: move.to,
          classification: move.classification || "best",
          symbol: meta.symbol || move.symbol,
          label: labelText,
          san: move.san,
        },
        tint: { square: move.to, classification: move.classification || "best" },
        banner: null,
        orientation,
      },
    };
  }

  /* --------------------------------------------------------------------
     Lifecycle
     -------------------------------------------------------------------- */

  async start() {
    if (this.busy || this.isRunning()) return;
    if (!this.game?.total_plies) {
      toast({
        title: t("review.nothing_review"),
        description: t("review.nothing_review_copy"),
        kind: "warning",
      });
      return;
    }
    if (this.isClientEngine() && this.wasm) {
      return this.startClientReview();
    }
    this.busy = true;
    this.refs.run.disabled = true;
    this.stopPlayback();
    this.preview = null;
    try {
      const result = await call("start_game_review", this.preset, {
        use_book: true,
        force: true,
      });
      this.resetLocal();
      this.update(result.review);
      this.refs.dashboard?.closest(".tab-panel")?.scrollTo({ top: 0, behavior: "auto" });
      this.onSceneChange();
      toast({
        title: t("review.review_started"),
        description: t("review.review_started_copy", {
          preset: t(`review.preset_${this.preset}`),
          base: PRESET_DEPTH[this.preset],
          confirm: Math.min(PRESET_DEPTH[this.preset] + 2, 18),
        }),
        kind: "success",
        duration: 3600,
      });
    } catch (error) {
      toast({
        title: t("review.start_error"),
        description: translateErrorMessage(errorMessage(error)),
        kind: "error",
        duration: 6500,
      });
    } finally {
      this.busy = false;
      this.refs.run.disabled = false;
      this.render();
    }
  }

  async startClientReview() {
    this.busy = true;
    if (this.refs.run) this.refs.run.disabled = true;
    this.stopPlayback();
    this.preview = null;
    this.clientActive = true;
    this.clientCancelled = false;
    this.report = null;
    this.loadedSignature = null;
    this.failedSignature = null;
    const progress = { done: 0, total: 1, percent: 0, phase: "scan" };
    const review = {
      status: "running",
      depth: PRESET_DEPTH[this.preset] || 14,
      progress,
      signature: "client",
      error: null,
    };
    this.setClientReview(review);
    this.refs.dashboard?.closest(".tab-panel")?.scrollTo({ top: 0, behavior: "auto" });
    this.onSceneChange();

    const evals = {};
    const confirmEvals = {};
    const activeGameId = this.gameId;
    const activeLineKey = this.lineKey;
    const runId = ++this.clientRunId;
    const tick = (patch) => this.setClientReview({ ...review, ...patch });
    const cancelled = () => {
      if (this.clientCancelled || this.lineKey !== activeLineKey || this.clientRunId !== runId) {
        throw new Error("Review cancelled.");
      }
    };

    try {
      const plan = await call("prepare_client_review", this.preset, { use_book: true });
      cancelled();
      const terminals = new Set(plan.terminal_positions || []);
      const positions = (plan.needed_positions || []).filter((index) => !terminals.has(index));
      let total = Math.max(1, positions.length);
      progress.total = total;
      tick({ depth: plan.base_depth, progress: { ...progress } });

      for (let step = 0; step < positions.length; step += 1) {
        cancelled();
        const index = positions[step];
        const result = await this.wasm.runReviewSearch(
          plan.fens[index],
          plan.base_depth,
          plan.multipv || 3,
        );
        cancelled();
        if (!result) throw new Error("The browser engine stopped.");
        evals[index] = result;
        progress.done = step + 1;
        progress.percent = Math.round((progress.done / total) * 100);
        tick({ depth: plan.base_depth, progress: { ...progress } });
      }

      progress.phase = "confirm";
      tick({ depth: plan.base_depth, progress: { ...progress } });
      const confirmation = await call(
        "find_review_confirm_positions",
        this.preset,
        evals,
        { use_book: true, expected_signature: plan.signature },
      );
      cancelled();
      const pending = (confirmation.positions || []).filter((item) => !terminals.has(item.index));
      if (pending.length) {
        total += pending.length;
        progress.total = total;
        for (let step = 0; step < pending.length; step += 1) {
          cancelled();
          const item = pending[step];
          const result = await this.wasm.runReviewSearch(
            item.fen,
            confirmation.confirm_depth,
            plan.multipv || 3,
          );
          cancelled();
          if (!result) throw new Error("The browser engine stopped.");
          confirmEvals[item.index] = result;
          progress.done += 1;
          progress.percent = Math.round((progress.done / total) * 100);
          tick({ depth: plan.base_depth, progress: { ...progress } });
        }
      }

      progress.done = total;
      progress.percent = 100;
      progress.phase = "aggregate";
      tick({ depth: plan.base_depth, progress: { ...progress } });
      const result = await call("complete_client_review", this.preset, evals, {
        use_book: true,
        confirm_evals: confirmEvals,
        expected_signature: plan.signature,
      });
      cancelled();
      this.clientActive = false;
      this.report = result.report || null;
      this.loadedSignature = result.review?.signature || result.report?.signature || null;
      this.update(result.review);
      this.render();
      this.onSceneChange();
      toast({
        title: t("review.complete_toast"),
        description: `${total} position${total === 1 ? "" : "s"} graded by the browser engine.`,
        kind: "success",
      });
    } catch (error) {
      this.clientActive = false;
      const lineChanged = this.lineKey !== activeLineKey || this.clientRunId !== runId;
      const cancelledRun = this.clientCancelled || lineChanged;
      if (!lineChanged && this.gameId === activeGameId) {
        this.setClientReview({
          ...review,
          status: cancelledRun ? "cancelled" : "failed",
          error: cancelledRun ? null : errorMessage(error),
          progress: { ...progress, percent: 100, phase: cancelledRun ? "cancelled" : "failed" },
        });
      }
      if (!cancelledRun) {
        toast({
          title: "Could not finish the review",
          description: errorMessage(error),
          kind: "error",
          duration: 6500,
        });
      }
    } finally {
      if (this.clientRunId === runId) {
        this.busy = false;
        this.clientCancelled = false;
        if (this.refs.run) this.refs.run.disabled = false;
        this.render();
      }
    }
  }

  async cancel() {
    if (this.clientActive) {
      this.clientCancelled = true;
      this.wasm?.stop();
      this.onSceneChange();
      return;
    }
    if (!this.isRunning()) return;
    try {
      const result = await call("cancel_game_review");
      this.update(result.review);
      this.onSceneChange();
    } catch (error) {
      toast({
        title: "Could not cancel the review",
        description: errorMessage(error),
        kind: "error",
      });
    }
  }

  focusOrStart() {
    if (this.report) {
      this.refs.dashboard?.scrollIntoView({ block: "nearest" });
      this.refs.chart?.focus({ preventScroll: true });
      return;
    }
    if (this.isRunning()) {
      toast({
        title: "Review already running",
        description: this.isClientEngine()
          ? "This browser is grading the game."
          : "The shared Stockfish worker is grading this game.",
        kind: "info",
        duration: 2800,
      });
      return;
    }
    this.start();
  }

  async loadReport(signature) {
    this.loadingReport = true;
    try {
      const result = await call("get_game_review", true);
      if (result.report && result.review?.signature === signature) {
        this.report = result.report;
        this.loadedSignature = signature;
        this.update(result.review);
        this.render();
        this.refs.dashboard?.closest(".tab-panel")?.scrollTo({ top: 0, behavior: "auto" });
        this.onSceneChange();
      }
    } catch (error) {
      console.warn("Could not load the full review", error);
      this.failedSignature = signature;
    } finally {
      this.loadingReport = false;
    }
  }
}
