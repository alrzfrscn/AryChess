/** Opening Explorer: book continuations for the viewed ply plus an ECO browser.
 * Chess facts come from the bundled trie through the bridge; this module only
 * renders them and turns a click into a board move or a study line. */

import { bridgeMode, call, getJson } from "./api.js";
import { t } from "./i18n.js";
import { Chess } from "../vendor/chess.js/chess.js";
import { app, canHumanMove, START_FEN } from "./state.js";
import { el } from "./ui.js";

export class OpeningExplorer {
  constructor({ onPlay, onStudyLine, onHoverArrow, onClearArrow, standalone = false, ids = {} } = {}) {
    this.onPlay = onPlay || (() => {});
    this.onStudyLine = onStudyLine || (() => {});
    this.onHoverArrow = onHoverArrow || (() => {});
    this.onClearArrow = onClearArrow || (() => {});
    // Standalone (Training) instances keep their own UCI line from the
    // start position instead of following the viewed game ply.
    this.standalone = Boolean(standalone);
    this.line = [];

    this.game = null;
    this.key = "";
    this.token = 0;
    this.data = null;
    this.searchToken = 0;
    this.dirty = false;
    this.refreshTimer = null;
    this.debounceMs = this.debounceMs ?? 250;
    this.roomLocked = false;

    const id = (key, fallback) => document.getElementById(ids[key] || fallback);
    this.refs = {
      card: id("card", "opening-card"),
      toggle: id("toggle", "opening-toggle"),
      toggleSub: id("toggleSub", "opening-toggle-sub"),
      body: id("body", "opening-body"),
      eco: id("eco", "opening-eco"),
      name: id("name", "opening-name"),
      variation: id("variation", "opening-variation"),
      continuations: id("continuations", "opening-continuations"),
      empty: id("empty", "opening-empty"),
      form: id("form", "opening-search-form"),
      input: id("input", "opening-search-input"),
      results: id("results", "opening-results"),
      reset: ids.reset ? document.getElementById(ids.reset) : null,
      back: ids.back ? document.getElementById(ids.back) : null,
      lineText: ids.lineText ? document.getElementById(ids.lineText) : null,
    };

    this.wire();
  }

  wire() {
    this.refs.toggle?.addEventListener("click", () => {
      if (this.isRoomLocked()) {
        this.setExpanded(false);
        return;
      }
      this.setExpanded(!this.isExpanded());
    });

    this.refs.continuations?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-uci]");
      if (!button) return;
      const item = (this.data?.continuations || []).find((move) => move.uci === button.dataset.uci);
      this.clearArrow();
      if (item) this.choose(item);
    });
    this.refs.continuations?.addEventListener("pointerover", (event) => {
      const button = event.target.closest("[data-from]");
      if (!button) return;
      if (event.relatedTarget && button.contains(event.relatedTarget)) return;
      this.onHoverArrow({ orig: button.dataset.from, dest: button.dataset.to });
    });
    this.refs.continuations?.addEventListener("pointerout", (event) => {
      const button = event.target.closest("[data-from]");
      if (!button) return;
      if (event.relatedTarget && button.contains(event.relatedTarget)) return;
      this.clearArrow();
    });
    this.refs.continuations?.addEventListener("focusin", (event) => {
      const button = event.target.closest("[data-from]");
      if (button) this.onHoverArrow({ orig: button.dataset.from, dest: button.dataset.to });
    });
    this.refs.continuations?.addEventListener("focusout", () => this.clearArrow());

    this.refs.form?.addEventListener("submit", (event) => {
      event.preventDefault();
      this.search();
    });
    this.refs.results?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-line]");
      if (!button) return;
      this.study(button.dataset.line.split(" ").filter(Boolean), button.dataset.label);
      if (this.standalone) this.refresh();
    });
    this.refs.reset?.addEventListener("click", () => this.resetLine());
    this.refs.back?.addEventListener("click", () => this.backLine());
  }

  resetLine() {
    if (!this.standalone) return;
    this.line = [];
    if (this.refs.results) {
      this.refs.results.hidden = true;
      this.refs.results.replaceChildren();
    }
    this.study([]);
    this.refresh();
  }

  backLine() {
    if (!this.standalone || !this.line.length) return;
    this.line = this.line.slice(0, -1);
    this.study(this.line);
    this.refresh();
  }

  clearArrow() {
    this.onClearArrow();
  }

  isRoomLocked() {
    return !this.standalone && Boolean(this.game?.room);
  }

  isExpanded() {
    if (this.refs.body) return !this.refs.body.hidden;
    return this.refs.toggle?.getAttribute("aria-expanded") !== "false";
  }

  setExpanded(expanded) {
    const open = Boolean(expanded) && !this.isRoomLocked();
    this.refs.toggle?.setAttribute("aria-expanded", String(open));
    if (this.refs.body) this.refs.body.hidden = !open;
    if (open) this.refreshIfDirty();
  }

  isVisible() {
    if (this.isRoomLocked()) return false;
    if (this.refs.body?.hidden) return false;
    if (this.standalone) return true;
    if (typeof document !== "undefined" && document.getElementById("panel-moves")?.hidden) return false;
    if (app.activeTab && app.activeTab !== "moves") return false;
    return true;
  }

  cancelPendingRefresh() {
    if (this.refreshTimer != null) {
      clearTimeout(this.refreshTimer);
      this.refreshTimer = null;
    }
  }

  scheduleRefresh() {
    this.cancelPendingRefresh();
    if (!this.isVisible()) {
      this.dirty = true;
      return;
    }
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      if (!this.isVisible()) {
        this.dirty = true;
        return;
      }
      void this.refresh();
    }, this.debounceMs ?? 250);
  }

  refreshIfDirty() {
    if (!this.dirty || !this.isVisible()) return;
    this.cancelPendingRefresh();
    void this.refresh();
  }

  setGame(game) {
    this.game = game;
    if (this.standalone) return;
    const key = game ? `${game.game_id}:${game.ply}` : "";
    const locked = this.isRoomLocked();
    if (locked) {
      if (!this.roomLocked) {
        this.cancelPendingRefresh();
        this.token++;
        this.dirty = false;
      }
      this.roomLocked = true;
      this.key = "";
      this.refs.toggle?.setAttribute("aria-expanded", "false");
      if (this.refs.toggle) this.refs.toggle.disabled = true;
      if (this.refs.body) this.refs.body.hidden = true;
      return;
    }
    this.roomLocked = false;
    if (this.refs.toggle) this.refs.toggle.disabled = false;
    if (key === this.key) return;
    this.key = key;
    this.scheduleRefresh();
  }

  usesStatelessGet() {
    return bridgeMode() === "http" && Boolean(app.apiInfo?.capabilities?.stateless_get);
  }

  async refresh() {
    if (this.isRoomLocked()) {
      this.dirty = false;
      return;
    }
    if (!this.standalone && !this.isVisible()) {
      this.dirty = true;
      return;
    }
    this.dirty = false;
    this.cancelPendingRefresh();
    const token = ++this.token;
    try {
      let data;
      if (this.standalone) {
        const moves = this.prefix().join(" ");
        if (bridgeMode() === "http") {
          const params = new URLSearchParams();
          if (moves) params.set("moves", moves);
          const query = params.toString();
          try {
            data = await getJson(query ? `/api/openings/explore?${query}` : "/api/openings/explore");
          } catch (error) {
            if (error && error.status === 404) {
              try {
                data = await call("get_opening_explorer", moves, null);
              } catch {
                data = await call("get_opening_explorer");
              }
            } else {
              throw error;
            }
          }
        } else {
          try {
            data = await call("get_opening_explorer", moves, null);
          } catch {
            data = await call("get_opening_explorer");
          }
        }
      } else if (this.usesStatelessGet()) {
        const params = new URLSearchParams();
        const moves = this.prefix().join(" ");
        if (moves) params.set("moves", moves);
        if (this.game?.start_fen) params.set("start_fen", this.game.start_fen);
        const query = params.toString();
        try {
          data = await getJson(query ? `/api/openings/explore?${query}` : "/api/openings/explore");
        } catch (error) {
          if (error && error.status === 404) {
            data = await call("get_opening_explorer");
          } else {
            throw error;
          }
        }
      } else {
        data = await call("get_opening_explorer");
      }
      if (token !== this.token) return;
      this.data = data || null;
      this.render();
    } catch (error) {
      console.warn("Opening explorer unavailable", error);
    }
  }

  /** Moves seen up to the viewed ply; the prefix a continuation extends. */
  prefix() {
    if (this.standalone) return [...this.line];
    const moves = this.game?.moves || [];
    return moves.slice(0, this.game?.ply ?? 0).map((move) => move.uci);
  }

  choose(item) {
    if (this.standalone) {
      this.line = this.prefix().concat(item.uci);
      this.study(this.line, item.full_name);
      this.refresh();
      return;
    }
    const game = this.game;
    const live = Boolean(game && game.is_viewing_live && canHumanMove(game));
    if (live) {
      this.onPlay(item.uci);
      return;
    }
    this.study(this.prefix().concat(item.uci), item.full_name);
  }

  /** Load a UCI line on the table as a study game. */
  study(uciLine, label = "") {
    if (this.standalone) this.line = [...uciLine];
    // chess.js returns an empty PGN for a zero-move line; signal a reset instead.
    const pgn = uciLine.length ? this.buildPgn(uciLine) : "";
    if (pgn === null) return;
    this.onStudyLine(pgn, label);
  }

  buildPgn(uciLine) {
    try {
      const startFen = this.standalone ? START_FEN : this.game?.start_fen || START_FEN;
      const chess = new Chess(startFen);
      if (startFen !== START_FEN) {
        chess.setHeader("SetUp", "1");
        chess.setHeader("FEN", startFen);
      }
      for (const uci of uciLine) {
        const text = String(uci);
        const move = chess.move({
          from: text.slice(0, 2),
          to: text.slice(2, 4),
          promotion: text.slice(4, 5) || undefined,
        });
        if (!move) return null;
      }
      return chess.pgn();
    } catch {
      return null;
    }
  }

  sanLine() {
    try {
      const chess = new Chess(START_FEN);
      const sans = [];
      for (const uci of this.line) {
        const text = String(uci);
        const move = chess.move({
          from: text.slice(0, 2),
          to: text.slice(2, 4),
          promotion: text.slice(4, 5) || undefined,
        });
        if (!move) return this.line.join(" ");
        sans.push(move.san);
      }
      return sans
        .map((san, index) => (index % 2 === 0 ? `${index / 2 + 1}. ${san}` : san))
        .join(" ");
    } catch {
      return this.line.join(" ");
    }
  }

  async search() {
    const query = (this.refs.input?.value || "").trim();
    if (!query) {
      if (this.refs.results) {
        this.refs.results.hidden = true;
        this.refs.results.replaceChildren();
      }
      return;
    }
    const token = ++this.searchToken;
    try {
      let data;
      if (this.usesStatelessGet()) {
        const params = new URLSearchParams({ q: query, eco: "", limit: "30" });
        try {
          data = await getJson(`/api/openings/search?${params.toString()}`);
        } catch (error) {
          if (error && error.status === 404) {
            data = await call("search_openings", query, "", 30);
          } else {
            throw error;
          }
        }
      } else {
        data = await call("search_openings", query, "", 30);
      }
      if (token !== this.searchToken) return;
      this.renderResults(data?.openings || []);
    } catch (error) {
      console.warn("Opening search failed", error);
    }
  }

  render() {
    const data = this.data || {};
    const current = data.current || {};
    const name = current.full_name || current.name || t("status.initial_position");
    if (this.refs.eco) this.refs.eco.textContent = current.eco || "—";
    if (this.refs.name) this.refs.name.textContent = name;
    if (this.refs.variation) {
      this.refs.variation.textContent = current.variation
        ? current.variation
        : current.last_book_ply
          ? t("moves.explorer_plies_deep", { count: current.last_book_ply })
          : data.transposed
            ? t("moves.explorer_transposed")
            : t("moves.explorer_book_hint");
    }
    if (this.refs.toggleSub) {
      this.refs.toggleSub.textContent = current.eco ? `${current.eco} · ${name}` : name;
    }
    if (this.refs.lineText) {
      this.refs.lineText.textContent = this.standalone
        ? this.line.length
          ? this.sanLine()
          : t("training.line_empty")
        : "";
    }
    if (this.refs.back) this.refs.back.disabled = !this.line.length;
    if (this.refs.reset) this.refs.reset.disabled = !this.line.length;

    const continuations = Array.isArray(data.continuations) ? data.continuations : [];
    const container = this.refs.continuations;
    if (container) {
      const fragment = document.createDocumentFragment();
      for (const item of continuations) {
        const button = el("button", "opening-move");
        button.type = "button";
        button.dataset.uci = item.uci;
        button.dataset.from = item.from;
        button.dataset.to = item.to;
        button.title = `${item.san} — ${item.full_name || item.name} · ${t("moves.explorer_line_count", { count: item.line_count, pct: item.share_pct })}`;

        const san = el("span", "opening-move-san", item.san);
        const body = el("span", "opening-move-body");
        const line = el("span", "opening-move-line");
        line.append(
          el("span", "opening-move-name", item.full_name || item.name || item.san),
          el("span", "opening-move-count", String(item.line_count)),
        );
        const bar = el("span", "opening-move-bar");
        const fill = document.createElement("i");
        fill.style.width = `${Math.max(2, Math.min(100, Number(item.share_pct) || 0))}%`;
        bar.append(fill);
        body.append(line, bar);
        button.append(san, body, el("span", "opening-move-pct", `${item.share_pct}%`));
        fragment.append(button);
      }
      container.replaceChildren(fragment);
      container.hidden = continuations.length === 0;
    }
    if (this.refs.empty) this.refs.empty.hidden = continuations.length > 0;
  }

  renderResults(openings) {
    const container = this.refs.results;
    if (!container) return;
    const fragment = document.createDocumentFragment();
    for (const opening of openings) {
      const button = el("button", "opening-result");
      button.type = "button";
      button.dataset.line = opening.uci_line || "";
      button.dataset.label = opening.full_name || opening.name || "";
      const plyText =
        opening.ply_count === 1
          ? t("status.plies_count_one")
          : t("status.plies_count_other", { count: opening.ply_count });
      button.title = `${opening.full_name} · ${plyText}`;
      button.append(
        el("span", "opening-result-eco", opening.eco || "—"),
        el("span", "opening-result-name", opening.full_name || opening.name),
        el("span", "opening-result-plies", `${opening.ply_count}p`),
      );
      fragment.append(button);
    }
    if (!openings.length) {
      fragment.append(el("p", "opening-empty", t("moves.explorer_no_match")));
    }
    container.replaceChildren(fragment);
    container.hidden = false;
  }
}
