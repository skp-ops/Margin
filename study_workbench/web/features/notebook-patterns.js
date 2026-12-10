/** Notebook review and pattern practice. */
  window.showNotebookView = function showNotebookView({
    updateHistory = true,
    load = true,
    resetFilters = true,
  } = {}) {
    if (resetFilters) {
      state.notebook.scope = "all";
      state.notebook.status = "all";
      state.notebook.tier = "all";
      state.notebook.query = "";
      state.notebook.page = 1;
    }
    closeVocabularyAlternative();
    setImmersiveMode(false);
    state.view = "notebook";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("notebookView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "词汇本";
    document.title = "词汇本 · Margin";
    $("#notebookSearchDetail").hidden = true;
    if (updateHistory && window.location.hash !== "#/notebook") history.pushState({}, "", "#/notebook");
    closeMobileSidebar();
    if (load) void loadNotebook();
  }

  window.focusNotebookTerm = async function focusNotebookTerm(term, searchResult = null) {
    state.notebook.query = String(term || "");
    state.notebook.scope = "all";
    state.notebook.status = "all";
    state.notebook.page = 1;
    $("#notebookSearch").value = state.notebook.query;
    showNotebookView({ load: false, resetFilters: false });
    await loadNotebook();
    renderNotebook();
    const target = $$(".notebook-item").find(
      (item) =>
        item.querySelector(".notebook-term strong")?.textContent?.trim() ===
        state.notebook.query
    );
    const detail = $("#notebookSearchDetail");
    if (target) {
      detail.hidden = true;
      target.tabIndex = -1;
      target.scrollIntoView({
        block: "center",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
      window.setTimeout(() => target.focus({ preventScroll: true }), 60);
    } else if (searchResult) {
      $("#notebookSearchDetailTerm").textContent = searchResult.title || searchResult.target_id || "";
      $("#notebookSearchDetailMeaning").textContent =
        searchResult.snippet || "本地词典中还没有更完整的释义。";
      detail.hidden = false;
      detail.tabIndex = -1;
      window.setTimeout(() => detail.focus({ preventScroll: true }), 60);
    }
  }
  $("#closeNotebookSearchDetail")?.addEventListener("click", () => {
    $("#notebookSearchDetail").hidden = true;
    $("#notebookSearch").focus({ preventScroll: true });
  });

  function normalizeNotebookTerm(value) {
    return String(value ?? "")
      .replace(/[’‘]/g, "'")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function buildNotebookCatalog(savedItems, articleItems) {
    const savedByKey = new Map();
    for (const item of savedItems) {
      const key = normalizeNotebookTerm(item.lemma || item.term);
      if (key) savedByKey.set(key, item);
    }
    const catalog = [];
    const seen = new Set();
    for (const entry of articleItems) {
      const key = normalizeNotebookTerm(entry.normalized || entry.term);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      const saved = savedByKey.get(key) || null;
      const occurrences = Array.isArray(entry.occurrences)
        ? entry.occurrences
        : [];
      const savedContexts = Array.isArray(saved?.contexts)
        ? saved.contexts
        : [];
      const contexts = savedContexts.length
        ? savedContexts
        : occurrences.map((occurrence) => ({
            article_id: occurrence.article_id || "",
            article_title: occurrence.article_title || "",
            paragraph: occurrence.paragraph_index || 0,
          }));
      const meanings = Array.isArray(entry.meanings)
        ? entry.meanings
        : [];
      const positions = Array.isArray(entry.pos) ? entry.pos : [];
      const tiers = Array.isArray(entry.tiers) ? entry.tiers : [];
      catalog.push({
        ...saved,
        term: saved?.term || entry.term || "",
        lemma: saved?.lemma || key,
        meaning: saved?.meaning || meanings[0] || "",
        meanings,
        pos: saved?.pos || positions[0] || "",
        phonetic: saved?.phonetic || "",
        tier: saved?.tier || tiers[0] || "must_master",
        tiers,
        mastered: Boolean(saved?.mastered),
        isSaved: Boolean(saved),
        savedItem: saved,
        contexts,
        article_count: Number(entry.article_count) || 0,
        paragraph_count: Number(entry.paragraph_count) || 0,
        occurrences,
        writing_alt:
          saved?.writing_alt || entry.writing_alternatives?.[0] || {},
        spoken_alt:
          saved?.spoken_alt || entry.spoken_alternatives?.[0] || {},
        writing_alternatives: saved?.writing_alternatives ||
          entry.writing_alternatives ||
          [],
        spoken_alternatives: saved?.spoken_alternatives ||
          entry.spoken_alternatives ||
          [],
      });
    }
    for (const item of savedItems) {
      const key = normalizeNotebookTerm(item.lemma || item.term);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      catalog.push({
        ...item,
        isSaved: true,
        savedItem: item,
        meanings: item.meaning ? [item.meaning] : [],
        tiers: item.tier ? [item.tier] : [],
        contexts: Array.isArray(item.contexts) ? item.contexts : [],
        article_count: 0,
        paragraph_count: 0,
        occurrences: [],
      });
    }
    catalog.sort(
      (left, right) =>
        Number(right.isSaved) - Number(left.isSaved) ||
        Number(right.article_count) - Number(left.article_count) ||
        String(left.term).localeCompare(String(right.term), "zh-CN")
    );
    return catalog;
  }

  window.loadNotebook = async function loadNotebook() {
    const requestId = (state.notebook.loadRequestId || 0) + 1;
    state.notebook.loadRequestId = requestId;
    state.notebook.loading = true;
    try {
      const [savedResult, catalogResult] = await Promise.allSettled([
        requestJSON("/api/notebook/items"),
        requestJSON("/api/vocabulary/catalog"),
      ]);
      if (savedResult.status !== "fulfilled") {
        throw savedResult.reason;
      }
      if (requestId !== state.notebook.loadRequestId) return;
      const payload = savedResult.value || {};
      const savedItems = Array.isArray(payload.items) ? payload.items : [];
      const catalogPayload =
        catalogResult.status === "fulfilled" ? catalogResult.value : {};
      const articleItems = Array.isArray(catalogPayload.items)
        ? catalogPayload.items
        : [];
      state.notebook.items = savedItems;
      state.notebook.catalog = buildNotebookCatalog(savedItems, articleItems);
      const now = new Date().toISOString();
      state.notebook.summary = {
        total: state.notebook.catalog.length,
        items: savedItems.length,
        mastered: savedItems.filter((item) => item.mastered).length,
        due_today: savedItems.filter(
          (item) =>
            !item.mastered &&
            item.srs?.next_review_at &&
            item.srs.next_review_at <= now
        ).length,
        patterns: payload.summary?.patterns || 0,
      };
      renderNotebook();
    } catch (error) {
      showToast("无法读取词汇本", error.message, "error");
    } finally {
      if (requestId === state.notebook.loadRequestId) {
        state.notebook.loading = false;
      }
    }
  }

  window.notebookFiltered = function notebookFiltered() {
    const query = state.notebook.query.trim().toLowerCase();
    const items = state.notebook.catalog.length
      ? state.notebook.catalog
      : state.notebook.items;
    return items.filter((item) => {
      if (state.notebook.scope === "saved" && !item.isSaved) return false;
      if (state.notebook.tier !== "all" && item.tier !== state.notebook.tier) return false;
      const due = item.srs && item.srs.next_review_at && item.srs.next_review_at <= new Date().toISOString() && !item.mastered;
      if (state.notebook.status === "due" && !due) return false;
      if (state.notebook.status === "mastered" && !item.mastered) return false;
      if (query) {
        const alternatives = [item.writing_alt, item.spoken_alt]
          .filter((alternative) => alternative && typeof alternative === "object")
          .map((alternative) => [alternative.expr, alternative.usage, alternative.example].join(" "))
          .join(" ");
        const contexts = (item.contexts || [])
          .map((context) => context.article_title || context.article_id)
          .join(" ");
        const haystack = [
          item.term,
          item.meaning,
          item.pos,
          item.notes,
          item.custom_example,
          alternatives,
          (item.meanings || []).join(" "),
          contexts,
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }

  window.notebookPageItems = function notebookPageItems(items = notebookFiltered()) {
    const pageSize = Number(state.notebook.pageSize) || 40;
    const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
    state.notebook.page = Math.max(
      1,
      Math.min(totalPages, Number(state.notebook.page) || 1)
    );
    const start = (state.notebook.page - 1) * pageSize;
    return {
      items: items.slice(start, start + pageSize),
      total: items.length,
      totalPages,
      start,
      pageSize,
    };
  }

  window.renderNotebook = function renderNotebook() {
    if (state.notebook.reviewing) return;
    closeVocabularyAlternative();
    const summary = state.notebook.summary || {};
    $("#notebookSummary").innerHTML = `
      <div><span>全部表达</span><strong>${summary.total || 0}</strong></div>
      <div><span>我的收藏</span><strong>${summary.items || 0}</strong></div>
      <div><span>已掌握</span><strong>${summary.mastered || 0}</strong></div>
      <div><span>今日待复习</span><strong>${summary.due_today || 0}</strong></div>`;
    $$("[data-notebook-scope]").forEach((button) => {
      const active = button.dataset.notebookScope === state.notebook.scope;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    $("#notebookSearch").value = state.notebook.query;
    $("#notebookTierFilter").value = state.notebook.tier;
    $("#notebookStatusFilter").value = state.notebook.status;
    const page = notebookPageItems();
    const list = $("#notebookList");
    list.innerHTML = page.items
      .map((item) => {
        const expanded = state.notebook.expanded === item.lemma;
        const due = item.srs?.next_review_at && item.srs.next_review_at <= new Date().toISOString() && !item.mastered;
        const contexts = item.contexts || [];
        const sourceTitles = Array.from(
          new Set(
            contexts
              .map((context) => context.article_title || context.article_id)
              .filter(Boolean)
          )
        );
        return `
          <article class="notebook-item ${item.isSaved ? "is-saved" : "is-catalog"} ${item.mastered ? "mastered" : ""} ${due ? "due" : ""}">
            <header>
              ${state.notebook.selectionMode && item.isSaved
                ? `<input type="checkbox" class="notebook-select-check" data-notebook-select="${escapeHTML(item.lemma)}" ${state.notebook.selected.has(item.lemma) ? "checked" : ""} aria-label="选择 ${escapeHTML(item.term)}">`
                : ""}
              <div class="notebook-term">
                <strong>${escapeHTML(item.term)}</strong>
                <small>${escapeHTML(item.pos || "")}${item.phonetic ? ` · ${escapeHTML(item.phonetic)}` : ""}</small>
              </div>
              <div class="notebook-tags">
                <span class="tag ${item.isSaved ? "saved-tag" : "catalog-tag"}">${item.isSaved ? "我的收藏" : "文章词汇"}</span>
                <span class="tag tier-${escapeHTML(item.tier || "must_master")}">${escapeHTML(item.tier || "must_master")}</span>
                ${due ? '<span class="tag due-tag">待复习</span>' : ""}
              </div>
              <div class="notebook-card-actions">
                ${item.isSaved ? `
                  <label class="notebook-master-toggle ${item.mastered ? "is-mastered" : ""}">
                    <input type="checkbox"
                           data-notebook-mastered="${escapeHTML(item.term)}"
                           ${item.mastered ? "checked" : ""}>
                    <span>${item.mastered ? "已掌握" : "标记掌握"}</span>
                  </label>` : ""}
                ${item.isSaved
                  ? `<button class="subtle-button" type="button" data-notebook-toggle="${escapeHTML(item.lemma)}">${expanded ? "收起" : "管理"}</button>`
                  : `<button class="subtle-button notebook-collect-button" type="button" data-notebook-collect="${escapeHTML(item.term)}">收藏</button>`}
              </div>
            </header>
            <p class="notebook-meaning">${escapeHTML(item.meaning || "（暂无释义）")}</p>
            ${renderVocabularyAlternatives(item, `notebook-${item.lemma}`)}
            ${item.notes || item.custom_example ? `
              <div class="notebook-saved-details">
                ${item.notes ? `<div><span>笔记</span><p>${escapeHTML(item.notes)}</p></div>` : ""}
                ${item.custom_example ? `<div><span>自定义例句</span><p>${escapeHTML(item.custom_example)}</p></div>` : ""}
              </div>` : ""}
            ${contexts.length ? `<p class="notebook-contexts">出现于 ${contexts.length} 处语境：${escapeHTML(sourceTitles.slice(0, 2).join("、"))}${sourceTitles.length > 2 ? " 等" : ""}</p>` : ""}
            ${expanded && item.isSaved ? `
              <div class="notebook-editor">
                <label class="field"><span>笔记</span><textarea data-notebook-field="notes" data-term="${escapeHTML(item.term)}" rows="2">${escapeHTML(item.notes || "")}</textarea></label>
                <label class="field"><span>自定义例句</span><textarea data-notebook-field="custom_example" data-term="${escapeHTML(item.term)}" rows="2">${escapeHTML(item.custom_example || "")}</textarea></label>
                <div class="notebook-editor-actions">
                  <div class="srs-info">间隔 ${item.srs?.interval_days ?? 0} 天 · 熟练度 ${item.srs?.ease ?? "—"}</div>
                  <button class="danger-text" type="button" data-notebook-remove="${escapeHTML(item.term)}">移除</button>
                </div>
              </div>` : ""}
          </article>`;
      })
      .join("");
    renderNotebookPagination(page);
    const empty = $("#notebookEmpty");
    empty.hidden = page.total > 0;
    if (!page.total) {
      const favoriteFilter = state.notebook.scope === "saved";
      $("#notebookEmptyTitle").textContent = favoriteFilter
        ? "还没有收藏词汇"
        : "还没有可展示的词汇";
      $("#notebookEmptyText").textContent = favoriteFilter
        ? "切换到“全部表达”，浏览文章词汇后再收藏。"
        : "导入并完成一篇精读后，文章里的词汇与短语会出现在这里。";
    }
    renderNotebookSelectionBar();
  }

  window.renderNotebookPagination = function renderNotebookPagination(page) {
    const container = $("#notebookPagination");
    if (!container) return;
    if (page.total <= page.pageSize) {
      container.hidden = true;
      container.innerHTML = "";
      return;
    }
    container.hidden = false;
    const start = page.start + 1;
    const end = Math.min(page.total, page.start + page.pageSize);
    container.innerHTML = `
      <span>${start}–${end} / 共 ${page.total} 条</span>
      <div class="vocab-pages">
        <button type="button" data-notebook-page="${page.total > 0 ? state.notebook.page - 1 : 1}"
                ${state.notebook.page <= 1 ? "disabled" : ""}>上一页</button>
        <span>第 ${state.notebook.page} / ${page.totalPages} 页</span>
        <button type="button" data-notebook-page="${state.notebook.page + 1}"
                ${state.notebook.page >= page.totalPages ? "disabled" : ""}>下一页</button>
      </div>`;
  }

  window.renderNotebookSelectionBar = function renderNotebookSelectionBar() {
    const bar = $("#notebookSelectionBar");
    if (!bar) return;
    bar.hidden = !state.notebook.selectionMode;
    if (!state.notebook.selectionMode) return;
    const count = state.notebook.selected.size;
    $("#notebookSelectionCount").textContent = `已选 ${count} 项`;
    $("[data-notebook-delete-selected]", bar).disabled = count === 0;
  }

  window.deleteSelectedNotebookItems = async function deleteSelectedNotebookItems() {
    const terms = Array.from(state.notebook.selected);
    if (!terms.length) return;
    try {
      await requestJSON("/api/notebook/items/remove-batch", {
        method: "POST",
        body: JSON.stringify({ terms }),
      });
      state.notebook.selectionMode = false;
      state.notebook.selected.clear();
      renderNotebookSelectionBar();
      await loadNotebook();
      showToast("已删除", `已从词汇本移除 ${terms.length} 个条目。`, "success");
    } catch (error) {
      showToast("删除失败", error.message, "error");
    }
  }

  window.collectNotebookCatalogItem = async function collectNotebookCatalogItem(term, button = null) {
    const item = state.notebook.catalog.find(
      (entry) =>
        normalizeNotebookTerm(entry.term) === normalizeNotebookTerm(term)
    );
    if (!item || item.isSaved) return;
    const occurrence = item.occurrences?.[0] || null;
    const context = occurrence
      ? {
          article_id: occurrence.article_id || "",
          article_title: occurrence.article_title || "",
          paragraph: occurrence.paragraph_index || 0,
        }
      : {};
    if (!String(item.meaning || "").trim()) {
      openManualVocabDialog(
        item.term,
        context,
        "文章词条没有释义，请补充后收藏。"
      );
      return;
    }
    if (button) button.disabled = true;
    try {
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({
          term: item.term,
          meaning: item.meaning,
          pos: item.pos || "",
          phonetic: item.phonetic || "",
          tier: item.tier || "must_master",
          writing_alt: item.writing_alt || {},
          spoken_alt: item.spoken_alt || {},
          context,
        }),
      });
      postActivity({ vocab_saved: 1 });
      await loadNotebook();
      void loadDashboard();
      showToast("已收藏到词汇本", item.term, "success", 2200);
    } catch (error) {
      if (button) button.disabled = false;
      showToast("收藏失败", error.message, "error");
    }
  }

  window.saveNotebookField = async function saveNotebookField(term, field, value) {
    try {
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({ term, [field]: value }),
      });
      await loadNotebook();
    } catch (error) {
      showToast("保存失败", error.message, "error");
    }
  }

  window.openManualVocabDialog = function openManualVocabDialog(
    term,
    context = {},
    hint = ""
  ) {
    state.manualVocab = {
      term: String(term || "").trim(),
      context: { ...context },
    };
    $("#manualVocabTerm").value = state.manualVocab.term;
    $("#manualVocabMeaning").value = "";
    $("#manualVocabPos").value = "";
    $("#manualVocabTier").value = "must_master";
    $("#manualVocabExample").value = "";
    $("#manualVocabNotes").value = "";
    const error = $("#manualVocabError");
    error.textContent = hint;
    error.hidden = !hint;
    openDialog($("#manualVocabDialog"));
  }

  window.saveManualVocab = async function saveManualVocab() {
    const draft = state.manualVocab;
    const meaning = String($("#manualVocabMeaning").value || "").trim();
    const error = $("#manualVocabError");
    if (!meaning) {
      error.textContent = "请填写这个表达的释义。";
      error.hidden = false;
      $("#manualVocabMeaning").focus();
      return;
    }
    const button = $("#saveManualVocab");
    button.disabled = true;
    try {
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({
          term: draft.term,
          meaning,
          pos: String($("#manualVocabPos").value || "").trim(),
          tier: $("#manualVocabTier").value || "must_master",
          custom_example: String($("#manualVocabExample").value || "").trim(),
          notes: String($("#manualVocabNotes").value || "").trim(),
          context: draft.context,
        }),
      });
      closeDialog($("#manualVocabDialog"));
      showToast(
        "已加入词汇本",
        `${draft.term} · ${meaning}`,
        "success",
        3200
      );
      postActivity({ vocab_saved: 1 });
      void loadDashboard();
      if (state.view === "notebook") void loadNotebook();
    } catch (saveError) {
      error.textContent = saveError.message;
      error.hidden = false;
    } finally {
      button.disabled = false;
    }
  }

  window.collectVocabFromStudy = async function collectVocabFromStudy(payload) {
    const term = payload?.term;
    if (!term) return;
    if (!String(payload.meaning || "").trim()) {
      const context = payload.context || {};
      const article = state.articles.find((item) => item.id === context.article_id);
      openManualVocabDialog(
        term,
        {
          article_id: context.article_id || "",
          article_title: article ? articleTitle(article) : "",
          paragraph: context.paragraph || 0,
        },
        "这个表达没有自动释义，请补充后加入。"
      );
      return;
    }
    try {
      const context = payload.context || {};
      const article = state.articles.find((item) => item.id === context.article_id);
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({
          term,
          meaning: payload.meaning || "",
          pos: payload.pos || "",
          phonetic: payload.phonetic || "",
          tier: payload.tier || "must_master",
          writing_alt: payload.writing_alt || {},
          spoken_alt: payload.spoken_alt || {},
          context: {
            article_id: context.article_id || "",
            article_title: article ? articleTitle(article) : "",
            paragraph: context.paragraph || 0,
          },
        }),
      });
      postActivity({ vocab_saved: 1 });
      showToast("已收藏到词汇本", `${term} 可以在“词汇本”中复习和做笔记。`, "success", 3000);
      void loadDashboard();
    } catch (error) {
      showToast("收藏失败", error.message, "error");
    }
  }

  window.collectTextFromStudy = async function collectTextFromStudy(payload) {
    const text = String(payload?.text || "").trim();
    if (!text) return;
    try {
      const result = await requestJSON("/api/notebook/items/from-text", {
        method: "POST",
        body: JSON.stringify({
          term: text,
          context: {
            article_id: payload.context?.article_id || state.activeId || "",
            article_title: articleTitle(state.activeArticle || {}),
            paragraph: payload.context?.paragraph || 0,
            sentence: payload.context?.sentence || "",
          },
        }),
      });
      const dictionary = result.dictionary || {};
      const detail = dictionary.meaning
        ? `${dictionary.meaning}${dictionary.pos ? ` · ${dictionary.pos}` : ""}`
        : "";
      showToast(
        `已收藏 “${text}”`,
        detail
          ? `${detail}${dictionary.example_en ? `\n例：${dictionary.example_en}` : ""}`
          : "释义已由柯林斯词典自动填写。",
        "success",
        4200
      );
      postActivity({ vocab_saved: 1 });
      void loadDashboard();
    } catch (error) {
      if (error.status === 409) {
        openManualVocabDialog(
          text,
          {
            article_id: payload.context?.article_id || state.activeId || "",
            article_title: articleTitle(state.activeArticle || {}),
            paragraph: payload.context?.paragraph || 0,
            sentence: payload.context?.sentence || "",
          },
          "词典没有收录这个表达，请手动补充释义。"
        );
      } else {
        showToast(`无法收藏 “${text}”`, error.message, "error", 5000);
      }
    }
  }

  window.collectPatternFromStudy = async function collectPatternFromStudy(payload) {
    const patternText = payload?.pattern;
    if (!patternText) return;
    try {
      const slots = Array.from(patternText.matchAll(/__([A-Za-z_][A-Za-z0-9_]*)__/g)).map((match) => ({
        name: match[1],
        type: "content",
        example: "",
      }));
      await requestJSON("/api/notebook/patterns", {
        method: "POST",
        body: JSON.stringify({
          pattern: patternText,
          slots,
          source_sentence: payload.source_sentence || "",
          usage: payload.usage || "",
          source_article_id: payload.source_article_id || "",
        }),
      });
      showToast("已收藏句型", "可以在“句型收藏”中做槽位练习。", "success", 3000);
      void loadDashboard();
    } catch (error) {
      showToast("收藏失败", error.message, "error");
    }
  }

  window.toggleNotebookMastered = async function toggleNotebookMastered(term, mastered) {
    try {
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({ term, mastered }),
      });
      await loadNotebook();
      void loadDashboard();
    } catch (error) {
      showToast("保存失败", error.message, "error");
    }
  }

  window.removeNotebookItem = async function removeNotebookItem(term) {
    if (!window.confirm(`从词汇本移除“${term}”？文章中的条目不受影响。`)) return;
    try {
      await requestJSON(`/api/notebook/items/${encodeURIComponent(term)}`, { method: "DELETE" });
      await loadNotebook();
    } catch (error) {
      showToast("移除失败", error.message, "error");
    }
  }

  window.reviewNotebookItem = async function reviewNotebookItem(term, quality) {
    try {
      await requestJSON("/api/notebook/review", {
        method: "POST",
        body: JSON.stringify({ term, quality }),
      });
      await loadNotebook();
      void loadDashboard();
    } catch (error) {
      showToast("复习记录失败", error.message, "error");
    }
  }

  window.showPatternsView = function showPatternsView({ updateHistory = true } = {}) {
    setImmersiveMode(false);
    state.view = "patterns";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("patternsView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "句型收藏";
    document.title = "句型收藏 · Margin";
    if (updateHistory && window.location.hash !== "#/patterns") history.pushState({}, "", "#/patterns");
    closeMobileSidebar();
    void loadPatterns();
  }

  window.focusPattern = async function focusPattern(patternId) {
    showPatternsView();
    await loadPatterns();
    const target = $$(".pattern-card").find(
      (item) => item.dataset.patternId === String(patternId || "")
    );
    if (target) {
      target.tabIndex = -1;
      target.scrollIntoView({
        block: "center",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
      window.setTimeout(() => target.focus({ preventScroll: true }), 60);
    }
  }

  window.loadPatterns = async function loadPatterns() {
    try {
      const payload = await requestJSON("/api/notebook/patterns");
      state.patterns = Array.isArray(payload.patterns) ? payload.patterns : [];
      renderPatterns();
    } catch (error) {
      showToast("无法读取句型收藏", error.message, "error");
    }
  }

  function renderPatternAiReview(review) {
    const score = Math.round(
      Math.max(0, Math.min(1, Number(review?.score) || 0)) * 100
    );
    const tone = score >= 80 ? "is-strong" : score >= 60 ? "is-ready" : "needs-work";
    const status = review?.correct ? "通过" : "继续完善";
    const feedback = String(review?.feedback || "").trim();
    return `
      <div class="pattern-ai-review ${tone}" data-pattern-review ${review ? "" : "hidden"} aria-live="polite">
        <div class="pattern-ai-score">
          <strong>${score}</strong><span>/ 100</span>
          <em>${status}</em>
        </div>
        ${feedback ? `<p>${escapeHTML(feedback)}</p>` : ""}
      </div>`;
  }

  window.renderPatterns = function renderPatterns() {
    const grid = $("#patternGrid");
    grid.innerHTML = state.patterns
      .map((pattern) => {
        const latestReview = pattern.last_attempt?.ai_review || null;
        const slots = (pattern.slots || []).map((slot, index) => {
          const row = typeof slot === "string" ? { name: slot } : slot || {};
          return {
            name: String(row.name || slot || `槽位 ${index + 1}`),
            type: String(row.type || ""),
            example: String(row.example || ""),
          };
        });
        const slotInputs = slots
          .map(
            (slot, index) => `
            <label class="field compact-field">
              <span>${escapeHTML(slot.name)} <small>${escapeHTML(slot.type)}${slot.example ? ` · 例：${escapeHTML(slot.example)}` : ""}</small></span>
              <input type="text" data-pattern-slot="${escapeHTML(pattern.id)}" data-slot-index="${index}" placeholder="填入你的内容" autocomplete="off">
            </label>`
          )
          .join("");
        return `
          <article class="pattern-card ${pattern.mastered ? "mastered" : ""}"
                   data-pattern-id="${escapeHTML(pattern.id)}">
            <header>
              ${state.patternSelectionMode
                ? `<input type="checkbox" class="notebook-select-check" data-pattern-select="${escapeHTML(pattern.id)}" ${state.patternSelected.has(pattern.id) ? "checked" : ""} aria-label="选择句型">`
                : ""}
              <code class="pattern-template">${escapeHTML(pattern.pattern)}</code>
              ${pattern.mastered ? '<span class="tag mastered-tag">已掌握</span>' : ""}
              <button class="danger-text" type="button" data-pattern-remove="${escapeHTML(pattern.id)}">移除</button>
            </header>
            ${pattern.source_sentence ? `<p class="pattern-source">原文：${escapeHTML(pattern.source_sentence)}</p>` : ""}
            ${pattern.usage ? `<p class="pattern-usage">${escapeHTML(pattern.usage)}</p>` : ""}
            ${pattern.notes ? `<p class="pattern-notes">${escapeHTML(pattern.notes)}</p>` : ""}
            <div class="pattern-practice">
              <span class="section-kicker">SLOT PRACTICE</span>
              ${slotInputs}
              <label class="field compact-field pattern-imitation-field">
                <span>仿写句子</span>
                <textarea data-pattern-imitation="${escapeHTML(pattern.id)}"
                          rows="3" maxlength="4000"
                          placeholder="用这个句型写一句完整、自然的英文…"></textarea>
              </label>
              <p class="form-error" data-pattern-error="${escapeHTML(pattern.id)}"
                 role="alert" hidden></p>
              ${renderPatternAiReview(latestReview)}
              <div class="pattern-practice-actions">
                <label class="inline-check compact-check pattern-master-toggle">
                  <input type="checkbox"
                         data-pattern-mastered="${escapeHTML(pattern.id)}"
                         ${pattern.mastered ? "checked" : ""}>
                  <span><strong>已掌握</strong></span>
                </label>
                <button class="primary-button pattern-score-button" type="button"
                        data-pattern-score="${escapeHTML(pattern.id)}">
                  AI 评分
                </button>
              </div>
            </div>
          </article>`;
      })
      .join("");
    $("#patternEmpty").hidden = state.patterns.length > 0;
    renderPatternSelectionBar();
  }

  window.renderPatternSelectionBar = function renderPatternSelectionBar() {
    const bar = $("#patternSelectionBar");
    if (!bar) return;
    bar.hidden = !state.patternSelectionMode;
    if (!state.patternSelectionMode) return;
    const count = state.patternSelected.size;
    $("#patternSelectionCount").textContent = `已选 ${count} 项`;
    $("[data-pattern-delete-selected]", bar).disabled = count === 0;
  }

  window.scorePatternImitation = async function scorePatternImitation(
    patternId,
    button
  ) {
    const card = button.closest(".pattern-card");
    const textarea = card?.querySelector("[data-pattern-imitation]");
    const error = card?.querySelector("[data-pattern-error]");
    const userSentence = String(textarea?.value || "").trim();
    const clearError = () => {
      if (!error) return;
      error.hidden = true;
      error.textContent = "";
      textarea?.removeAttribute("aria-invalid");
    };
    if (!userSentence) {
      if (error) {
        error.textContent = "请先写一句完整英文，再提交评分。";
        error.hidden = false;
      }
      textarea?.setAttribute("aria-invalid", "true");
      textarea?.focus();
      return;
    }
    const models = modelChainForTask();
    if (!models.length) {
      if (error) {
        error.textContent = "请先在设置中配置可用的评分模型。";
        error.hidden = false;
      }
      showToast("无法评分", "请先在设置中配置模型和密钥。", "error", 3600);
      return;
    }
    const pattern = state.patterns.find((item) => item.id === patternId);
    const slotNames = (pattern?.slots || []).map((slot, index) =>
      String(
        (typeof slot === "string" ? slot : slot?.name) ||
          `slot_${index + 1}`
      )
    );
    const blanks = {};
    card
      .querySelectorAll(`[data-pattern-slot="${CSS.escape(patternId)}"]`)
      .forEach((input) => {
        const name = slotNames[Number(input.dataset.slotIndex)] || "";
        if (name && input.value.trim()) blanks[name] = input.value.trim();
      });
    clearError();
    button.disabled = true;
    button.textContent = "评分中…";
    card.setAttribute("aria-busy", "true");
    try {
      const payload = await requestJSON(
        `/api/notebook/patterns/${encodeURIComponent(patternId)}/attempts`,
        {
          method: "POST",
          body: JSON.stringify({
            user_sentence: userSentence,
            blanks,
            self_rating: 3,
            models,
          }),
        }
      );
      const attempt = payload.attempt || {};
      const review = attempt.ai_review;
      if (!review) throw new Error("评分结果没有返回，请重试。");
      if (pattern) pattern.last_attempt = attempt;
      const reviewNode = card.querySelector("[data-pattern-review]");
      if (reviewNode) {
        reviewNode.outerHTML = renderPatternAiReview(review);
      }
      button.textContent = "重新评分";
      const score = Math.round(
        Math.max(0, Math.min(1, Number(review.score) || 0)) * 100
      );
      showToast(
        "AI 评分完成",
        `${score} / 100 · ${review.correct ? "通过" : "继续完善"}`,
        "success",
        2400
      );
      const updatedReview = card.querySelector("[data-pattern-review]");
      updatedReview?.scrollIntoView({
        block: "nearest",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
    } catch (scoreError) {
      button.textContent = "AI 评分";
      if (error) {
        error.textContent = scoreError.message;
        error.hidden = false;
      }
      showToast("AI 评分失败", scoreError.message, "error", 4200);
    } finally {
      button.disabled = false;
      card.removeAttribute("aria-busy");
    }
  }

  window.deleteSelectedPatterns = async function deleteSelectedPatterns() {
    const ids = Array.from(state.patternSelected);
    if (!ids.length) return;
    try {
      await requestJSON("/api/notebook/patterns/remove-batch", {
        method: "POST",
        body: JSON.stringify({ ids }),
      });
      state.patternSelectionMode = false;
      state.patternSelected.clear();
      renderPatternSelectionBar();
      await loadPatterns();
      showToast("已删除", `已移除 ${ids.length} 个句型。`, "success");
    } catch (error) {
      showToast("删除失败", error.message, "error");
    }
  }

  window.removePattern = async function removePattern(patternId) {
    const pattern = state.patterns.find((item) => item.id === patternId);
    if (!window.confirm(`移除句型“${pattern?.pattern || patternId}”？`)) return;
    try {
      await requestJSON(`/api/notebook/patterns/${encodeURIComponent(patternId)}`, { method: "DELETE" });
      await loadPatterns();
    } catch (error) {
      showToast("移除失败", error.message, "error");
    }
  }

  window.setPatternMastered = async function setPatternMastered(patternId, mastered) {
    try {
      let pattern = [...(state.patterns || []), ...(state.learningCenter?.patterns || [])]
        .find((item) => item.id === patternId);
      if (!pattern) {
        const payload = await requestJSON("/api/notebook/patterns");
        const patterns = Array.isArray(payload.patterns) ? payload.patterns : [];
        pattern = patterns.find((item) => item.id === patternId);
        if (Array.isArray(state.patterns) && state.patterns.length) {
          state.patterns = patterns;
        }
      }
      const update = { id: patternId, mastered: Boolean(mastered) };
      if (pattern?.pattern) update.pattern = pattern.pattern;
      await requestJSON("/api/notebook/patterns", {
        method: "POST",
        body: JSON.stringify(update),
      });
      if (state.view === "patterns") await loadPatterns();
      if (state.view === "stats") await loadLearningCenter();
      void loadDashboard();
      showToast(
        mastered ? "已标记掌握" : "已取消掌握",
        "句型状态已保存。",
        "success",
        1800
      );
    } catch (error) {
      showToast("更新句型状态失败", error.message, "error");
    }
  }

  window.DEPTH_HELP = {
    basic: "基础：高频词与基础句型也讲，译文完整贴近直译，约 10 道选择/填空练习。",
    standard: "标准：只挑值得掌握的表达，自然译文默认收起，约 14 道混合练习。",
    advanced: "高阶：只处理抽象词、习语与复杂句式，英文优先，16-18 道产出型练习。",
  };

  window.selectAnalysisDepth = function selectAnalysisDepth(depth) {
    if (!["basic", "standard", "advanced"].includes(depth)) return;
    state.analysisDepth = depth;
    safeStorageSet(localStorage, STORAGE.analysisDepth, depth);
    for (const button of $$("[data-depth]", $("#analysisDepthControl"))) {
      const active = button.dataset.depth === depth;
      button.setAttribute("aria-checked", String(active));
      button.classList.toggle("active", active);
    }
    $("#analysisDepthHelp").textContent = DEPTH_HELP[depth] || "";
    scheduleEstimate();
  }

  window.openArticleChallengeDialog = function openArticleChallengeDialog() {
    const list = $("#challengeList");
    const candidates = state.articles.filter((article) => (article.exercise_count || 0) >= 6);
    list.innerHTML = candidates.length
      ? candidates
          .slice(0, 30)
          .map(
            (article) => `
            <button type="button" class="challenge-row" data-challenge-id="${escapeHTML(article.id)}">
              <span>
                <strong>${escapeHTML(articleTitle(article))}</strong>
                <small>${escapeHTML(article.source || "")} · 练习 ${article.exercise_count || 0} 道</small>
              </span>
              <svg><use href="#i-arrow"/></svg>
            </button>`
          )
          .join("")
      : '<p class="jobs-empty">还没有包含至少 6 道选择/填空练习的文章。</p>';
    openDialog($("#articleChallengeDialog"));
  }

  window.openNotebookReview = async function openNotebookReview() {
    try {
      const payload = await requestJSON("/api/notebook/review?limit=60");
      const queue = Array.isArray(payload.queue) ? payload.queue : [];
      if (!queue.length) {
        showToast("今天没有待复习词汇", `还有 ${payload.due_total || 0} 个条目在之后的日期到期。`, "success");
        return;
      }
      state.notebook.reviewing = true;
      renderNotebookReview(queue, payload.due_total);
    } catch (error) {
      showToast("无法读取复习队列", error.message, "error");
    }
  }

  window.renderNotebookReview = function renderNotebookReview(queue, dueTotal) {
    const list = $("#notebookList");
    const item = queue[0];
    if (!item) {
      state.notebook.reviewing = false;
      renderNotebook();
      showToast("今日复习完成", "词汇本已按间隔重复算法更新。", "success");
      void loadDashboard();
      return;
    }
    list.innerHTML = `
      <div class="review-banner">
        <span>今日待复习 <b>${dueTotal}</b> 个 · 本组剩余 <b>${queue.length}</b></span>
        <button class="subtle-button" id="exitNotebookReview" type="button">结束复习</button>
      </div>
      <article class="review-card">
        <span class="section-kicker">REVIEW</span>
        <h3>${escapeHTML(item.term)}</h3>
        <p>${escapeHTML(item.meaning || "")}</p>
        ${item.custom_example ? `<p class="review-example">${escapeHTML(item.custom_example)}</p>` : ""}
        <div class="review-actions">
          <button type="button" data-review-quality="1" class="review-button hard">忘记</button>
          <button type="button" data-review-quality="3" class="review-button mid">困难</button>
          <button type="button" data-review-quality="4" class="review-button ok">良好</button>
          <button type="button" data-review-quality="5" class="review-button easy">轻松</button>
        </div>
      </article>`;
    $("#exitNotebookReview").addEventListener("click", () => {
      state.notebook.reviewing = false;
      renderNotebook();
    });
    $("#notebookList").querySelectorAll("[data-review-quality]").forEach((button) => {
      button.addEventListener("click", async () => {
        await reviewNotebookItem(item.term, Number(button.dataset.reviewQuality));
        if (state.notebook.reviewing) {
          const next = await requestJSON("/api/notebook/review?limit=60");
          renderNotebookReview(next.queue || [], next.due_total || 0);
        }
      });
    });
  }

  window.submitSettings = function submitSettings(event) {
    event.preventDefault();
    void saveSettings();
  }
