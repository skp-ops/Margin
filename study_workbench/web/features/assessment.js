/** Assessment start, adaptive run, archive, and results. */
  window.showAssessmentView = function showAssessmentView({
    updateHistory = true,
    autoStart = "",
  } = {}) {
    setImmersiveMode(false);
    state.view = "assessment";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("assessmentView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "能力测试";
    document.title = "能力测试 · Margin";
    if (updateHistory && window.location.hash !== "#/assessment") history.pushState({}, "", "#/assessment");
    closeMobileSidebar();
    renderAssessmentStart();
    void loadAssessmentBank();
    void loadProfile({ silent: true }).then(async () => {
      renderAssessmentProfileLine();
      await loadAssessmentSession();
      renderAssessmentStart();
      if (autoStart) {
        await startAssessment(autoStart);
      }
    });
  }

  window.loadAssessmentSession = async function loadAssessmentSession() {
    window.clearTimeout(state.assessment.generationTimer);
    try {
      const payload = await requestJSON("/api/assessment/next");
      state.assessment.session = payload;
      state.assessment.question = payload.current || null;
      if (payload.status === "generating") {
        state.assessment.generationTimer = window.setTimeout(
          () => void pollAssessmentGeneration(),
          1000
        );
      }
    } catch (error) {
      if (error.status === 404) {
        state.assessment.session = null;
        state.assessment.question = null;
        return;
      }
      // After a service restart the in-memory model chain is gone; re-supply
      // the current chain and continue the running exam.
      if (apiReady()) {
        try {
          const payload = await requestJSON("/api/assessment/next", {
            method: "POST",
            body: JSON.stringify({ models: modelChainForTask() }),
          });
          state.assessment.session = payload;
          state.assessment.question = payload.current || null;
          if (payload.status === "generating") {
            state.assessment.generationTimer = window.setTimeout(
              () => void pollAssessmentGeneration(),
              1000
            );
          }
        } catch (_) {
          state.assessment.session = null;
          state.assessment.question = null;
        }
      } else {
        state.assessment.session = null;
        state.assessment.question = null;
      }
    }
  }

  window.pollAssessmentGeneration = async function pollAssessmentGeneration() {
    try {
      const payload = await requestJSON("/api/assessment/next");
      state.assessment.session = payload;
      state.assessment.question = payload.current || null;
      if (payload.status === "generating") {
        renderAssessmentRun();
        state.assessment.generationTimer = window.setTimeout(
          () => void pollAssessmentGeneration(),
          1000
        );
        return;
      }
      if (payload.status === "failed") {
        renderAssessmentRun();
        return;
      }
      renderAssessmentRun();
    } catch (error) {
      renderAssessmentRun();
      if (state.assessment.session?.status === "generating") {
        state.assessment.generationTimer = window.setTimeout(
          () => void pollAssessmentGeneration(),
          2500
        );
      }
    }
  }

  window.renderAssessmentProfileLine = function renderAssessmentProfileLine() {
    const line = $("#assessmentProfileLine");
    if (!line) return;
    const rank = state.profile?.rank;
    if (!rank) {
      line.textContent = "尚未进行过检测。完成一次测试后这里会显示你的段位。";
      return;
    }
    line.innerHTML = `
      <span class="assessment-profile-rank">${rankIconMarkup(rank)}</span>
      当前段位 <strong>${escapeHTML(rank.name || "未检测")}</strong> ·
      隐藏分 <strong>${Math.round(rank.hidden_score || 0)}</strong> ·
      最近检测 ${escapeHTML(rank.freshness || "从未")}
      ${rank.needs_recheck ? " · <em>建议重新检测</em>" : ""}`;
  }

  window.loadAssessmentBank = async function loadAssessmentBank() {
    if (state.assessment.bankLoading) return;
    state.assessment.bankLoading = true;
    try {
      state.assessment.bank = await requestJSON("/api/assessment/bank");
    } catch (error) {
      state.assessment.bank = {
        available: false,
        item_count: 0,
        variant_count: 0,
        error: error.message,
      };
    } finally {
      state.assessment.bankLoading = false;
      renderAssessmentBankStatus();
      renderAssessmentStart();
    }
  }

  window.renderAssessmentBankStatus = function renderAssessmentBankStatus() {
    const status = $("#assessmentBankStatus");
    if (!status) return;
    const bank = state.assessment.bank;
    if (!bank) {
      status.className = "assessment-bank-status";
      status.textContent = "正在检查本地题库…";
      return;
    }
    if (bank.available) {
      status.className = "assessment-bank-status is-ready";
      status.textContent =
        `本地题库可用：${formatNumber(bank.item_count || 0)} 个词条、` +
        `${formatNumber(bank.variant_count || 0)} 个题目变体。` +
        "快速校准不调用模型；题目当前显示词典先验难度。";
      return;
    }
    status.className = "assessment-bank-status is-unavailable";
    status.textContent =
      bank.error ||
      "本地题库不足 12 道有效题目；快速校准暂不可用，请检查题库文件。";
  }

  window.renderAssessmentStart = function renderAssessmentStart() {
    const session = state.assessment.session;
    const runPanel = $("#assessmentRunPanel");
    const startPanel = $("#assessmentStartPanel");
    const resultPanel = $("#assessmentResultPanel");
    if (runPanel) {
      runPanel.hidden =
        !session || !["running", "generating", "failed"].includes(session.status);
    }
    if (startPanel) {
      startPanel.hidden =
        Boolean(
          session && ["running", "generating", "failed"].includes(session.status)
        ) || Boolean(state.assessment.result);
    }
    const startLocked =
      state.assessment.starting ||
      Boolean(
        session && ["running", "generating", "awaiting_judge"].includes(session.status)
      );
    $$("#examTypeGrid button").forEach((button) => {
      const localUnavailable =
        button.dataset.examKind === "quick" &&
        state.assessment.bank &&
        !state.assessment.bank.available;
      button.disabled = startLocked || Boolean(localUnavailable);
    });
    $("#examTypeGrid")?.setAttribute("aria-busy", startLocked ? "true" : "false");
    if (resultPanel) resultPanel.hidden = !state.assessment.result;
    if (state.assessment.result) renderAssessmentResult();
    else if (session && ["running", "generating", "failed"].includes(session.status)) {
      renderAssessmentRun();
    }
  }

  window.startAssessment = async function startAssessment(kind, articleId = "", sourceOverride = "") {
    if (state.assessment.starting) return;
    const activeStatus = state.assessment.session?.status;
    if (["running", "generating", "awaiting_judge"].includes(activeStatus)) {
      renderAssessmentStart();
      return;
    }
    window.clearTimeout(state.assessment.generationTimer);
    $("#assessmentError").hidden = true;
    $("#assessmentError").textContent = "";
    const askedForAi = Boolean($("#assessmentAiJudge")?.checked);
    if (kind !== "article" && kind !== "quick" && askedForAi && !apiReady()) {
      $("#assessmentError").textContent =
        "AI 判分主观题需要模型配置。请先在设置中配置模型，或取消“启用 AI 判分主观题”。";
      $("#assessmentError").hidden = false;
      return;
    }
    state.assessment.starting = true;
    renderAssessmentStart();
    try {
      const questionSource =
        sourceOverride ||
        (kind === "quick" ? "local" : "auto");
      const body = {
        kind,
        article_id: articleId,
        question_source: questionSource,
        max_generation_calls: Math.max(
          1,
          Math.min(64, Number($("#assessmentMaxCalls")?.value) || 18)
        ),
        allow_generation_repair:
          $("#assessmentGenerationRepair")?.checked !== false,
        include_ai:
          kind !== "quick" &&
          questionSource !== "local" &&
          askedForAi,
      };
      if (kind !== "article" && apiReady()) body.models = modelChainForTask();
      const payload = await requestJSON("/api/assessment/start", {
        method: "POST",
        body: JSON.stringify(body),
      });
      state.assessment.session = payload;
      state.assessment.question = payload.current || null;
      state.assessment.result = null;
      state.assessment.rankUpdate = null;
      $("#assessmentResultPanel").hidden = true;
      if (payload.status === "generating") {
        state.assessment.generationTimer = window.setTimeout(
          () => void pollAssessmentGeneration(),
          1000
        );
      }
      renderAssessmentRun();
    } catch (error) {
      $("#assessmentError").textContent = error.message;
      $("#assessmentError").hidden = false;
    } finally {
      state.assessment.starting = false;
      renderAssessmentStart();
    }
  }

  window.renderAssessmentRun = function renderAssessmentRun() {
    const session = state.assessment.session;
    if (!session) return;
    $("#assessmentStartPanel").hidden = true;
    $("#assessmentResultPanel").hidden = true;
    $("#assessmentRunPanel").hidden = false;
    if (session.status === "generating") {
      renderGenerationProgress(session);
      return;
    }
    if (session.status === "failed" && session.generation?.error) {
      $("#assessmentProgressLabel").textContent = "出题失败";
      $("#assessmentProgressBar").style.width = "0%";
      const card = $("#assessmentQuestionCard");
      const localAvailable = Boolean(state.assessment.bank?.available);
      card.innerHTML = `
        <div class="assessment-done">
          <strong>出题失败</strong>
          <p>${escapeHTML(session.generation.error)}</p>
          <p>${localAvailable ? "可以重新尝试模型，或立即改用无需模型的本地题库。" : "本地题库当前也不可用，请检查题库文件后重试。"}</p>
          <div class="assessment-done-actions">
            <button class="primary-button" id="restartGenerationExam" type="button">重新尝试模型</button>
            ${localAvailable ? '<button class="secondary-button" id="startLocalFallback" type="button">改用本地题库</button>' : ""}
          </div>
        </div>`;
      $("#assessmentFeedback").hidden = true;
      return;
    }
    const answered = session.answered || [];
    const total = session.length || 20;
    $("#assessmentProgressLabel").textContent =
      `第 ${Math.min(answered.length + 1, total)} / ${total} 题` +
      (session.fallback_used ? " · 已自动降级本地题库" : "");
    $("#assessmentProgressBar").style.width = `${Math.min(100, (answered.length / total) * 100)}%`;
    renderAssessmentQuestion();
  }

  window.renderGenerationProgress = function renderGenerationProgress(session) {
    const generation = session.generation || {};
    const progress = Math.max(0, Math.min(100, Number(generation.progress) || 0));
    $("#assessmentProgressLabel").textContent =
      `正在生成题目 ${formatNumber(generation.generated || 0)} / ${formatNumber(generation.total || 0)}`;
    $("#assessmentProgressBar").style.width = `${progress}%`;
    const tokens = Number(generation.usage?.total_tokens || 0);
    const cost = Number(generation.estimated_cost || 0);
    const calls = Number(generation.calls || 0);
    const callsLimit = Number(generation.calls_limit || 0);
    const card = $("#assessmentQuestionCard");
    card.innerHTML = `
      <div class="assessment-done generation-panel">
        <strong>${escapeHTML(generation.stage || "正在生成题目")}</strong>
        <p>开考后一次性生成全部题目，进度与解析文章的后台任务一致。模型调用 ${formatNumber(calls)}${callsLimit ? ` / ${formatNumber(callsLimit)}` : ""} · 已用 ${formatNumber(tokens)} tokens · ${escapeHTML(generation.currency || "USD")} ${cost.toFixed(4)} · 模型 ${escapeHTML(generation.model || "—")}</p>
        <div class="assessment-progress-track"><i style="width:${progress}%"></i></div>
        <button class="subtle-button" id="cancelGeneration" type="button">取消出题</button>
      </div>`;
    $("#assessmentFeedback").hidden = true;
  }

  window.assessmentPromptMarkup = function assessmentPromptMarkup(question) {
    const prompt = String(question?.prompt_en || "");
    const target = String(question?.target || "").trim();
    if (!prompt || !target) return escapeHTML(prompt);
    const index = prompt.toLocaleLowerCase().indexOf(target.toLocaleLowerCase());
    if (index < 0) return escapeHTML(prompt);
    return (
      escapeHTML(prompt.slice(0, index)) +
      `<u class="assessment-target">${escapeHTML(prompt.slice(index, index + target.length))}</u>` +
      escapeHTML(prompt.slice(index + target.length))
    );
  }

  window.assessmentSourceLabel = function assessmentSourceLabel(source) {
    return {
      local: "本地题库",
      model: "模型扩展",
      article: "文章练习",
      hybrid: "模型 + 本地题库",
    }[source] || "题目";
  }

  window.assessmentCalibrationLabel = function assessmentCalibrationLabel(status) {
    return {
      initial: "初始难度",
      calibrating: "难度校准中",
      calibrated: "已按作答校准",
    }[status] || "初始难度";
  }

  window.assessmentQualityFlagLabel = function assessmentQualityFlagLabel(flag) {
    return {
      local_dictionary: "本地词典",
      initial_difficulty: "初始难度",
      difficulty_calibrating: "校准中",
      difficulty_calibrated: "已完成校准",
    }[flag] || flag;
  }

  window.renderAssessmentQuestion = function renderAssessmentQuestion() {
    const card = $("#assessmentQuestionCard");
    const question = state.assessment.question;
    const last = state.assessment.last;
    if (!card) return;
    if (state.assessment.session?.status === "generating") {
      renderGenerationProgress(state.assessment.session);
      return;
    }
    if (last && last.finished) {
      card.innerHTML =
        '<div class="assessment-done"><strong>本次测试完成</strong><p>点击下方按钮查看段位结果。</p></div>';
      $("#assessmentFeedback").hidden = false;
      $("#assessmentFeedback").innerHTML =
        '<button class="primary-button" id="showAssessmentResult" type="button">查看结果</button>';
      return;
    }
    if (!question) {
      card.innerHTML =
        '<div class="assessment-done"><p>正在准备下一题…</p>' +
        '<button class="secondary-button" id="retryAssessmentQuestion" type="button">重新出题</button></div>';
      return;
    }
    const isAI = question.judge && question.judge !== "auto";
    const options = (question.options || []).map(
      (option) => `
        <button type="button" class="assessment-option" data-option-id="${escapeHTML(option.id)}">
          <span>${escapeHTML(option.id)}</span><b>${escapeHTML(option.text)}</b>
        </button>`
    ).join("");
    card.innerHTML = `
      <div class="assessment-question-meta">
        <span class="assessment-type-chip">${escapeHTML(archiveTypeLabel(question.type || "choice"))}</span>
        <span class="assessment-source-chip">${escapeHTML(assessmentSourceLabel(question.source))}</span>
        <span class="assessment-calibration-chip">${escapeHTML(assessmentCalibrationLabel(question.calibration_status))} · ${escapeHTML(String(question.effective_difficulty ?? question.difficulty ?? 0))}</span>
      </div>
      <p class="assessment-prompt-en">${assessmentPromptMarkup(question)}</p>
      <p class="assessment-prompt-cn">${escapeHTML(question.prompt_cn || "")}</p>
      ${isAI
        ? `<label class="field"><span>用英文作答</span><textarea id="assessmentFreeAnswer" rows="6" spellcheck="false" placeholder="Write your answer here…"></textarea></label>
           <div class="assessment-submit-row">
             <p class="option-help">AI 判分会调用当前主模型；判分失败本题不计入。</p>
             <button class="primary-button" id="submitFreeAnswer" type="button">提交并判分</button>
           </div>`
        : `<div class="assessment-options">${options}</div>`}`;
  }

  window.archiveTypeLabel = function archiveTypeLabel(type) {
    return {
      choice: "选择题",
      cloze: "填空题",
      comprehension: "阅读理解",
      synonym: "同义词",
      paraphrase_judge: "改写判断",
      ordering: "排序题",
      c2e: "中译英",
      writing: "写作",
      summary: "概括题",
    }[type] || type || "题目";
  }

  window.archiveSessionKindLabel = function archiveSessionKindLabel(kind) {
    return {
      quick: "快速校准",
      standard: "标准检测",
      deep: "深度检测",
      article: "文章挑战",
    }[kind] || "能力测试";
  }

  window.renderAssessmentArchive = function renderAssessmentArchive() {
    const data = state.assessment.archive;
    const list = $("#assessmentArchiveList");
    const summary = $("#assessmentArchiveSummary");
    const pagination = $("#assessmentArchivePagination");
    if (!list || !summary || !pagination) return;
    if (data.loading) {
      const clearButton = $("#assessmentArchiveClear");
      if (clearButton) clearButton.disabled = true;
      summary.textContent = "正在读取题目归档…";
      return;
    }
    const notes = [`共 ${formatNumber(data.total)} 道可复习题目`];
    if (data.hiddenActive) {
      notes.push(`本轮另有 ${formatNumber(data.hiddenActive)} 道未作答题，交卷或退出后显示`);
    }
    if (!data.total && data.archivedTotal) {
      notes.push("归档中的本轮题目暂时隐藏");
    }
    summary.textContent = notes.join(" · ");
    const clearButton = $("#assessmentArchiveClear");
    if (clearButton) clearButton.disabled = !data.archivedTotal;
    if (!data.items.length) {
      list.innerHTML = `
        <div class="assessment-archive-empty">
          <div><strong>暂无可显示的归档题目</strong><p>完成或退出当前测试后，已生成的题目会出现在这里。</p></div>
        </div>`;
      pagination.hidden = true;
      return;
    }
    list.innerHTML = data.items
      .map((row) => {
        const question = row.question || {};
        const last = row.last_result;
        const stateLabel = !last
          ? "未作答"
          : last.counted === false
            ? "本题未计分"
            : last.correct
              ? "最近一次答对"
              : "最近一次答错";
        const stateClass = !last || last.counted === false
          ? ""
          : last.correct
            ? "correct"
            : "wrong";
        const options = (question.options || [])
          .map((option) => {
            const correct = option.correct || option.id === question.answer;
            return `
              <li class="${correct ? "correct" : ""}">
                <b>${escapeHTML(option.id || "")}</b>
                <span>${escapeHTML(option.text || "")}${correct ? " ✓" : ""}</span>
              </li>`;
          })
          .join("");
        const answerText = question.answer_en
          ? `<p class="archive-explanation"><strong>参考作答：</strong>${escapeHTML(question.answer_en)}</p>`
          : "";
        const qualityFlags = (question.quality_flags || [])
          .map(assessmentQualityFlagLabel)
          .filter(Boolean);
        return `
          <article class="archive-question-card">
            <header>
              <span class="archive-question-chip">${escapeHTML(archiveTypeLabel(question.type))}</span>
              <span class="archive-question-chip archive-source-chip">${escapeHTML(assessmentSourceLabel(question.source))}</span>
              <span class="archive-question-chip">${escapeHTML(assessmentCalibrationLabel(question.calibration_status))}</span>
              <span>难度 ${escapeHTML(String(question.difficulty ?? "—"))}</span>
              <span>${escapeHTML(archiveSessionKindLabel(row.session_kind))}</span>
              <span>${escapeHTML(formatDate(row.last_answered_at || row.archived_at))}</span>
              <span class="archive-result-state ${stateClass}">${stateLabel}</span>
              <button class="archive-delete-question" type="button"
                      data-delete-archive-question="${escapeHTML(question.id)}"
                      aria-label="从归档删除这道题"
                      title="删除这道题">
                <svg aria-hidden="true"><use href="#i-trash"/></svg>
              </button>
            </header>
            <p class="assessment-prompt-en">${assessmentPromptMarkup(question)}</p>
            <h3>${escapeHTML(question.prompt_cn || "")}</h3>
            <details class="archive-answer-details">
              <summary>查看答案、选项与解析</summary>
              ${options ? `<ul class="archive-answer-list">${options}</ul>` : ""}
              ${answerText}
              <p class="archive-explanation">${escapeHTML(question.explanation || "暂无解析。")}</p>
              ${qualityFlags.length ? `<p class="archive-explanation"><strong>质量与难度标记：</strong>${escapeHTML(qualityFlags.join("、"))}</p>` : ""}
              ${last ? `<p class="archive-explanation">上次提交：${escapeHTML(String(last.answer_given ?? "—"))} · 正确答案：${escapeHTML(String(last.correct_answer || question.answer || "—"))}</p>` : ""}
            </details>
          </article>`;
      })
      .join("");
    const page = Math.floor(data.offset / data.limit) + 1;
    const pages = Math.max(1, Math.ceil(data.total / data.limit));
    $("#assessmentArchivePageLabel").textContent = `第 ${page} / ${pages} 页`;
    $("#assessmentArchivePrevious").disabled = data.offset <= 0;
    $("#assessmentArchiveNext").disabled = !data.hasMore;
    pagination.hidden = false;
  }

  window.assessmentArchiveFilterParams = function assessmentArchiveFilterParams() {
    const archive = state.assessment.archive;
    archive.query = $("#assessmentArchiveSearch")?.value.trim() || "";
    archive.type = $("#assessmentArchiveType")?.value || "";
    archive.difficultyMin = $("#assessmentArchiveDifficultyMin")?.value || "";
    archive.difficultyMax = $("#assessmentArchiveDifficultyMax")?.value || "";
    const params = new URLSearchParams({
      q: archive.query,
      type: archive.type,
      difficulty_min: archive.difficultyMin,
      difficulty_max: archive.difficultyMax,
    });
    return params;
  }

  window.exportAssessmentArchive = function exportAssessmentArchive(format) {
    const params = assessmentArchiveFilterParams();
    params.set("format", format);
    const anchor = document.createElement("a");
    anchor.href = `/api/assessment/archive/export?${params.toString()}`;
    anchor.download = "";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    showToast("正在导出题目", "导出范围与当前搜索、题型和难度筛选一致。", "success", 2800);
  }

  window.loadAssessmentArchive = async function loadAssessmentArchive({ offset = 0 } = {}) {
    const archive = state.assessment.archive;
    if (archive.loading) return;
    archive.loading = true;
    const filters = assessmentArchiveFilterParams();
    renderAssessmentArchive();
    try {
      const params = new URLSearchParams({
        limit: String(archive.limit),
        offset: String(Math.max(0, offset)),
      });
      for (const [key, value] of filters.entries()) {
        if (value !== "") params.set(key, value);
      }
      const payload = await requestJSON(`/api/assessment/archive?${params.toString()}`);
      archive.items = Array.isArray(payload.items) ? payload.items : [];
      archive.total = Number(payload.total || 0);
      archive.offset = Number(payload.offset || 0);
      archive.hasMore = Boolean(payload.has_more);
      archive.hiddenActive = Number(payload.hidden_active || 0);
      archive.archivedTotal = Number(payload.archived_total || 0);
    } catch (error) {
      archive.items = [];
      archive.total = 0;
      $("#assessmentArchiveSummary").textContent = error.message;
      showToast("无法读取题目归档", error.message, "error");
    } finally {
      archive.loading = false;
      renderAssessmentArchive();
    }
  }

  window.deleteAssessmentArchiveQuestion = async function deleteAssessmentArchiveQuestion(questionId) {
    if (!questionId) return;
    if (!window.confirm("从题目归档中删除这道题？此操作不会中断正在进行的测试。")) return;
    const archive = state.assessment.archive;
    try {
      const payload = await requestJSON("/api/assessment/archive/delete", {
        method: "POST",
        body: JSON.stringify({ question_ids: [questionId] }),
      });
      const nextOffset =
        payload.result?.remaining && archive.items.length <= 1 && archive.offset > 0
          ? Math.max(0, archive.offset - archive.limit)
          : archive.offset;
      showToast("题目已删除", "该题及其错题记录已从本机移除。", "success", 2400);
      await loadAssessmentArchive({ offset: nextOffset });
    } catch (error) {
      showToast("删除题目失败", error.message, "error");
    }
  }

  window.clearAssessmentArchive = async function clearAssessmentArchive() {
    if (!window.confirm("清空全部题目归档与相关错题记录？正在进行的测试不会被中断。")) return;
    const button = $("#assessmentArchiveClear");
    if (button) button.disabled = true;
    try {
      const payload = await requestJSON("/api/assessment/archive/clear", {
        method: "POST",
        body: JSON.stringify({}),
      });
      state.assessment.archive.offset = 0;
      state.assessment.archive.items = [];
      state.assessment.archive.total = 0;
      state.assessment.archive.archivedTotal = 0;
      state.assessment.archive.hiddenActive = 0;
      showToast(
        "题目已清空",
        `已移除 ${formatNumber(payload.result?.deleted || 0)} 道归档题目。`,
        "success",
        2600
      );
      await loadAssessmentArchive({ offset: 0 });
    } catch (error) {
      showToast("清空题目失败", error.message, "error");
      if (button) button.disabled = false;
    }
  }

  window.openAssessmentArchive = function openAssessmentArchive() {
    openDialog($("#assessmentArchiveDialog"));
    void loadAssessmentArchive({ offset: 0 });
  }

  window.answerAssessment = async function answerAssessment(answer) {
    if (state.assessment.busy) return;
    state.assessment.busy = true;
    try {
      const body = { answer };
      if (state.assessment.question && state.assessment.question.judge && state.assessment.question.judge !== "auto") {
        body.models = modelChainForTask();
      }
      const payload = await requestJSON("/api/assessment/answer", {
        method: "POST",
        body: JSON.stringify(body),
      });
      state.assessment.session = payload;
      state.assessment.last = payload.last || null;
      state.assessment.question = payload.current || null;
      if (payload.rank_update) {
        state.assessment.rankUpdate = payload.rank_update;
      }
      if (payload.profile) {
        state.profile = payload.profile;
        void loadDashboard();
      }
      renderFeedback(payload.last);
      if (payload.last && payload.last.finished) {
        renderAssessmentQuestion();
        return;
      }
      const next = await requestJSON("/api/assessment/next");
      state.assessment.session = next;
      state.assessment.question = next.current || null;
      renderAssessmentRun();
    } catch (error) {
      showToast("提交失败", error.message, "error");
    } finally {
      state.assessment.busy = false;
    }
  }

  window.renderFeedback = function renderFeedback(last) {
    const container = $("#assessmentFeedback");
    if (!container) return;
    if (!last || !last.record) {
      container.hidden = true;
      return;
    }
    const record = last.record;
    container.hidden = false;
    const correctText = record.counted === false
      ? "本题不计入成绩"
      : record.correct ? "回答正确" : "回答错误";
    container.innerHTML = `
      <div class="feedback-card ${record.counted === false ? "neutral" : record.correct ? "correct" : "wrong"}">
        <strong>${correctText}</strong>
        ${record.counted === false ? "" : `<span>正确答案：${escapeHTML(record.correct_answer || "")}</span>`}
        ${record.feedback ? `<p>${escapeHTML(record.feedback)}</p>` : ""}
        ${record.explanation ? `<p>${escapeHTML(record.explanation)}</p>` : ""}
        <button class="subtle-button" id="nextAssessmentQuestion" type="button">下一题</button>
      </div>`;
    const nextButton = $("#nextAssessmentQuestion");
    if (nextButton) {
      nextButton.addEventListener("click", () => {
        container.hidden = true;
        if (state.assessment.last && state.assessment.last.finished) {
          void finishAssessment();
        } else {
          renderAssessmentRun();
        }
      });
    }
  }

  window.finishAssessment = async function finishAssessment() {
    window.clearTimeout(state.assessment.generationTimer);
    try {
      const payload = await requestJSON("/api/assessment/finish", { method: "POST", body: JSON.stringify({}) });
      state.assessment.result = payload.result || null;
      state.assessment.session = payload.result?.session || null;
      state.profile = payload.profile || null;
      const rankUpdate = payload.rank_update || state.assessment.rankUpdate;
      renderAssessmentStart();
      $("#assessmentRunPanel").hidden = true;
      $("#assessmentStartPanel").hidden = true;
      $("#assessmentResultPanel").hidden = false;
      renderAssessmentResult(rankUpdate);
      void loadDashboard();
    } catch (error) {
      showToast("无法完成检测", error.message, "error");
    }
  }

  window.renderAssessmentResult = function renderAssessmentResult(rankUpdate = null) {
    const result = state.assessment.result;
    const container = $("#assessmentResultBody");
    if (!container || !result) return;
    const accuracy = Math.round((result.accuracy || 0) * 100);
    const rank = rankUpdate?.profile?.rank || state.profile?.rank || result.rank || {};
    const rankKey = rankKeyFor(rank);
    const delta = Number(rankUpdate?.delta || 0);
    const beforeScore = rankUpdate?.before_score;
    const afterScore = rankUpdate?.after_score ?? rank.hidden_score;
    const sourceLabels = Object.entries(result.source_counts || {})
      .filter(([, count]) => Number(count) > 0)
      .map(([source, count]) => `${assessmentSourceLabel(source)} ${Number(count)} 道`);
    const calibrationLabels = Object.entries(result.calibration_counts || {})
      .filter(([, count]) => Number(count) > 0)
      .map(([status, count]) => `${assessmentCalibrationLabel(status)} ${Number(count)} 道`);
    container.innerHTML = `
      <div class="result-hero rank-theme-${rankKey}">
        <span class="rank-emblem rank-emblem-result">${rankIconMarkup(rank)}</span>
        <span class="rank-badge-large">${escapeHTML(rank.full_name || rank.name || "—")}</span>
        <strong>隐藏分 ${Math.round(afterScore || 0)}</strong>
        <small>${beforeScore != null ? `本场结算 ${beforeScore} → ${afterScore}` : "本场经验已计入学习档案"}</small>
      </div>
      <div class="result-metrics">
        <div><strong>${result.counted || 0}</strong><span>有效题数</span></div>
        <div><strong>${result.correct || 0}</strong><span>答对</span></div>
        <div><strong>${accuracy}%</strong><span>正确率</span></div>
        <div><strong class="${delta > 0 ? "score-gain" : delta < 0 ? "score-loss" : ""}">${delta > 0 ? "+" : ""}${delta || 0}</strong><span>隐藏分经验</span></div>
      </div>
      <p class="result-note assessment-result-provenance">
        ${sourceLabels.length ? `题目来源：${sourceLabels.join("、")}。` : ""}
        ${calibrationLabels.length ? `难度状态：${calibrationLabels.join("、")}。` : ""}
        ${result.fallback_used ? "模型出题未完成，本场已自动使用本地题库补齐。" : ""}
      </p>
      ${rankUpdate?.events?.length
        ? `<p class="result-note">本次对段位的影响：${rankUpdate.events.map((event) => {
            const labels = {
              promoted: "升段",
              demoted: "降段",
              promotion_watch: "进入晋级观察",
              demotion_watch: "进入降段观察",
              demotion_blocked_by_protection: "保护期内，不降段",
              promotion_watch_cleared: "晋级观察解除",
              demotion_watch_cleared: "降段观察解除",
              experience_gain: "经验达到升段线",
              experience_below_rank: "经验跌破段位线",
            };
            return labels[event] || event;
          }).join("、")}。隐藏分从 ${rankUpdate.before_score ?? ""} → ${rankUpdate.after_score ?? ""}。</p>`
        : rankUpdate
          ? `<p class="result-note">${delta >= 0 ? "答对的题目已转化为隐藏分经验" : "错题较多，本场扣除了隐藏分"}${rankUpdate.before_score != null && rankUpdate.after_score != null ? `：${rankUpdate.before_score} → ${rankUpdate.after_score}` : ""}。</p>`
          : `<p class="result-note">${result.counted < 8 ? "有效题数少于 8 道，本场不计入隐藏分。" : "本场经验已进入学习档案。"}</p>`}
      <div class="result-actions">
        <button class="primary-button" id="backToDashboard" type="button">回到首页</button>
        <button class="secondary-button" id="restartAssessment" type="button">再测一次</button>
      </div>`;
    $("#backToDashboard").addEventListener("click", () => showLanding());
    $("#restartAssessment").addEventListener("click", () => {
      state.assessment.result = null;
      state.assessment.session = null;
      state.assessment.rankUpdate = null;
      renderAssessmentStart();
    });
  }
