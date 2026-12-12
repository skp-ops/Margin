/** DOM, keyboard, storage, offline, and lifecycle event bindings. */
  window.bindEvents = function bindEvents() {
    installInteractionFeedback();
    bindSidebarResizers();
    installKeyboardNavigation();
    function bindPreferenceRadioGroup(control, selector, onChange) {
      if (!control) return;
      const buttons = $$(selector, control);
      const commit = (button) => {
        button.setAttribute("aria-checked", "true");
        onChange(button);
      };
      control.addEventListener("click", (event) => {
        const button = event.target.closest?.(selector);
        if (button) commit(button);
      });
      control.addEventListener("keydown", (event) => {
        const current = event.target.closest?.(selector);
        if (!current) return;
        const index = buttons.indexOf(current);
        let nextIndex = index;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") {
          nextIndex = (index + 1) % buttons.length;
        } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
          nextIndex = (index - 1 + buttons.length) % buttons.length;
        } else if (event.key === "Home") {
          nextIndex = 0;
        } else if (event.key === "End") {
          nextIndex = buttons.length - 1;
        } else {
          return;
        }
        event.preventDefault();
        commit(buttons[nextIndex]);
        buttons[nextIndex].focus();
      });
    }
    $$('input[name="workbenchTheme"]').forEach((input) => {
      input.addEventListener("change", (event) => {
        if (event.target.checked) {
          applyTheme(event.target.value, { announce: true });
        }
      });
    });
    $("#topbarNewStudy").addEventListener("click", openAnalysisDialog);
    $("#heroNewStudy").addEventListener("click", openAnalysisDialog);
    $("#openImportManager").addEventListener("click", () => showImportManager());
    $("#heroImportManager").addEventListener("click", () => showImportManager());
    $("#openLibraryManager").addEventListener("click", () => showLibraryManager());
    $("#openLibraryManagerText").addEventListener("click", () => showLibraryManager());
    $("#openFavorites").addEventListener("click", () => showLibraryManager({ favoritesOnly: true }));
    $("#learningStatsButton").addEventListener("click", () => showLearningView());
    $("#refreshLearningStats").addEventListener("click", () =>
      void window.refreshLearningCenter?.()
    );
    $("#saveWeeklyGoals").addEventListener("click", () => void saveWeeklyGoals());
    $("#weeklyGuidance").addEventListener("click", (event) => {
      const action = event.target.closest("[data-weekly-action]");
      if (!action) return;
      const route = action.dataset.weeklyAction || "";
      if (route.startsWith("#/study/")) {
        const article = state.articles.find((item) => String(item.article_uid || item.id) === route.split("/").at(-1));
        if (article) selectArticle(article.id);
      } else if (route === "#/notebook") {
        showNotebookView();
      } else if (route === "#/patterns") {
        showPatternsView();
      }
    });
    $("#openDataSafety").addEventListener("click", openDataSafety);
    $("#refreshDataSafety").addEventListener("click", () => void loadDataSafety());
    $("#refreshTrash").addEventListener("click", () => void loadDataSafety());
    $("#createDataSnapshot").addEventListener("click", () => void createDataSnapshot());
    $("#previewDataMigration").addEventListener("click", () => void previewDataMigration());
    $("#closeRestorePreview").addEventListener("click", closeRestorePreview);
    $("#cancelRestorePreview").addEventListener("click", closeRestorePreview);
    $("#confirmRestorePreview").addEventListener("click", () => void confirmRestorePreview());
    $("#confirmDataDeletePreview").addEventListener("click", () => void confirmDataDeletePreview());
    $("#dataSnapshotList").addEventListener("click", (event) => {
      const restore = event.target.closest?.("[data-restore-snapshot]");
      if (restore) {
        void restoreDataSnapshot(restore.dataset.restoreSnapshot);
        return;
      }
      const remove = event.target.closest?.("[data-delete-snapshot]");
      if (remove) void deleteDataSnapshot(remove.dataset.deleteSnapshot);
    });
    $("#trashList").addEventListener("click", (event) => {
      const restore = event.target.closest?.("[data-restore-trash]");
      if (restore) {
        void restoreTrashItem(restore.dataset.restoreTrash);
        return;
      }
      const remove = event.target.closest?.("[data-delete-trash]");
      if (remove) void permanentlyDeleteTrashItem(remove.dataset.deleteTrash);
    });
    document.addEventListener(
      "pointerdown",
      (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        if (target.closest("dialog[open]")) return;
        const qaDrawer = $("#qaDrawer");
        if (
          qaDrawer &&
          !qaDrawer.hidden &&
          !qaDrawer.contains(target) &&
          !target.closest("#openQaDrawer")
        ) {
          closeQaDrawer();
        }
        const annotationDrawer = $("#annotationDrawer");
        if (
          annotationDrawer &&
          !annotationDrawer.hidden &&
          !annotationDrawer.contains(target) &&
          !target.closest("#openAnnotations")
        ) {
          closeAnnotationDrawer();
        }
      },
      true
    );
    $("#apiChip").addEventListener("click", () => openSettings());
    $("#openSettings").addEventListener("click", () => openSettings());
    $("#jobCenterButton").addEventListener("click", openJobsDialog);
    $("#toggleImmersiveMode").addEventListener("click", () => setImmersiveMode(true));
    $("#exitImmersiveMode").addEventListener("click", () => setImmersiveMode(false));
    $("#jobsOpenBatchImport").addEventListener("click", () => {
      closeDialog($("#jobsDialog"));
      openBatchDialog();
    });
    $("#clearFinishedJobs").addEventListener("click", async () => {
      const button = $("#clearFinishedJobs");
      button.disabled = true;
      try {
        const result = await requestJSON("/api/analyze-jobs", { method: "DELETE" });
        state.jobs = state.jobs.filter((job) => ["queued", "running"].includes(job.status));
        state.jobStatuses = Object.fromEntries(state.jobs.map((job) => [job.id, job.status]));
        renderJobs();
        showToast("后台消息已清除", `已清理 ${result.cleared || 0} 个已结束任务。`, "success", 2600);
      } catch (error) {
        button.disabled = false;
        showToast("清理失败", error.message, "error");
      }
    });
    $("#clearFinishedBatches").addEventListener("click", async () => {
      const button = $("#clearFinishedBatches");
      button.disabled = true;
      try {
        const payload = await requestJSON("/api/batches/clear-finished", {
          method: "POST",
          body: "{}",
        });
        if (Array.isArray(payload.batches)) state.batches = payload.batches;
        if (Array.isArray(payload.jobs)) {
          state.jobs = payload.jobs;
          state.jobStatuses = Object.fromEntries(payload.jobs.map((job) => [job.id, job.status]));
        }
        renderJobs();
        showToast("批次记录已清除", `已清理 ${payload.removed || 0} 个已结束批次。`, "success", 2600);
      } catch (error) {
        button.disabled = false;
        showToast("清理失败", error.message, "error");
      }
    });
    $("#jobsList").addEventListener("click", async (event) => {
      const cancelButton = event.target.closest("[data-cancel-job-id]");
      if (cancelButton) {
        cancelButton.disabled = true;
        try {
          await cancelAnalysisJob(cancelButton.dataset.cancelJobId);
        } catch (error) {
          cancelButton.disabled = false;
          showToast("取消失败", error.message, "error");
        }
        return;
      }
      const resumeButton = event.target.closest("[data-resume-job-id]");
      if (resumeButton) {
        resumeButton.disabled = true;
        try {
          await resumeAnalysisJob(resumeButton.dataset.resumeJobId);
        } catch (error) {
          resumeButton.disabled = false;
          showToast("续跑失败", error.message, "error");
        }
        return;
      }
      const loadButton = event.target.closest("[data-load-job-details]");
      if (loadButton) {
        loadButton.disabled = true;
        loadButton.textContent = "正在读取…";
        try {
          const payload = await requestJSON(`/api/analyze-jobs/${encodeURIComponent(loadButton.dataset.loadJobDetails)}`);
          const index = state.jobs.findIndex((item) => item.id === payload.job?.id);
          if (index >= 0) state.jobs[index] = { ...state.jobs[index], ...payload.job };
          renderJobsList();
        } catch (error) {
          loadButton.disabled = false;
          loadButton.textContent = "加载失败，重试";
        }
        return;
      }
      const copyButton = event.target.closest("[data-copy-job-details]");
      if (copyButton) {
        const job = state.jobs.find((item) => item.id === copyButton.dataset.copyJobDetails);
        const copied = await copyText(job?.details || "");
        showToast(
          copied ? "原始响应已复制" : "复制失败",
          copied ? "可以粘贴到文本编辑器进一步检查。" : "没有可复制的响应内容。",
          copied ? "success" : "error"
        );
        return;
      }
      const resolveButton = event.target.closest("[data-resolve-job]");
      if (resolveButton) {
        const accept = resolveButton.dataset.acceptRepair === "true";
        if (!accept && !window.confirm("拒绝后，本次精读不会保存。确定拒绝这些字段修复吗？")) return;
        resolveButton.disabled = true;
        try {
          const payload = await requestJSON(
            `/api/analyze-jobs/${encodeURIComponent(resolveButton.dataset.resolveJob)}/resolve-repair`,
            {
              method: "POST",
              body: JSON.stringify({ accept }),
            }
          );
          await processJobSnapshot({ jobs: payload.jobs, batches: state.batches }, { notify: false });
          if (accept && payload.job.article) {
            await loadArticles();
            showToast("修复已接受并保存", "文章 JSON 已加入文章库。", "success");
          } else {
            showToast("修复已拒绝", "原 JSON 未被覆盖。", "info");
          }
        } catch (error) {
          resolveButton.disabled = false;
          showToast("确认失败", error.message, "error");
        }
        return;
      }
      const retryButton = event.target.closest("[data-retry-job-id]");
      if (retryButton) {
        const retryJob = state.jobs.find(
          (item) => item.id === retryButton.dataset.retryJobId
        );
        retryButton.disabled = true;
        try {
          if (retryJob?.analysis_mode === "segmented" && retryJob.raw_input_saved) {
            // 分段任务已保留断点：重试复用断点续跑，而不是从头重新执行。
            await resumeAnalysisJob(retryJob.id);
          } else {
            const payload = await requestJSON(
              `/api/analyze-jobs/${encodeURIComponent(retryButton.dataset.retryJobId)}/retry`,
              { method: "POST", body: JSON.stringify({ models: modelChainForTask() }) }
            );
            await processJobSnapshot({ jobs: payload.jobs, batches: state.batches }, { notify: false });
            showToast("已重新加入队列", "任务会按当前模型链重新执行。", "success");
          }
        } catch (error) {
          retryButton.disabled = false;
          showToast("重试失败", error.message, "error");
        }
        return;
      }
      const openButton = event.target.closest("[data-open-job-id]");
      if (openButton) {
        const job = state.jobs.find((item) => item.id === openButton.dataset.openJobId);
        if (!job?.article) return;
        await loadArticles();
        if (state.articles.some((article) => article.id === job.article.id)) {
          selectArticle(job.article.id, {
            notice: job.warnings?.length
              ? `后台解析完成，有 ${job.warnings.length} 条质量提示。`
              : "后台解析完成，精读 JSON 已加入文章库。",
            force: true,
          });
          closeDialog($("#jobsDialog"));
        }
      }
    });
    $("#batchList").addEventListener("click", async (event) => {
      const openButton = event.target.closest("[data-open-batch-article]");
      if (openButton) {
        await loadArticles();
        if (state.articles.some((article) => article.id === openButton.dataset.openBatchArticle)) {
          selectArticle(openButton.dataset.openBatchArticle, { force: true });
          closeDialog($("#jobsDialog"));
        }
        return;
      }
      const retryButton = event.target.closest("[data-batch-retry]");
      if (retryButton) {
        retryButton.disabled = true;
        try {
          const payload = await requestJSON(
            `/api/batches/${encodeURIComponent(retryButton.dataset.batchRetry)}/children/${encodeURIComponent(retryButton.dataset.batchChild)}/retry`,
            { method: "POST", body: JSON.stringify({ models: modelChainForTask() }) }
          );
          state.batches = state.batches.map((batch) => batch.id === payload.batch.id ? payload.batch : batch);
          await pollJobs({ notify: false });
          showToast("子任务已重试", "重试任务已加入顺序队列。", "success");
        } catch (error) {
          retryButton.disabled = false;
          showToast("重试失败", error.message, "error");
        }
        return;
      }
      const actionButton = event.target.closest("[data-batch-action]");
      if (actionButton) {
        actionButton.disabled = true;
        try {
          const payload = await requestJSON(
            `/api/batches/${encodeURIComponent(actionButton.dataset.batchAction)}/${actionButton.dataset.batchOperation}`,
            { method: "POST", body: "{}" }
          );
          state.batches = state.batches.map((batch) => batch.id === payload.batch.id ? payload.batch : batch);
          if (Array.isArray(payload.jobs)) {
            state.jobs = payload.jobs;
            state.jobStatuses = Object.fromEntries(payload.jobs.map((job) => [job.id, job.status]));
          }
          state.queuePaused = payload.batch.paused;
          renderJobs();
          showToast("批次状态已更新", batchStatusLabel(payload.batch.status), "success", 2600);
        } catch (error) {
          actionButton.disabled = false;
          showToast("批次操作失败", error.message, "error");
        }
      }
    });

    $("#articleList").addEventListener("click", (event) => {
      const item = event.target.closest("[data-article-id]");
      if (item) selectArticle(item.dataset.articleId);
    });

    $("#recentGrid").addEventListener("click", (event) => {
      const item = event.target.closest("[data-recent-id]");
      if (item) selectArticle(item.dataset.recentId);
      else if (event.target.closest("[data-empty-new]")) openAnalysisDialog();
    });

    $("#managementGrid").addEventListener("click", (event) => {
      const favoriteButton = event.target.closest("[data-favorite-article]");
      if (favoriteButton) {
        toggleFavorite(favoriteButton.dataset.favoriteArticle);
        return;
      }
      const openButton = event.target.closest("[data-open-management-article]");
      if (openButton) {
        selectArticle(openButton.dataset.openManagementArticle);
        return;
      }
    });
    $("#managementGrid").addEventListener("change", (event) => {
      const checkbox = event.target.closest("[data-select-article]");
      if (!checkbox) return;
      const id = checkbox.dataset.selectArticle;
      if (checkbox.checked) state.selectedArticleIds.add(id);
      else state.selectedArticleIds.delete(id);
      renderManagement();
    });
    $("#managementSearch").addEventListener(
      "input",
      debounce((event) => {
        state.query = event.target.value;
        state.managementPage = 1;
        state.selectedArticleIds.clear();
        renderManagement();
      }, 100)
    );
    $("#managementSourceFilter").addEventListener("change", (event) => {
      state.source = event.target.value;
      state.managementPage = 1;
      state.selectedArticleIds.clear();
      renderManagement();
    });
    $("#managementStatusFilter").addEventListener("change", (event) => {
      state.readingStatus = event.target.value;
      state.managementPage = 1;
      state.selectedArticleIds.clear();
      renderManagement();
    });
    $(".library-overview")?.addEventListener("click", (event) => {
      const card = event.target.closest("[data-overview-filter]");
      if (!card) return;
      const filter = card.dataset.overviewFilter;
      const select = $("#managementStatusFilter");
      if (!select) return;
      select.value = filter;
      state.readingStatus = filter;
      state.managementPage = 1;
      state.selectedArticleIds.clear();
      renderManagement();
    });
    $("#managementSort").addEventListener("change", (event) => {
      state.articleSort = event.target.value;
      state.managementPage = 1;
      renderManagement();
    });
    $("#managementPageSize").addEventListener("change", (event) => {
      state.managementPageSize = Number(event.target.value) === 20 ? 20 : 10;
      state.managementPage = 1;
      persistLibraryPreferences();
      renderManagement();
    });
    $("#selectPageArticles").addEventListener("change", (event) => {
      const start = (state.managementPage - 1) * state.managementPageSize;
      const pageArticles = filteredArticles().slice(start, start + state.managementPageSize);
      for (const article of pageArticles) {
        if (event.target.checked) state.selectedArticleIds.add(article.id);
        else state.selectedArticleIds.delete(article.id);
      }
      renderManagement();
    });
    $("#libraryPagination").addEventListener("click", (event) => {
      const button = event.target.closest("[data-management-page]");
      if (!button || button.disabled) return;
      const totalPages = Math.max(1, Math.ceil(filteredArticles().length / state.managementPageSize));
      state.managementPage = Math.max(1, Math.min(totalPages, Number(button.dataset.managementPage)));
      renderManagement();
      const scroll = $(".library-view-scroll");
      if (scroll) scroll.scrollTop = 0;
    });
    $("#bulkFavorite").addEventListener("click", () => bulkSetFavorite(true));
    $("#bulkUnfavorite").addEventListener("click", () => bulkSetFavorite(false));
    $("#bulkExport").addEventListener("click", exportManagementManifest);
    $("#bulkDelete").addEventListener("click", () => void bulkDeleteSelected());
    bindPreferenceRadioGroup(
      $("#fontSizeControl"),
      "[data-font-size]",
      (button) => {
        window.applyFontSize(button.dataset.fontSize);
        window.scheduleSettingsAutoSave();
      }
    );
    $("#refreshLibrary").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await loadArticles();
        showToast("文章库已刷新", `当前共 ${state.articles.length} 篇精读。`, "success", 2500);
      } finally {
        button.disabled = false;
      }
    });

    $("#browseLibrary").addEventListener("click", () => showLibraryManager());
    $$("[data-go-home]").forEach((button) => button.addEventListener("click", () => showLanding()));

    $(".brand-row").addEventListener(
      "wheel",
      (event) => {
        const scroller = $("#sidebarUpperScroll");
        const rawDelta =
          event.deltaMode === WheelEvent.DOM_DELTA_LINE
            ? event.deltaY * 16
            : event.deltaY;
        if (!rawDelta || Math.abs(event.deltaX) > Math.abs(rawDelta)) return;
        const maximum = scroller.scrollHeight - scroller.clientHeight;
        const next = Math.max(0, Math.min(maximum, scroller.scrollTop + rawDelta));
        if (next === scroller.scrollTop) return;
        event.preventDefault();
        scroller.scrollTop = next;
      },
      { passive: false }
    );
    $("#collapseSidebar").addEventListener("click", () =>
      setSidebarCollapsed(true, { moveFocus: true })
    );
    $("#openSidebar").addEventListener("click", () =>
      setSidebarCollapsed(false, { moveFocus: true })
    );
    $("#sidebarBackdrop").addEventListener("click", closeMobileSidebar);
    $$("[data-close-sidebar]").forEach((button) => button.addEventListener("click", closeMobileSidebar));

    $("#jsonFileInput").addEventListener("change", async (event) => {
      const files = event.target.files;
      await importFiles(files);
      event.target.value = "";
    });
    $("#batchFileInput").addEventListener("change", async (event) => {
      await addBatchFiles(event.target.files);
      event.target.value = "";
    });
    $("#batchDropzone").addEventListener("click", () => $("#batchFileInput").click());
    $("#batchDropzone").addEventListener("dragover", (event) => {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      $("#batchDropzone").classList.add("drag-over");
    });
    $("#batchDropzone").addEventListener("dragleave", () => $("#batchDropzone").classList.remove("drag-over"));
    $("#batchDropzone").addEventListener("drop", async (event) => {
      event.preventDefault();
      $("#batchDropzone").classList.remove("drag-over");
      await addBatchFiles(event.dataTransfer?.files);
    });
    $("#batchArticleList").addEventListener("input", (event) => {
      const row = event.target.closest("[data-batch-article]");
      if (!row) return;
      const article = state.batchArticles.find((item) => item.clientId === row.dataset.batchArticle);
      const field = event.target.dataset.batchField;
      if (!article || !field) return;
      article[field] = field === "exerciseLevel"
        ? normalizeExerciseLevel(event.target.value)
        : event.target.value;
      if (field === "primaryModelId" || field === "exerciseLevel") scheduleBatchEstimates();
    });
    $("#batchArticleList").addEventListener("change", (event) => {
      if (event.target.dataset.batchField) scheduleBatchEstimates();
    });
    $("#batchArticleList").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove-batch-article]");
      if (!button) return;
      state.batchArticles = state.batchArticles.filter((item) => item.clientId !== button.dataset.removeBatchArticle);
      renderBatchArticles();
      scheduleBatchEstimates();
    });
    $("#batchForm").addEventListener("submit", submitBatch);

    $("#landingView").addEventListener("dragover", (event) => {
      if (event.dataTransfer?.types.includes("Files")) {
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }
    });
    $("#landingView").addEventListener("drop", async (event) => {
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      const files = Array.from(event.dataTransfer.files);
      if (files.some((file) => /\.(md|markdown|txt)$/i.test(file.name))) {
        openBatchDialog();
        await addBatchFiles(files.filter((file) => /\.(md|markdown|txt)$/i.test(file.name)));
      } else {
        await importFiles(files);
      }
    });

    $("#vocabularySearch").addEventListener(
      "input",
      debounce((event) => {
        state.vocabularyQuery = event.target.value;
        state.vocabularyPage = 1;
        renderVocabularyTable();
      }, 100)
    );
    $("#vocabularyStatusFilter").addEventListener("change", (event) => {
      state.vocabularyStatus = event.target.value;
      state.vocabularyPage = 1;
      renderVocabularyTable();
    });
    $("#vocabularySort")?.addEventListener("change", (event) => {
      state.vocabularySort = event.target.value;
      state.vocabularySortDirection =
        event.target.value === "term" ? "asc" : "desc";
      state.vocabularyPage = 1;
      renderVocabularyTable();
    });
    $("#vocabularyPagination").addEventListener("click", (event) => {
      const button = event.target.closest("[data-vocab-page]");
      if (button && !button.disabled) {
        const total = vocabularyRows().length;
        const totalPages = Math.max(1, Math.ceil(total / 12));
        state.vocabularyPage = Math.max(1, Math.min(totalPages, Number(button.dataset.vocabPage)));
        renderVocabularyTable();
        return;
      }
      const jumpButton = event.target.closest("[data-vocab-jump]");
      if (jumpButton) {
        const input = $("#vocabularyJumpInput");
        const total = vocabularyRows().length;
        const totalPages = Math.max(1, Math.ceil(total / 12));
        const target = Math.max(1, Math.min(totalPages, Number(input?.value) || 1));
        state.vocabularyPage = target;
        renderVocabularyTable();
      }
    });
    $("#vocabularyPagination").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.target.id !== "vocabularyJumpInput") return;
      event.preventDefault();
      const total = vocabularyRows().length;
      const totalPages = Math.max(1, Math.ceil(total / 12));
      state.vocabularyPage = Math.max(
        1,
        Math.min(totalPages, Number(event.target.value) || 1)
      );
      renderVocabularyTable();
    });
    $$("[data-vocab-sort]").forEach((button) => {
      button.addEventListener("click", () => {
        const key = button.dataset.vocabSort;
        if (state.vocabularySort === key) {
          state.vocabularySortDirection = state.vocabularySortDirection === "asc" ? "desc" : "asc";
        } else {
          state.vocabularySort = key;
          state.vocabularySortDirection = key === "term" ? "asc" : "desc";
        }
        state.vocabularyPage = 1;
        $$("[data-vocab-sort]").forEach((item) => item.classList.toggle("active", item === button));
        renderVocabularyTable();
      });
    });
    $("#exportVocabulary").addEventListener("click", exportVocabularyTSV);

    $$("[data-close-dialog]").forEach((button) => {
      button.addEventListener("click", () => closeDialog(button.closest("dialog")));
    });
    $$("dialog").forEach((dialog) => {
      dialog.addEventListener("click", (event) => {
        if (event.target !== dialog) return;
        if (dialog.dataset.closeOnBackdrop === "false") return;
        if (dialog.id === "analysisDialog" && state.analysisBusy) return;
        closeDialog(dialog);
      });
    });

    $("#analysisForm").addEventListener("submit", submitAnalysis);
    $("#articleText").addEventListener("input", () => {
      updateArticleCounts();
      scheduleEstimate();
    });
    for (const selector of ["#articleTitle", "#articleSource", "#analysisFocus"]) {
      $(selector).addEventListener("input", () => scheduleEstimate());
      $(selector).addEventListener("change", () => scheduleEstimate());
    }
    $$("[data-open-api-settings]").forEach((button) =>
      button.addEventListener("click", () =>
        openSettings({ fromAnalysis: true, section: "settingsModels" })
      )
    );
    $("#analysisDialog").addEventListener("cancel", (event) => {
      if (state.analysisBusy) event.preventDefault();
    });

    $("#settingsForm").addEventListener("submit", submitSettings);
    $("#settingsForm").addEventListener("input", () => window.scheduleSettingsAutoSave());
    $("#settingsForm").addEventListener("change", () => window.scheduleSettingsAutoSave());
    document.addEventListener("click", (event) => {
      const tag = event.target.closest?.("[data-focus-preset]");
      if (!tag) return;
      const group = tag.closest("[data-focus-preset-group]");
      const scope = group?.dataset.focusPresetGroup || "";
      const current = window.readFocusPresets(scope);
      const id = tag.dataset.focusPreset;
      const next =
        tag.getAttribute("aria-pressed") === "true"
          ? current.filter((item) => item !== id)
          : [...current, id].slice(0, MAX_FOCUS_PRESETS);
      window.setFocusPresetGroup(scope, next);
      if (scope === "analysis") window.scheduleEstimate();
      else if (scope === "batch") window.scheduleBatchEstimates?.();
      else if (scope === "settings") {
        window.updateStudyDefaultsPreview();
        window.scheduleSettingsAutoSave();
      }
    });
    for (const control of $$("[data-exercise-level-control]")) {
      const scope = control.dataset.exerciseLevelControl || "";
      const commitLevel = (level) => {
        window.setExerciseLevelPicker(scope, level);
        if (scope === "analysis") window.scheduleEstimate();
        else if (scope === "batch") window.applyBatchExerciseLevel?.(level);
        else if (scope === "settings") {
          window.updateStudyDefaultsPreview();
          window.scheduleSettingsAutoSave();
        }
      };
      control.addEventListener("click", (event) => {
        const button = event.target.closest('[role="radio"][data-level]');
        if (!button) return;
        commitLevel(button.dataset.level);
      });
      control.addEventListener("keydown", (event) => {
        const current = event.target.closest('[role="radio"][data-level]');
        if (!current) return;
        const buttons = $$('[role="radio"][data-level]', control);
        const index = buttons.indexOf(current);
        let nextIndex = index;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") {
          nextIndex = (index + 1) % buttons.length;
        } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
          nextIndex = (index - 1 + buttons.length) % buttons.length;
        } else if (event.key === "Home") {
          nextIndex = 0;
        } else if (event.key === "End") {
          nextIndex = buttons.length - 1;
        } else {
          return;
        }
        event.preventDefault();
        const next = buttons[nextIndex];
        commitLevel(next.dataset.level);
        next.focus();
      });
    }
    document.addEventListener("click", (event) => {
      const raise = event.target.closest?.("[data-raise-output]");
      if (!raise) return;
      openSettings({ section: "settingsModels" });
      window.requestAnimationFrame(() => {
        window.openModelEditor(window.state.selectedModelId);
        const input = $("#maxTokens");
        if (!input) return;
        input.scrollIntoView({
          block: "center",
          behavior: window.prefersReducedMotion?.() ? "auto" : "smooth",
        });
        input.focus({ preventScroll: true });
      });
    });
    $("#chooseLibraryPath").addEventListener("click", chooseLibraryPath);
    $("#addModelButton").addEventListener("click", beginNewModel);
    $("#closeModelEditor").addEventListener("click", () => {
      void window.closeModelEditor();
    });
    $("#deleteModelButton").addEventListener("click", deleteEditingModel);
    $("#modelProfileList").addEventListener("click", (event) => {
      const currentButton = event.target.closest("[data-set-current]");
      if (currentButton) {
        selectModel(currentButton.dataset.setCurrent, { notify: true });
        state.editingModelId = currentButton.dataset.setCurrent;
        renderModelProfileList();
        populateModelFields(state.config);
        return;
      }
      const moveButton = event.target.closest("[data-move-model]");
      if (moveButton) {
        const modelId = moveButton.dataset.moveModel;
        const direction = moveButton.dataset.moveDirection;
        const index = state.models.findIndex((model) => model.id === modelId);
        const targetIndex = index + (direction === "up" ? -1 : 1);
        const finalIndex = reorderModel(modelId, targetIndex, { notify: false });
        window.requestAnimationFrame(() => {
          const card = $(
            `.model-profile-card[data-model-id="${CSS.escape(modelId)}"]`,
            $("#modelProfileList")
          );
          if (!card) return;
          const nextDirection = finalIndex === 0 ? "down" : direction;
          $(
            `[data-move-direction="${nextDirection}"]:not(:disabled)`,
            card
          )?.focus();
        });
        return;
      }
      const card = event.target.closest("[data-edit-model]");
      if (card) editModelProfile(card.dataset.editModel);
    });
    let draggedModelId = "";
    let dragPlacement = "before";
    $("#modelProfileList").addEventListener("dragstart", (event) => {
      const card = event.target.closest("[data-model-id]");
      if (!card) return;
      draggedModelId = card.dataset.modelId;
      document.body.classList.add("model-priority-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", draggedModelId);
      card.classList.add("dragging");
    });
    $("#modelProfileList").addEventListener("dragover", (event) => {
      const card = event.target.closest("[data-model-id]");
      if (!card || !draggedModelId) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      const rect = card.getBoundingClientRect();
      dragPlacement = event.clientY < rect.top + rect.height / 2 ? "before" : "after";
      $$(".model-profile-card", $("#modelProfileList")).forEach((item) => {
        item.classList.toggle("drop-target", item === card);
        item.classList.toggle("drop-before", item === card && dragPlacement === "before");
        item.classList.toggle("drop-after", item === card && dragPlacement === "after");
      });
    });
    $("#modelProfileList").addEventListener("drop", (event) => {
      const card = event.target.closest("[data-model-id]");
      if (!card || !draggedModelId) return;
      event.preventDefault();
      if (card.dataset.modelId !== draggedModelId) {
        reorderModel(draggedModelId, card.dataset.modelId, {
          placement: dragPlacement,
        });
      }
      draggedModelId = "";
    });
    $("#modelProfileList").addEventListener("dragend", () => {
      draggedModelId = "";
      document.body.classList.remove("model-priority-dragging");
      $$(".model-profile-card", $("#modelProfileList")).forEach((item) => {
        item.classList.remove("dragging", "drop-target", "drop-before", "drop-after");
      });
    });
    $("#quickModelSwitch").addEventListener("change", (event) => {
      selectModel(event.target.value, { notify: true });
      state.editingModelId = state.selectedModelId;
      renderModelProfileList();
      populateModelFields(state.config);
    });
    $("#apiKeyStorage").addEventListener("change", updateApiKeyStorageHelp);
    $("#analysisModelSelect").addEventListener("change", (event) => {
      selectModel(event.target.value);
    });
    for (const inputId of ["maxTokens", "modelMaxTokens", "contextWindow", "timeoutSeconds"]) {
      $(`#${inputId}`).addEventListener("input", updateOutputLimitWarning);
    }
    for (const inputId of ["inputPrice", "outputPrice", "priceCurrency"]) {
      $(`#${inputId}`).addEventListener("input", updatePricingSummary);
    }
    bindPreferenceRadioGroup(
      $("#defaultAnalysisDepthControl"),
      "[data-default-depth]",
      (button) => {
        window.setDefaultAnalysisDepthPicker(button.dataset.defaultDepth);
        window.updateStudyDefaultsPreview();
        window.scheduleSettingsAutoSave();
      }
    );
    bindPreferenceRadioGroup(
      $("#motionControl"),
      "[data-motion]",
      (button) => {
        window.applyMotionPreference(button.dataset.motion);
        window.scheduleSettingsAutoSave();
      }
    );
    for (const inputId of ["fallbackLimit", "maxModelAttempts"]) {
      $(`#${inputId}`).addEventListener("input", () => {
        state.route.fallbackLimit = Math.max(0, Math.min(4, Number($("#fallbackLimit").value) || 0));
        state.route.maxAttempts = Math.max(1, Math.min(8, Number($("#maxModelAttempts").value) || 3));
        $("#fallbackHelp").textContent =
          `最多 1 个主模型 + ${state.route.fallbackLimit} 个备用，总尝试上限 ${state.route.maxAttempts} 次。`;
        renderModelChainPreviews();
        scheduleEstimate();
      });
    }
    $("#settingsDialog").addEventListener("close", () => {
      window.stopSettingsAutoSave();
      if (window.settingsHasPendingChanges?.()) {
        void window.flushDirtySettings();
      }
      if (!state.settingsSaveCommitted) state.reopenAnalysisAfterSettings = false;
      state.settingsSaveCommitted = false;
    });
    $("#testConnection").addEventListener("click", testConnection);
    $("#toggleApiKey").addEventListener("click", () => {
      const input = $("#apiKey");
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      $("#toggleApiKey").textContent = show ? "隐藏" : "显示";
    });
    $("#copyRawJson").addEventListener("click", async () => {
      if (!state.rawJson) return;
      const copied = await copyText(state.rawJson);
      showToast(copied ? "JSON 已复制" : "复制失败", copied ? "可以直接粘贴到其他编辑器。" : "请检查浏览器剪贴板权限。", copied ? "success" : "error");
    });

    $("#deleteStudy").addEventListener("click", () => openDeleteDialog());
    $("#confirmDelete").addEventListener("click", confirmDelete);
    $("#deleteDialog").addEventListener("close", () => {
      if (!state.pendingDeleteId) return;
      state.pendingDeleteId = "";
    });
    $("#dismissStudyNotice").addEventListener("click", hideStudyNotice);

    for (const button of $$("[data-depth]", $("#analysisDepthControl"))) {
      button.addEventListener("click", () => selectAnalysisDepth(button.dataset.depth));
    }

    $("#notebookList").addEventListener("click", (event) => {
      const expression = event.target.closest("[data-vocab-expression]");
      if (expression) {
        toggleVocabularyAlternative(expression);
        return;
      }
      const collect = event.target.closest("[data-notebook-collect]");
      if (collect) {
        void collectNotebookCatalogItem(collect.dataset.notebookCollect, collect);
        return;
      }
      const toggle = event.target.closest("[data-notebook-toggle]");
      if (toggle) {
        state.notebook.expanded =
          state.notebook.expanded === toggle.dataset.notebookToggle ? "" : toggle.dataset.notebookToggle;
        renderNotebook();
        return;
      }
      const remove = event.target.closest("[data-notebook-remove]");
      if (remove) void removeNotebookItem(remove.dataset.notebookRemove);
    });
    $("#notebookList").addEventListener("change", (event) => {
      const mastered = event.target.closest("[data-notebook-mastered]");
      if (mastered) void toggleNotebookMastered(mastered.dataset.notebookMastered, mastered.checked);
      const selectBox = event.target.closest("[data-notebook-select]");
      if (selectBox) {
        if (selectBox.checked) state.notebook.selected.add(selectBox.dataset.notebookSelect);
        else state.notebook.selected.delete(selectBox.dataset.notebookSelect);
        renderNotebookSelectionBar();
      }
    });
    $("#notebookSelectMode").addEventListener("click", () => {
      state.notebook.selectionMode = !state.notebook.selectionMode;
      state.notebook.selected.clear();
      $("#notebookSelectMode").textContent = state.notebook.selectionMode ? "退出批量" : "批量删除";
      renderNotebook();
    });
    $("#notebookSelectionBar").addEventListener("click", (event) => {
      if (event.target.closest("[data-notebook-select-all]")) {
        for (const item of notebookPageItems().items) {
          if (item.isSaved) state.notebook.selected.add(item.lemma);
        }
        renderNotebook();
      } else if (event.target.closest("[data-notebook-select-clear]")) {
        state.notebook.selected.clear();
        renderNotebook();
      } else if (event.target.closest("[data-notebook-delete-selected]")) {
        if (!window.confirm(`从词汇本删除已选的 ${state.notebook.selected.size} 个条目？文章不受影响。`)) return;
        void deleteSelectedNotebookItems();
      } else if (event.target.closest("[data-notebook-exit-select]")) {
        state.notebook.selectionMode = false;
        state.notebook.selected.clear();
        $("#notebookSelectMode").textContent = "批量删除";
        renderNotebook();
      }
    });
    $("#notebookList").addEventListener("blur", (event) => {
      const field = event.target.closest("[data-notebook-field]");
      if (field && field.dataset.term) {
        void saveNotebookField(field.dataset.term, field.dataset.notebookField, field.value);
      }
    }, true);
    $("#notebookSearch").addEventListener("input", () => {
      state.notebook.query = $("#notebookSearch").value;
      state.notebook.page = 1;
      renderNotebook();
    });
    $$("[data-notebook-scope]").forEach((button) => {
      button.addEventListener("click", () => {
        state.notebook.scope = button.dataset.notebookScope === "saved" ? "saved" : "all";
        state.notebook.page = 1;
        state.notebook.selectionMode = false;
        state.notebook.selected.clear();
        $("#notebookSelectMode").textContent = "批量删除";
        renderNotebook();
      });
    });
    $("#notebookTierFilter").addEventListener("change", (event) => {
      state.notebook.tier = event.target.value;
      state.notebook.page = 1;
      renderNotebook();
    });
    $("#notebookStatusFilter").addEventListener("change", (event) => {
      state.notebook.status = event.target.value;
      state.notebook.page = 1;
      renderNotebook();
    });
    $("#notebookPagination").addEventListener("click", (event) => {
      const button = event.target.closest("[data-notebook-page]");
      if (!button || button.disabled) return;
      state.notebook.page = Math.max(1, Number(button.dataset.notebookPage) || 1);
      renderNotebook();
      $("#notebookList").scrollIntoView({
        block: "start",
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
      });
    });
    $("#notebookReviewButton").addEventListener("click", openNotebookReview);
    $("#manualVocabForm").addEventListener("submit", (event) => {
      event.preventDefault();
      void saveManualVocab();
    });
    $("#notebookExportTsv").addEventListener("click", () => {
      window.location.href = "/api/notebook/export?format=tsv";
    });
    $("#notebookExportAnki").addEventListener("click", () => {
      window.location.href = "/api/notebook/export?format=anki";
    });
    $("#patternGrid").addEventListener("click", (event) => {
      const score = event.target.closest("[data-pattern-score]");
      if (score) {
        void scorePatternImitation(score.dataset.patternScore, score);
        return;
      }
      const remove = event.target.closest("[data-pattern-remove]");
      if (remove) void removePattern(remove.dataset.patternRemove);
    });
    $("#patternGrid").addEventListener("input", (event) => {
      if (!event.target.closest("[data-pattern-imitation]")) return;
      const card = event.target.closest(".pattern-card");
      const error = card?.querySelector("[data-pattern-error]");
      if (error) error.hidden = true;
      event.target.removeAttribute("aria-invalid");
    });
    $("#patternGrid").addEventListener("change", (event) => {
      const mastered = event.target.closest("[data-pattern-mastered]");
      if (mastered) {
        void setPatternMastered(mastered.dataset.patternMastered, mastered.checked);
        return;
      }
      const selectBox = event.target.closest("[data-pattern-select]");
      if (!selectBox) return;
      if (selectBox.checked) state.patternSelected.add(selectBox.dataset.patternSelect);
      else state.patternSelected.delete(selectBox.dataset.patternSelect);
      renderPatternSelectionBar();
    });
    $("#patternSelectMode").addEventListener("click", () => {
      state.patternSelectionMode = !state.patternSelectionMode;
      state.patternSelected.clear();
      $("#patternSelectMode").textContent = state.patternSelectionMode ? "退出批量" : "批量删除";
      renderPatterns();
    });
    $("#patternSelectionBar").addEventListener("click", (event) => {
      if (event.target.closest("[data-pattern-select-all]")) {
        for (const pattern of state.patterns) state.patternSelected.add(pattern.id);
        renderPatterns();
      } else if (event.target.closest("[data-pattern-select-clear]")) {
        state.patternSelected.clear();
        renderPatterns();
      } else if (event.target.closest("[data-pattern-delete-selected]")) {
        if (!window.confirm(`删除已选的 ${state.patternSelected.size} 个句型？`)) return;
        void deleteSelectedPatterns();
      } else if (event.target.closest("[data-pattern-exit-select]")) {
        state.patternSelectionMode = false;
        state.patternSelected.clear();
        $("#patternSelectMode").textContent = "批量删除";
        renderPatterns();
      }
    });

    $("#todayPlanPanel").addEventListener("click", (event) => {
      if (event.target.closest("[data-plan-start]")) {
        void startTodayPlan();
        return;
      }
      if (event.target.closest("[data-plan-adjust]")) {
        openPlanAdjustmentDialog();
        return;
      }
      const open = event.target.closest("[data-plan-open]");
      if (open) {
        void openPlanTask(open.dataset.planOpen);
        return;
      }
      const complete = event.target.closest("[data-plan-complete]");
      if (complete) openPlanCompletionDialog(complete.dataset.planComplete);
    });
    $("#planPromptForm").addEventListener("submit", (event) => {
      void submitPlanDialog(event);
    });
    $("#planMinutesInput").addEventListener("input", () => {
      $("#planPromptError").hidden = true;
    });
    $("#dashboardCards").addEventListener("click", (event) => {
      const notebook = event.target.closest("[data-go-notebook]");
      if (notebook) {
        showNotebookView();
        window.setTimeout(() => {
          $("#notebookSearch").value = notebook.dataset.term || "";
          state.notebook.query = notebook.dataset.term || "";
          renderNotebook();
        }, 300);
        return;
      }
      const article = event.target.closest("[data-open-article]");
      if (article) selectArticle(article.dataset.openArticle);
    });
    $("#dashboardCards").addEventListener("pointermove", (event) => {
      const card = event.target.closest("[data-level-card]");
      if (!card) return;
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--pointer-x", `${((event.clientX - rect.left) / rect.width) * 100}%`);
      card.style.setProperty("--pointer-y", `${((event.clientY - rect.top) / rect.height) * 100}%`);
    });
    $("#dashboardCards").addEventListener("pointerout", (event) => {
      const card = event.target.closest("[data-level-card]");
      if (!card || card.contains(event.relatedTarget)) return;
      card.style.removeProperty("--pointer-x");
      card.style.removeProperty("--pointer-y");
    });
    $("#learningLevelRow").addEventListener("pointermove", (event) => {
      const card = event.target.closest("[data-level-card]");
      if (!card) return;
      const rect = card.getBoundingClientRect();
      card.style.setProperty(
        "--pointer-x",
        `${((event.clientX - rect.left) / rect.width) * 100}%`
      );
      card.style.setProperty(
        "--pointer-y",
        `${((event.clientY - rect.top) / rect.height) * 100}%`
      );
    });
    $("#learningLevelRow").addEventListener("pointerout", (event) => {
      const card = event.target.closest("[data-level-card]");
      if (!card || card.contains(event.relatedTarget)) return;
      card.style.removeProperty("--pointer-x");
      card.style.removeProperty("--pointer-y");
    });
    $("#retestPanel").addEventListener("click", (event) => {
      if (event.target.closest("[data-retest-start]")) openRetestDialog();
    });
    $("#retestForm").addEventListener("submit", (event) => {
      void submitRetest(event);
    });
    document.addEventListener("keydown", (event) => {
      const modifier = event.metaKey || event.ctrlKey;
      if (modifier && (event.key === "\\" || event.code === "Backslash")) {
        event.preventDefault();
        if (window.innerWidth <= 820) {
          setSidebarCollapsed(
            document.body.classList.contains("sidebar-open"),
            { moveFocus: true }
          );
        } else {
          setSidebarCollapsed(!state.sidebarLayout.collapsed, { moveFocus: true });
        }
        return;
      }
      if (event.key === "Escape" && state.immersive) {
        event.preventDefault();
        setImmersiveMode(false);
        return;
      }
      if (event.key === "Escape" && window.innerWidth <= 820) {
        closeMobileSidebar();
        $("#openSidebar")?.focus({ preventScroll: true });
      }
      if (modifier && event.key.toLowerCase() === "k") {
        event.preventDefault();
        showLibraryManager();
        window.requestAnimationFrame(() => $("#managementSearch").focus());
      }
      if (modifier && event.shiftKey && event.key.toLowerCase() === "n") {
        event.preventDefault();
        openAnalysisDialog();
      }
    });

    window.addEventListener("popstate", handleHashChange);
    window.addEventListener("hashchange", handleHashChange);
    window.addEventListener("message", handleStudyMessage);
    window.addEventListener("storage", (event) => {
      const key = event.key || "";
      if (key === STORAGE.progress) {
        state.progress = loadProgress();
        renderProgressViews();
        return;
      }
      if (key === STORAGE.outbox) {
        state.learningSync.outbox = loadLearningOutbox();
        renderLearningSyncStatus();
        scheduleLearningSync(250);
        return;
      }
      if (!state.activeId) return;
      if (key.startsWith("periodical_study_v2_")) {
        syncFramePracticeProgress(state.activeId);
      }
    });
    window.addEventListener("offline", () => {
      state.learningSync.offline = true;
      renderLearningSyncStatus();
    });
    window.addEventListener("online", () => {
      state.learningSync.offline = false;
      state.learningSync.lastError = "";
      renderLearningSyncStatus();
      if (!state.learningSync.initialized) {
        void initializeLearningState();
      } else {
        void refreshLearningState({ quiet: true }).then(() =>
          flushLearningState({ force: true })
        );
      }
    });
    let sidebarResizeFrame = 0;
    window.addEventListener("resize", () => {
      if (sidebarResizeFrame) window.cancelAnimationFrame(sidebarResizeFrame);
      sidebarResizeFrame = window.requestAnimationFrame(() => {
        sidebarResizeFrame = 0;
        applySidebarLayout(state.sidebarLayout, { persist: false });
        syncSidebarControls();
      });
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        void pollJobs({ notify: true });
        void loadTodayPlan();
        if (state.learningSync.initialized) {
          void refreshLearningState({ quiet: true }).then(() =>
            flushLearningState({ force: true })
          );
        } else {
          void initializeLearningState();
        }
      }
    });
  }
