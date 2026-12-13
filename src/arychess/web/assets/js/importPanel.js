/** Import, quick-load and export drawer. */

import { call, detailLines, errorMessage } from "./api.js";
import { t, translateColor, translateErrorMessage, translateSample } from "./i18n.js";
import { exportFilename, modeTitle, player, START_FEN } from "./state.js";
import { copyText, downloadText, toast } from "./ui.js";

let pgnPlaceholder = "";

function formatCopy(format) {
  if (format === "fen") {
    return {
      label: t("import.fen_label"),
      hint: t("import.fen_hint"),
      button: t("import.fen_button"),
      busy: t("import.fen_busy"),
      placeholder: START_FEN,
    };
  }
  return {
    label: t("import.pgn_label"),
    hint: t("import.pgn_hint"),
    button: t("import.pgn_button"),
    busy: t("import.pgn_busy"),
    placeholder: pgnPlaceholder,
  };
}

export class ImportPanel {
  constructor({ onGameChanged, onTabRequested, onBeforeExport, notify = toast } = {}) {
    this.onGameChanged = onGameChanged || (() => {});
    this.onTabRequested = onTabRequested || (() => {});
    this.onBeforeExport = onBeforeExport || null;
    this.notify = notify;
    this.format = "pgn";
    this.samples = [];
    this.game = null;
    this.busy = false;
    this.exportSeq = 0;
    this.sampleIcons = { pgn: "#i-file", fen: "#i-target" };

    this.textarea = document.getElementById("import-text");
    this.feedback = document.getElementById("import-feedback");
    this.feedbackTitle = document.getElementById("import-feedback-title");
    this.feedbackCopy = document.getElementById("import-feedback-copy");
    this.feedbackIcon = document.getElementById("import-feedback-icon");
    this.importButton = document.getElementById("btn-import");
    this.importButtonLabel = document.getElementById("btn-import-label");
    this.importLabel = document.getElementById("import-label");
    this.importHint = document.getElementById("import-hint");
    this.samplesEl = document.getElementById("sample-list");
    this.exportArea = document.getElementById("export-pgn");
    this.exportMeta = document.getElementById("export-meta");

    pgnPlaceholder = this.textarea ? this.textarea.placeholder : "";

    for (const button of document.querySelectorAll("[data-format]")) {
      button.addEventListener("click", () => this.setFormat(button.dataset.format));
    }

    if (this.importButton) {
      this.importButton.addEventListener("click", () => this.importCurrent());
    }
    if (this.textarea) {
      this.textarea.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          event.preventDefault();
          this.importCurrent();
        }
      });
      this.textarea.addEventListener("input", () => this.hideFeedback());
    }

    document.getElementById("btn-copy-pgn")?.addEventListener("click", () => this.copyPgn());
    document.getElementById("btn-download-pgn")?.addEventListener("click", () => this.downloadPgn());
    document.getElementById("btn-copy-fen")?.addEventListener("click", () => this.copyFen());
  }

  setFormat(format) {
    if ((format !== "pgn" && format !== "fen") || this.busy) return;
    this.format = format;
    const copy = formatCopy(format);
    for (const button of document.querySelectorAll("[data-format]")) {
      const selected = button.dataset.format === format;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
    if (this.importLabel) this.importLabel.textContent = copy.label;
    if (this.importHint) this.importHint.textContent = copy.hint;
    if (this.importButtonLabel) this.importButtonLabel.textContent = copy.button;
    if (this.textarea) {
      this.textarea.placeholder = copy.placeholder;
      this.textarea.classList.remove("busy");
    }
    this.hideFeedback();
  }

  refreshLocale() {
    this.setFormat(this.format);
    this.setSamples(this.samples);
    if (this.game) this.setGame(this.game);
  }

  setSamples(samples) {
    this.samples = Array.isArray(samples) ? samples : [];
    if (!this.samplesEl) return;
    const fragment = document.createDocumentFragment();
    for (const rawSample of this.samples) {
      const sample = translateSample(rawSample);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "sample-item";
      button.dataset.sample = sample.id;
      button.title = t("import.load_sample", { label: sample.label });

      const mark = document.createElement("span");
      mark.className = "sample-mark";
      mark.innerHTML = `<svg class="icon" aria-hidden="true"><use href="${this.sampleIcons[sample.kind] || "#i-file"}" /></svg>`;

      const copy = document.createElement("span");
      copy.className = "sample-copy";
      const label = document.createElement("span");
      label.className = "sample-label";
      label.textContent = sample.label;
      const sub = document.createElement("span");
      sub.className = "sample-sub";
      sub.textContent = sample.subtitle || "";
      copy.append(label, sub);

      const kind = document.createElement("span");
      kind.className = "sample-kind";
      kind.textContent = (sample.kind || "pgn").toUpperCase();

      button.append(mark, copy, kind);
      button.addEventListener("click", () => this.importSample(sample));
      fragment.append(button);
    }
    this.samplesEl.replaceChildren(fragment);
  }

  setGame(game) {
    this.game = game;
    if (this.exportMeta && game) {
      this.exportMeta.textContent =
        game.total_plies === 1
          ? t("status.plies_count_one")
          : t("status.plies_count_other", { count: game.total_plies });
    }
  }

  async refreshExport() {
    if (!this.exportArea) return;
    const sequence = ++this.exportSeq;
    try {
      if (this.onBeforeExport) await this.onBeforeExport();
      const data = await call("export_pgn");
      if (sequence !== this.exportSeq) return;
      this.exportArea.value = data.pgn || "";
      if (this.exportMeta) {
        this.exportMeta.textContent =
          data.total_plies === 1
            ? t("status.plies_count_one")
            : t("status.plies_count_other", { count: data.total_plies });
      }
    } catch (error) {
      if (sequence === this.exportSeq) {
        console.error("PGN export failed", error);
      }
    }
  }

  async importCurrent() {
    if (!this.textarea || this.busy) return;
    const text = this.textarea.value.trim();
    this.hideFeedback();
    if (!text) {
      this.showFeedback(
        "error",
        this.format === "pgn" ? t("import.paste_pgn_empty") : t("import.paste_fen_empty"),
        this.format === "pgn" ? t("import.paste_pgn_copy") : t("import.paste_fen_copy"),
      );
      this.textarea.focus();
      return;
    }
    await this.loadText(this.format, text);
  }

  async importSample(sample) {
    if (!sample || this.busy) return;
    const localSample = translateSample(sample);
    this.setFormat(localSample.kind === "fen" ? "fen" : "pgn");
    if (this.textarea) this.textarea.value = localSample.text || "";
    await this.loadText(localSample.kind === "fen" ? "fen" : "pgn", localSample.text || "", { sample: localSample.label });
  }

  async loadText(format, text, { sample = null } = {}) {
    if (this.busy) return;
    this.setBusy(true);
    const copy = formatCopy(format);
    if (this.importButtonLabel) this.importButtonLabel.textContent = copy.busy;
    if (this.textarea) this.textarea.classList.add("busy");

    try {
      const state = format === "fen" ? await call("load_fen", text) : await call("load_pgn", text);
      this.setBusy(false);
      this.hideFeedback();
      const white = player(state, "white").name;
      const black = player(state, "black").name;
      const title = format === "fen" ? t("import.pos_loaded") : t("import.game_imported");
      const plyText =
        state.total_plies === 1
          ? t("status.plies_count_one")
          : t("status.plies_count_other", { count: state.total_plies });
      const description =
        format === "fen"
          ? `${modeTitle(state)} · ${t("status.color_to_move", { color: translateColor(state.turn) })}`
          : `${white} vs ${black} · ${plyText}`;

      this.notify({ title, description, kind: "success" });
      if (format === "pgn" && state.import_meta) {
        const meta = state.import_meta;
        if (meta.warnings && meta.warnings.length) {
          this.notify({ title: t("import.main_line_only"), description: meta.warnings[0], kind: "warning", duration: 6000 });
        } else if (meta.comment_count) {
          this.notify({
            title: t("import.comments_preserved"),
            description: t("import.comments_copy", { count: meta.comment_count }),
            kind: "info",
            duration: 3400,
          });
        }
      }
      if (sample) {
        this.notify({ title: sample, description: t("import.sample_loaded"), kind: "info", duration: 2600 });
      }

      this.onGameChanged(state);
      this.onTabRequested("moves");
    } catch (error) {
      this.setBusy(false);
      const details = detailLines(error);
      this.showFeedback(
        "error",
        format === "fen" ? t("import.fen_rejected") : t("import.pgn_rejected"),
        `${translateErrorMessage(errorMessage(error))}${details ? ` · ${details}` : ""}`,
      );
      this.textarea?.focus();
    } finally {
      this.setBusy(false);
      if (this.importButtonLabel) this.importButtonLabel.textContent = formatCopy(this.format).button;
      if (this.textarea) this.textarea.classList.remove("busy");
    }
  }

  setBusy(busy) {
    this.busy = busy;
    if (this.importButton) this.importButton.disabled = busy;
    if (this.textarea) this.textarea.disabled = busy;
    for (const button of document.querySelectorAll(".sample-item, [data-format]")) {
      button.disabled = busy;
    }
  }

  showFeedback(kind, title, copy) {
    if (!this.feedback) return;
    this.feedback.hidden = false;
    this.feedback.classList.toggle("is-success", kind === "success");
    if (this.feedbackTitle) this.feedbackTitle.textContent = title;
    if (this.feedbackCopy) this.feedbackCopy.textContent = copy || "";
    if (this.feedbackIcon) {
      this.feedbackIcon.innerHTML = `<use href="${kind === "success" ? "#i-check-circle" : "#i-alert"}" />`;
    }
  }

  hideFeedback() {
    if (this.feedback) this.feedback.hidden = true;
  }

  async copyPgn() {
    const pgn = this.exportArea ? this.exportArea.value : "";
    if (!pgn) return;
    const copied = await copyText(pgn);
    this.notify({
      title: copied ? t("import.pgn_copied") : t("import.copy_unavailable"),
      description: copied ? t("import.pgn_copied_copy") : t("import.manual_copy"),
      kind: copied ? "success" : "warning",
    });
  }

  copyFen() {
    const fen = this.game ? this.game.fen : "";
    if (!fen) return;
    copyText(fen).then((copied) => {
      this.notify({
        title: copied ? t("import.fen_copied") : t("import.copy_unavailable"),
        description: copied ? fen : t("import.manual_copy"),
        kind: copied ? "success" : "warning",
      });
    });
  }

  downloadPgn() {
    const pgn = this.exportArea ? this.exportArea.value : "";
    if (!pgn || !this.game) return;
    downloadText(exportFilename(this.game), pgn);
    this.notify({ title: t("import.pgn_saved"), description: exportFilename(this.game), kind: "success" });
  }
}
