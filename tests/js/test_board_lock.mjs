import test from "node:test";
import assert from "node:assert/strict";

import { BoardController } from "../../src/arychess/web/assets/js/board.js";

const START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

function makeController(onMove) {
  const controller = Object.create(BoardController.prototype);
  controller.game = { fen: START, turn: "white", status: {}, last_move: null };
  controller.pendingPromotion = null;
  controller.sandbox = null;
  controller.preview = null;
  controller.orientation = "white";
  controller.canPlay = true;
  controller.locks = 0;
  controller.renders = 0;
  controller.lock = () => {
    controller.locks += 1;
  };
  controller.render = () => {
    controller.renders += 1;
  };
  controller.onMove = onMove;
  return controller;
}

test("handleDrop restores the board when onMove rejects synchronously or asynchronously", async () => {
  const sync = makeController(() => false);
  sync.handleDrop("e2", "e4");
  assert.equal(sync.locks, 1);
  assert.equal(sync.renders, 1);

  const asyncFalse = makeController(() => Promise.resolve(false));
  asyncFalse.handleDrop("e2", "e4");
  await Promise.resolve();
  assert.equal(asyncFalse.renders, 1);

  const failed = makeController(() => Promise.reject(new Error("network")));
  failed.handleDrop("e2", "e4");
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(failed.renders, 1);

  const accepted = makeController(() => Promise.resolve(true));
  accepted.handleDrop("e2", "e4");
  await Promise.resolve();
  assert.equal(accepted.renders, 0);
});
