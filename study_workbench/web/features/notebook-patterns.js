/** Notebook review and pattern practice. */
  window.showNotebookView = function showNotebookView({ updateHistory = true } = {}) {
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
    void loadNotebook();
  }

  window.focusNotebookTerm = async function focusNotebookTerm(term, searchResult = null) {
    state.notebook.query = String(term || "");
    $("#notebookSearch").value = state.notebook.query;
    showNotebookView();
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

  window.loadNotebook = async function loadNotebook() {
    try {
      const payload = await requestJSON("/api/notebook/items");
      state.notebook.items = Array.isArray(payload.items) ? payload.items : [];
      state.notebook.summary = payload.summary || {};
      renderNotebook();
    } catch (error) {
      showToast("无法读取词汇本", error.message, "error");
    }
  }

  window.notebookFiltered = function notebookFiltered() {
    const query = state.notebook.query.trim().toLowerCase();
    return state.notebook.items.filter((item) => {
      if (state.notebook.tier !== "all" && item.tier !== state.notebook.tier) return false;
      const due = item.srs && item.srs.next_review_at && item.srs.next_review_at <= new Date().toISOString() && !item.mastered;
      if (state.notebook.status === "due" && !due) return false;
      if (state.notebook.status === "mastered" && !item.mastered) return false;
      if (query) {
        const haystack = [item.term, item.meaning, item.pos, item.notes, item.custom_example]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }

  window.renderNotebook = function renderNotebook() {
    if (state.notebook.reviewing) return;
    const summary = state.notebook.summary || {};
    $("#notebookSummary").innerHTML = `
      <div><span>收藏词汇</span><strong>${summary.items || 0}</strong></div>
      <div><span>已掌握</span><strong>${summary.mastered || 0}</strong></div>
      <div><span>今日待复习</span><strong>${summary.due_today || 0}</strong></div>
      <div><span>收藏句型</span><strong>${summary.patterns || 0}</strong></div>`;
    const items = notebookFiltered();
    const list = $("#notebookList");
    list.innerHTML = items
      .map((item) => {
        const expanded = state.notebook.expanded === item.lemma;
        const due = item.srs?.next_review_at && item.srs.next_review_at <= new Date().toISOString() && !item.mastered;
        const contexts = item.contexts || [];
        return `
          <article class="notebook-item ${item.mastered ? "mastered" : ""} ${due ? "due" : ""}">
            <header>
              ${state.notebook.selectionMode
                ? `<input type="checkbox" class="notebook-select-check" data-notebook-select="${escapeHTML(item.lemma)}" ${state.notebook.selected.has(item.lemma) ? "checked" : ""} aria-label="选择 ${escapeHTML(item.term)}">`
                : ""}
              <div class="notebook-term">
                <strong>${escapeHTML(item.term)}</strong>
                <small>${escapeHTML(item.pos || "")}${item.phonetic ? ` · ${escapeHTML(item.phonetic)}` : ""}</small>
              </div>
              <div class="notebook-tags">
                <span class="tag tier-${escapeHTML(item.tier || "must_master")}">${escapeHTML(item.tier || "must_master")}</span>
                ${item.mastered ? '<span class="tag mastered-tag">已掌握</span>' : ""}
                ${due ? '<span class="tag due-tag">待复习</span>' : ""}
              </div>
              <button class="subtle-button" type="button" data-notebook-toggle="${escapeHTML(item.lemma)}">${expanded ? "收起" : "管理"}</button>
            </header>
            <p class="notebook-meaning">${escapeHTML(item.meaning || "（暂无释义）")}</p>
            ${contexts.length ? `<p class="notebook-contexts">出现于 ${contexts.length} 处语境：${escapeHTML(contexts.slice(0, 2).map((context) => context.article_title || context.article_id).join("、"))}${contexts.length > 2 ? " 等" : ""}</p>` : ""}
            ${expanded ? `
              <div class="notebook-editor">
                <label class="field"><span>笔记</span><textarea data-notebook-field="notes" data-term="${escapeHTML(item.term)}" rows="2">${escapeHTML(item.notes || "")}</textarea></label>
                <label class="field"><span>自定义例句</span><textarea data-notebook-field="custom_example" data-term="${escapeHTML(item.term)}" rows="2">${escapeHTML(item.custom_example || "")}</textarea></label>
                <div class="notebook-editor-actions">
                  <label class="inline-check compact-check">
                    <input type="checkbox" data-notebook-mastered="${escapeHTML(item.term)}" ${item.mastered ? "checked" : ""}>
                    <span><strong>已掌握</strong></span>
                  </label>
                  <div class="srs-info">间隔 ${item.srs?.interval_days ?? 0} 天 · 熟练度 ${item.srs?.ease ?? "—"}</div>
                  <button class="danger-text" type="button" data-notebook-remove="${escapeHTML(item.term)}">移除</button>
                </div>
              </div>` : ""}
          </article>`;
      })
      .join("");
    $("#notebookEmpty").hidden = items.length > 0;
    renderNotebookSelectionBar();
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

  window.renderPatterns = function renderPatterns() {
    const grid = $("#patternGrid");
    grid.innerHTML = state.patterns
      .map((pattern) => {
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
              <span class="tag ${pattern.mastered ? "mastered-tag" : ""}">${pattern.mastered ? "已掌握" : `复习 ${pattern.reviews || 0} 次`}</span>
              <button class="danger-text" type="button" data-pattern-remove="${escapeHTML(pattern.id)}">移除</button>
            </header>
            ${pattern.source_sentence ? `<p class="pattern-source">原文：${escapeHTML(pattern.source_sentence)}</p>` : ""}
            ${pattern.usage ? `<p class="pattern-usage">${escapeHTML(pattern.usage)}</p>` : ""}
            ${pattern.notes ? `<p class="pattern-notes">${escapeHTML(pattern.notes)}</p>` : ""}
            <div class="pattern-practice">
              <span class="section-kicker">SLOT PRACTICE</span>
              ${slotInputs}
              <div class="pattern-speech-row">
                <span>跟读原句（设备本地发音，不录制、不上传）</span>
                <select data-pattern-rate="${escapeHTML(pattern.id)}" aria-label="跟读语速">
                  <option value="0.75">0.75×</option>
                  <option value="1" selected>1×</option>
                  <option value="1.25">1.25×</option>
                </select>
                <button class="subtle-button" type="button" data-pattern-speak="${escapeHTML(pattern.id)}">播放原句</button>
              </div>
              <div class="pattern-practice-actions">
                ${pattern.mastered
                  ? `<button class="secondary-button" type="button" data-pattern-unmaster="${escapeHTML(pattern.id)}">取消掌握</button>`
                  : `<button class="secondary-button" type="button" data-pattern-easy="${escapeHTML(pattern.id)}">标记已掌握</button>`}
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

  window.speakPattern = function speakPattern(patternId) {
    const pattern = state.patterns.find((item) => item.id === patternId);
    if (!pattern || !("speechSynthesis" in window)) {
      showToast("无法播放", "当前浏览器不支持本地语音合成。", "error");
      return;
    }
    const rateSelect = $(`[data-pattern-rate="${CSS.escape(patternId)}"]`);
    const rate = Math.max(0.5, Math.min(2, Number(rateSelect?.value || 1)));
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(
      pattern.source_sentence || pattern.pattern
    );
    utterance.lang = "en-US";
    utterance.rate = rate;
    window.speechSynthesis.speak(utterance);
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

  window.markPatternMastered = async function markPatternMastered(patternId) {
    try {
      await requestJSON("/api/notebook/patterns/review", {
        method: "POST",
        body: JSON.stringify({ id: patternId, quality: 4 }),
      });
      await loadPatterns();
      void loadDashboard();
    } catch (error) {
      showToast("记录失败", error.message, "error");
    }
  }

  window.unmarkPatternMastered = async function unmarkPatternMastered(patternId) {
    try {
      await requestJSON("/api/notebook/patterns/review", {
        method: "POST",
        body: JSON.stringify({ id: patternId, quality: 1 }),
      });
      await loadPatterns();
      void loadDashboard();
    } catch (error) {
      showToast("记录失败", error.message, "error");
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
