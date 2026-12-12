import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const moduleRecord = { exports: {} };
const factory = vm.runInThisContext(
  `(function (module, exports, window) {\n${
    fs.readFileSync(new URL("../web/learning-state.js", import.meta.url), "utf8")
  }\n})`,
  { filename: "learning-state.js" }
);
factory(moduleRecord, moduleRecord.exports, undefined);
const sync = moduleRecord.exports;

test("outbox normalization drops malformed rows and deduplicates operation ids", () => {
  const rows = sync.normalizeOutbox([
    { op_id: "one", type: "attempt", payload: { value: 1 } },
    { op_id: "one", type: "attempt", payload: { value: 2 } },
    { op_id: "bad", type: "unknown", payload: {} },
    { op_id: "missing-payload", type: "activity" },
  ]);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].payload.value, 2);
});

test("progress merge preserves the strongest progress and latest active paragraph", () => {
  const merged = sync.mergeProgressRecords(
    {
      reading: 42,
      practice: 5,
      practiceTotal: 10,
      vocab: 1,
      activeParagraph: 3,
      revision: 4,
      lastStudiedAt: "2026-12-08T08:00:00Z",
      activityDates: ["2026-12-07"],
      practiceAttempts: [
        {
          id: "ex-1",
          type: "choice",
          correct: false,
          prompt: "First",
          at: "2026-12-08T07:00:00Z",
        },
      ],
    },
    {
      reading: 70,
      practice: 3,
      practiceTotal: 12,
      vocab: 4,
      activeParagraph: 7,
      revision: 3,
      lastStudiedAt: "2026-12-08T09:00:00Z",
      activityDates: ["2026-12-08"],
      practiceAttempts: [
        {
          id: "ex-1",
          type: "choice",
          correct: true,
          prompt: "First",
          at: "2026-12-08T09:00:00Z",
        },
      ],
    }
  );
  assert.equal(merged.reading, 70);
  assert.equal(merged.practice, 5);
  assert.equal(merged.practiceTotal, 12);
  assert.equal(merged.vocab, 4);
  assert.equal(merged.activeParagraph, 7);
  assert.equal(merged.revision, 4);
  assert.equal(merged.practiceAttempts.length, 2);
  assert.deepEqual(merged.wrongExerciseIds, []);
  assert.deepEqual(merged.activityDates, ["2026-12-07", "2026-12-08"]);
});

test("authoritative section reading can replace a stale higher value", () => {
  const merged = sync.mergeProgressRecords(
    {
      reading: 100,
      activeParagraph: 3,
      revision: 4,
      updatedAt: "2026-12-08T08:00:00Z",
    },
    {
      reading: 12,
      readingAuthoritative: true,
      activeParagraph: 1,
      revision: 4,
      updatedAt: "2026-12-08T09:00:00Z",
    }
  );
  assert.equal(merged.reading, 12);
  assert.equal(merged.readingAuthoritative, true);
});

test("article patches coalesce only for the same article while unsent", () => {
  let outbox = sync.enqueueArticlePatch([], {
    article_uid: "art-1",
    reading_percent: 10,
    client_revision: 0,
  });
  const operationId = outbox[0].op_id;
  outbox = sync.enqueueArticlePatch(outbox, {
    article_uid: "art-1",
    reading_percent: 20,
    client_revision: 0,
  });
  assert.equal(outbox.length, 1);
  assert.equal(outbox[0].op_id, operationId);
  assert.equal(outbox[0].payload.reading_percent, 20);

  outbox = sync.enqueueArticlePatch(outbox, {
    article_uid: "art-2",
    reading_percent: 30,
    client_revision: 0,
  });
  assert.equal(outbox.length, 2);
});

test("attempt and activity operations are distinct idempotent entries", () => {
  let outbox = sync.enqueueOperation(
    [],
    sync.createOperation("attempt", { article_uid: "art-1" })
  );
  outbox = sync.enqueueOperation(
    outbox,
    sync.createOperation("activity", { event_type: "reading_session" })
  );
  assert.equal(outbox.length, 2);
  assert.notEqual(outbox[0].op_id, outbox[1].op_id);
  assert.deepEqual(
    outbox.map((row) => row.type),
    ["attempt", "activity"]
  );
});
