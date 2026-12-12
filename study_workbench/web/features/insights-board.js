/** Unified board for AI conversations and annotations across all articles. */
  const CONVERSATION_CONFIDENCE_LABELS = {
    low: "低置信度",
    medium: "中等置信度",
    high: "高置信度",
  };
  function insightsState() {
    return state.insights;
  }

  function findBoardArticle(articleUid) {
    return (
      state.articles.find(
        (item) =>
          item.article_uid === articleUid ||
          item.id === articleUid
      ) || null
    );
  }

  function boardArticleTitle(articleUid) {
    const article = findBoardArticle(articleUid);
    return article ? articleTitle(article) : String(articleUid || "未知文章");
  }

  window.showInsightsView = function showInsightsView({
    updateHistory = true,
  } = {}) {
    setImmersiveMode(false);
    closeQaDrawer({ reset: true, restoreFocus: false });
    closeAnnotationDrawer({ reset: true, restoreFocus: false });
    state.view = "insights";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("insightsView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "学习看板";
    document.title = "学习看板 · Margin";
    if (updateHistory && window.location.hash !== "#/insights") {
      history.pushState({}, "", "#/insights");
    }
    closeMobileSidebar();
    void loadInsightsBoard();
  }

  async function loadInsightsBoard() {
    const panel = insightsState();
    if (panel.loading) return;
    panel.loading = true;
    panel.error = "";
    renderInsightsBoard();
    const results = await Promise.allSettled([
      requestJSON("/api/qa/history?limit=100"),
      requestJSON("/api/annotations/all"),
    ]);
    if (results[0].status === "fulfilled") {
      panel.conversations = Array.isArray(results[0].value.conversations)
        ? results[0].value.conversations
        : [];
    }
    if (results[1].status === "fulfilled") {
      panel.annotations = Array.isArray(results[1].value.annotations)
        ? results[1].value.annotations
        : [];
    }
    panel.error = results
      .filter((result) => result.status === "rejected")
      .map((result) => result.reason?.message || "读取失败")
      .join("；");
    panel.loading = false;
    renderInsightsBoard();
  }

  function conversationFirstQuestion(conversation) {
    const first = Array.isArray(conversation.turns)
      ? conversation.turns[0]
      : null;
    return String(first?.question || "未命名对话");
  }

  function renderInsightsBoard() {
    const panel = insightsState();
    const conversations = panel.conversations;
    const annotations = panel.annotations;
    $("#insightsQaSummary").textContent = panel.loading
      ? "正在读取…"
      : conversations.length
        ? `${conversations.length} 个对话 · 数据保存在本机`
        : "还没有 AI 问答对话";
    $("#insightsAnnotationsSummary").textContent = panel.loading
      ? "正在读取…"
      : annotations.length
        ? `${annotations.length} 条批注 · 数据保存在本机`
        : "还没有批注";
    $("#insightsQaList").innerHTML = conversations.length
      ? conversations
          .map(
            (conversation) => `
              <div class="insights-row">
                <span class="insights-row-copy">
                  <strong>${escapeHTML(boardArticleTitle(conversation.article_uid))} · 第 ${Number(conversation.paragraph_index) + 1} 段</strong>
                  <small>${escapeHTML(formatDate(conversation.created_at))} · ${Number(conversation.turns?.length || 0)} 轮 · ${escapeHTML(conversationFirstQuestion(conversation))}</small>
                </span>
                <span class="insights-row-actions">
                  <button class="secondary-button" type="button"
                          data-insights-open-conversation="${escapeHTML(conversation.thread_id)}">继续对话</button>
                </span>
              </div>`
          )
          .join("")
      : '<div class="insights-empty">在精读页的“AI 问答”里提问后，对话会出现在这里。</div>';
    $("#insightsAnnotationList").innerHTML = annotations.length
      ? annotations
          .map(
            (annotation) => `
              <div class="insights-row">
                <span class="insights-row-copy">
                  <strong>${escapeHTML(boardArticleTitle(annotation.article_uid))} · 第 ${Number(annotation.paragraph_index) + 1} 段</strong>
                  <blockquote>${escapeHTML(annotation.quote || "")}</blockquote>
                  <small>${escapeHTML(formatDate(annotation.updated_at || annotation.created_at))} · ${escapeHTML(annotation.color_label || "批注")}${annotation.note ? ` · ${escapeHTML(annotation.note.slice(0, 60))}` : ""}</small>
                </span>
                <span class="insights-row-actions">
                  <button class="annotation-locate-button" type="button"
                          data-insights-open-annotation="${escapeHTML(annotation.annotation_id)}"
                          aria-label="打开并定位批注" title="打开并定位">
                    <svg aria-hidden="true"><use href="#i-arrow-up-right"/></svg>
                  </button>
                </span>
              </div>`
          )
          .join("")
      : '<div class="insights-empty">在精读页选中原文做批注后，批注会出现在这里。</div>';
  }

  window.openArticleConversation = function openArticleConversation(conversation) {
    if (!conversation) return;
    const article = findBoardArticle(conversation.article_uid);
    if (!article) {
      showToast("找不到文章", "文章文件可能已被移动，请刷新文章库。", "error");
      return;
    }
    selectArticle(article.id, { historyMode: "replace", force: true });
    openQaDrawer({
      paragraphIndex: Math.max(0, Number(conversation.paragraph_index) || 0),
      focus: false,
    });
    void window.openQaConversation(conversation.thread_id);
  };

  window.openArticleAnnotation = async function openArticleAnnotation(annotation) {
    if (!annotation) return;
    const article = findBoardArticle(annotation.article_uid);
    if (!article) {
      showToast("找不到文章", "文章文件可能已被移动，请刷新文章库。", "error");
      return;
    }
    selectArticle(article.id, { historyMode: "replace", force: true });
    await loadAnnotations(article.id, { silent: true });
    focusAnnotation(annotation.annotation_id);
    const frame = $("#studyFrame");
    window.setTimeout(() => {
      frame?.contentWindow?.postMessage(
        {
          type: "periodical-annotation-focus",
          annotation_id: annotation.annotation_id,
        },
        window.location.origin
      );
    }, 700);
  };

  function openConversationFromBoard(threadId) {
    const conversation = insightsState().conversations.find(
      (item) => item.thread_id === threadId
    );
    void window.openArticleConversation(conversation);
  }

  function openAnnotationFromBoard(annotationId) {
    const annotation = insightsState().annotations.find(
      (item) => item.annotation_id === annotationId
    );
    void window.openArticleAnnotation(annotation);
  }

  window.showConversationView = function showConversationView({
    updateHistory = true,
    articleUid = "",
    threadId = "",
  } = {}) {
    const drawer = state.qaPanel;
    const drawerUid = drawer.articleId
      ? (state.articles.find((item) => item.id === drawer.articleId)
          ?.article_uid ||
          drawer.articleId)
      : "";
    const currentArticleUid =
      articleUid ||
      drawerUid ||
      state.activeArticle?.article_uid ||
      state.activeArticle?.id ||
      "";
    const drawerHadSession =
      Boolean(drawer.articleId) &&
      (Boolean(drawer.threadId) || Boolean(drawer.turns.length));
    if (drawerHadSession) {
      // Migrate the drawer session into the page session instead of resetting
      // it, so the expanded page can continue the same conversation.
      const session = state.insights.conversationSession;
      session.articleUid = drawerUid;
      session.paragraphIndex = drawer.paragraphIndex;
      session.selection = drawer.selection;
      session.selectionParagraphIndex = drawer.selectionParagraphIndex;
      session.threadId = drawer.threadId;
      session.turns = drawer.turns.slice();
      session.memory = drawer.memory || null;
    }
    setImmersiveMode(false);
    closeQaDrawer({ reset: false, restoreFocus: false });
    closeAnnotationDrawer({ reset: true, restoreFocus: false });
    state.view = "conversations";
    state.activeId = "";
    state.activeArticle = null;
    insightsState().conversationArticle = currentArticleUid;
    insightsState().conversationSelected = String(threadId || "");
    showMainView("conversationView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "对话";
    document.title = "对话 · Margin";
    if (updateHistory && window.location.hash !== "#/conversations") {
      history.pushState({}, "", "#/conversations");
    }
    closeMobileSidebar();
    void loadConversationHistory().then(() =>
      window.openConversationSession?.({
        articleUid: currentArticleUid,
        threadId:
          threadId ||
          (drawerHadSession ? drawer.threadId : ""),
      })
    );
  }

  window.refreshConversationBoard = async function refreshConversationBoard() {
    await loadConversationHistory();
  }

  async function loadConversationHistory() {
    const panel = insightsState();
    panel.loading = true;
    renderConversationView();
    try {
      const payload = await requestJSON("/api/qa/history?limit=200");
      panel.conversations = Array.isArray(payload.conversations)
        ? payload.conversations
        : [];
      panel.error = "";
    } catch (error) {
      panel.error = error.message;
    } finally {
      panel.loading = false;
      renderConversationView();
    }
  }

  function conversationSearchText(conversation) {
    return [
      boardArticleTitle(conversation.article_uid),
      ...(conversation.turns || []).flatMap((turn) => [
        turn.question || "",
        turn.answer || "",
      ]),
    ]
      .join(" ")
      .toLowerCase();
  }

  function conversationChatTurnMarkup(turn, index) {
    const scopeLabel = turn.scope === "selected_passage" ? "选区提问" : "整段提问";
    const pending = Boolean(turn.pending);
    const failed = pending && Boolean(turn.failed);
    const answer = pending
      ? `
        <div class="conversation-answer ${failed ? "is-failed" : "is-pending"}" aria-live="polite">
          <span>AI</span>
          <div>
            <div class="conversation-answer-badges">
              <b>${failed ? "提交未完成" : "等待回答"}</b>
              <em>${scopeLabel}</em>
            </div>
            <p class="conversation-answer-status">${
              failed
                ? escapeHTML(turn.error || "回答失败，请再次提交。").replace(/\n/g, "<br>")
                : "正在组织回答…"
            }</p>
          </div>
        </div>`
      : `
        <div class="conversation-answer">
          <span>AI</span>
          <div>
            <div class="conversation-answer-badges">
              <b>${escapeHTML(CONVERSATION_CONFIDENCE_LABELS[turn.confidence] || turn.confidence || "回答")}</b>
              ${turn.cache_hit ? "<em>缓存命中</em>" : ""}
              ${turn.external_context_needed ? "<em>含外部背景</em>" : "<em>基于原文</em>"}
              <em>${scopeLabel}</em>
            </div>
            <p>${escapeHTML(turn.answer || "").replace(/\n/g, "<br>")}</p>
            <footer>
              <span class="conversation-citations">${(turn.evidence_paragraphs || [])
                .map((number) => `<b>P${Number(number)}</b>`)
                .join(" ")}</span>
              <span>${escapeHTML(turn.model || turn.model_id || "模型")}${turn.cache_hit ? " · 本次费用 0" : turn.estimated_cost != null ? ` · ${escapeHTML(turn.currency || "USD")} ${Number(turn.estimated_cost).toFixed(6)}` : ""}</span>
            </footer>
          </div>
        </div>`;
    return `
      <section class="conversation-turn conversation-chat-turn ${pending ? "is-pending-turn" : ""}"
               data-turn-index="${index}">
        <div class="conversation-question">
          <span>你</span>
          <div>
            ${
              turn.selected_passage?.quote
                ? `<blockquote class="conversation-turn-quote">${escapeHTML(
                    turn.selected_passage.quote
                  )}</blockquote>`
                : ""
            }
            <p>${escapeHTML(turn.question || "")}</p>
          </div>
        </div>
        ${answer}
      </section>`;
  }

  window.conversationChatTurnMarkup = conversationChatTurnMarkup;
  window.renderConversationView = renderConversationView;

  function currentConversationFromSession(panel) {
    const session = state.insights.conversationSession;
    if (!session?.articleUid) return null;
    const pending = Boolean(session.pendingTurn);
    const selectedCurrentThread =
      Boolean(session.threadId) &&
      panel.conversationSelected === session.threadId;
    const pendingNewConversation = pending && !session.threadId;
    if (!pendingNewConversation && !selectedCurrentThread) return null;
    const turns = Array.isArray(session.turns) ? session.turns.slice() : [];
    if (pending) turns.push(session.pendingTurn);
    if (!turns.length) return null;
    const known = (panel.conversations || []).find(
      (item) => item.thread_id === session.threadId
    );
    return {
      thread_id: session.threadId || "__pending_conversation__",
      article_uid: session.articleUid,
      paragraph_index: Math.max(0, Number(session.paragraphIndex) || 0),
      created_at: known?.created_at || new Date().toISOString(),
      turns,
      memory: session.memory,
      _pending: pending,
    };
  }

  function renderConversationView() {
    const panel = insightsState();
    const list = $("#conversationList");
    const filter = $("#conversationArticleFilter");
    if (!list || !filter) return;
    const conversations = panel.conversations || [];
    const articleIds = Array.from(
      new Set(conversations.map((item) => item.article_uid).filter(Boolean))
    );
    filter.innerHTML =
      '<option value="">全部文章</option>' +
      articleIds
        .map(
          (uid) =>
            `<option value="${escapeHTML(uid)}">${escapeHTML(boardArticleTitle(uid))}</option>`
        )
        .join("");
    filter.value = panel.conversationArticle;
    const query = panel.conversationQuery.trim().toLowerCase();
    const filtered = conversations.filter((conversation) => {
      if (
        panel.conversationArticle &&
        conversation.article_uid !== panel.conversationArticle
      ) {
        return false;
      }
      return !query || conversationSearchText(conversation).includes(query);
    });
    const selected =
      currentConversationFromSession(panel) ||
      filtered.find(
        (conversation) => conversation.thread_id === panel.conversationSelected
      ) || filtered[0] || null;
    panel.conversationSelected = selected?.thread_id || "";
    $("#conversationHistoryCount").textContent = `${formatNumber(filtered.length)} 个会话`;
    list.innerHTML = filtered
      .map((conversation) => {
        const turns = Array.isArray(conversation.turns) ? conversation.turns : [];
        const active = conversation.thread_id === panel.conversationSelected;
        return `
          <button class="conversation-history-item ${active ? "is-active" : ""}"
                  type="button" data-conversation-select="${escapeHTML(conversation.thread_id)}"
                  aria-pressed="${active}">
            <strong>${escapeHTML(boardArticleTitle(conversation.article_uid))} · P${Number(conversation.paragraph_index) + 1}</strong>
            <small>${escapeHTML(formatDate(conversation.created_at))} · ${formatNumber(turns.length)} 轮 · ${escapeHTML(turns[0]?.question || "未命名对话")}</small>
          </button>`;
      })
      .join("");
    const chat = $("#conversationChat");
    const chatHeader = $("#conversationChatHeader");
    const footer = $("#conversationChatFooter");
    if (selected) {
      const turns = Array.isArray(selected.turns) ? selected.turns : [];
      const memory =
        selected.memory &&
        typeof selected.memory === "object" &&
        selected.memory.summary
          ? selected.memory
          : null;
      const pendingSelection = Boolean(selected._pending);
      chatHeader.innerHTML = `
        <div>
          <strong>${escapeHTML(boardArticleTitle(selected.article_uid))} · P${Number(selected.paragraph_index) + 1}</strong>
          <small>${
            pendingSelection
              ? `新对话进行中 · ${formatNumber(turns.length)} 轮`
              : `${escapeHTML(formatDate(selected.created_at))} · ${formatNumber(turns.length)} 轮问答`
          }</small>
        </div>
        ${
          memory
            ? `<details class="conversation-memory-badge">
                 <summary>已压缩 ${formatNumber(Number(memory.covered_count) || 0)} 轮</summary>
                 <p>${escapeHTML(memory.summary)}</p>
               </details>`
            : ""
        }`;
      chat.innerHTML = turns
        .map((turn, index) => conversationChatTurnMarkup(turn, index))
        .join("");
      const pendingWithoutThread =
        pendingSelection && selected.thread_id === "__pending_conversation__";
      footer.hidden = pendingWithoutThread;
      if (pendingWithoutThread) {
        delete $("#conversationContinue").dataset.threadId;
      } else {
        $("#conversationContinue").dataset.threadId = selected.thread_id;
      }
    } else {
      chatHeader.innerHTML = `
        <div>
          <strong>选择一段对话</strong>
        </div>`;
      chat.innerHTML = '<p class="conversation-chat-placeholder">选择一段对话</p>';
      footer.hidden = true;
      delete $("#conversationContinue").dataset.threadId;
    }
    const empty = $("#conversationEmpty");
    empty.hidden = panel.loading || filtered.length > 0;
    const hasAnyConversations = conversations.length > 0;
    empty.querySelector("strong").textContent = panel.loading
      ? "正在读取"
      : panel.error
        ? "读取失败"
        : hasAnyConversations
          ? "没有匹配结果"
          : "暂无对话";
    empty.querySelector("p").textContent =
      panel.error ||
      (hasAnyConversations
        ? "调整搜索或文章筛选。"
        : "在原文提问后，完整问答会显示在这里。");
  }

  window.openConversationThread = function openConversationThread(threadId) {
    openConversationFromBoard(threadId);
  }

  async function deleteConversationThread() {
    const threadId = insightsState().conversationSelected;
    if (!threadId) return;
    if (!window.confirm("删除这段对话及其全部轮次？此操作不会影响文章与批注。")) {
      return;
    }
    try {
      await requestJSON(`/api/qa/threads/${encodeURIComponent(threadId)}`, {
        method: "DELETE",
      });
      insightsState().conversationSelected = "";
      await loadConversationHistory();
      showToast("对话已删除", "文章、批注和词汇数据保持不变。", "success", 2600);
    } catch (error) {
      showToast("删除对话失败", error.message, "error");
    }
  }

  $("#refreshInsightsBoard")?.addEventListener("click", () =>
    loadInsightsBoard()
  );
  $("#insightsQaList")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-insights-open-conversation]");
    if (button) openConversationFromBoard(button.dataset.insightsOpenConversation);
  });
  $("#insightsAnnotationList")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-insights-open-annotation]");
    if (button) void openAnnotationFromBoard(button.dataset.insightsOpenAnnotation);
  });
  $("#insightsNewConversation")?.addEventListener("click", () => {
    if (!state.articles.length) {
      showToast("还没有文章", "先开始一篇精读，再进行问答。", "error");
      return;
    }
    const first = state.articles[0];
    selectArticle(first.id, { historyMode: "replace", force: true });
    openQaDrawer({ paragraphIndex: 0, reset: true, focus: true });
  });
  $("#refreshConversationHistory")?.addEventListener("click", () =>
    loadConversationHistory()
  );
  $("#conversationSearch")?.addEventListener("input", (event) => {
    insightsState().conversationQuery = event.target.value;
    renderConversationView();
  });
  $("#conversationArticleFilter")?.addEventListener("change", (event) => {
    insightsState().conversationArticle = event.target.value;
    renderConversationView();
  });
  $("#conversationList")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-conversation-select]");
    if (!button) return;
    insightsState().conversationSelected = button.dataset.conversationSelect;
    const conversation = insightsState().conversations.find(
      (item) => item.thread_id === button.dataset.conversationSelect
    );
    if (conversation) {
      void window.openConversationSession?.({
        articleUid: conversation.article_uid,
        threadId: conversation.thread_id,
      });
    }
    renderConversationView();
  });
  $("#conversationContinue")?.addEventListener("click", (event) => {
    const threadId = event.currentTarget.dataset.threadId;
    if (threadId) openConversationFromBoard(threadId);
  });
  $("#conversationDelete")?.addEventListener("click", () =>
    deleteConversationThread()
  );
  $("#conversationNewChat")?.addEventListener("click", () => {
    const article =
      state.articles.find(
        (item) =>
          item.article_uid === insightsState().conversationArticle ||
          item.id === insightsState().conversationArticle
      ) || state.articles[0];
    if (!article) {
      showToast("还没有文章", "先开始一篇精读，再进行问答。", "error");
      return;
    }
    selectArticle(article.id, { historyMode: "replace", force: true });
    openQaDrawer({ paragraphIndex: 0, reset: true, focus: true });
  });
