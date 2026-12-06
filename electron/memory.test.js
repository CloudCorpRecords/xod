// The memory watchdog's decisions (electron/memory.js), with no Electron running:
//   node --test electron/memory.test.js
const { test } = require("node:test");
const assert = require("node:assert");
const {
  SOFT_LIMIT_MB, HARD_LIMIT_MB, APP_WINDOW_CAP,
  totalMB, decideShed, due, lruExcess,
} = require("./memory");

const metric = (kb) => ({ memory: { workingSetSize: kb } });

test("totalMB sums working sets and tolerates junk", () => {
  assert.equal(totalMB([metric(1024 * 100), metric(1024 * 50)]), 150);
  assert.equal(totalMB([]), 0);
  assert.equal(totalMB(null), 0);
  assert.equal(totalMB([{}, { memory: {} }, metric(2048)]), 2);
});

test("a fresh app (~600 MB) sheds nothing", () => {
  assert.equal(decideShed({ totalMB: 600, windowVisible: true }), "none");
  assert.equal(decideShed({ totalMB: 600, windowVisible: false }), "none");
  assert.equal(decideShed({ totalMB: SOFT_LIMIT_MB - 1, windowVisible: false }), "none");
});

test("past the soft limit the shed is soft, seen or unseen", () => {
  assert.equal(decideShed({ totalMB: SOFT_LIMIT_MB, windowVisible: true }), "soft");
  assert.equal(decideShed({ totalMB: SOFT_LIMIT_MB, windowVisible: false }), "soft");
  assert.equal(decideShed({ totalMB: HARD_LIMIT_MB - 1, windowVisible: false }), "soft");
});

test("past the hard limit: reset only when the window is hidden", () => {
  assert.equal(decideShed({ totalMB: HARD_LIMIT_MB, windowVisible: false }), "reset");
  assert.equal(decideShed({ totalMB: 8920, windowVisible: false }), "reset");   // the 2026-12-06 blow-up
  assert.equal(decideShed({ totalMB: HARD_LIMIT_MB, windowVisible: true }), "soft");
  assert.equal(decideShed({ totalMB: 8920, windowVisible: true }), "soft");
});

test("decideShed tolerates missing input", () => {
  assert.equal(decideShed(), "none");
  assert.equal(decideShed({}), "none");
  assert.equal(decideShed({ totalMB: "banana", windowVisible: false }), "none");
});

test("due() honours cooldowns", () => {
  assert.equal(due(0, 1000, 5000), true);          // never ran: due
  assert.equal(due(null, 1000, 5000), true);
  assert.equal(due(1000, 5999, 5000), false);
  assert.equal(due(1000, 6000, 5000), true);
});

test("lruExcess closes the oldest past the cap", () => {
  const entries = [
    { key: "a", lastUsedAt: 300 },
    { key: "b", lastUsedAt: 100 },
    { key: "c", lastUsedAt: 200 },
    { key: "d", lastUsedAt: 400 },
  ];
  assert.deepEqual(lruExcess(entries, APP_WINDOW_CAP), ["b"]);
  assert.deepEqual(lruExcess(entries, 2), ["b", "c"]);
  assert.deepEqual(lruExcess(entries, 4), []);
  assert.deepEqual(lruExcess(entries.slice(0, 2), APP_WINDOW_CAP), []);
  assert.deepEqual(lruExcess(null, 2), []);
  assert.deepEqual(lruExcess([{ key: "x" }, { key: "y", lastUsedAt: 5 }], 1), ["x"]);   // untested window counts as oldest
});
