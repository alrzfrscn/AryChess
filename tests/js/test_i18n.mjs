import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  DICTIONARIES,
  getDir,
  getLang,
  setLang,
  t,
  translateClassification,
  translateCoachExplanation,
} from "../../src/arychess/web/assets/js/i18n.js";
import { playerAvatarText } from "../../src/arychess/web/assets/js/state.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");

test("EN and FA translation dictionaries have exact key parity", () => {
  const enKeys = Object.keys(DICTIONARIES.en).sort();
  const faKeys = Object.keys(DICTIONARIES.fa).sort();
  const missingInFa = enKeys.filter((k) => !faKeys.includes(k));
  const extraInFa = faKeys.filter((k) => !enKeys.includes(k));
  assert.deepEqual(missingInFa, []);
  assert.deepEqual(extraInFa, []);
});

test("Every data-i18n attribute in index.html exists in both EN and FA dictionaries", () => {
  const html = readFileSync(path.join(root, "src", "arychess", "web", "index.html"), "utf8");
  const matches = html.matchAll(/data-i18n(?:-(?:placeholder|title|aria))?="([^"]+)"/g);
  const missing = [];
  for (const [, key] of matches) {
    if (!(key in DICTIONARIES.en) || !(key in DICTIONARIES.fa)) {
      missing.push(key);
    }
  }
  assert.deepEqual(missing, []);
});

test("Waiting overlay holds the friend invite and player banners have no avatars", () => {
  const html = readFileSync(path.join(root, "src", "arychess", "web", "index.html"), "utf8");
  const waiting = html.slice(html.indexOf('id="waiting-overlay"'), html.indexOf('id="boot-error"'));
  assert.match(waiting, /id="room-invite"/);
  assert.match(waiting, /id="btn-copy-room"/);
  assert.match(html, /id="btn-rematch-room"/);
  assert.doesNotMatch(html, /room-banner|id="room-code"|id="room-status"|id="room-seat"/);
  assert.doesNotMatch(html, /class="avatar"|data-avatar|data-avatar-text|class="player-side"/);
  assert.doesNotMatch(html, /player-meta|player-rating|data-rating/);
});

test("Turn flag sits beside the player name and the duplicate indicators and position card are gone", () => {
  const html = readFileSync(path.join(root, "src", "arychess", "web", "index.html"), "utf8");
  assert.doesNotMatch(html, /turn-indicator|turn-label|turn-dot/);
  assert.doesNotMatch(html, /position-card|position-title|position-sub|position-result|position-icon/);
  const nameLines = [...html.matchAll(/<div class="player-name-line">([\s\S]*?)<\/div>/g)].map((m) => m[1]);
  assert.equal(nameLines.length, 2);
  for (const line of nameLines) {
    assert.match(line, /class="player-name"[\s\S]*class="turn-flag" data-turn/);
  }
});

test("setLang switches active locale, direction, and {var} interpolation", () => {
  setLang("fa", { persist: false, apply: false });
  assert.equal(getLang(), "fa");
  assert.equal(getDir(), "rtl");
  assert.equal(translateClassification("brilliant"), "درخشان");
  assert.match(t("status.plies_progress", { ply: 4, total: 10 }), /4.*10/);

  setLang("en", { persist: false, apply: false });
  assert.equal(getLang(), "en");
  assert.equal(getDir(), "ltr");
  assert.equal(translateClassification("brilliant"), "Brilliant");
  assert.equal(t("status.plies_progress", { ply: 4, total: 10 }), "4 of 10 plies");
});

test("translateCoachExplanation translates structured classifier strings in Persian", () => {
  const book = translateCoachExplanation("Book move — follows Sicilian Defense B90.", "fa");
  assert.match(book, /Sicilian Defense B90/);
  assert.match(book, /تئوری/);

  const brilliant = translateCoachExplanation(
    "Brilliant knight sacrifice on f7! Leaves the knight en prise to seize the initiative.",
    "fa",
  );
  assert.match(brilliant, /f7/);
  assert.match(brilliant, /اسب/);

  const blunder = translateCoachExplanation(
    "Blunder — d4d5 drops 24.3% win probability. Nf3 was best.",
    "fa",
  );
  assert.match(blunder, /24\.3%/);
  assert.match(blunder, /Nf3/);
});

test("playerAvatarText always abbreviates Stockfish as SF instead of rating numbers", () => {
  assert.equal(playerAvatarText("Stockfish 3000", "black", true), "SF");
  assert.equal(playerAvatarText("Stockfish 1400", "white", false), "SF");
  assert.equal(playerAvatarText("Alireza Firouzja", "white", false), "AF");
});
