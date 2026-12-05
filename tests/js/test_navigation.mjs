import test from "node:test";
import assert from "node:assert/strict";

import { canHumanMove, executeNavigate } from "../../src/chess_master/web/assets/js/state.js";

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
