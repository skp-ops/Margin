(() => {
  "use strict";

  const OUTBOX_STORAGE_KEY = "periodical_learning_outbox_v1";
  const MIGRATION_STORAGE_KEY = "periodical_learning_migration_v1";
  const MAX_OUTBOX_OPERATIONS = 1000;

  function operationId(prefix = "learning") {
    const safePrefix = String(prefix || "learning").replace(/[^a-z0-9_-]+/gi, "-");
    if (globalThis.crypto?.randomUUID) {
      return `${safePrefix}-${globalThis.crypto.randomUUID()}`;
    }
    return `${safePrefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  }

  function createOperation(type, payload, prefix = type) {
    return {
      op_id: operationId(prefix),
      type: String(type || ""),
      payload: payload && typeof payload === "object" ? { ...payload } : {},
      queued_at: new Date().toISOString(),
    };
  }

  function normalizeOutbox(value, limit = MAX_OUTBOX_OPERATIONS) {
    let rows = value;
    if (typeof rows === "string") {
      try {
        rows = JSON.parse(rows);
      } catch (_) {
        rows = [];
      }
    }
    if (!Array.isArray(rows)) return [];
    const byId = new Map();
    for (const row of rows) {
      if (!row || typeof row !== "object") continue;
      const opId = String(row.op_id || "").trim();
      const type = String(row.type || "").trim();
      if (!opId || !["article_progress", "attempt", "activity"].includes(type)) continue;
      if (!row.payload || typeof row.payload !== "object" || Array.isArray(row.payload)) continue;
      byId.set(opId, {
        op_id: opId,
        type,
        payload: { ...row.payload },
        queued_at: String(row.queued_at || new Date().toISOString()),
      });
    }
    return Array.from(byId.values())
      .sort((left, right) => left.queued_at.localeCompare(right.queued_at))
      .slice(-Math.max(1, Number(limit) || MAX_OUTBOX_OPERATIONS));
  }

  function numeric(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function mergeAttemptLists(serverAttempts, localAttempts) {
    const rows = new Map();
    for (const attempt of [
      ...(Array.isArray(serverAttempts) ? serverAttempts : []),
      ...(Array.isArray(localAttempts) ? localAttempts : []),
    ]) {
      if (!attempt || typeof attempt !== "object" || !attempt.id) continue;
      const key = `${String(attempt.id)}\u0000${String(attempt.at || "")}`;
      const existing = rows.get(key);
      if (!existing || String(attempt.at || "") >= String(existing.at || "")) {
        rows.set(key, { ...attempt });
      }
    }
    return Array.from(rows.values())
      .sort((left, right) => String(left.at || "").localeCompare(String(right.at || "")))
      .slice(-300);
  }

  function wrongIdsFromAttempts(attempts) {
    const latest = new Map();
    for (const attempt of Array.isArray(attempts) ? attempts : []) {
      if (!attempt?.id) continue;
      latest.set(String(attempt.id), attempt);
    }
    return Array.from(latest.entries())
      .filter(([, attempt]) => attempt.correct !== true)
      .map(([id]) => id)
      .slice(-100);
  }

  function mergeProgressRecords(serverRecord, localRecord) {
    if (!serverRecord || typeof serverRecord !== "object") {
      return localRecord && typeof localRecord === "object" ? { ...localRecord } : {};
    }
    if (!localRecord || typeof localRecord !== "object") return { ...serverRecord };
    const serverTime = String(serverRecord.lastStudiedAt || "");
    const localTime = String(localRecord.lastStudiedAt || "");
    const serverMarker = String(serverRecord.updatedAt || serverTime);
    const localMarker = String(localRecord.updatedAt || localTime);
    const newer = localMarker >= serverMarker ? localRecord : serverRecord;
    const practiceAttempts = mergeAttemptLists(
      serverRecord.practiceAttempts,
      localRecord.practiceAttempts
    );
    const readingAuthoritative =
      serverRecord.readingAuthoritative === true ||
      localRecord.readingAuthoritative === true;
    return {
      ...serverRecord,
      ...newer,
      reading: readingAuthoritative
        ? numeric(newer.reading)
        : Math.max(numeric(serverRecord.reading), numeric(localRecord.reading)),
      readingAuthoritative,
      practice: Math.max(numeric(serverRecord.practice), numeric(localRecord.practice)),
      practiceTotal: Math.max(
        numeric(serverRecord.practiceTotal),
        numeric(localRecord.practiceTotal)
      ),
      vocab: Math.max(numeric(serverRecord.vocab), numeric(localRecord.vocab)),
      attempts: Math.max(numeric(serverRecord.attempts), numeric(localRecord.attempts)),
      activeParagraph:
        newer.activeParagraph == null
          ? numeric(serverRecord.activeParagraph)
          : numeric(newer.activeParagraph),
      revision: Math.max(numeric(serverRecord.revision), numeric(localRecord.revision)),
      updatedAt: [serverMarker, localMarker].sort().at(-1) || "",
      lastStudiedAt: [serverTime, localTime].sort().at(-1) || "",
      activityDates: Array.from(
        new Set([
          ...(Array.isArray(serverRecord.activityDates) ? serverRecord.activityDates : []),
          ...(Array.isArray(localRecord.activityDates) ? localRecord.activityDates : []),
        ])
      )
        .filter(Boolean)
        .sort()
        .slice(-180),
      practiceAttempts,
      wrongExerciseIds: wrongIdsFromAttempts(practiceAttempts),
    };
  }

  function mergeProgressMaps(serverProgress, localProgress) {
    const merged = {};
    const serverRows =
      serverProgress && typeof serverProgress === "object" ? serverProgress : {};
    const localRows =
      localProgress && typeof localProgress === "object" ? localProgress : {};
    for (const id of new Set([...Object.keys(serverRows), ...Object.keys(localRows)])) {
      merged[id] = mergeProgressRecords(serverRows[id], localRows[id]);
    }
    return merged;
  }

  function enqueueOperation(outbox, operation) {
    const rows = normalizeOutbox(outbox);
    const normalized = normalizeOutbox([operation])[0];
    if (!normalized) return rows;
    return [...rows.filter((row) => row.op_id !== normalized.op_id), normalized].slice(
      -MAX_OUTBOX_OPERATIONS
    );
  }

  function enqueueArticlePatch(outbox, payload, { coalesce = true } = {}) {
    const rows = normalizeOutbox(outbox);
    const articleUid = String(payload?.article_uid || "");
    if (!articleUid) return rows;
    let existingIndex = -1;
    if (coalesce) {
      for (let index = rows.length - 1; index >= 0; index -= 1) {
        const row = rows[index];
        if (
          row.type === "article_progress" &&
          String(row.payload?.article_uid || "") === articleUid
        ) {
          existingIndex = index;
          break;
        }
      }
    }
    if (existingIndex >= 0) {
      const existing = rows[existingIndex];
      rows[existingIndex] = {
        ...existing,
        payload: { ...existing.payload, ...payload },
      };
      return rows;
    }
    return enqueueOperation(rows, createOperation("article_progress", payload, "article"));
  }

  const api = Object.freeze({
    OUTBOX_STORAGE_KEY,
    MIGRATION_STORAGE_KEY,
    MAX_OUTBOX_OPERATIONS,
    operationId,
    createOperation,
    normalizeOutbox,
    mergeProgressRecords,
    mergeProgressMaps,
    enqueueOperation,
    enqueueArticlePatch,
  });

  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.PeriodicalLearningSync = api;
})();
