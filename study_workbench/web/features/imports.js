/** URL, EPUB, and RSS source-import preview before any batch submission. */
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

  window.openSourceImportDialog = function openSourceImportDialog() {
    const stateRow = sourceImportState();
    stateRow.preview = null;
    sourceImportError("");
    $("#sourceImportPreview").innerHTML = "";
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
        const result = await requestJSON("/api/import/epub/preview", {
          method: "POST",
          body: JSON.stringify({
            filename: path.split("/").pop() || "book.epub",
            source_path: path,
            selection: $("#sourceImportWholeBook").checked ? "all" : "single",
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
        exerciseCount: Number($("#batchExerciseCount")?.value || 14),
        analysisDepth: $("#batchAnalysisDepth")?.value || "standard",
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

  $("#openSourceImport")?.addEventListener("click", openSourceImportDialog);
  $$("[data-import-kind]").forEach((button) => {
    button.addEventListener("click", () => {
      sourceImportState().kind = button.dataset.importKind;
      sourceImportState().preview = null;
      sourceImportError("");
      $("#sourceImportPreview").innerHTML = "";
      renderSourceImportKind();
    });
  });
  $("#previewSourceImport")?.addEventListener("click", () => void previewSourceImport());
  $("#confirmSourceImport")?.addEventListener("click", () => void confirmSourceImport());
  $("#chooseEpubFile")?.addEventListener("click", () => void chooseEpubFile());
