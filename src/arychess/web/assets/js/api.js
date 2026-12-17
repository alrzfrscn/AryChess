/**
 * Bridge client.
 *
 * In the desktop window the Python object is exposed as
 * `window.pywebview.api`. During development the same envelope is available
 * over `POST /api/<method>`; this module hides the difference from the rest of
 * the UI.
 */

export class AryChessError extends Error {
  constructor({ code = "unknown_error", message = "Something went wrong.", details = null } = {}) {
    super(message);
    this.name = "AryChessError";
    this.code = code;
    this.details = details;
  }
}

export class BridgeUnavailableError extends Error {
  constructor(message = "The Python bridge did not answer.") {
    super(message);
    this.name = "BridgeUnavailableError";
    this.code = "bridge_unavailable";
    this.details = null;
  }
}

const bridge = {
  mode: null,
};

const isDesktop = new URLSearchParams(window.location.search).get("desktop") === "1";

const CLIENT_KEY = "arychess_client_id";
const SESSION_KEY = "arychess_session_id";

function randomToken() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID().replace(/-/g, "");
  }
  const bytes = new Uint8Array(16);
  if (window.crypto && typeof window.crypto.getRandomValues === "function") {
    window.crypto.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) bytes[index] = Math.random() * 256;
  }
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function storedToken(storage, key, legacyKey) {
  try {
    const existing = storage.getItem(key) || (legacyKey ? storage.getItem(legacyKey) : null);
    if (existing) {
      storage.setItem(key, existing);
      return existing;
    }
    const created = randomToken();
    storage.setItem(key, created);
    return created;
  } catch {
    return randomToken();
  }
}

/** Stable per browser; archive scoping and share links key off this. */
export const clientId = storedToken(window.localStorage, CLIENT_KEY, "chess_master_client_id");
export const clientStorageKey = CLIENT_KEY;
export const sessionStorageKey = SESSION_KEY;
/** Per tab, so two tabs never share a board. */
export const sessionId = storedToken(window.sessionStorage, SESSION_KEY, "chess_master_session_id");

function sessionHeaders(extra = {}) {
  return {
    Accept: "application/json",
    "X-Chess-Session": sessionId,
    "X-Chess-Client": clientId,
    ...extra,
  };
}

export function bridgeMode() {
  return bridge.mode;
}

function nativeApi() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function waitForNative(timeoutMs = 6000) {
  if (nativeApi()) return Promise.resolve(true);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      window.removeEventListener("pywebviewready", onReady);
      clearInterval(poll);
      clearTimeout(timer);
      resolve(value);
    };
    const onReady = () => finish(Boolean(nativeApi()));
    const poll = setInterval(() => {
      if (nativeApi()) finish(true);
    }, 40);
    const timer = setTimeout(() => finish(Boolean(nativeApi())), timeoutMs);
    window.addEventListener("pywebviewready", onReady);
  });
}

async function httpHealth() {
  const response = await fetch("/api/health", {
    method: "GET",
    headers: sessionHeaders({ Accept: "application/json" }),
    cache: "no-store",
  });
  if (!response.ok) throw new Error(`Health check failed (${response.status}).`);
  const payload = await response.json();
  if (payload && typeof payload === "object" && payload.ok === true) {
    return payload.data ?? payload;
  }
  return unwrap(payload);
}

/**
 * Pick the native bridge when present, otherwise use the local development
 * HTTP API. `desktop=1` is added by the PyWebView window so the page never
 * races the bridge injection on first paint.
 */
export async function connect() {
  if (nativeApi()) {
    bridge.mode = "native";
    return bridge.mode;
  }

  if (isDesktop) {
    const ready = await waitForNative();
    if (ready) {
      bridge.mode = "native";
      return bridge.mode;
    }
  }

  try {
    await httpHealth();
    bridge.mode = "http";
    return bridge.mode;
  } catch (error) {
    throw new BridgeUnavailableError(
      isDesktop
        ? "The desktop bridge did not start. Close this window and relaunch AryChess."
        : "The local API is not available. Start the app with --serve for development.",
    );
  }
}

function unwrap(payload) {
  if (!payload || typeof payload !== "object") {
    throw new AryChessError({
      code: "invalid_response",
      message: "The bridge returned an unreadable response.",
    });
  }
  if (payload.ok === true) return payload.data;
  const error = payload.error || {};
  throw new AryChessError({
    code: error.code || "bridge_error",
    message: error.message || "The bridge rejected the request.",
    details: error.details ?? null,
  });
}

const STATELESS_GET_ROUTES = {
  get_api_info: "/api/info",
  get_samples: "/api/samples",
  get_drills: "/api/drills",
};

/**
 * Perform a stateless GET request returning JSON using the standard API envelope.
 */
export async function getJson(path) {
  const response = await fetch(path, {
    method: "GET",
    headers: sessionHeaders({ Accept: "application/json" }),
    cache: "no-store",
  });
  if (!response.ok) {
    const error = new AryChessError({
      code: "http_error",
      message: `The local API returned HTTP ${response.status}.`,
    });
    error.status = response.status;
    throw error;
  }
  return unwrap(await response.json());
}

async function httpCall(method, args) {
  const response = await fetch(`/api/${encodeURIComponent(method)}`, {
    method: "POST",
    headers: sessionHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ args, kwargs: {} }),
    cache: "no-store",
  });
  if (!response.ok) {
    const error = new AryChessError({
      code: "http_error",
      message: `The local API returned HTTP ${response.status}.`,
    });
    error.status = response.status;
    throw error;
  }
  return unwrap(await response.json());
}

/**
 * Invoke an API method. Always resolves with the `data` payload and throws a
 * `AryChessError` carrying a stable code and details on failure.
 */
export async function call(method, ...args) {
  const api = nativeApi();
  if (api && typeof api[method] === "function") {
    let payload;
    try {
      payload = await api[method](...args);
    } catch (error) {
      throw new AryChessError({
        code: "bridge_failure",
        message: error && error.message ? error.message : `The bridge could not run ${method}.`,
      });
    }
    return unwrap(payload);
  }

  if (bridge.mode === "http" || !isDesktop) {
    if (Object.hasOwn(STATELESS_GET_ROUTES, method) && args.length === 0) {
      try {
        return await getJson(STATELESS_GET_ROUTES[method]);
      } catch (error) {
        if (error && error.status === 404) {
          return httpCall(method, args);
        }
        throw error;
      }
    }
    return httpCall(method, args);
  }

  throw new BridgeUnavailableError();
}

export function errorMessage(error) {
  if (!error) return "Something went wrong.";
  if (error.message) return error.message;
  if (typeof error === "string") return error;
  return "Something went wrong.";
}

export function detailLines(error) {
  const details = error && error.details;
  if (!details) return "";
  if (Array.isArray(details.errors)) return details.errors.slice(0, 3).join(" · ");
  if (typeof details.reason === "string") return details.reason;
  if (typeof details.ply === "number") return `Ply ${details.ply}`;
  return "";
}

/**
 * Subscribe to the server's state fingerprint. Returns an unsubscribe function.
 * Desktop and browsers without EventSource simply poll as before.
 */
export function subscribeEvents(handler, { onExpired } = {}) {
  if (bridge.mode !== "http" || typeof window.EventSource !== "function") {
    return () => {};
  }
  let source;
  try {
    source = new EventSource(`/api/events?session=${encodeURIComponent(sessionId)}`);
  } catch {
    return () => {};
  }
  source.addEventListener("state", (event) => {
    try {
      handler(JSON.parse(event.data));
    } catch {
      // A malformed frame only costs one fallback poll.
    }
  });
  source.addEventListener("session_expired", (event) => {
    source.close();
    if (typeof onExpired === "function") {
      let detail = null;
      try {
        detail = event.data ? JSON.parse(event.data) : null;
      } catch {
        detail = null;
      }
      onExpired(detail);
    }
  });
  return () => source.close();
}

/**
 * Subscribe to event-driven WebSocket updates for an online room.
 * Automatically reconnects with exponential backoff (1s -> 2s -> 4s -> max 15s)
 * unless explicitly unsubscribed or closed as missing/forbidden/limited (4404 / 4403 / 4429).
 */
export function subscribeRoom(roomId, onUpdate) {
  if (!roomId || bridge.mode !== "http" || typeof window.WebSocket !== "function") {
    return () => {};
  }

  let closed = false;
  let socket = null;
  let retryTimer = null;
  let delayMs = 1000;
  let openedOnce = false;

  const connectSocket = () => {
    if (closed) return;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${window.location.host}/ws/room/${encodeURIComponent(roomId)}`;
    try {
      socket = new window.WebSocket(url);
    } catch {
      const wait = delayMs;
      delayMs = Math.min(15000, delayMs * 2);
      retryTimer = window.setTimeout(connectSocket, wait);
      return;
    }

    socket.onopen = () => {
      delayMs = 1000;
      if (typeof onUpdate === "function") {
        onUpdate({ type: openedOnce ? "reconnected" : "subscribed", room_id: roomId });
      }
      openedOnce = true;
    };

    socket.onmessage = (event) => {
      let msg = null;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "ping") {
        if (socket && socket.readyState === window.WebSocket.OPEN) {
          try {
            socket.send(JSON.stringify({ type: "pong" }));
          } catch {
            // Ignore send failures; onclose handles reconnects.
          }
        }
        return;
      }
      if (msg.type === "room_update" && typeof onUpdate === "function") {
        onUpdate(msg);
      }
    };

    socket.onclose = (event) => {
      socket = null;
      if (closed || event?.code === 4404 || event?.code === 4403 || event?.code === 4429) {
        return;
      }
      const wait = delayMs;
      delayMs = Math.min(15000, delayMs * 2);
      retryTimer = window.setTimeout(connectSocket, wait);
    };

    socket.onerror = () => {
      // onclose triggers the exponential-backoff reconnect.
    };
  };

  connectSocket();

  return () => {
    closed = true;
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer);
      retryTimer = null;
    }
    if (socket) {
      try {
        socket.close(1000, "Unsubscribed");
      } catch {
        // Ignore teardown errors.
      }
      socket = null;
    }
  };
}

/** The archived game id a share link pointed at, if any. */
export function requestedGameId() {
  return new URLSearchParams(window.location.search).get("game");
}

/** The room code a shared invite link pointed at, if any. */
export function requestedRoomId() {
  return new URLSearchParams(window.location.search).get("room");
}

/** Absolute share URL for an archived game, on whatever origin serves the page. */
export function shareGameUrl(gameId) {
  const url = new URL(window.location.href);
  url.search = "";
  url.hash = "";
  url.searchParams.set("game", String(gameId));
  return url.toString();
}

/** Absolute invite URL for an online room. */
export function shareRoomUrl(roomId) {
  const url = new URL(window.location.href);
  url.search = "";
  url.hash = "";
  url.searchParams.set("room", String(roomId));
  return url.toString();
}
