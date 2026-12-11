/** URL, EPUB, and RSS source-import preview before any batch submission. */
  function importStatusLabel(status, { batch = false } = {}) {
    if (batch && typeof window.batchStatusLabel === "function") {
      return window.batchStatusLabel(status);
    }
    if (typeof window.jobStatusLabel === "function") {
      return window.jobStatusLabel({ status });
    }
    return String(status || "等待处理");
  }

  window.renderImportManager = function renderImportManager() {
    const list = $("#importRecentList");
    if (!list) return;
    const batches = (state.batches || []).map((batch) => ({
      id: batch.id,
      kind: "批次",
      batch: true,
      title: `${formatNumber(batch.children?.length || batch.summary?.total || 0)} 篇文章队列`,
      status: batch.status,
      createdAt: batch.created_at || "",
      articleId: "",
    }));
    const jobs = (state.jobs || [])
      .filter((job) => !job.batch_id)
      .map((job) => ({
        id: job.id,
        kind: "单篇解析",
        batch: false,
        title: job.article?.title || job.title_hint || "未命名精读任务",
        status: job.status,
        createdAt: job.created_at || job.updated_at || "",
        articleId: job.article?.id || job.article_id || "",
      }));
    const recent = [...batches, ...jobs]
      .sort((left, right) => String(right.createdAt).localeCompare(String(left.createdAt)))
      .slice(0, 6);
    const activeStatuses = new Set(["queued", "running", "saving", "needs_review"]);
    const completedStatuses = new Set(["completed", "partial"]);
    $("#importDraftCount").textContent = formatNumber(state.batchArticles.length || 0);
    $("#importRunningCount").textContent = formatNumber(
      (state.jobs || []).filter((job) => activeStatuses.has(job.status)).length
    );
    $("#importCompletedCount").textContent = formatNumber(
      (state.jobs || []).filter((job) => completedStatuses.has(job.status)).length
    );
    const activeCount = (state.jobs || []).filter(
      (job) => activeStatuses.has(job.status)
    ).length;
    $("#importActiveCount").textContent = formatNumber(activeCount);
    if (!recent.length && !state.batchArticles.length) {
      list.innerHTML = `
        <div class="import-empty">
          <strong>还没有导入记录</strong>
          <p>选择上方任一方式，预览或草稿会先留在这里，确认后才开始计费。</p>
        </div>`;
      return;
    }
    list.innerHTML = `
      ${state.batchArticles.length ? `
        <article class="import-recent-row is-draft">
          <span class="import-status-dot" aria-hidden="true"></span>
          <span class="import-recent-copy">
            <strong>${formatNumber(state.batchArticles.length)} 篇待提交草稿</strong>
            <small>批次 · 尚未开始解析或计费</small>
          </span>
          <span class="import-status-badge">草稿</span>
          <button class="subtle-button" type="button" data-import-open-batch>继续管理</button>
        </article>` : ""}
      ${recent
        .map(
          (item) => `
            <article class="import-recent-row">
              <span class="import-status-dot ${escapeHTML(item.status || "")}" aria-hidden="true"></span>
              <span class="import-recent-copy">
                <strong>${escapeHTML(item.title)}</strong>
                <small>${escapeHTML(item.kind)} · ${escapeHTML(formatDate(item.createdAt))}</small>
              </span>
              <span class="import-status-badge ${escapeHTML(item.status || "")}">${escapeHTML(importStatusLabel(item.status, { batch: item.batch }))}</span>
              <span class="import-recent-actions">
                ${item.articleId ? `<button class="subtle-button" type="button" data-import-open-article="${escapeHTML(item.articleId)}">打开精读</button>` : ""}
                <button class="subtle-button" type="button" data-import-open-jobs>查看队列</button>
              </span>
            </article>`
        )
        .join("")}`;
  };

  window.showImportManager = function showImportManager({ updateHistory = true } = {}) {
    setImmersiveMode(false);
    state.view = "imports";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("importsView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "导入管理";
    document.title = "导入管理 · Margin";
    if (updateHistory && window.location.hash !== "#/imports") {
      history.pushState({}, "", "#/imports");
    }
    closeMobileSidebar();
    renderImportManager();
  };

  function sourceImportState() {
    return state.sourceImport;
  }

  function sourceImportKind() {
    return sourceImportState().kind;
  }

  function sourceImportError(message) {
    const box = $("#sourceImportError");
    if (!box) return;
    box.textContent = String(message || "");
    box.hidden = !message;
  }

  function epubSelection() {
    const checked = document.querySelector('input[name="epubSelection"]:checked');
    if (checked?.value === "merged") return "merged";
    if (checked?.value === "single") return "single";
    return "all";
  }

  function updateEpubSelectionUI() {
    const selection = epubSelection();
    state.sourceImport.selection = selection;
    const hint = $("#epubMergedHint");
    if (hint) hint.hidden = selection !== "merged";
  }

  window.openSourceImportDialog = function openSourceImportDialog() {
    const stateRow = sourceImportState();
    stateRow.preview = null;
    sourceImportError("");
    $("#sourceImportPreview").innerHTML = "";
    updateEpubSelectionUI();
    openDialog($("#sourceImportDialog"));
    renderSourceImportKind();
  }

  window.renderSourceImportKind = function renderSourceImportKind() {
    const kind = sourceImportKind();
    for (const button of $$("[data-import-kind]")) {
      const active = button.dataset.importKind === kind;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    }
    for (const panel of $$("[data-import-panel]")) {
      panel.hidden = panel.dataset.importPanel !== kind;
    }
  }

  window.previewSourceImport = async function previewSourceImport() {
    const kind = sourceImportKind();
    const stateRow = sourceImportState();
    sourceImportError("");
    $("#sourceImportPreview").innerHTML = '<p class="jobs-empty">正在读取来源…</p>';
    try {
      let payload;
      if (kind === "url") {
        const url = $("#sourceImportUrl").value.trim();
        if (!url) throw new Error("先填写文章链接。");
        const result = await requestJSON("/api/import/url", {
          method: "POST",
          body: JSON.stringify({ url }),
        });
        payload = { preview: result.preview };
      } else if (kind === "epub") {
        const path = $("#sourceImportEpubPath").value.trim();
        if (!path) throw new Error("先选择 EPUB 文件。");
        updateEpubSelectionUI();
        const result = await requestJSON("/api/import/epub/preview", {
          method: "POST",
          body: JSON.stringify({
            filename: path.split("/").pop() || "book.epub",
            source_path: path,
            selection: epubSelection(),
          }),
        });
        payload = { preview: result.preview };
      } else {
        const url = $("#sourceImportRssUrl").value.trim();
        if (!url) throw new Error("先填写 RSS 地址。");
        const result = await requestJSON("/api/import/rss", {
          method: "POST",
          body: JSON.stringify({ url }),
        });
        payload = { import: result.import, preview: result.import?.preview };
      }
      stateRow.preview = payload.preview || null;
      renderSourceImportPreview(payload.preview || null);
    } catch (error) {
      sourceImportError(error.message);
      $("#sourceImportPreview").innerHTML = "";
    }
  }

  window.renderSourceImportPreview = function renderSourceImportPreview(preview) {
    const box = $("#sourceImportPreview");
    if (!box) return;
    const articles = Array.isArray(preview?.articles) ? preview.articles : [];
    let html = "";
    if (articles.length) {
      html = `
        <div class="source-preview-summary">
          <span>${formatNumber(articles.length)} 篇</span>
          <span>重复 ${formatNumber(preview.duplicate_count || 0)} 篇</span>
          <span>预计费用 ${Number(preview.estimated_model_cost || 0).toFixed(6)}</span>
        </div>
        ${articles.slice(0, 20).map((row) => `
          <div class="source-preview-row ${row.duplicate ? "duplicate" : ""}">
            <strong>${escapeHTML(row.title || "未命名文章")}</strong>
            <small>${escapeHTML(row.source || "")} · ${formatNumber(row.word_count || 0)} words${row.duplicate ? " · 与现有文章重复" : ""}</small>
          </div>`).join("")}`;
    } else if (preview?.title) {
      html = `
        <div class="source-preview-summary">
          <span>${formatNumber(preview.word_count || 0)} words</span>
          <span>${preview.duplicate ? "与现有文章重复" : "新文章"}</span>
          <span>预计费用 ${Number(preview.estimated_model_cost || 0).toFixed(6)}</span>
        </div>
        <div class="source-preview-row ${preview.duplicate ? "duplicate" : ""}">
          <strong>${escapeHTML(preview.title || "未命名文章")}</strong>
          <small>${escapeHTML(preview.source || "")}</small>
        </div>`;
    }
    box.innerHTML = html;
    $("#confirmSourceImport").disabled = !html;
  }

  window.confirmSourceImport = async function confirmSourceImport() {
    const preview = sourceImportState().preview;
    if (!preview) return;
    const rows = Array.isArray(preview.articles)
      ? preview.articles
      : [{ title: preview.title, source: preview.source, body: preview.body }];
    for (const row of rows) {
      if (row.duplicate) continue;
      state.batchArticles.push({
        id: `source-${Date.now()}-${state.batchArticles.length}`,
        text: row.body || "",
        title: row.title || "导入文章",
        title_hint: row.title || "导入文章",
        source_hint: row.source || "import",
        exerciseLevel: window.readExerciseLevel("batch"),
        analysisDepth: $("#batchAnalysisDepth")?.value || DEFAULT_ANALYSIS_DEPTH,
      });
    }
    renderBatchArticles();
    closeDialog($("#sourceImportDialog"));
    openBatchDialog();
    showToast(
      "已加入批次",
      `${rows.length} 篇预览文章已带入批次；重复文章未加入。`,
      "success"
    );
  }

  window.chooseEpubFile = async function chooseEpubFile() {
    sourceImportError("");
    try {
      const selected = await requestJSON("/api/choose-file", {
        method: "POST",
        body: JSON.stringify({ kinds: ["epub"] }),
      });
      if (selected.canceled) return;
      $("#sourceImportEpubPath").value = selected.path || "";
    } catch (error) {
      sourceImportError(error.message);
    }
  }

  $("#importJsonFromManager")?.addEventListener("click", () => $("#jsonFileInput").click());
  $("#openBatchImportEntry")?.addEventListener("click", () => openBatchDialog());
  $("#openSourceImportEntry")?.addEventListener("click", () => openSourceImportDialog());
  $("#openImportJobs")?.addEventListener("click", () => openJobsDialog());
  $("#refreshImportManager")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await pollJobs({ notify: false });
      renderImportManager();
    } finally {
      button.disabled = false;
    }
  });
  $("#importRecentList")?.addEventListener("click", (event) => {
    const article = event.target.closest("[data-import-open-article]");
    if (article) {
      selectArticle(article.dataset.importOpenArticle);
      return;
    }
    if (event.target.closest("[data-import-open-batch]")) {
      openBatchDialog();
      return;
    }
    if (event.target.closest("[data-import-open-jobs]")) {
      openJobsDialog();
    }
  });
  $$("[data-import-kind]").forEach((button) => {
    button.addEventListener("click", () => {
      sourceImportState().kind = button.dataset.importKind;
      sourceImportState().preview = null;
      sourceImportError("");
      $("#sourceImportPreview").innerHTML = "";
      renderSourceImportKind();
    });
  });
  $$('input[name="epubSelection"]').forEach((input) => {
    input.addEventListener("change", updateEpubSelectionUI);
  });
  $("#previewSourceImport")?.addEventListener("click", () => void previewSourceImport());
  $("#confirmSourceImport")?.addEventListener("click", () => void confirmSourceImport());
  $("#chooseEpubFile")?.addEventListener("click", () => void chooseEpubFile());
