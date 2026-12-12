/** Library, management, study shell, and article navigation. */
  window.closeMobileSidebar = function closeMobileSidebar() {
    document.body.classList.remove("sidebar-open");
    syncSidebarControls();
  }

  window.setSidebarCollapsed = function setSidebarCollapsed(collapsed, { persist = true, moveFocus = false } = {}) {
    const next = Boolean(collapsed);
    if (window.innerWidth <= 820) {
      document.body.classList.toggle("sidebar-open", !next);
      syncSidebarControls();
      if (moveFocus) {
        window.requestAnimationFrame(() => {
          const target = next
            ? $("#openSidebar")
            : $("[data-close-sidebar]", $("#librarySidebar"));
          target?.focus({ preventScroll: true });
        });
      }
      return;
    }
    applySidebarLayout(
      {
        width: state.sidebarLayout.width,
        recentHeight: state.sidebarLayout.recentHeight,
        collapsed: next,
      },
      { persist }
    );
    if (moveFocus) {
      window.requestAnimationFrame(() => {
        const target = next ? $("#openSidebar") : $("#collapseSidebar");
        target?.focus({ preventScroll: true });
      });
    }
  }

  window.modelDisplayName = function modelDisplayName(model) {
    return model?.name || model?.model || "未命名模型";
  }

  window.renderModelSelectors = function renderModelSelectors() {
    const quick = $("#quickModelSwitch");
    const analysis = $("#analysisModelSelect");
    for (const select of [quick, analysis]) {
      if (!select) continue;
      select.innerHTML = "";
      if (!state.models.length) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "暂无模型";
        select.appendChild(option);
        select.disabled = true;
        continue;
      }
      select.disabled = false;
      for (const model of state.models) {
        const option = document.createElement("option");
        option.value = model.id;
        option.textContent = modelDisplayName(model);
        select.appendChild(option);
      }
      select.value = state.selectedModelId;
    }
  }

  window.renderModelProfileList = function renderModelProfileList() {
    const list = $("#modelProfileList");
    if (!state.models.length) {
      list.innerHTML = `
        <div class="model-profile-empty" role="listitem">
          <strong>还没有模型配置</strong>
          <span>从第 1 步开始填写连接信息，再设置费率和调用优先级。</span>
        </div>`;
      return;
    }
    list.innerHTML = state.models
      .map((model, index) => {
        const ready = Boolean(
          model.baseUrl &&
            model.model &&
            (model.apiKey ||
              (model.apiKeyStorage === "keychain" && model.keychainAccount))
        );
        const price =
          model.inputPrice || model.outputPrice
            ? `${model.currency || "USD"} ${Number(model.inputPrice || 0).toFixed(4)} / ${Number(model.outputPrice || 0).toFixed(4)}`
            : "费率未设置";
        return `
        <article class="model-profile-card ${index === 0 ? "is-primary" : ""} ${
          model.id === state.editingModelId ? "active" : ""
        }"
             role="listitem" draggable="true" data-model-index="${index}" data-model-id="${escapeHTML(model.id)}">
          <span class="model-priority-column" aria-hidden="true">
            <b>${String(index + 1).padStart(2, "0")}</b>
            <span class="model-drag-handle" title="拖动调整调用优先级">
              <svg><use href="#i-grip"/></svg>
            </span>
          </span>
          <button type="button" class="model-profile-main" data-edit-model="${escapeHTML(model.id)}"
                  aria-label="编辑模型 ${escapeHTML(modelDisplayName(model))}">
            <span class="model-profile-mark ${ready ? "is-ready" : ""}"></span>
            <span class="model-profile-copy">
              <span class="model-profile-title-row">
                <strong>${escapeHTML(modelDisplayName(model))}</strong>
                <em>${index === 0 ? "主模型" : `第 ${index + 1} 优先级`}</em>
              </span>
              <small>${escapeHTML(model.model || "未填写模型名称")} · ${
                model.apiMode === "responses" ? "Responses" : "Chat"
              } · ${escapeHTML(price)}</small>
            </span>
          </button>
          <span class="model-card-actions">
            ${
              index === 0
                ? '<span class="model-current-badge">当前主模型</span>'
                : `<button type="button" class="model-set-current" data-set-current="${escapeHTML(model.id)}">设为主模型</button>`
            }
            <span class="model-order-actions" aria-label="调整优先级">
              <button type="button" class="model-mini-action" data-move-model="${escapeHTML(model.id)}"
                      data-move-direction="up" ${index === 0 ? "disabled" : ""} aria-label="提高 ${escapeHTML(modelDisplayName(model))} 的优先级" title="提高优先级">
                <svg><use href="#i-chevron-up"/></svg>
              </button>
              <button type="button" class="model-mini-action" data-move-model="${escapeHTML(model.id)}"
                      data-move-direction="down" ${index === state.models.length - 1 ? "disabled" : ""} aria-label="降低 ${escapeHTML(modelDisplayName(model))} 的优先级" title="降低优先级">
                <svg><use href="#i-chevron-down"/></svg>
              </button>
            </span>
          </span>
        </article>`;
      })
      .join("");
  }

  window.formatTokenLimit = function formatTokenLimit(value) {
    const number = Math.max(0, Number(value) || 0);
    if (number >= 1_000_000) {
      const millions = number / 1_000_000;
      return `${Number.isInteger(millions) ? millions : millions.toFixed(1)}M`;
    }
    if (number >= 1000) {
      const thousands = number / 1000;
      return `${Number.isInteger(thousands) ? thousands : thousands.toFixed(1)}K`;
    }
    return String(number);
  }

  window.updateApiUI = function updateApiUI() {
    const ready = apiReady();
    const current = state.config;
    renderModelSelectors();
    $("#apiChip").classList.toggle("ready", ready);
    $("#apiChipText").textContent = "设置";
    $("#sidebarApiStatus").textContent = ready
      ? `${modelDisplayName(current)} · ${current.apiMode === "responses" ? "Responses" : "Chat"}`
      : "尚未配置";
    $("#analysisApiWarning").hidden = ready;
    $("#analysisApiDot").classList.toggle("ready", ready);
    $("#analysisModelName").textContent = ready ? modelDisplayName(current) : "尚未配置模型";
    $("#analysisApiLabel").textContent = ready
      ? `${current.apiMode === "responses" ? "Responses API" : "Chat Completions"} · ${current.baseUrl}`
      : "API 设置";
    const limits = $("#analysisModelLimits");
    if (limits) {
      const maxTokens = Number(current.maxTokens) || DEFAULT_CONFIG.maxTokens;
      const contextWindow = Number(current.contextWindow) || DEFAULT_CONFIG.contextWindow;
      limits.textContent = ready
        ? `上下文 ${formatTokenLimit(contextWindow)} tokens · 单次输出上限 ${formatTokenLimit(maxTokens)} tokens`
        : "配置模型后可在这里查看上下文与输出上限。";
      limits.classList.toggle("is-warning", ready && maxTokens < 32000);
    }
    renderModelChainPreviews();
    scheduleEstimate();
  }

  window.renderModelChainPreviews = function renderModelChainPreviews() {
    const chain = orderedModelChain().slice(0, Math.max(1, state.route.fallbackLimit + 1));
    const markup = chain.length
      ? chain
          .map(
            (model, index) => `
              <span class="chain-pill ${index === 0 ? "primary" : ""}">
                <b>${index === 0 ? "主" : `备${index}`}</b>
                ${escapeHTML(modelDisplayName(model))}
              </span>`
          )
          .join('<span class="chain-arrow">→</span>')
      : '<span class="chain-empty">还没有完整的模型链</span>';
    for (const id of ["analysisModelChain", "batchModelChain", "settingsModelChain"]) {
      const element = $(`#${id}`);
      if (element) element.innerHTML = markup;
    }
  }

  window.renderAppConfig = function renderAppConfig() {
    const config = state.appConfig;
    if (!config) return;
    if (!config.skill_available) {
      showToast(
        "精读引擎不可用",
        "项目内置精读渲染器不完整，请重新下载完整项目。",
        "error",
        7000
      );
    }
  }

  window.syncStats = function syncStats() {
    const stats = state.stats || {};
    $("#statArticles").textContent = formatNumber(stats.article_count);
    $("#statParagraphs").textContent = formatNumber(stats.paragraph_count);
    $("#statVocab").textContent = formatNumber(stats.vocab_count);
    $("#statExercises").textContent = formatNumber(stats.exercise_count);
    $("#heroStudyCount").textContent = `${formatNumber(stats.article_count)} 篇`;
  }

  window.updateSourceOptions = function updateSourceOptions() {
    const select = $("#managementSourceFilter");
    if (!select) return;
    const current = state.source;
    const publishers = [...new Set(state.articles.map(publisherOf).filter(Boolean))].sort((a, b) =>
      a.localeCompare(b, "zh-CN")
    );
    select.innerHTML = '<option value="all">全部来源</option>';
    for (const publisher of publishers) {
      const option = document.createElement("option");
      option.value = publisher;
      option.textContent = publisher;
      select.appendChild(option);
    }
    if (current !== "all" && !publishers.includes(current)) state.source = "all";
    select.value = state.source;
  }

  window.filteredArticles = function filteredArticles() {
    const query = state.query.trim().toLowerCase();
    const articles = state.articles.filter((article) => {
      if (state.source !== "all" && publisherOf(article) !== state.source) return false;
      const progress = progressSummary(article).overall;
      if (state.readingStatus === "favorites" && !isFavorite(article.id)) return false;
      if (state.readingStatus === "reading" && (progress <= 0 || progress >= 100)) return false;
      if (state.readingStatus === "unread" && progress > 0) return false;
      if (state.readingStatus === "completed" && progress < 100) return false;
      if (!query) return true;
      return [article.title, article.title_en, article.title_cn, article.category, article.source, article.publisher]
        .join(" ")
        .toLowerCase()
        .includes(query);
    });
    if (state.articleSort === "title") {
      return articles.sort((left, right) => articleTitle(left).localeCompare(articleTitle(right), "zh-CN"));
    }
    if (state.articleSort === "updated") {
      return articles.sort((left, right) =>
        String(right.modified_at || "").localeCompare(String(left.modified_at || ""))
      );
    }
    if (state.articleSort === "progress") {
      return articles.sort(
        (left, right) =>
          progressSummary(right).overall - progressSummary(left).overall ||
          articleTitle(left).localeCompare(articleTitle(right), "zh-CN")
      );
    }
    return articles.sort((left, right) => {
      const leftTime = new Date(progressSummary(left).lastStudiedAt || left.modified_at || 0).getTime();
      const rightTime = new Date(progressSummary(right).lastStudiedAt || right.modified_at || 0).getTime();
      return rightTime - leftTime;
    });
  }

  window.libraryEmptyMarkup = function libraryEmptyMarkup() {
    return `
      <div class="library-empty">
        <span class="empty-illus illus-library illus-on-dark" aria-hidden="true"></span>
        <strong>文章库还是空的</strong>
        <p>粘贴一篇英文，或导入已有精读 JSON。</p>
      </div>`;
  }

  window.renderLibrary = function renderLibrary() {
    const list = $("#articleList");
    $("#libraryCount").textContent = String(state.articles.length);
    $("#favoriteCount").textContent = String(state.favorites.size);
    const articles = [...state.articles]
      .sort((left, right) => {
        const leftTime = new Date(progressSummary(left).lastStudiedAt || left.modified_at || 0).getTime();
        const rightTime = new Date(progressSummary(right).lastStudiedAt || right.modified_at || 0).getTime();
        return rightTime - leftTime || articleTitle(left).localeCompare(articleTitle(right), "zh-CN");
      })
      .slice(0, 6);
    if (!articles.length) {
      list.innerHTML = libraryEmptyMarkup();
      return;
    }
    list.innerHTML = articles
      .map((article) => {
        const progress = progressSummary(article);
        const progressLabel =
          progress.overall >= 100 ? "已完成" : progress.overall > 0 ? "阅读中" : "未开始";
        return `
        <button type="button" class="article-item ${article.id === state.activeId ? "active" : ""}"
                data-article-id="${escapeHTML(article.id)}"
                title="${escapeHTML(article.title_en || article.title_cn || "")}">
          <span class="article-item-dot"></span>
          <span class="article-item-copy">
            <span class="article-item-title-row">
              <span class="article-item-title">${escapeHTML(articleTitle(article))}</span>
              ${isFavorite(article.id) ? '<svg class="sidebar-favorite" aria-hidden="true"><use href="#i-star-fill"/></svg>' : ""}
            </span>
            <span class="article-item-meta">
              <span class="article-item-source">${escapeHTML(publisherOf(article))}</span>
              <span class="article-difficulty-badge" title="文章难度与你的水平相比">${difficultyBadgeMarkup(article)}</span>
              <span><i></i>${formatNumber(article.exercise_count)} 练习</span>
            </span>
            <span class="article-item-progress">
              <span class="article-progress-track"><i style="width:${progress.overall}%"></i></span>
              <small>${progressLabel} · ${progress.practice}/${progress.exerciseTotal} 练习${progress.reading ? ` · 正文 ${progress.reading}%` : ""}</small>
            </span>
          </span>
        </button>`;
      })
      .join("");
    const active = $(".article-item.active", list);
    if (active) active.scrollIntoView({ block: "nearest" });
  }

  window.managementCardMarkup = function managementCardMarkup(article) {
    const progress = progressSummary(article);
    const selected = state.selectedArticleIds.has(article.id);
    const favorite = isFavorite(article.id);
    const status =
      progress.overall >= 100 ? "已完成" : progress.overall > 0 ? "阅读中" : "未开始";
    return `
      <article class="management-card ${selected ? "selected" : ""}" data-management-card="${escapeHTML(article.id)}">
        <header>
          <label class="management-check" title="选择文章">
            <input type="checkbox" data-select-article="${escapeHTML(article.id)}" ${selected ? "checked" : ""}>
            <span></span>
          </label>
          <span class="management-status ${progress.overall >= 100 ? "completed" : progress.overall > 0 ? "reading" : "unread"}">${status}</span>
          <span class="management-depth depth-${escapeHTML(article.analysis_depth || "standard")}">${escapeHTML(depthLabel(article.analysis_depth))}</span>
          <span class="management-difficulty" title="文章难度与你的水平相比">${difficultyBadgeMarkup(article)}</span>
          <button type="button" class="management-favorite ${favorite ? "active" : ""}"
                  data-favorite-article="${escapeHTML(article.id)}"
                  aria-label="${favorite ? "取消收藏" : "收藏文章"}"
                  aria-pressed="${favorite}"
                  title="${favorite ? "取消收藏" : "收藏文章"}">
            <svg aria-hidden="true"><use href="#i-star${favorite ? "-fill" : ""}"/></svg>
          </button>
        </header>
        <button type="button" class="management-title-button" data-open-management-article="${escapeHTML(article.id)}">
          <h3>${escapeHTML(articleTitle(article))}</h3>
          <p>${escapeHTML(publisherOf(article))}${article.category ? ` · ${escapeHTML(article.category)}` : ""}</p>
        </button>
        <div class="management-progress">
          <span><i style="width:${progress.overall}%"></i></span>
          <strong>${progress.overall}%</strong>
        </div>
        <dl class="management-facts">
          <div><dt>段落</dt><dd>${formatNumber(article.paragraph_count)}</dd></div>
          <div><dt>词汇</dt><dd>${formatNumber(article.vocab_count)}</dd></div>
          <div><dt>练习</dt><dd>${formatNumber(article.exercise_count)}</dd></div>
        </dl>
        <div class="management-reading-detail">
          <span>正文 ${progress.reading}%</span>
          <span>练习 ${progress.practice}/${progress.exerciseTotal}</span>
          <span>${escapeHTML(formatDate(progress.lastStudiedAt || article.modified_at))}</span>
        </div>
      </article>`;
  }

  window.managementPageNumbers = function managementPageNumbers(totalPages) {
    if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index + 1);
    const values = new Set([1, totalPages, state.managementPage - 1, state.managementPage, state.managementPage + 1]);
    return Array.from(values)
      .filter((page) => page >= 1 && page <= totalPages)
      .sort((left, right) => left - right);
  }

  window.renderManagementPagination = function renderManagementPagination(totalPages, resultCount) {
    const container = $("#libraryPagination");
    if (!resultCount) {
      container.innerHTML = "";
      return;
    }
    const pageButtons = managementPageNumbers(totalPages);
    const parts = [];
    let previous = 0;
    for (const page of pageButtons) {
      if (previous && page - previous > 1) parts.push('<span class="pagination-ellipsis">…</span>');
      parts.push(
        `<button type="button" class="${page === state.managementPage ? "active" : ""}" data-management-page="${page}">${page}</button>`
      );
      previous = page;
    }
    container.innerHTML = `
      <span>第 ${state.managementPage} / ${totalPages} 页 · 共 ${formatNumber(resultCount)} 篇</span>
      <div>
        <button type="button" data-management-page="${state.managementPage - 1}" ${state.managementPage <= 1 ? "disabled" : ""} aria-label="上一页">上一页</button>
        ${parts.join("")}
        <button type="button" data-management-page="${state.managementPage + 1}" ${state.managementPage >= totalPages ? "disabled" : ""} aria-label="下一页">下一页</button>
      </div>`;
  }

  window.updateBulkToolbar = function updateBulkToolbar(pageArticles = []) {
    const selectedCount = state.selectedArticleIds.size;
    $("#bulkSelectionCount").textContent = selectedCount ? `已选择 ${selectedCount} 篇` : "未选择文章";
    for (const id of ["#bulkFavorite", "#bulkUnfavorite", "#bulkExport", "#bulkDelete"]) {
      $(id).disabled = selectedCount === 0;
    }
    const pageSelected = pageArticles.filter((article) => state.selectedArticleIds.has(article.id)).length;
    const selectPage = $("#selectPageArticles");
    selectPage.checked = pageArticles.length > 0 && pageSelected === pageArticles.length;
    selectPage.indeterminate = pageSelected > 0 && pageSelected < pageArticles.length;
  }

  window.renderManagement = function renderManagement() {
    if (!$("#managementGrid")) return;
    const availableIds = new Set(state.articles.map((article) => article.id));
    for (const id of state.selectedArticleIds) {
      if (!availableIds.has(id)) state.selectedArticleIds.delete(id);
    }
    const filtered = filteredArticles();
    const pageSize = state.managementPageSize;
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    state.managementPage = Math.max(1, Math.min(totalPages, state.managementPage));
    const start = (state.managementPage - 1) * pageSize;
    const pageArticles = filtered.slice(start, start + pageSize);
    const allFavorites = state.articles.filter((article) => isFavorite(article.id)).length;
    const readingCount = state.articles.filter((article) => {
      const progress = progressSummary(article).overall;
      return progress > 0 && progress < 100;
    }).length;
    const completedCount = state.articles.filter((article) => progressSummary(article).overall >= 100).length;
    $("#managementTotalCount").textContent = formatNumber(state.articles.length);
    $("#managementReadingCount").textContent = formatNumber(readingCount);
    $("#managementCompletedCount").textContent = formatNumber(completedCount);
    $("#managementFavoriteCount").textContent = formatNumber(allFavorites);
    $("#managementGrid").innerHTML = pageArticles.map(managementCardMarkup).join("");
    $("#managementEmpty").hidden = filtered.length > 0;
    if (!filtered.length) {
      $("#managementGrid").innerHTML = "";
    }
    updateBulkToolbar(pageArticles);
    renderManagementPagination(totalPages, filtered.length);
    syncLibraryOverview();
  }

  /** Keep the four overview cards in sync with the active status filter. */
  window.syncLibraryOverview = function syncLibraryOverview() {
    for (const card of $$(".library-overview [data-overview-filter]")) {
      const active = card.dataset.overviewFilter === state.readingStatus;
      card.classList.toggle("is-active", active);
      card.setAttribute("aria-pressed", String(active));
    }
  }

  window.selectedArticles = function selectedArticles() {
    return state.articles.filter((article) => state.selectedArticleIds.has(article.id));
  }

  window.downloadTextFile = function downloadTextFile(filename, content, mimeType = "text/plain;charset=utf-8") {
    const blob = new Blob(["\ufeff" + content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  }

  window.bulkSetFavorite = function bulkSetFavorite(force) {
    for (const article of selectedArticles()) {
      if (force) state.favorites.add(article.id);
      else state.favorites.delete(article.id);
    }
    persistFavorites();
    renderFavoriteUI();
    renderLibrary();
    renderManagement();
  }

  window.exportManagementManifest = function exportManagementManifest() {
    const articles = selectedArticles();
    if (!articles.length) return;
    const header = ["title", "title_en", "source", "category", "progress", "reading", "practice", "vocab", "favorite", "relative_path"];
    const lines = [
      header.join("\t"),
      ...articles.map((article) => {
        const progress = progressSummary(article);
        return [
          articleTitle(article),
          article.title_en || "",
          article.source || "",
          article.category || "",
          `${progress.overall}%`,
          `${progress.reading}%`,
          `${progress.practice}/${progress.exerciseTotal}`,
          `${progress.vocab}/${progress.vocabTotal}`,
          isFavorite(article.id) ? "yes" : "no",
          article.relative_path || "",
        ]
          .map((value) => String(value ?? "").replace(/[\t\r\n]+/g, " "))
          .join("\t");
      }),
    ];
    downloadTextFile(
      `periodical-library-${new Date().toISOString().slice(0, 10)}.tsv`,
      lines.join("\n"),
      "text/tab-separated-values;charset=utf-8"
    );
    showToast("文章清单已导出", `${articles.length} 篇文章的元数据已保存为 TSV。`, "success");
  }

  window.bulkDeleteSelected = async function bulkDeleteSelected() {
    const articles = selectedArticles();
    if (!articles.length) return;
    if (!window.confirm(`将 ${articles.length} 篇文章移入回收区？\n\n文件仍可从 data/trash 恢复。`)) return;
    const failures = [];
    let deleted = 0;
    for (const article of articles) {
      try {
        await requestJSON(`/api/articles/${encodeURIComponent(article.id)}`, { method: "DELETE" });
        state.favorites.delete(article.id);
        state.selectedArticleIds.delete(article.id);
        deleted += 1;
      } catch (error) {
        failures.push(`${articleTitle(article)}: ${error.message}`);
      }
    }
    persistFavorites();
    await loadArticles();
    showLibraryManager({ updateHistory: false });
    showToast(
      failures.length ? "部分文章未移除" : "文章已移入回收区",
      failures.length ? `${deleted} 篇成功；${failures[0]}` : `${deleted} 篇文章可从 data/trash 恢复。`,
      failures.length ? "error" : "success"
    );
  }

  window.renderRecent = function renderRecent() {
    const container = $("#recentGrid");
    const recent = [...state.articles]
      .sort((left, right) => {
        const leftTime = new Date(progressSummary(left).lastStudiedAt || left.modified_at || 0).getTime();
        const rightTime = new Date(progressSummary(right).lastStudiedAt || right.modified_at || 0).getTime();
        return rightTime - leftTime || articleTitle(left).localeCompare(articleTitle(right), "zh-CN");
      })
      .slice(0, 3);
    if (!recent.length) {
      container.innerHTML = `
        <div class="recent-empty">
          <span class="empty-illus illus-library" aria-hidden="true"></span>
          <strong>从第一篇精读开始</strong>
          <p>生成后的 JSON 会自动出现在这里。</p>
          <button class="hero-secondary" type="button" data-empty-new>
            <svg><use href="#i-plus"/></svg>新建精读
          </button>
        </div>`;
      return;
    }
    container.innerHTML = recent
      .map((article, index) => {
        const progress = progressSummary(article);
        const activityDate = progress.lastStudiedAt || article.modified_at;
        return `
        <button type="button" class="recent-card" data-recent-id="${escapeHTML(article.id)}"
                data-index="${String(index + 1).padStart(2, "0")}">
          <span class="recent-card-top">
            <span class="recent-source">${escapeHTML(publisherOf(article))}</span>
            <span class="recent-date">${escapeHTML(formatDate(activityDate))}</span>
          </span>
          <h3>${escapeHTML(articleTitle(article))}</h3>
          <span class="recent-progress">
            <span class="recent-progress-track"><i style="width:${progress.overall}%"></i></span>
            <strong>${progress.overall}%</strong>
          </span>
          <footer>
            <span>阅读 ${progress.reading}% · 练习 ${progress.practice}/${progress.exerciseTotal}</span>
            <span>继续精读 <svg><use href="#i-arrow"/></svg></span>
          </footer>
        </button>`;
      })
      .join("");
  }

  window.renderAll = function renderAll() {
    syncStats();
    updateSourceOptions();
    renderLibrary();
    renderRecent();
    renderFavoriteUI();
    renderManagement();
  }

  window.loadArticles = async function loadArticles({ initial = false } = {}) {
    try {
      const payload = await requestJSON("/api/articles");
      state.articles = Array.isArray(payload.articles) ? payload.articles : [];
      state.stats = payload.stats || {};
      renderAll();
      if (state.activeId) {
        const active = state.articles.find((article) => article.id === state.activeId);
        if (active) {
          state.activeArticle = active;
          updateStudyShell();
        } else {
          showLanding({ updateHistory: true });
        }
      }
      if (initial) {
        if (window.location.hash === "#/stats") {
          showLearningView({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/achievements") {
          showAchievementsView({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/notebook") {
          showNotebookView({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/patterns") {
          showPatternsView({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/favorites") {
          showLibraryManager({ updateHistory: false, favoritesOnly: true });
          return;
        }
        if (window.location.hash === "#/library") {
          showLibraryManager({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/imports") {
          showImportManager({ updateHistory: false });
          return;
        }
        if (window.location.hash === "#/overview") {
          showLanding({ updateHistory: false });
          return;
        }
        const match = window.location.hash.match(/^#\/study\/([A-Za-z0-9_-]+)$/);
        if (match && state.articles.some((article) => article.id === match[1])) {
          selectArticle(match[1], { historyMode: "replace" });
        } else if (match) {
          showLanding({ updateHistory: true });
        } else {
          showLanding({ updateHistory: false });
          if (window.location.hash !== "#/") history.replaceState({}, "", "#/");
        }
      }
    } catch (error) {
      state.articles = [];
      state.stats = {};
      renderAll();
      showToast("无法载入文章库", error.message, "error");
    }
  }

  window.updateStudyShell = function updateStudyShell() {
    const article = state.activeArticle;
    if (!article) return;
    $("#breadcrumbTitle").textContent = articleTitle(article);
    $("#studyActions").hidden = false;
    document.title = `${articleTitle(article)} · Margin`;
  }

  window.syncFramePracticeProgress = function syncFramePracticeProgress(articleId) {
    const article = state.articles.find((item) => item.id === articleId);
    const frame = $("#studyFrame");
    if (!article || !frame.contentWindow) return;
    try {
      const raw = frame.contentWindow.localStorage.getItem(studyStorageKey(article));
      if (!raw) return;
      const studyState = JSON.parse(raw);
      const practiceRecords = Object.values(studyState?.practice || {});
      const practice = practiceRecords.filter(
        (record) => record?.status === "correct" || record?.confidence === "easy"
      ).length;
      const vocab = Object.values(studyState?.vocabMastered || {}).filter(Boolean).length;
      const previous = state.progress[articleId] || {};
      const previousPractice = Number(previous.practice || 0);
      const totalAttempts = practiceRecords.length;
      const previousAttempts = Number(previous.attempts || 0);
      if (totalAttempts > previousAttempts) {
        const done = totalAttempts - previousAttempts;
        const correct = Math.max(0, practice - previousPractice);
        postActivity({
          article_id: articleId,
          exercises_done: done,
          exercises_correct: correct,
        });
      }
      state.progress[articleId] = {
        ...previous,
        attempts: totalAttempts,
        updatedAt: new Date().toISOString(),
      };
      persistProgress();
      updateArticleProgress(articleId, { practice, vocab });
    } catch (_) {
      // Cross-document storage can be unavailable under strict browser privacy settings.
    }
  }

  // A paragraph only counts as read after it has been on screen for this
  // long, so scrolling to the bottom cannot finish an article.
  const PARAGRAPH_DWELL_MS = 6000;
  const DWELL_PERSIST_TICKS = 5;
  const readingDwell = new Map();
  let readingDwellTimer = null;

  function dwellTracker(articleId, cardCount) {
    const existing = readingDwell.get(articleId);
    if (existing) return existing;
    const stored = state.progress[articleId]?.dwell;
    const previousReading = Number(state.progress[articleId]?.reading || 0);
    const dwell = Array.isArray(stored)
      ? stored.slice(0, cardCount)
      : previousReading >= 95
        ? new Array(cardCount).fill(PARAGRAPH_DWELL_MS)
        : new Array(cardCount).fill(0);
    const tracker = { dwell, tick: 0, sincePersist: 0 };
    readingDwell.set(articleId, tracker);
    return tracker;
  }

  window.syncFrameReadingProgress = function syncFrameReadingProgress(articleId) {
    const article = state.articles.find((item) => item.id === articleId);
    const frame = $("#studyFrame");
    if (!article || !frame.contentWindow || !frame.contentDocument) return;
    const doc = frame.contentDocument;
    const readingView = doc.getElementById("view-reading");
    if (!readingView?.classList.contains("active")) return;
    const cards = Array.from(doc.querySelectorAll(".reading-card"));
    if (!cards.length) return;
    const now = Date.now();
    const tracker = dwellTracker(articleId, cards.length);
    const elapsed = tracker.tick ? Math.min(2000, now - tracker.tick) : 0;
    const visible =
      document.visibilityState === "visible" && doc.visibilityState !== "hidden";
    const threshold = frame.contentWindow.innerHeight * 0.72;
    const progressBar = doc.getElementById("reading-progress-bar");
    const reportedProgress = Number(progressBar?.dataset.progress);
    const sectionReading = Number.isFinite(reportedProgress)
      ? Math.min(100, Math.max(0, reportedProgress))
      : 0;
    const sectionAwareReading = Boolean(
      doc.querySelector(".chapter-block") && progressBar?.dataset.progress !== undefined
    );
    let reached = 0;
    cards.forEach((card, index) => {
      const rect = card.getBoundingClientRect();
      if (rect.top > threshold || rect.bottom <= 0) return;
      reached = index + 1;
      if (elapsed && visible) {
        tracker.dwell[index] = Math.min(
          PARAGRAPH_DWELL_MS,
          (Number(tracker.dwell[index]) || 0) + elapsed
        );
      }
    });
    if (!reached && frame.contentWindow.scrollY > 0) reached = 1;
    tracker.tick = now;
    tracker.sincePersist += 1;
    const readCount = cards.filter(
      (_card, index) => (Number(tracker.dwell[index]) || 0) >= PARAGRAPH_DWELL_MS
    ).length;
    const previous = state.progress[articleId] || {};
    const dwellReading = Math.round((readCount / cards.length) * 100);
    // Section progress is authoritative: it already preserves the highest
    // ratio for each section, while the old total-paragraph value can contain
    // an incorrect 100% from builds that ignored pagination.
    const reading = Math.round(
      sectionAwareReading
        ? sectionReading
        : Math.max(Number(previous.reading) || 0, dwellReading)
    );
    const readingAuthoritative = sectionAwareReading || previous.readingAuthoritative === true;
    if (
      reading !== Number(previous.reading || 0) ||
      reached !== Number(previous.activeParagraph || 0) ||
      readingAuthoritative !== (previous.readingAuthoritative === true)
    ) {
      updateArticleProgress(articleId, {
        reading,
        readingAuthoritative,
        activeParagraph: reached,
        dwell: tracker.dwell.slice(),
      });
      tracker.sincePersist = 0;
    } else if (tracker.sincePersist >= DWELL_PERSIST_TICKS) {
      state.progress[articleId] = { ...previous, dwell: tracker.dwell.slice() };
      persistProgress();
      tracker.sincePersist = 0;
    }
  }

  window.setupFrameProgressTracking = function setupFrameProgressTracking(articleId) {
    const frame = $("#studyFrame");
    if (!frame.contentWindow || !frame.contentDocument) return;
    const win = frame.contentWindow;
    const doc = frame.contentDocument;
    let scrollTimer = null;
    window.clearInterval(readingDwellTimer);
    readingDwellTimer = window.setInterval(() => {
      if (state.activeId === articleId) syncFrameReadingProgress(articleId);
    }, 1000);

    // Per-question timing for the "秒速破局" hidden achievement. The clock for
    // an exercise starts when its card first becomes visible, not when the
    // whole article was opened, so reading time is not counted as answering.
    const frameStartedAt = Date.now();
    const attemptStartedAt = new Map();
    const observer = win.IntersectionObserver
      ? new win.IntersectionObserver(
          (entries) => {
            const now = Date.now();
            for (const entry of entries) {
              if (!entry.isIntersecting) continue;
              const exerciseId = entry.target.dataset.exerciseId;
              if (exerciseId && !attemptStartedAt.has(exerciseId)) {
                attemptStartedAt.set(exerciseId, now);
              }
            }
          },
          { threshold: 0.35 }
        )
      : null;
    if (observer) {
      doc.querySelectorAll(".exercise-card").forEach((card) => {
        if (card.dataset.exerciseId) observer.observe(card);
      });
    }
    const attemptElapsed = (exerciseId) => {
      const started = attemptStartedAt.get(exerciseId) || frameStartedAt;
      return Math.max(0, Math.min(120000, Date.now() - started));
    };
    const scheduleReadingSync = () => {
      window.clearTimeout(scrollTimer);
      scrollTimer = window.setTimeout(() => syncFrameReadingProgress(articleId), 80);
    };
    win.addEventListener("scroll", scheduleReadingSync, { passive: true });
    doc.addEventListener(
      "click",
      (event) => {
        const option = event.target.closest?.(".option-button");
        const card = option?.closest(".exercise-card");
        if (option && card) {
          const prompt =
            card.querySelector?.(".exercise-summary-text p")?.textContent?.trim() ||
            card.querySelector?.(".prompt-en")?.textContent?.trim() ||
            "";
          recordPracticeAttempt(
            articleId,
            card.dataset.exerciseId || "",
            card.dataset.type || card.dataset.exerciseType || "choice",
            option.dataset.correct === "true",
            prompt,
            attemptElapsed(card.dataset.exerciseId || "")
          );
        }
        const confidenceButton = event.target.closest?.("[data-confidence]");
        const confidenceCard = confidenceButton?.closest(".exercise-card");
        if (confidenceButton && confidenceCard) {
          const prompt =
            confidenceCard.querySelector?.(".exercise-summary-text p")?.textContent?.trim() ||
            confidenceCard.querySelector?.(".prompt-en")?.textContent?.trim() ||
            "";
          recordPracticeAttempt(
            articleId,
            confidenceCard.dataset.exerciseId || "",
            confidenceCard.dataset.type || "unknown",
            confidenceButton.dataset.confidence === "easy",
            prompt,
            attemptElapsed(confidenceCard.dataset.exerciseId || "")
          );
        }
        scheduleReadingSync();
        window.setTimeout(() => syncFramePracticeProgress(articleId), 60);
        window.setTimeout(() => syncFramePracticeProgress(articleId), 420);
      },
      true
    );
    syncFramePracticeProgress(articleId);
  }

  window.setImmersiveMode = function setImmersiveMode(enabled) {
    const next = Boolean(enabled) && state.view === "study";
    state.immersive = next;
    document.body.classList.toggle("immersive-mode", next);
    $("#toggleImmersiveMode").setAttribute("aria-pressed", String(next));
    $("#exitImmersiveMode").setAttribute("aria-hidden", String(!next));
  }

  window.showLibraryManager = function showLibraryManager({ updateHistory = true, favoritesOnly = false } = {}) {
    setImmersiveMode(false);
    closeQaDrawer({ reset: true, restoreFocus: false });
    closeAnnotationDrawer({ reset: true, restoreFocus: false });
    state.view = "library";
    state.activeId = "";
    state.activeArticle = null;
    if (favoritesOnly) {
      state.readingStatus = "favorites";
      state.managementPage = 1;
    }
    showMainView("libraryView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = favoritesOnly ? "本地收藏" : "文章管理";
    document.title = favoritesOnly ? "本地收藏 · Margin" : "文章管理 · Margin";
    if ($("#studyFrame").src && $("#studyFrame").src !== "about:blank") {
      state.frameToken += 1;
      $("#studyFrame").src = "about:blank";
    }
    $("#managementStatusFilter").value = state.readingStatus;
    $("#managementSourceFilter").value = state.source;
    $("#managementPageSize").value = String(state.managementPageSize);
    $("#managementSearch").value = state.query;
    $("#managementSort").value = state.articleSort;
    renderManagement();
    if (updateHistory) {
      const target = favoritesOnly ? "#/favorites" : "#/library";
      if (window.location.hash !== target) history.pushState({}, "", target);
    }
    closeMobileSidebar();
  }

  window.selectArticle = function selectArticle(id, { historyMode = "push", notice = "", force = false } = {}) {
    const article = state.articles.find((item) => item.id === id);
    if (!article) {
      showToast("找不到这篇文章", "文章文件可能已被移动，请刷新文章库。", "error");
      return;
    }
    const same = state.activeId === id && !force;
    if (!same && state.qaPanel.articleId && state.qaPanel.articleId !== id) {
      closeQaDrawer({ reset: true, restoreFocus: false });
    }
    state.activeId = id;
    state.activeArticle = article;
    state.view = "study";
    markArticleStudied(id);
    showMainView("studyView");
    $("#studyActions").hidden = false;
    updateStudyShell();
    renderLibrary();
    postActivity({ article_id: id, paragraphs_read: 1, reading_seconds: 30 });

    if (notice) showStudyNotice(notice);
    else if (!same) hideStudyNotice();

    if (!same || !$("#studyFrame").src || $("#studyFrame").src === "about:blank") {
      const token = ++state.frameToken;
      $("#frameLoading").hidden = false;
      $("#studyFrame").onload = () => {
        if (token === state.frameToken) {
          $("#frameLoading").hidden = true;
          applyFrameFontSize();
          applyThemeToStudyFrame();
          setupFrameProgressTracking(id);
          if (state.annotationPanel.articleId === id) {
            sendAnnotationsToStudyFrame();
          } else {
            void loadAnnotations(id, { silent: true });
          }
        }
      };
      $("#studyFrame").src = `/api/articles/${encodeURIComponent(id)}/study?v=${Date.now()}`;
    }

    if (historyMode === "push" && window.location.hash !== `#/study/${id}`) {
      history.pushState({ articleId: id }, "", `#/study/${id}`);
    } else if (historyMode === "replace") {
      history.replaceState({ articleId: id }, "", `#/study/${id}`);
    }
    setupFrameProgressTracking(id);
    void loadAnnotations(id, { silent: true });
    closeMobileSidebar();
  }

  window.showLanding = function showLanding({ updateHistory = true } = {}) {
    setImmersiveMode(false);
    closeQaDrawer({ reset: true, restoreFocus: false });
    closeAnnotationDrawer({ reset: true, restoreFocus: false });
    state.view = "landing";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("landingView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "概览";
    document.title = "Margin · 深读工作台";
    if ($("#studyFrame").src && $("#studyFrame").src !== "about:blank") {
      state.frameToken += 1;
      $("#studyFrame").src = "about:blank";
    }
    renderLibrary();
    $("#articleList").scrollTop = 0;
    if (updateHistory && window.location.hash !== "#/") history.pushState({}, "", "#/");
    closeMobileSidebar();
    void loadDashboard();
  }

  window.showStudyNotice = function showStudyNotice(message) {
    $("#studyNoticeText").textContent = message;
    $("#studyNotice").hidden = false;
  }

  window.hideStudyNotice = function hideStudyNotice() {
    $("#studyNotice").hidden = true;
  }
