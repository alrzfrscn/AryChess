import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { Chess } from "../../src/arychess/web/assets/vendor/chess.js/chess.js";
import {
  canHumanMove,
  executeNavigate,
  flushPendingNavigateSync,
  projectGameAtPly,
  shouldApplyPolledState,
  START_FEN,
} from "../../src/arychess/web/assets/js/state.js";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function buildGame(uciLine, overrides = {}) {
  const chess = new Chess();
  const moves = [];
  uciLine.forEach((uci, i) => {
    const color = chess.turn() === "w" ? "white" : "black";
    const moveNumber = chess.moveNumber();
    const move = chess.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci.slice(4, 5) || undefined });
    assert.ok(move, `legal move ${uci}`);
    moves.push({
      ply: i + 1,
      move_number: moveNumber,
      color,
      san: move.san,
      uci,
      from: move.from,
      to: move.to,
      promotion: move.promotion || null,
      fen_after: chess.fen(),
      comment: null,
      captured: move.captured || null,
    });
  });
  return {
    game_id: "g1",
    revision: 3,
    start_fen: START_FEN,
    moves,
    total_plies: moves.length,
    ply: moves.length,
    fen: chess.fen(),
    turn: chess.turn() === "w" ? "white" : "black",
    move_number: chess.moveNumber(),
    mode: "pass_play",
    status: {
      state: "in_progress",
      reason: null,
      winner: null,
      result: "*",
      check: false,
      check_square: null,
      draw_offer_by: null,
      claimable_draw: null,
    },
    branch_available: false,
    evaluation: {
      available: true,
      updated_at: "t",
      best_move: "b1c3",
      score_cp: 20,
      token: { game_id: "g1", revision: 3, ply: moves.length, fen: chess.fen() },
    },
    ...overrides,
  };
}

const CAPTURE_LINE = ["e2e4", "e7e5", "g1f3", "b8c6", "f3e5", "d7d6", "e5c6"];
const MATE_LINE = ["e2e4", "e7e5", "f1c4", "b8c6", "d1h5", "g8f6", "h5f7"];

test("executeNavigate clears navigating before applyState so board unlocks immediately", async () => {
  const initial = {
    game_id: "g1",
    ply: 2,
    total_plies: 2,
    mode: "pass_play",
    turn: "white",
    status: { state: "in_progress" },
    branch_available: false,
  };
  const backState = {
    ...initial,
    ply: 1,
    turn: "black",
    branch_available: true,
  };

  const appState = {
    game: initial,
    busy: false,
    navigating: false,
    pendingPromotion: null,
  };

  let interactiveDuringApply = null;
  let flushed = false;
  let extraRenderCount = 0;

  const ok = await executeNavigate({
    appState,
    index: 1,
    callNavigate: async (target) => {
      assert.equal(target, 1);
      assert.equal(appState.navigating, true);
      return backState;
    },
    applyState: (state) => {
      appState.game = state;
      interactiveDuringApply = !appState.busy && !appState.navigating && canHumanMove(state);
    },
    onRender: () => {
      extraRenderCount += 1;
    },
    onFlushQueue: () => {
      flushed = true;
    },
  });

  assert.equal(ok, true);
  assert.equal(appState.navigating, false);
  assert.equal(interactiveDuringApply, true);
  assert.equal(flushed, true);
  assert.equal(extraRenderCount, 0);
});

test("executeNavigate recovers navigating lock and re-renders if bridge call throws", async () => {
  const appState = {
    game: { game_id: "g1", ply: 2, total_plies: 4 },
    busy: false,
    navigating: false,
    pendingPromotion: null,
  };

  let errorCaptured = null;
  let rendered = 0;
  let flushed = 0;

  const ok = await executeNavigate({
    appState,
    index: 0,
    callNavigate: async () => {
      throw new Error("Bridge timeout");
    },
    applyState: () => {
      assert.fail("applyState must not run on error");
    },
    onError: (err) => {
      errorCaptured = err;
    },
    onRender: () => {
      rendered += 1;
    },
    onFlushQueue: () => {
      flushed += 1;
    },
  });

  assert.equal(ok, false);
  assert.equal(appState.navigating, false);
  assert.equal(rendered, 1);
  assert.equal(flushed, 1);
  assert.match(errorCaptured.message, /Bridge timeout/);
});

test("executeNavigate skips calls when blocked by retry sandbox or target equals current ply", async () => {
  const appState = {
    game: { game_id: "g1", ply: 3, total_plies: 3 },
    busy: false,
    navigating: false,
    pendingPromotion: null,
  };

  let called = 0;
  assert.equal(
    await executeNavigate({
      appState,
      index: 3,
      callNavigate: async () => {
        called += 1;
      },
      applyState: () => {},
    }),
    false,
  );
  assert.equal(
    await executeNavigate({
      appState,
      index: 1,
      isRetrying: () => true,
      callNavigate: async () => {
        called += 1;
      },
      applyState: () => {},
    }),
    false,
  );
  assert.equal(called, 0);
});

test("canHumanMove supports local branching after checkmate while locking finished online rooms", () => {
  assert.equal(
    canHumanMove({
      mode: "pass_play",
      turn: "black",
      branch_available: true,
      status: { state: "checkmate" },
    }),
    true,
  );

  assert.equal(
    canHumanMove({
      mode: "stockfish",
      turn: "white",
      branch_available: true,
      engine: { bot_color: "black" },
      status: { state: "checkmate" },
    }),
    true,
  );

  assert.equal(
    canHumanMove({
      mode: "stockfish",
      turn: "black",
      branch_available: true,
      engine: { bot_color: "black" },
      status: { state: "checkmate" },
    }),
    false,
  );

  assert.equal(
    canHumanMove({
      mode: "pass_play",
      turn: "white",
      branch_available: true,
      status: { state: "timeout" },
    }),
    false,
  );

  assert.equal(
    canHumanMove({
      mode: "online",
      turn: "white",
      branch_available: true,
      room: { status: "finished", seat: "white" },
      status: { state: "checkmate" },
    }),
    false,
  );
});

test("projectGameAtPly mirrors backend view: fen, turn, last_move, material, branch", () => {
  const game = buildGame(CAPTURE_LINE);

  const start = projectGameAtPly(game, 0);
  assert.equal(start.fen, START_FEN);
  assert.equal(start.last_move, null);
  assert.equal(start.turn, "white");
  assert.equal(start.move_number, 1);
  assert.equal(start.can_prev, false);
  assert.equal(start.can_next, true);
  assert.equal(start.is_viewing_live, false);
  assert.equal(start.material.white.total, 39);
  assert.equal(start.material.black.total, 39);
  assert.deepEqual(start.material.white.captured, []);
  assert.deepEqual(start.evaluation.token, { game_id: "g1", revision: 3, ply: 0, fen: START_FEN });
  assert.equal(start.evaluation.best_move, null);

  const ply5 = projectGameAtPly(game, 5);
  assert.equal(ply5.fen, game.moves[4].fen_after);
  assert.deepEqual(ply5.last_move, {
    ply: 5,
    move_number: 3,
    color: "white",
    san: "Nxe5",
    uci: "f3e5",
    from: "f3",
    to: "e5",
  });
  assert.equal(ply5.turn, "black");
  assert.equal(ply5.branch_available, true);
  assert.deepEqual(ply5.material.white.captured, ["p"]);
  assert.equal(ply5.material.black.total, 38);

  const ply7 = projectGameAtPly(game, 7);
  assert.deepEqual(ply7.material.white.captured, ["p", "n"]);
  assert.deepEqual(ply7.material.black.captured, []);
  assert.equal(ply7.material.white.total, 39);
  assert.equal(ply7.material.black.total, 35);
  assert.equal(ply7.material.advantage, 4);
  assert.equal(ply7.material.leader, "white");
  assert.equal(ply7.is_viewing_live, true);
  assert.equal(ply7.can_next, false);
  assert.equal(ply7.branch_available, false);
  // Token is already fresh at the live ply, so the evaluation is kept.
  assert.equal(ply7.evaluation.best_move, "b1c3");
});

test("projectGameAtPly recomputes check for the viewed position, keeps main-line status", () => {
  const game = buildGame(MATE_LINE, {
    status: {
      state: "checkmate",
      reason: "checkmate",
      winner: "white",
      result: "1-0",
      check: true,
      check_square: "e8",
      draw_offer_by: null,
      claimable_draw: null,
    },
  });

  const mate = projectGameAtPly(game, 7);
  assert.equal(mate.status.state, "checkmate");
  assert.equal(mate.status.check, true);
  assert.equal(mate.status.check_square, "e8");
  assert.equal(mate.branch_available, false);

  const before = projectGameAtPly(game, 6);
  assert.equal(before.status.state, "checkmate");
  assert.equal(before.status.check, false);
  assert.equal(before.status.check_square, null);
  assert.equal(before.branch_available, true);

  const timeout = buildGame(CAPTURE_LINE, {
    status: { state: "timeout", reason: "timeout", winner: "white", result: "1-0", check: false, check_square: null },
  });
  assert.equal(projectGameAtPly(timeout, 3).branch_available, false);

  const room = buildGame(CAPTURE_LINE, { room: { status: "finished", seat: "white" } });
  assert.equal(projectGameAtPly(room, 3).branch_available, false);

  assert.equal(projectGameAtPly({ game_id: "x", ply: 0, total_plies: 0 }, 0), null);
});

test("executeNavigate projects locally, never drops rapid steps, coalesces sync", async () => {
  const game = buildGame(CAPTURE_LINE);
  const appState = {
    game,
    busy: false,
    navigating: false,
    pendingPromotion: null,
    syncedPly: 7,
    syncedGameId: "g1",
  };
  const calls = [];
  const localPlies = [];

  for (const target of [6, 5, 4]) {
    const ok = await executeNavigate({
      appState,
      index: target,
      debounceMs: 10,
      callNavigate: async (t) => {
        calls.push(t);
        return { ...appState.game, ply: t, revision: 4 };
      },
      applyState: (state) => {
        appState.game = state;
      },
      applyLocalState: (state) => {
        appState.game = state;
        localPlies.push(state.ply);
      },
    });
    assert.equal(ok, true);
  }
  assert.deepEqual(localPlies, [6, 5, 4]);
  assert.equal(appState.game.ply, 4);
  assert.deepEqual(calls, []);

  await sleep(50);
  assert.deepEqual(calls, [4]);
  assert.equal(appState.syncedPly, 4);
  assert.equal(appState.game.ply, 4);
});

test("background sync arriving after further scrubbing does not snap ply back", async () => {
  const game = buildGame(CAPTURE_LINE);
  const appState = {
    game,
    busy: false,
    navigating: false,
    pendingPromotion: null,
    syncedPly: 7,
    syncedGameId: "g1",
  };
  let resolveFirst;
  const calls = [];
  const callNavigate = (t) => {
    calls.push(t);
    if (calls.length === 1) {
      return new Promise((resolve) => {
        resolveFirst = resolve;
      });
    }
    return Promise.resolve({ ...appState.game, ply: t, revision: 10 });
  };
  const local = (state) => {
    appState.game = state;
  };

  await executeNavigate({ appState, index: 5, debounceMs: 10, callNavigate, applyState: local, applyLocalState: local });
  await sleep(30); // debounce fired, sync for ply 5 in flight
  assert.deepEqual(calls, [5]);

  await executeNavigate({ appState, index: 3, debounceMs: 50, callNavigate, applyState: local, applyLocalState: local });
  assert.equal(appState.game.ply, 3);

  resolveFirst({ ...game, ply: 5, revision: 9 });
  await sleep(0);
  await Promise.resolve();
  assert.equal(appState.game.ply, 3);
  assert.equal(appState.syncedPly, 5);
  assert.equal(appState.game.revision, 9);
  assert.deepEqual(calls, [5]);

  await flushPendingNavigateSync(appState, {
    callNavigate,
    onSyncedState: (state, info) => {
      if (info.matches) appState.game = state;
    },
  });
  assert.deepEqual(calls, [5, 3]);
  assert.equal(appState.syncedPly, 3);
  assert.equal(appState.game.ply, 3);
});

test("flushPendingNavigateSync sends the viewed ply before a branching move", async () => {
  const game = buildGame(CAPTURE_LINE);
  const appState = {
    game: projectGameAtPly(game, 3),
    busy: false,
    navigating: false,
    pendingPromotion: null,
    syncedPly: 7,
    syncedGameId: "g1",
  };
  const order = [];
  await flushPendingNavigateSync(appState, {
    callNavigate: async (t) => {
      order.push(`navigate:${t}`);
      return { ...appState.game, ply: t };
    },
    onSyncedState: (state, info) => {
      if (info.matches) appState.game = state;
    },
  });
  assert.deepEqual(order, ["navigate:3"]);
  assert.equal(appState.syncedPly, 3);

  // Already synced: no second request.
  await flushPendingNavigateSync(appState, {
    callNavigate: async (t) => {
      order.push(`navigate:${t}`);
      return { ...appState.game, ply: t };
    },
  });
  assert.deepEqual(order, ["navigate:3"]);

  // Unfinished room: fair-play guard blocks navigation entirely.
  const roomApp = {
    game: { ...projectGameAtPly(game, 3), room: { status: "active", seat: "white" } },
    busy: false,
    navigating: false,
    pendingPromotion: null,
    syncedPly: 7,
    syncedGameId: "g1",
  };
  let called = 0;
  assert.equal(
    await executeNavigate({
      appState: roomApp,
      index: 1,
      callNavigate: async () => {
        called += 1;
      },
      applyState: () => {},
    }),
    false,
  );
  assert.equal(called, 0);
});

test("shouldApplyPolledState blocks stale polls while a local sync is pending", () => {
  const game = buildGame(CAPTURE_LINE);
  const current = projectGameAtPly(game, 3);
  const syncish = { syncedPly: 7, syncedGameId: "g1" };
  const stale = { ...game, ply: 7 };

  assert.equal(shouldApplyPolledState(current, stale, syncish), false);
  assert.equal(shouldApplyPolledState(current, { ...stale, total_plies: 8 }, syncish), true);
  assert.equal(shouldApplyPolledState(current, { ...stale, game_id: "g2" }, syncish), true);
  assert.equal(
    shouldApplyPolledState(current, { ...stale, status: { ...stale.status, state: "resigned" } }, syncish),
    true,
  );
  const roomCurrent = { ...current, room: { room_id: "r1", status: "active", seat: "white" } };
  assert.equal(
    shouldApplyPolledState(roomCurrent, { ...stale, room: { room_id: "r1", status: "finished", seat: "white" } }, syncish),
    true,
  );
  assert.equal(shouldApplyPolledState(current, stale, { syncedPly: 3, syncedGameId: "g1" }), true);
});

test("app wiring flushes the viewed ply before make_move and export_pgn", () => {
  const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
  const appJs = read("../../src/arychess/web/assets/js/app.js");
  const flushAt = appJs.indexOf("await ensureServerPlySynced()");
  assert.ok(flushAt > 0);
  assert.ok(flushAt < appJs.indexOf('call("make_move"'));
  assert.match(appJs, /onBeforeExport: \(\) => ensureServerPlySynced\(\)/);
  assert.match(appJs, /explorer\?\.refreshIfDirty\(\)/);
  assert.match(appJs, /shouldApplyPolledState\(app\.game, state, app\)/);

  const importPanel = read("../../src/arychess/web/assets/js/importPanel.js");
  assert.ok(importPanel.indexOf("await this.onBeforeExport()") < importPanel.indexOf('call("export_pgn")'));

  const reviewPanel = read("../../src/arychess/web/assets/js/reviewPanel.js");
  assert.ok(reviewPanel.indexOf("await this.onBeforeExport()") < reviewPanel.indexOf('call("export_pgn")'));

  const explorer = read("../../src/arychess/web/assets/js/explorer.js");
  assert.match(explorer, /refreshIfDirty\(\)/);
  assert.match(explorer, /this\.dirty = true/);
});
