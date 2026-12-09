import test from "node:test";
import assert from "node:assert/strict";

// Minimal browser globals so wasmEngine.js loads cleanly in Node.
globalThis.window = {
  setTimeout: (...args) => setTimeout(...args),
  clearTimeout: (...args) => clearTimeout(...args),
};
if (!globalThis.performance) {
  globalThis.performance = { now: () => Date.now() };
}

class FakeWorker {
  static instances = [];
  static handler = null;

  constructor(url) {
    this.url = url;
    this.commands = [];
    this.terminated = false;
    this.onmessage = null;
    this.onerror = null;
    FakeWorker.instances.push(this);
  }

  postMessage(command) {
    this.commands.push(command);
    if (FakeWorker.handler) {
      FakeWorker.handler(this, command);
    }
  }

  emit(line) {
    if (this.onmessage) {
      this.onmessage({ data: line });
    }
  }

  terminate() {
    this.terminated = true;
  }
}

globalThis.Worker = FakeWorker;

const {
  MATE_CP,
  WasmEngineClient,
  eloProfile,
  formatScore,
  normalizeSearch,
  pacingDelay,
  parseInfo,
  winProbability,
} = await import("../../src/chess_master/web/assets/js/wasmEngine.js");

const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const BLACK_TURN_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1";
const FOOLS_MATE_WHITE_CHECKMATED = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3";
const BLACK_CHECKMATED_FEN = "rnbqkbnR/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBN1 b Qkq - 0 3";

test("parseInfo parses standard cp, mate, and pv lines", () => {
  const cpLine = parseInfo(
    "info depth 14 seldepth 20 multipv 1 score cp 42 nodes 12000 time 180 pv e2e4 e7e5 g1f3",
  );
  assert.deepEqual(cpLine, {
    depth: 14,
    seldepth: 20,
    multipv: 1,
    nodes: 12000,
    time: 180,
    cp: 42,
    mate: null,
    pv: ["e2e4", "e7e5", "g1f3"],
  });

  const mateLine = parseInfo("info depth 10 multipv 2 score mate -3 nodes 500 time 12 pv d2d4 d7d5");
  assert.deepEqual(mateLine, {
    depth: 10,
    seldepth: 0,
    multipv: 2,
    nodes: 500,
    time: 12,
    cp: null,
    mate: -3,
    pv: ["d2d4", "d7d5"],
  });

  assert.equal(parseInfo("info currmove e2e4 currmovenumber 1"), null);
  assert.equal(parseInfo("info string NNUE evaluation using nn-123.nnue"), null);
});

test("parseInfo ignores upperbound and lowerbound aspiration lines", () => {
  assert.equal(
    parseInfo("info depth 12 seldepth 16 multipv 1 score cp 85 upperbound nodes 900 pv e2e4 e7e5"),
    null,
  );
  assert.equal(
    parseInfo("info depth 12 seldepth 16 multipv 1 score cp 15 lowerbound nodes 900 pv d2d4 d7d5"),
    null,
  );
  assert.equal(
    parseInfo("info depth 12 multipv 1 score mate -2 upperbound pv c2c4"),
    null,
  );
});

test("normalizeSearch normalizes cp sign for White and Black to move", () => {
  const whiteResult = normalizeSearch(
    START_FEN,
    [{ depth: 12, seldepth: 15, multipv: 1, nodes: 100, time: 10, cp: 150, mate: null, pv: ["e2e4"] }],
    12,
  );
  assert.equal(whiteResult.score_cp, 150);
  assert.equal(whiteResult.score_text, "+1.5");
  assert.ok(whiteResult.win_prob_white > 50);

  const blackResult = normalizeSearch(
    BLACK_TURN_FEN,
    [{ depth: 12, seldepth: 15, multipv: 1, nodes: 100, time: 10, cp: 150, mate: null, pv: ["e7e5"] }],
    12,
  );
  assert.equal(blackResult.score_cp, -150);
  assert.equal(blackResult.score_text, "-1.5");
  assert.ok(blackResult.win_prob_white < 50);
});

test("normalizeSearch handles winning and losing mates for both sides", () => {
  // White to move, getting mated in 2 -> negative mate, negative cp, 0% White win
  const whiteLosingMate = normalizeSearch(
    START_FEN,
    [{ depth: 10, seldepth: 10, multipv: 1, nodes: 50, time: 5, cp: null, mate: -2, pv: ["e2e4"] }],
    10,
  );
  assert.equal(whiteLosingMate.mate, -2);
  assert.equal(whiteLosingMate.score_cp, -(MATE_CP - 200));
  assert.equal(whiteLosingMate.win_prob_white, 0);
  assert.equal(whiteLosingMate.score_text, "-M2");

  // Black to move, getting mated in 2 -> positive mate (White wins), positive cp, 100% White win
  const blackLosingMate = normalizeSearch(
    BLACK_TURN_FEN,
    [{ depth: 10, seldepth: 10, multipv: 1, nodes: 50, time: 5, cp: null, mate: -2, pv: ["e7e5"] }],
    10,
  );
  assert.equal(blackLosingMate.mate, 2);
  assert.equal(blackLosingMate.score_cp, MATE_CP - 200);
  assert.equal(blackLosingMate.win_prob_white, 100);
  assert.equal(blackLosingMate.score_text, "M2");

  // Black to move, delivering mate in 3 -> negative mate (Black wins), negative cp, 0% White win
  const blackWinningMate = normalizeSearch(
    BLACK_TURN_FEN,
    [{ depth: 10, seldepth: 10, multipv: 1, nodes: 50, time: 5, cp: null, mate: 3, pv: ["e7e5"] }],
    10,
  );
  assert.equal(blackWinningMate.mate, -3);
  assert.equal(blackWinningMate.score_cp, -(MATE_CP - 300));
  assert.equal(blackWinningMate.win_prob_white, 0);
  assert.equal(blackWinningMate.score_text, "-M3");
});

test("normalizeSearch and formatScore handle mate 0 cleanly", () => {
  assert.equal(formatScore(MATE_CP, 0), "M0");
  assert.equal(formatScore(-MATE_CP, 0), "M0");
  assert.notEqual(formatScore(MATE_CP, 0), "-M0");
  assert.equal(formatScore(0, null), "0.0");

  // White is checkmated (White to move, mate 0 -> Black won)
  const whiteMated = normalizeSearch(
    FOOLS_MATE_WHITE_CHECKMATED,
    [{ depth: 0, seldepth: 0, multipv: 1, nodes: 0, time: 0, cp: null, mate: 0, pv: ["g1f3"] }],
    0,
  );
  assert.equal(whiteMated.mate, 0);
  assert.equal(whiteMated.score_cp, -MATE_CP);
  assert.equal(whiteMated.win_prob_white, 0);
  assert.equal(whiteMated.score_text, "M0");

  // Black is checkmated (Black to move, mate 0 -> White won)
  const blackMated = normalizeSearch(
    BLACK_CHECKMATED_FEN,
    [{ depth: 0, seldepth: 0, multipv: 1, nodes: 0, time: 0, cp: null, mate: 0, pv: ["e8e7"] }],
    0,
  );
  assert.equal(blackMated.mate, 0);
  assert.equal(blackMated.score_cp, MATE_CP);
  assert.equal(blackMated.win_prob_white, 100);
  assert.equal(blackMated.score_text, "M0");
});

test("WasmEngineClient preemption resolves null and does not poison cache", async () => {
  FakeWorker.instances = [];
  let goCount = 0;
  let activeWorker = null;

  FakeWorker.handler = (worker, cmd) => {
    activeWorker = worker;
    if (cmd === "uci") {
      queueMicrotask(() => worker.emit("uciok"));
    } else if (cmd === "isready") {
      queueMicrotask(() => worker.emit("readyok"));
    } else if (cmd.startsWith("go ")) {
      goCount += 1;
      if (goCount === 1) {
        // First search stays open at depth 2 until stopped.
        queueMicrotask(() => {
          worker.emit("info depth 2 multipv 1 score cp 999 nodes 10 time 1 pv e2e4");
        });
      } else if (goCount === 2) {
        // Preempting search finishes normally at depth 12.
        queueMicrotask(() => {
          worker.emit("info depth 12 multipv 1 score cp -30 nodes 500 time 10 pv d7d5");
          worker.emit("bestmove d7d5");
        });
      } else if (goCount === 3) {
        // Re-requesting the first position must run a fresh search (not cached shallow 999).
        queueMicrotask(() => {
          worker.emit("info depth 12 multipv 1 score cp 25 nodes 600 time 12 pv e2e4");
          worker.emit("bestmove e2e4");
        });
      }
    } else if (cmd === "stop") {
      queueMicrotask(() => worker.emit("bestmove e2e4"));
    }
  };

  const client = new WasmEngineClient();
  const token1 = { game_id: "g1", revision: 1, ply: 0, fen: START_FEN };
  const token2 = { game_id: "g1", revision: 2, ply: 1, fen: BLACK_TURN_FEN };

  const p1 = client.analyzePosition(token1, START_FEN, [], 12, 1);
  // Wait for first search to emit depth 2 and enter active state.
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(client.current);

  const p2 = client.analyzePosition(token2, START_FEN, ["e2e4"], 12, 1);
  // analyzePosition awaits this.start() before _enqueue runs.
  await Promise.resolve();
  assert.equal(client.current.stopped, true);
  assert.ok(activeWorker.commands.includes("stop"));

  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(r1, null);
  assert.equal(r2.score_cp, 30);
  assert.equal(client.cache.size, 1);

  // Now ask for token1 again: it must NOT hit a poisoned cache entry with cp 999.
  const r1Retry = await client.analyzePosition(token1, START_FEN, [], 12, 1);
  assert.equal(goCount, 3);
  assert.equal(r1Retry.cached, false);
  assert.equal(r1Retry.score_cp, 25);

  // Asking once more for the exact same token1 & moves now hits the valid cache.
  const r1Cached = await client.analyzePosition(token1, START_FEN, [], 12, 1);
  assert.equal(goCount, 3);
  assert.equal(r1Cached.cached, true);
  assert.equal(r1Cached.score_cp, 25);

  client.dispose();
  FakeWorker.handler = null;
});

test("WasmEngineClient computeBotMove sends full move history and skips redundant setoption", async () => {
  FakeWorker.instances = [];
  FakeWorker.handler = (worker, cmd) => {
    if (cmd === "uci") {
      queueMicrotask(() => worker.emit("uciok"));
    } else if (cmd === "isready") {
      queueMicrotask(() => worker.emit("readyok"));
    } else if (cmd.startsWith("go ")) {
      queueMicrotask(() => {
        worker.emit("info depth 12 multipv 1 score cp 15 nodes 400 time 10 pv g1f3");
        worker.emit("bestmove g1f3");
      });
    }
  };

  const client = new WasmEngineClient();
  const moves = ["e2e4", "e7e5"];
  const token = { game_id: "g2", revision: 3, ply: 2, fen: null };

  const uci1 = await client.computeBotMove(token, START_FEN, moves, 1600, "instant");
  assert.equal(uci1, "g1f3");

  const worker = FakeWorker.instances[0];
  assert.ok(worker.commands.includes(`position fen ${START_FEN} moves e2e4 e7e5`));

  const setOptionCountAfterFirst = worker.commands.filter((c) => c.startsWith("setoption ")).length;
  // Threads and Hash were sent during uciok handshake, then MultiPV/UCI_LimitStrength/Skill Level/UCI_Elo in _search.
  assert.equal(setOptionCountAfterFirst, 6);

  // Second bot move with identical strength options must send ZERO additional setoption commands.
  const uci2 = await client.computeBotMove(
    { game_id: "g2", revision: 5, ply: 4, fen: null },
    START_FEN,
    ["e2e4", "e7e5", "g1f3", "b8c6"],
    1600,
    "instant",
  );
  assert.equal(uci2, "g1f3");
  const setOptionCountAfterSecond = worker.commands.filter((c) => c.startsWith("setoption ")).length;
  assert.equal(setOptionCountAfterSecond, 6);

  // After dispose + restart, tracked options reset and are sent again cleanly.
  client.dispose();
  await client.start();
  const worker2 = FakeWorker.instances[1];
  assert.ok(worker2.commands.includes("setoption name Threads value 1"));
  assert.ok(worker2.commands.includes("setoption name Hash value 64"));

  client.dispose();
  FakeWorker.handler = null;
});

test("WasmEngineClient higher-priority bot job preempts running analysis without caching shallow eval", async () => {
  FakeWorker.instances = [];
  let goCount = 0;

  FakeWorker.handler = (worker, cmd) => {
    if (cmd === "uci") {
      queueMicrotask(() => worker.emit("uciok"));
    } else if (cmd === "isready") {
      queueMicrotask(() => worker.emit("readyok"));
    } else if (cmd.startsWith("go ")) {
      goCount += 1;
      if (goCount === 1) {
        queueMicrotask(() => {
          worker.emit("info depth 1 multipv 1 score cp 777 nodes 5 time 1 pv e2e4");
        });
      } else if (goCount === 2) {
        queueMicrotask(() => {
          worker.emit("info depth 10 multipv 1 score cp -20 nodes 300 time 10 pv e7e5");
          worker.emit("bestmove e7e5");
        });
      }
    } else if (cmd === "stop") {
      queueMicrotask(() => worker.emit("bestmove e2e4"));
    }
  };

  const client = new WasmEngineClient();
  const analysisToken = { game_id: "g3", revision: 1, ply: 0, fen: START_FEN };
  const botToken = { game_id: "g3", revision: 2, ply: 1, fen: BLACK_TURN_FEN };

  const analysisPromise = client.analyzePosition(analysisToken, START_FEN, [], 12, 1);
  await new Promise((r) => setTimeout(r, 15));
  assert.ok(client.current);

  const botPromise = client.computeBotMove(botToken, START_FEN, ["e2e4"], 1600, "instant");
  await Promise.resolve();
  assert.equal(client.current.stopped, true);

  const [analysisResult, botMove] = await Promise.all([analysisPromise, botPromise]);
  assert.equal(analysisResult, null);
  assert.equal(botMove, "e7e5");
  assert.equal(client.cache.size, 0);

  client.dispose();
  FakeWorker.handler = null;
});

test("computeBotMove pacing subtracts elapsed search time instead of stacking", async () => {
  FakeWorker.instances = [];
  const origSetTimeout = globalThis.window.setTimeout;
  const origPerfNow = globalThis.performance.now;
  const recordedSleeps = [];
  let now = 1000;

  globalThis.performance.now = () => now;
  globalThis.window.setTimeout = (fn, ms, ...args) => {
    // Capture only sleep() delays after the search finishes; handshake timers are 30000ms.
    if (ms !== 30000) recordedSleeps.push(ms);
    return origSetTimeout(fn, 0, ...args);
  };

  FakeWorker.handler = (worker, cmd) => {
    if (cmd === "uci") {
      queueMicrotask(() => worker.emit("uciok"));
    } else if (cmd === "isready") {
      queueMicrotask(() => worker.emit("readyok"));
    } else if (cmd.startsWith("go ")) {
      // Simulate 500ms of search time elapsing before bestmove arrives.
      now += 500;
      queueMicrotask(() => {
        worker.emit("info depth 10 multipv 1 score cp 0 nodes 100 time 500 pv e7e5");
        worker.emit("bestmove e7e5");
      });
    }
  };

  try {
    const client = new WasmEngineClient();
    const token = { game_id: "g4", revision: 1, ply: 1, fen: BLACK_TURN_FEN };
    // "bullet" pace is [350, 650] ms; with 500ms search time, sleep must be <= 150ms (650 - 500).
    const uci = await client.computeBotMove(token, START_FEN, ["e2e4"], 1600, "bullet");
    assert.equal(uci, "e7e5");
    for (const ms of recordedSleeps) {
      assert.ok(ms <= 150, `Expected remaining sleep <= 150ms, got ${ms}ms`);
    }
    client.dispose();
  } finally {
    globalThis.window.setTimeout = origSetTimeout;
    globalThis.performance.now = origPerfNow;
    FakeWorker.handler = null;
  }
});

test("eloProfile, winProbability, and pacingDelay match expected bounds", () => {
  assert.equal(winProbability(0), 50);
  assert.ok(winProbability(400) > 80);
  assert.ok(winProbability(-400) < 20);

  assert.equal(eloProfile(3000).mode, "full");
  assert.equal(eloProfile(1600).mode, "limit_strength");
  assert.equal(eloProfile(800).mode, "skill_weighted");

  assert.equal(pacingDelay("instant", 50000), 0);
  const lowClock = pacingDelay("rapid", 5000);
  assert.ok(lowClock >= 180 && lowClock <= 260);
});

test("post-handshake worker error recovers and next start respawns", async () => {
  FakeWorker.instances = [];
  FakeWorker.handler = (worker, cmd) => {
    if (cmd === "uci") {
      queueMicrotask(() => worker.emit("uciok"));
    } else if (cmd === "isready") {
      queueMicrotask(() => worker.emit("readyok"));
    } else if (cmd.startsWith("go ")) {
      queueMicrotask(() => {
        worker.emit("info depth 12 multipv 3 score cp 20 nodes 10 time 1 pv e2e4");
        worker.emit("bestmove e2e4");
      });
    }
  };
  try {
    const client = new WasmEngineClient();
    await client.start();
    assert.equal(client.status, "ready");
    const crashed = FakeWorker.instances.at(-1);
    crashed.onerror({ message: "boom" });
    assert.equal(crashed.terminated, true);
    assert.equal(client.status, "error");
    assert.equal(client.readyPromise, null);
    assert.equal(client.worker, null);
    assert.equal(client.current, null);
    assert.deepEqual(client.jobs, []);
    const before = FakeWorker.instances.length;
    await client.start();
    assert.equal(FakeWorker.instances.length, before + 1);
    assert.equal(client.status, "ready");
    await client.analyzePosition(
      { game_id: "g", revision: 1, ply: 0, fen: START_FEN },
      START_FEN,
      [],
      12,
      3,
    );
    const respawned = FakeWorker.instances.at(-1);
    assert.ok(respawned.commands.some((cmd) => cmd.includes("movetime 1200")));
    client.dispose();
  } finally {
    FakeWorker.handler = null;
  }
});
