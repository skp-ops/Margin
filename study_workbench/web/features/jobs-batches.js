/** Background jobs, batches, notifications, and analysis submissions. */
  window.loadNotifiedJobIds = function loadNotifiedJobIds() {
    try {
      const value = JSON.parse(safeStorageGet(localStorage, STORAGE.notifiedJobs) || "[]");
      return Array.isArray(value) ? value.map(String) : [];
    } catch (_) {
      return [];
    }
  }

  window.rememberNotifiedJob = function rememberNotifiedJob(jobId) {
    if (state.notifiedJobIds.includes(jobId)) return;
    state.notifiedJobIds.push(jobId);
    state.notifiedJobIds = state.notifiedJobIds.slice(-100);
    safeStorageSet(localStorage, STORAGE.notifiedJobs, JSON.stringify(state.notifiedJobIds));
  }

  window.jobStatusLabel = function jobStatusLabel(job) {
    return {
      queued: "排队中",
      running: "解析中",
      saving: "保存中",
      needs_review: "待确认修复",
      completed: "已完成",
      failed: "失败",
      canceled: "已取消",
      interrupted: "服务重启后中断",
    }[job.status] || job.status;
  }

  window.batchStatusLabel = function batchStatusLabel(status) {
    return {
      queued: "排队中",
      running: "执行中",
      paused: "已暂停",
      needs_review: "有待确认修复",
      completed: "已完成",
      partial: "部分完成",
      failed: "失败",
      canceled: "已取消",
      interrupted: "已中断",
    }[status] || status;
  }

  window.modelChainPills = function modelChainPills(chain) {
    const models = Array.isArray(chain) ? chain : [];
    if (!models.length) return "";
    return models
      .map(
        (model, index) => `
          <span class="chain-pill ${index === 0 ? "primary" : ""}">
            <b>${index === 0 ? "主" : `备${index}`}</b>
            ${escapeHTML(model.name || model.model || "模型")}
          </span>`
      )
      .join('<span class="chain-arrow">→</span>');
  }

  window.renderJobAttempts = function renderJobAttempts(job) {
    const attempts = Array.isArray(job.model_attempts) ? job.model_attempts : [];
    if (!attempts.length) return "";
    const successful = attempts.find((attempt) => attempt.success);
    const finalLabel = successful
      ? ` · 最终 ${escapeHTML(successful.model_name || successful.model || job.model)}`
      : " · 无成功模型";
    return `
      <details class="attempt-details">
        <summary>模型尝试记录 · ${attempts.length} 次${finalLabel}</summary>
        <div class="attempt-table">
          ${attempts
            .map(
              (attempt) => `
                <div class="attempt-row ${attempt.success ? "success" : "failure"}">
                  <span class="attempt-result">${attempt.success ? "成功" : "失败"}</span>
                  <span><strong>${escapeHTML(attempt.model_name || attempt.model || "模型")}</strong><small>${escapeHTML(attempt.error_type || "完成")}</small></span>
                  <span>${Number(attempt.duration_ms || 0).toLocaleString("zh-CN")} ms</span>
                  <span>${formatNumber(attempt.usage?.total_tokens || 0)} tok · ${formatNumber(attempt.calls || 0)} 调用</span>
                  <span>${escapeHTML(attempt.currency || job.currency || "USD")} ${Number(attempt.estimated_cost || 0).toFixed(4)}</span>
                </div>`
            )
            .join("")}
        </div>
      </details>`;
  }

  window.renderRepairReview = function renderRepairReview(job) {
    const fields = Array.isArray(job.repair_fields) ? job.repair_fields : [];
    const diffs = Array.isArray(job.repair_diffs) ? job.repair_diffs : [];
    const repairs = Array.isArray(job.repairs) ? job.repairs : [];
    if (!fields.length && !diffs.length) return "";
    return `
      <details class="repair-details">
        <summary>局部 JSON 修复 · ${fields.length} 个字段</summary>
        <div class="repair-field-list">${fields.map((field) => `<code>${escapeHTML(field)}</code>`).join("")}</div>
        <div class="repair-diff-list">
          ${diffs
            .slice(0, 20)
            .map(
              (diff) => `
                <div>
                  <code>${escapeHTML(diff.path)}</code>
                  <span class="repair-before">${escapeHTML(String(diff.before ?? "缺失").slice(0, 500))}</span>
                  <span class="repair-arrow">→</span>
                  <span class="repair-after">${escapeHTML(String(diff.after ?? "删除").slice(0, 500))}</span>
                </div>`
            )
            .join("")}
        </div>
        ${
          repairs.length
            ? `<div class="repair-audit">${repairs
                .map(
                  (repair) =>
                    `<span>#${formatNumber(repair.number || 0)} ${escapeHTML(repair.model || job.model || "模型")} · ${escapeHTML(repair.status || "")} · ${formatNumber(repair.usage?.total_tokens || 0)} tokens</span>`
                )
                .join("")}</div>`
            : ""
        }
        ${
          job.status === "needs_review"
            ? `<div class="repair-review-actions"><span>确认前不会写入文章 JSON。</span><button type="button" class="secondary-button" data-resolve-job="${escapeHTML(job.id)}" data-accept-repair="false">拒绝</button><button type="button" class="primary-button small-primary" data-resolve-job="${escapeHTML(job.id)}" data-accept-repair="true">接受并保存</button></div>`
            : ""
        }
      </details>`;
  }

  window.renderJobCenter = function renderJobCenter() {
    const button = $("#jobCenterButton");
    const active = state.jobs.filter((job) => ["queued", "running", "saving", "needs_review"].includes(job.status));
    button.hidden = state.jobs.length === 0 && state.batches.length === 0;
    button.classList.toggle("is-running", active.length > 0);
    $("#jobCenterLabel").textContent = active.length ? `${active.length} 个任务进行中` : "后台任务";
    $("#jobBadge").textContent = String(active.length || state.jobs.length + state.batches.length);
  }

  window.renderJobsList = function renderJobsList() {
    const container = $("#jobsList");
    if (!state.jobs.length) {
      container.innerHTML = `
        <div class="jobs-empty">
          <strong>暂无后台解析任务</strong>
          <p>提交文章后，可以关闭编辑窗口继续浏览其他内容。</p>
        </div>`;
      return;
    }
    container.innerHTML = state.jobs
      .map((job) => {
        const article = job.article;
        const warnings = Array.isArray(job.warnings) ? job.warnings : [];
        const outputLimited =
          (Array.isArray(job.model_attempts) ? job.model_attempts : []).some(
            (attempt) => attempt?.error_type === "output_limit"
          ) ||
          /输出达到长度上限|精读 JSON 被截断|output_limit/.test(
            String(job.error || "")
          );
        const segmented = job.analysis_mode === "segmented";
        const segmentTotal = Math.max(0, Number(job.segment_plan?.total) || 0);
        const segmentCompleted = Math.max(
          0,
          Number(job.segment_progress?.completed) || 0
        );
        const segmentFailed = Math.max(
          0,
          Number(job.segment_progress?.failed) || 0
        );
        const segmentReused = Math.max(
          0,
          Number(job.segment_progress?.reused) || 0
        );
        const segmentStates = Array.isArray(job.segment_states)
          ? job.segment_states
          : [];
        const failedIndexes = segmentStates
          .filter((row) => row && row.status === "failed")
          .map((row) => Number(row.index) + 1)
          .filter(Number.isFinite);
        const resumeFrom = segmentCompleted + 1;
        const jobTitle = job.title_hint || article?.title || "未命名精读";
        const segmentGridMarkup =
          segmented && segmentTotal
            ? `<div class="segment-grid" role="list" aria-label="分段进度详情">${Array.from(
                { length: segmentTotal },
                (_, index) => {
                  const row = segmentStates.find(
                    (item) => item && Number(item.index) === index
                  );
                  const statusClass = row?.status === "failed"
                    ? "is-failed"
                    : row?.reused
                      ? "is-reused"
                      : row
                        ? "is-completed"
                        : "is-pending";
                  const paragraphs =
                    row && Number.isFinite(Number(row.paragraphs))
                      ? Number(row.paragraphs)
                      : null;
                  const title = `第 ${index + 1} 段${
                    paragraphs !== null ? ` · ${paragraphs} 个段落` : ""
                  }${
                    row?.status === "failed"
                      ? " · 解析失败"
                      : row?.reused
                        ? " · 已复用"
                        : row
                          ? " · 已完成"
                          : " · 待解析"
                  }`;
                  return `<span class="segment-block ${statusClass}" title="${escapeHTML(title)}">${index + 1}${
                    paragraphs !== null ? `<i>${paragraphs}</i>` : ""
                  }</span>`;
                }
              ).join("")}</div>`
            : "";
        return `
          <article class="job-card ${escapeHTML(job.status)}">
            <header>
              <span class="job-state-dot"></span>
              <strong>${escapeHTML(jobStatusLabel(job))}</strong>
              <small>${escapeHTML(formatDate(job.created_at))}</small>
            </header>
            <h3>${escapeHTML(job.title_hint || article?.title || "未命名精读")}</h3>
            <p>${escapeHTML(job.stage || "")}${job.model ? ` · ${escapeHTML(job.model)}` : ""}${job.batch_id ? " · 批次子任务" : ""}</p>
            <p class="job-depth-line">解析程度：${escapeHTML(depthLabel(job.analysis_depth))}</p>
            ${
              segmented && segmentTotal
                ? `<div class="segment-progress-line"><span>分段 ${formatNumber(segmentCompleted)}/${formatNumber(segmentTotal)}</span>${segmentReused ? `<span>复用 ${formatNumber(segmentReused)} 段</span>` : ""}${segmentFailed ? `<span class="is-failed">失败 ${formatNumber(segmentFailed)} 段</span>` : ""}</div>${segmentGridMarkup}`
                : ""
            }
            ${
              failedIndexes.length
                ? `<div class="segment-failed-list">失败段：${failedIndexes
                    .slice(0, 3)
                    .map((index) => `第 ${index} 段`)
                    .join("、")}${failedIndexes.length > 3 ? ` 等 ${failedIndexes.length} 段` : ""}</div>`
                : ""
            }
            <div class="job-chain">${modelChainPills(job.model_chain)}</div>
            <div class="job-progress-track"><i style="width:${Math.max(2, Math.min(100, Number(job.progress) || 0))}%"></i></div>
            ${
              job.attempt_count || job.usage?.total_tokens
                ? `<div class="job-usage-line"><span>${formatNumber(job.attempt_count || job.model_attempts?.length || 0)} 个模型尝试</span><span>${formatNumber(job.usage?.total_tokens || 0)} tokens</span><span>${formatNumber(job.calls || 0)} 次调用</span><span>${escapeHTML(job.currency || "USD")} ${Number(job.estimated_cost || 0).toFixed(4)}</span>${job.usage?.estimated ? "<em>含估算用量</em>" : ""}</div>`
                : ""
            }
            ${renderJobAttempts(job)}
            ${renderRepairReview(job)}
            ${
              job.error
                ? `<div class="job-error">${escapeHTML(job.error)}${
                    outputLimited
                      ? `<div class="job-error-actions"><button type="button" class="subtle-button" data-raise-output>提高模型输出上限</button><span>在“设置 → 模型中心 → 大模型上下文与输出”中调整“单次最大输出 tokens”后重试。</span></div>`
                      : ""
                  }${
                    job.details
                      ? `<details class="job-raw-details"><summary>查看模型原始响应 / 错误详情</summary><pre>${escapeHTML(String(job.details).slice(0, 30000))}</pre><button type="button" class="subtle-button" data-copy-job-details="${escapeHTML(job.id)}">复制完整响应</button></details>`
                      : job.has_details
                        ? `<button type="button" class="subtle-button job-load-details" data-load-job-details="${escapeHTML(job.id)}">查看模型原始响应</button>`
                      : ""
                  }</div>`
                : ""
            }
            ${
              warnings.length
                ? `<div class="job-warning">${warnings.length} 条质量提示：${escapeHTML(warnings.slice(0, 2).join("；"))}</div>`
                : ""
            }
            ${
              job.status === "completed" && article
                ? `<footer><span>${formatNumber(article.paragraph_count)} 段 · ${formatNumber(article.exercise_count)} 练习</span><button type="button" class="subtle-button" data-open-job-id="${escapeHTML(job.id)}">打开精读</button></footer>`
                : ["failed", "interrupted", "canceled"].includes(job.status)
                  ? segmented && job.raw_input_saved
                    ? `<footer><span>已保存 ${formatNumber(segmentCompleted)} 段断点</span><button type="button" class="subtle-button" data-resume-job-id="${escapeHTML(job.id)}" aria-label="从第 ${resumeFrom} 段继续解析《${escapeHTML(jobTitle)}》">从第 ${resumeFrom} 段继续</button></footer>`
                    : `<footer><span>${escapeHTML(jobStatusLabel(job))}</span><button type="button" class="subtle-button" data-retry-job-id="${escapeHTML(job.id)}">单篇重试</button></footer>`
                  : job.status === "running" && segmented
                    ? `<footer><span>分段解析进行中</span><button type="button" class="subtle-button" data-cancel-job-id="${escapeHTML(job.id)}" aria-label="取消任务《${escapeHTML(jobTitle)}》">取消任务</button></footer>`
                    : ""
            }
          </article>`;
      })
      .join("");
  }

  window.cancelAnalysisJob = async function cancelAnalysisJob(jobId) {
    const payload = await requestJSON(
      `/api/analyze-jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: "POST", body: JSON.stringify({}) }
    );
    if (Array.isArray(payload.jobs)) {
      state.jobs = payload.jobs;
      state.jobStatuses = Object.fromEntries(
        payload.jobs.map((job) => [job.id, job.status])
      );
    }
    renderJobs();
    showToast("任务已取消", "已完成的分段断点会保留，可随时从断点继续。", "success");
  }

  window.resumeAnalysisJob = async function resumeAnalysisJob(jobId) {
    const job = state.jobs.find((item) => item.id === jobId);
    if (!job) throw new ApiError("找不到原任务，无法续跑。");
    const segmentCompleted = Math.max(
      0,
      Number(job.segment_progress?.completed) || 0
    );
    const requestBody = {
      models: modelChainForTask(),
      article: {
        // 原文保存在服务端断点目录（raw_input_saved），续跑时由后端恢复。
        text: "",
        title_hint: job.title_hint || "",
        source_hint: "",
      },
      options: {
        analysis_depth: ANALYSIS_DEPTHS.includes(job.analysis_depth)
          ? job.analysis_depth
          : DEFAULT_ANALYSIS_DEPTH,
        exercise_level: normalizeExerciseLevel(job.exercise_level),
        focus_presets: Array.isArray(job.focus_presets)
          ? job.focus_presets
          : [],
        focus: "",
        fallback_limit: Math.max(0, Number(job.fallback_limit) || 0),
        max_attempts: Math.max(1, Number(job.max_attempts) || 3),
        save_raw_input: true,
        resume_from: job.id,
        max_parallel_segments: window.readMaxParallelSegments?.() || 1,
      },
    };
    let result;
    try {
      result = await requestJSON("/api/analyze-jobs", {
        method: "POST",
        body: JSON.stringify(requestBody),
      });
    } catch (error) {
      const budgetMessage = budgetConfirmationMessage(error);
      if (
        !budgetMessage ||
        !window.confirm(`${budgetMessage}\n\n仍要确认超预算从断点续跑这次任务吗？`)
      ) throw error;
      requestBody.options.budget_confirmed = true;
      result = await requestJSON("/api/analyze-jobs", {
        method: "POST",
        body: JSON.stringify(requestBody),
      });
    }
    state.jobs = [
      result.job,
      ...state.jobs.filter((item) => item.id !== result.job.id),
    ];
    state.jobStatuses[result.job.id] = result.job.status;
    renderJobs();
    showToast(
      "已从断点续跑",
      `将从第 ${segmentCompleted + 1} 段继续解析，已完成分段会被复用。`,
      "success"
    );
  }

  window.renderBatchList = function renderBatchList() {
    const container = $("#batchList");
    if (!container) return;
    if (!state.batches.length) {
      container.innerHTML = '<div class="batch-empty">暂无批次。批量导入多篇 Markdown / TXT 后会显示整体进度。</div>';
      return;
    }
    container.innerHTML = state.batches
      .map((batch) => {
        const summary = batch.summary || {};
        const active = ["queued", "running", "paused", "needs_review"].includes(batch.status);
        return `
          <article class="batch-card ${escapeHTML(batch.status)}">
            <header>
              <div><span class="batch-state-dot"></span><strong>${escapeHTML(batchStatusLabel(batch.status))}</strong><small>${escapeHTML(formatDate(batch.created_at))}</small></div>
              <span>${formatNumber(summary.completed || 0)} / ${formatNumber(summary.total || batch.children?.length || 0)} 完成</span>
            </header>
            <div class="batch-stat-row">
              <span><b>${formatNumber(summary.completed || 0)}</b> 成功</span>
              <span><b>${formatNumber(summary.failed || 0)}</b> 失败</span>
              <span><b>${formatNumber(summary.active || 0)}</b> 进行中</span>
              <span><b>${formatNumber(summary.terminal || 0)}</b> / ${formatNumber(summary.total || 0)} 已结束</span>
            </div>
            <div class="batch-actions">
              ${active && !batch.paused ? `<button type="button" class="subtle-button" data-batch-action="${escapeHTML(batch.id)}" data-batch-operation="pause">暂停队列</button>` : ""}
              ${batch.paused ? `<button type="button" class="subtle-button" data-batch-action="${escapeHTML(batch.id)}" data-batch-operation="resume">继续队列</button>` : ""}
              ${active ? `<button type="button" class="subtle-button" data-batch-action="${escapeHTML(batch.id)}" data-batch-operation="cancel">取消未开始</button>` : ""}
            </div>
            <details class="batch-children">
              <summary>展开 ${formatNumber(batch.children?.length || 0)} 篇子任务</summary>
              <div>
                ${(batch.children || [])
                  .map(
                    (child) => `
                      <div class="batch-child-row ${escapeHTML(child.status)}">
                        <span class="batch-child-dot"></span>
                        <span><strong>${escapeHTML(child.title_hint || "未命名文章")}</strong><small>${escapeHTML(child.stage || batchStatusLabel(child.status))}${child.error ? ` · ${escapeHTML(child.error)}` : ""}</small></span>
                        <span>${formatNumber(child.attempt_count || 0)} 尝试 · ${formatNumber(child.usage?.total_tokens || 0)} tok</span>
                        ${child.article_id ? `<button type="button" class="subtle-button" data-open-batch-article="${escapeHTML(child.article_id)}">打开精读</button>` : ""}
                        ${["failed", "interrupted", "canceled"].includes(child.status) && child.job_id ? `<button type="button" class="subtle-button" data-batch-retry="${escapeHTML(batch.id)}" data-batch-child="${escapeHTML(child.id)}">重试</button>` : ""}
                      </div>`
                  )
                  .join("")}
              </div>
            </details>
          </article>`;
      })
      .join("");
  }

  window.renderJobs = function renderJobs() {
    renderJobCenter();
    renderBatchList();
    renderJobsList();
    const finished = state.jobs.filter((job) => ["completed", "failed", "canceled", "interrupted"].includes(job.status)).length;
    const active = state.jobs.filter((job) => ["queued", "running", "saving", "needs_review"].includes(job.status)).length;
    $("#jobsSummary").textContent = state.jobs.length
      ? `${active} 个进行中 · ${finished} 个已结束${state.queuePaused ? " · 队列已暂停" : ""}`
      : "暂无后台任务";
    $("#clearFinishedJobs").disabled = finished === 0;
    const finishedBatches = state.batches.filter((batch) =>
      ["completed", "failed", "partial", "canceled", "interrupted"].includes(
        batch.status
      )
    ).length;
    const clearBatches = $("#clearFinishedBatches");
    if (clearBatches) clearBatches.disabled = finishedBatches === 0;
    window.renderImportManager?.();
  }

  window.openJobsDialog = function openJobsDialog() {
    renderJobs();
    openDialog($("#jobsDialog"));
  }

  window.requestNotificationPermission = async function requestNotificationPermission() {
    if (!state.route.systemNotifications) return;
    if (!("Notification" in window) || Notification.permission !== "default") return;
    try {
      await Notification.requestPermission();
    } catch (_) {
      // In-app notifications remain available when system notifications are blocked.
    }
  }

  window.showCompletionNotification = function showCompletionNotification(jobs) {
    if (!jobs.length) return;
    const first = jobs[0];
    const title = first.article?.title || first.title_hint || "精读任务";
    const message = jobs.length === 1 ? `《${title}》解析完成并已加入文章库。` : `${jobs.length} 个后台解析任务已完成。`;
    showToast("后台解析完成", message, "success", 7000);
    if (
      state.route.systemNotifications &&
      "Notification" in window &&
      Notification.permission === "granted"
    ) {
      try {
        new Notification("精读解析完成", {
          body: message,
          icon: "/assets/brand/apple-touch-icon.png",
          tag: `periodical-job-${first.id}`,
        });
      } catch (_) {
        // The in-app toast is the fallback.
      }
    }
  }

  window.processJobSnapshot = async function processJobSnapshot(snapshot, { notify = true } = {}) {
    const previous = state.jobStatuses;
    const jobs = Array.isArray(snapshot) ? snapshot : snapshot?.jobs;
    const nextJobs = Array.isArray(jobs) ? jobs : [];
    const newlyCompleted = nextJobs.filter(
      (job) =>
        job.status === "completed" &&
        previous[job.id] !== "completed" &&
        !state.notifiedJobIds.includes(job.id)
    );
    const newlyFailed = nextJobs.filter(
      (job) =>
        job.status === "failed" &&
        previous[job.id] !== "failed" &&
        !state.notifiedJobIds.includes(job.id)
    );
    const newlyReview = nextJobs.filter(
      (job) =>
        job.status === "needs_review" &&
        previous[job.id] !== "needs_review" &&
        !state.notifiedJobIds.includes(job.id)
    );
    const existingJobs = new Map(state.jobs.map((job) => [job.id, job]));
    state.jobs = nextJobs.map((job) => {
      const existing = existingJobs.get(job.id);
      return job.has_details && existing?.details ? { ...job, details: existing.details } : job;
    });
    state.jobStatuses = Object.fromEntries(nextJobs.map((job) => [job.id, job.status]));
    if (Array.isArray(snapshot?.batches)) state.batches = snapshot.batches;
    if (typeof snapshot?.queue_paused === "boolean") state.queuePaused = snapshot.queue_paused;
    renderJobs();
    for (const job of [...newlyCompleted, ...newlyFailed, ...newlyReview]) rememberNotifiedJob(job.id);
    if (notify && newlyCompleted.length) {
      if (state.route.notifyJobCompletion !== false) {
        showCompletionNotification(newlyCompleted);
      }
      await loadArticles();
    }
    if (notify && state.route.notifyJobFailures !== false && newlyFailed.length) {
      showToast("后台解析失败", newlyFailed[0].error || "请打开后台任务查看详情。", "error", 7000);
    }
    if (notify && state.route.notifyJobFailures !== false && newlyReview.length) {
      showToast("局部修复等待确认", "打开后台任务，比较修复前后字段后接受或拒绝。", "info", 8000);
    }
  }

  window.pollJobs = async function pollJobs({ notify = true } = {}) {
    try {
      const payload = await requestJSON("/api/analyze-jobs");
      await processJobSnapshot(payload, { notify });
    } catch (_) {
      // A transient local connection failure should not spam the user every few seconds.
    }
  }

  window.startJobEventStream = function startJobEventStream() {
    if (!("EventSource" in window)) return;
    state.jobStream?.close();
    const stream = new EventSource("/api/analyze-jobs/events");
    state.jobStream = stream;
    stream.addEventListener("jobs", (event) => {
      try {
        const payload = JSON.parse(event.data);
        void processJobSnapshot(payload, { notify: true });
      } catch (_) {
        // Ignore malformed stream events; the fallback poll will recover state.
      }
    });
  }

  window.submitAnalysis = async function submitAnalysis(event) {
    event.preventDefault();
    if (state.analysisBusy) return;
    $("#analysisError").hidden = true;
    if (!apiReady()) {
      showAnalysisError(new ApiError("还没有配置模型 API。点击右侧“更改模型 API”完成设置。"));
      return;
    }
    const text = $("#articleText").value.trim();
    if (text.length < 120) {
      showAnalysisError(new ApiError("文章内容太短，至少需要一段完整的英文正文。"));
      $("#articleText").focus();
      return;
    }
    state.analysisBusy = true;
    $("#generateStudy").disabled = true;
    void requestNotificationPermission();
    try {
      const requestBody = window.analysisRequestPayload({
        includeRawInput: true,
      });
      let result;
      try {
        result = await requestJSON("/api/analyze-jobs", {
          method: "POST",
          body: JSON.stringify(requestBody),
        });
      } catch (error) {
        const budgetMessage = budgetConfirmationMessage(error);
        if (
          !budgetMessage ||
          !window.confirm(
            `${budgetMessage}\n\n取消后可以缩小文章、降低模型链或调整预算。仍要确认超预算提交这次任务吗？`
          )
        ) throw error;
        requestBody.options.budget_confirmed = true;
        result = await requestJSON("/api/analyze-jobs", {
          method: "POST",
          body: JSON.stringify(requestBody),
        });
      }
      state.jobs = [result.job, ...state.jobs.filter((job) => job.id !== result.job.id)];
      state.jobStatuses[result.job.id] = result.job.status;
      renderJobs();
      closeDialog($("#analysisDialog"));
      $("#articleText").value = "";
      $("#articleTitle").value = "";
      $("#articleSource").value = "";
      $("#analysisFocus").value = "";
      updateArticleCounts();
      showToast(
        "已加入后台解析",
        `模型链共 ${result.job.model_chain?.length || 1} 个模型；可以继续浏览或关闭页面。`,
        "success"
      );
    } catch (error) {
      showAnalysisError(error);
    } finally {
      state.analysisBusy = false;
      $("#generateStudy").disabled = false;
    }
  }

  window.openRawJson = async function openRawJson(articleId = state.activeId) {
    if (!articleId) return;
    const article = state.articles.find((item) => item.id === articleId) || state.activeArticle || {};
    const title = articleTitle(article);
    $("#rawDialogSubtitle").textContent = `${title} · 文件中的原始结构化数据`;
    $("#rawJsonContent").textContent = "正在读取 JSON…";
    $("#rawMetaLabel").textContent = article.file_name || "JSON";
    $("#rawDownloadLink").href = `/api/articles/${encodeURIComponent(articleId)}/download`;
    openDialog($("#rawDialog"));
    try {
      const payload = await requestJSON(`/api/articles/${encodeURIComponent(articleId)}`);
      state.rawJson = JSON.stringify(payload.data, null, 2);
      $("#rawJsonContent").textContent = state.rawJson;
    } catch (error) {
      state.rawJson = "";
      $("#rawJsonContent").textContent = `读取失败：${error.message}`;
    }
  }

  window.copyText = async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      let copied = false;
      try {
        copied = document.execCommand("copy");
      } catch (_) {
        copied = false;
      }
      textarea.remove();
      return copied;
    }
  }

  window.openDeleteDialog = function openDeleteDialog(articleId = state.activeId) {
    if (!articleId) return;
    state.pendingDeleteId = articleId;
    openDialog($("#deleteDialog"));
  }

  window.confirmDelete = async function confirmDelete() {
    const id = state.pendingDeleteId;
    if (!id) return;
    const returnToLibrary = state.view === "library";
    const currentIndex = state.articles.findIndex((article) => article.id === id);
    const button = $("#confirmDelete");
    button.disabled = true;
    button.textContent = "正在移动…";
    try {
      const result = await requestJSON(`/api/articles/${encodeURIComponent(id)}`, { method: "DELETE" });
      closeDialog($("#deleteDialog"));
      await loadArticles();
      if (returnToLibrary) {
        state.selectedArticleIds.delete(id);
        showLibraryManager({ updateHistory: false });
      } else {
        const remaining = state.articles[Math.min(Math.max(currentIndex, 0), state.articles.length - 1)];
        if (remaining) selectArticle(remaining.id, { historyMode: "replace", force: true });
        else showLibraryManager({ updateHistory: true });
      }
      showToast("已移至回收区", result.trash_path || "JSON 已移动到 data/trash，可恢复。", "success");
      state.pendingDeleteId = "";
    } catch (error) {
      state.pendingDeleteId = id;
      showToast("移除失败", error.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "移至回收区";
    }
  }

  window.importFiles = async function importFiles(fileList) {
    const returnToLibrary = state.view === "library";
    const returnToImports = state.view === "imports";
    const files = Array.from(fileList || []).filter((file) => file.name.toLowerCase().endsWith(".json"));
    if (!files.length) {
      showToast("没有可导入的文件", "请选择 .json 格式的精读文件。", "error");
      return;
    }
    const imported = [];
    const failures = [];
    for (const file of files) {
      try {
        if (file.size > 5 * 1024 * 1024) throw new Error("文件超过 5 MB");
        const text = await file.text();
        let data;
        try {
          data = JSON.parse(text);
        } catch (_) {
          throw new Error("不是有效的 JSON");
        }
        const result = await requestJSON("/api/articles", {
          method: "POST",
          body: JSON.stringify({ data, filename: file.name }),
        });
        imported.push(result.article);
      } catch (error) {
        failures.push(`${file.name}: ${error.message}`);
      }
    }
    if (imported.length) {
      await loadArticles();
      if (returnToLibrary) {
        showLibraryManager({ updateHistory: false });
      } else if (returnToImports) {
        renderImportManager();
      } else {
        selectArticle(imported[0].id, { notice: `已导入 ${imported.length} 个精读 JSON 文件。` });
      }
      showToast(
        `已导入 ${imported.length} 个文件`,
        failures.length ? `另有 ${failures.length} 个文件失败：${failures[0]}` : "文章库已刷新。",
        "success"
      );
    } else {
      showToast("导入失败", failures[0] || "没有有效文件。", "error");
    }
  }

  window.inferBatchTitle = function inferBatchTitle(file, text) {
    const heading = text.match(/^\s*#\s+(.+?)\s*$/m)?.[1]?.trim();
    if (heading) return heading;
    return file.name
      .replace(/\.(md|markdown|txt)$/i, "")
      .replace(/[_-]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  window.addBatchFiles = async function addBatchFiles(fileList) {
    const files = Array.from(fileList || []).filter((file) => /\.(md|markdown|txt)$/i.test(file.name));
    if (!files.length) {
      showToast("没有可导入的文章", "请选择 .md、.markdown 或 .txt 文件。", "error");
      return;
    }
    const remaining = Math.max(0, 50 - state.batchArticles.length);
    if (!remaining) {
      showToast("批次已满", "单个批次最多 50 篇文章。", "error");
      return;
    }
    const failures = [];
    for (const file of files.slice(0, remaining)) {
      try {
        if (file.size > 5 * 1024 * 1024) throw new Error("文件超过 5 MB");
        const text = (await file.text()).trim();
        if (text.length < 120) throw new Error("正文少于 120 个字符");
        state.batchArticles.push({
          clientId: createModelId(),
          filename: file.name,
          title: inferBatchTitle(file, text),
          source: "",
          text,
          exerciseLevel: readExerciseLevel("batch"),
          primaryModelId: state.selectedModelId,
        });
      } catch (error) {
        failures.push(`${file.name}: ${error.message}`);
      }
    }
    renderBatchArticles();
    if (failures.length) {
      showToast("部分文件未加入", failures.slice(0, 2).join("；"), "error", 7000);
    }
    scheduleBatchEstimates();
  }

  window.renderBatchArticles = function renderBatchArticles() {
    const container = $("#batchArticleList");
    $("#batchArticleCount").textContent = String(state.batchArticles.length);
    $("#submitBatch").disabled = state.batchArticles.length === 0 || !apiReady();
    if (!state.batchArticles.length) {
      container.innerHTML = '<div class="batch-empty">还没有文章。选择或拖入文件后会显示在这里。</div>';
      $("#batchEstimateSummary").textContent = "选择文件后显示预估费用";
      return;
    }
    container.innerHTML = state.batchArticles
      .map(
        (article, index) => `
          <article class="batch-article-row" data-batch-article="${escapeHTML(article.clientId)}">
            <span class="batch-row-index">${String(index + 1).padStart(2, "0")}</span>
            <label class="field">
              <span>标题</span>
              <input type="text" data-batch-field="title" value="${escapeHTML(article.title)}" autocomplete="off">
            </label>
            <label class="field">
              <span>来源</span>
              <input type="text" data-batch-field="source" value="${escapeHTML(article.source)}" placeholder="可选" autocomplete="off">
            </label>
            <label class="field batch-model-select">
              <span>链首模型</span>
              <select data-batch-field="primaryModelId">
                ${state.models.map((model) => `<option value="${escapeHTML(model.id)}" ${model.id === article.primaryModelId ? "selected" : ""}>${escapeHTML(modelDisplayName(model))}</option>`).join("")}
              </select>
            </label>
            <label class="field">
              <span>练习</span>
              <select data-batch-field="exerciseLevel" aria-label="练习档位">
                ${EXERCISE_LEVELS.map((level) => `<option value="${level}" ${level === article.exerciseLevel ? "selected" : ""}>${EXERCISE_LEVEL_LABELS[level]}</option>`).join("")}
              </select>
            </label>
            <div class="batch-row-actions">
              <span data-batch-estimate="${escapeHTML(article.clientId)}">等待估算</span>
              <button type="button" class="text-danger-button" data-remove-batch-article="${escapeHTML(article.clientId)}">移除</button>
            </div>
            <details class="batch-source-preview">
              <summary>${escapeHTML(article.filename)} · ${formatNumber(article.text.split(/\s+/).filter(Boolean).length)} words</summary>
              <pre>${escapeHTML(article.text.slice(0, 2400))}${article.text.length > 2400 ? "\n…" : ""}</pre>
            </details>
          </article>`
      )
      .join("");
  }

  window.loadBatchEstimates = async function loadBatchEstimates() {
    if (!state.batchArticles.length) {
      $("#batchEstimateSummary").textContent = "选择文件后显示预估费用";
      return;
    }
    if (!apiReady()) {
      $("#batchEstimateSummary").textContent = "请先配置模型后估算";
      return;
    }
    const totals = {};
    for (const article of state.batchArticles) {
      const target = $(`[data-batch-estimate="${article.clientId}"]`);
      if (target) target.textContent = "估算中…";
      try {
        const payload = await requestJSON("/api/estimate", {
          method: "POST",
          body: JSON.stringify({
            models: modelChainForTask(article.primaryModelId),
            article: {
              text: article.text,
              title_hint: article.title,
              source_hint: article.source,
            },
            options: {
              exercise_level: normalizeExerciseLevel(article.exerciseLevel),
              focus_presets: readFocusPresets("batch"),
              analysis_depth: $("#batchAnalysisDepth").value || DEFAULT_ANALYSIS_DEPTH,
              fallback_limit: state.route.fallbackLimit,
              max_attempts: state.route.maxAttempts,
            },
          }),
        });
        const estimate = payload.estimate;
        if (target) {
          target.textContent = `${formatNumber(estimate.estimated_input_tokens)} in · ${formatNumber(estimate.estimated_output_tokens_min)}–${formatNumber(estimate.estimated_output_tokens_max)} out`;
        }
        for (const [currency, values] of Object.entries(estimate.currencies || {})) {
          totals[currency] = (totals[currency] || 0) + Number(values.maximum || 0);
        }
      } catch (error) {
        if (target) target.textContent = "估算失败";
      }
    }
    const cost = Object.entries(totals)
      .map(([currency, value]) => `${currency} ${value.toFixed(4)}`)
      .join(" · ");
    $("#batchEstimateSummary").textContent = `${state.batchArticles.length} 篇 · 预计最坏 ${cost || "未设置价格"}`;
  }

  window.scheduleBatchEstimates = function scheduleBatchEstimates(delay = 320) {
    window.clearTimeout(state.batchEstimateTimer);
    state.batchEstimateTimer = window.setTimeout(() => void loadBatchEstimates(), delay);
  }

  window.applyBatchExerciseLevel = function applyBatchExerciseLevel(level) {
    const nextLevel = normalizeExerciseLevel(level);
    state.batchArticles.forEach((article) => {
      article.exerciseLevel = nextLevel;
    });
    renderBatchArticles();
    scheduleBatchEstimates();
  }

  window.openBatchDialog = function openBatchDialog() {
    updateApiUI();
    $("#batchError").hidden = true;
    $("#batchSaveRawInput").checked = state.route.saveRawInput;
    renderFocusPresetGroups();
    window.setExerciseLevelPicker("batch", state.defaultExerciseLevel);
    window.setFocusPresetGroup("batch", state.defaultFocusPresets);
    $("#batchAnalysisDepth").value =
      state.defaultAnalysisDepth || DEFAULT_ANALYSIS_DEPTH;
    state.batchAnalysisDepth = $("#batchAnalysisDepth").value;
    renderBatchArticles();
    renderModelChainPreviews();
    openDialog($("#batchDialog"));
    if (!state.batchArticles.length) $("#batchDropzone").focus();
    void loadBatchEstimates();
  }

  window.submitBatch = async function submitBatch(event) {
    event.preventDefault();
    if (!apiReady() || !state.batchArticles.length) return;
    $("#batchError").hidden = true;
    const button = $("#submitBatch");
    button.disabled = true;
    button.querySelector("span").textContent = "正在创建批次…";
    try {
      const requestBody = {
        models: modelChainForTask(),
        articles: state.batchArticles.map((article) => ({
          text: article.text,
          title_hint: article.title,
          source_hint: article.source,
          exercise_level: normalizeExerciseLevel(article.exerciseLevel),
          analysis_depth: $("#batchAnalysisDepth").value || DEFAULT_ANALYSIS_DEPTH,
          api: modelChainForTask(article.primaryModelId),
        })),
        options: {
          fallback_limit: state.route.fallbackLimit,
          max_attempts: state.route.maxAttempts,
          exercise_level: readExerciseLevel("batch"),
          focus_presets: readFocusPresets("batch"),
          analysis_depth: $("#batchAnalysisDepth").value || DEFAULT_ANALYSIS_DEPTH,
        },
        save_raw_input: $("#batchSaveRawInput").checked,
      };
      let result;
      try {
        result = await requestJSON("/api/batches", {
          method: "POST",
          body: JSON.stringify(requestBody),
        });
      } catch (error) {
        const budgetMessage = budgetConfirmationMessage(error);
        if (
          !budgetMessage ||
          !window.confirm(
            `${budgetMessage}\n\n取消后可以减少文章、降低模型链或调整预算。仍要确认超预算提交整个批次吗？`
          )
        ) throw error;
        requestBody.options.budget_confirmed = true;
        result = await requestJSON("/api/batches", {
          method: "POST",
          body: JSON.stringify(requestBody),
        });
      }
      state.jobs = Array.isArray(result.jobs) ? result.jobs : state.jobs;
      state.jobStatuses = Object.fromEntries(state.jobs.map((job) => [job.id, job.status]));
      state.batches = [result.batch, ...state.batches.filter((batch) => batch.id !== result.batch.id)];
      state.batchArticles = [];
      renderBatchArticles();
      renderJobs();
      closeDialog($("#batchDialog"));
      openJobsDialog();
      showToast("批次已加入顺序队列", `${result.batch.summary?.total || 0} 篇文章会逐篇执行，单篇失败不影响后续。`, "success", 6500);
    } catch (error) {
      $("#batchError").textContent = error.message;
      $("#batchError").hidden = false;
    } finally {
      button.disabled = state.batchArticles.length === 0;
      button.querySelector("span").textContent = "加入顺序队列";
    }
  }
