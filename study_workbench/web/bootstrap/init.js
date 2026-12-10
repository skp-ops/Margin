/** Application bootstrap sequence. */
  window.init = async function init() {
    loadTheme();
    loadSettings();
    loadFontSize();
    loadMotionPreference();
    loadLibraryPreferences();
    loadSidebarLayout();
    const storedDepth =
      safeStorageGet(localStorage, STORAGE.defaultAnalysisDepth) ||
      safeStorageGet(localStorage, STORAGE.analysisDepth);
    state.defaultAnalysisDepth = ANALYSIS_DEPTHS.includes(storedDepth)
      ? storedDepth
      : DEFAULT_ANALYSIS_DEPTH;
    state.analysisDepth = state.defaultAnalysisDepth;
    const storedExerciseRaw = safeStorageGet(
      localStorage,
      STORAGE.defaultExerciseCount
    );
    const storedExerciseCount = Number(storedExerciseRaw);
    state.defaultExerciseCount =
      storedExerciseRaw !== null &&
      String(storedExerciseRaw).trim() !== "" &&
      Number.isFinite(storedExerciseCount)
        ? Math.max(
            EXERCISE_COUNT_MIN,
            Math.min(EXERCISE_COUNT_MAX, Math.round(storedExerciseCount))
          )
        : DEFAULT_EXERCISE_COUNT;
    state.progress = loadProgress();
    state.notifiedJobIds = loadNotifiedJobIds();
    bindEvents();
    updateApiUI();
    populateSettingsForm();
    syncExerciseCountPickers();
    updateArticleCounts();
    try {
      state.appConfig = await requestJSON("/api/config");
      if (!state.appConfig?.code_fingerprint) {
        showToast(
          "本地服务版本较旧",
          "请重新运行“bash ./launch.sh restart”，脚本会自动重启服务并加载新功能。",
          "error",
          9000
        );
      }
      renderAppConfig();
    } catch (error) {
      showToast(
        "本地服务未连接",
        error.message || "请启动本地工作台服务后刷新页面。",
        "error",
        7000
      );
    }
    await loadArticles({ initial: true });
    await initializeLearningState();
    void loadTodayPlan();
    void loadProfile({ silent: true });
    void loadDashboard();
    await pollJobs({ notify: true });
    startJobEventStream();
    state.jobPollTimer = window.setInterval(() => void pollJobs({ notify: true }), 15000);
  }
