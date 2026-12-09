/** Full-text command palette, grouped results, filters, and deep jumps. */
  const SEARCH_GROUP_ORDER = [
    ["articles", "文章"],
    ["paragraphs", "段落"],
    ["vocabulary", "词汇"],
    ["patterns", "句型"],
    ["mistakes", "错题"],
    ["annotations", "批注"],
  ];
  const SEARCH_STATUS_LABELS = {
    unread: "未开始",
    reading: "阅读中",
    completed: "已完成",
  };

  function searchPalette() {
    return state.searchPalette;
  }

  function searchEscapeRegExp(value) {
    return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function highlightSearchText(value, query) {
    const text = String(value || "");
    const tokens = String(query || "").match(/[A-Za-z0-9_]+|[\u3400-\u9fff]+/g) || [];
    if (!tokens.length) return escapeHTML(text);
    const matcher = new RegExp(`(${tokens.map(searchEscapeRegExp).join("|")})`, "gi");
    let output = "";
    let last = 0;
    for (const match of text.matchAll(matcher)) {
      output += escapeHTML(text.slice(last, match.index));
      output += `<mark>${escapeHTML(match[0])}</mark>`;
      last = match.index + match[0].length;
    }
    return output + escapeHTML(text.slice(last));
  }

  function currentSearchParams() {
    const palette = searchPalette();
    const params = new URLSearchParams();
    if (palette.query) params.set("q", palette.query);
    params.set("type", palette.type || "all");
    params.set("limit", "30");
    if (palette.source) params.set("source", palette.source);
    if (palette.year) params.set("year", palette.year);
    if (palette.status) params.set("status", palette.status);
    return params;
  }

  function updateCommandFilterOptions(facets) {
    const source = $("#commandSearchSource");
    const year = $("#commandSearchYear");
    if (!source || !year) return;
    const palette = searchPalette();
    const sources = Array.isArray(facets?.sources) ? facets.sources : [];
    const years = Array.isArray(facets?.years) ? facets.years : [];
    source.innerHTML =
      '<option value="">全部来源</option>' +
      sources
        .map(
          (value) =>
            `<option value="${escapeHTML(value)}">${escapeHTML(value)}</option>`
        )
        .join("");
    year.innerHTML =
      '<option value="">全部年份</option>' +
      years
        .map(
          (value) =>
            `<option value="${escapeHTML(value)}">${escapeHTML(value)}</option>`
        )
        .join("");
    source.value = sources.includes(palette.source) ? palette.source : "";
    year.value = years.includes(palette.year) ? palette.year : "";
    if (!source.value) palette.source = "";
    if (!year.value) palette.year = "";
  }

  function searchResultMeta(result) {
    const pieces = [result.kind_label];
    if (result.source) pieces.push(result.source);
    if (result.year) pieces.push(result.year);
    if (result.kind === "paragraph") pieces.push(`P${Number(result.paragraph_index) + 1}`);
    if (result.reading_status && result.reading_status !== "all") {
      pieces.push(SEARCH_STATUS_LABELS[result.reading_status] || result.reading_status);
    }
    return pieces.filter(Boolean).join(" · ");
  }

  function searchResultMarkup(result, index) {
    return `
      <button class="command-search-result" type="button"
              data-search-result-index="${index}">
        <span class="command-result-marker" data-kind="${escapeHTML(result.kind)}"
              aria-hidden="true">${escapeHTML(result.kind_label.slice(0, 1))}</span>
        <span class="command-result-copy">
          <strong>${highlightSearchText(result.title, searchPalette().query)}</strong>
          <small>${escapeHTML(searchResultMeta(result))}</small>
          ${result.snippet
            ? `<span>${highlightSearchText(result.snippet, searchPalette().query)}</span>`
            : ""}
        </span>
        <svg aria-hidden="true"><use href="#i-arrow"/></svg>
      </button>`;
  }

  window.renderCommandSearchResults = function renderCommandSearchResults() {
    const palette = searchPalette();
    const container = $("#commandSearchResults");
    const empty = $("#commandSearchEmpty");
    const summary = $("#commandPaletteSummary");
    if (!container || !empty || !summary) return;
    if (palette.loading) {
      summary.textContent = "正在搜索本机资料…";
      container.setAttribute("aria-busy", "true");
    } else {
      container.removeAttribute("aria-busy");
      summary.textContent = palette.query
        ? palette.results.length
          ? `找到 ${palette.results.length} 项相关内容`
          : "没有匹配结果"
        : "输入关键词开始搜索";
    }
    if (!palette.query) {
      container.innerHTML = `
        <div class="command-search-intro">
          <span>⌘K</span>
          <div>
            <strong>从整个学习工作台找回内容</strong>
            <p>文章、段落、词汇、句型、错题和批注会一起搜索。</p>
          </div>
        </div>`;
      empty.hidden = true;
      return;
    }
    const resultIndexes = new Map(
      palette.results.map((result, index) => [result.id, index])
    );
    container.innerHTML = SEARCH_GROUP_ORDER.map(([groupKey, label]) => {
      const rows = Array.isArray(palette.groups?.[groupKey]) ? palette.groups[groupKey] : [];
      if (!rows.length) return "";
      return `
        <section class="command-result-group" aria-labelledby="command-group-${groupKey}">
          <header>
            <h3 id="command-group-${groupKey}">${escapeHTML(label)}</h3>
            <span>${rows.length}</span>
          </header>
          ${rows
            .map((row) => searchResultMarkup(row, resultIndexes.get(row.id)))
            .join("")}
        </section>`;
    }).join("");
    empty.hidden = Boolean(palette.results.length) || palette.loading;
  }

  window.runCommandSearch = async function runCommandSearch() {
    const palette = searchPalette();
    const sequence = ++palette.requestSeq;
    palette.loading = true;
    renderCommandSearchResults();
    try {
      const payload = await requestJSON(`/api/search?${currentSearchParams().toString()}`);
      if (sequence !== palette.requestSeq) return;
      palette.results = Array.isArray(payload.results) ? payload.results : [];
      palette.groups = payload.groups || {};
      updateCommandFilterOptions(payload.facets || {});
      palette.loading = false;
      renderCommandSearchResults();
    } catch (error) {
      if (sequence !== palette.requestSeq) return;
      palette.results = [];
      palette.groups = {};
      palette.loading = false;
      renderCommandSearchResults();
      $("#commandPaletteSummary").textContent = `搜索失败：${error.message}`;
      $("#commandSearchEmpty").hidden = false;
    }
  }

  window.renderCommandSuggestions = function renderCommandSuggestions() {
    const palette = searchPalette();
    const wrapper = $("#commandSuggestions");
    const list = $("#commandSuggestionList");
    if (!wrapper || !list) return;
    wrapper.hidden = !palette.suggestions.length || !palette.query;
    list.innerHTML = palette.suggestions
      .map(
        (suggestion) => `
          <button type="button" data-search-suggestion="${escapeHTML(suggestion.text)}">
            <span>${highlightSearchText(suggestion.text, palette.query)}</span>
            <small>${escapeHTML(suggestion.kind_label)}</small>
          </button>`
      )
      .join("");
  }

  window.runCommandSuggest = async function runCommandSuggest() {
    const palette = searchPalette();
    const sequence = ++palette.suggestSeq;
    if (palette.query.length < 2) {
      palette.suggestions = [];
      renderCommandSuggestions();
      return;
    }
    try {
      const payload = await requestJSON(
        `/api/search/suggest?q=${encodeURIComponent(palette.query)}&limit=8`
      );
      if (sequence !== palette.suggestSeq) return;
      palette.suggestions = Array.isArray(payload.suggestions)
        ? payload.suggestions
        : [];
      renderCommandSuggestions();
    } catch (_) {
      if (sequence !== palette.suggestSeq) return;
      palette.suggestions = [];
      renderCommandSuggestions();
    }
  }

  function scheduleCommandSearch() {
    const palette = searchPalette();
    window.clearTimeout(palette.searchTimer);
    window.clearTimeout(palette.suggestTimer);
    palette.searchTimer = window.setTimeout(() => void runCommandSearch(), 170);
    palette.suggestTimer = window.setTimeout(() => void runCommandSuggest(), 130);
  }

  function focusFirstSearchResult() {
    const first = $("#commandSearchResults [data-search-result-index]");
    if (first) first.focus({ preventScroll: true });
  }

  function searchResultByIndex(index) {
    return searchPalette().results[Number(index)] || null;
  }

  function sendParagraphFocus(paragraphIndex, term = "") {
    const frame = $("#studyFrame");
    if (!frame?.contentWindow || !state.activeArticle) return;
    const send = () => {
      frame.contentWindow?.postMessage(
        {
          type: "periodical-focus-paragraph",
          paragraph_index: Math.max(0, Number(paragraphIndex) || 0),
          term,
        },
        window.location.origin
      );
    };
    window.setTimeout(send, 120);
    window.setTimeout(send, 560);
  }
  window.focusStudyParagraph = sendParagraphFocus;

  function selectSearchArticle(result) {
    const article = state.articles.find(
      (item) =>
        item.id === result.article_uid ||
        item.article_uid === result.article_uid
    );
    if (!article) return null;
    selectArticle(article.id);
    return article;
  }

  window.focusSearchResult = function focusSearchResult(index) {
    const result = searchResultByIndex(index);
    if (!result) return;
    closeDialog($("#commandPaletteDialog"));
    if (result.kind === "vocabulary" && result.route === "#/notebook") {
      void focusNotebookTerm(result.target_id, result);
      return;
    }
    if (result.kind === "pattern" && result.route === "#/patterns") {
      void focusPattern(result.target_id);
      return;
    }
    const article = result.article_uid ? selectSearchArticle(result) : null;
    if (result.kind === "annotation" && article) {
      window.setTimeout(() => void focusAnnotation(result.target_id), 420);
      return;
    }
    if (article) {
      const paragraphIndex =
        Number.isInteger(Number(result.paragraph_index))
          ? Number(result.paragraph_index)
          : 0;
      sendParagraphFocus(
        paragraphIndex,
        result.kind === "vocabulary" ? result.target_id : ""
      );
      return;
    }
    if (result.kind === "mistake") {
      showAssessmentView();
    } else if (result.kind === "vocabulary") {
      showNotebookView();
    } else if (result.kind === "pattern") {
      showPatternsView();
    }
  }

  window.clearCommandSearchFilters = function clearCommandSearchFilters() {
    const palette = searchPalette();
    palette.type = "all";
    palette.source = "";
    palette.year = "";
    palette.status = "";
    $("#commandSearchType").value = "all";
    $("#commandSearchSource").value = "";
    $("#commandSearchYear").value = "";
    $("#commandSearchStatus").value = "";
    void runCommandSearch();
  }

  async function rebuildSearchIndexFromPalette() {
    const buttons = [$("#rebuildSearchIndex"), $("#emptyRebuildSearchIndex")].filter(Boolean);
    buttons.forEach((button) => {
      button.disabled = true;
    });
    const summary = $("#commandPaletteSummary");
    summary.textContent = "正在重建本机全文索引…";
    try {
      await requestJSON("/api/search/rebuild", {
        method: "POST",
        body: JSON.stringify({}),
      });
      await runCommandSearch();
      showToast("搜索索引已重建", "文章内容没有被修改。", "success", 3200);
    } catch (error) {
      summary.textContent = `索引重建失败：${error.message}`;
      showToast("索引重建失败", error.message, "error");
    } finally {
      buttons.forEach((button) => {
        button.disabled = false;
      });
    }
  }

  window.openCommandPalette = function openCommandPalette() {
    const dialog = $("#commandPaletteDialog");
    if (!dialog) return;
    openDialog(dialog);
    const input = $("#commandPaletteInput");
    if (input) {
      input.value = searchPalette().query;
      window.requestAnimationFrame(() => input.focus({ preventScroll: true }));
    }
    void runCommandSearch();
  }

  window.closeCommandPalette = function closeCommandPalette() {
    closeDialog($("#commandPaletteDialog"));
  }

  $("#openCommandPalette")?.addEventListener("click", openCommandPalette);
  $("#closeCommandPalette")?.addEventListener("click", closeCommandPalette);
  $("#commandPaletteInput")?.addEventListener("input", (event) => {
    searchPalette().query = String(event.target.value || "").trim();
    scheduleCommandSearch();
  });
  $("#commandPaletteInput")?.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusFirstSearchResult();
    } else if (event.key === "Enter" && !event.isComposing) {
      if (searchPalette().results.length) {
        event.preventDefault();
        focusSearchResult(0);
      }
    }
  });
  for (const id of ["commandSearchType", "commandSearchSource", "commandSearchYear", "commandSearchStatus"]) {
    $(`#${id}`)?.addEventListener("change", () => {
      const palette = searchPalette();
      palette.type = $("#commandSearchType").value;
      palette.source = $("#commandSearchSource").value;
      palette.year = $("#commandSearchYear").value;
      palette.status = $("#commandSearchStatus").value;
      void runCommandSearch();
    });
  }
  $("#commandSuggestionList")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-search-suggestion]");
    if (!button) return;
    const input = $("#commandPaletteInput");
    searchPalette().query = button.dataset.searchSuggestion || "";
    input.value = searchPalette().query;
    input.focus({ preventScroll: true });
    void runCommandSearch();
    void runCommandSuggest();
  });
  $("#commandSearchResults")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-search-result-index]");
    if (button) focusSearchResult(button.dataset.searchResultIndex);
  });
  $("#clearCommandFilters")?.addEventListener("click", clearCommandSearchFilters);
  $("#emptyClearCommandFilters")?.addEventListener("click", clearCommandSearchFilters);
  $("#rebuildSearchIndex")?.addEventListener("click", rebuildSearchIndexFromPalette);
  $("#emptyRebuildSearchIndex")?.addEventListener("click", rebuildSearchIndexFromPalette);
  document.addEventListener("keydown", (event) => {
    const key = String(event.key || "").toLowerCase();
    if ((event.metaKey || event.ctrlKey) && key === "k") {
      event.preventDefault();
      const dialog = $("#commandPaletteDialog");
      if (dialog?.open) closeCommandPalette();
      else openCommandPalette();
    }
  });
  window.installRovingKeyboardNavigation(
    $("#commandSearchResults"),
    "[data-search-result-index]"
  );
