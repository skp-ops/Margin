/** Learning statistics, today plan, and dashboard views. */
  window.collectMasteredTerms = function collectMasteredTerms() {
    const terms = new Set(state.learningSync.masteredTerms || []);
    for (const article of state.articles) {
      const stableKey = studyStorageKey(article);
      const legacyKey = legacyStudyStorageKey(article);
      for (const key of Array.from(new Set([stableKey, legacyKey]))) {
        try {
          const raw = localStorage.getItem(key);
          if (!raw) continue;
          if (key === legacyKey && !localStorage.getItem(stableKey)) {
            safeStorageSet(localStorage, stableKey, raw);
          }
          const studyState = JSON.parse(raw);
          for (const [term, mastered] of Object.entries(studyState?.vocabMastered || {})) {
            if (mastered) terms.add(String(term));
          }
        } catch (_) {
          // Private browsing can block per-document local state.
        }
      }
    }
    return Array.from(terms);
  }

  window.collectLearningProgress = function collectLearningProgress() {
    return {
      articles: state.progress,
      mastered_terms: collectMasteredTerms(),
    };
  }

  window.loadLearningStats = async function loadLearningStats() {
    if (state.learningLoading) return;
    state.learningLoading = true;
    try {
      await flushLearningState({ force: true });
      const payload = await requestJSON("/api/learning-stats", {
        method: "POST",
        body: JSON.stringify({ progress: collectLearningProgress() }),
      });
      state.learningStats = payload.stats || {};
      renderLearningStats();
    } catch (error) {
      showToast("学习地图加载失败", error.message, "error");
    } finally {
      state.learningLoading = false;
    }
  }

  window.renderLearningSummary = function renderLearningSummary(summary) {
    const cards = [
      ["学习文章", formatNumber(summary.learned_article_count), `共 ${formatNumber(summary.article_count)} 篇`, "篇"],
      ["阅读平均进度", Number(summary.reading_average || 0).toFixed(0), "当前文章库", "%"],
      ["练习完成率", Number(summary.exercise_completion_rate || 0).toFixed(0), `${formatNumber(summary.exercise_completed)} / ${formatNumber(summary.exercise_total)} 道`, "%"],
      ["词汇掌握率", Number(summary.vocab_mastery_rate || 0).toFixed(0), `${formatNumber(summary.vocab_mastered)} / ${formatNumber(summary.vocab_total)} 条`, "%"],
      ["连续学习", formatNumber(summary.streak_days), `近 7 天 ${formatNumber(summary.active_last_7_days || 0)} 次活动`, "天"],
      ["有错题的文章", formatNumber(summary.articles_with_wrong_answers), "来自练习点击记录", "篇"],
    ];
    $("#learningSummary").innerHTML = `
      <div class="stats-metrics">
        ${cards
          .map(
            ([label, value, note, unit]) => `
              <div class="stats-metric">
                <span>${escapeHTML(label)}</span>
                <strong>${escapeHTML(value)}<small>${escapeHTML(unit)}</small></strong>
                <em>${escapeHTML(note)}</em>
              </div>`
          )
          .join("")}
      </div>`;
  }

  window.renderLearningTrend = function renderLearningTrend(rows) {
    const container = $("#learningTrend");
    const trend = Array.isArray(rows) ? rows : [];
    const maximum = Math.max(1, ...trend.map((row) => Number(row.article_count) || 0));
    container.innerHTML = trend
      .map(
        (row) => `
          <span class="trend-bar-wrap" title="${escapeHTML(row.date)} · ${formatNumber(row.article_count)} 篇">
            <i style="height:${Math.max(4, ((Number(row.article_count) || 0) / maximum) * 100)}%"></i>
            <small>${escapeHTML(row.date.slice(5))}</small>
          </span>`
      )
      .join("");
  }

  window.renderLearningPractice = function renderLearningPractice(rows) {
    const types = Array.isArray(rows) ? rows : [];
    const maximum = Math.max(1, ...types.map((row) => Number(row.total) || 0));
    $("#learningPracticeChart").innerHTML = types.length
      ? types
          .map(
            (row) => `
              <div class="practice-bar-row">
                <span>${escapeHTML(row.type)}</span>
                <div><i style="width:${((Number(row.total) || 0) / maximum) * 100}%"></i></div>
                <strong title="题目数 / 正确率">${formatNumber(row.total)}${row.accuracy == null ? "" : ` · ${Number(row.accuracy).toFixed(0)}%`}</strong>
              </div>`
          )
          .join("")
      : '<div class="chart-empty">暂无练习数据</div>';
  }

  window.renderLearningCompletion = function renderLearningCompletion(distribution) {
    const rows = Object.entries(distribution || {});
    const maximum = Math.max(1, ...rows.map(([, value]) => Number(value) || 0));
    $("#learningCompletionChart").innerHTML = rows
      .map(
        ([label, value]) => `
          <div class="completion-row">
            <span>${escapeHTML(label)}%</span>
            <div><i style="width:${((Number(value) || 0) / maximum) * 100}%"></i></div>
            <strong>${formatNumber(value)} 篇</strong>
          </div>`
      )
      .join("");
  }

  window.renderInsightList = function renderInsightList(selector, rows, emptyText) {
    const items = Array.isArray(rows) ? rows : [];
    $(selector).innerHTML = items.length
      ? items
          .slice(0, 8)
          .map(
            (item) => `
              <div class="insight-row">
                <span><strong>${escapeHTML(item.term)}</strong><small>${escapeHTML((item.meanings || []).slice(0, 1).join("")) || "语境义待补充"}</small></span>
                <b>${formatNumber(item.article_count)} 篇</b>
              </div>`
          )
          .join("")
      : `<div class="chart-empty">${escapeHTML(emptyText)}</div>`;
  }

  window.renderRepeatedMistakes = function renderRepeatedMistakes(rows) {
    const items = Array.isArray(rows) ? rows : [];
    $("#repeatedMistakes").innerHTML = items.length
      ? items
          .slice(0, 8)
          .map(
            (item) => `
              <div class="insight-row">
                <span><strong>${escapeHTML(item.prompt)}</strong><small>${escapeHTML(item.type)} · ${escapeHTML((item.article_titles || []).slice(0, 1).join(""))}</small></span>
                <b>${formatNumber(item.article_count)} 篇</b>
              </div>`
          )
          .join("")
      : '<div class="chart-empty">暂无反复练错的题目</div>';
  }

  function vocabularyKey(value) {
    return String(value || "").trim().toLowerCase();
  }

  function normalizedVocabularyAlternatives(value) {
    const rows = Array.isArray(value) ? value : [value];
    const seen = new Set();
    const alternatives = [];
    for (const row of rows) {
      if (typeof row === "string") {
        const expression = row.trim();
        if (!expression || seen.has(expression)) continue;
        seen.add(expression);
        alternatives.push({ expr: expression, usage: "", example: "" });
        continue;
      }
      if (!row || typeof row !== "object" || Array.isArray(row)) continue;
      const alternative = {
        expr: String(row.expr || row.expression || "").trim(),
        usage: String(row.usage || row.note || "").trim(),
        example: String(row.example || row.example_en || "").trim(),
      };
      const identity = `${alternative.expr}\n${alternative.usage}\n${alternative.example}`;
      if (!alternative.expr || seen.has(identity)) continue;
      seen.add(identity);
      alternatives.push(alternative);
    }
    return alternatives;
  }

  function combinedVocabularyAlternatives(...values) {
    const seen = new Set();
    return values.flatMap(normalizedVocabularyAlternatives).filter((alternative) => {
      const identity = `${alternative.expr}\n${alternative.usage}\n${alternative.example}`;
      if (seen.has(identity)) return false;
      seen.add(identity);
      return true;
    });
  }

  let activeVocabularyExpressionPanel = null;
  let activeVocabularyExpressionTrigger = null;
  let vocabularyExpressionPositionFrame = 0;
  const vocabularyExpressionHomes = new WeakMap();

  function closeVocabularyAlternative({ restoreFocus = false } = {}) {
    const panel = activeVocabularyExpressionPanel;
    const trigger = activeVocabularyExpressionTrigger;
    activeVocabularyExpressionPanel = null;
    activeVocabularyExpressionTrigger = null;
    if (panel) {
      panel.hidden = true;
      panel.removeAttribute("data-vocab-expression-open");
      panel.style.removeProperty("left");
      panel.style.removeProperty("top");
      panel.style.removeProperty("max-height");
      panel.style.removeProperty("visibility");
      const home = vocabularyExpressionHomes.get(panel);
      if (home?.parent?.isConnected) {
        const next =
          home.next?.isConnected && home.next.parentNode === home.parent
            ? home.next
            : null;
        home.parent.insertBefore(panel, next);
      } else if (panel.parentNode === document.body) {
        panel.remove();
      }
    }
    if (trigger) trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus && trigger?.isConnected) {
      trigger.focus({ preventScroll: true });
    }
  }

  window.closeVocabularyAlternative = closeVocabularyAlternative;

  function positionVocabularyExpressionPanel(panel, trigger) {
    const viewportMargin = 12;
    const triggerGap = 10;
    panel.hidden = false;
    panel.style.visibility = "hidden";
    panel.style.maxHeight = `${Math.max(180, window.innerHeight - viewportMargin * 2)}px`;
    const triggerRect = trigger.getBoundingClientRect();
    const panelRect = panel.getBoundingClientRect();
    const left = Math.max(
      viewportMargin,
      Math.min(
        window.innerWidth - viewportMargin - panelRect.width,
        triggerRect.left
      )
    );
    const below = triggerRect.bottom + triggerGap;
    const above = triggerRect.top - triggerGap - panelRect.height;
    const top =
      below + panelRect.height <= window.innerHeight - viewportMargin
        ? below
        : above >= viewportMargin
          ? above
          : Math.max(
              viewportMargin,
              window.innerHeight - viewportMargin - panelRect.height
            );
    panel.style.left = `${Math.round(left)}px`;
    panel.style.top = `${Math.round(top)}px`;
    panel.style.visibility = "";
  }

  function scheduleVocabularyExpressionPosition() {
    if (!activeVocabularyExpressionPanel || vocabularyExpressionPositionFrame) return;
    vocabularyExpressionPositionFrame = window.requestAnimationFrame(() => {
      vocabularyExpressionPositionFrame = 0;
      if (
        activeVocabularyExpressionPanel &&
        activeVocabularyExpressionTrigger?.isConnected
      ) {
        positionVocabularyExpressionPanel(
          activeVocabularyExpressionPanel,
          activeVocabularyExpressionTrigger
        );
      } else {
        closeVocabularyAlternative();
      }
    });
  }

  window.renderVocabularyAlternatives = function renderVocabularyAlternatives(item, key) {
    const nestedWritingAlternatives = [
      ...(Array.isArray(item.contexts) ? item.contexts : []).map(
        (context) => context?.writing_alt
      ),
      ...(Array.isArray(item.occurrences) ? item.occurrences : []).map(
        (occurrence) => occurrence?.writing_alt
      ),
    ];
    const nestedSpokenAlternatives = [
      ...(Array.isArray(item.contexts) ? item.contexts : []).map(
        (context) => context?.spoken_alt
      ),
      ...(Array.isArray(item.occurrences) ? item.occurrences : []).map(
        (occurrence) => occurrence?.spoken_alt
      ),
    ];
    const groups = [
      {
        kind: "writing",
        label: "书面表达",
        empty: "暂无书面替代表达",
        rows: combinedVocabularyAlternatives(
          item.writing_alternatives,
          item.writing_alt,
          item.saved?.writing_alt,
          nestedWritingAlternatives
        ),
      },
      {
        kind: "spoken",
        label: "口语表达",
        empty: "暂无口语替代表达",
        rows: combinedVocabularyAlternatives(
          item.spoken_alternatives,
          item.spoken_alt,
          item.saved?.spoken_alt,
          nestedSpokenAlternatives
        ),
      },
    ];
    const safeKey = String(key || item.normalized || item.term || "vocabulary")
      .replace(/[^A-Za-z0-9_-]+/g, "-")
      .slice(0, 72);
    return `
      <div class="vocab-expression-tools" data-vocab-expression-tools>
        <div class="vocab-expression-switches" role="group" aria-label="查看替代表达">
          ${groups
            .map((group) => {
              const panelId = `vocab-expression-${safeKey}-${group.kind}`;
              return `
                <button class="vocab-expression-button" type="button"
                        data-vocab-expression="${group.kind}"
                        aria-expanded="false"
                        aria-controls="${panelId}"
                        aria-haspopup="dialog"
                        title="查看${group.label}">
                  ${escapeHTML(group.label)}
                </button>`;
            })
            .join("")}
        </div>
        ${groups
          .map(
            (group) => `
              <div class="vocab-expression-panel"
                   id="vocab-expression-${safeKey}-${group.kind}"
                   role="dialog"
                   aria-modal="false"
                   aria-label="${escapeHTML(group.label)}"
                   hidden>
                <header>
                  <strong>${escapeHTML(group.label)}</strong>
                  <button class="vocab-expression-close" type="button"
                          data-vocab-expression-close
                          aria-label="关闭${escapeHTML(group.label)}">
                    <svg aria-hidden="true"><use href="#i-close"/></svg>
                  </button>
                </header>
                <div class="vocab-expression-content">
                  ${
                    group.rows.length
                      ? group.rows
                          .map(
                            (alternative) => `
                              <div class="vocab-expression-item">
                                <strong>${escapeHTML(alternative.expr)}</strong>
                                ${alternative.usage ? `<p>${escapeHTML(alternative.usage)}</p>` : ""}
                                ${alternative.example ? `<small>${escapeHTML(alternative.example)}</small>` : ""}
                              </div>`
                          )
                          .join("")
                      : `<p class="vocab-expression-empty">${escapeHTML(group.empty)}</p>`
                  }
                </div>
              </div>`
          )
          .join("")}
      </div>`;
  };

  window.toggleVocabularyAlternative = function toggleVocabularyAlternative(button) {
    const tools = button.closest("[data-vocab-expression-tools]");
    if (!tools) return;
    const targetId = button.getAttribute("aria-controls");
    const target = targetId ? document.getElementById(targetId) : null;
    if (!target) return;
    const isCurrent =
      activeVocabularyExpressionPanel === target && !target.hidden;
    closeVocabularyAlternative();
    if (isCurrent) return;
    activeVocabularyExpressionPanel = target;
    activeVocabularyExpressionTrigger = button;
    if (!vocabularyExpressionHomes.has(target)) {
      vocabularyExpressionHomes.set(target, {
        parent: target.parentNode,
        next: target.nextSibling,
      });
    }
    button.setAttribute("aria-expanded", "true");
    target.setAttribute("data-vocab-expression-open", "");
    document.body.appendChild(target);
    positionVocabularyExpressionPanel(target, button);
    window.requestAnimationFrame(() => {
      if (activeVocabularyExpressionPanel === target) {
        $("[data-vocab-expression-close]", target)?.focus({ preventScroll: true });
      }
    });
  };

  document.addEventListener("click", (event) => {
    if (!activeVocabularyExpressionPanel) return;
    const closeButton = event.target.closest?.("[data-vocab-expression-close]");
    if (!closeButton) return;
    event.preventDefault();
    closeVocabularyAlternative({ restoreFocus: true });
  });

  document.addEventListener("pointerdown", (event) => {
    const panel = activeVocabularyExpressionPanel;
    if (!panel) return;
    const target = event.target;
    if (
      panel.contains(target) ||
      target.closest?.("[data-vocab-expression]")
    ) {
      return;
    }
    closeVocabularyAlternative();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !activeVocabularyExpressionPanel) return;
    event.preventDefault();
    closeVocabularyAlternative({ restoreFocus: true });
  });

  window.addEventListener("resize", scheduleVocabularyExpressionPosition);
  window.addEventListener("scroll", scheduleVocabularyExpressionPosition, true);

  window.vocabularyRows = function vocabularyRows() {
    const stats = state.learningStats || {};
    const center = state.learningCenter || {};
    const savedItems = Array.isArray(center.notebookItems)
      ? center.notebookItems
      : [];
    const savedByKey = new Map();
    for (const saved of savedItems) {
      const key = vocabularyKey(saved.lemma || saved.term);
      if (key) savedByKey.set(key, saved);
    }
    const mastered = new Set(collectMasteredTerms().map((term) => String(term).trim().toLowerCase()));
    const query = state.vocabularyQuery.trim().toLowerCase();
    let rows = (stats.vocabulary || []).map((item) => {
      const key = vocabularyKey(item.normalized || item.term);
      const saved = savedByKey.get(key) || null;
      savedByKey.delete(key);
      return {
        ...item,
        saved,
        mastered: mastered.has(key) || Boolean(saved?.mastered),
        writing_alternatives: combinedVocabularyAlternatives(
          item.writing_alternatives,
          saved?.writing_alt
        ),
        spoken_alternatives: combinedVocabularyAlternatives(
          item.spoken_alternatives,
          saved?.spoken_alt
        ),
      };
    });
    for (const [key, saved] of savedByKey.entries()) {
      const contexts = Array.isArray(saved.contexts) ? saved.contexts : [];
      const articleIds = Array.from(
        new Set(contexts.map((context) => context.article_id).filter(Boolean))
      );
      rows.push({
        normalized: key,
        term: saved.term,
        article_count: articleIds.length,
        paragraph_count: contexts.length,
        article_ids: articleIds,
        meanings: saved.meaning ? [saved.meaning] : [],
        pos: saved.pos ? [saved.pos] : [],
        kinds: [],
        tiers: saved.tier ? [saved.tier] : [],
        writing_alternatives: combinedVocabularyAlternatives(saved.writing_alt),
        spoken_alternatives: combinedVocabularyAlternatives(saved.spoken_alt),
        occurrences: contexts.map((context) => ({
          article_id: context.article_id || "",
          article_title: context.article_title || "",
          paragraph_index: context.paragraph ?? 0,
          term: saved.term,
          meaning: context.sentence || saved.meaning || "",
          tier: saved.tier || "must_master",
        })),
        saved,
        mastered: mastered.has(key) || Boolean(saved.mastered),
      });
    }
    rows = rows.filter((item) => {
      const haystack = [
        item.term,
        (item.meanings || []).join(" "),
        item.saved?.notes || "",
        item.saved?.custom_example || "",
        (item.writing_alternatives || [])
          .map((alternative) => `${alternative.expr} ${alternative.usage} ${alternative.example}`)
          .join(" "),
        (item.spoken_alternatives || [])
          .map((alternative) => `${alternative.expr} ${alternative.usage} ${alternative.example}`)
          .join(" "),
      ]
        .join(" ")
        .toLowerCase();
      if (query && !haystack.includes(query)) return false;
      if (state.vocabularyStatus === "mastered") return item.mastered;
      if (state.vocabularyStatus === "unmastered") return !item.mastered;
      if (state.vocabularyStatus === "repeated") return Number(item.article_count) > 1;
      return true;
    });
    const direction = state.vocabularySortDirection === "asc" ? 1 : -1;
    const key = state.vocabularySort;
    rows.sort((left, right) => {
      if (key === "term") return left.term.localeCompare(right.term, "zh-CN") * direction;
      return ((Number(left[key]) || 0) - (Number(right[key]) || 0)) * direction;
    });
    return rows;
  }

  window.renderVocabularyTable = function renderVocabularyTable() {
    closeVocabularyAlternative();
    const rows = vocabularyRows();
    const pageSize = 12;
    const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));
    state.vocabularyPage = Math.max(1, Math.min(totalPages, state.vocabularyPage));
    const start = (state.vocabularyPage - 1) * pageSize;
    const pageRows = rows.slice(start, start + pageSize);
    const body = $("#vocabularyCardGrid");
    if (!body) return;
    $("#vocabularyEmpty").hidden = rows.length > 0;
    body.innerHTML = pageRows
      .map(
        (item, index) => {
          const saved = item.saved || null;
          const occurrence = (item.occurrences || [])[0] || null;
          const due =
            saved &&
            !saved.mastered &&
            saved.srs?.next_review_at &&
            saved.srs.next_review_at <= new Date().toISOString();
          const status = item.mastered ? "已掌握" : due ? "待复习" : "未掌握";
          const statusClass = item.mastered ? "is-mastered" : due ? "is-due" : "";
          const positions = (item.pos || []).join(" / ");
          const tiers = (item.tiers || []).join(" / ");
          const source = occurrence?.article_title || "";
          return `
            <article class="vocab-card ${statusClass}">
              <header>
                <div>
                  <strong>${escapeHTML(item.term)}</strong>
                  <small>${escapeHTML(positions || "词性待补充")}${saved?.phonetic ? ` · ${escapeHTML(saved.phonetic)}` : ""}</small>
                </div>
                <span class="vocab-card-badge ${item.mastered ? "is-mastered" : due ? "is-due" : ""}">${status}</span>
              </header>
              <p class="vocab-card-meaning">${escapeHTML((item.meanings || []).slice(0, 2).join("；") || "暂无释义")}</p>
              <div class="vocab-card-metrics">
                <span><b>${formatNumber(item.article_count)}</b> 篇文章</span>
                <span><b>${formatNumber(item.paragraph_count)}</b> 处语境</span>
                ${tiers ? `<span>${escapeHTML(tiers)}</span>` : ""}
                ${saved ? '<span class="is-saved">已收藏</span>' : ""}
              </div>
              ${source ? `<p class="vocab-card-source">语境 · ${escapeHTML(source)}</p>` : ""}
              ${saved?.notes ? `<p class="vocab-card-note">${escapeHTML(saved.notes)}</p>` : ""}
              ${renderVocabularyAlternatives(item, `${start + index}-${item.normalized || item.term}`)}
              <footer>
                <label class="vocab-card-master">
                  <input type="checkbox"
                         data-stats-vocab-mastered="${escapeHTML(item.term)}"
                         data-vocab-meaning="${escapeHTML((item.meanings || [])[0] || "")}"
                         data-vocab-pos="${escapeHTML((item.pos || [])[0] || "")}"
                         data-vocab-tier="${escapeHTML((item.tiers || [])[0] || "must_master")}"
                         ${item.mastered ? "checked" : ""}>
                  <span>已掌握</span>
                </label>
                <div>
                  ${occurrence?.article_id ? `<button class="subtle-button" type="button" data-stats-vocab-locate data-article-id="${escapeHTML(occurrence.article_id)}" data-paragraph-index="${Math.max(0, Number(occurrence.paragraph_index) - 1)}" data-term="${escapeHTML(item.term)}">定位原文</button>` : ""}
                </div>
              </footer>
            </article>`;
        }
      )
      .join("");
    renderVocabularyPagination(rows.length, pageSize, totalPages);
  }

  window.renderVocabularyPagination = function renderVocabularyPagination(total, pageSize, totalPages) {
    const container = $("#vocabularyPagination");
    if (!container) return;
    if (!total) {
      container.hidden = true;
      return;
    }
    container.hidden = false;
    const current = state.vocabularyPage;
    const start = (current - 1) * pageSize + 1;
    const end = Math.min(total, current * pageSize);
    const pages = [];
    const pushPage = (page) => {
      if (page >= 1 && page <= totalPages && !pages.includes(page)) pages.push(page);
    };
    pushPage(1);
    pushPage(totalPages);
    for (let page = current - 2; page <= current + 2; page += 1) pushPage(page);
    pages.sort((left, right) => left - right);
    const pageButtons = [];
    let previous = 0;
    for (const page of pages) {
      if (page - previous > 1) pageButtons.push('<span class="pagination-ellipsis">…</span>');
      pageButtons.push(
        `<button type="button" data-vocab-page="${page}" ${page === current ? 'class="active"' : ""}>${page}</button>`
      );
      previous = page;
    }
    container.innerHTML = `
      <span>${formatNumber(start)}–${formatNumber(end)} / 共 ${formatNumber(total)} 条</span>
      <div class="vocab-pages">${pageButtons.join("")}</div>
      <div class="vocab-jump">
        <label>第 <input id="vocabularyJumpInput" type="number" min="1" max="${totalPages}" value="${current}"> / ${totalPages} 页</label>
        <button type="button" data-vocab-jump>跳转</button>
      </div>`;
  }

  window.renderLearningStats = function renderLearningStats() {
    const stats = state.learningStats || {};
    const summary = stats.summary || {};
    renderLearningSummary(summary);
    renderLearningTrend(stats.trend_30_days);
    renderLearningPractice(stats.practice_types);
    renderLearningCompletion(stats.completion_distribution);
    renderInsightList("#highFrequencyUnmastered", stats.high_frequency_unmastered, "暂无跨文章重复的未掌握表达");
    renderInsightList("#writingExpressions", stats.writing_expressions, "暂无跨文章写作升级表达");
    renderInsightList("#masteredRare", stats.mastered_but_rare, "暂无已掌握但很少复现的表达");
    renderRepeatedMistakes(stats.repeated_mistakes);
    renderVocabularyTable();
    $("#learningGeneratedAt").textContent = stats.generated_at ? formatDate(stats.generated_at) : "";
  }

  window.exportVocabularyTSV = function exportVocabularyTSV() {
    const rows = vocabularyRows();
    if (!rows.length) {
      showToast("没有可导出的词汇", "调整筛选条件后再试。", "error");
      return;
    }
    const header = ["term", "article_count", "paragraph_count", "pos", "tier", "meanings", "mastered"];
    const lines = [
      header.join("\t"),
      ...rows.map((item) =>
        [
          item.term,
          item.article_count,
          item.paragraph_count,
          (item.pos || []).join(" / "),
          (item.tiers || []).join(" / "),
          (item.meanings || []).join("；"),
          item.mastered ? "yes" : "no",
        ]
          .map((value) => String(value ?? "").replace(/[\t\r\n]+/g, " "))
          .join("\t")
      ),
    ];
    const blob = new Blob(["\ufeff" + lines.join("\n")], { type: "text/tab-separated-values;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `periodical-vocabulary-${new Date().toISOString().slice(0, 10)}.tsv`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    showToast("词汇表已导出", `${rows.length} 条表达已保存为 TSV。`, "success");
  }

  window.showLearningView = function showLearningView({ updateHistory = true } = {}) {
    setImmersiveMode(false);
    state.view = "stats";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("learningView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "学习地图";
    document.title = "学习地图 · Margin";
    if (updateHistory && window.location.hash !== "#/stats") history.pushState({}, "", "#/stats");
    closeMobileSidebar();
    window.restoreStatsCardLayout?.();
    void loadLearningStats();
    void loadExtendedStats();
    void loadProfile({ silent: true });
    void loadRetest();
    void window.loadLearningCenter?.();
  }

  const MAIN_VIEW_IDS = [
    "landingView",
    "libraryView",
    "importsView",
    "studyView",
    "learningView",
    "notebookView",
    "patternsView",
    "insightsView",
    "conversationView",
  ];

  const exitingViews = new Set();

  const SLIDE_DISTANCE = 44;
  const CARD_SELECTOR = [
    ".recent-grid > *",
    ".dashboard-cards > *",
    ".import-method-grid > *",
    ".management-grid > *",
    ".achievement-grid > *",
    ".stats-card",
  ].join(", ");

  /** The edge an element travels from: whichever side it sits nearest to. */
  function directionVector(element) {
    const rect = element.getBoundingClientRect();
    if (!rect.width && !rect.height) return [0, 1];
    const dx = rect.left + rect.width / 2 - window.innerWidth / 2;
    const dy = rect.top + rect.height / 2 - window.innerHeight / 2;
    if (Math.abs(dx) > Math.abs(dy)) return [dx < 0 ? -1 : 1, 0];
    return [0, dy < 0 ? -1 : 1];
  }

  /** Slide along the element's own axis; `translate` keeps inline transforms intact. */
  function slideFrames(element, entering) {
    const [x, y] = directionVector(element);
    const offset = `${x * SLIDE_DISTANCE}px ${y * SLIDE_DISTANCE}px`;
    return entering
      ? [
          { opacity: 0, translate: offset },
          { opacity: 1, translate: "0 0" },
        ]
      : [
          { opacity: 1, translate: "0 0" },
          { opacity: 0, translate: offset },
        ];
  }

  function animateElements(
    elements,
    { entering, baseDelay = 0, step = 55, duration = 460 }
  ) {
    const animations = [];
    elements.forEach((element, index) => {
      if (typeof element.animate !== "function") return;
      animations.push(
        element.animate(slideFrames(element, entering), {
          duration,
          delay: baseDelay + index * step,
          easing: entering
            ? "cubic-bezier(0.16, 1, 0.3, 1)"
            : "cubic-bezier(0.4, 0, 1, 1)",
          fill: entering ? "backwards" : "forwards",
        })
      );
    });
    return animations;
  }

  function viewSections(view) {
    const container = view.children.length === 1 ? view.firstElementChild : view;
    return Array.from(container.children)
      .filter((element) => !element.hidden && element.tagName !== "SCRIPT")
      .slice(0, 8);
  }

  function viewCards(view) {
    return Array.from(view.querySelectorAll(CARD_SELECTOR))
      .filter((element) => !element.hidden)
      .slice(0, 24);
  }

  function finishViewExit(view) {
    if (!exitingViews.has(view)) return;
    exitingViews.delete(view);
    view._viewExitAnimation?.cancel?.();
    view._viewExitAnimation = null;
    for (const animation of view._viewExitAnimations || []) animation.cancel();
    view._viewExitAnimations = [];
    for (const key of [
      "position",
      "left",
      "top",
      "width",
      "height",
      "zIndex",
      "pointerEvents",
      "margin",
    ]) {
      view.style[key] = "";
    }
    view.hidden = true;
  }

  /** Pin the outgoing view where it is, fade it out, then hide it. */
  function animateViewExit(view) {
    if (prefersReducedMotion() || typeof view.animate !== "function") {
      view.hidden = true;
      return;
    }
    const rect = view.getBoundingClientRect();
    exitingViews.add(view);
    Object.assign(view.style, {
      position: "fixed",
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
      zIndex: "40",
      pointerEvents: "none",
      margin: "0",
    });
    const animation = view.animate([{ opacity: 1 }, { opacity: 0 }], {
      duration: 220,
      easing: "cubic-bezier(0.4, 0, 1, 1)",
      fill: "forwards",
    });
    view._viewExitAnimations = [
      ...animateElements(viewSections(view), {
        entering: false,
        step: 20,
        duration: 200,
      }),
      ...animateElements(viewCards(view), {
        entering: false,
        step: 12,
        duration: 180,
      }),
    ];
    view._viewExitAnimation = animation;
    animation.finished
      .catch(() => {})
      .finally(() => finishViewExit(view));
  }

  /** Fade the view in, then slide every section and card in from its own edge. */
  function animateViewEnter(view) {
    if (prefersReducedMotion() || typeof view.animate !== "function") return;
    view.animate([{ opacity: 0 }, { opacity: 1 }], {
      duration: 260,
      easing: "cubic-bezier(0.2, 0.8, 0.2, 1)",
    });
    animateElements(viewSections(view), { entering: true, baseDelay: 40, step: 60 });
    // Cards are laid out right after the view is shown, so let them settle first.
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        if (view.hidden) return;
        animateElements(viewCards(view), {
          entering: true,
          step: 35,
          duration: 520,
        });
      });
    });
  }

  window.hideMainViews = function hideMainViews() {
    for (const id of MAIN_VIEW_IDS) {
      const element = document.getElementById(id);
      if (element) element.hidden = true;
    }
  }

  window.syncSidebarNavigation = function syncSidebarNavigation(viewId) {
    const activeButtonId = {
      libraryView: "openLibraryManager",
      importsView: "openImportManager",
      learningView: "learningStatsButton",
    }[viewId] || "";
    for (const button of $$(
      "#openLibraryManager, #openImportManager, #learningStatsButton"
    )) {
      const active = button.id === activeButtonId;
      button.classList.toggle("is-active", active);
      if (active) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
  }

  window.showMainView = function showMainView(viewId) {
    const view = document.getElementById(viewId);
    if (!view) {
      hideMainViews();
      return;
    }
    for (const pending of Array.from(exitingViews)) finishViewExit(pending);
    const views = MAIN_VIEW_IDS.map((id) => document.getElementById(id)).filter(Boolean);
    const outgoing = views.find((element) => element !== view && !element.hidden) || null;
    for (const element of views) {
      if (element !== view && element !== outgoing) element.hidden = true;
    }
    view.hidden = false;
    syncSidebarNavigation(viewId);
    if (outgoing) animateViewExit(outgoing);
    animateViewEnter(view);
    const breadcrumb = $("#breadcrumbTitle");
    if (breadcrumb && !prefersReducedMotion() && typeof breadcrumb.animate === "function") {
      breadcrumb.animate(
        [
          { opacity: 0.45, transform: "translateY(2px)" },
          { opacity: 1, transform: "translateY(0)" },
        ],
        { duration: 180, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" }
      );
    }
    window.requestAnimationFrame(() => window.focusMainViewHeading(viewId));
  }

  window.sparklineSVG = function sparklineSVG(points, { width = 220, height = 64, color = "var(--teal)" } = {}) {
    if (!Array.isArray(points) || points.length < 2) {
      return '<div class="chart-empty">数据积累中</div>';
    }
    const values = points.map((point) => Number(point));
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = Math.max(1, max - min);
    const step = width / (points.length - 1);
    const coordinates = points.map((value, index) => {
      const x = index * step;
      const y = height - ((value - min) / span) * (height - 8) - 4;
      return [x, y];
    });
    const polyline = coordinates.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const area = `0,${height} ${polyline} ${width},${height}`;
    return `
      <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="趋势曲线">
        <polygon points="${area}" fill="${color}" opacity="0.12"></polygon>
        <polyline points="${polyline}" fill="none" stroke="${color}" stroke-width="2"></polyline>
      </svg>`;
  }

  window.barRows = function barRows(entries, { color = "var(--teal)" } = {}) {
    const max = Math.max(1, ...entries.map((entry) => Number(entry.value || 0)));
    return entries
      .map(
        (entry) => `
        <div class="bar-row">
          <span class="bar-label">${escapeHTML(entry.label)}</span>
          <span class="bar-track"><i style="width:${Math.max(2, (Number(entry.value || 0) / max) * 100)}%;background:${color}"></i></span>
          <strong>${escapeHTML(entry.display ?? entry.value ?? "0")}</strong>
        </div>`
      )
      .join("");
  }

  window.loadProfile = async function loadProfile({ silent = false } = {}) {
    try {
      const payload = await requestJSON("/api/profile");
      state.profile = payload.profile || null;
      // Without an explicit saved default, both the settings panel and a new
      // close-reading dialog should follow the profile recommendation so the
      // two surfaces never disagree.
      const hasStoredDepth =
        Boolean(safeStorageGet(localStorage, STORAGE.defaultAnalysisDepth)) ||
        Boolean(safeStorageGet(localStorage, STORAGE.analysisDepth));
      if (!hasStoredDepth) {
        const recommended = payload.profile?.recommended_depth;
        if (ANALYSIS_DEPTHS.includes(recommended)) {
          state.defaultAnalysisDepth = recommended;
          if (!$("#analysisDialog")?.open) state.analysisDepth = recommended;
        }
      }
      window.refreshLevelSurfaces?.();
    } catch (error) {
      if (!silent) showToast("无法读取学习档案", error.message, "error");
    }
  }

  window.loadTodayPlan = async function loadTodayPlan({ quiet = true } = {}) {
    if (state.todayPlanLoading) return;
    state.todayPlanLoading = true;
    state.todayPlanError = "";
    try {
      const query = new URLSearchParams({
        date: learningLocalDate(),
        timezone: learningTimezone(),
      });
      const payload = await requestJSON(`/api/plan/today?${query.toString()}`);
      state.todayPlan = payload.plan || null;
      state.todayPlanPreferences = payload.preferences || null;
      renderTodayPlan();
    } catch (error) {
      state.todayPlanError = error.message;
      renderTodayPlan();
      if (!quiet) showToast("今日计划读取失败", error.message, "error");
    } finally {
      state.todayPlanLoading = false;
    }
  }

  window.planTaskStatus = function planTaskStatus(task) {
    if (task.status === "completed") return "已完成";
    if (task.status === "skipped") return "已跳过";
    return `${formatNumber(task.estimated_minutes)} 分钟`;
  }

  window.renderTodayPlan = function renderTodayPlan() {
    const container = $("#todayPlanPanel");
    if (!container) return;
    const plan = state.todayPlan;
    if (!plan) {
      container.innerHTML = state.todayPlanError
        ? `<div class="today-plan-placeholder">今日计划暂时无法读取。${escapeHTML(state.todayPlanError)}</div>`
        : '<div class="today-plan-placeholder">正在安排今日学习…</div>';
      return;
    }
    const tasks = Array.isArray(plan.tasks) ? plan.tasks : [];
    const progress = Math.round((Number(plan.completion_rate) || 0) * 100);
    const completed = plan.status === "completed";
    container.innerHTML = `
      <article class="today-plan-card ${completed ? "is-complete" : ""}">
        <header class="today-plan-header">
          <div>
            <span class="section-kicker">TODAY'S PLAN</span>
            <h2>今日学习 · ${formatNumber(plan.estimated_minutes)} 分钟</h2>
            <p>${completed ? "今日计划已完成。" : `已完成 ${formatNumber(plan.completed_tasks)} / ${formatNumber(plan.task_count)} 项；目标 ${formatNumber(plan.target_minutes)} 分钟。`}</p>
          </div>
          <div class="today-plan-progress" aria-label="今日计划完成度 ${progress}%">
            <strong>${progress}%</strong>
            <span><i style="width:${progress}%"></i></span>
          </div>
        </header>
        <div class="today-plan-tasks">
          ${tasks
            .map(
              (task, index) => `
                <div class="today-plan-task ${task.status || "pending"}">
                  <span class="today-plan-task-index">${String(index + 1).padStart(2, "0")}</span>
                  <span class="today-plan-task-copy">
                    <strong>${escapeHTML(task.title)}</strong>
                    <small>${escapeHTML(task.reason || "")} · ${escapeHTML(planTaskStatus(task))}</small>
                  </span>
                  <span class="today-plan-task-actions">
                    <button class="secondary-button" type="button" data-plan-open="${escapeHTML(task.id)}"
                            ${task.status === "completed" || task.status === "skipped" ? "disabled" : ""}>
                      ${escapeHTML(task.action?.label || "开始")}
                    </button>
                    <button class="text-button" type="button" data-plan-complete="${escapeHTML(task.id)}"
                            ${task.status === "completed" || task.status === "skipped" ? "disabled" : ""}>
                      ${task.status === "completed" ? "已完成" : "标记完成"}
                    </button>
                  </span>
                </div>`
            )
            .join("")}
        </div>
        <footer class="today-plan-footer">
          <div>
            <button class="primary-button" type="button" data-plan-start ${completed ? "disabled" : ""}>开始今日计划</button>
            <button class="secondary-button" type="button" data-plan-adjust>调整目标</button>
          </div>
        </footer>
      </article>`;
  }

  window.currentPlanTask = function currentPlanTask(taskId) {
    return (state.todayPlan?.tasks || []).find((task) => task.id === taskId) || null;
  }

  window.startTodayPlan = async function startTodayPlan() {
    const plan = state.todayPlan;
    if (!plan) return;
    try {
      if (plan.status === "pending") {
        const payload = await requestJSON(
          `/api/plan/sessions/${encodeURIComponent(plan.session_id)}/start`,
          { method: "POST", body: "{}" }
        );
        state.todayPlan = payload.plan;
        renderTodayPlan();
      }
      const task = (state.todayPlan?.tasks || []).find(
        (item) => item.status !== "completed" && item.status !== "skipped"
      );
      if (task) openPlanTask(task.id);
    } catch (error) {
      showToast("无法开始今日计划", error.message, "error");
    }
  }

  window.openPlanTask = async function openPlanTask(taskId) {
    const task = currentPlanTask(taskId);
    if (!task) return;
    const plan = state.todayPlan;
    if (plan?.status === "pending") {
      try {
        const payload = await requestJSON(
          `/api/plan/sessions/${encodeURIComponent(plan.session_id)}/start`,
          { method: "POST", body: "{}" }
        );
        state.todayPlan = payload.plan;
        renderTodayPlan();
      } catch (_) {
        // Navigation can still proceed if starting the session failed.
      }
    }
    const action = task.action || {};
    if (action.type === "new_analysis") {
      openAnalysisDialog();
      return;
    }
    if (action.type === "open_article" && task.target?.article_id) {
      selectArticle(task.target.article_id);
      return;
    }
    if (action.type === "notebook_review") {
      showNotebookView();
      void openNotebookReview();
      return;
    }
    if (action.type === "open_patterns") {
      showPatternsView();
      return;
    }
    if (action.route?.startsWith("#/")) {
      window.location.hash = action.route.slice(1);
    }
  }

  window.openPlanCompletionDialog = function openPlanCompletionDialog(taskId) {
    const task = currentPlanTask(taskId);
    if (!task) return;
    state.planDialog = { mode: "complete", taskId };
    $("#planPromptTitle").textContent = "完成任务";
    $("#planPromptDescription").textContent = task.title;
    $("#planMinutesLabel").textContent = "实际用时（分钟）";
    $("#planPromptHint").textContent = `预计 ${task.estimated_minutes} 分钟。`;
    $("#planMinutesInput").min = "1";
    $("#planMinutesInput").max = "120";
    $("#planMinutesInput").value = String(task.estimated_minutes || 1);
    $("#planPromptSubmit").textContent = "标记完成";
    $("#planPromptError").hidden = true;
    openDialog($("#planPromptDialog"));
    $("#planMinutesInput").focus();
    $("#planMinutesInput").select();
  }

  window.openPlanAdjustmentDialog = function openPlanAdjustmentDialog() {
    const plan = state.todayPlan;
    if (!plan) return;
    state.planDialog = { mode: "adjust", taskId: "" };
    $("#planPromptTitle").textContent = "调整今日目标";
    $("#planPromptDescription").textContent = "重新生成适合当前可用时间的任务组合。";
    $("#planMinutesLabel").textContent = "今日目标（分钟）";
    $("#planPromptHint").textContent = "可设置 5–120 分钟。";
    $("#planMinutesInput").min = "5";
    $("#planMinutesInput").max = "120";
    $("#planMinutesInput").value = String(plan.target_minutes || 20);
    $("#planPromptSubmit").textContent = "更新计划";
    $("#planPromptError").hidden = true;
    openDialog($("#planPromptDialog"));
    $("#planMinutesInput").focus();
    $("#planMinutesInput").select();
  }

  window.completeTodayPlanTask = async function completeTodayPlanTask(taskId, actualMinutes) {
    const task = currentPlanTask(taskId);
    const plan = state.todayPlan;
    if (!task || !plan) return;
    const minutes = Number(actualMinutes);
    if (!Number.isFinite(minutes) || minutes <= 0) {
      showToast("时长无效", "请输入大于 0 的分钟数。", "error");
      return;
    }
    try {
      const payload = await requestJSON(
        `/api/plan/sessions/${encodeURIComponent(plan.session_id)}/tasks/${encodeURIComponent(taskId)}/complete`,
        {
          method: "POST",
          body: JSON.stringify({ actual_minutes: Math.round(minutes) }),
        }
      );
      state.todayPlan = payload.plan;
      renderTodayPlan();
      const completed = payload.plan.status === "completed";
      const pendingBonus = Boolean(payload.xp?.plan_bonus_pending);
      showToast(
        completed ? "今日计划已完成" : "已完成一项",
        pendingBonus
          ? "今天还没有足够的实际学习经验，完成练习或复习后会发放计划奖励。"
          : payload.plan.adjustment_suggestion || `${plan.completed_tasks + 1} / ${plan.task_count} 项完成。`,
        "success"
      );
      window.applyXpPayload?.(payload.xp);
      void loadDashboard();
    } catch (error) {
      showToast("任务完成失败", error.message, "error");
    }
  }

  window.adjustTodayPlan = async function adjustTodayPlan(actualMinutes) {
    const plan = state.todayPlan;
    if (!plan) return;
    const minutes = Number(actualMinutes);
    if (!Number.isFinite(minutes) || minutes < 5 || minutes > 120) {
      showToast("目标无效", "请输入 5 到 120 分钟之间的整数。", "error");
      return;
    }
    try {
      const payload = await requestJSON("/api/plan/preferences", {
        method: "PATCH",
        body: JSON.stringify({
          daily_minutes: Math.round(minutes),
          goal: state.todayPlanPreferences?.goal || "balanced",
          rebuild_today: true,
          date: learningLocalDate(),
          timezone: learningTimezone(),
        }),
      });
      state.todayPlan = payload.plan;
      state.todayPlanPreferences = payload.preferences;
      renderTodayPlan();
      showToast("今日目标已调整", `计划总时长约 ${payload.plan.estimated_minutes} 分钟。`, "success");
    } catch (error) {
      showToast("调整目标失败", error.message, "error");
    }
  }

  window.submitPlanDialog = async function submitPlanDialog(event) {
    event.preventDefault();
    const minutes = Number($("#planMinutesInput").value);
    const minimum = state.planDialog.mode === "adjust" ? 5 : 1;
    if (!Number.isFinite(minutes) || minutes < minimum || minutes > 120) {
      $("#planPromptError").textContent = `请输入 ${minimum} 到 120 分钟之间的数字。`;
      $("#planPromptError").hidden = false;
      $("#planMinutesInput").focus();
      return;
    }
    const { mode, taskId } = state.planDialog;
    closeDialog($("#planPromptDialog"));
    if (mode === "adjust") {
      await adjustTodayPlan(minutes);
    } else {
      await completeTodayPlanTask(taskId, minutes);
    }
  }

  window.loadDashboard = async function loadDashboard() {
    if (state.dashboardLoading) return;
    state.dashboardLoading = true;
    try {
      const payload = await requestJSON("/api/dashboard/overview");
      state.dashboard = payload;
      state.profile = payload.profile
        ? { level: payload.level, ...payload.profile }
        : state.profile;
      renderDashboard();
    } catch (_) {
      $("#dashboardCards").innerHTML =
        '<div class="dashboard-placeholder">学习档案读取失败，请确认本地服务仍在运行。</div>';
    } finally {
      state.dashboardLoading = false;
    }
  }

  window.renderDashboard = function renderDashboard() {
    const data = state.dashboard;
    const container = $("#dashboardCards");
    if (!container) return;
    if (!data) {
      container.innerHTML =
        '<div class="dashboard-placeholder">正在读取个人学习档案…</div>';
      return;
    }
    const level = state.profile?.level || data.level || {};
    const learning = data.learning || {};
    const actions = data.actions || {};
    const reviews = (actions.review_vocab || []).slice(0, 5);
    const articles = (actions.recommended_articles || []).slice(0, 3);
    container.innerHTML = `
      ${window.levelShowcaseMarkup(level, state.profile || data.profile || {})}
      <article class="dashboard-card overview-card">
        <span class="section-kicker">LEARNING OVERVIEW</span>
        <div class="overview-metrics">
          <div><strong>${learning.streak_days || 0}</strong><span>连续学习天数</span></div>
          <div><strong>${learning.articles_7d || 0}</strong><span>7 天精读篇数</span></div>
          <div><strong>${learning.exercises_7d || 0}</strong><span>7 天练习数</span></div>
          <div><strong>${learning.mastered_vocab || 0}</strong><span>已掌握词汇</span></div>
          <div><strong>${learning.saved_vocab || 0}</strong><span>收藏词汇</span></div>
          <div><strong>${learning.saved_patterns || 0}</strong><span>收藏句型</span></div>
        </div>
      </article>
      <article class="dashboard-card actions-card">
        <span class="section-kicker">TODAY'S ACTIONS</span>
        <div class="action-group">
          <strong>今日复习词汇 <b>${learning.due_vocab || 0}</b></strong>
          ${reviews.length
            ? reviews.map((item) => `<button type="button" class="action-chip" data-go-notebook data-term="${escapeHTML(item.term)}">${escapeHTML(item.term)} <small>${escapeHTML(item.meaning || "")}</small></button>`).join("")
            : '<p class="action-empty">今天没有到期的词汇。</p>'}
        </div>
        <div class="action-group">
          <strong>推荐文章</strong>
          ${articles.length
            ? articles.map((article) => `<button type="button" class="action-chip" data-open-article="${escapeHTML(article.id)}">${escapeHTML(article.title)} <small>难度 ${Math.round(article.difficulty_score || 0)} · ${escapeHTML(difficultyFitLabel(article))}</small></button>`).join("")
            : '<p class="action-empty">暂无匹配当前水平的推荐。</p>'}
        </div>
      </article>`;
  }

  window.loadExtendedStats = async function loadExtendedStats() {
    try {
      const payload = await requestJSON("/api/stats/overview");
      state.extendedStats = payload.overview || null;
      renderExtendedStats();
      void loadWeeklyReport();
    } catch (_) {
      state.extendedStats = null;
    }
  }

  window.loadWeeklyReport = async function loadWeeklyReport() {
    try {
      const report = await requestJSON(
        "/api/stats/weekly-report?timezone=Asia%2FShanghai"
      );
      renderWeeklyReport(report);
    } catch (_) {
      $("#weeklyGuidance").innerHTML = "";
    }
  }

  window.renderWeeklyReport = function renderWeeklyReport(report) {
    if (!report) return;
    if (report.goals) {
      $("#weeklyGoalSessions").value = Number(report.goals.sessions || 0);
      $("#weeklyGoalMinutes").value = Number(report.goals.minutes || 0);
      $("#weeklyGoalVocab").value = Number(report.goals.vocab_reviews || 0);
    }
    const completion = report.completion || {};
    const goals = report.goals || {};
    const rows = [
      ["精读次数", completion.sessions || 0, goals.sessions || 0],
      ["学习分钟", completion.minutes || 0, goals.minutes || 0],
      ["复习词汇", completion.vocab_reviews || 0, goals.vocab_reviews || 0],
    ];
    const suggestions = (report.suggestions || []).map((suggestion) => `
      <div class="weekly-suggestion" data-weekly-route="${escapeHTML(suggestion.action?.route || "")}">
        <p>${escapeHTML(suggestion.text || "")}</p>
        <button class="subtle-button" type="button" data-weekly-action="${escapeHTML(suggestion.action?.route || "")}">${escapeHTML(suggestion.action?.label || "打开")}</button>
      </div>`).join("");
    const declining = (report.declining_question_types || []).map((row) => row.type).join("、");
    const forgotten = (report.repeatedly_forgotten_words || []).map((row) => row.term).join("、");
    const reread = (report.reread_candidates || []).map((row) => row.title).join("、");
    $("#weeklyGuidance").innerHTML = `
      <div class="weekly-completion">
        ${rows.map(([label, value, goal]) => `<span><strong>${value}/${goal}</strong>${escapeHTML(label)}</span>`).join("")}
      </div>
      ${declining ? `<p class="weekly-guidance-line"><strong>题型下滑：</strong>${escapeHTML(declining)}</p>` : ""}
      ${forgotten ? `<p class="weekly-guidance-line"><strong>反复遗忘：</strong>${escapeHTML(forgotten)}</p>` : ""}
      ${reread ? `<p class="weekly-guidance-line"><strong>值得重读：</strong>${escapeHTML(reread)}</p>` : ""}
      ${suggestions
        ? `<div class="weekly-suggestions">${suggestions}</div>`
        : `<p class="weekly-guidance-empty">${escapeHTML(report.message || "尚不足以形成建议；先完成一次精读或复习。")}</p>`}`;
  }

  window.saveWeeklyGoals = async function saveWeeklyGoals() {
    try {
      const payload = await requestJSON("/api/stats/weekly-goals", {
        method: "PATCH",
        body: JSON.stringify({
          sessions: Number($("#weeklyGoalSessions").value || 0),
          minutes: Number($("#weeklyGoalMinutes").value || 0),
          vocab_reviews: Number($("#weeklyGoalVocab").value || 0),
          timezone: "Asia/Shanghai",
        }),
      });
      showToast("周目标已保存", "本周学习报告会按新目标计算完成度。", "success");
      await loadWeeklyReport();
    } catch (error) {
      showToast("保存周目标失败", error.message, "error");
    }
  }

  window.renderExtendedStats = function renderExtendedStats() {
    const overview = state.extendedStats;
    if (!overview) return;
    renderLearningLevel();
    const typeChart = $("#typeAccuracyChart");
    if (typeChart) {
      const entries = Object.entries(overview.accuracy_by_type_7d || {});
      if (entries.length) {
        typeChart.innerHTML = barRows(
          entries.map(([type, item]) => ({
            label: type,
            value: Number(item.accuracy || 0),
            display: `${item.done || 0} 题 · ${Math.round(Number(item.accuracy || 0) * 100)}%`,
          })),
          { color: "var(--teal)" }
        );
      } else {
        typeChart.innerHTML = '<div class="chart-empty">完成练习后这里会显示各题型正确率。</div>';
      }
    }
    const weekly = overview.weekly_report;
    const report = $("#weeklyReport");
    if (report && weekly) {
      const total = Math.max(1, weekly.exercises || 0);
      const accuracy = Math.round((weekly.correct / total) * 100);
      report.innerHTML = `
        <div class="report-metrics">
          <div><strong>${weekly.articles || 0}</strong><span>精读篇数</span></div>
          <div><strong>${weekly.exercises || 0}</strong><span>练习道数</span></div>
          <div><strong>${accuracy}%</strong><span>正确率</span></div>
          <div><strong>${weekly.vocab_reviewed || 0}</strong><span>复习词汇</span></div>
          <div><strong>${weekly.reading_minutes || 0}</strong><span>阅读分钟</span></div>
        </div>
        <p>${weekly.exercises
          ? `本周完成 ${weekly.exercises} 道练习，正确率 ${accuracy}%。${accuracy >= 80 ? "保持节奏，可以尝试更高难度的文章。" : accuracy >= 60 ? "正确率稳步提升，注意复习错题。" : "建议放慢节奏，先巩固本周出现的表达。"}`
          : "本周还没有练习记录。打开一篇精读，从段落练习开始。"}</p>`;
    }
  }
