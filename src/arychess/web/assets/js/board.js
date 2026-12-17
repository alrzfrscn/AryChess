/** Chessground adapter. Rendering is server-authoritative; the board is only
 * an optimistic input surface. */

import { Chessground } from "../vendor/chessground/chessground.min.js";
import { isPromotion, legalDests } from "./state.js";

export class BoardController {
  constructor(element, { onMove, onPromotion, loadingElement } = {}) {
    this.element = element;
    this.onMove = onMove || (() => {});
    this.onPromotion = onPromotion || (() => {});
    this.loadingElement = loadingElement || null;
    this.game = null;
    this.orientation = "white";
    this.pendingPromotion = null;
    this.autoShapes = [];
    this.preview = null;
    this.sandbox = null;
    this.reviewOverlay = null;
    this.arrowsFrame = null;
    this.overlayFrame = null;

    this.ground = Chessground(element, {
      fen: "8/8/8/8/8/8/8/8 w - - 0 1",
      orientation: "white",
      coordinates: true,
      viewOnly: false,
      animation: { enabled: true, duration: 190 },
      highlight: { lastMove: true, check: true },
      movable: {
        free: false,
        color: undefined,
        showDests: true,
        dests: new Map(),
        events: {
          after: (from, to) => this.handleDrop(from, to),
        },
      },
      premovable: { enabled: false },
      predroppable: { enabled: false },
      draggable: { enabled: true, showGhost: true, deleteOnDropOff: false },
      selectable: { enabled: true },
      drawable: {
        enabled: true,
        visible: true,
        defaultSnapToValidMove: true,
        eraseOnClick: true,
        brushes: {
          green: { key: "g", color: "#5fd7a4", opacity: 0.8, lineWidth: 10 },
          engine: { key: "e", color: "#4fe0b2", opacity: 0.9, lineWidth: 11 },
          brilliant: { key: "b", color: "#1baca6", opacity: 0.94, lineWidth: 11 },
          great: { key: "r", color: "#3b82f6", opacity: 0.92, lineWidth: 10 },
          best: { key: "s", color: "#22c55e", opacity: 0.9, lineWidth: 10 },
          excellent: { key: "x", color: "#96bc4b", opacity: 0.88, lineWidth: 9 },
          good: { key: "o", color: "#97af8b", opacity: 0.82, lineWidth: 8 },
          book: { key: "k", color: "#d97706", opacity: 0.74, lineWidth: 8 },
          inaccuracy: { key: "i", color: "#eab308", opacity: 0.9, lineWidth: 9 },
          mistake: { key: "m", color: "#f97316", opacity: 0.92, lineWidth: 10 },
          miss: { key: "n", color: "#f43f5e", opacity: 0.94, lineWidth: 10 },
          blunder: { key: "l", color: "#ef4444", opacity: 0.96, lineWidth: 11 },
          alternative: { key: "a", color: "#34d399", opacity: 0.9, lineWidth: 8 },
          pv: { key: "p", color: "#5fd7a4", opacity: 0.92, lineWidth: 10 },
          retry: { key: "t", color: "#f59e0b", opacity: 0.45, lineWidth: 6 },
        },
      },
    });

    this.overlayHost = this.element.parentElement || this.element;
    this.overlay = document.createElement("div");
    this.overlay.className = "board-review-overlay";
    this.overlay.setAttribute("aria-hidden", "true");
    this.overlayHost.append(this.overlay);

    const handleResize = () => {
      if (!this.ground) return;
      this.ground.redrawAll();
      if (this.reviewOverlay) this.setReviewOverlay(this.reviewOverlay);
      if (this.autoShapes.length) this.queueArrows();
    };

    if ("ResizeObserver" in window) {
      this.resizeObserver = new ResizeObserver(handleResize);
      this.resizeObserver.observe(this.element);
    }
    window.addEventListener("resize", handleResize);
  }

  render(game, { orientation = "white", canPlay = true, preview = null, sandbox = null } = {}) {
    this.game = game;
    this.orientation = orientation;
    this.canPlay = canPlay;
    this.preview = preview && preview.active ? preview : null;
    this.sandbox = sandbox || null;
    const previewFen = this.preview?.fen || null;
    const sandboxFen = this.sandbox?.fen || null;
    const branchable = Boolean(
      game && !game.room && game.branch_available && game.status?.state !== "timeout",
    );
    const playable = sandboxFen
      ? Boolean(this.sandbox.playable)
      : Boolean(
          game &&
            !this.preview &&
            (game.status.state === "in_progress" || branchable) &&
            canPlay &&
            !this.pendingPromotion,
        );
    const fen = sandboxFen || previewFen || game.fen;
    const turn = fen.split(" ")[1] === "b" ? "black" : "white";
    const dests = playable ? legalDests(fen) : new Map();
    this.element.dataset.playable = String(playable);
    this.element.dataset.dests = String(dests.size);
    this.element.dataset.turn = turn;
    this.element.dataset.preview = String(Boolean(this.preview));
    this.element.classList.toggle("manipulable", playable);
    const lastMove = this.sandbox?.lastMove
      ? [this.sandbox.lastMove.from, this.sandbox.lastMove.to]
      : this.preview?.lastMove
        ? [this.preview.lastMove.from, this.preview.lastMove.to]
        : game && game.last_move
          ? [game.last_move.from, game.last_move.to]
          : undefined;
    const check = this.sandbox ? false : this.preview ? false : Boolean(game && game.status.check);

    this.ground.set({
      fen,
      orientation,
      turnColor: turn,
      viewOnly: !playable,
      check,
      lastMove,
      animation: { enabled: true, duration: 190 },
      movable: {
        free: false,
        color: playable ? turn : undefined,
        showDests: true,
        dests,
      },
      drawable: {
        shapes: [],
        autoShapes: [],
      },
    });

    if (this.loadingElement && this.loadingElement.hidden === false) {
      this.loadingElement.hidden = true;
    }
    if (this.autoShapes.length) this.queueArrows();
  }

  handleDrop(from, to) {
    if (!this.game || this.pendingPromotion) return;

    const fen = this.sandbox?.fen || this.game.fen;
    const color = this.sandbox?.color || this.game.turn;
    if (isPromotion(fen, from, to)) {
      this.pendingPromotion = { from, to, color };
      this.lock();
      this.onPromotion({ from, to, color });
      return;
    }

    this.lock();
    const restore = () => {
      if (!this.game) return;
      this.render(this.game, {
        orientation: this.orientation,
        canPlay: this.canPlay,
        preview: this.preview,
        sandbox: this.sandbox,
      });
    };
    const result = this.onMove(`${from}${to}`);
    if (result === false) {
      restore();
    } else if (result && typeof result.then === "function") {
      result.then((ok) => {
        if (ok === false) restore();
      }, () => restore());
    }
  }

  /** Freeze input while a request is in flight or a dialog is open. */
  lock() {
    this.element.classList.remove("manipulable");
    this.ground.set({
      viewOnly: true,
      movable: { color: undefined, dests: new Map() },
    });
  }

  cancelPromotion() {
    this.pendingPromotion = null;
    if (this.game) {
      this.render(this.game, {
        orientation: this.orientation,
        canPlay: this.canPlay,
        preview: this.preview,
        sandbox: this.sandbox,
      });
    }
  }

  clearPromotion() {
    this.pendingPromotion = null;
  }

  setEngineArrow(move) {
    if (!move || !move.from || !move.to) {
      this.clearArrows();
      return;
    }
    this.setArrows([{ orig: move.from, dest: move.to, brush: "engine" }]);
  }

  setArrows(shapes) {
    this.autoShapes = Array.isArray(shapes) ? shapes : [];
    this.arrowAttempts = 0;
    this.queueArrows();
  }

  queueArrows() {
    if (this.arrowsFrame) window.cancelAnimationFrame(this.arrowsFrame);
    this.arrowsFrame = window.requestAnimationFrame(() => {
      this.arrowsFrame = null;
      this.drawArrows();
    });
  }

  drawArrows() {
    if (!this.ground) return;
    const boardElement = this.element.querySelector("cg-board");
    const rect = boardElement?.getBoundingClientRect();
    if (!rect || !Number.isFinite(rect.width) || !Number.isFinite(rect.height) || rect.width < 8) {
      // The first render can happen before CSS has sized the board. Wait for
      // layout instead of letting Chessground compute NaN arrow coordinates.
      this.arrowAttempts = (this.arrowAttempts || 0) + 1;
      if (this.arrowAttempts < 120) this.queueArrows();
      return;
    }
    // Clear first: Chessground skips a redraw when the shape hash is unchanged,
    // which would keep a previously mis-measured arrow on screen.
    this.ground.setAutoShapes([]);
    this.ground.setAutoShapes(this.autoShapes);
  }

  clearArrows() {
    this.setArrows([]);
  }

  /** Square under a viewport point, for the board editor. */
  squareAt(clientX, clientY) {
    const boardElement = this.element.querySelector("cg-board");
    if (!boardElement) return null;
    const rect = boardElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const col = Math.floor(((clientX - rect.left) / rect.width) * 8);
    const row = Math.floor(((clientY - rect.top) / rect.height) * 8);
    if (col < 0 || col > 7 || row < 0 || row > 7) return null;
    const file = this.orientation === "black" ? 7 - col : col;
    const rank = this.orientation === "black" ? row : 7 - row;
    return `${"abcdefgh"[file]}${rank + 1}`;
  }

  squareBox(square) {
    const boardElement = this.element.querySelector("cg-board") || this.element;
    const holderElement = this.overlay?.parentElement || this.overlayHost || this.element;
    const boardRect = boardElement.getBoundingClientRect();
    const holderRect = holderElement.getBoundingClientRect();
    if (!Number.isFinite(boardRect.width) || boardRect.width < 8 || !square || square.length < 2) {
      return null;
    }
    const file = square.charCodeAt(0) - 97;
    const rank = 8 - Number(square.slice(1));
    if (!Number.isFinite(file) || !Number.isFinite(rank) || file < 0 || file > 7 || rank < 0 || rank > 7) {
      return null;
    }
    const size = boardRect.width / 8;
    const col = this.orientation === "black" ? 7 - file : file;
    const row = this.orientation === "black" ? 7 - rank : rank;
    return {
      size,
      left: boardRect.left - holderRect.left + col * size,
      top: boardRect.top - holderRect.top + row * size,
    };
  }

  queueReviewOverlay(attempts = 0) {
    if (this.overlayFrame) window.cancelAnimationFrame(this.overlayFrame);
    this.overlayFrame = window.requestAnimationFrame(() => {
      this.overlayFrame = null;
      if (this.reviewOverlay) this.setReviewOverlay(this.reviewOverlay, attempts);
    });
  }

  setBadgeGlyph(badge, classification, symbol) {
    const icons = {
      brilliant:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 5.4v7.6"/><circle cx="8.5" cy="17.6" r="1.45" class="is-filled"/><path d="M15.5 5.4v7.6"/><circle cx="15.5" cy="17.6" r="1.45" class="is-filled"/></svg>',
      great:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5.2v8"/><circle cx="12" cy="17.7" r="1.55" class="is-filled"/></svg>',
      best:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="is-filled" d="M12 3.4l2.55 5.2 5.75.84-4.16 4.05.98 5.72L12 16.5l-5.12 2.71.98-5.72-4.16-4.05 5.75-.84L12 3.4Z"/></svg>',
      excellent:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.2 12.6 10.3 16.7 17.8 8.2"/></svg>',
      good:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.2 12.6 10.3 16.7 17.8 8.2"/></svg>',
      book:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 6.2A2.2 2.2 0 0 1 7.2 4H19v13.5H7.2A2.2 2.2 0 0 0 5 19.7Z"/><path d="M5 6.2v13.5A2.2 2.2 0 0 0 7.2 21.9H19"/></svg>',
      inaccuracy:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5.5 8.5a2.4 2.4 0 0 1 4.5 1c0 1.5-2.2 2-2.2 3.5"/><circle cx="7.8" cy="17.4" r="1.35" class="is-filled"/><path d="M16.2 5.6v7.4"/><circle cx="16.2" cy="17.4" r="1.35" class="is-filled"/></svg>',
      mistake:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9.1 8.4a3 3 0 0 1 5.6 1.2c0 1.8-2.7 2.4-2.7 4.2"/><circle cx="12" cy="17.9" r="1.5" class="is-filled"/></svg>',
      miss:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7.5 7.5l9 9M16.5 7.5l-9 9"/></svg>',
      blunder:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5.4 8.5a2.4 2.4 0 0 1 4.5 1c0 1.5-2.2 2-2.2 3.5"/><circle cx="7.7" cy="17.4" r="1.3" class="is-filled"/><path d="M14.1 8.5a2.4 2.4 0 0 1 4.5 1c0 1.5-2.2 2-2.2 3.5"/><circle cx="16.4" cy="17.4" r="1.3" class="is-filled"/></svg>',
    };
    if (icons[classification]) {
      badge.innerHTML = icons[classification];
      return;
    }
    badge.textContent = symbol || "•";
  }

  setReviewOverlay(scene, attempts = 0) {
    if (!this.overlay) return;
    if (this.overlayFrame) {
      window.cancelAnimationFrame(this.overlayFrame);
      this.overlayFrame = null;
    }
    const host = this.element.parentElement || this.overlayHost || this.element;
    if (this.overlay.parentElement !== host) {
      this.overlayHost = host;
      host.append(this.overlay);
    }
    this.reviewOverlay = scene || null;
    this.overlay.replaceChildren();
    if (!scene) return;

    const boardElement = this.element.querySelector("cg-board") || this.element;
    const rect = boardElement.getBoundingClientRect();
    if (!rect || !Number.isFinite(rect.width) || rect.width < 8) {
      if (attempts < 120) this.queueReviewOverlay(attempts + 1);
      return;
    }

    if (scene.tint) {
      const box = this.squareBox(scene.tint.square);
      if (box) {
        const tint = document.createElement("span");
        tint.className = `review-square-tint review-tint-${scene.tint.classification || "best"}`;
        tint.style.left = `${box.left + 1}px`;
        tint.style.top = `${box.top + 1}px`;
        tint.style.width = `${box.size - 2}px`;
        tint.style.height = `${box.size - 2}px`;
        this.overlay.append(tint);
      }
    }

    if (scene.ring) {
      const box = this.squareBox(scene.ring.square);
      if (box) {
        const size = Math.max(20, box.size * 0.72);
        const ring = document.createElement("span");
        ring.className = "review-hint-ring";
        ring.style.left = `${box.left + box.size / 2 - size / 2}px`;
        ring.style.top = `${box.top + box.size / 2 - size / 2}px`;
        ring.style.width = `${size}px`;
        ring.style.height = `${size}px`;
        this.overlay.append(ring);
      }
    }

    if (scene.badge) {
      const box = this.squareBox(scene.badge.square);
      if (box) {
        const size = Math.max(18, Math.min(28, Math.round(box.size * 0.36)));
        const badge = document.createElement("span");
        const classification = scene.badge.classification || "best";
        badge.className = `review-badge review-badge-${classification}`;
        badge.style.setProperty("--badge-size", `${size}px`);
        badge.style.left = `${box.left + box.size - size * 0.24}px`;
        badge.style.top = `${box.top + size * 0.24}px`;
        badge.title = `${scene.badge.label || "Move"}${scene.badge.san ? ` — ${scene.badge.san}` : ""}`;
        this.setBadgeGlyph(badge, classification, scene.badge.symbol);
        this.overlay.append(badge);
      }
    }
  }

  clearReviewOverlay() {
    this.setReviewOverlay(null);
  }

  redraw() {
    if (this.game) {
      this.render(this.game, {
        orientation: this.orientation,
        canPlay: this.canPlay,
        preview: this.preview,
        sandbox: this.sandbox,
      });
    }
  }
}
