/** Opening Explorer: book continuations for the viewed ply plus an ECO browser.
 * Chess facts come from the bundled trie through the bridge; this module only
 * renders them and turns a click into a board move or a study line. */

import { bridgeMode, call, getJson } from "./api.js";
import { t } from "./i18n.js";
import { Chess } from "../vendor/chess.js/chess.js";
import { app, canHumanMove, START_FEN } from "./state.js";
import { el } from "./ui.js";

export class OpeningExplorer {
  constructor({ onPlay, onStudyLine, onHoverArrow, onClearArrow } = {}) {
    this.onPlay = onPlay || (() => {});
    this.onStudyLine = onStudyLine || (() => {});
    this.onHoverArrow = onHoverArrow || (() => {});
    this.onClearArrow = onClearArrow || (() => {});

    this.game = null;
    this.key = "";
    this.token = 0;
    this.data = null;
    this.searchToken = 0;

    this.refs = {
      card: document.getElementById("opening-card"),
      toggle: document.getElementById("opening-toggle"),
      toggleSub: document.getElementById("opening-toggle-sub"),
      body: document.getElementById("opening-body"),
      eco: document.getElementById("opening-eco"),
      name: document.getElementById("opening-name"),
      variation: document.getElementById("opening-variation"),
      continuations: document.getElementById("opening-continuations"),
      empty: document.getElementById("opening-empty"),
      form: document.getElementById("opening-search-form"),
      input: document.getElementById("opening-search-input"),
      results: document.getElementById("opening-results"),
    };

    this.wire();
  }

  wire() {
    this.refs.toggle?.addEventListener("click", () => {
      const expanded = this.refs.toggle.getAttribute("aria-expanded") !== "false";
      this.refs.toggle.setAttribute("aria-expanded", String(!expanded));
      if (this.refs.body) this.refs.body.hidden = expanded;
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
    });
  }

  clearArrow() {
    this.onClearArrow();
  }

  setGame(game) {
    this.game = game;
    const key = game ? `${game.game_id}:${game.ply}` : "";
    if (key === this.key) return;
    this.key = key;
    this.refresh();
  }

  usesStatelessGet() {
    return bridgeMode() === "http" && Boolean(app.apiInfo?.capabilities?.stateless_get);
  }

  async refresh() {
    const token = ++this.token;
    try {
      let data;
      if (this.usesStatelessGet()) {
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
    const moves = this.game?.moves || [];
    return moves.slice(0, this.game?.ply ?? 0).map((move) => move.uci);
  }

  choose(item) {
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
    const pgn = this.buildPgn(uciLine);
    if (!pgn) return;
    this.onStudyLine(pgn, label);
  }

  buildPgn(uciLine) {
    try {
      const startFen = this.game?.start_fen || START_FEN;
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
