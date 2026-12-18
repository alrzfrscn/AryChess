/** Chess.com & Lichess Player Scout, batch Stockfish review, and monitoring dashboard. */

import { call, errorMessage } from "./api.js";
import { getLang, t, translateColor, translateErrorMessage, translatePhase } from "./i18n.js";
import { askConfirm, el, svgEl, toast } from "./ui.js";

function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const locale = getLang() === "fa" ? "fa-IR" : undefined;
  return date.toLocaleDateString(locale, { month: "short", day: "numeric", year: "numeric" });
}

function platformLabel(platform) {
  return platform === "lichess" ? t("scout.platform_lichess") : t("scout.platform_chesscom");
}

function platformShort(platform) {
  return platform === "lichess" ? "LI" : "CC";
}

function timeClassLabel(tc) {
  if (!tc) return "";
  const key = `scout.tc_${String(tc).toLowerCase()}`;
  const value = t(key);
  return value === key ? tc : value;
}

function insightText(item) {
  if (!item || !item.key) return "";
  const params = { ...(item.params || {}) };
  if (params.strong) params.strong = translatePhase(params.strong);
  if (params.weak) params.weak = translatePhase(params.weak);
  if (params.better) params.better = translateColor(params.better);
  if (params.weaker) params.weaker = translateColor(params.weaker);
  return t(`scout.insight_${item.key}`, params);
}

export class ScoutPanel {
  constructor({ onOpen, wasm = null, isClientEngine = () => true, notify = toast, confirmDialog = null } = {}) {
    this.onOpen = onOpen || (() => {});
    this.wasm = wasm;
    this.isClientEngine = isClientEngine;
    this.notify = notify;
    this.confirmDialog = confirmDialog || document.getElementById("confirm-dialog");

    this.platform = "chesscom";
    this.players = [];
    this.activePlayerKey = null;
    this.monitor = null;
    this.games = [];
    this.filter = "all";
    this.subTab = "games";
    this.preset = "fast";
    this.batchScope = "20";
    this.fetching = false;
    this.noMoreOlder = false;
    this.busy = false;
    this.batchRunning = false;
    this.batchCancelled = false;
    this.analyzingId = null;

    this.refs = {
      form: document.getElementById("scout-fetch-form"),
      platformGroup: document.getElementById("scout-platform"),
      username: document.getElementById("scout-username"),
      timeClass: document.getElementById("scout-time-class"),
      limit: document.getElementById("scout-limit"),
      fetchBtn: document.getElementById("btn-scout-fetch"),
      fetchLabel: document.getElementById("btn-scout-fetch-label"),
      quickFetchBtn: document.getElementById("btn-scout-fetch-top"),
      quickFetchLabel: document.getElementById("btn-scout-fetch-top-label"),
      fetchMoreBtn: document.getElementById("btn-scout-fetch-more"),
      fetchMoreLabel: document.getElementById("btn-scout-fetch-more-label"),
      feedback: document.getElementById("scout-feedback"),
      feedbackTitle: document.getElementById("scout-feedback-title"),
      feedbackCopy: document.getElementById("scout-feedback-copy"),
      chip: document.getElementById("scout-state-chip"),
      profileEmpty: document.getElementById("scout-profile-empty"),
      profileList: document.getElementById("scout-profile-list"),
      monitor: document.getElementById("scout-monitor"),
      subtabs: document.getElementById("scout-subtabs"),
      tabInk: document.getElementById("scout-tab-ink"),
      tabGames: document.getElementById("scout-tab-games"),
      tabOverview: document.getElementById("scout-tab-overview"),
      tabProfile: document.getElementById("scout-tab-profile"),
      tabGamesCount: document.getElementById("scout-tab-games-count"),
      tabOverviewCount: document.getElementById("scout-tab-overview-count"),
      tabProfileCount: document.getElementById("scout-tab-profile-count"),
      paneGames: document.getElementById("scout-pane-games"),
      paneOverview: document.getElementById("scout-pane-overview"),
      paneProfile: document.getElementById("scout-pane-profile"),
      formBadge: document.getElementById("scout-form-badge"),
      streakChip: document.getElementById("scout-streak-chip"),
      insights: document.getElementById("scout-insights"),
      kpiWdl: document.getElementById("scout-kpi-wdl"),
      kpiWinrate: document.getElementById("scout-kpi-winrate"),
      kpiAcc: document.getElementById("scout-kpi-acc"),
      kpiDelta: document.getElementById("scout-kpi-delta"),
      kpiElo: document.getElementById("scout-kpi-elo"),
      kpiAcpl: document.getElementById("scout-kpi-acpl"),
      kpiAnalyzed: document.getElementById("scout-kpi-analyzed"),
      kpiBlunders: document.getElementById("scout-kpi-blunders"),
      trend: document.getElementById("scout-trend"),
      trendEmpty: document.getElementById("scout-trend-empty"),
      phaseBars: document.getElementById("scout-phase-bars"),
      colorSplit: document.getElementById("scout-color-split"),
      openingsCard: document.getElementById("scout-openings-card"),
      classPills: document.getElementById("scout-class-pills"),
      openingsList: document.getElementById("scout-openings-list"),
      presets: document.getElementById("scout-presets"),
      batchScope: document.getElementById("scout-batch-scope"),
      analyzeAllBtn: document.getElementById("btn-scout-analyze-all"),
      analyzeAllLabel: document.getElementById("btn-scout-analyze-all-label"),
      cancelBatchBtn: document.getElementById("btn-scout-cancel-batch"),
      batchProgress: document.getElementById("scout-batch-progress"),
      batchPhase: document.getElementById("scout-batch-phase"),
      batchCount: document.getElementById("scout-batch-count"),
      batchFill: document.getElementById("scout-batch-fill"),
      filters: document.getElementById("scout-filters"),
      gamesList: document.getElementById("scout-games-list"),
      gamesEmpty: document.getElementById("scout-games-empty"),
    };

    this.wire();
  }

  wire() {
    this.refs.platformGroup?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-scout-platform]");
      if (!btn || this.fetching) return;
      this.setPlatform(btn.dataset.scoutPlatform || "chesscom");
      this.hideFeedback();
    });

    this.refs.form?.addEventListener("submit", (event) => {
      event.preventDefault();
      this.fetchPlayer();
    });

    // Green quick-fetch at the top of the Games list: same fetch as the
    // Profile form, but for the active tracked player without switching tabs.
    this.refs.quickFetchBtn?.addEventListener("click", () => {
      const player = this.monitor?.player;
      if (!player) return;
      this.fetchPlayer({ platform: player.platform, username: player.username });
    });

    this.refs.fetchMoreBtn?.addEventListener("click", () => this.fetchMore());

    this.refs.presets?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-scout-preset]");
      if (!btn || this.batchRunning) return;
      this.preset = btn.dataset.scoutPreset || "fast";
      for (const item of this.refs.presets.querySelectorAll("[data-scout-preset]")) {
        const active = item === btn;
        item.classList.toggle("is-active", active);
        item.setAttribute("aria-pressed", String(active));
      }
    });

    this.refs.batchScope?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-scout-scope]");
      if (!btn || this.batchRunning) return;
      this.batchScope = btn.dataset.scoutScope || "20";
      for (const item of this.refs.batchScope.querySelectorAll("[data-scout-scope]")) {
        const active = item === btn;
        item.classList.toggle("is-active", active);
        item.setAttribute("aria-pressed", String(active));
      }
      this.renderBatchControls(0, 0, 0);
    });

    this.refs.subtabs?.addEventListener("click", (event) => {
      const tab = event.target.closest("[data-scout-tab]");
      if (!tab) return;
      this.setSubTab(tab.dataset.scoutTab);
    });

    this.refs.subtabs?.addEventListener("keydown", (event) => {
      const tabs = [...(this.refs.subtabs?.querySelectorAll("[data-scout-tab]") || [])];
      const current = tabs.indexOf(document.activeElement);
      if (current < 0 || !tabs.length) return;
      const rtl = document.documentElement.dir === "rtl";
      const forwardKey = rtl ? "ArrowLeft" : "ArrowRight";
      const backwardKey = rtl ? "ArrowRight" : "ArrowLeft";
      let next = null;
      if (event.key === forwardKey) next = (current + 1) % tabs.length;
      else if (event.key === backwardKey) next = (current - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      if (next === null) return;
      event.preventDefault();
      tabs[next].focus();
      this.setSubTab(tabs[next].dataset.scoutTab);
    });

    if (this.refs.subtabs && "ResizeObserver" in window) {
      this.subtabObserver = new ResizeObserver(() => this.positionSubTabInk());
      this.subtabObserver.observe(this.refs.subtabs);
    }

    this.refs.analyzeAllBtn?.addEventListener("click", () => this.analyzeAllUnreviewed());
    this.refs.cancelBatchBtn?.addEventListener("click", () => this.cancelBatch());

    this.refs.filters?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-scout-filter]");
      if (!btn) return;
      this.filter = btn.dataset.scoutFilter || "all";
      for (const item of this.refs.filters.querySelectorAll("[data-scout-filter]")) {
        const active = item === btn;
        item.classList.toggle("is-active", active);
        item.setAttribute("aria-pressed", String(active));
      }
      this.renderGames();
    });

    this.refs.gamesList?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-scout-action]");
      if (!btn) return;
      const extId = btn.dataset.scoutGame;
      const action = btn.dataset.scoutAction;
      const row = this.games.find((g) => g.id === extId);
      if (!row) return;
      if (action === "analyze") this.analyzeOne(row);
      else if (action === "open" || action === "review") this.openGame(row, action === "review");
    });
  }

  setPlatform(platform) {
    this.platform = platform === "lichess" ? "lichess" : "chesscom";
    for (const item of this.refs.platformGroup?.querySelectorAll("[data-scout-platform]") || []) {
      const active = item.dataset.scoutPlatform === this.platform;
      item.classList.toggle("is-active", active);
      item.setAttribute("aria-pressed", String(active));
    }
  }

  syncProfileForm(player) {
    if (!player) return;
    if (player.platform) this.setPlatform(player.platform);
    if (this.refs.username && player.username) this.refs.username.value = player.username;
  }

  showFeedback(title, copy) {
    if (!this.refs.feedback) return;
    this.refs.feedback.hidden = false;
    if (this.refs.feedbackTitle) this.refs.feedbackTitle.textContent = title || "";
    if (this.refs.feedbackCopy) this.refs.feedbackCopy.textContent = copy || "";
  }

  hideFeedback() {
    if (this.refs.feedback) this.refs.feedback.hidden = true;
  }

  async refresh({ silent = false } = {}) {
    try {
      const data = await call("list_tracked_players");
      this.players = Array.isArray(data?.players) ? data.players : [];
      if (this.activePlayerKey && this.players.some((p) => p.player_key === this.activePlayerKey)) {
        await this.selectPlayer(this.activePlayerKey, { silent: true });
      } else if (this.players.length > 0) {
        await this.selectPlayer(this.players[0].player_key, { silent: true });
      } else {
        this.activePlayerKey = null;
        this.monitor = null;
        this.games = [];
        this.render();
      }
    } catch (error) {
      if (!silent) {
        this.notify({
          title: t("scout.fetch_error"),
          description: translateErrorMessage(errorMessage(error)),
          kind: "error",
        });
      }
    }
  }

  async refreshActiveMonitor() {
    if (!this.activePlayerKey) return;
    await this.selectPlayer(this.activePlayerKey, { silent: true });
  }

  refreshLocale() {
    this.render();
  }

  async fetchPlayer({ platform = null, username = null, limit = null } = {}) {
    if (this.fetching || this.batchRunning) return;
    const rawUser = String(username ?? this.refs.username?.value ?? "").trim();
    if (!rawUser) {
      this.refs.username?.focus();
      return;
    }
    const fetchPlatform = platform || this.platform;
    this.hideFeedback();
    this.fetching = true;
    this.syncFetchButton();
    const fetchLimit = Number(limit) > 0 ? Math.floor(Number(limit)) : Number(this.refs.limit?.value || 20);
    const timeClass = (this.refs.timeClass?.value || "").trim() || null;
    try {
      const data = await call("fetch_external_player", fetchPlatform, rawUser, fetchLimit, timeClass);
      this.players = Array.isArray(data.players) ? data.players : [];
      this.activePlayerKey = data.player?.player_key || null;
      this.monitor = data.monitor || null;
      this.games = Array.isArray(data.games) ? data.games : [];
      this.noMoreOlder = false;
      this.syncProfileForm(data.player);
      this.render();
      this.setSubTab("games");
      this.notify({
        title: t("scout.fetched_toast", { count: data.fetched_count ?? this.games.length }),
        description: t("scout.fetched_desc", {
          user: data.player?.username || rawUser,
          platform: platformLabel(fetchPlatform),
        }) + (data.partial || Number(data.skipped_count || 0) > 0
          ? ` ${t("scout.fetch_partial_note", { skipped: Number(data.skipped_count || 0) })}`
          : ""),
        kind: "success",
      });
    } catch (error) {
      const msg = translateErrorMessage(errorMessage(error));
      this.showFeedback(t("scout.fetch_error"), msg);
    } finally {
      this.fetching = false;
      this.syncFetchButton();
      this.syncFetchMoreButton();
    }
  }

  async fetchMore() {
    const player = this.monitor?.player;
    if (!player || this.fetching || this.batchRunning || this.noMoreOlder) return;
    const before = this.games.length;
    this.fetching = true;
    this.syncFetchButton();
    // shortcut: the speed filter is whatever the Profile form currently shows;
    // the original fetch settings are not persisted per tracked player.
    const timeClass = (this.refs.timeClass?.value || "").trim() || null;
    try {
      const data = await call(
        "fetch_external_player",
        player.platform,
        player.username,
        10,
        timeClass,
        before,
      );
      this.players = Array.isArray(data.players) ? data.players : this.players;
      this.activePlayerKey = data.player?.player_key || this.activePlayerKey;
      this.monitor = data.monitor || this.monitor;
      this.games = Array.isArray(data.games) ? data.games : this.games;
      const fetched = Number(data.fetched_count || 0);
      if (fetched < 10) this.noMoreOlder = true;
      this.render();
      const added = this.games.length - before;
      if (added > 0) {
        this.notify({
          title: t("scout.fetched_toast", { count: added }),
          description: t("scout.fetched_desc", {
            user: player.username,
            platform: platformLabel(player.platform),
          }) + (data.partial || Number(data.skipped_count || 0) > 0
            ? ` ${t("scout.fetch_partial_note", { skipped: Number(data.skipped_count || 0) })}`
            : ""),
          kind: "success",
        });
      } else {
        this.notify({
          title: t("scout.fetch_more_none"),
          description: `${player.username} · ${platformLabel(player.platform)}`,
          kind: "info",
        });
      }
    } catch (error) {
      this.notify({
        title: t("scout.fetch_error"),
        description: translateErrorMessage(errorMessage(error)),
        kind: "error",
      });
    } finally {
      this.fetching = false;
      this.syncFetchButton();
      this.syncFetchMoreButton();
    }
  }

  syncFetchButton() {
    const label = this.fetching ? t("scout.fetching_btn") : t("scout.fetch_btn");
    if (this.refs.fetchBtn) this.refs.fetchBtn.disabled = this.fetching;
    if (this.refs.quickFetchBtn) this.refs.quickFetchBtn.disabled = this.fetching;
    if (this.refs.fetchLabel) this.refs.fetchLabel.textContent = label;
    if (this.refs.quickFetchLabel) this.refs.quickFetchLabel.textContent = label;
    for (const button of this.refs.profileList?.querySelectorAll(".scout-profile-refetch, .scout-profile-remove") || []) {
      button.disabled = this.fetching || this.batchRunning;
    }
  }

  syncFetchMoreButton() {
    const btn = this.refs.fetchMoreBtn;
    if (!btn) return;
    // Storage keeps at most 100 games per player (oldest unanalyzed pruned).
    btn.hidden = this.noMoreOlder || !this.monitor?.player || this.games.length >= 100;
    btn.disabled = this.fetching || this.batchRunning;
    if (this.refs.fetchMoreLabel) {
      this.refs.fetchMoreLabel.textContent = this.fetching
        ? t("scout.fetching_btn")
        : t("scout.fetch_more_btn");
    }
  }

  async selectPlayer(playerKey, { silent = false } = {}) {
    if (!playerKey) return;
    try {
      const data = await call("get_player_monitor", playerKey);
      this.activePlayerKey = playerKey;
      this.monitor = data.monitor || null;
      this.games = Array.isArray(data.games) ? data.games : [];
      this.noMoreOlder = false;
      this.render();
    } catch (error) {
      if (!silent) {
        this.notify({
          title: t("scout.fetch_error"),
          description: translateErrorMessage(errorMessage(error)),
          kind: "error",
        });
      }
    }
  }

  async openGame(row, wantReview = false) {
    if (this.busy) return;
    this.busy = true;
    try {
      const state = await call("load_external_game", row.id);
      this.onOpen(state, { review: wantReview || Boolean(row.analyzed) });
    } catch (error) {
      this.notify({
        title: t("history.open_error"),
        description: translateErrorMessage(errorMessage(error)),
        kind: "error",
      });
    } finally {
      this.busy = false;
    }
  }

  setSubTab(name) {
    let next = ["games", "overview", "profile"].includes(name) ? name : "games";
    // Without a tracked profile there is nothing to list yet: land on Profile.
    if (!this.monitor?.player && next !== "profile") next = "profile";
    this.subTab = next;
    const tabs = [this.refs.tabGames, this.refs.tabOverview, this.refs.tabProfile].filter(Boolean);
    for (const tab of tabs) {
      const selected = tab.dataset.scoutTab === next;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    }
    const panes = [
      [this.refs.paneGames, "games"],
      [this.refs.paneOverview, "overview"],
      [this.refs.paneProfile, "profile"],
    ];
    for (const [pane, key] of panes) {
      if (!pane) continue;
      pane.hidden = next !== key;
      pane.classList.toggle("is-active", next === key);
    }
    requestAnimationFrame(() => this.positionSubTabInk());
  }

  positionSubTabInk() {
    const ink = this.refs.tabInk;
    const list = this.refs.subtabs;
    if (!ink || !list) return;
    const active = list.querySelector(".scout-subtab.is-active");
    if (!active) {
      ink.style.opacity = "0";
      return;
    }
    const listRect = list.getBoundingClientRect();
    const tabRect = active.getBoundingClientRect();
    if (!listRect.width || !tabRect.width) return;
    ink.style.opacity = "1";
    ink.style.left = `${tabRect.left - listRect.left}px`;
    ink.style.width = `${tabRect.width}px`;
  }

  scopedUnreviewedGames() {
    const limit = this.batchScope === "all" ? Infinity : Math.max(1, Number(this.batchScope) || 20);
    const slice = Number.isFinite(limit) ? this.games.slice(0, limit) : this.games;
    return slice.filter((g) => !g.analyzed && Number(g.total_plies) > 0);
  }

  async analyzeOne(row) {
    if (this.batchRunning || this.analyzingId) return;
    await this.runQueue([row], { showSingleToast: true });
  }

  async analyzeAllUnreviewed() {
    if (this.batchRunning || this.analyzingId) return;
    const queue = this.scopedUnreviewedGames();
    if (!queue.length) return;
    await this.runQueue(queue, { showSingleToast: false });
  }

  async cancelBatch() {
    if (!this.batchRunning) return;
    this.batchCancelled = true;
    if (this.isClientEngine() && this.wasm) {
      this.wasm.stop();
    } else {
      try {
        await call("cancel_external_review");
      } catch {
        // Ignore cancel errors.
      }
    }
  }

  async runQueue(queue, { showSingleToast = false } = {}) {
    if (!queue.length) return;
    this.batchRunning = true;
    this.batchCancelled = false;
    this.renderBatchControls(0, queue.length, 0);

    let completed = 0;
    let lastResult = null;
    try {
      for (let idx = 0; idx < queue.length; idx += 1) {
        if (this.batchCancelled) break;
        const row = queue[idx];
        this.analyzingId = row.id;
        this.renderGames();
        this.renderBatchControls(idx + 1, queue.length, 0);

        const res = this.isClientEngine() && this.wasm
          ? await this.analyzeViaWasm(row, (pct) => this.renderBatchControls(idx + 1, queue.length, pct))
          : await this.analyzeViaNative(row, (pct) => this.renderBatchControls(idx + 1, queue.length, pct));

        if (this.batchCancelled) break;
        if (res?.external_game) {
          completed += 1;
          lastResult = res;
          const idxInList = this.games.findIndex((g) => g.id === res.external_game.id);
          if (idxInList >= 0) this.games[idxInList] = res.external_game;
          if (res.monitor) this.monitor = res.monitor;
          this.updateTabCounts();
          this.renderMonitor();
          this.renderGames();
          this.renderPlayersStrip();
        }
      }
      if (!this.batchCancelled && completed > 0) {
        if (showSingleToast && lastResult?.external_game) {
          const g = lastResult.external_game;
          this.notify({
            title: t("scout.analyzed_toast"),
            description: t("scout.analyzed_desc", {
              acc: g.player_accuracy != null ? Number(g.player_accuracy).toFixed(1) : "—",
              elo: g.player_estimated_elo ?? "—",
            }),
            kind: "success",
          });
        } else {
          this.notify({
            title: t("scout.batch_done_toast"),
            description: t("scout.batch_done_desc", { count: completed }),
            kind: "success",
          });
        }
      }
    } catch (error) {
      if (!this.batchCancelled) {
        this.notify({
          title: t("scout.analyze_error"),
          description: translateErrorMessage(errorMessage(error)),
          kind: "error",
        });
      }
    } finally {
      this.analyzingId = null;
      this.batchRunning = false;
      this.batchCancelled = false;
      this.renderBatchControls(0, 0, 0);
      this.renderMonitor();
      this.renderGames();
    }
  }

  async analyzeViaWasm(row, onProgress) {
    if (!this.wasm.available) {
      await this.wasm.start();
    }
    const plan = await call("prepare_external_review", row.id, this.preset, { use_book: true });
    const terminals = new Set(plan.terminal_positions || []);
    const positions = (plan.needed_positions || []).filter((i) => !terminals.has(i));
    const evals = {};
    const confirmEvals = {};
    let total = Math.max(1, positions.length);
    for (let step = 0; step < positions.length; step += 1) {
      if (this.batchCancelled) return null;
      const index = positions[step];
      const result = await this.wasm.runReviewSearch(plan.fens[index], plan.base_depth, plan.multipv || 3);
      if (this.batchCancelled || !result) return null;
      evals[index] = result;
      onProgress(Math.round(((step + 1) / total) * 100));
    }
    const confirmation = await call("find_external_confirm_positions", row.id, this.preset, evals, {
      use_book: true,
      expected_signature: plan.signature,
    });
    const pending = (confirmation.positions || []).filter((item) => !terminals.has(item.index));
    if (pending.length) {
      total += pending.length;
      for (let step = 0; step < pending.length; step += 1) {
        if (this.batchCancelled) return null;
        const item = pending[step];
        const result = await this.wasm.runReviewSearch(item.fen, confirmation.confirm_depth, plan.multipv || 3);
        if (this.batchCancelled || !result) return null;
        confirmEvals[item.index] = result;
        onProgress(Math.round(((positions.length + step + 1) / total) * 100));
      }
    }
    return await call("complete_external_review", row.id, this.preset, evals, {
      use_book: true,
      confirm_evals: confirmEvals,
      expected_signature: plan.signature,
    });
  }

  async analyzeViaNative(row, onProgress) {
    await call("start_external_review", row.id, this.preset, { use_book: true });
    while (!this.batchCancelled) {
      await new Promise((resolve) => window.setTimeout(resolve, 260));
      const snap = await call("get_external_review_status");
      const pct = Number(snap?.progress?.percent || 0);
      onProgress(pct);
      if (snap?.status === "complete") return snap;
      if (snap?.status === "cancelled") return null;
      if (snap?.status === "failed") {
        throw new Error(snap.error || "Stockfish review failed.");
      }
    }
    return null;
  }

  renderBatchControls(gameIndex, gameTotal, gamePct) {
    const running = this.batchRunning;
    if (this.refs.batchProgress) this.refs.batchProgress.hidden = !running;
    if (this.refs.cancelBatchBtn) this.refs.cancelBatchBtn.hidden = !running;
    if (this.refs.batchScope) {
      for (const item of this.refs.batchScope.querySelectorAll("[data-scout-scope]")) {
        item.disabled = running;
      }
    }
    if (this.refs.analyzeAllBtn) {
      const queueCount = this.scopedUnreviewedGames().length;
      this.refs.analyzeAllBtn.disabled = running || queueCount === 0;
      if (this.refs.analyzeAllLabel) {
        this.refs.analyzeAllLabel.textContent =
          this.batchScope === "all"
            ? t("scout.analyze_all_btn", { count: queueCount })
            : t("scout.analyze_scope_btn", { count: queueCount });
      }
    }
    if (running) {
      if (this.refs.batchPhase) {
        this.refs.batchPhase.textContent = t("scout.analyzing_batch", {
          done: gameIndex,
          total: gameTotal,
        });
      }
      if (this.refs.batchCount) {
        this.refs.batchCount.textContent = `${Math.round(gamePct)}%`;
      }
      if (this.refs.batchFill) {
        const overall = gameTotal > 0 ? ((gameIndex - 1 + gamePct / 100) / gameTotal) * 100 : 0;
        this.refs.batchFill.style.width = `${Math.max(2, Math.min(100, overall)).toFixed(1)}%`;
      }
    }
  }

  updateTabCounts() {
    const analyzedCount = this.games.filter((g) => Boolean(g.analyzed)).length;
    if (this.refs.tabGamesCount) {
      this.refs.tabGamesCount.textContent = String(this.games.length);
    }
    if (this.refs.tabOverviewCount) {
      this.refs.tabOverviewCount.textContent = `${analyzedCount}/${this.games.length}`;
    }
    if (this.refs.tabProfileCount) {
      this.refs.tabProfileCount.textContent = String(this.players.length);
    }
  }

  render() {
    const hasMonitor = Boolean(this.monitor && this.monitor.player);
    if (this.refs.monitor) this.refs.monitor.hidden = !hasMonitor;
    if (this.refs.chip) {
      this.refs.chip.textContent = hasMonitor
        ? t("scout.chip_synced", { count: this.games.length })
        : t("scout.chip_idle");
    }
    this.updateTabCounts();
    this.renderPlayersStrip();
    this.setSubTab(this.subTab);
    if (hasMonitor) {
      this.renderMonitor();
      this.renderGames();
      this.renderBatchControls(0, 0, 0);
    }
  }

  renderPlayersStrip() {
    const list = this.refs.profileList;
    if (!list) return;
    list.replaceChildren();
    if (this.refs.profileEmpty) this.refs.profileEmpty.hidden = this.players.length > 0;
    for (const player of this.players) {
      const isActive = player.player_key === this.activePlayerKey;
      const row = el("div", `scout-profile-row${isActive ? " is-active" : ""}`);

      const main = el("button", "scout-profile-main");
      main.type = "button";
      if (isActive) main.setAttribute("aria-current", "true");
      const badge = el("span", "scout-profile-badge", platformShort(player.platform));
      const copy = el("span", "scout-profile-copy");
      const displayName = player.display_name || player.username || "—";
      const name = el("span", "scout-profile-name", displayName);
      const total = Number(player.total_games || 0);
      const analyzed = Number(player.analyzed_games || 0);
      const userPart =
        player.username && player.username !== displayName ? `${player.username} · ` : "";
      let meta = `${userPart}${total} ${t("scout.tab_games").toLowerCase()} · ${analyzed}/${total}`;
      if (player.avg_accuracy != null) meta += ` · ${Number(player.avg_accuracy).toFixed(1)}%`;
      const metaEl = el("span", "scout-profile-meta", meta);
      copy.append(name, metaEl);
      main.append(badge, copy);
      main.addEventListener("click", async () => {
        if (this.fetching || this.batchRunning) return;
        await this.selectPlayer(player.player_key, { silent: true });
        if (this.activePlayerKey === player.player_key) {
          this.syncProfileForm(this.monitor?.player || player);
          this.setSubTab("games");
        }
      });

      const refetch = el("button", "scout-profile-refetch");
      refetch.type = "button";
      refetch.disabled = this.fetching || this.batchRunning;
      const refetchLabel = t("scout.profile_refetch", { user: player.username || player.display_name || "" });
      refetch.setAttribute("aria-label", refetchLabel);
      refetch.title = refetchLabel;
      refetch.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-reset" /></svg>';
      refetch.addEventListener("click", (event) => {
        event.stopPropagation();
        if (this.fetching || this.batchRunning) return;
        this.fetchPlayer({
          platform: player.platform,
          username: player.username,
          limit: Number(player.total_games) || Number(this.refs.limit?.value || 20),
        });
      });

      const remove = el("button", "scout-profile-remove");
      remove.type = "button";
      remove.disabled = this.fetching || this.batchRunning;
      remove.setAttribute("aria-label", t("scout.profile_remove", { user: player.username || player.display_name || "" }));
      remove.title = t("scout.profile_remove", { user: player.username || "" });
      remove.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-x" /></svg>';
      remove.addEventListener("click", (event) => {
        event.stopPropagation();
        this.removePlayer(player);
      });

      row.append(main);
      if (isActive) row.append(el("span", "scout-profile-active", t("scout.profile_active")));
      row.append(refetch, remove);
      list.append(row);
    }
  }

  async removePlayer(player) {
    if (!player?.player_key || this.fetching || this.batchRunning) return;
    const label = player.display_name || player.username || "";
    const confirmed = await askConfirm(this.confirmDialog, {
      eyebrow: t("nav.scout"),
      title: t("scout.profile_remove_title"),
      copy: t("scout.profile_remove_copy", { user: label }),
      acceptLabel: t("scout.profile_remove_btn"),
    });
    if (!confirmed) return;
    try {
      const data = await call("delete_tracked_player", player.player_key);
      this.players = Array.isArray(data?.players) ? data.players : this.players.filter((p) => p.player_key !== player.player_key);
      if (this.activePlayerKey === player.player_key) {
        this.activePlayerKey = null;
        this.monitor = null;
        this.games = [];
        if (this.players.length > 0) {
          await this.selectPlayer(this.players[0].player_key, { silent: true });
          return;
        }
      }
      this.render();
      this.notify({ title: t("scout.profile_removed_toast"), description: label, kind: "info" });
    } catch (error) {
      this.notify({
        title: t("scout.fetch_error"),
        description: translateErrorMessage(errorMessage(error)),
        kind: "error",
      });
    }
  }

  renderMonitor() {
    const mon = this.monitor;
    if (!mon || !mon.player) return;
    const s = mon.summary || {};
    const form = mon.form || {};

    if (this.refs.formBadge) {
      const status = form.status || "pending";
      this.refs.formBadge.textContent = t(`scout.form_${status}`);
      this.refs.formBadge.dataset.status = status;
    }
    if (this.refs.streakChip) {
      const st = form.streak;
      if (st && st.count >= 2) {
        this.refs.streakChip.hidden = false;
        this.refs.streakChip.textContent = t(`scout.streak_${st.type}`, { count: st.count });
        this.refs.streakChip.dataset.streak = st.type;
      } else {
        this.refs.streakChip.hidden = true;
      }
    }
    if (this.refs.insights) {
      this.refs.insights.replaceChildren();
      for (const item of form.insights || []) {
        const li = el("li", `scout-insight is-${item.tone || "info"}`, insightText(item));
        this.refs.insights.append(li);
      }
    }

    if (this.refs.kpiWdl) {
      this.refs.kpiWdl.textContent = `${s.wins || 0} / ${s.draws || 0} / ${s.losses || 0}`;
    }
    if (this.refs.kpiWinrate) {
      this.refs.kpiWinrate.textContent = s.win_rate != null ? t("scout.kpi_winrate", { pct: s.win_rate }) : "—";
    }
    if (this.refs.kpiAcc) {
      this.refs.kpiAcc.textContent = s.avg_accuracy != null ? `${Number(s.avg_accuracy).toFixed(1)}%` : "—";
    }
    if (this.refs.kpiDelta) {
      if (s.accuracy_delta != null && Math.abs(s.accuracy_delta) >= 0.5) {
        this.refs.kpiDelta.textContent = s.accuracy_delta > 0
          ? t("scout.kpi_delta_up", { delta: Math.abs(s.accuracy_delta).toFixed(1) })
          : t("scout.kpi_delta_down", { delta: Math.abs(s.accuracy_delta).toFixed(1) });
      } else if (s.recent_accuracy != null) {
        this.refs.kpiDelta.textContent = t("scout.kpi_delta_flat", { acc: Number(s.recent_accuracy).toFixed(1) });
      } else {
        this.refs.kpiDelta.textContent = "—";
      }
    }
    if (this.refs.kpiElo) {
      this.refs.kpiElo.textContent = s.avg_estimated_elo != null
        ? `${s.avg_estimated_elo}${s.peak_estimated_elo ? ` / ${s.peak_estimated_elo}` : ""}`
        : "—";
    }
    if (this.refs.kpiAcpl) {
      this.refs.kpiAcpl.textContent = s.avg_acpl != null ? t("scout.kpi_acpl", { acpl: s.avg_acpl }) : "—";
    }
    if (this.refs.kpiAnalyzed) {
      this.refs.kpiAnalyzed.textContent = `${s.analyzed_games || 0} / ${s.total_games || 0}`;
    }
    if (this.refs.kpiBlunders) {
      this.refs.kpiBlunders.textContent = s.blunders_per_game != null
        ? t("scout.kpi_blunders", { rate: Number(s.blunders_per_game).toFixed(1) })
        : "—";
    }

    this.renderTrend(mon.trend || []);
    this.renderPhases(mon.phases || {}, mon.by_color || {});
    this.renderOpeningsAndClasses(mon.top_openings || [], mon.classifications || {}, s.analyzed_games || 0);
  }

  renderTrend(points) {
    const svg = this.refs.trend;
    if (!svg) return;
    svg.replaceChildren();
    const rows = (points || []).filter((pt) => pt.accuracy != null || pt.estimated_elo != null);
    svg.hidden = rows.length === 0;
    if (this.refs.trendEmpty) this.refs.trendEmpty.hidden = rows.length > 0;
    if (!rows.length) return;

    const width = 320;
    const height = 96;
    const padX = 34;
    const padRight = 18;
    const padY = 14;
    const plotW = width - padX - padRight;
    const x = (i) => (rows.length === 1 ? padX + plotW / 2 : padX + (i / (rows.length - 1)) * plotW);

    for (const [ratio, label] of [[0, "100%"], [0.5, "50%"], [1, "0%"]]) {
      const yPos = padY + ratio * (height - padY * 2);
      svg.append(svgEl("line", { x1: padX, x2: width - padRight, y1: yPos, y2: yPos, class: "history-trend-grid" }));
      const txt = svgEl("text", { x: 4, y: yPos + 3, fill: "#8d99a5", "font-size": "8.5", "font-family": "var(--font-mono)" });
      txt.textContent = label;
      svg.append(txt);
    }

    const elos = rows.map((r) => Number(r.estimated_elo)).filter((v) => Number.isFinite(v));
    const eloMin = elos.length ? Math.min(...elos) : 0;
    const eloMax = elos.length ? Math.max(...elos) : 0;
    const eloSpan = eloMax - eloMin || 1;
    const accY = (v) => padY + (1 - Math.max(0, Math.min(100, v)) / 100) * (height - padY * 2);
    const eloY = (v) => (eloMax === eloMin ? height / 2 : height - padY - ((v - eloMin) / eloSpan) * (height - padY * 2));

    const drawSeries = (getter, yFn, lineClass, dotClass) => {
      const pts = [];
      rows.forEach((pt, i) => {
        const val = getter(pt);
        if (!Number.isFinite(val)) return;
        const px = x(i);
        const py = yFn(val);
        pts.push(`${px.toFixed(1)},${py.toFixed(1)}`);
        const dot = svgEl("circle", { cx: px, cy: py, r: rows.length <= 2 ? 3.5 : 2.8, class: `history-trend-dot ${dotClass}` });
        const title = svgEl("title");
        title.textContent = `vs ${pt.opponent} · ${formatDate(pt.played_at)} · ${Math.round(val)}`;
        dot.append(title);
        svg.append(dot);
      });
      if (pts.length > 1) svg.append(svgEl("polyline", { points: pts.join(" "), class: lineClass }));
    };

    drawSeries((p) => (p.accuracy != null ? Number(p.accuracy) : NaN), accY, "history-trend-line-accuracy", "history-trend-dot-accuracy");
    drawSeries((p) => (p.estimated_elo != null ? Number(p.estimated_elo) : NaN), eloY, "history-trend-line-elo", "history-trend-dot-elo");
  }

  renderPhases(phases, byColor) {
    const bars = this.refs.phaseBars;
    if (bars) {
      bars.replaceChildren();
      for (const phase of ["opening", "middlegame", "endgame"]) {
        const acc = phases[phase]?.accuracy;
        const row = el("div", "scout-phase-row");
        const head = el("div", "scout-phase-head");
        head.append(
          el("span", "scout-phase-name", translatePhase(phase)),
          el("span", "scout-phase-val", acc != null ? `${Number(acc).toFixed(1)}%` : "—"),
        );
        const track = el("div", "scout-phase-track");
        const fill = el("span", `scout-phase-fill is-${phase}`);
        fill.style.width = acc != null ? `${Math.max(4, Math.min(100, Number(acc)))}%` : "0%";
        track.append(fill);
        row.append(head, track);
        bars.append(row);
      }
    }

    const colorEl = this.refs.colorSplit;
    if (colorEl) {
      colorEl.replaceChildren();
      for (const [color, labelKey] of [["white", "scout.color_white_acc"], ["black", "scout.color_black_acc"]]) {
        const info = byColor[color] || {};
        const chip = el("div", `scout-color-chip is-${color}`);
        chip.append(
          el("span", "scout-color-label", t(labelKey)),
          el("strong", "scout-color-val", info.avg_accuracy != null ? `${Number(info.avg_accuracy).toFixed(1)}%` : `${info.wins || 0}-${info.draws || 0}-${info.losses || 0}`),
        );
        colorEl.append(chip);
      }
    }
  }

  renderOpeningsAndClasses(openings, counts, analyzedCount) {
    const card = this.refs.openingsCard;
    if (!card) return;
    const hasContent = openings.length > 0 || analyzedCount > 0;
    card.hidden = !hasContent;
    if (!hasContent) return;

    if (this.refs.classPills) {
      this.refs.classPills.replaceChildren();
      if (analyzedCount > 0) {
        for (const [key, sym] of [["brilliant", "!!"], ["great", "!"], ["inaccuracy", "?!"], ["mistake", "?"], ["blunder", "??"]]) {
          const cnt = Number(counts[key] || 0);
          const pill = el("span", `scout-class-pill review-class-${key}`, `${sym} ${cnt}`);
          this.refs.classPills.append(pill);
        }
      }
    }

    if (this.refs.openingsList) {
      this.refs.openingsList.replaceChildren();
      for (const op of openings.slice(0, 5)) {
        const row = el("div", "scout-opening-row");
        const left = el("div", "scout-opening-name");
        if (op.eco) left.append(el("span", "opening-eco", op.eco));
        left.append(el("span", null, op.name || "—"));
        const right = el(
          "span",
          "scout-opening-stats",
          `${op.games}g · ${op.win_rate != null ? `${op.win_rate}%` : "—"}${op.avg_accuracy != null ? ` · ${op.avg_accuracy}%` : ""}`,
        );
        row.append(left, right);
        this.refs.openingsList.append(row);
      }
    }
  }

  filteredGames() {
    if (this.filter === "analyzed") return this.games.filter((g) => Boolean(g.analyzed));
    if (this.filter === "unanalyzed") return this.games.filter((g) => !g.analyzed);
    if (this.filter === "win") return this.games.filter((g) => g.player_result === "win");
    if (this.filter === "loss") return this.games.filter((g) => g.player_result === "loss");
    return this.games;
  }

  renderGames() {
    this.syncFetchMoreButton();
    const list = this.refs.gamesList;
    if (!list) return;
    list.replaceChildren();
    const visible = this.filteredGames();
    if (this.refs.gamesEmpty) this.refs.gamesEmpty.hidden = visible.length > 0;
    if (!visible.length) return;

    const frag = document.createDocumentFragment();
    for (const row of visible) {
      frag.append(this.buildGameRow(row));
    }
    list.append(frag);
  }

  buildGameRow(row) {
    const article = el("article", "history-row scout-game-row");
    if (this.analyzingId === row.id) article.classList.add("is-analyzing");

    const top = el("div", "history-row-top");
    top.append(
      el("span", "history-mode-badge", timeClassLabel(row.time_class) || platformShort(row.platform)),
      el("span", "history-tc-pill", row.time_control || "—"),
      el("span", "history-row-date", formatDate(row.played_at) || ""),
    );
    const resKey = row.player_result === "win" ? "win" : row.player_result === "loss" ? "loss" : "draw";
    top.append(
      el("span", `history-result-badge scout-outcome is-${resKey}`, t(`scout.result_${resKey}`)),
    );

    const wText = `${row.white_name || "White"}${row.white_rating ? ` (${row.white_rating})` : ""}`;
    const bText = `${row.black_name || "Black"}${row.black_rating ? ` (${row.black_rating})` : ""}`;
    const title = el("p", "history-row-title");
    title.append(
      el("span", row.player_color === "white" ? "scout-self-player" : null, wText),
      el("span", "vs", "vs"),
      el("span", row.player_color === "black" ? "scout-self-player" : null, bText),
    );

    const meta = el("p", "history-row-meta");
    if (row.opening_eco || row.opening_name) {
      meta.append(el("span", null, [row.opening_eco, row.opening_name].filter(Boolean).join(" · ")));
    }
    const plyCount = row.total_plies || 0;
    meta.append(
      el("span", null, plyCount === 1 ? t("status.plies_count_one") : t("status.plies_count_other", { count: plyCount })),
    );
    if (row.termination) meta.append(el("span", "history-reason", row.termination));

    article.append(top, title, meta);

    if (row.analyzed) {
      const pills = el("div", "history-review-pills");
      if (row.player_accuracy != null) {
        pills.append(el("span", "history-review-pill is-white", `${Number(row.player_accuracy).toFixed(1)}%`));
      }
      if (row.player_estimated_elo != null) {
        pills.append(el("span", "history-review-pill", `≈${row.player_estimated_elo}`));
      }
      if (row.player_acpl != null) {
        pills.append(el("span", "history-review-pill", `ACPL ${Number(row.player_acpl).toFixed(0)}`));
      }
      if (Number(row.blunder_count) > 0) {
        pills.append(el("span", "history-review-pill scout-pill-blunder", `?? ${row.blunder_count}`));
      }
      if (Number(row.brilliant_count) > 0) {
        pills.append(el("span", "history-review-pill is-brilliant", `!! ${row.brilliant_count}`));
      }
      article.append(pills);
    }

    const actions = el("div", "history-row-actions");
    const analyzeBtn = el(
      "button",
      "btn btn-quiet btn-compact",
      row.analyzed ? t("scout.reanalyze_one") : t("scout.analyze_one"),
    );
    analyzeBtn.type = "button";
    analyzeBtn.dataset.scoutAction = "analyze";
    analyzeBtn.dataset.scoutGame = row.id;
    analyzeBtn.disabled = this.batchRunning || Boolean(this.analyzingId);

    const openBtn = el(
      "button",
      "btn btn-primary btn-compact",
      row.analyzed ? t("scout.view_review") : t("scout.open_game"),
    );
    openBtn.type = "button";
    openBtn.dataset.scoutAction = row.analyzed ? "review" : "open";
    openBtn.dataset.scoutGame = row.id;

    actions.append(analyzeBtn, openBtn);
    article.append(actions);
    return article;
  }
}
