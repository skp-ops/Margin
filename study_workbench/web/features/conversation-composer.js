/** Composer and source pane for the expanded conversation page.
 *
 * The page keeps its own Q&A session in ``state.insights.conversationSession``
 * and reuses the shared request core from ``qa-session.js``, so continuing a
 * conversation here behaves exactly like the article drawer — including the
 * 409 conflict recovery.
 */

  function conversationSession() {
    return state.insights.conversationSession;
  }

  function conversationQuestion() {
    return String($("#conversationQuestionInput")?.value || "").trim();
  }

  async function loadConversationArticle(articleUid) {
    const session = conversationSession();
    try {
      const payload = await requestJSON(
        `/api/articles/${encodeURIComponent(articleUid)}`
      );
      if (session.articleUid !== articleUid) return;
      const rows = Array.isArray(payload.data?.paragraphs)
        ? payload.data.paragraphs
        : [];
      session.paragraphs = rows.map((paragraph, index) => ({
        index,
        number: Number(paragraph.index) || index + 1,
        topic: String(paragraph.topic || ""),
        en: String(paragraph.en || ""),
        cn: String(paragraph.cn || ""),
      }));
      session._paragraphsUid = articleUid;
      if (!session.articleTitle) {
        session.articleTitle = String(
          payload.data?.meta?.title_cn ||
            payload.data?.meta?.title_en ||
            ""
        );
      }
    } catch (error) {
      session.error = `无法读取文章原文：${error.message}`;
      session.paragraphs = [];
    }
  }

  window.openConversationSession = async function openConversationSession({
    articleUid = "",
    threadId = "",
  } = {}) {
    const session = conversationSession();
    const uid = String(articleUid || session.articleUid || "");
    session.articleUid = uid;
    session.answerSeq += 1;
    session.busy = false;
    session.threadId = "";
    session.turns = [];
    session.pendingTurn = null;
    session.selection = null;
    session.selectionParagraphIndex = -1;
    session.paragraphIndex = 0;
    session.error = "";
    session.estimate = null;
    session.question = "";
    session.memory = null;
    if (!uid) {
      renderConversationComposer();
      renderConversationSource();
      return;
    }
    const article =
      state.articles.find(
        (item) => (item.article_uid || item.id) === uid || item.id === uid
      ) || null;
    session.articleId = article?.id || "";
    session.articleTitle = article ? articleTitle(article) : session.articleTitle;
    if (session._paragraphsUid !== uid) {
      await loadConversationArticle(uid);
    }
    if (threadId) {
      try {
        const payload = await requestJSON(
          `/api/qa/thread?thread_id=${encodeURIComponent(threadId)}`
        );
        const thread = payload.thread || {};
        session.threadId = threadId;
        session.turns = Array.isArray(thread.turns) ? thread.turns : [];
        session.paragraphIndex = Math.max(
          0,
          Number(thread.paragraph_index) || 0
        );
        session.selection =
          thread.selected_passage &&
          typeof thread.selected_passage === "object"
            ? normalizeQaSelection(thread.selected_passage)
            : null;
        session.selectionParagraphIndex = session.selection
          ? session.paragraphIndex
          : -1;
        session.memory =
          thread.memory &&
          typeof thread.memory === "object" &&
          thread.memory.summary
            ? {
                summary: String(thread.memory.summary || ""),
                covered_count: Number(thread.memory.covered_count) || 0,
              }
            : null;
      } catch (error) {
        session.error = `无法打开历史对话：${error.message}`;
      }
    }
    // The chat pane renders the conversation selected on the board; keep the
    // selection in sync so an opened/migrated thread is visible immediately
    // instead of the "选择一段对话" placeholder.
    if (session.threadId) {
      state.insights.conversationSelected = session.threadId;
      window.renderConversationView?.();
    }
    renderConversationComposer();
    renderConversationSource();
  }

  function renderConversationComposer() {
    const session = conversationSession();
    const form = $("#conversationComposer");
    const input = $("#conversationQuestionInput");
    const send = $("#conversationSend");
    const status = $("#conversationComposerStatus");
    const quoteBar = $("#conversationQuoteBar");
    if (!form || !input || !send || !status) return;
    form.hidden = !session.articleUid;
    if (form.hidden) return;
    input.disabled = session.busy;
    send.disabled =
      session.busy ||
      session.estimating ||
      !conversationQuestion() ||
      !session.estimate;
    send.textContent = session.busy ? "正在生成…" : "发送";
    if (session.selection) {
      quoteBar.hidden = false;
      $("#conversationQuoteScope").textContent =
        `P${session.paragraphIndex + 1} · ${
          session.threadId ? "本对话围绕此引用" : "引用"
        }`;
      $("#conversationQuoteText").textContent = session.selection.quote;
    } else {
      quoteBar.hidden = true;
    }
    if (session.estimating) {
      status.textContent = "正在估算…";
    } else if (session.estimate?.cache_hit) {
      status.textContent = "已命中缓存 · 本次费用 0";
    } else if (session.estimate) {
      const parts = [
        `${session.estimate.estimated_input_tokens} + ${session.estimate.estimated_output_tokens} tokens`,
        `${session.estimate.currency} ${Number(session.estimate.estimated_cost || 0).toFixed(6)}`,
      ];
      if (session.estimate.history_compression?.needed) {
        parts.push(
          `将先压缩 ${session.estimate.history_compression.turns_to_compress} 轮历史`
        );
      }
      status.textContent = parts.join(" · ");
    } else {
      status.textContent = session.error || "";
    }
    status.classList.toggle(
      "is-error",
      Boolean(session.error) && !session.busy && !session.estimating
    );
  }

  function renderConversationSource() {
    const session = conversationSession();
    const pane = $("#conversationSourcePane");
    const list = $("#conversationSourceList");
    const select = $("#conversationParagraphSelect");
    if (!pane || !list) return;
    pane.hidden = !session.articleUid || !session.paragraphs.length;
    const active = Math.max(0, Number(session.paragraphIndex) || 0);
    if (select) {
      select.innerHTML = session.paragraphs
        .map(
          (paragraph) =>
            `<option value="${paragraph.index}" ${
              paragraph.index === active ? "selected" : ""
            }>P${paragraph.number} · ${escapeHTML(paragraph.topic)}</option>`
        )
        .join("");
    }
    list.innerHTML = session.paragraphs
      .map(
        (paragraph) => `
        <article class="conversation-source-paragraph ${
          paragraph.index === active ? "is-active" : ""
        }" data-paragraph-index="${paragraph.index}">
          <header>
            <b>P${paragraph.number}</b>
            <span>${escapeHTML(paragraph.topic)}</span>
            <button type="button" data-quote-paragraph="${paragraph.index}">引用整段</button>
          </header>
          <p class="conversation-source-text" data-text-kind="en">${escapeHTML(paragraph.en)}</p>
          <p class="conversation-source-text" data-text-kind="cn" hidden>${escapeHTML(paragraph.cn)}</p>
        </article>`
      )
      .join("");
    const workspace = $(".conversation-workspace");
    workspace?.classList.toggle("has-source", !pane.hidden);
  }

  function syncConversationSourceSelection(paragraphIndex) {
    // Update the active paragraph without rebuilding the source list: a full
    // re-render resets the pane's scroll position, which made the paragraph
    // currently being read jump to the top right after selecting a sentence.
    const list = $("#conversationSourceList");
    if (list) {
      const active = Math.max(0, Number(paragraphIndex) || 0);
      list.querySelectorAll(".conversation-source-paragraph").forEach((card) => {
        card.classList.toggle(
          "is-active",
          Number(card.dataset.paragraphIndex) === active
        );
      });
    }
    const select = $("#conversationParagraphSelect");
    if (select) select.value = String(Math.max(0, Number(paragraphIndex) || 0));
  }

  function conversationSelectionQuote() {
    const selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || selection.isCollapsed) return null;
    const range = selection.getRangeAt(0);
    const anchor =
      range.commonAncestorContainer instanceof Element
        ? range.commonAncestorContainer
        : range.commonAncestorContainer.parentElement;
    const textElement = anchor?.closest(".conversation-source-text");
    if (!textElement) return null;
    if (
      !textElement.contains(range.startContainer) ||
      !textElement.contains(range.endContainer)
    ) {
      return null;
    }
    const raw = String(range.toString() || "");
    const quote = raw.replace(/\s+/g, " ").trim();
    if (!quote || quote.length > 4000) return null;
    const card = textElement.closest(".conversation-source-paragraph");
    const paragraphIndex = Math.max(
      0,
      Number(card?.dataset.paragraphIndex) || 0
    );
    const prefix = document.createRange();
    prefix.selectNodeContents(textElement);
    prefix.setEnd(range.startContainer, range.startOffset);
    let start = Math.max(0, prefix.toString().length);
    const fullOffset = String(textElement.textContent || "").indexOf(raw, start);
    if (fullOffset >= 0) start = fullOffset;
    const leading = raw.length - raw.replace(/^\s+/, "").length;
    start += leading;
    const end = start + raw.trim().length;
    return {
      paragraphIndex,
      quote,
      start_offset: start,
      end_offset: end,
      text_kind: textElement.dataset.textKind === "cn" ? "cn" : "en",
    };
  }

  function attachQuote(detail) {
    const session = conversationSession();
    const normalized = normalizeQaSelection({
      quote: detail.quote,
      text_kind: detail.text_kind,
      start_offset: detail.start_offset,
      end_offset: detail.end_offset,
    });
    if (!normalized) return;
    const switching =
      Boolean(session.threadId) &&
      (session.paragraphIndex !== detail.paragraphIndex ||
        !sameQaSelection(session.selection, normalized));
    session.paragraphIndex = detail.paragraphIndex;
    session.selection = normalized;
    session.selectionParagraphIndex = detail.paragraphIndex;
    if (switching) {
      session.answerSeq += 1;
      session.busy = false;
      session.threadId = "";
      session.turns = [];
      session.pendingTurn = null;
      session.estimate = null;
      session.memory = null;
      showToast(
        `引用 P${detail.paragraphIndex + 1}`,
        "引用了另一段落，将开启新对话；原会话保留在历史中。",
        "info"
      );
    }
    renderConversationComposer();
    syncConversationSourceSelection(detail.paragraphIndex);
    scheduleConversationEstimate();
  }

  function scheduleConversationEstimate() {
    const session = conversationSession();
    window.clearTimeout(session.estimateTimer);
    session.estimateTimer = window.setTimeout(
      () => void requestConversationEstimate(),
      320
    );
  }

  async function requestConversationEstimate() {
    const session = conversationSession();
    const question = conversationQuestion();
    const sequence = ++session.estimateSeq;
    session.question = question;
    session.estimate = null;
    session.error = "";
    if (!question) {
      session.estimating = false;
      renderConversationComposer();
      return;
    }
    if (!apiReady()) {
      session.estimating = false;
      session.error =
        "原文问答需要模型配置。请先在设置中配置模型和 API Key。";
      renderConversationComposer();
      return;
    }
    session.estimating = true;
    renderConversationComposer();
    try {
      const payload = await requestJSON("/api/qa", {
        method: "POST",
        body: JSON.stringify(
          qaSessionPayload(session, session.articleUid, question, {
            estimateOnly: true,
          })
        ),
      });
      if (sequence !== session.estimateSeq) return;
      session.estimate = payload;
      session.estimating = false;
      renderConversationComposer();
    } catch (error) {
      if (sequence !== session.estimateSeq) return;
      session.estimating = false;
      session.estimate = null;
      if (qaSessionIsContextConflict(error)) {
        const alreadyFresh = !session.threadId && !session.turns.length;
        qaSessionConflictReset(session);
        session.error = alreadyFresh
          ? "选中的原文已发生变化，请重新选择后再提问。"
          : session.error;
        if (!alreadyFresh) {
          renderConversationComposer();
          void requestConversationEstimate();
          return;
        }
      } else {
        session.error = qaSessionErrorText(error, "费用估算失败");
      }
      renderConversationComposer();
    }
  }

  async function submitConversationQuestion(event) {
    event.preventDefault();
    const session = conversationSession();
    const question = conversationQuestion();
    if (!question || !session.estimate || session.busy) return;
    const sequence = ++session.answerSeq;
    session.pendingTurn = {
      question,
      scope: session.selection ? "selected_passage" : "whole_paragraph",
      selected_passage: session.selection ? { ...session.selection } : null,
      pending: true,
      failed: false,
      error: "",
    };
    session.busy = true;
    session.error = "";
    renderConversationComposer();
    window.renderConversationView?.();
    window.setTimeout(() => {
      const scroll = $("#conversationChat");
      if (scroll) scroll.scrollTop = scroll.scrollHeight;
    }, 0);
    try {
      const payload = await qaSessionSubmitAnswer(
        session,
        session.articleUid,
        question
      );
      if (sequence !== session.answerSeq) return;
      session.threadId = payload.thread_id || session.threadId;
      if (payload.selected_passage) {
        session.selection = normalizeQaSelection(payload.selected_passage);
        session.selectionParagraphIndex = session.paragraphIndex;
      }
      if (payload.conversation_memory) {
        session.memory = {
          summary: String(payload.conversation_memory.summary || ""),
          covered_count: Number(payload.conversation_memory.covered_turns) || 0,
        };
      }
      session.pendingTurn = null;
      session.turns.push(payload);
      session.busy = false;
      session.estimate = null;
      session.question = "";
      $("#conversationQuestionInput").value = "";
      state.insights.conversationSelected = session.threadId;
      renderConversationComposer();
      window.renderConversationView?.();
      void window.refreshConversationBoard?.();
      window.setTimeout(() => {
        const scroll = $("#conversationChat");
        if (scroll) {
          scroll.scrollTop = scroll.scrollHeight;
        }
      }, 40);
    } catch (error) {
      if (sequence !== session.answerSeq) return;
      session.busy = false;
      let message;
      if (qaSessionIsContextConflict(error)) {
        qaSessionConflictReset(session);
        message = "选中的原文已变化，请重新选择后再提问。";
        session.error = message;
      } else {
        message = qaSessionErrorText(error, "回答失败");
        session.error = message;
      }
      if (session.pendingTurn) {
        session.pendingTurn.failed = true;
        session.pendingTurn.error = message;
      }
      renderConversationComposer();
      window.renderConversationView?.();
    }
  }

  $("#conversationComposer")?.addEventListener("submit", submitConversationQuestion);
  $("#conversationQuestionInput")?.addEventListener("input", () => {
    conversationSession().question = conversationQuestion();
    conversationSession().estimate = null;
    scheduleConversationEstimate();
  });
  $("#conversationQuestionInput")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("#conversationComposer")?.requestSubmit();
    }
  });
  $("#conversationQuoteClear")?.addEventListener("click", () => {
    const session = conversationSession();
    session.selection = null;
    session.selectionParagraphIndex = -1;
    renderConversationComposer();
    scheduleConversationEstimate();
  });
  $("#conversationSourcePane")?.addEventListener("mouseup", () => {
    const quote = conversationSelectionQuote();
    if (quote) attachQuote(quote);
  });
  $("#conversationSourcePane")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-quote-paragraph]");
    if (!button) return;
    const index = Math.max(0, Number(button.dataset.quoteParagraph) || 0);
    const paragraph = conversationSession().paragraphs[index];
    if (!paragraph) return;
    attachQuote({
      paragraphIndex: index,
      quote: paragraph.en,
      text_kind: "en",
      start_offset: 0,
      end_offset: paragraph.en.length,
    });
  });
  $("#conversationParagraphSelect")?.addEventListener("change", (event) => {
    const index = Math.max(0, Number(event.target.value) || 0);
    conversationSession().paragraphIndex = index;
    renderConversationSource();
    const target = document.querySelector(
      `.conversation-source-paragraph[data-paragraph-index="${index}"]`
    );
    target?.scrollIntoView({
      block: "start",
      behavior: prefersReducedMotion?.() ? "auto" : "smooth",
    });
  });
