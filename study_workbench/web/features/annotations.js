/** Paragraph annotations, selection drafts, and iframe highlight rendering. */
  const ANNOTATION_COLOR_LABELS = Object.freeze({
    argument: "论点",
    evidence: "证据",
    turn: "转折",
    question: "疑问",
  });
  const ANNOTATION_MIRROR_PREFIX = "periodical_workbench_annotations_v1_";
  const ANNOTATION_OUTBOX_KEY = "periodical_workbench_annotation_outbox_v1";

  function splitAnnotationTags(value) {
    return String(value || "")
      .split(/[,，]/)
      .map((tag) => tag.trim())
      .filter(Boolean);
  }

  function annotationConflict(payload, ignoreId = "") {
    const paragraph = Number(payload.paragraph_index) || 0;
    const kind = payload.text_kind === "cn" ? "cn" : "en";
    const quote = String(payload.quote || "").replace(/\s+/g, " ").trim();
    const start = Math.max(0, Number(payload.start_offset) || 0);
    const end = Math.max(start, Number(payload.end_offset) || start);
    return (
      annotationPanel().items.find((item) => {
        if (
          item.annotation_id === ignoreId ||
          (Number(item.paragraph_index) || 0) !== paragraph ||
          (item.text_kind === "cn" ? "cn" : "en") !== kind
        ) {
          return false;
        }
        const itemStart = Math.max(0, Number(item.start_offset) || 0);
        const itemEnd = Math.max(
          itemStart,
          Number(item.end_offset) || itemStart
        );
        const itemQuote = String(item.quote || "")
          .replace(/\s+/g, " ")
          .trim();
        return (
          Math.max(itemStart, start) < Math.min(itemEnd, end) ||
          Boolean(quote && quote === itemQuote)
        );
      }) || null
    );
  }

  function annotationPanel() {
    return state.annotationPanel;
  }

  function annotationMirrorKey(articleUid = "") {
    const identity = String(articleUid || "").replace(/[^a-zA-Z0-9]+/g, "_");
    return `${ANNOTATION_MIRROR_PREFIX}${identity}`;
  }

  function readAnnotationMirror(articleUid = "") {
    try {
      const raw = localStorage.getItem(annotationMirrorKey(articleUid));
      const parsed = raw ? JSON.parse(raw) : null;
      return Array.isArray(parsed) ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function writeAnnotationMirror(articleUid = "", items = []) {
    try {
      localStorage.setItem(
        annotationMirrorKey(articleUid),
        JSON.stringify(Array.isArray(items) ? items : [])
      );
    } catch (_) {}
  }

  function readAnnotationOutbox() {
    try {
      const raw = localStorage.getItem(ANNOTATION_OUTBOX_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function writeAnnotationOutbox(operations) {
    try {
      localStorage.setItem(ANNOTATION_OUTBOX_KEY, JSON.stringify(operations));
    } catch (_) {}
  }

  function isNetworkFailure(error) {
    return (
      !error ||
      !error.status ||
      error.message === "Failed to fetch" ||
      /network|fetch|connect/i.test(String(error.message || ""))
    );
  }

  async function flushAnnotationOutbox() {
    const operations = readAnnotationOutbox();
    if (!operations.length) return 0;
    const remaining = [];
    for (const operation of operations) {
      try {
        await requestJSON(operation.path, {
          method: operation.method,
          body: operation.body,
        });
      } catch (error) {
        if (isNetworkFailure(error)) remaining.push(operation);
      }
    }
    writeAnnotationOutbox(remaining);
    return operations.length - remaining.length;
  }

  function queueAnnotationOperation(path, method, body) {
    writeAnnotationOutbox([
      ...readAnnotationOutbox(),
      { path, method, body, at: new Date().toISOString() },
    ]);
  }

  function activeAnnotationArticle() {
    return state.activeArticle;
  }

  function annotationArticleUid(article = activeAnnotationArticle()) {
    return String(article?.article_uid || article?.id || "");
  }

  function announceAnnotations(message) {
    const live = $("#annotationLiveStatus");
    if (live) live.textContent = String(message || "");
  }

  window.sendAnnotationsToStudyFrame = function sendAnnotationsToStudyFrame() {
    const panel = annotationPanel();
    const frame = $("#studyFrame");
    if (!frame?.contentWindow || !state.activeArticle) return;
    if (panel.articleId && panel.articleId !== state.activeId) return;
    frame.contentWindow.postMessage(
      {
        type: "periodical-annotations-render",
        annotations: panel.items,
        visible: panel.visible,
      },
      window.location.origin
    );
  }

  function annotationStatusMarkup(annotation) {
    return annotation.anchor_status === "needs_relocation"
      ? '<span class="annotation-status is-stale">待重新定位</span>'
      : annotation.anchor_status === "relocated"
        ? '<span class="annotation-status">已自动重新定位</span>'
        : "";
  }

  function annotationInlineEditorMarkup(annotation) {
    const tags = Array.isArray(annotation.tags) ? annotation.tags.join(", ") : "";
    return `
      <div class="annotation-inline-editor" data-inline-editor="${escapeHTML(annotation.annotation_id)}">
        <label class="field">
          <span>笔记</span>
          <textarea data-inline-annotation-note rows="3">${escapeHTML(annotation.note || "")}</textarea>
        </label>
        <label class="field">
          <span>标签 <small>中英文逗号均可</small></span>
          <input data-inline-annotation-tags type="text" value="${escapeHTML(tags)}">
        </label>
        <div class="annotation-inline-colors" role="radiogroup" aria-label="批注类型">
          ${Object.entries(ANNOTATION_COLOR_LABELS)
            .map(
              ([value, label]) => `
                <label class="annotation-color-choice ${value}">
                  <input type="radio" name="inlineAnnotationColor" value="${value}"
                         ${(annotation.color || "argument") === value ? "checked" : ""}>
                  <span>${label}</span>
                </label>`
            )
            .join("")}
        </div>
        <div class="annotation-inline-actions">
          <button class="secondary-button" type="button"
                  data-inline-annotation-cancel="${escapeHTML(annotation.annotation_id)}">取消</button>
          <button class="primary-button" type="button"
                  data-inline-annotation-save="${escapeHTML(annotation.annotation_id)}">保存修改</button>
        </div>
      </div>`;
  }

  function annotationItemMarkup(annotation) {
    const color = ANNOTATION_COLOR_LABELS[annotation.color] ? annotation.color : "argument";
    const note = String(annotation.note || "").trim();
    const tags = Array.isArray(annotation.tags) ? annotation.tags : [];
    const editing = annotationPanel().editingId === annotation.annotation_id;
    return `
      <article class="annotation-item" data-annotation-id="${escapeHTML(annotation.annotation_id)}"
               tabindex="0" title="点击定位原文">
        <header>
          <span class="annotation-color-label ${color}">${escapeHTML(
            ANNOTATION_COLOR_LABELS[color]
          )}</span>
          ${annotationStatusMarkup(annotation)}
        </header>
        <blockquote title="${escapeHTML(annotation.quote || "")}">${escapeHTML(
          annotation.quote || ""
        )}</blockquote>
        <p class="${note ? "" : "is-empty"}">${escapeHTML(note || "仅高亮，暂无笔记。")}</p>
        ${tags.length
          ? `<div class="annotation-tags">${tags
              .map((tag) => `<span>${escapeHTML(tag)}</span>`)
              .join("")}</div>`
          : ""}
        ${editing
          ? annotationInlineEditorMarkup(annotation)
          : `<footer>
               <button class="subtle-button" type="button"
                       data-annotation-edit="${escapeHTML(annotation.annotation_id)}">编辑</button>
               <button class="annotation-delete-button" type="button"
                       data-annotation-delete="${escapeHTML(annotation.annotation_id)}">删除</button>
             </footer>`}
      </article>`;
  }

  window.renderAnnotationsPanel = function renderAnnotationsPanel() {
    const panel = annotationPanel();
    const count = panel.items.length;
    const countBadge = $("#annotationCount");
    if (countBadge) {
      countBadge.textContent = String(count);
      countBadge.hidden = count === 0;
    }
    const immersiveCount = $("#immersiveAnnotationCount");
    if (immersiveCount) {
      immersiveCount.textContent = String(count);
      immersiveCount.hidden = count === 0;
    }
    const summary = $("#annotationListSummary");
    if (summary) {
      summary.textContent = panel.loading
        ? "正在读取…"
        : panel.offline
          ? `${count} 条批注 · 本地缓存（待同步）`
          : count
            ? `${count} 条批注 · 已保存到本机`
            : "还没有批注";
    }
    const empty = $("#annotationList");
    if (!empty) return;
    if (!count) {
      empty.innerHTML = `
        <div class="annotation-list-empty">
          <strong>本篇还没有批注</strong>
          <p>选中原文后使用浮动工具条，或直接在一个高亮旁写笔记。</p>
        </div>`;
    } else {
      const groups = new Map();
      for (const annotation of panel.items) {
        const index = Number(annotation.paragraph_index) || 0;
        if (!groups.has(index)) groups.set(index, []);
        groups.get(index).push(annotation);
      }
      empty.innerHTML = [...groups.entries()]
        .sort(([left], [right]) => left - right)
        .map(
          ([index, rows]) => `
            <section class="annotation-paragraph-group" aria-labelledby="annotation-group-${index}">
              <header>
                <span>P${index + 1}</span>
                <h4 id="annotation-group-${index}">第 ${index + 1} 段</h4>
                <small>${rows.length} 条</small>
              </header>
              ${rows.map(annotationItemMarkup).join("")}
            </section>`
        )
        .join("");
    }
    const exportLink = $("#exportAnnotations");
    if (exportLink && state.activeArticle) {
      exportLink.href = `/api/annotations/export?article_uid=${encodeURIComponent(
        annotationArticleUid()
      )}`;
    }
    const toggle = $("#toggleAnnotationVisibility");
    if (toggle) {
      toggle.setAttribute("aria-pressed", String(panel.visible));
      toggle.textContent = panel.visible ? "隐藏批注高亮" : "显示批注高亮";
    }
    sendAnnotationsToStudyFrame();
  }

  window.loadAnnotations = async function loadAnnotations(articleId = state.activeId, { silent = false } = {}) {
    const article = state.articles.find((item) => item.id === articleId);
    if (!article) return;
    const panel = annotationPanel();
    const requestSequence = Number(panel.requestSequence || 0) + 1;
    panel.requestSequence = requestSequence;
    panel.loading = true;
    if (panel.articleId !== article.id) {
      panel.articleId = article.id;
      panel.items = [];
      panel.visible = true;
      panel.draft = null;
      panel.editingId = "";
    }
    renderAnnotationsPanel();
    try {
      const payload = await requestJSON(
        `/api/annotations?article_uid=${encodeURIComponent(annotationArticleUid(article))}`
      );
      if (
        panel.requestSequence !== requestSequence ||
        state.activeId !== article.id
      ) {
        return;
      }
      panel.items = Array.isArray(payload.annotations) ? payload.annotations : [];
      panel.offline = false;
      panel.loading = false;
      writeAnnotationMirror(annotationArticleUid(article), panel.items);
      void flushAnnotationOutbox().then((replayed) => {
        if (replayed > 0) {
          return loadAnnotations(state.activeId, { silent: true });
        }
        return undefined;
      });
      renderAnnotationsPanel();
    } catch (error) {
      if (panel.requestSequence !== requestSequence) return;
      const mirror = readAnnotationMirror(annotationArticleUid(article));
      if (mirror) {
        panel.items = mirror;
        panel.offline = true;
      }
      panel.loading = false;
      renderAnnotationsPanel();
      if (!silent) {
        showToast(
          mirror ? "已读取本地批注缓存" : "无法读取批注",
          mirror ? "本机服务恢复后会自动同步。" : error.message,
          mirror ? "success" : "error"
        );
      }
    }
  }

  window.populateAnnotationForm = function populateAnnotationForm() {
    const panel = annotationPanel();
    const form = $("#annotationForm");
    if (!form) return;
    const draft = panel.draft;
    form.hidden = !draft || Boolean(panel.editingId);
    if (!draft || panel.editingId) return;
    $("#annotationEditId").value = panel.editingId || "";
    $("#annotationQuotePreview").textContent = draft.quote || "";
    $("#annotationNoteInput").value = draft.note || "";
    $("#annotationTagsInput").value = Array.isArray(draft.tags)
      ? draft.tags.join(", ")
      : String(draft.tags || "");
    const color = ANNOTATION_COLOR_LABELS[draft.color] ? draft.color : "argument";
    const input = $(`input[name="annotationColor"][value="${color}"]`, form);
    if (input) input.checked = true;
    $("#saveAnnotation").textContent = panel.editingId ? "更新批注" : "保存批注";
    $("#annotationFormError").hidden = true;
    window.requestAnimationFrame(() => {
      $("#annotationNoteInput")?.focus({ preventScroll: true });
    });
  }

  window.openAnnotationDrawer = function openAnnotationDrawer({ focus = true } = {}) {
    const drawer = $("#annotationDrawer");
    if (!drawer || !state.activeArticle) return;
    const panel = annotationPanel();
    if (drawer.hidden) {
      panel.returnFocus = document.activeElement;
    }
    closeQaDrawer?.({ restoreFocus: false });
    drawer.hidden = false;
    document.body.classList.add("annotation-drawer-open");
    $("#openAnnotations")?.setAttribute("aria-expanded", "true");
    $("#immersiveOpenAnnotations")?.setAttribute("aria-expanded", "true");
    populateAnnotationForm();
    if (!panel.items.length && !panel.loading) {
      void loadAnnotations(state.activeId, { silent: true });
    } else {
      renderAnnotationsPanel();
    }
    if (focus) {
      window.requestAnimationFrame(() => {
        (panel.draft ? $("#annotationNoteInput") : $("#closeAnnotations"))?.focus({
          preventScroll: true,
        });
      });
    }
  }

  window.closeAnnotationDrawer = function closeAnnotationDrawer({
    reset = false,
    restoreFocus = true,
  } = {}) {
    const drawer = $("#annotationDrawer");
    if (!drawer) return;
    const panel = annotationPanel();
    drawer.hidden = true;
    document.body.classList.remove("annotation-drawer-open");
    $("#openAnnotations")?.setAttribute("aria-expanded", "false");
    $("#immersiveOpenAnnotations")?.setAttribute("aria-expanded", "false");
    if (reset) {
      panel.draft = null;
      panel.editingId = "";
      populateAnnotationForm();
    }
    const returnTarget = panel.returnFocus;
    panel.returnFocus = null;
    if (!restoreFocus) return;
    window.restoreFocusOrFallback(returnTarget, "#studyFrame");
  }

  window.openAnnotationDraft = function openAnnotationDraft(payload) {
    const panel = annotationPanel();
    const existing = annotationConflict(payload);
    if (existing) {
      showToast(
        "这段文字已有批注",
        "已为你打开现有批注，可直接修改类型、笔记和标签。",
        "info",
        3200
      );
      void focusAnnotation(existing.annotation_id);
      return;
    }
    panel.editingId = "";
    panel.draft = {
      article_uid: payload.article_uid,
      paragraph_index: payload.paragraph_index,
      quote: payload.quote,
      start_offset: payload.start_offset,
      end_offset: payload.end_offset,
      text_kind: payload.text_kind,
      color: payload.color || "argument",
      note: "",
      tags: [],
    };
    openAnnotationDrawer();
    populateAnnotationForm();
  }

  window.createAnnotationFromStudy = async function createAnnotationFromStudy(payload) {
    const existing = annotationConflict(payload);
    if (existing) {
      showToast(
        "这段文字已有批注",
        "同段文字不能重复高亮，已为你定位到现有批注。",
        "info",
        3200
      );
      await focusAnnotation(existing.annotation_id);
      return;
    }
    try {
      await requestJSON("/api/annotations", {
        method: "POST",
        body: JSON.stringify({ ...payload, note: "", tags: [] }),
      });
      announceAnnotations("高亮已保存");
      showToast("高亮已保存", "稍后可以在“批注”抽屉补写笔记。", "success", 3200);
      await loadAnnotations(state.activeId, { silent: true });
    } catch (error) {
      if (isNetworkFailure(error)) {
        queueAnnotationOperation(
          "/api/annotations",
          "POST",
          JSON.stringify({ ...payload, note: "", tags: [] })
        );
        showToast(
          "高亮已保存到本地缓存",
          "本机服务恢复后会自动同步。",
          "success",
          3200
        );
      } else {
        showToast("高亮保存失败", error.message, "error");
      }
    }
  }

  window.focusAnnotation = async function focusAnnotation(annotationId) {
    if (!annotationId) return;
    openAnnotationDrawer({ focus: false });
    if (!annotationPanel().items.length) {
      await loadAnnotations(state.activeId, { silent: true });
    }
    const row = $$(".annotation-item").find(
      (item) => item.dataset.annotationId === annotationId
    );
    if (!row) return;
    $$(".annotation-item.is-focused").forEach((item) => item.classList.remove("is-focused"));
    row.classList.add("is-focused");
    row.scrollIntoView({
      block: "center",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? "auto"
        : "smooth",
    });
    row.focus({ preventScroll: true });
    const frame = $("#studyFrame");
    frame?.contentWindow?.postMessage(
      {
        type: "periodical-annotation-focus",
        annotation_id: annotationId,
      },
      window.location.origin
    );
  }

  window.beginAnnotationEdit = function beginAnnotationEdit(annotationId) {
    const annotation = annotationPanel().items.find(
      (item) => item.annotation_id === annotationId
    );
    if (!annotation) return;
    const body = $(".annotation-drawer-body");
    const scrollTop = body?.scrollTop || 0;
    annotationPanel().editingId = annotation.annotation_id;
    annotationPanel().draft = { ...annotation };
    openAnnotationDrawer({ focus: false });
    renderAnnotationsPanel();
    window.requestAnimationFrame(() => {
      if (body) body.scrollTop = scrollTop;
      const note = $(
        `[data-inline-editor="${CSS.escape(annotationId)}"] [data-inline-annotation-note]`
      );
      note?.focus({ preventScroll: true });
    });
  }

  window.saveInlineAnnotation = async function saveInlineAnnotation(annotationId) {
    const editor = $(
      `[data-inline-editor="${CSS.escape(annotationId)}"]`
    );
    if (!editor) return;
    const note = String(
      $("[data-inline-annotation-note]", editor)?.value || ""
    ).trim();
    const tags = splitAnnotationTags(
      $("[data-inline-annotation-tags]", editor)?.value
    );
    const color =
      $('input[name="inlineAnnotationColor"]:checked', editor)?.value ||
      "argument";
    try {
      await requestJSON(`/api/annotations/${encodeURIComponent(annotationId)}`, {
        method: "PATCH",
        body: JSON.stringify({ note, tags, color }),
      });
      annotationPanel().editingId = "";
      annotationPanel().draft = null;
      populateAnnotationForm();
      await loadAnnotations(state.activeId, { silent: true });
      announceAnnotations("批注已更新");
      showToast("批注已更新", "原文和其余批注保持不变。", "success", 2800);
    } catch (error) {
      showToast("更新批注失败", error.message, "error");
    }
  }

  window.cancelInlineAnnotation = function cancelInlineAnnotation() {
    annotationPanel().editingId = "";
    annotationPanel().draft = null;
    populateAnnotationForm();
    renderAnnotationsPanel();
  }

  function selectedAnnotationColor() {
    return $('input[name="annotationColor"]:checked')?.value || "argument";
  }

  function annotationTags() {
    return splitAnnotationTags($("#annotationTagsInput")?.value);
  }

  async function saveAnnotation(event) {
    event.preventDefault();
    const panel = annotationPanel();
    const draft = panel.draft;
    if (!draft || !state.activeArticle) return;
    const button = $("#saveAnnotation");
    const errorBox = $("#annotationFormError");
    errorBox.hidden = true;
    button.disabled = true;
    const payload = {
      article_uid: annotationArticleUid(),
      paragraph_index: draft.paragraph_index,
      quote: draft.quote,
      start_offset: draft.start_offset,
      end_offset: draft.end_offset,
      text_kind: draft.text_kind || "en",
      color: selectedAnnotationColor(),
      note: String($("#annotationNoteInput")?.value || "").trim(),
      tags: annotationTags(),
    };
    if (!panel.editingId) {
      const existing = annotationConflict(payload);
      if (existing) {
        button.disabled = false;
        errorBox.textContent =
          "这段文字已有批注，请直接编辑现有批注，避免重复高亮。";
        errorBox.hidden = false;
        errorBox.focus?.();
        return;
      }
    }
    try {
      if (panel.editingId) {
        await requestJSON(`/api/annotations/${encodeURIComponent(panel.editingId)}`, {
          method: "PATCH",
          body: JSON.stringify({
            color: payload.color,
            note: payload.note,
            tags: payload.tags,
          }),
        });
        announceAnnotations("批注已更新");
      } else {
        await requestJSON("/api/annotations", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        announceAnnotations("批注已保存");
      }
      panel.draft = null;
      panel.editingId = "";
      populateAnnotationForm();
      await loadAnnotations(state.activeId, { silent: true });
      showToast(
        "批注已保存",
        "已写入本机批注库，刷新或重新打开文章后仍会保留。",
        "success",
        3200
      );
    } catch (error) {
      if (isNetworkFailure(error)) {
        if (panel.editingId) {
          queueAnnotationOperation(
            `/api/annotations/${encodeURIComponent(panel.editingId)}`,
            "PATCH",
            JSON.stringify({
              color: payload.color,
              note: payload.note,
              tags: payload.tags,
            })
          );
          const existing = panel.items.find(
            (item) => item.annotation_id === panel.editingId
          );
          if (existing) {
            Object.assign(existing, {
              color: payload.color,
              note: payload.note,
              tags: payload.tags,
              updated_at: new Date().toISOString(),
            });
          }
        } else {
          const localId = `ann_local_${Date.now()}`;
          queueAnnotationOperation(
            "/api/annotations",
            "POST",
            JSON.stringify(payload)
          );
          panel.items = [
            ...panel.items,
            {
              annotation_id: localId,
              ...payload,
              anchor_status: "active",
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
          ];
        }
        writeAnnotationMirror(annotationArticleUid(), panel.items);
        panel.draft = null;
        panel.editingId = "";
        panel.offline = true;
        populateAnnotationForm();
        renderAnnotationsPanel();
        announceAnnotations("批注已保存到本地缓存");
        showToast(
          "已保存到本地缓存",
          "本机服务恢复后会自动同步到批注库。",
          "success",
          3200
        );
      } else {
        errorBox.textContent = error.message;
        errorBox.hidden = false;
        errorBox.focus?.();
      }
    } finally {
      button.disabled = false;
    }
  }

  function requestAnnotationDelete(annotationId) {
    annotationPanel().deleteId = annotationId;
    const dialog = $("#annotationDeleteDialog");
    if (dialog && !dialog.open) dialog.showModal();
    $("#confirmAnnotationDelete")?.focus({ preventScroll: true });
  }

  async function deleteAnnotation() {
    const panel = annotationPanel();
    const annotationId = panel.deleteId;
    if (!annotationId) return;
    const button = $("#confirmAnnotationDelete");
    button.disabled = true;
    try {
      await requestJSON(`/api/annotations/${encodeURIComponent(annotationId)}`, {
        method: "DELETE",
      });
      $("#annotationDeleteDialog")?.close();
      panel.deleteId = "";
      announceAnnotations("批注已删除");
      await loadAnnotations(state.activeId, { silent: true });
      showToast("批注已删除", "原文保持不变。", "success", 2600);
    } catch (error) {
      if (isNetworkFailure(error)) {
        queueAnnotationOperation(
          `/api/annotations/${encodeURIComponent(annotationId)}`,
          "DELETE",
          "{}"
        );
        panel.items = panel.items.filter(
          (item) => item.annotation_id !== annotationId
        );
        writeAnnotationMirror(annotationArticleUid(), panel.items);
        panel.offline = true;
        $("#annotationDeleteDialog")?.close();
        panel.deleteId = "";
        renderAnnotationsPanel();
        announceAnnotations("批注已从本地缓存删除");
        showToast(
          "已从本地缓存删除",
          "本机服务恢复后会自动同步。",
          "success",
          2600
        );
      } else {
        showToast("删除批注失败", error.message, "error");
      }
    } finally {
      button.disabled = false;
    }
  }

  function annotationClicked(event) {
    const inlineSave = event.target.closest("[data-inline-annotation-save]");
    if (inlineSave) {
      void saveInlineAnnotation(inlineSave.dataset.inlineAnnotationSave);
      return;
    }
    const inlineCancel = event.target.closest("[data-inline-annotation-cancel]");
    if (inlineCancel) {
      cancelInlineAnnotation();
      return;
    }
    const edit = event.target.closest("[data-annotation-edit]");
    if (edit) {
      beginAnnotationEdit(edit.dataset.annotationEdit);
      return;
    }
    const remove = event.target.closest("[data-annotation-delete]");
    if (remove) {
      requestAnnotationDelete(remove.dataset.annotationDelete);
      return;
    }
    if (event.target.closest(".annotation-inline-editor")) return;
    if (event.target.closest("button, a, input, textarea, select")) return;
    const card = event.target.closest(".annotation-item");
    if (card?.dataset.annotationId) {
      void focusAnnotation(card.dataset.annotationId);
    }
  }

  $("#openAnnotations")?.addEventListener("click", () => {
    const drawer = $("#annotationDrawer");
    if (drawer && !drawer.hidden) {
      closeAnnotationDrawer();
      return;
    }
    openAnnotationDrawer();
  });
  $("#immersiveOpenAnnotations")?.addEventListener("click", () => {
    const drawer = $("#annotationDrawer");
    if (drawer && !drawer.hidden) {
      closeAnnotationDrawer();
      return;
    }
    openAnnotationDrawer();
  });
  $("#closeAnnotations")?.addEventListener("click", () => closeAnnotationDrawer());
  $("#toggleAnnotationVisibility")?.addEventListener("click", () => {
    const panel = annotationPanel();
    panel.visible = !panel.visible;
    renderAnnotationsPanel();
    announceAnnotations(panel.visible ? "原文高亮已显示" : "原文高亮已隐藏");
  });
  $("#annotationForm")?.addEventListener("submit", saveAnnotation);
  $("#cancelAnnotationDraft")?.addEventListener("click", () => {
    annotationPanel().draft = null;
    annotationPanel().editingId = "";
    populateAnnotationForm();
    $("#annotationDrawerHeading")?.focus?.();
  });
  $("#annotationList")?.addEventListener("click", annotationClicked);
  $("#annotationList")?.addEventListener("keydown", (event) => {
    if (!["Enter", " "].includes(event.key)) return;
    if (event.target.closest("button, a, input, textarea, select")) return;
    const card = event.target.closest(".annotation-item");
    if (!card?.dataset.annotationId) return;
    event.preventDefault();
    void focusAnnotation(card.dataset.annotationId);
  });
  $("#confirmAnnotationDelete")?.addEventListener("click", deleteAnnotation);
  $("#annotationDrawer")?.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      closeAnnotationDrawer();
    }
  });
  window.addEventListener("online", () => {
    void flushAnnotationOutbox().then((replayed) => {
      if (replayed > 0 && state.activeId) {
        return loadAnnotations(state.activeId, { silent: true });
      }
      return undefined;
    });
  });
