/** Article-grounded AI question drawer with citations, estimates, unlimited
    follow-ups, locally persisted conversation history, and cross-view jumps. */
  const QA_CONFIDENCE_LABELS = {
    low: "低置信度",
    medium: "中等置信度",
    high: "高置信度",
  };

  function qaPanel() {
    return state.qaPanel;
  }

  function normalizeQaSelection(selection) {
    if (!selection || typeof selection !== "object") return null;
    const quote = String(selection.quote || "").replace(/\s+/g, " ").trim();
    if (!quote) return null;
    const start = Math.max(0, Number(selection.start_offset) || 0);
    return {
      quote,
      text_kind: selection.text_kind === "cn" ? "cn" : "en",
      start_offset: start,
      end_offset: Math.max(start, Number(selection.end_offset) || start),
    };
  }

  function sameQaSelection(left, right) {
    if (!left || !right) return left === right;
    return (
      left.quote === right.quote &&
      left.text_kind === right.text_kind &&
      Number(left.start_offset) === Number(right.start_offset) &&
      Number(left.end_offset) === Number(right.end_offset)
    );
  }

  window.normalizeQaSelection = normalizeQaSelection;
  window.sameQaSelection = sameQaSelection;

  function qaArticleUid() {
    const article = state.activeArticle;
    return String(article?.article_uid || article?.id || "");
  }

  function qaConversationLabel(conversation) {
    const first = Array.isArray(conversation.turns) ? conversation.turns[0] : null;
    const question = String(first?.question || "未命名对话").slice(0, 26);
    const when = formatDate(conversation.created_at || first?.created_at || "");
    const paragraph = Number(conversation.paragraph_index) + 1;
    return `${when || "—"} · P${paragraph} · ${question}`;
  }

  function renderQaHistoryBar() {
    const panel = qaPanel();
    const bar = $("#qaHistoryBar");
    const select = $("#qaConversationSelect");
    if (!bar || !select) return;
    const conversations = Array.isArray(panel.history) ? panel.history : [];
    bar.hidden = !panel.articleId || !conversations.length;
    select.innerHTML =
      '<option value="">新对话</option>' +
      conversations
        .map(
          (conversation) =>
            `<option value="${escapeHTML(conversation.thread_id)}">${escapeHTML(
              qaConversationLabel(conversation)
            )}</option>`
        )
        .join("");
    const active = conversations.find(
      (conversation) => conversation.thread_id === panel.threadId
    );
    select.value = active ? active.thread_id : "";
    $("#qaHistorySummary").textContent = panel.historyLoading
      ? "正在读取…"
      : conversations.length
        ? `${conversations.length} 个历史对话`
        : "暂无历史对话";
  }

  async function loadQaHistory({ quiet = false } = {}) {
    const panel = qaPanel();
    if (!panel.articleId) return;
    const articleUid = qaArticleUid();
    const sequence = ++panel.historySeq;
    panel.historyLoading = true;
    renderQaHistoryBar();
    try {
      const payload = await requestJSON(
        `/api/qa/history?article_uid=${encodeURIComponent(articleUid)}`
      );
      if (sequence !== panel.historySeq || panel.articleId !== state.activeId) return;
      panel.history = Array.isArray(payload.conversations)
        ? payload.conversations
        : [];
      panel.historyLoading = false;
      renderQaHistoryBar();
    } catch (error) {
      if (sequence !== panel.historySeq) return;
      panel.historyLoading = false;
      renderQaHistoryBar();
      if (!quiet) {
        showToast("无法读取历史对话", error.message, "error");
      }
    }
  }

  async function openQaConversation(threadId) {
    const panel = qaPanel();
    const requested = String(threadId || "").trim();
    if (!requested) {
      startNewQaConversation({ focusInput: false });
      return;
    }
    if (panel.busy) {
      showToast("请稍候", "当前回答生成中，完成后可再切换对话。", "error");
      return;
    }
    try {
      const payload = await requestJSON(
        `/api/qa/thread?thread_id=${encodeURIComponent(requested)}`
      );
      if (panel.articleId !== state.activeId) return;
      const thread = payload.thread || {};
      panel.threadId = requested;
      panel.turns = Array.isArray(thread.turns) ? thread.turns : [];
      panel.pendingTurn = null;
      panel.paragraphIndex = Math.max(
        0,
        Number(thread.paragraph_index) || 0
      );
      panel.selection =
        thread.selected_passage &&
        typeof thread.selected_passage === "object"
          ? normalizeQaSelection(thread.selected_passage)
          : null;
      panel.selectionParagraphIndex = panel.selection
        ? panel.paragraphIndex
        : -1;
      panel.memory =
        thread.memory &&
        typeof thread.memory === "object" &&
        thread.memory.summary
          ? {
              summary: String(thread.memory.summary || ""),
              covered_count: Number(thread.memory.covered_count) || 0,
            }
          : null;
      panel.paragraphContext = null;
      panel.contextLoading = false;
      panel.contextError = "";
      panel.paragraphCollapsed = true;
      panel.estimate = null;
      panel.question = "";
      panel.error = "";
      $("#qaQuestionInput").value = "";
      renderQaHistoryBar();
      void loadQaParagraphContext(state.activeId, panel.paragraphIndex);
      renderQaDrawer();
    } catch (error) {
      panel.error = `无法打开历史对话：${error.message}`;
      renderQaDrawer();
    }
  }
  window.openQaConversation = openQaConversation;

  window.startNewQaConversation = function startNewQaConversation({
    focusInput = true,
  } = {}) {
    const panel = qaPanel();
    if (panel.busy) {
      showToast("请稍候", "当前回答生成中，完成后可再开新对话。", "error");
      return;
    }
    panel.threadId = "";
    panel.turns = [];
    panel.pendingTurn = null;
    panel.selection = null;
    panel.selectionParagraphIndex = -1;
    panel.memory = null;
    panel.estimate = null;
    panel.question = "";
    panel.error = "";
    panel.paragraphContext = null;
    panel.contextLoading = false;
    panel.contextError = "";
    panel.paragraphCollapsed = true;
    $("#qaQuestionInput").value = "";
    renderQaHistoryBar();
    renderQaParagraphContext();
    renderQaDrawer();
    void loadQaParagraphContext(state.activeId, panel.paragraphIndex);
    if (focusInput) {
      window.requestAnimationFrame(() =>
        $("#qaQuestionInput")?.focus({ preventScroll: true })
      );
    }
  }

  function renderQaParagraphContext() {
    const panel = qaPanel();
    const section = $("#qaCurrentParagraph");
    if (!section) return;
    section.hidden = !panel.articleId;
    section.classList.toggle("is-collapsed", Boolean(panel.paragraphCollapsed));
    const context =
      panel.paragraphContext &&
      panel.paragraphContext.paragraphIndex === panel.paragraphIndex
        ? panel.paragraphContext
        : null;
    $("#qaCurrentParagraphHeading").textContent = `当前段落 · P${panel.paragraphIndex + 1}`;
    $("#qaCurrentParagraphTopic").textContent = context
      ? context.topic || `第 ${context.number} 段`
      : "";
    $("#qaCurrentParagraphEn").textContent = panel.contextLoading
      ? "正在读取当前段落…"
      : panel.contextError
        ? panel.contextError
        : context?.en || "";
    const selected = panel.selection;
    const selectedBox = $("#qaSelectedPassage");
    selectedBox.hidden = !selected;
    $("#qaSelectedPassageText").textContent = selected?.quote || "";
    const translation = $("#qaCurrentParagraphTranslation");
    const chinese = $("#qaCurrentParagraphCn");
    chinese.textContent = context?.cn || "";
    translation.hidden = !context?.cn;
    translation.open = false;
    $("#qaLocateCurrentParagraph").disabled = !context;
    const toggle = $("#qaToggleParagraph");
    if (toggle) {
      toggle.textContent = panel.paragraphCollapsed ? "展开原文" : "收起原文";
      toggle.setAttribute(
        "aria-expanded",
        String(!panel.paragraphCollapsed)
      );
    }
    $("#qaContextLabel").textContent = selected
      ? `P${panel.paragraphIndex + 1} · 围绕选区`
      : `P${panel.paragraphIndex + 1} · 围绕当前段落`;
  }

  async function loadQaParagraphContext(articleId, paragraphIndex) {
    const panel = qaPanel();
    const sequence = ++panel.contextRequestSeq;
    panel.contextLoading = true;
    panel.contextError = "";
    panel.paragraphContext = null;
    renderQaParagraphContext();
    try {
      const payload = await requestJSON(
        `/api/articles/${encodeURIComponent(articleId)}`
      );
      if (sequence !== panel.contextRequestSeq || panel.articleId !== state.activeId) {
        return;
      }
      // The drawer moved to another paragraph while this request was in
      // flight: drop the stale response and load the paragraph we actually
      // need now instead of leaving the card stuck on "正在读取当前段落…".
      if (panel.paragraphIndex !== paragraphIndex) {
        panel.contextLoading = false;
        void loadQaParagraphContext(state.activeId, panel.paragraphIndex);
        return;
      }
      const paragraph = payload.data?.paragraphs?.[paragraphIndex];
      if (!paragraph) {
        throw new Error("文章中没有这个段落");
      }
      panel.paragraphContext = {
        paragraphIndex,
        number: Number(paragraph.index) || paragraphIndex + 1,
        topic: String(paragraph.topic || ""),
        en: String(paragraph.en || ""),
        cn: String(paragraph.cn || ""),
      };
      panel.contextLoading = false;
      panel.contextError = "";
      renderQaParagraphContext();
    } catch (error) {
      if (sequence !== panel.contextRequestSeq || panel.articleId !== state.activeId) {
        return;
      }
      if (panel.paragraphIndex !== paragraphIndex) {
        panel.contextLoading = false;
        void loadQaParagraphContext(state.activeId, panel.paragraphIndex);
        return;
      }
      panel.contextLoading = false;
      panel.contextError = `无法读取当前段落：${error.message}`;
      renderQaParagraphContext();
    }
  }

  function qaCurrentQuestion() {
    return String($("#qaQuestionInput")?.value || "").trim();
  }

  function qaEvidenceMarkup(turn) {
    const evidence = Array.isArray(turn.evidence_paragraphs)
      ? turn.evidence_paragraphs
      : [];
    if (!evidence.length) return "";
    return `
      <div class="qa-citations" aria-label="回答引用段落">
        <span>引用</span>
        ${evidence
          .map(
            (number) =>
              `<button type="button" data-qa-evidence="${Number(number)}">P${Number(number)}</button>`
          )
          .join("")}
      </div>`;
  }

  function qaTurnMarkup(turn) {
    const pending = Boolean(turn.pending);
    const failed = pending && Boolean(turn.failed);
    const answer = pending
      ? `
        <div class="qa-ai-answer ${failed ? "is-failed" : "is-pending"}">
          <header>
            <span class="qa-ai-label"><svg aria-hidden="true"><use href="#i-spark"/></svg> AI 回答</span>
            <span class="qa-scope-badge ${turn.scope === "selected_passage" ? "is-selection" : ""}">
              ${turn.scope === "selected_passage" ? "选区提问" : "整段提问"}
            </span>
          </header>
          <p>${failed ? escapeHTML(turn.error || "回答失败，请再次提交。") : "正在阅读当前段落并组织回答…"}</p>
        </div>`
      : `
        <div class="qa-ai-answer ${turn.reliable === false ? "is-unreliable" : ""}">
          <header>
            <span class="qa-ai-label"><svg aria-hidden="true"><use href="#i-spark"/></svg> AI 回答</span>
            <span class="qa-confidence confidence-${escapeHTML(turn.confidence || "low")}">
              ${escapeHTML(QA_CONFIDENCE_LABELS[turn.confidence] || "低置信度")}
            </span>
            ${turn.external_context_needed ? '<span class="qa-context-badge">含外部背景</span>' : ""}
            ${turn.cache_hit
              ? '<span class="qa-cache-badge">已缓存</span>'
              : ""}
          </header>
          <p>${escapeHTML(turn.answer || "").replace(/\n/g, "<br>")}</p>
          ${turn.reliable === false
            ? `<div class="qa-unreliable-warning" role="alert">
                 <strong>此回答不可靠</strong>
                 <span>${escapeHTML(turn.warning || "回答没有引用原文中的有效段落。")}</span>
               </div>`
            : ""}
          ${qaEvidenceMarkup(turn)}
          <details class="qa-turn-details">
            <summary>回答信息</summary>
            <div>
              <span>${turn.scope === "selected_passage" ? "选区提问" : "整段提问"}</span>
              <span>${escapeHTML(turn.model || turn.model_id || "模型")}</span>
              <span>${turn.cache_hit ? "本次费用 0" : `${escapeHTML(turn.currency || "USD")} ${Number(turn.estimated_cost || 0).toFixed(6)}`}</span>
            </div>
          </details>
        </div>`;
    return `
      <article class="qa-turn ${pending ? (failed ? "is-failed-turn" : "is-pending-turn") : ""}">
        <div class="qa-user-question">
          <span>你</span>
          <p>${escapeHTML(turn.question || "")}</p>
        </div>
        ${answer}
      </article>`;
  }

  window.renderQaDrawer = function renderQaDrawer() {
    const panel = qaPanel();
    const article = state.activeArticle;
    const thread = $("#qaThread");
    if (!thread || !article) return;
    renderQaHistoryBar();
    $("#qaContextLabel").textContent = panel.selection
      ? `P${panel.paragraphIndex + 1} · 围绕选区`
      : `P${panel.paragraphIndex + 1} · 围绕当前段落`;
    const visibleTurns = panel.turns.slice();
    if (panel.pendingTurn) visibleTurns.push(panel.pendingTurn);
    const turns = visibleTurns.length
      ? visibleTurns.map(qaTurnMarkup).join("")
      : '<p class="qa-empty-line" id="qaEmptyState">围绕当前段落提问，回答会标注引用。</p>';
    const loading = panel.busy && !panel.pendingTurn
      ? `<div class="qa-loading" role="status">
           <span></span>
           <div><strong>正在阅读当前段落并组织回答</strong><small>完成后会显示引用和费用记录。</small></div>
         </div>`
      : "";
    thread.innerHTML = turns + loading;
    const error = $("#qaError");
    error.textContent = panel.error || "";
    error.hidden = !panel.error;
    const input = $("#qaQuestionInput");
    const submit = $("#submitQaQuestion");
    input.disabled = panel.busy;
    submit.disabled =
      panel.busy ||
      panel.estimating ||
      !qaCurrentQuestion() ||
      !panel.estimate;
    submit.innerHTML =
      panel.busy
        ? "正在生成…"
        : "提问";
    const estimate = $("#qaEstimateText");
    $("#qaEstimate").hidden =
      !panel.question && !panel.estimate && !panel.estimating;
    if (panel.estimating) {
      estimate.textContent = "正在估算…";
    } else if (panel.estimate?.cache_hit) {
      estimate.textContent = "已命中缓存 · 本次费用 0";
    } else if (panel.estimate) {
      estimate.textContent =
        `${panel.estimate.estimated_input_tokens} + ${panel.estimate.estimated_output_tokens} tokens · ` +
        `${panel.estimate.currency} ${Number(panel.estimate.estimated_cost || 0).toFixed(6)}` +
        (panel.compressionPending
          ? ` · 将先压缩 ${panel.compressionPending.turns_to_compress} 轮历史`
          : "");
    } else {
      estimate.textContent = "";
    }
    const composerLabel = $("#qaComposerLabel");
    if (composerLabel) {
      composerLabel.textContent = panel.turns.length ? "继续追问" : "问这一段";
    }
    const memoryBadge = $("#qaMemoryBadge");
    if (memoryBadge) {
      const memory = panel.memory;
      memoryBadge.hidden = !memory?.summary;
      if (memory?.summary) {
        $("#qaMemoryCount").textContent = String(memory.covered_count);
        $("#qaMemorySummary").textContent = memory.summary;
      }
    }
    $("#qaEstimateModel").textContent =
      panel.estimate?.models?.[0]
        ? panel.estimate.models[0].name || panel.estimate.models[0].model || ""
        : "";
    if (panel.busy) {
      thread.scrollTop = thread.scrollHeight;
      thread.scrollIntoView({ block: "nearest" });
    }
  }

  window.openQaDrawer = function openQaDrawer({
    paragraphIndex = 0,
    focus = true,
    reset = false,
    selection = undefined,
  } = {}) {
    const drawer = $("#qaDrawer");
    if (!drawer || !state.activeArticle) return;
    const panel = qaPanel();
    const wasHidden = drawer.hidden;
    const requestedParagraph = Math.max(0, Number(paragraphIndex) || 0);
    // A selection only survives when it belongs to the requested paragraph;
    // otherwise it would anchor against the wrong text and 409 on the server.
    const requestedSelection =
      selection === undefined
        ? panel.articleId === state.activeId &&
          panel.selectionParagraphIndex === requestedParagraph
          ? panel.selection
          : null
        : normalizeQaSelection(selection);
    const selectionChanged = !sameQaSelection(
      panel.selection,
      requestedSelection
    );
    const paragraphChanged = panel.paragraphIndex !== requestedParagraph;
    if (drawer.hidden) panel.returnFocus = document.activeElement;
    if (wasHidden) panel.paragraphCollapsed = true;
    const switchingConversation =
      !reset &&
      panel.articleId === state.activeId &&
      Boolean(panel.threadId) &&
      (paragraphChanged || selectionChanged);
    if (
      panel.articleId !== state.activeId ||
      reset ||
      (panel.threadId && (paragraphChanged || selectionChanged))
    ) {
      panel.articleId = state.activeId;
      panel.paragraphIndex = requestedParagraph;
      panel.selection = requestedSelection;
      panel.selectionParagraphIndex = requestedSelection
        ? requestedParagraph
        : -1;
      panel.paragraphContext = null;
      panel.paragraphCollapsed = true;
      panel.contextLoading = false;
      panel.contextError = "";
      panel.threadId = "";
      panel.turns = [];
      panel.pendingTurn = null;
      panel.memory = null;
      panel.estimate = null;
      panel.question = "";
      panel.error = "";
      $("#qaQuestionInput").value = "";
      panel.history = [];
      void loadQaHistory({ quiet: true });
    } else {
      panel.paragraphIndex = requestedParagraph;
      panel.selection = requestedSelection;
      panel.selectionParagraphIndex = requestedSelection
        ? requestedParagraph
        : -1;
      if (!panel.history.length && !panel.historyLoading) {
        void loadQaHistory({ quiet: true });
      }
    }
    // A paragraph switch invalidates the cached context and any in-flight
    // context request, so the card can never show another paragraph's text.
    if (paragraphChanged) {
      panel.paragraphContext = null;
      panel.contextError = "";
      panel.contextLoading = false;
      panel.contextRequestSeq += 1;
    }
    closeAnnotationDrawer({ restoreFocus: false });
    drawer.hidden = false;
    document.body.classList.add("qa-drawer-open");
    $("#openQaDrawer")?.setAttribute("aria-expanded", "true");
    $("#immersiveOpenQa")?.setAttribute("aria-expanded", "true");
    const contextStale =
      !panel.paragraphContext ||
      panel.paragraphContext.paragraphIndex !== panel.paragraphIndex;
    if (contextStale) {
      void loadQaParagraphContext(state.activeId, panel.paragraphIndex);
    } else {
      renderQaParagraphContext();
    }
    renderQaDrawer();
    if (switchingConversation) {
      showToast(
        `已切换到 P${requestedParagraph + 1}`,
        "已开始新对话；之前的对话保留在历史中。",
        "info"
      );
    }
    if (focus) {
      window.requestAnimationFrame(() =>
        $("#qaQuestionInput")?.focus({ preventScroll: true })
      );
    }
  }

  window.openQaDrawerForParagraph = function openQaDrawerForParagraph(payload) {
    openQaDrawer({
      paragraphIndex: payload.paragraph_index,
      focus: true,
      selection: payload.selection || null,
    });
  }

  window.closeQaDrawer = function closeQaDrawer({
    reset = false,
    restoreFocus = true,
  } = {}) {
    const drawer = $("#qaDrawer");
    if (!drawer) return;
    const panel = qaPanel();
    drawer.hidden = true;
    document.body.classList.remove("qa-drawer-open");
    $("#openQaDrawer")?.setAttribute("aria-expanded", "false");
    $("#immersiveOpenQa")?.setAttribute("aria-expanded", "false");
    if (reset) {
      panel.threadId = "";
      panel.turns = [];
      panel.pendingTurn = null;
      panel.selection = null;
      panel.selectionParagraphIndex = -1;
      panel.memory = null;
      panel.paragraphContext = null;
      panel.paragraphCollapsed = false;
      panel.contextLoading = false;
      panel.contextError = "";
      panel.contextRequestSeq += 1;
      panel.estimate = null;
      panel.question = "";
      panel.error = "";
      if ($("#qaQuestionInput")) $("#qaQuestionInput").value = "";
    }
    const returnTarget = panel.returnFocus;
    panel.returnFocus = null;
    if (!restoreFocus) return;
    window.restoreFocusOrFallback(returnTarget, "#studyFrame");
  }

  async function requestQaEstimate() {
    const panel = qaPanel();
    const question = qaCurrentQuestion();
    const sequence = ++panel.estimateSeq;
    panel.question = question;
    panel.estimate = null;
    panel.error = "";
    if (!question) {
      panel.estimating = false;
      renderQaDrawer();
      return;
    }
    if (!apiReady()) {
      panel.estimating = false;
      panel.error = "原文问答需要模型配置。请先在设置中配置模型和 API Key。";
      renderQaDrawer();
      return;
    }
    panel.estimating = true;
    renderQaDrawer();
    try {
      const payload = await requestJSON("/api/qa", {
        method: "POST",
        body: JSON.stringify(
          qaSessionPayload(panel, qaArticleUid(), question, {
            estimateOnly: true,
          })
        ),
      });
      if (sequence !== panel.estimateSeq) return;
      panel.estimate = payload;
      panel.compressionPending =
        payload.history_compression && payload.history_compression.needed
          ? payload.history_compression
          : null;
      panel.estimating = false;
      renderQaDrawer();
    } catch (error) {
      if (sequence !== panel.estimateSeq) return;
      panel.estimating = false;
      panel.estimate = null;
      if (qaSessionIsContextConflict(error)) {
        const alreadyFresh = !panel.threadId && !panel.turns.length;
        qaSessionConflictReset(panel);
        panel.error = alreadyFresh
          ? "选中的原文已发生变化，请重新选择后再提问。"
          : panel.error;
        if (!alreadyFresh) {
          renderQaDrawer();
          void requestQaEstimate();
          return;
        }
      } else {
        panel.error = qaSessionErrorText(error, "费用估算失败");
      }
      renderQaDrawer();
    }
  }

  function scheduleQaEstimate() {
    const panel = qaPanel();
    window.clearTimeout(panel.estimateTimer);
    panel.estimateTimer = window.setTimeout(() => void requestQaEstimate(), 320);
  }

  async function submitQaQuestion(event) {
    event.preventDefault();
    const panel = qaPanel();
    const question = qaCurrentQuestion();
    if (!question || !panel.estimate || panel.busy) {
      return;
    }
    const sequence = ++panel.answerSeq;
    panel.pendingTurn = {
      question,
      scope: panel.selection ? "selected_passage" : "whole_paragraph",
      pending: true,
      failed: false,
      error: "",
    };
    panel.busy = true;
    panel.error = "";
    renderQaDrawer();
    try {
      const payload = await qaSessionSubmitAnswer(
        panel,
        qaArticleUid(),
        question
      );
      if (sequence !== panel.answerSeq) return;
      panel.threadId = payload.thread_id || panel.threadId;
      if (payload.selected_passage) {
        panel.selection = normalizeQaSelection(payload.selected_passage);
        panel.selectionParagraphIndex = panel.paragraphIndex;
      }
      if (payload.conversation_memory) {
        panel.memory = {
          summary: String(payload.conversation_memory.summary || ""),
          covered_count: Number(payload.conversation_memory.covered_turns) || 0,
        };
      }
      panel.compressionPending = null;
      const sameCachedTurn =
        payload.cache_hit &&
        panel.turns.length &&
        panel.turns[panel.turns.length - 1].question === question;
      if (sameCachedTurn) {
        panel.turns[panel.turns.length - 1] = payload;
      } else {
        panel.turns.push(payload);
      }
      panel.pendingTurn = null;
      panel.busy = false;
      panel.estimate = null;
      panel.question = "";
      $("#qaQuestionInput").value = "";
      renderQaDrawer();
      void loadQaHistory({ quiet: true });
      window.setTimeout(() => {
        const last = $$(".qa-turn").at(-1);
        last?.scrollIntoView({
          block: "nearest",
          behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
            ? "auto"
            : "smooth",
        });
      }, 30);
    } catch (error) {
      if (sequence !== panel.answerSeq) return;
      panel.busy = false;
      if (qaSessionIsContextConflict(error)) {
        qaSessionConflictReset(panel);
        panel.error = "选中的原文已变化，请重新选择后再提问。";
      } else {
        panel.error = qaSessionErrorText(error, "回答失败");
      }
      if (panel.pendingTurn) {
        panel.pendingTurn.failed = true;
        panel.pendingTurn.error = panel.error;
      }
      renderQaDrawer();
    }
  }

  window.ensureStudyArticleThenFocusParagraph = function ensureStudyArticleThenFocusParagraph(
    articleId,
    paragraphIndex
  ) {
    const index = Math.max(0, Number(paragraphIndex) || 0);
    const send = () => {
      const frame = $("#studyFrame");
      if (!frame?.contentWindow) return;
      frame.contentWindow.postMessage(
        {
          type: "periodical-focus-paragraph",
          paragraph_index: index,
          term: "",
        },
        window.location.origin
      );
    };
    if (state.activeId === articleId && state.view === "study") {
      send();
      return;
    }
    const target = state.articles.find((item) => item.id === articleId);
    if (!target) {
      showToast("找不到文章", "文章可能已被移动，请刷新文章库。", "error");
      return;
    }
    const sequence = ++qaPanel().jumpSeq;
    selectArticle(articleId, {
      historyMode: "replace",
      force: state.activeId === articleId,
    });
    const frameTokenAtStart = state.frameToken;
    const deadline = Date.now() + 12_000;
    (function waitForFrame() {
      if (sequence !== qaPanel().jumpSeq) return;
      const frame = $("#studyFrame");
      const ready =
        frame?.contentWindow &&
        $("#frameLoading")?.hidden &&
        state.frameToken === frameTokenAtStart &&
        state.activeId === articleId;
      if (ready) {
        send();
        return;
      }
      if (Date.now() >= deadline) {
        showToast("定位失败", "精读页面还没有加载完成，请稍后再试。", "error");
        return;
      }
      window.setTimeout(waitForFrame, 150);
    })();
  }

  $("#openQaDrawer")?.addEventListener("click", () => {
    const drawer = $("#qaDrawer");
    if (drawer && !drawer.hidden) {
      closeQaDrawer();
      return;
    }
    const activeParagraph = Number(state.progress?.[state.activeId]?.activeParagraph || 1);
    openQaDrawer({ paragraphIndex: Math.max(0, activeParagraph - 1) });
  });
  $("#immersiveOpenQa")?.addEventListener("click", () => {
    const drawer = $("#qaDrawer");
    if (drawer && !drawer.hidden) {
      closeQaDrawer();
      return;
    }
    const activeParagraph = Number(state.progress?.[state.activeId]?.activeParagraph || 1);
    openQaDrawer({ paragraphIndex: Math.max(0, activeParagraph - 1) });
  });
  $("#expandQaConversation")?.addEventListener("click", () => {
    showConversationView({
      articleUid: qaArticleUid(),
      threadId: qaPanel().threadId,
    });
  });
  $("#closeQaDrawer")?.addEventListener("click", () => closeQaDrawer());
  $("#newQaConversation")?.addEventListener("click", () =>
    startNewQaConversation()
  );
  $("#qaConversationSelect")?.addEventListener("change", (event) => {
    void openQaConversation(event.target.value);
  });
  $("#qaQuestionInput")?.addEventListener("input", () => {
    qaPanel().question = qaCurrentQuestion();
    qaPanel().estimate = null;
    scheduleQaEstimate();
  });
  $("#qaForm")?.addEventListener("submit", submitQaQuestion);
  $("#qaThread")?.addEventListener("click", (event) => {
    const citation = event.target.closest("[data-qa-evidence]");
    if (!citation) return;
    const paragraphNumber = Number(citation.dataset.qaEvidence);
    const articleId = qaPanel().articleId || state.activeId;
    if (!articleId) return;
    ensureStudyArticleThenFocusParagraph(articleId, paragraphNumber - 1);
  });
  $("#qaLocateCurrentParagraph")?.addEventListener("click", () => {
    const panel = qaPanel();
    ensureStudyArticleThenFocusParagraph(
      panel.articleId || state.activeId,
      panel.paragraphIndex
    );
  });
  $("#qaToggleParagraph")?.addEventListener("click", () => {
    const panel = qaPanel();
    panel.paragraphCollapsed = !panel.paragraphCollapsed;
    renderQaParagraphContext();
  });
  $("#qaUseWholeParagraph")?.addEventListener("click", () => {
    startNewQaConversation();
  });
  $("#qaDrawer")?.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      closeQaDrawer();
    }
  });
