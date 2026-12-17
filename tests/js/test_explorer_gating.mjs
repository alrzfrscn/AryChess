import test from "node:test";
import assert from "node:assert/strict";

class MemoryStorage {
  constructor() {
    this.map = new Map();
  }
  getItem(key) {
    return this.map.has(key) ? this.map.get(key) : null;
  }
  setItem(key, value) {
    this.map.set(key, String(value));
  }
}

class FakeEl {
  constructor() {
    this.hidden = false;
    this.style = {};
    this.dataset = {};
    this.textContent = "";
    this.disabled = false;
    this.children = [];
    this.attrs = new Map();
    this.listeners = new Map();
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, event = { preventDefault() {}, target: this, relatedTarget: null }) {
    for (const fn of this.listeners.get(type) || []) fn(event);
  }
  getAttribute(key) {
    if (this.attrs.has(key)) return this.attrs.get(key);
    return key === "aria-expanded" ? "true" : null;
  }
  setAttribute(key, value) {
    this.attrs.set(key, String(value));
  }
  replaceChildren(...nodes) {
    this.children = nodes;
  }
  append(...nodes) {
    this.children.push(...nodes);
  }
}

const elements = new Map();
globalThis.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, new FakeEl());
    return elements.get(id);
  },
  createElement() {
    return new FakeEl();
  },
  createDocumentFragment() {
    return new FakeEl();
  },
};

globalThis.window = {
  location: { search: "", protocol: "http:", host: "example.test", href: "http://example.test/" },
  localStorage: new MemoryStorage(),
  sessionStorage: new MemoryStorage(),
  crypto: { randomUUID: () => "11111111-2222-3333-4444-555555555555" },
  addEventListener() {},
  removeEventListener() {},
};

const fetchCalls = [];
globalThis.fetch = async (url, init = {}) => {
  fetchCalls.push({ url, method: init.method || "GET" });
  return {
    ok: true,
    status: 200,
    json: async () => ({ ok: true, data: { continuations: [], current: {} }, error: null }),
  };
};

const { OpeningExplorer } = await import("../../src/arychess/web/assets/js/explorer.js");
const { app } = await import("../../src/arychess/web/assets/js/state.js");

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const gameAt = (ply) => ({ game_id: "g1", ply, moves: [{ uci: "e2e4" }, { uci: "e7e5" }, { uci: "g1f3" }] });

function makeExplorer() {
  elements.clear();
  const explorer = new OpeningExplorer({});
  explorer.debounceMs = 10;
  return explorer;
}

test("explorer skips requests while hidden, coalesces rapid setGame, refreshes when visible again", async () => {
  const explorer = makeExplorer();
  app.activeTab = "moves";
  document.getElementById("panel-moves").hidden = false;
  explorer.refs.body.hidden = true;

  fetchCalls.length = 0;
  explorer.setGame(gameAt(1));
  explorer.setGame(gameAt(2));
  explorer.setGame(gameAt(3));
  await sleep(40);
  assert.equal(fetchCalls.length, 0);
  assert.equal(explorer.dirty, true);

  explorer.refs.body.hidden = false;
  explorer.refreshIfDirty();
  await sleep(40);
  assert.equal(fetchCalls.length, 1);
  assert.equal(explorer.dirty, false);
});

test("explorer debounces rapid visible setGame calls into one request and gates on the active tab", async () => {
  const explorer = makeExplorer();
  app.activeTab = "moves";
  document.getElementById("panel-moves").hidden = false;
  explorer.refs.body.hidden = false;

  fetchCalls.length = 0;
  explorer.setGame(gameAt(1));
  explorer.setGame(gameAt(2));
  explorer.setGame(gameAt(3));
  await sleep(40);
  assert.equal(fetchCalls.length, 1);

  // Another tab active: panel hidden, so only mark dirty.
  app.activeTab = "review";
  document.getElementById("panel-moves").hidden = true;
  explorer.setGame(gameAt(2));
  await sleep(40);
  assert.equal(fetchCalls.length, 1);
  assert.equal(explorer.dirty, true);

  app.activeTab = "moves";
  document.getElementById("panel-moves").hidden = false;
  explorer.refreshIfDirty();
  await sleep(40);
  assert.equal(fetchCalls.length, 2);
});

test("explorer toggle collapses and reopens based on actual body state", () => {
  const explorer = makeExplorer();
  app.activeTab = "moves";
  document.getElementById("panel-moves").hidden = false;
  const { toggle, body } = explorer.refs;
  body.hidden = false;
  toggle.setAttribute("aria-expanded", "true");

  toggle.dispatch("click");
  assert.equal(body.hidden, true);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");

  // Stale aria state must not trap the card closed.
  toggle.setAttribute("aria-expanded", "true");
  toggle.dispatch("click");
  assert.equal(body.hidden, false);
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
});

test("explorer stays forced closed during an online room and unlocks for local games", async () => {
  const explorer = makeExplorer();
  app.activeTab = "moves";
  document.getElementById("panel-moves").hidden = false;
  const { toggle, body } = explorer.refs;
  body.hidden = false;
  fetchCalls.length = 0;

  explorer.setGame({ ...gameAt(1), room: { room_id: "r1", status: "active" } });
  assert.equal(body.hidden, true);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(toggle.disabled, true);

  toggle.dispatch("click");
  assert.equal(body.hidden, true);
  await explorer.refresh();
  await sleep(40);
  assert.equal(fetchCalls.length, 0);

  explorer.setGame(gameAt(2));
  assert.equal(toggle.disabled, false);
  toggle.dispatch("click");
  assert.equal(body.hidden, false);
  await sleep(40);
  assert.equal(fetchCalls.length, 1);
});
