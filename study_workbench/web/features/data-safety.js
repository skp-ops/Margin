/** Formatting helpers and the data safety center. */
  window.formatNumber = function formatNumber(value) {
    return Number(value || 0).toLocaleString("zh-CN");
  }

  window.formatBytes = function formatBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024) return `${formatNumber(bytes)} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  window.formatDate = function formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return new Intl.DateTimeFormat("zh-CN", {
      month: "short",
      day: "numeric",
    }).format(date);
  }

  window.publisherOf = function publisherOf(article) {
    return article.publisher || article.source || "精读档案";
  }

  window.articleTitle = function articleTitle(article) {
    return article.title_cn || article.title_en || article.title || "未命名精读";
  }

  window.articleRankLabel = function articleRankLabel(article) {
    return article.recommended_rank || "段位待计算";
  }

  window.rankKeyFor = function rankKeyFor(value) {
    const raw = String(value?.key || value || "").trim().toLowerCase();
    const direct = [
      "iron",
      "bronze",
      "silver",
      "gold",
      "platinum",
      "diamond",
      "ascendant",
      "immortal",
      "radiant",
    ].find((key) => raw.includes(key));
    if (direct) return direct;
    const labels = {
      "黑铁": "iron",
      "青铜": "bronze",
      "白银": "silver",
      "黄金": "gold",
      "白金": "platinum",
      "钻石": "diamond",
      "超凡": "ascendant",
      "神话": "immortal",
      "辐能": "radiant",
    };
    return Object.entries(labels).find(([label]) => raw.includes(label))?.[1] || "iron";
  }

  window.rankIconMarkup = function rankIconMarkup(value, className = "") {
    const key = rankKeyFor(value);
    return `<svg class="${escapeHTML(className)}" viewBox="0 0 64 64" aria-hidden="true"><use href="#rank-${key}"/></svg>`;
  }

  window.rankMiniBadgeMarkup = function rankMiniBadgeMarkup(value, label) {
    return `${rankIconMarkup(value)}<span>${escapeHTML(label || "段位待计算")}</span>`;
  }

  window.articleSubtitle = function articleSubtitle(article) {
    if (article.title_cn && article.title_en) return article.title_en;
    return article.category || article.source || "Margin study";
  }

  window.progressSummary = function progressSummary(article) {
    const record = state.progress[article.id] || {};
    const reading = Math.min(100, Math.max(0, Number(record.reading) || 0));
    const exerciseTotal = Math.max(0, Number(article.exercise_count) || 0);
    const practice = Math.min(exerciseTotal, Math.max(0, Number(record.practice) || 0));
    const vocabTotal = Math.max(0, Number(article.vocab_count) || 0);
    const vocab = Math.min(vocabTotal, Math.max(0, Number(record.vocab) || 0));
    const practicePercent = exerciseTotal ? (practice / exerciseTotal) * 100 : 0;
    const overall = exerciseTotal
      ? Math.round(reading * 0.6 + practicePercent * 0.4)
      : Math.round(reading);
    return {
      reading,
      practice,
      exerciseTotal,
      vocab,
      vocabTotal,
      overall: Math.min(100, Math.max(0, overall)),
      lastStudiedAt: record.lastStudiedAt || "",
    };
  }

  window.studyStorageKey = function studyStorageKey(article) {
    const identity = String(article.article_uid || article.id || "article");
    return `periodical_study_v2_${identity.replace(/[^a-zA-Z0-9]+/g, "_").slice(0, 80)}`;
  }

  window.legacyStudyStorageKey = function legacyStudyStorageKey(article) {
    const title = String(article.title_en || article.title || "article");
    return `periodical_study_v2_${title.replace(/[^a-zA-Z0-9]+/g, "_").slice(0, 56)}`;
  }

  window.renderProgressViews = debounce(() => {
    renderLibrary();
    renderRecent();
  }, 180);

  window.updateArticleProgress = function updateArticleProgress(articleId, patch, { touch = false } = {}) {
    const existing = state.progress[articleId] || {};
    const changedAt = new Date().toISOString();
    let changed = false;
    const next = { ...existing };
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === undefined) continue;
      const numeric = ["reading", "practice", "vocab"].includes(key);
      if ((numeric && Number(existing[key] || 0) !== Number(value)) || (!numeric && existing[key] !== value)) {
        next[key] = value;
        changed = true;
      }
    }
    if (touch || !next.lastStudiedAt) {
      next.lastStudiedAt = changedAt;
      const today = learningLocalDate(next.lastStudiedAt);
      next.activityDates = Array.from(new Set([...(Array.isArray(next.activityDates) ? next.activityDates : []), today])).slice(-180);
      changed = true;
    }
    if (!changed) return;
    next.updatedAt = changedAt;
    state.progress[articleId] = next;
    persistProgress();
    queueArticleProgress(articleId);
    renderProgressViews();
  }

  window.markArticleStudied = function markArticleStudied(articleId) {
    updateArticleProgress(articleId, { lastStudiedAt: new Date().toISOString() }, { touch: true });
  }

  window.recordPracticeAttempt = function recordPracticeAttempt(articleId, exerciseId, exerciseType, correct, prompt = "") {
    if (!articleId || !exerciseId) return;
    const existing = state.progress[articleId] || {};
    const attempts = Array.isArray(existing.practiceAttempts) ? [...existing.practiceAttempts] : [];
    const previous = attempts.findLast?.((item) => item.id === exerciseId);
    if (previous && previous.correct === correct) return;
    const wrongIds = new Set(Array.isArray(existing.wrongExerciseIds) ? existing.wrongExerciseIds : []);
    if (correct) wrongIds.delete(exerciseId);
    else wrongIds.add(exerciseId);
    const occurredAt = new Date().toISOString();
    attempts.push({
      id: exerciseId,
      type: exerciseType || "unknown",
      correct: Boolean(correct),
      prompt: String(prompt || "").slice(0, 500),
      at: occurredAt,
    });
    state.progress[articleId] = {
      ...existing,
      wrongExerciseIds: Array.from(wrongIds).slice(-100),
      practiceAttempts: attempts.slice(-300),
      lastStudiedAt: occurredAt,
      updatedAt: occurredAt,
      activityDates: Array.from(
        new Set([...(Array.isArray(existing.activityDates) ? existing.activityDates : []), learningLocalDate(occurredAt)])
      ).slice(-180),
    };
    persistProgress();
    queueAttemptOperation({
      article_uid: articleId,
      exercise_id: exerciseId,
      exercise_type: exerciseType || "unknown",
      correct: Boolean(correct),
      prompt: String(prompt || "").slice(0, 500),
      occurred_at: occurredAt,
      timezone: learningTimezone(),
      source: "workbench",
    });
    renderProgressViews();
  }

  window.renderDataSafety = function renderDataSafety() {
    const safety = state.dataSafety;
    const health = safety.health || {};
    const latest = health.latest_snapshot || null;
    const readOnly = Array.isArray(health.read_only_files) ? health.read_only_files.length : 0;
    const corrupt = Array.isArray(health.corrupt_copies) ? health.corrupt_copies.length : 0;
    const invalid = Array.isArray(health.invalid_json) ? health.invalid_json.length : 0;
    const statusText = safety.loading ? "正在检查…" : health.ok ? "数据正常" : "需要处理";
    $("#dataHealthSummary").textContent = safety.error
      ? safety.error
      : health.ok
        ? "状态文件与 SQLite 校验通过，备份链路可用。"
        : "发现需要处理的数据，请先恢复或保留损坏副本，再继续写入。";
    const cards = [
      ["总体状态", statusText, !health.ok && !safety.loading],
      ["只读保护", `${formatNumber(readOnly)} 个文件`, readOnly > 0],
      ["损坏副本", `${formatNumber(corrupt + invalid)} 个`, corrupt + invalid > 0],
      ["最近快照", latest ? formatDate(latest.created_at) : "尚未创建", !latest],
    ];
    $("#dataHealthGrid").innerHTML = cards
      .map(
        ([label, value, warning]) => `
          <div class="data-health-card ${warning ? "warning" : ""}">
            <span>${escapeHTML(label)}</span>
            <strong>${escapeHTML(value)}</strong>
          </div>`
      )
      .join("");

    const rows = [
      ["孤立引用", "orphan_references", (item) => item.message || item.reference],
      ["重复文章", "duplicate_articles", (item) => item.title || item.article_uid],
      ["缺失词汇上下文", "missing_vocabulary_contexts", (item) => item.term || item.message],
      ["旧 schema", "schema_migrations", (item) => item.id || item.summary],
    ];
    $("#dataDiagnosticsList").innerHTML = rows
      .map(([label, key, labelFor]) => {
        const items = Array.isArray(health[key]) ? health[key] : [];
        return `
          <div class="data-diagnostics-item ${items.length ? "warning" : ""}">
            <span>${escapeHTML(label)}</span>
            <strong>${formatNumber(items.length)}</strong>
            <small>${items.slice(0, 3).map((item) => escapeHTML(labelFor(item) || "")).join(" · ") || "未发现问题"}</small>
          </div>`;
      })
      .join("");
    const migrations = Array.isArray(health.schema_migrations) ? health.schema_migrations : [];
    const pending = migrations.filter((row) => row.status === "ready");
    $("#dataMigrationSummary").textContent = pending.length
      ? `发现 ${pending.length} 个可应用的 schema 升级，迁移前会自动备份。`
      : "数据目录已是当前 schema，无需迁移。";
    const migrationButton = $("#previewDataMigration");
    if (migrationButton) {
      const checking = safety.loading || !safety.health;
      migrationButton.disabled = checking || pending.length === 0;
      migrationButton.textContent = checking
        ? "正在检查…"
        : pending.length
          ? "预览迁移"
          : "已是最新";
    }

    const snapshots = Array.isArray(safety.snapshots) ? safety.snapshots : [];
    const policy = safety.policy || {};
    const policyText = $("#dataSnapshotPolicyText");
    if (policyText) {
      policyText.textContent =
        (policy.description ||
          "每日快照与总量会按保留策略自动清理。") +
        "恢复前会先创建“恢复前”快照。";
    }
    $("#dataSnapshotList").innerHTML = snapshots.length
      ? snapshots
          .slice(0, 20)
          .map(
            (snapshot) => `
              <div class="data-safety-row">
                <span class="data-safety-row-copy">
                  <strong>${escapeHTML(snapshot.label || "manual")} · ${escapeHTML(formatDate(snapshot.created_at))}</strong>
                  <small>${formatNumber(snapshot.file_count)} 个文件 · ${formatBytes(snapshot.total_bytes)} · ${escapeHTML(snapshot.id)}</small>
                </span>
                <span class="data-safety-actions">
                  <button class="secondary-button" type="button"
                          data-restore-snapshot="${escapeHTML(snapshot.id)}">恢复预览</button>
                  <button class="danger-button" type="button"
                          data-delete-snapshot="${escapeHTML(snapshot.id)}">删除</button>
                </span>
              </div>`
          )
          .join("")
      : '<div class="data-safety-empty">还没有状态快照。点击“立即备份”创建第一份。</div>';

    const trash = Array.isArray(safety.trash) ? safety.trash : [];
    $("#trashSummary").textContent = trash.length
      ? `${trash.length} 个文件，共 ${formatBytes(trash.reduce((sum, item) => sum + (Number(item.size) || 0), 0))}`
      : "回收区为空。";
    $("#trashList").innerHTML = trash.length
      ? trash
          .map(
            (item) => `
              <div class="data-safety-row">
                <span class="data-safety-row-copy">
                  <strong>${escapeHTML(item.title || item.file_name)}</strong>
                  <small>${escapeHTML(formatDate(item.deleted_at))} · ${escapeHTML(item.source || "未注明来源")} · ${formatBytes(item.size)}</small>
                  <small>${escapeHTML(item.original_path || item.trash_path)}</small>
                </span>
                <span class="data-safety-actions">
                  <button class="secondary-button" type="button"
                          data-restore-trash="${escapeHTML(item.trash_id)}">恢复</button>
                  <button class="danger-button" type="button"
                          data-delete-trash="${escapeHTML(item.trash_id)}">永久删除</button>
                </span>
              </div>`
          )
          .join("")
      : '<div class="data-safety-empty">没有待恢复或待清理的文章。</div>';
  }

  window.loadDataSafety = async function loadDataSafety() {
    if (state.dataSafety.loading) return;
    state.dataSafety.loading = true;
    state.dataSafety.error = "";
    renderDataSafety();
    const results = await Promise.allSettled([
      requestJSON("/api/health/data"),
      requestJSON("/api/data/snapshots?limit=50"),
      requestJSON("/api/trash"),
    ]);
    if (results[0].status === "fulfilled") {
      state.dataSafety.health = results[0].value || {};
    }
    if (results[1].status === "fulfilled") {
      state.dataSafety.snapshots = Array.isArray(results[1].value?.snapshots)
        ? results[1].value.snapshots
        : [];
      state.dataSafety.policy = results[1].value?.policy || {};
    }
    if (results[2].status === "fulfilled") {
      state.dataSafety.trash = Array.isArray(results[2].value?.items)
        ? results[2].value.items
        : [];
    }
    state.dataSafety.error = results
      .filter((result) => result.status === "rejected")
      .map((result) => result.reason?.message || "读取失败")
      .join("；");
    state.dataSafety.loading = false;
    renderDataSafety();
  }

  window.openDataSafety = function openDataSafety() {
    window.closeRestorePreview?.();
    openDialog($("#dataSafetyDialog"));
    void loadDataSafety();
  }

  window.previewDataMigration = async function previewDataMigration() {
    const pending = (
      Array.isArray(state.dataSafety.health?.schema_migrations)
        ? state.dataSafety.health.schema_migrations
        : []
    ).filter((row) => row.status === "ready");
    if (!pending.length) {
      showToast(
        "无需迁移",
        "当前数据目录已经是最高 schema 版本。",
        "success",
        2600
      );
      return;
    }
    try {
      const preview = await requestJSON("/api/data/migrations/preview", {
        method: "POST",
        body: JSON.stringify({ target_schema: 2 }),
      });
      const migration = preview.migration || {};
      const changes = (migration.changes || [])
        .map((change) => change.detail || change.path)
        .join("；");
      if (!window.confirm(`迁移预览：从 schema ${migration.from_schema} 到 ${migration.to_schema}。\n\n${changes}\n\n迁移前会自动创建快照。确认应用？`)) return;
      const applied = await requestJSON("/api/data/migrations/apply", {
        method: "POST",
        body: JSON.stringify({
          token: preview.token,
          target_schema: migration.to_schema,
        }),
      });
      showToast(
        "数据迁移完成",
        `已升级到 schema ${applied.schema}；迁移前快照 ${applied.pre_migration_snapshot}。`,
        "success"
      );
      await loadDataSafety();
    } catch (error) {
      showToast("数据迁移失败", error.message, "error");
    }
  }

  window.createDataSnapshot = async function createDataSnapshot() {
    const button = $("#createDataSnapshot");
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "正在备份…";
    try {
      const payload = await requestJSON("/api/data/snapshot", {
        method: "POST",
        body: JSON.stringify({ label: "manual", include_articles: true }),
      });
      showToast(
        "数据快照已创建",
        `${formatNumber(payload.snapshot?.file_count)} 个文件，${formatBytes(payload.snapshot?.total_bytes)}。`,
        "success"
      );
      await loadDataSafety();
    } catch (error) {
      showToast("创建快照失败", error.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "立即备份";
    }
  }

  const RESTORE_ACTION_LABELS = {
    add: "新增",
    overwrite: "覆盖",
    skip: "相同跳过",
    missing_source: "源文件缺失",
  };

  function renderRestorePreview() {
    const safety = state.dataSafety;
    const section = $("#restorePreviewSection");
    if (!section) return;
    const preview = safety.restorePreview;
    const visible = safety.restoreLoading || Boolean(preview);
    section.hidden = !visible;
    if (!visible) return;
    const loading = $("#restorePreviewLoading");
    loading.hidden = !safety.restoreLoading;
    const snapshot = preview?.snapshot || {};
    $("#restorePreviewSummary").textContent = safety.restoreLoading
      ? "正在读取快照清单并比对当前文件…"
      : safety.restoreError
        ? safety.restoreError
        : `快照 ${snapshot.label || snapshot.id || ""} · ${formatDate(snapshot.created_at)} · 共 ${formatNumber(snapshot.file_count || 0)} 个文件`;
    const counts = preview?.counts || {};
    $("#restorePreviewStats").innerHTML = [
      ["新增", counts.add || 0, "add"],
      ["覆盖", counts.overwrite || 0, "overwrite"],
      ["相同跳过", counts.skip || 0, "skip"],
      ["源缺失", counts.missing_source || 0, "missing"],
    ]
      .map(
        ([label, value, action]) => `
          <div class="restore-preview-stat">
            <span>${escapeHTML(label)}</span>
            <strong class="restore-action-${action}">${formatNumber(value)}</strong>
          </div>`
      )
      .join("");
    const changes = Array.isArray(preview?.changes) ? preview.changes : [];
    const list = $("#restorePreviewList");
    list.innerHTML = changes.length
      ? changes
          .map((change) => {
            const action = String(change.action || "skip");
            const badgeClass =
              action === "add"
                ? "is-add"
                : action === "overwrite"
                  ? "is-overwrite"
                  : action === "missing_source"
                    ? "is-missing"
                    : "";
            return `
              <div class="restore-preview-row">
                <span class="restore-action-badge ${badgeClass}">${escapeHTML(RESTORE_ACTION_LABELS[action] || action)}</span>
                <code>${escapeHTML(change.path || "")}</code>
              </div>`;
          })
          .join("")
      : '<div class="restore-preview-empty">这份快照没有文件变更，或预览仍在加载。</div>';
    const confirm = $("#confirmRestorePreview");
    confirm.disabled = safety.restoreLoading || safety.restoreBusy || !preview;
    confirm.textContent = safety.restoreBusy ? "正在恢复…" : "确认恢复";
  }

  window.closeRestorePreview = function closeRestorePreview() {
    const safety = state.dataSafety;
    safety.restorePreview = null;
    safety.restoreLoading = false;
    safety.restoreBusy = false;
    safety.restoreError = "";
    renderRestorePreview();
  }

  window.restoreDataSnapshot = async function restoreDataSnapshot(snapshotId) {
    if (!snapshotId) return;
    const safety = state.dataSafety;
    safety.restorePreview = null;
    safety.restoreLoading = true;
    safety.restoreBusy = false;
    safety.restoreError = "";
    renderRestorePreview();
    $("#restorePreviewSection")?.scrollIntoView({
      block: "start",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? "auto"
        : "smooth",
    });
    try {
      const preview = await requestJSON("/api/data/restore/preview", {
        method: "POST",
        body: JSON.stringify({ snapshot_id: snapshotId }),
      });
      safety.restorePreview = {
        ...preview,
        snapshot: preview.snapshot || { id: snapshotId },
      };
    } catch (error) {
      safety.restoreError = `恢复预览失败：${error.message}`;
      safety.restorePreview = null;
    } finally {
      safety.restoreLoading = false;
      renderRestorePreview();
    }
  }

  window.confirmRestorePreview = async function confirmRestorePreview() {
    const safety = state.dataSafety;
    const preview = safety.restorePreview;
    if (!preview || safety.restoreBusy) return;
    safety.restoreBusy = true;
    renderRestorePreview();
    try {
      const restored = await requestJSON("/api/data/restore", {
        method: "POST",
        body: JSON.stringify({
          snapshot_id: preview.snapshot.id,
          token: preview.token,
          confirmation: "RESTORE",
        }),
      });
      showToast(
        "数据已恢复",
        `${formatNumber(restored.restored)} 个文件已恢复；恢复前快照：${restored.pre_restore_snapshot}。`,
        "success",
        6500
      );
      window.closeRestorePreview();
      await loadArticles();
      await refreshLearningState({ quiet: true });
      await loadDataSafety();
    } catch (error) {
      safety.restoreBusy = false;
      safety.restoreError = `恢复失败：${error.message}`;
      renderRestorePreview();
      showToast("恢复数据失败", error.message, "error");
    }
  }

  function dataDeletePreviewRow(label, value) {
    return `<dt>${escapeHTML(label)}</dt><dd>${escapeHTML(value)}</dd>`;
  }

  window.deleteDataSnapshot = function deleteDataSnapshot(snapshotId) {
    if (!snapshotId) return;
    const snapshot = (state.dataSafety.snapshots || []).find(
      (item) => item.id === snapshotId
    );
    if (!snapshot) return;
    state.dataSafety.deletePreview = { type: "snapshot", id: snapshotId };
    $("#dataDeletePreviewTitle").textContent = "删除这份状态快照？";
    $("#dataDeletePreviewMessage").textContent =
      "删除后无法再从这份快照恢复。文章与当前学习数据不会受到影响。";
    const filePaths = Array.isArray(snapshot.files)
      ? snapshot.files
          .slice(0, 8)
          .map((file) => file.path)
          .filter(Boolean)
      : [];
    const details = [
      dataDeletePreviewRow("快照 ID", snapshot.id),
      dataDeletePreviewRow("标签", snapshot.label || "manual"),
      dataDeletePreviewRow("创建时间", snapshot.created_at || ""),
      dataDeletePreviewRow("包含文件", `${formatNumber(snapshot.file_count || 0)} 个`),
      dataDeletePreviewRow("占用空间", formatBytes(snapshot.total_bytes || 0)),
    ];
    if (filePaths.length) {
      details.push(
        dataDeletePreviewRow(
          "将删除",
          `${filePaths.join(" · ")}${snapshot.files.length > filePaths.length ? ` 等 ${snapshot.files.length} 个文件` : ""}`
        )
      );
    }
    $("#dataDeletePreviewDetails").innerHTML = details.join("");
    openDialog($("#dataDeletePreviewDialog"));
  }

  window.confirmDataDeletePreview = async function confirmDataDeletePreview() {
    const preview = state.dataSafety.deletePreview;
    if (!preview) return;
    const button = $("#confirmDataDeletePreview");
    button.disabled = true;
    try {
      if (preview.type === "snapshot") {
        const result = await requestJSON(
          `/api/data/snapshots/${encodeURIComponent(preview.id)}/delete`,
          {
            method: "POST",
            body: JSON.stringify({ confirmation: "DELETE" }),
          }
        );
        showToast(
          "状态快照已删除",
          `释放 ${formatBytes(result.receipt?.total_bytes)}；剩余 ${formatNumber(result.remaining)} 份。`,
          "success"
        );
      } else {
        const result = await requestJSON(
          `/api/trash/${encodeURIComponent(preview.id)}/delete`,
          {
            method: "POST",
            body: JSON.stringify({ confirmation: "DELETE" }),
          }
        );
        showToast(
          "文件已永久删除",
          `删除凭据：${result.receipt?.sha256?.slice(0, 16) || "已记录"}`,
          "success"
        );
      }
      closeDialog($("#dataDeletePreviewDialog"));
      state.dataSafety.deletePreview = null;
      await loadDataSafety();
    } catch (error) {
      showToast("删除失败", error.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  window.restoreTrashItem = async function restoreTrashItem(trashId) {
    if (!trashId) return;
    try {
      const result = await requestJSON(
        `/api/trash/${encodeURIComponent(trashId)}/restore`,
        { method: "POST", body: "{}" }
      );
      showToast(
        "文章已恢复",
        result.article?.relative_path || result.to || "已恢复到文章库",
        "success"
      );
      await loadArticles();
      await loadDataSafety();
    } catch (error) {
      showToast("恢复文章失败", error.message, "error");
    }
  }

  window.permanentlyDeleteTrashItem = function permanentlyDeleteTrashItem(trashId) {
    if (!trashId) return;
    const item = (state.dataSafety.trash || []).find(
      (row) => row.trash_id === trashId
    );
    if (!item) return;
    state.dataSafety.deletePreview = { type: "trash", id: trashId };
    $("#dataDeletePreviewTitle").textContent = "永久删除这个文件？";
    $("#dataDeletePreviewMessage").textContent =
      "文件将从回收区永久移除，只保留哈希删除凭据，无法再从磁盘恢复。";
    $("#dataDeletePreviewDetails").innerHTML = [
      dataDeletePreviewRow("文件", item.title || item.file_name || trashId),
      dataDeletePreviewRow("来源", item.source || "未注明"),
      dataDeletePreviewRow("删除时间", item.deleted_at || ""),
      dataDeletePreviewRow("文件大小", formatBytes(item.size || 0)),
      dataDeletePreviewRow("原路径", item.original_path || item.trash_path || ""),
    ].join("");
    openDialog($("#dataDeletePreviewDialog"));
  }
