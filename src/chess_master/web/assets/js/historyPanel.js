/** Local archive dashboard: KPI strip, performance trend, filters and actions. */

import { bridgeMode, call, clientId, clientStorageKey, errorMessage, getJson, shareGameUrl } from "./api.js";
import { getLang, t, translateColor, translateErrorMessage } from "./i18n.js";
import { app } from "./state.js";
import { askConfirm, copyText, downloadText, el, svgEl, toast } from "./ui.js";

function modeLabel(mode) {
  if (mode === "stockfish") return t("newgame.mode_sf");
  if (mode === "pass_play") return t("nav.pass_play");
  if (mode === "import") return t("mode.imported");
  if (mode === "online") return t("mode.friend_room");
  return cleanLabel(mode) || t("nav.section_play");
}

function formatDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const locale = getLang() === "fa" ? "fa-IR" : undefined;
  return date.toLocaleDateString(locale, { month: "short", day: "numeric", year: "numeric" });
}

function formatBytes(size) {
  const bytes = Number(size) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function cleanLabel(value) {
  return String(value || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function resultText(row) {
  const result = row.result || "*";
  if (result === "1-0") return "1–0";
  if (result === "0-1") return "0–1";
  if (result === "1/2-1/2") return "½–½";
  return row.source === "pgn" ? t("mode.imported") : t("history.unfinished");
}

function resultTone(row) {
  if (row.result === "1-0") return "is-white";
  if (row.result === "0-1") return "is-black";
  if (row.result === "1/2-1/2") return "is-draw";
  return "";
}

function pgnName(row) {
  const clean = (value) =>
    String(value || "Player")
      .normalize("NFKD")
      .replace(/[^\w\s.-]/g, "")
      .trim()
      .replace(/\s+/g, "-")
      .slice(0, 40) || "Player";
  const stamp = String(row.updated_at || row.created_at || row.game_id || "").slice(0, 10);
  return `${clean(row.white_name)}-vs-${clean(row.black_name)}-${stamp || "game"}.pgn`;
}

function reviewPill(summary, tone) {
  if (summary.accuracy === null && summary.elo === null) return null;
  const parts = [];
  if (summary.accuracy !== null) parts.push(`${Number(summary.accuracy).toFixed(1)}%`);
  if (summary.elo !== null) parts.push(`≈${summary.elo}`);
  return el("span", `history-review-pill ${tone}`, `${summary.label} ${parts.join(" · ")}`);
}

export class HistoryPanel {
  constructor({ onOpen, notify = toast, isPublicWeb = () => false } = {}) {
    this.onOpen = onOpen || (() => {});
    this.notify = notify;
    this.isPublicWeb = isPublicWeb;
    this.mode = "";
    this.query = "";
    this.games = [];
    this.data = null;
    this.seq = 0;
    this.busy = false;

    this.refs = {
      chip: document.getElementById("history-state-chip"),
      total: document.getElementById("history-total"),
      wdl: document.getElementById("history-wdl"),
      accuracy: document.getElementById("history-accuracy"),
      elo: document.getElementById("history-elo"),
      trend: document.getElementById("history-trend"),
      trendEmpty: document.getElementById("history-trend-empty"),
      search: document.getElementById("history-search"),
      mode: document.getElementById("history-mode"),
      list: document.getElementById("history-list"),
      empty: document.getElementById("history-empty"),
      emptyTitle: document.querySelector("#history-empty .move-empty-title"),
      emptyCopy: document.querySelector("#history-empty .move-empty-copy"),
      dbSize: document.getElementById("history-db-size"),
      dbLabel: document.getElementById("history-db-label"),
      dbPath: document.getElementById("history-db-path"),
      copyPath: document.getElementById("btn-history-copy-path"),
      exportAll: document.getElementById("btn-history-export"),
      reset: document.getElementById("btn-history-reset"),
      archiveKeyInput: document.getElementById("history-archive-key-input"),
      copyKey: document.getElementById("btn-history-copy-key"),
      restoreKey: document.getElementById("btn-history-restore-key"),
      confirm: document.getElementById("confirm-dialog"),
      navCount: document.getElementById("history-nav-count"),
      tabCount: document.getElementById("history-tab-count"),
    };

    this.wire();
  }

  wire() {
    let timer = null;
    this.refs.search?.addEventListener("input", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        this.query = this.refs.search.value.trim();
        this.refresh();
      }, 240);
    });
    this.refs.search?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      window.clearTimeout(timer);
      this.query = this.refs.search.value.trim();
      this.refresh();
    });

    this.refs.mode?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-history-mode]");
      if (!button) return;
      this.mode = button.dataset.historyMode || "";
      for (const item of this.refs.mode.querySelectorAll("[data-history-mode]")) {
        const active = item === button;
        item.classList.toggle("is-active", active);
        item.setAttribute("aria-pressed", String(active));
      }
      this.refresh();
    });

    this.refs.list?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-history-action]");
      if (!button) return;
      const row = this.games.find((game) => game.game_id === button.dataset.historyGame);
      if (row) this.act(button.dataset.historyAction, row);
    });

    this.refs.copyPath?.addEventListener("click", () => this.copyPath());
    this.refs.copyKey?.addEventListener("click", () => this.copyArchiveKey());
    this.refs.restoreKey?.addEventListener("click", () => this.restoreArchiveKey());
    this.refs.exportAll?.addEventListener("click", () => this.exportAll());
    this.refs.reset?.addEventListener("click", () => this.reset());
  }

  setCount(total) {
    const value = String(Math.max(0, Number(total) || 0));
    if (this.refs.navCount) this.refs.navCount.textContent = value;
    if (this.refs.tabCount) this.refs.tabCount.textContent = value;
  }

  async refresh({ silent = false } = {}) {
    if (!this.refs.list) return;
    const sequence = ++this.seq;
    try {
      // shortcut: one 200-row page, add paging when the archive outgrows it.
      const data = await call(
        "list_archived_games",
        200,
        0,
        this.mode || null,
        this.query || null,
      );
      if (sequence !== this.seq) return;
      this.data = data;
      this.games = Array.isArray(data.games) ? data.games : [];
      this.render();
    } catch (error) {
      if (!silent) {
        this.notify({ title: t("history.read_error"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
      }
    }
  }

  async refreshCount() {
    try {
      let data;
      if (bridgeMode() === "http" && Boolean(app.apiInfo?.capabilities?.stateless_get)) {
        try {
          data = await getJson("/api/archive/count");
        } catch (error) {
          if (error && error.status === 404) {
            data = await call("list_archived_games", 0, 0, null, null, false);
          } else {
            throw error;
          }
        }
      } else {
        data = await call("list_archived_games", 0, 0, null, null, false);
      }
      this.setCount(data.total);
    } catch {
      // A missing count is cosmetic; the panel reports real errors.
    }
  }

  render() {
    const data = this.data || {};
    const stats = data.stats || {};
    if (this.refs.total) this.refs.total.textContent = String(stats.total || 0);
    if (this.refs.wdl) {
      this.refs.wdl.textContent = `${stats.white_wins || 0} / ${stats.draws || 0} / ${stats.black_wins || 0}`;
    }
    if (this.refs.accuracy) {
      this.refs.accuracy.textContent = stats.reviewed ? `${Number(stats.avg_accuracy || 0).toFixed(1)}%` : "—";
    }
    if (this.refs.elo) {
      this.refs.elo.textContent = stats.peak_elo ? String(stats.peak_elo) : "—";
    }
    if (this.refs.chip) {
      this.refs.chip.textContent = stats.total
        ? t("history.reviewed_chip", { count: stats.reviewed || 0 })
        : t("history.empty_chip");
    }
    this.setCount(stats.total);
    this.renderTrend(data.trend || []);
    this.renderList();
    this.renderDb(data.db_info);
  }

  renderTrend(points) {
    const container = this.refs.trend;
    if (!container) return;
    container.replaceChildren();
    const rows = (points || []).filter(
      (point) =>
        (point.accuracy !== null && point.accuracy !== undefined) ||
        (point.estimated_elo !== null && point.estimated_elo !== undefined),
    );
    const hasData = rows.length > 0;
    container.hidden = !hasData;
    if (this.refs.trendEmpty) {
      this.refs.trendEmpty.hidden = false;
      if (!hasData) {
        this.refs.trendEmpty.textContent = t("history.trend_empty_copy");
      } else if (rows.length === 1) {
        const latest = rows[0];
        const acc = latest.accuracy != null ? Number(latest.accuracy).toFixed(1) : "—";
        const elo = latest.estimated_elo != null ? ` · ≈${Math.round(latest.estimated_elo)} Elo` : "";
        this.refs.trendEmpty.textContent = t("history.trend_note_one", { acc, elo });
      } else {
        this.refs.trendEmpty.textContent = t("history.trend_note_many", { count: rows.length });
      }
    }
    if (!hasData) return;

    const width = 320;
    const height = 96;
    const padX = 34;
    const padRight = 18;
    const padY = 14;
    const plotWidth = width - padX - padRight;
    const x = (index) =>
      rows.length === 1 ? padX + plotWidth / 2 : padX + (index / (rows.length - 1)) * plotWidth;

    for (const [ratio, labelText] of [
      [0, "100%"],
      [0.5, "50%"],
      [1, "0%"],
    ]) {
      const yPos = padY + ratio * (height - padY * 2);
      container.append(
        svgEl("line", {
          x1: padX,
          x2: width - padRight,
          y1: yPos,
          y2: yPos,
          class: "history-trend-grid",
        }),
      );
      const axisLabel = svgEl("text", {
        x: 4,
        y: yPos + 3,
        fill: "#8d99a5",
        "font-size": "8.5",
        "font-family": "var(--font-mono)",
      });
      axisLabel.textContent = labelText;
      container.append(axisLabel);
    }

    const eloValues = rows
      .map((point) => Number(point.estimated_elo))
      .filter((value) => Number.isFinite(value));
    const eloMin = eloValues.length ? Math.min(...eloValues) : 0;
    const eloMax = eloValues.length ? Math.max(...eloValues) : 0;
    const eloSpan = eloMax - eloMin || 1;

    const accuracyY = (value) => padY + (1 - Math.max(0, Math.min(100, value)) / 100) * (height - padY * 2);
    const eloY = (value) =>
      eloMax === eloMin
        ? height / 2
        : height - padY - ((value - eloMin) / eloSpan) * (height - padY * 2);

    const drawSeries = (valueAt, yAt, lineClass, dotClass, colorHex, formatVal) => {
      const pts = [];
      const drawn = [];
      rows.forEach((point, index) => {
        const value = valueAt(point);
        if (!Number.isFinite(value)) return;
        const px = x(index);
        const py = yAt(value);
        pts.push(`${px.toFixed(1)},${py.toFixed(1)}`);
        drawn.push({ px, py, value });
        const dot = svgEl("circle", { cx: px, cy: py, r: rows.length <= 2 ? 3.5 : 2.8, class: `history-trend-dot ${dotClass}` });
        const title = svgEl("title");
        title.textContent = `${formatDate(point.date)} · ${point.white_name || t("color.white")} vs ${point.black_name || t("color.black")} · ${Math.round(value)}`;
        dot.append(title);
        container.append(dot);
      });
      if (pts.length > 1) {
        container.append(svgEl("polyline", { points: pts.join(" "), class: lineClass }));
      }
      if (drawn.length && drawn.length <= 2) {
        for (const item of drawn) {
          const label = svgEl("text", {
            x: item.px + 6,
            y: Math.max(10, Math.min(height - 4, item.py - 4)),
            fill: colorHex,
            "font-size": "9",
            "font-family": "var(--font-mono)",
          });
          label.textContent = formatVal(item.value);
          container.append(label);
        }
      } else if (drawn.length > 2) {
        const last = drawn[drawn.length - 1];
        const label = svgEl("text", {
          x: Math.min(width - 4, last.px + 4),
          y: Math.max(10, Math.min(height - 4, last.py - 5)),
          "text-anchor": "end",
          fill: colorHex,
          "font-size": "8.5",
          "font-family": "var(--font-mono)",
        });
        label.textContent = formatVal(last.value);
        container.append(label);
      }
    };

    drawSeries(
      (point) => (point.accuracy != null ? Number(point.accuracy) : NaN),
      accuracyY,
      "history-trend-line-accuracy",
      "history-trend-dot-accuracy",
      "#8af0c4",
      (v) => `${v.toFixed(1)}%`,
    );
    drawSeries(
      (point) => (point.estimated_elo != null ? Number(point.estimated_elo) : NaN),
      eloY,
      "history-trend-line-elo",
      "history-trend-dot-elo",
      "#f0d49d",
      (v) => `~${Math.round(v)}`,
    );
  }

  renderList() {
    const list = this.refs.list;
    if (!list) return;
    list.replaceChildren();
    const empty = this.games.length === 0;
    if (this.refs.empty) this.refs.empty.hidden = !empty;
    if (empty) {
      const archived = Boolean(this.data?.stats?.total);
      if (this.refs.emptyTitle) {
        this.refs.emptyTitle.textContent = archived ? t("history.no_match_title") : t("history.empty_title");
      }
      if (this.refs.emptyCopy) {
        this.refs.emptyCopy.textContent = archived ? t("history.no_match_copy") : t("history.empty_copy");
      }
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const row of this.games) fragment.append(this.row(row));
    list.append(fragment);
  }

  row(row) {
    const article = el("article", "history-row");
    article.dataset.gameId = row.game_id;

    const top = el("div", "history-row-top");
    const mode = el(
      "span",
      "history-mode-badge",
      row.mode === "stockfish" && row.bot_elo
        ? `${modeLabel("stockfish")} ${row.bot_elo}`
        : modeLabel(row.mode),
    );
    const time = el("span", "history-tc-pill", row.time_control || t("newgame.time_unlimited"));
    const date = el("span", "history-row-date", formatDate(row.updated_at || row.created_at) || t("history.no_date"));
    const result = el(
      "span",
      `history-result-badge ${resultTone(row)}`.trim(),
      resultText(row),
    );
    top.append(mode, time, date, result);

    const wName = row.white_name === "White" || !row.white_name ? t("color.white") : row.white_name;
    const bName = row.black_name === "Black" || !row.black_name ? t("color.black") : row.black_name;
    const title = el("p", "history-row-title");
    title.append(
      el("span", null, wName),
      el("span", "vs", "vs"),
      el("span", null, bName),
    );

    const meta = el("p", "history-row-meta");
    if (row.opening_eco || row.opening_name) {
      meta.append(
        el(
          "span",
          null,
          [row.opening_eco, row.opening_name || t("moves.opening_label")].filter(Boolean).join(" · "),
        ),
      );
    } else {
      meta.append(el("span", null, t("history.opening_unknown")));
    }
    const plyCount = row.total_plies || 0;
    meta.append(
      el(
        "span",
        null,
        plyCount === 1 ? t("status.plies_count_one") : t("status.plies_count_other", { count: plyCount }),
      ),
    );
    if (row.termination_reason) {
      meta.append(el("span", "history-reason", cleanLabel(row.termination_reason)));
    }

    article.append(top, title, meta);

    const pills = el("div", "history-review-pills");
    const white = reviewPill(
      {
        label: t("color.white"),
        accuracy: row.white_accuracy ?? null,
        elo: row.white_estimated_elo ?? null,
      },
      "is-white",
    );
    const black = reviewPill(
      {
        label: t("color.black"),
        accuracy: row.black_accuracy ?? null,
        elo: row.black_estimated_elo ?? null,
      },
      "is-black",
    );
    if (white) pills.append(white);
    if (black) pills.append(black);
    if (Number(row.brilliant_count) > 0) {
      pills.append(el("span", "history-review-pill is-brilliant", t("history.brilliant_count", { count: row.brilliant_count })));
    }
    if (row.review_signature && !white && !black) {
      pills.append(el("span", "history-review-pill", t("history.badge_reviewed")));
    }
    if (pills.children.length) article.append(pills);

    const actions = el("div", "history-row-actions");
    for (const [action, label, variant] of [
      ["open", t("history.open_btn"), "btn-quiet"],
      ["review", t("history.review_btn"), "btn-quiet"],
      ["pgn", t("history.export_pgn"), "btn-quiet"],
      ["fen", t("history.copy_fen_btn"), "btn-quiet"],
      ...(bridgeMode() === "native" ? [] : [["share", t("history.copy_link_btn"), "btn-quiet"]]),
      ["delete", t("history.delete_one"), "btn-danger"],
    ]) {
      const button = el("button", `btn ${variant} btn-compact`, label);
      button.type = "button";
      button.dataset.historyAction = action;
      button.dataset.historyGame = row.game_id;
      actions.append(button);
    }
    article.append(actions);
    return article;
  }

  renderDb(dbInfo) {
    const info = dbInfo || this.data?.db_info || {};
    const hidePath = this.isPublicWeb() || !info.path;
    if (this.refs.dbLabel) {
      this.refs.dbLabel.textContent = hidePath ? t("history.saved_archive") : t("history.local_db");
    }
    if (this.refs.dbPath) {
      this.refs.dbPath.hidden = hidePath;
      this.refs.dbPath.textContent = hidePath ? "" : info.path;
    }
    if (this.refs.copyPath) {
      this.refs.copyPath.hidden = hidePath;
    }
    if (this.refs.dbSize) this.refs.dbSize.textContent = formatBytes(info.size_bytes);
  }

  async act(action, row) {
    if (this.busy) return;
    if (action === "pgn") {
      this.exportGame(row);
      return;
    }
    if (action === "fen") {
      const copied = await copyText(row.final_fen || "");
      this.notify({
        title: copied ? t("import.fen_copied") : t("import.copy_unavailable"),
        description: copied ? row.final_fen : t("import.manual_copy"),
        kind: copied ? "success" : "warning",
      });
      return;
    }
    if (action === "share") {
      const url = shareGameUrl(row.game_id);
      const copied = await copyText(url);
      this.notify({
        title: copied ? t("review.share_title") : t("import.copy_unavailable"),
        description: copied ? url : t("import.manual_copy"),
        kind: copied ? "success" : "warning",
      });
      return;
    }
    if (action === "delete") {
      await this.remove(row);
      return;
    }

    this.busy = true;
    try {
      const state = await call("load_archived_game", row.game_id);
      this.onOpen(state, { review: action === "review" });
      this.notify({
        title: action === "review" ? t("history.archived_loaded") : t("history.game_opened"),
        description: action === "review"
          ? state.restored_review
            ? t("history.stored_review_ready")
            : t("history.starting_fresh_review")
          : `${row.white_name || t("color.white")} vs ${row.black_name || t("color.black")}.`,
        kind: "success",
      });
      this.refreshCount();
    } catch (error) {
      this.notify({ title: t("history.open_error"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
    } finally {
      this.busy = false;
    }
  }

  exportGame(row) {
    if (!row.pgn) {
      this.notify({ title: t("history.no_pgn"), description: t("history.no_pgn_copy"), kind: "warning" });
      return;
    }
    downloadText(pgnName(row), row.pgn);
    this.notify({ title: t("history.exported_one"), description: pgnName(row), kind: "success" });
  }

  async remove(row) {
    const confirmed = await askConfirm(this.refs.confirm, {
      eyebrow: t("history.eyebrow"),
      title: t("history.delete_accept"),
      copy: t("history.delete_confirm_copy", {
        white: row.white_name || t("color.white"),
        black: row.black_name || t("color.black"),
      }),
      acceptLabel: t("history.delete_accept"),
    });
    if (!confirmed) return;
    this.busy = true;
    try {
      const result = await call("delete_archived_game", row.game_id);
      this.notify({
        title: result.deleted ? t("history.deleted_title") : t("history.already_gone"),
        description: result.deleted ? t("history.archive_updated") : t("history.not_found_copy"),
        kind: result.deleted ? "success" : "info",
      });
      await this.refresh({ silent: true });
    } catch (error) {
      this.notify({ title: t("history.delete_error"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
    } finally {
      this.busy = false;
    }
  }

  currentArchiveKey() {
    try { return window.localStorage.getItem(clientStorageKey) || clientId || ""; }
    catch { return clientId || ""; }
  }

  async copyArchiveKey() {
    const key = this.currentArchiveKey();
    if (!key) return;
    const copied = await copyText(key);
    this.notify({
      title: copied ? t("history.archive_key_copied") : t("import.copy_unavailable"),
      description: copied ? key : t("import.manual_copy"),
      kind: copied ? "success" : "warning",
    });
  }

  restoreArchiveKey() {
    const raw = (this.refs.archiveKeyInput?.value || "").trim();
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(raw) || raw === "local") {
      this.notify({ title: t("history.archive_key_invalid"), kind: "error" });
      return;
    }
    try { window.localStorage.setItem(clientStorageKey, raw); }
    catch { this.notify({ title: t("history.archive_key_invalid"), kind: "error" }); return; }
    this.notify({ title: t("history.archive_key_saved"), kind: "success" });
    window.setTimeout(() => window.location.reload(), 350);
  }

  async copyPath() {
    const info = this.data?.db_info;
    const path = info?.path;
    if (!path) return;
    const copied = await copyText(path);
    this.notify({
      title: copied ? t("history.path_copied") : t("import.copy_unavailable"),
      description: copied ? path : t("import.manual_copy"),
      kind: copied ? "success" : "warning",
    });
  }

  async exportAll() {
    if (this.busy) return;
    this.busy = true;
    try {
      const result = await call("export_archive_pgn");
      if (!result.pgn || !result.count) {
        this.notify({ title: t("history.nothing_export"), description: t("history.nothing_export_copy"), kind: "info" });
        return;
      }
      downloadText(result.filename, result.pgn);
      this.notify({
        title: t("history.exported_title"),
        description: t("history.exported_copy", { filename: `${result.count} · ${result.filename}` }),
        kind: "success",
      });
    } catch (error) {
      this.notify({ title: t("history.export_error"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
    } finally {
      this.busy = false;
    }
  }

  async reset() {
    if (this.busy) return;
    const total = Number(this.data?.stats?.total) || 0;
    if (!total) {
      this.notify({ title: t("history.already_empty"), description: t("history.already_empty_copy"), kind: "info" });
      return;
    }
    const confirmed = await askConfirm(this.refs.confirm, {
      eyebrow: t("history.reset_archive"),
      title: t("history.reset_confirm_title"),
      copy: t("history.confirm_reset_copy", { count: total }),
      acceptLabel: t("history.reset_archive"),
    });
    if (!confirmed) return;
    this.busy = true;
    try {
      await call("clear_game_archive");
      this.notify({
        title: t("history.reset_title"),
        description: t("history.reset_copy"),
        kind: "success",
      });
      await this.refresh({ silent: true });
    } catch (error) {
      this.notify({ title: t("history.reset_error"), description: translateErrorMessage(errorMessage(error)), kind: "error" });
    } finally {
      this.busy = false;
    }
  }
}
