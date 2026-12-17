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

class FakeWebSocket {
  static OPEN = 1;
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.OPEN;
    this.sent = [];
    this.closedArgs = null;
    this.onopen = null;
    this.onmessage = null;
    this.onclose = null;
    this.onerror = null;
    FakeWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(data);
  }

  close(code = 1000, reason = "") {
    this.closedArgs = { code, reason };
    this.readyState = 3;
  }

  emitOpen() {
    this.onopen?.();
  }

  emitMessage(payload) {
    this.onmessage?.({ data: typeof payload === "string" ? payload : JSON.stringify(payload) });
  }

  emitClose(code = 1006) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}

const scheduledTimers = [];
const localStorage = new MemoryStorage();
const sessionStorage = new MemoryStorage();

globalThis.window = {
  location: { search: "", protocol: "http:", host: "example.test", href: "http://example.test/" },
  localStorage,
  sessionStorage,
  crypto: {
    randomUUID: () => "11111111-2222-3333-4444-555555555555",
  },
  WebSocket: FakeWebSocket,
  setTimeout: (fn, ms) => {
    const id = scheduledTimers.length + 1;
    scheduledTimers.push({ id, fn, ms, cleared: false });
    return id;
  },
  clearTimeout: (id) => {
    const entry = scheduledTimers.find((t) => t.id === id);
    if (entry) entry.cleared = true;
  },
};

const fetchCalls = [];
globalThis.fetch = async (url, init = {}) => {
  const method = init.method || "GET";
  fetchCalls.push({ url, method, headers: init.headers || {} });
  if (url === "/api/health" && method === "GET") {
    return { ok: true, status: 200, json: async () => ({ ok: true, status: "healthy" }) };
  }
  if (url === "/api/info" && method === "GET") {
    return {
      ok: true,
      status: 200,
      json: async () => ({ ok: true, data: { capabilities: { stateless_get: true } }, error: null }),
    };
  }
  if (url === "/api/drills" && method === "GET") {
    return { ok: false, status: 404, json: async () => ({ ok: false }) };
  }
  return {
    ok: true,
    status: 200,
    json: async () => ({ ok: true, data: { via: method, url }, error: null }),
  };
};

const { call, connect, subscribeRoom } = await import("../../src/arychess/web/assets/js/api.js");

test("connect and call route stateless GETs with 404 fallback to POST", async () => {
  fetchCalls.length = 0;
  const mode = await connect();
  assert.equal(mode, "http");

  const info = await call("get_api_info");
  assert.equal(info.capabilities.stateless_get, true);
  assert.equal(fetchCalls.at(-1).method, "GET");
  assert.equal(fetchCalls.at(-1).url, "/api/info");

  const drills = await call("get_drills");
  assert.equal(drills.via, "POST");
  assert.equal(drills.url, "/api/get_drills");
  assert.deepEqual(
    fetchCalls.slice(-2).map((c) => `${c.method} ${c.url}`),
    ["GET /api/drills", "POST /api/get_drills"],
  );
});

test("subscribeRoom dispatches room_update, replies to ping, backs off, and stops on 4404 or unsubscribe", () => {
  FakeWebSocket.instances = [];
  scheduledTimers.length = 0;
  const updates = [];

  const off = subscribeRoom("k7m2pqrs", (msg) => updates.push(msg));
  assert.equal(FakeWebSocket.instances.length, 1);
  const ws1 = FakeWebSocket.instances[0];
  assert.equal(ws1.url, "ws://example.test/ws/room/k7m2pqrs");

  ws1.emitOpen();
  assert.equal(updates.length, 1);
  assert.equal(updates[0].type, "subscribed");
  ws1.emitMessage({ type: "ping" });
  assert.deepEqual(JSON.parse(ws1.sent[0]), { type: "pong" });
  assert.equal(updates.length, 1);

  ws1.emitMessage({ type: "room_update", room_id: "k7m2pqrs", revision: 2, room_status: "active" });
  assert.equal(updates.length, 2);
  assert.equal(updates[1].revision, 2);

  // Unexpected close triggers exponential backoff: 1000ms -> 2000ms -> 4000ms -> 8000ms -> 15000ms
  ws1.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 1000);
  scheduledTimers.at(-1).fn();
  const ws2 = FakeWebSocket.instances[1];
  ws2.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 2000);
  scheduledTimers.at(-1).fn();
  const ws3 = FakeWebSocket.instances[2];
  ws3.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 4000);
  scheduledTimers.at(-1).fn();
  const ws4 = FakeWebSocket.instances[3];
  ws4.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 8000);
  scheduledTimers.at(-1).fn();
  const ws5 = FakeWebSocket.instances[4];
  ws5.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 15000);
  scheduledTimers.at(-1).fn();
  const ws6 = FakeWebSocket.instances[5];
  ws6.emitClose(1006);
  assert.equal(scheduledTimers.at(-1).ms, 15000);

  // Opening after reconnect triggers refresh callback
  scheduledTimers.at(-1).fn();
  const ws7 = FakeWebSocket.instances[6];
  ws7.emitOpen();
  assert.equal(updates.at(-1).type, "reconnected");

  // Unsubscribe closes immediately and cancels retries
  off();
  assert.equal(ws7.closedArgs.code, 1000);

  // 4404 room not found does not schedule reconnect
  const timersBefore = scheduledTimers.length;
  const off2 = subscribeRoom("missing99", () => {});
  const wsMissing = FakeWebSocket.instances.at(-1);
  wsMissing.emitClose(4404);
  assert.equal(scheduledTimers.length, timersBefore);
  off2();
});

test("subscribeRoom does not reconnect on 4429 (connection limit)", () => {
  const timersBefore = scheduledTimers.length;
  const off = subscribeRoom("k7m2pqrs", () => {});
  const ws = FakeWebSocket.instances.at(-1);
  ws.emitClose(4429);
  assert.equal(scheduledTimers.length, timersBefore);
  off();
});
