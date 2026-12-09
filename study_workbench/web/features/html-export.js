/** Standalone HTML export with dictionary mode selection and progress stages. */
  function htmlExportPanel() {
    return state.htmlExport;
  }

  function htmlExportArticle() {
    return state.activeArticle;
  }

  function htmlExportMode() {
    const checked = $('input[name="htmlExportMode"]:checked');
    return checked?.value || "none";
  }

  function htmlExportStatus(message, { stage = "" } = {}) {
    const box = $("#htmlExportStage");
    if (!box) return;
    box.textContent = String(message || "");
    box.dataset.stage = stage;
  }

  function htmlExportError(message) {
    const box = $("#htmlExportError");
    if (!box) return;
    box.textContent = String(message || "");
    box.hidden = !message;
  }

  function renderHtmlExportOptions() {
    const panel = htmlExportPanel();
    const options = panel.options;
    if (!options) return;
    const byMode = Object.fromEntries(
      (options.options || []).map((row) => [row.dictionary_mode, row])
    );
    const size = (mode) => {
      const row = byMode[mode];
      return row ? `${formatBytes(row.estimated_size_bytes)}` : "不可用";
    };
    $("#htmlExportSizeNone").textContent = `约 ${size("none")}`;
    $("#htmlExportSizeBuiltin").textContent = `约 ${size("builtin")}`;
    $("#htmlExportCustomStatus").textContent = panel.customId
      ? `已选择词典，索引已就绪`
      : "尚未选择";
    $("#htmlExportFilename").value = options.filename || "";
    $("#htmlExportArticleLabel").textContent = articleTitle(htmlExportArticle());
    const customControls = $("#exportCustomControls");
    if (customControls) customControls.hidden = htmlExportMode() !== "custom";
  }

  window.openHtmlExportDialog = async function openHtmlExportDialog() {
    const article = htmlExportArticle();
    if (!article) return;
    const panel = htmlExportPanel();
    panel.articleUid = String(article.article_uid || article.id || "");
    htmlExportError("");
    htmlExportStatus("正在读取导出选项…", { stage: "load" });
    openDialog($("#htmlExportDialog"));
    try {
      const payload = await requestJSON(
        `/api/export/html/options?article_uid=${encodeURIComponent(panel.articleUid)}`
      );
      panel.options = payload;
      panel.dictionaries = Array.isArray(payload.custom) ? payload.custom : [];
      panel.customId = "";
      renderHtmlExportOptions();
      htmlExportStatus("");
    } catch (error) {
      htmlExportError(error.message);
      htmlExportStatus("");
    }
  }

  window.chooseHtmlDictionary = async function chooseHtmlDictionary() {
    htmlExportError("");
    htmlExportStatus("正在打开词典选择器…", { stage: "choose" });
    try {
      const selected = await requestJSON("/api/dictionaries/select", {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (selected.canceled) {
        htmlExportStatus("");
        return;
      }
      $("#htmlExportCustomPath").value = selected.path || "";
      htmlExportStatus(`已选择：${selected.path}`, { stage: "chosen" });
    } catch (error) {
      htmlExportError(error.message);
      htmlExportStatus("");
    }
  }

  window.prepareHtmlDictionary = async function prepareHtmlDictionary() {
    const path = $("#htmlExportCustomPath").value.trim();
    if (!path) {
      htmlExportError("先选择词典文件。");
      return;
    }
    const panel = htmlExportPanel();
    panel.preparing = true;
    htmlExportError("");
    htmlExportStatus("正在准备词典（首次会建立浏览器索引）…", { stage: "prepare" });
    try {
      const registered = await requestJSON("/api/dictionaries/register", {
        method: "POST",
        body: JSON.stringify({
          display_name: "我的自定义词典",
          source_path: path,
          format: path.split(".").pop() === "gz" ? "browser-index" : "",
        }),
      });
      const prepared = await requestJSON(
        `/api/dictionaries/${encodeURIComponent(registered.dictionary.id)}/prepare`,
        { method: "POST", body: JSON.stringify({}) }
      );
      panel.customId = prepared.dictionary.id;
      panel.dictionaries = panel.dictionaries.map((row) =>
        row.id === prepared.dictionary.id ? prepared.dictionary : row
      );
      htmlExportStatus(
        `词典已就绪：${formatNumber(prepared.dictionary.entry_count)} 词条，${formatBytes(prepared.dictionary.browser_index_size)}。`,
        { stage: "ready" }
      );
      renderHtmlExportOptions();
    } catch (error) {
      htmlExportError(error.message);
      htmlExportStatus("");
    } finally {
      panel.preparing = false;
    }
  }

  window.generateHtmlExport = async function generateHtmlExport() {
    const panel = htmlExportPanel();
    if (panel.busy) return;
    const article = htmlExportArticle();
    if (!article) return;
    const mode = htmlExportMode();
    if (mode === "custom" && !panel.customId) {
      htmlExportError("先登记并准备自定义词典。");
      return;
    }
    panel.busy = true;
    $("#generateHtmlExport").disabled = true;
    htmlExportError("");
    try {
      const stageMessages = [
        ["render", "渲染 HTML"],
        ["load-dict", "加载词典"],
        ["prepare", "准备下载"],
      ];
      let stageIndex = 0;
      const stageTimer = window.setInterval(() => {
        if (stageIndex >= stageMessages.length) return;
        htmlExportStatus(stageMessages[stageIndex][1], { stage: stageMessages[stageIndex][0] });
        stageIndex += 1;
      }, 120);
      const response = await fetch("/api/export/html", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-Workbench-Client": "periodical-workbench-web",
        },
        body: JSON.stringify({
          article_uid: panel.articleUid,
          dictionary_mode: mode,
          dictionary_id: mode === "custom" ? panel.customId : undefined,
          allow_online_fallback: $("#htmlExportOnlineFallback").checked,
          filename_hint: $("#htmlExportFilename").value.trim(),
        }),
      });
      window.clearInterval(stageTimer);
      if (!response.ok) {
        let message = `导出失败（HTTP ${response.status}）。`;
        try {
          const payload = await response.json();
          message = payload?.error || message;
        } catch (_) {}
        throw new Error(message);
      }
      const payload = await response.json();
      const taskId = payload?.task?.task_id;
      if (!taskId) throw new Error("服务没有返回导出任务。");
      const filename = payload.task.filename || "study.html";
      htmlExportStatus(
        `正在下载 ${filename}（${formatBytes(payload.task.size_bytes || 0)}）…`,
        { stage: "done" }
      );
      showToast("HTML 已导出", filename, "success", 5000);
      window.setTimeout(() => {
        window.location.href = `/api/export/html/tasks/${encodeURIComponent(taskId)}/download`;
      }, 120);
    } catch (error) {
      htmlExportError(error.message);
      htmlExportStatus("");
    } finally {
      panel.busy = false;
      $("#generateHtmlExport").disabled = false;
    }
  }

  $$('input[name="htmlExportMode"]').forEach((input) => {
    input.addEventListener("change", () => {
      const customControls = $("#exportCustomControls");
      if (customControls) customControls.hidden = input.value !== "custom";
      htmlExportError("");
    });
  });
  $("#openHtmlExport")?.addEventListener("click", () => void openHtmlExportDialog());
  $("#chooseHtmlDictionary")?.addEventListener("click", () => void chooseHtmlDictionary());
  $("#prepareHtmlDictionary")?.addEventListener("click", () => void prepareHtmlDictionary());
  $("#generateHtmlExport")?.addEventListener("click", () => void generateHtmlExport());
