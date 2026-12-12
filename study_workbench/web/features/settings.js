/** Settings, model configuration, and cost estimates. */
  // Segmented long-text analysis preferences. The storage key is fixed by the
  // interface contract and is not part of STORAGE (defined in core/runtime.js).
  const MAX_PARALLEL_SEGMENTS_KEY = "periodical_workbench_max_parallel_segments_v1";
  const MAX_PARALLEL_SEGMENTS_DEFAULT = 3;
  const MAX_PARALLEL_SEGMENTS_MAX = 3;

  function clampMaxParallelSegments(value) {
    const parsed = Math.round(Number(value));
    if (!Number.isFinite(parsed)) return MAX_PARALLEL_SEGMENTS_DEFAULT;
    return Math.max(1, Math.min(MAX_PARALLEL_SEGMENTS_MAX, parsed));
  }

  window.readMaxParallelSegments = function readMaxParallelSegments() {
    return clampMaxParallelSegments(
      state.maxParallelSegments ?? MAX_PARALLEL_SEGMENTS_DEFAULT
    );
  }

  window.populateModelFields = function populateModelFields(config) {
    const model = config || DEFAULT_CONFIG;
    $("#modelProfileName").value = model.name || "";
    $("#apiBaseUrl").value = model.baseUrl || "";
    const keyStorage = model.apiKeyStorage || "session";
    $("#apiKey").value = keyStorage === "keychain" ? "" : model.apiKey || "";
    $("#apiKey").type = "password";
    $("#toggleApiKey").textContent = "显示";
    const keychainOption = $("#keychainStorageOption");
    if (keychainOption) {
      keychainOption.disabled = !state.appConfig?.key_storage?.keychain_available;
    }
    $("#apiKeyStorage").value = keyStorage;
    updateApiKeyStorageHelp();
    $("#apiModel").value = model.model || "";
    $("#apiMode").value = model.apiMode || "chat";
    $("#maxTokens").value = String(model.maxTokens || 16000);
    $("#modelMaxTokens").value = String(model.modelMaxTokens || 384000);
    $("#contextWindow").value = String(model.contextWindow || 1000000);
    $("#timeoutSeconds").value = String(model.timeoutSeconds || 300);
    updateOutputLimitWarning();
    $("#caCertificateFile").value = model.caFile || "";
    $("#autoRepairJson").checked = model.autoRepair !== false;
    $("#allowFallback").checked = model.allowFallback !== false;
    $("#reviewRepairs").checked = model.reviewRepairs === true;
    $("#inputPrice").value = String(model.inputPrice || 0);
    $("#outputPrice").value = String(model.outputPrice || 0);
    $("#priceCurrency").value = model.currency || "USD";
    $("#taskBudget").value = String(model.taskBudget || 0);
    $("#dailyBudget").value = String(model.dailyBudget || 0);
    updatePricingSummary();
    $("#deleteModelButton").disabled = !model.id;
    $("#modelEditorStatus").textContent = model.id
      ? model.id === state.selectedModelId
        ? "正在编辑当前模型"
        : "正在编辑已保存模型"
      : "新模型尚未保存";
  }

  window.updatePricingSummary = function updatePricingSummary() {
    const inputPrice = Math.max(0, Number($("#inputPrice")?.value) || 0);
    const outputPrice = Math.max(0, Number($("#outputPrice")?.value) || 0);
    const currency =
      $("#priceCurrency")?.value
        .trim()
        .toUpperCase()
        .replace(/[^A-Z]/g, "")
        .slice(0, 8) || "USD";
    const summary = $("#pricingSummary");
    if (!summary) return;
    summary.textContent =
      inputPrice || outputPrice
        ? `${currency} ${inputPrice.toFixed(4)} 输入 + ${outputPrice.toFixed(4)} 输出 / 1M tokens`
        : `${currency} 尚未设置模型费率`;
  }

  window.normalizeExerciseCount = function normalizeExerciseCount(value, fallback) {
    // Kept for the legacy default_exercise_count migration and for article
    // data display; the practice-volume UI itself no longer edits a number.
    const base = Math.round(
      Number(fallback ?? state.defaultExerciseCount ?? DEFAULT_EXERCISE_COUNT)
    );
    const safeFallback = Number.isFinite(base)
      ? Math.max(EXERCISE_COUNT_MIN, Math.min(EXERCISE_COUNT_MAX, base))
      : DEFAULT_EXERCISE_COUNT;
    const text = String(value ?? "").trim();
    if (text === "") return safeFallback;
    const parsed = Math.round(Number(text));
    if (!Number.isFinite(parsed)) return safeFallback;
    return Math.max(EXERCISE_COUNT_MIN, Math.min(EXERCISE_COUNT_MAX, parsed));
  }

  window.normalizeExerciseLevel = function normalizeExerciseLevel(value, fallback) {
    const fallbackLevel = EXERCISE_LEVELS.includes(fallback)
      ? fallback
      : DEFAULT_EXERCISE_LEVEL;
    const text = String(value ?? "").trim().toLowerCase();
    return EXERCISE_LEVELS.includes(text) ? text : fallbackLevel;
  }

  function exerciseLevelGroupFor(scope) {
    return $(`[data-exercise-level-control="${scope}"]`);
  }

  window.setExerciseLevelPicker = function setExerciseLevelPicker(scope, value) {
    const level = normalizeExerciseLevel(value);
    const group = exerciseLevelGroupFor(scope);
    if (group) {
      for (const button of $$('[role="radio"][data-level]', group)) {
        const active = button.dataset.level === level;
        button.setAttribute("aria-checked", String(active));
        button.classList.toggle("active", active);
      }
    }
    if (scope === "analysis") state.exerciseLevel = level;
    if (scope === "settings") state.defaultExerciseLevel = level;
    return level;
  }

  window.syncExerciseLevelPickers = function syncExerciseLevelPickers() {
    setExerciseLevelPicker("analysis", state.defaultExerciseLevel);
    setExerciseLevelPicker("batch", state.defaultExerciseLevel);
    setExerciseLevelPicker("settings", state.defaultExerciseLevel);
  }

  window.readExerciseLevel = function readExerciseLevel(inputIdOrScope) {
    if (typeof inputIdOrScope !== "string") {
      return normalizeExerciseLevel(inputIdOrScope?.value);
    }
    const group = exerciseLevelGroupFor(inputIdOrScope);
    if (group) {
      const checked = $('[role="radio"][aria-checked="true"]', group);
      return normalizeExerciseLevel(checked?.dataset.level ?? null);
    }
    const input = $(
      inputIdOrScope.startsWith("#") ? inputIdOrScope : `#${inputIdOrScope}`
    );
    return normalizeExerciseLevel(input?.value);
  }

  window.migrateDefaultExerciseLevel = function migrateDefaultExerciseLevel() {
    // One-time migration: 5-10 → few, 11-18 → medium, 19-40 → many.
    if (safeStorageGet(localStorage, STORAGE.defaultExerciseLevel) !== null) return;
    const raw = safeStorageGet(localStorage, STORAGE.defaultExerciseCount);
    const count =
      raw === null || String(raw).trim() === "" ? NaN : Math.round(Number(raw));
    if (
      Number.isFinite(count) &&
      count >= EXERCISE_COUNT_MIN &&
      count <= EXERCISE_COUNT_MAX
    ) {
      const level = count <= 10 ? "few" : count <= 18 ? "medium" : "many";
      safeStorageSet(localStorage, STORAGE.defaultExerciseLevel, level);
    }
    safeStorageRemove(localStorage, STORAGE.defaultExerciseCount);
  }

  function loadStoredStudyDefaults() {
    const storedParallel = safeStorageGet(
      localStorage,
      MAX_PARALLEL_SEGMENTS_KEY
    );
    state.maxParallelSegments = clampMaxParallelSegments(
      storedParallel === null ? MAX_PARALLEL_SEGMENTS_DEFAULT : storedParallel
    );
    const storedLevel = safeStorageGet(localStorage, STORAGE.defaultExerciseLevel);
    if (EXERCISE_LEVELS.includes(storedLevel)) {
      state.defaultExerciseLevel = storedLevel;
    }
    try {
      const storedPresets = JSON.parse(
        safeStorageGet(localStorage, STORAGE.defaultFocusPresets) || "[]"
      );
      if (Array.isArray(storedPresets)) {
        const known = new Set(focusPresetList().map((item) => item.id));
        state.defaultFocusPresets = storedPresets
          .filter((id) => typeof id === "string" && known.has(id))
          .slice(0, MAX_FOCUS_PRESETS);
      }
    } catch (_) {
      // A malformed value falls back to no default focus presets.
    }
  }

  // init.js still calls syncExerciseCountPickers at startup; it now performs
  // the legacy-key migration and restores every picker from stored defaults.
  window.syncExerciseCountPickers = function syncExerciseCountPickers() {
    migrateDefaultExerciseLevel();
    loadStoredStudyDefaults();
    renderFocusPresetGroups();
    syncExerciseLevelPickers();
    syncFocusPresetGroups();
  }

  window.focusPresetList = function focusPresetList() {
    const configured = Array.isArray(state.appConfig?.focus_presets)
      ? state.appConfig.focus_presets
      : [];
    if (configured.length) {
      return configured
        .filter((item) => item && typeof item.id === "string" && item.id)
        .map((item) => ({
          id: item.id,
          label: item.label || item.id,
          description: item.description || "",
        }));
    }
    return FALLBACK_FOCUS_PRESETS;
  }

  window.renderFocusPresetGroups = function renderFocusPresetGroups() {
    const markup = focusPresetList()
      .map(
        (preset) =>
          `<button type="button" class="focus-preset-tag" data-focus-preset="${escapeHTML(
            preset.id
          )}" aria-pressed="false" title="${escapeHTML(
            preset.description || preset.label
          )}">${escapeHTML(preset.label)}</button>`
      )
      .join("");
    for (const scope of ["analysis", "batch", "settings"]) {
      const container = $(`[data-focus-preset-group="${scope}"]`);
      if (container) container.innerHTML = markup;
    }
  }

  window.updateFocusPresetGroupState = function updateFocusPresetGroupState(scope) {
    const group = $(`[data-focus-preset-group="${scope}"]`);
    if (!group) return;
    const selected = $$('[data-focus-preset][aria-pressed="true"]', group);
    const atCap = selected.length >= MAX_FOCUS_PRESETS;
    $$("[data-focus-preset]", group).forEach((button) => {
      const active = button.getAttribute("aria-pressed") === "true";
      button.disabled = atCap && !active;
      button.classList.toggle("active", active);
    });
    const desc = $(`[data-focus-preset-desc="${scope}"]`);
    if (desc) {
      const preset = focusPresetList().find(
        (item) => item.id === selected[0]?.dataset.focusPreset
      );
      desc.hidden = !preset;
      if (preset) desc.textContent = preset.description;
    }
    const hint = $(`[data-focus-preset-hint="${scope}"]`);
    if (hint) {
      hint.textContent = atCap
        ? `已选 ${selected.length} 个，达到上限（最多 ${MAX_FOCUS_PRESETS} 个）；取消一个后可再选择。`
        : selected.length
          ? `已选 ${selected.length} 个学习重点，选择顺序即优先级。`
          : `可多选，最多 ${MAX_FOCUS_PRESETS} 个；选择顺序即优先级。`;
    }
  }

  window.readFocusPresets = function readFocusPresets(scope) {
    return $$(
      `[data-focus-preset-group="${scope}"] [data-focus-preset][aria-pressed="true"]`
    ).map((button) => button.dataset.focusPreset);
  }

  window.setFocusPresetGroup = function setFocusPresetGroup(scope, ids) {
    const next = (Array.isArray(ids) ? ids : [])
      .filter((id) => typeof id === "string")
      .slice(0, MAX_FOCUS_PRESETS);
    $$(`[data-focus-preset-group="${scope}"] [data-focus-preset]`).forEach(
      (button) => {
        button.setAttribute(
          "aria-pressed",
          String(next.includes(button.dataset.focusPreset))
        );
      }
    );
    updateFocusPresetGroupState(scope);
    if (scope === "analysis") state.focusPresets = next;
    if (scope === "settings") state.defaultFocusPresets = next;
  }

  window.syncFocusPresetGroups = function syncFocusPresetGroups() {
    setFocusPresetGroup("analysis", state.defaultFocusPresets);
    setFocusPresetGroup("batch", state.defaultFocusPresets);
    setFocusPresetGroup("settings", state.defaultFocusPresets);
  }

  window.updateStudyDefaultsPreview = function updateStudyDefaultsPreview() {
    const preview = $("#studyDefaultsPreview");
    const depth = readDefaultAnalysisDepth();
    const level = readExerciseLevel("settings");
    const focusPresets = readFocusPresets("settings");
    // Keep the in-memory defaults live so a new close-reading or batch dialog
    // opened right after editing cannot race the debounced auto-save.
    if (ANALYSIS_DEPTHS.includes(depth)) state.defaultAnalysisDepth = depth;
    state.defaultExerciseLevel = level;
    state.defaultFocusPresets = focusPresets;
    if (preview) {
      const levelLabel =
        EXERCISE_LEVEL_LABELS[level] || EXERCISE_LEVEL_LABELS[DEFAULT_EXERCISE_LEVEL];
      preview.textContent = `${depthLabel(depth)}解析 · 「${levelLabel}」档练习${
        focusPresets.length ? ` · ${focusPresets.length} 个学习重点` : ""
      }`;
    }
  }

  function setPreferenceRadioGroup(groupId, value, dataKey) {
    const group = document.getElementById(groupId);
    if (!group) return false;
    for (const button of $$('[role="radio"]', group)) {
      const active = button.dataset[dataKey] === value;
      button.setAttribute("aria-checked", String(active));
      button.classList.toggle("active", active);
      button.tabIndex = active ? 0 : -1;
    }
    return true;
  }

  function readPreferenceRadioGroup(groupId, dataKey, fallback) {
    const group = document.getElementById(groupId);
    const selected = group
      ? $('[role="radio"][aria-checked="true"]', group)
      : null;
    return selected?.dataset[dataKey] || fallback;
  }

  window.setFontSizePicker = function setFontSizePicker(value) {
    return setPreferenceRadioGroup("fontSizeControl", value, "fontSize");
  };

  window.readFontSizePicker = function readFontSizePicker() {
    return readPreferenceRadioGroup(
      "fontSizeControl",
      "fontSize",
      state.fontSize || "large"
    );
  };

  window.setMotionPicker = function setMotionPicker(value) {
    return setPreferenceRadioGroup("motionControl", value, "motion");
  };

  window.readMotionPicker = function readMotionPicker() {
    return readPreferenceRadioGroup(
      "motionControl",
      "motion",
      state.motion || "system"
    );
  };

  window.setDefaultAnalysisDepthPicker =
    function setDefaultAnalysisDepthPicker(value) {
      const depth = ANALYSIS_DEPTHS.includes(value)
        ? value
        : DEFAULT_ANALYSIS_DEPTH;
      setPreferenceRadioGroup(
        "defaultAnalysisDepthControl",
        depth,
        "defaultDepth"
      );
      state.defaultAnalysisDepth = depth;
      return depth;
    };

  function readDefaultAnalysisDepth() {
    const selected = $(
      '#defaultAnalysisDepthControl [role="radio"][aria-checked="true"]'
    );
    const value =
      selected?.dataset.defaultDepth ||
      state.defaultAnalysisDepth ||
      DEFAULT_ANALYSIS_DEPTH;
    return ANALYSIS_DEPTHS.includes(value) ? value : DEFAULT_ANALYSIS_DEPTH;
  }

  function settingsTimeLabel() {
    try {
      return new Date().toLocaleTimeString("zh-CN", { hour12: false });
    } catch (_) {
      return "";
    }
  }

  window.setSettingsAutoSaveStatus = function setSettingsAutoSaveStatus(
    text,
    tone = ""
  ) {
    const node = $("#settingsAutoSaveStatus");
    if (!node) return;
    node.textContent = text;
    node.classList.toggle("is-saved", tone === "saved");
    node.classList.toggle("is-error", tone === "error");
  }

  let settingsAutoSaveTimer = 0;
  let settingsAutoSaveInterval = 0;
  let settingsAutoSaveBusy = false;
  let settingsAutoSaveRetryAt = 0;
  const SETTINGS_PANEL_FIELDS = {
    settingsLibrary: ["libraryPath", "managementPageSize"],
    settingsAppearance: ["fontSize", "theme", "motionPreference"],
    settingsLearning: [
      "defaultAnalysisDepth",
      "defaultExerciseLevel",
      "defaultFocusPresets",
      "maxParallelSegments",
    ],
    settingsModels: [
      "name",
      "baseUrl",
      "apiKey",
      "model",
      "apiMode",
      "maxTokens",
      "modelMaxTokens",
      "contextWindow",
      "timeoutSeconds",
      "caFile",
      "autoRepair",
      "allowFallback",
      "reviewRepairs",
      "apiKeyStorage",
      "inputPrice",
      "outputPrice",
      "currency",
      "fallbackLimit",
      "maxAttempts",
    ],
    settingsBilling: ["taskBudget", "dailyBudget"],
    settingsNotifications: [
      "notifyJobCompletion",
      "notifyJobFailures",
      "systemNotifications",
    ],
    settingsSafety: ["saveRawInputs"],
  };
  const settingsSavedSignatures = {};

  function settingsPanelSignature(panelId, formValues = window.readSettingsForm()) {
    const fields = SETTINGS_PANEL_FIELDS[panelId] || [];
    return JSON.stringify(fields.map((key) => formValues[key]));
  }

  function settingsPanelDirty(panelId, formValues = window.readSettingsForm()) {
    if (!panelId) return false;
    return (
      settingsPanelSignature(panelId, formValues) !==
      (settingsSavedSignatures[panelId] ?? "")
    );
  }

  function resetSettingsSavedSignatures() {
    const formValues = window.readSettingsForm();
    for (const panelId of Object.keys(SETTINGS_PANEL_FIELDS)) {
      settingsSavedSignatures[panelId] = settingsPanelSignature(panelId, formValues);
    }
  }

  window.settingsHasPendingChanges = function settingsHasPendingChanges() {
    const formValues = window.readSettingsForm();
    return Object.keys(SETTINGS_PANEL_FIELDS).some((panelId) =>
      settingsPanelDirty(panelId, formValues)
    );
  }

  window.scheduleSettingsAutoSave = function scheduleSettingsAutoSave(delay = 1200) {
    if (!($("#settingsDialog") instanceof HTMLDialogElement) || !$("#settingsDialog").open) {
      return;
    }
    window.clearTimeout(settingsAutoSaveTimer);
    settingsAutoSaveTimer = window.setTimeout(() => {
      void window.autoSaveSettings();
    }, delay);
  }

  window.autoSaveSettings = async function autoSaveSettings(panelId = "") {
    const dialog = $("#settingsDialog");
    if (!dialog?.open && !panelId) return false;
    if (settingsAutoSaveBusy) return false;
    if (settingsAutoSaveRetryAt > Date.now()) return false;
    const targetPanel = panelId || activeSettingsPanelId();
    if (!targetPanel || !settingsPanelDirty(targetPanel)) return true;
    settingsAutoSaveBusy = true;
    try {
      return await window.saveSettings({ auto: true, panelId: targetPanel });
    } finally {
      settingsAutoSaveBusy = false;
    }
  }

  window.flushDirtySettings = async function flushDirtySettings() {
    if (settingsAutoSaveBusy) return;
    for (const panelId of Object.keys(SETTINGS_PANEL_FIELDS)) {
      if (!settingsPanelDirty(panelId)) continue;
      await window.saveSettings({ auto: true, panelId });
    }
  }

  window.startSettingsAutoSave = function startSettingsAutoSave() {
    window.stopSettingsAutoSave();
    settingsAutoSaveInterval = window.setInterval(() => {
      const dialog = $("#settingsDialog");
      if (!dialog?.open || settingsAutoSaveBusy) return;
      if (settingsAutoSaveRetryAt > Date.now()) return;
      if (settingsPanelDirty(activeSettingsPanelId())) {
        void window.autoSaveSettings();
      }
    }, 4000);
  }

  window.stopSettingsAutoSave = function stopSettingsAutoSave() {
    window.clearTimeout(settingsAutoSaveTimer);
    settingsAutoSaveTimer = 0;
    window.clearInterval(settingsAutoSaveInterval);
    settingsAutoSaveInterval = 0;
  }

  window.updateApiKeyStorageHelp = function updateApiKeyStorageHelp() {
    const storage = $("#apiKeyStorage")?.value || "session";
    const model = state.editingModelId
      ? state.models.find((item) => item.id === state.editingModelId)
      : null;
    const keychainStored =
      storage === "keychain" && Boolean(model?.keychainAccount);
    const help = $("#apiKeyStorageHelp");
    const inputHelp = $("#apiKeyHelp");
    const input = $("#apiKey");
    if (storage === "keychain") {
      help.textContent = state.appConfig?.key_storage?.keychain_available
        ? "密钥保存到 macOS 钥匙串；浏览器只保留模型 ID，不读取或回显密钥。"
        : "当前系统不支持 macOS 钥匙串，请选择会话或不保存。";
      if (input) input.placeholder = keychainStored
        ? "已保存在钥匙串；留空则沿用现有密钥"
        : "输入要保存到钥匙串的 API Key";
      inputHelp.textContent = "保存成功后输入框会清空；调用模型时由本机服务从钥匙串读取。";
    } else if (storage === "none") {
      help.textContent = "密钥只保留在当前页面内存中；刷新或关闭页面后必须重新输入。";
      if (input) input.placeholder = "每次使用前重新输入";
      inputHelp.textContent = "不会写入浏览器存储或 macOS 钥匙串。";
    } else {
      help.textContent = "默认仅存于 sessionStorage；关闭浏览器页面后自动失效。";
      if (input) input.placeholder = "sk-…";
      inputHelp.textContent = "不会写入 localStorage、文章 JSON、任务状态或访问日志。";
    }
  }

  window.updateOutputLimitWarning = function updateOutputLimitWarning() {
    const requested = Math.max(1000, Math.min(384000, Number($("#maxTokens").value) || 16000));
    const modelMaximum = Math.max(1000, Math.min(384000, Number($("#modelMaxTokens").value) || 384000));
    const contextWindow = Math.max(16000, Math.min(2000000, Number($("#contextWindow").value) || 1000000));
    const timeout = Math.max(30, Math.min(3600, Number($("#timeoutSeconds").value) || 300));
    const warning = $("#outputLimitWarning");
    let text = "默认 16K；长文章建议 32K–64K，过低会导致精读 JSON 被截断。";
    let danger = false;
    if (requested > modelMaximum) {
      text = "单次输出超过该模型输出上限，保存时会被阻止。";
      danger = true;
    } else if (modelMaximum > contextWindow) {
      text = "模型输出上限不能大于上下文窗口。";
      danger = true;
    } else if (requested < 32000) {
      text = "当前输出上限偏低；长文章或高阶解析可能被截断，系统会自动提升并重试一次。";
    } else if (requested > 131072) {
      text = "384K 级输出可能显著增加费用和耗时，建议仅在确有需要时使用。";
    } else if (requested > 65536) {
      text = "高输出模式：可能增加费用、等待时间和供应商兼容性风险。";
    }
    if (!danger && requested > 131072 && timeout < 1800) {
      text += " 建议把请求超时提高到至少 1800 秒。";
    }
    warning.textContent = text;
    warning.classList.toggle("field-warning-danger", danger);
    warning.classList.toggle("field-warning-note", requested > 65536 && !danger);
  }

  window.populateSettingsForm = function populateSettingsForm() {
    const appConfig = state.appConfig || {};
    state.editingModelId = state.selectedModelId;
    $("#libraryPath").value = appConfig.library_dir || appConfig.study_dir || "";
    $("#managementPageSizeSelect").value = String(state.managementPageSize || 10);
    window.applyFontSize(state.fontSize || "large", { persist: false });
    window.applyMotionPreference(state.motion || "system", { persist: false });
    window.setDefaultAnalysisDepthPicker(
      state.defaultAnalysisDepth || DEFAULT_ANALYSIS_DEPTH
    );
    window.syncExerciseCountPickers();
    $("#maxParallelSegments").value = String(
      clampMaxParallelSegments(state.maxParallelSegments)
    );
    updateStudyDefaultsPreview();
    $("#libraryPathHint").textContent = appConfig.library_dir
      ? `当前文章库：${appConfig.library_dir}`
      : "会递归扫描所选文件夹下的精读 JSON。";
    populateModelFields(state.config);
    renderModelProfileList();
    window.setModelEditorOpen?.(false);
    $("#fallbackLimit").value = String(state.route.fallbackLimit);
    $("#maxModelAttempts").value = String(state.route.maxAttempts);
    $("#saveRawInputs").checked = state.route.saveRawInput;
    $("#notifyJobCompletion").checked = state.route.notifyJobCompletion !== false;
    $("#notifyJobFailures").checked = state.route.notifyJobFailures !== false;
    $("#systemNotifications").checked = state.route.systemNotifications === true;
    $("#fallbackHelp").textContent =
      `最多 1 个主模型 + ${state.route.fallbackLimit} 个备用，总尝试上限 ${state.route.maxAttempts} 次。`;
    $("#connectionResult").hidden = true;
    $("#connectionResult").textContent = "";
    $("#connectionResult").classList.remove("error");
    resetSettingsSavedSignatures();
    setSettingsAutoSaveStatus("修改后会自动保存");
    void loadUsageSummary();
  }

  window.readSettingsForm = function readSettingsForm() {
    return {
      name: $("#modelProfileName").value.trim(),
      baseUrl: $("#apiBaseUrl").value.trim().replace(/\/+$/, ""),
      apiKey: $("#apiKey").value.trim(),
      model: $("#apiModel").value.trim(),
      apiMode: $("#apiMode").value,
      maxTokens: Math.max(1000, Math.min(384000, Number($("#maxTokens").value) || 16000)),
      modelMaxTokens: Math.max(1000, Math.min(384000, Number($("#modelMaxTokens").value) || 384000)),
      contextWindow: Math.max(16000, Math.min(2000000, Number($("#contextWindow").value) || 1000000)),
      timeoutSeconds: Math.max(30, Math.min(3600, Number($("#timeoutSeconds").value) || 300)),
      caFile: $("#caCertificateFile").value.trim(),
      autoRepair: $("#autoRepairJson").checked,
      allowFallback: $("#allowFallback").checked,
      reviewRepairs: $("#reviewRepairs").checked,
      apiKeyStorage: $("#apiKeyStorage").value,
      keychainAccount:
        state.models.find((item) => item.id === state.editingModelId)?.keychainAccount || "",
      inputPrice: Math.max(0, Number($("#inputPrice").value) || 0),
      outputPrice: Math.max(0, Number($("#outputPrice").value) || 0),
      currency: $("#priceCurrency").value.trim().toUpperCase().replace(/[^A-Z]/g, "").slice(0, 8) || "USD",
      taskBudget: Math.max(0, Number($("#taskBudget").value) || 0),
      dailyBudget: Math.max(0, Number($("#dailyBudget").value) || 0),
      fallbackLimit: Math.max(0, Math.min(4, Number($("#fallbackLimit").value) || 0)),
      maxAttempts: Math.max(1, Math.min(8, Number($("#maxModelAttempts").value) || 3)),
      saveRawInputs: $("#saveRawInputs").checked,
      notifyJobCompletion: $("#notifyJobCompletion").checked,
      notifyJobFailures: $("#notifyJobFailures").checked,
      systemNotifications: $("#systemNotifications").checked,
      libraryPath: $("#libraryPath").value.trim(),
      managementPageSize: Number($("#managementPageSizeSelect").value) === 20 ? 20 : 10,
      motionPreference:
        window.readMotionPicker() === "reduced" ? "reduced" : "system",
      fontSize: window.readFontSizePicker(),
      theme:
        $$('input[name="workbenchTheme"]').find((input) => input.checked)?.value ||
        state.theme ||
        "paper",
      defaultAnalysisDepth: readDefaultAnalysisDepth(),
      defaultExerciseLevel: readExerciseLevel("settings"),
      defaultFocusPresets: readFocusPresets("settings"),
      maxParallelSegments: clampMaxParallelSegments(
        Number($("#maxParallelSegments")?.value)
      ),
    };
  }

  function activeSettingsPanelId() {
    return (
      $$(".settings-panel[role='tabpanel']")
        .find((panel) => !panel.hidden)
        ?.id || "settingsLibrary"
    );
  }

  function settingsSaveLabel(panelId) {
    // Auto-save keeps the workspace current; the footer button always means
    // "save now and close", so every section shares the same label.
    return "保存";
  }

  function settingsModelHasInput(formValues) {
    return Boolean(
      formValues.name ||
        formValues.baseUrl ||
        formValues.apiKey ||
        formValues.model ||
        formValues.caFile
    );
  }

  function buildSettingsModelConfig(formValues) {
    const configId = state.editingModelId || createModelId();
    return {
      id: configId,
      name: formValues.name || formValues.model,
      baseUrl: formValues.baseUrl,
      apiKey: formValues.apiKey,
      model: formValues.model,
      apiMode: formValues.apiMode,
      maxTokens: formValues.maxTokens,
      modelMaxTokens: formValues.modelMaxTokens,
      contextWindow: formValues.contextWindow,
      timeoutSeconds: formValues.timeoutSeconds,
      caFile: formValues.caFile,
      autoRepair: formValues.autoRepair,
      allowFallback: formValues.allowFallback,
      reviewRepairs: formValues.reviewRepairs,
      apiKeyStorage: formValues.apiKeyStorage,
      keychainAccount:
        formValues.keychainAccount ||
        (formValues.apiKeyStorage === "keychain" ? configId : ""),
      rememberKey: false,
      fallbackPriority: state.models.findIndex(
        (model) => model.id === state.editingModelId
      ),
      inputPrice: formValues.inputPrice,
      outputPrice: formValues.outputPrice,
      currency: formValues.currency,
      taskBudget: formValues.taskBudget,
      dailyBudget: formValues.dailyBudget,
    };
  }

  function settingsModelValidationError(formValues, config) {
    if (!settingsModelHasInput(formValues)) return "";
    const hasCredential =
      Boolean(config.apiKey) ||
      (config.apiKeyStorage === "keychain" && Boolean(config.keychainAccount));
    if (!config.name || !config.baseUrl || !config.model || !hasCredential) {
      return "模型配置需要名称、Base URL、模型名称和可用 API Key。";
    }
    if (
      config.apiKeyStorage === "keychain" &&
      !state.appConfig?.key_storage?.keychain_available
    ) {
      return "当前系统不支持 macOS 钥匙串，请改用会话或不保存。";
    }
    if (config.maxTokens > config.modelMaxTokens) {
      return "单次最大输出不能超过该模型的输出上限。";
    }
    if (config.modelMaxTokens > config.contextWindow) {
      return "模型输出上限不能大于上下文窗口。";
    }
    if (config.maxTokens > 131072 && config.timeoutSeconds < 600) {
      return "超过 128K 的输出建议至少设置 600 秒超时，以免后台请求过早中断。";
    }
    return "";
  }

  function applyStudyDefaults(formValues) {
    state.defaultExerciseLevel = normalizeExerciseLevel(
      formValues.defaultExerciseLevel
    );
    state.defaultFocusPresets = Array.isArray(formValues.defaultFocusPresets)
      ? formValues.defaultFocusPresets.slice(0, MAX_FOCUS_PRESETS)
      : [];
    state.defaultAnalysisDepth = ANALYSIS_DEPTHS.includes(
      formValues.defaultAnalysisDepth
    )
      ? formValues.defaultAnalysisDepth
      : DEFAULT_ANALYSIS_DEPTH;
    state.maxParallelSegments = clampMaxParallelSegments(
      formValues.maxParallelSegments
    );
    safeStorageSet(
      localStorage,
      STORAGE.defaultExerciseLevel,
      state.defaultExerciseLevel
    );
    safeStorageSet(
      localStorage,
      STORAGE.defaultFocusPresets,
      JSON.stringify(state.defaultFocusPresets)
    );
    safeStorageSet(
      localStorage,
      STORAGE.defaultAnalysisDepth,
      state.defaultAnalysisDepth
    );
    safeStorageSet(
      localStorage,
      MAX_PARALLEL_SEGMENTS_KEY,
      String(state.maxParallelSegments)
    );
    window.setDefaultAnalysisDepthPicker(state.defaultAnalysisDepth);
    window.syncExerciseLevelPickers();
    window.syncFocusPresetGroups();
    $("#batchAnalysisDepth").value = state.defaultAnalysisDepth;
    updateStudyDefaultsPreview();
  }

  function modelEditorIsOpen() {
    return $("#modelEditorSheet")?.hidden === false;
  }

  window.setModelEditorOpen = function setModelEditorOpen(open) {
    const library = $("#modelLibraryView");
    const editor = $("#modelEditorSheet");
    if (!library || !editor) return;
    library.hidden = Boolean(open);
    editor.hidden = !open;
    const addButton = $("#addModelButton");
    if (addButton) addButton.hidden = Boolean(open);
    const testButton = $("#testConnection");
    if (testButton) {
      testButton.hidden =
        !open || activeSettingsPanelId() !== "settingsModels";
    }
    if (open) {
      const model = state.models.find((item) => item.id === state.editingModelId);
      $("#modelEditorTitle").textContent = model
        ? modelDisplayName(model)
        : "新建模型";
    }
  };

  function resetModelSettingsSignature() {
    settingsSavedSignatures.settingsModels = settingsPanelSignature(
      "settingsModels",
      window.readSettingsForm()
    );
  }

  window.beginNewModel = function beginNewModel() {
    state.editingModelId = "";
    populateModelFields({ ...DEFAULT_CONFIG });
    renderModelProfileList();
    resetModelSettingsSignature();
    window.setModelEditorOpen(true);
    $("#modelProfileName").focus();
    $("#connectionResult").hidden = true;
  };

  window.editModelProfile = function editModelProfile(modelId) {
    const model = state.models.find((item) => item.id === modelId);
    if (!model) return;
    state.editingModelId = model.id;
    populateModelFields(model);
    renderModelProfileList();
    resetModelSettingsSignature();
    window.setModelEditorOpen(true);
    $("#connectionResult").hidden = true;
  };

  window.openModelEditor = function openModelEditor(modelId = "") {
    if (modelId) editModelProfile(modelId);
    else beginNewModel();
  };

  window.closeModelEditor = async function closeModelEditor() {
    if (!modelEditorIsOpen()) return true;
    if (
      settingsPanelDirty("settingsModels") &&
      !(await window.saveSettings({ auto: true, panelId: "settingsModels" }))
    ) {
      return false;
    }
    state.editingModelId = state.selectedModelId;
    populateModelFields(state.config);
    renderModelProfileList();
    resetModelSettingsSignature();
    window.setModelEditorOpen(false);
    return true;
  };

  window.reorderModel = function reorderModel(
    modelId,
    target,
    { placement = "before", notify = true } = {}
  ) {
    const sourceIndex = state.models.findIndex((model) => model.id === modelId);
    if (sourceIndex < 0 || target === modelId) return sourceIndex;
    const targetIsId = typeof target === "string";
    const originalTargetIndex = targetIsId
      ? state.models.findIndex((model) => model.id === target)
      : Number(target);
    if (!Number.isFinite(originalTargetIndex) || originalTargetIndex < 0) return sourceIndex;
    const [model] = state.models.splice(sourceIndex, 1);
    let insertIndex;
    if (targetIsId) {
      const remainingTarget = state.models.findIndex((item) => item.id === target);
      insertIndex = remainingTarget + (placement === "after" ? 1 : 0);
    } else {
      insertIndex = Math.max(0, Math.min(state.models.length, originalTargetIndex));
    }
    insertIndex = Math.max(0, Math.min(state.models.length, insertIndex));
    state.models.splice(insertIndex, 0, model);
    const finalIndex = state.models.findIndex((item) => item.id === modelId);
    state.models.forEach((item, index) => {
      item.fallbackPriority = index;
    });
    const primary = state.models[0];
    state.selectedModelId = primary?.id || "";
    state.config = primary ? { ...primary } : { ...DEFAULT_CONFIG };
    state.editingModelId = primary?.id || "";
    if (primary) populateModelFields(primary);
    persistModels();
    updateApiUI();
    renderModelProfileList();
    renderModelChainPreviews();
    scheduleEstimate();
    const status = $("#modelOrderStatus");
    if (status) {
      status.textContent = `“${modelDisplayName(model)}”已移动到第 ${finalIndex + 1} 位；${
        primary ? `“${modelDisplayName(primary)}”现在是主模型。` : ""
      }`;
    }
    if (notify) {
      showToast(
        "模型优先级已更新",
        `“${modelDisplayName(model)}”现在位于第 ${finalIndex + 1} 位；顶部模型会成为主模型。`,
        "success",
        2400
      );
    }
    return finalIndex;
  }

  window.removeModelSecrets = function removeModelSecrets(modelId) {
    const secretKey = modelSecretKey(modelId);
    safeStorageRemove(localStorage, secretKey);
    safeStorageRemove(sessionStorage, secretKey);
  }

  window.deleteEditingModel = async function deleteEditingModel() {
    if (!state.editingModelId) {
      window.setModelEditorOpen(false);
      return;
    }
    const model = state.models.find((item) => item.id === state.editingModelId);
    if (!model) return;
    if (!window.confirm(`删除模型配置“${modelDisplayName(model)}”？该模型的会话/钥匙串密钥也会移除。`)) return;
    if (model.apiKeyStorage === "keychain" && model.keychainAccount) {
      try {
        await requestJSON(
          `/api/secrets/keychain/${encodeURIComponent(model.keychainAccount)}`,
          { method: "DELETE" }
        );
      } catch (error) {
        showToast(
          "钥匙串密钥清理失败",
          `${error.message} 模型配置将继续保留，避免产生孤立密钥。`,
          "error"
        );
        return;
      }
    }
    removeModelSecrets(model.id);
    state.models = state.models.filter((item) => item.id !== model.id);
    state.models.forEach((item, index) => {
      item.fallbackPriority = index;
    });
    if (state.selectedModelId === model.id) {
      state.selectedModelId = state.models[0]?.id || "";
      state.config = state.models[0] ? { ...state.models[0] } : { ...DEFAULT_CONFIG };
    }
    persistModels();
    state.editingModelId = state.selectedModelId;
    populateModelFields(state.config);
    renderModelProfileList();
    updateApiUI();
    resetModelSettingsSignature();
    window.setModelEditorOpen(false);
    showToast("模型配置已删除", "", "success", 2400);
  }

  window.openSettings = function openSettings({
    fromAnalysis = false,
    section = "settingsLibrary",
  } = {}) {
    state.reopenAnalysisAfterSettings = fromAnalysis;
    state.settingsSaveCommitted = false;
    if (fromAnalysis && $("#analysisDialog").open) closeDialog($("#analysisDialog"));
    populateSettingsForm();
    openDialog($("#settingsDialog"));
    showSettingsPanel(section, { focusPanel: false });
    setSettingsAutoSaveStatus("修改后会自动保存");
    window.startSettingsAutoSave();
    window.requestAnimationFrame(() => {
      const body = $(".dialog-body", $("#settingsDialog"));
      if (body) body.scrollTop = 0;
    });
  }

  window.setConnectionResult = function setConnectionResult(message, isError = false) {
    const box = $("#connectionResult");
    box.textContent = message;
    box.hidden = false;
    box.classList.toggle("error", isError);
    box.setAttribute("role", isError ? "alert" : "status");
    box.setAttribute("aria-live", isError ? "assertive" : "polite");
  }

  window.loadUsageSummary = async function loadUsageSummary() {
    const container = $("#usageSummary");
    if (!container) return;
    try {
      const payload = await requestJSON("/api/usage");
      const usage = payload.usage || {};
      const costs = Object.entries(usage.today_by_currency || {})
        .map(([currency, value]) => `${currency} ${Number(value || 0).toFixed(4)}`)
        .join(" · ");
      container.innerHTML = `
        <strong>本机今日用量</strong>
        <span>${escapeHTML(costs || "暂无费用记录")} · ${formatNumber(usage.today_calls || 0)} 次调用 · ${formatNumber(usage.today_tokens || 0)} tokens</span>`;
    } catch (_) {
      container.textContent = "暂时无法读取本机用量账本。";
    }
  }

  window.testConnection = async function testConnection() {
    showSettingsPanel("settingsModels");
    const config = readSettingsForm();
    const hasCredential =
      Boolean(config.apiKey) ||
      (config.apiKeyStorage === "keychain" && Boolean(config.keychainAccount));
    if (!config.baseUrl || !config.model || !hasCredential) {
      setConnectionResult("请先填写 Base URL、模型名称和 API Key（或已保存的钥匙串密钥）。", true);
      return;
    }
    const button = $("#testConnection");
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "正在连接…";
    setConnectionResult("正在向模型发送一条极短的连接测试请求…");
    try {
      const result = await requestJSON("/api/test", {
        method: "POST",
        body: JSON.stringify({ api: publicApiConfig(config) }),
      });
      setConnectionResult(`连接成功。模型响应：${result.message || "OK"}`);
    } catch (error) {
      setConnectionResult(error.message + (error.details ? ` ${String(error.details).slice(0, 240)}` : ""), true);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  window.saveSettings = async function saveSettings({
    auto = false,
    panelId: requestedPanelId = "",
  } = {}) {
    const panelId = requestedPanelId || activeSettingsPanelId();
    const formValues = readSettingsForm();
    if (auto && !settingsPanelDirty(panelId, formValues)) {
      return true;
    }
    const shouldReopenAnalysis = state.reopenAnalysisAfterSettings;
    const saveButton = $("#saveSettingsButton");
    if (!auto && saveButton) {
      saveButton.disabled = true;
      saveButton.textContent = "正在保存…";
    }
    const reportFailure = (message) => {
      const text = String(message || "未知错误");
      if (auto) {
        setSettingsAutoSaveStatus(`自动保存暂停：${text.slice(0, 120)}`, "error");
      } else {
        showToast("保存失败", text, "error", 6000);
      }
    };
    try {
      let toastTitle = "设置已保存";
      let toastMessage = "";

      if (panelId === "settingsLibrary") {
        const previousLibrary = state.appConfig?.library_dir || "";
        const previousPageSize = state.managementPageSize;
        const response = await requestJSON("/api/library-settings", {
          method: "POST",
          body: JSON.stringify({
            library_dir: formValues.libraryPath,
          }),
        });
        state.appConfig = { ...(state.appConfig || {}), ...(response.config || {}) };
        state.managementPageSize = formValues.managementPageSize;
        persistLibraryPreferences();
        const libraryChanged =
          previousLibrary !== (response.settings?.library_dir || "");
        if (libraryChanged) await loadArticles();
        if (previousPageSize !== state.managementPageSize) renderManagement();
        toastTitle = "文章库设置已保存";
        toastMessage = libraryChanged
          ? `文章库已切换到 ${response.settings?.library_dir || formValues.libraryPath}。`
          : "文章库路径与列表偏好已保存。";
      } else if (panelId === "settingsAppearance") {
        applyFontSize(formValues.fontSize);
        applyTheme(formValues.theme);
        applyMotionPreference(formValues.motionPreference);
        toastTitle = "外观设置已保存";
        toastMessage = "主题、字号与动效偏好已保存在当前浏览器。";
      } else if (panelId === "settingsLearning") {
        applyStudyDefaults(formValues);
        toastTitle = "学习默认已保存";
        toastMessage = `新建与批量精读将默认使用${depthLabel(
          formValues.defaultAnalysisDepth
        )}解析和「${
          EXERCISE_LEVEL_LABELS[formValues.defaultExerciseLevel] ||
          EXERCISE_LEVEL_LABELS[DEFAULT_EXERCISE_LEVEL]
        }」档练习${
          clampMaxParallelSegments(formValues.maxParallelSegments) > 1
            ? `，分段解析并行 ${clampMaxParallelSegments(formValues.maxParallelSegments)} 段`
            : ""
        }。`;
      } else if (panelId === "settingsModels") {
        const config = buildSettingsModelConfig(formValues);
        const validationError = settingsModelValidationError(formValues, config);
        if (validationError) {
          if (auto) {
            reportFailure(validationError);
          } else {
            setConnectionResult(validationError, true);
            showToast("模型设置未保存", validationError, "error", 6000);
          }
          return false;
        }
        const hasModelInput = settingsModelHasInput(formValues);
        if (!auto) setConnectionResult("正在保存模型设置…");
        if (hasModelInput) {
          if (config.apiKeyStorage === "keychain" && formValues.apiKey) {
            await requestJSON("/api/secrets/keychain", {
              method: "POST",
              body: JSON.stringify({
                model_id: config.keychainAccount,
                api_key: formValues.apiKey,
              }),
            });
            config.apiKey = "";
          }
          if (config.apiKeyStorage !== "keychain") {
            config.keychainAccount = "";
          }
          persistSettings(config);
          state.editingModelId = config.id;
        }
        state.route = {
          ...state.route,
          fallbackLimit: formValues.fallbackLimit,
          maxAttempts: formValues.maxAttempts,
        };
        persistRouteSettings();
        updateApiUI();
        toastTitle = "模型设置已保存";
        toastMessage = hasModelInput
          ? `模型“${modelDisplayName(config)}”和调用优先级已保存。`
          : "模型路由策略已保存。";
      } else if (panelId === "settingsBilling") {
        const modelIndex = state.models.findIndex(
          (model) => model.id === state.editingModelId
        );
        if (modelIndex < 0) {
          const message = "预算随模型保存，请先在模型中心完成并保存一个模型。";
          if (auto) reportFailure(message);
          else showToast("预算设置未保存", message, "error", 6000);
          return false;
        }
        const updatedModel = {
          ...state.models[modelIndex],
          taskBudget: formValues.taskBudget,
          dailyBudget: formValues.dailyBudget,
        };
        state.models[modelIndex] = updatedModel;
        if (state.selectedModelId === updatedModel.id) {
          state.config = { ...updatedModel };
        }
        persistModels();
        updateApiUI();
        toastTitle = "预算设置已保存";
        toastMessage = `预算已关联到模型“${modelDisplayName(updatedModel)}”。`;
      } else if (panelId === "settingsNotifications") {
        state.route = {
          ...state.route,
          notifyJobCompletion: formValues.notifyJobCompletion,
          notifyJobFailures: formValues.notifyJobFailures,
          systemNotifications: formValues.systemNotifications,
        };
        persistRouteSettings();
        if (formValues.systemNotifications) {
          await requestNotificationPermission();
        }
        toastTitle = "通知设置已保存";
        toastMessage = "后台任务提醒偏好已更新。";
      } else if (panelId === "settingsSafety") {
        state.route = {
          ...state.route,
          saveRawInput: formValues.saveRawInputs,
        };
        persistRouteSettings();
        toastTitle = "安全设置已保存";
        toastMessage = formValues.saveRawInputs
          ? "后续任务默认保存原始文章输入。"
          : "后续任务默认不保存原始文章输入。";
      }

      settingsSavedSignatures[panelId] = settingsPanelSignature(
        panelId,
        readSettingsForm()
      );
      if (auto) {
        setSettingsAutoSaveStatus(`已自动保存 · ${settingsTimeLabel()}`, "saved");
        return true;
      }
      state.settingsSaveCommitted = true;
      closeDialog($("#settingsDialog"));
      showToast(toastTitle, toastMessage, "success");
      state.reopenAnalysisAfterSettings = false;
      if (shouldReopenAnalysis) {
        window.setTimeout(openAnalysisDialog, 80);
      }
      return true;
    } catch (error) {
      if (panelId === "settingsModels" && !auto) {
        setConnectionResult(`保存失败：${error.message}`, true);
      }
      if (auto) settingsAutoSaveRetryAt = Date.now() + 15000;
      reportFailure(error.message);
      return false;
    } finally {
      if (!auto && saveButton) {
        saveButton.disabled = false;
        saveButton.textContent = settingsSaveLabel(activeSettingsPanelId());
      }
    }
  }

  window.chooseLibraryPath = async function chooseLibraryPath() {
    const button = $("#chooseLibraryPath");
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "请选择…";
    try {
      const result = await requestJSON("/api/choose-directory", {
        method: "POST",
        body: "{}",
      });
      if (!result.canceled && result.path) {
        $("#libraryPath").value = result.path;
        $("#libraryPathHint").textContent = `待保存：${result.path}`;
        window.scheduleSettingsAutoSave(200);
      }
    } catch (error) {
      showToast("无法选择文件夹", error.message, "error", 6000);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  window.updateArticleCounts = function updateArticleCounts() {
    const text = $("#articleText").value;
    const words = text.match(/[A-Za-z]+(?:['’-][A-Za-z]+)*/g)?.length || 0;
    $("#articleCounts").textContent = `${formatNumber(words)} words · ${formatNumber(text.length)} characters`;
  }

  window.scheduleEstimate = function scheduleEstimate({ immediate = false } = {}) {
    window.clearTimeout(state.estimateTimer);
    if (immediate) {
      void loadAnalysisEstimate();
      return;
    }
    state.estimateTimer = window.setTimeout(() => void loadAnalysisEstimate(), 260);
  }

  window.estimateCostText = function estimateCostText(currencies) {
    const rows = Object.entries(currencies || {});
    if (!rows.length) return "—";
    return rows
      .map(([currency, values]) => {
        const minimum = Number(values.minimum || 0);
        const maximum = Number(values.maximum || 0);
        if (minimum === 0 && maximum === 0) return `${currency} 未设置价格`;
        return `${currency} ${minimum.toFixed(4)}–${maximum.toFixed(4)}`;
      })
      .join(" · ");
  }

  function estimateExerciseRangeText(estimate) {
    const minimum = Number(estimate.exercise_count_min);
    const maximum = Number(estimate.exercise_count_max);
    if (Number.isFinite(minimum) && Number.isFinite(maximum)) {
      return `${minimum}–${maximum} 道`;
    }
    // Legacy estimates (or exact-count mode) only report exercise_count.
    const count = Number(estimate.exercise_count);
    return Number.isFinite(count) ? `${count} 道` : "—";
  }

  function renderSegmentedNotice(estimate) {
    const notice = $("#analysisSegmentedNotice");
    const text = $("#analysisSegmentedNoticeText");
    if (!notice || !text) return;
    const plan = estimate?.segment_plan || {};
    const total = Number(plan.total) || 0;
    if (estimate?.analysis_mode !== "segmented" || !total) {
      notice.hidden = true;
      return;
    }
    const callBudget = Number(plan.call_budget) || 0;
    const expected = Number(estimate.estimated_calls_expected);
    const maximum = Number(estimate.estimated_calls_max);
    const calls =
      Number.isFinite(expected) && expected > 0
        ? `${formatNumber(expected)} 次调用${
            Number.isFinite(maximum) && maximum !== expected
              ? `（最坏 ${formatNumber(maximum)} 次）`
              : ""
          }`
        : "";
    text.textContent =
      `预计分 ${formatNumber(total)} 段调用模型（单次输出上限 ${formatNumber(callBudget)} tokens），` +
      `预计 ${calls}，预计费用 ${estimateCostText(estimate.currencies)}；` +
      "分段解析耗时较长，可关闭窗口在后台任务中跟进。" +
      "提高「单次最大输出 tokens」可减少调用次数。";
    notice.hidden = false;
  }

  function syncSaveRawInputForSegments(estimate) {
    const plan = estimate?.segment_plan || {};
    const total = Number(plan.total) || 0;
    const needsCheckpoint = total > 8;
    const checkbox = $("#analysisSaveRawInput");
    const reason = $("#analysisSaveRawInputReason");
    if (needsCheckpoint && checkbox && !checkbox.checked) checkbox.checked = true;
    if (reason) reason.hidden = !needsCheckpoint;
  }

  window.renderAnalysisEstimate = function renderAnalysisEstimate(estimate) {
    state.analysisEstimate = estimate;
    const container = $("#analysisEstimate");
    if (!container) return;
    renderSegmentedNotice(estimate);
    syncSaveRawInputForSegments(estimate);
    if (!estimate) {
      container.innerHTML = `
        <div><span>预计输入</span><strong>—</strong></div>
        <div><span>预计输出</span><strong>—</strong></div>
        <div><span>预计练习</span><strong>—</strong></div>
        <div><span>最坏费用</span><strong>—</strong></div>
        <div><span>最多调用</span><strong>—</strong></div>`;
      $("#analysisEstimateNote").textContent = "填写文章后实时估算，不代表实际账单。";
      return;
    }
    container.innerHTML = `
      <div><span>预计输入</span><strong>${formatNumber(estimate.estimated_input_tokens)}</strong></div>
      <div><span>预计输出</span><strong>${formatNumber(estimate.estimated_output_tokens_min)}–${formatNumber(estimate.estimated_output_tokens_max)}</strong></div>
      <div><span>预计练习</span><strong>${estimateExerciseRangeText(estimate)}</strong></div>
      <div><span>最坏费用</span><strong>${escapeHTML(estimateCostText(estimate.currencies))}</strong></div>
      <div><span>最多调用</span><strong>${formatNumber(estimate.estimated_calls_max)}</strong></div>`;
    const primary = state.config;
    const currencyEstimate = estimate.currencies?.[primary.currency || "USD"];
    const budget = Number(primary.taskBudget) || 0;
    const worst = Number(currencyEstimate?.maximum || 0);
    let note = `${estimate.estimated_paragraphs} 个估算段落 · 已计入整篇重试与 2 次局部修复的上限。仅作提醒。`;
    if (budget > 0) {
      note += worst > budget
        ? ` 预计最坏费用超过单次预算 ${primary.currency || "USD"} ${budget}，提交时需要二次确认。`
        : ` 低于单次预算 ${primary.currency || "USD"} ${budget}。`;
    }
    $("#analysisEstimateNote").textContent = note;
    $("#analysisEstimateNote").classList.toggle("field-warning-danger", budget > 0 && worst > budget);
  }

  window.analysisRequestPayload = function analysisRequestPayload({
    includeRawInput = false,
  } = {}) {
    const options = {
      exercise_level: readExerciseLevel("analysis"),
      focus_presets: readFocusPresets("analysis"),
      analysis_depth: ANALYSIS_DEPTHS.includes(state.analysisDepth)
        ? state.analysisDepth
        : DEFAULT_ANALYSIS_DEPTH,
      focus: $("#analysisFocus").value.trim(),
      fallback_limit: state.route.fallbackLimit,
      max_attempts: state.route.maxAttempts,
      max_parallel_segments: readMaxParallelSegments(),
    };
    if (includeRawInput) {
      options.save_raw_input = $("#analysisSaveRawInput").checked;
    }
    return {
      models: modelChainForTask(),
      article: {
        text: $("#articleText").value.trim(),
        title_hint: $("#articleTitle").value.trim(),
        source_hint: $("#articleSource").value.trim(),
      },
      options,
    };
  };

  window.loadAnalysisEstimate = async function loadAnalysisEstimate() {
    if (
      !state.config.baseUrl ||
      !state.config.model ||
      (!state.config.apiKey &&
        !(state.config.apiKeyStorage === "keychain" && state.config.keychainAccount))
    ) {
      renderAnalysisEstimate(null);
      return;
    }
    const text = $("#articleText").value.trim();
    if (text.length < 120) {
      renderAnalysisEstimate(null);
      return;
    }
    const requestId = ++state.estimateRequest;
    try {
      const payload = await requestJSON("/api/estimate", {
        method: "POST",
        body: JSON.stringify(window.analysisRequestPayload()),
      });
      if (requestId === state.estimateRequest) renderAnalysisEstimate(payload.estimate);
    } catch (_) {
      if (requestId === state.estimateRequest) renderAnalysisEstimate(null);
    }
  }

  window.openAnalysisDialog = function openAnalysisDialog() {
    updateApiUI();
    updateArticleCounts();
    $("#analysisError").hidden = true;
    $("#analysisError").textContent = "";
    $("#generateStudy").disabled = false;
    $("#analysisSaveRawInput").checked = state.route.saveRawInput;
    renderFocusPresetGroups();
    setExerciseLevelPicker("analysis", state.defaultExerciseLevel);
    setFocusPresetGroup("analysis", state.defaultFocusPresets);
    let depth = state.defaultAnalysisDepth || DEFAULT_ANALYSIS_DEPTH;
    const hasStoredDepth =
      Boolean(safeStorageGet(localStorage, STORAGE.defaultAnalysisDepth)) ||
      Boolean(safeStorageGet(localStorage, STORAGE.analysisDepth));
    if (!hasStoredDepth) {
      const recommended = state.profile?.recommended_depth;
      if (ANALYSIS_DEPTHS.includes(recommended)) depth = recommended;
    }
    selectAnalysisDepth(depth);
    openDialog($("#analysisDialog"));
    scheduleEstimate({ immediate: true });
    window.setTimeout(() => {
      const title = $("#articleTitle");
      const text = $("#articleText");
      if (!text.value) title.focus();
      else text.focus();
    }, 80);
  }

  window.showAnalysisError = function showAnalysisError(error) {
    const box = $("#analysisError");
    box.textContent = error.message || "生成失败。";
    if (error.details) {
      const detail = document.createElement("details");
      const summary = document.createElement("summary");
      const content = document.createElement("span");
      summary.textContent = "查看接口返回摘要";
      content.textContent = String(error.details).slice(0, 1000);
      detail.append(summary, content);
      box.appendChild(detail);
    }
    box.hidden = false;
  }

  window.budgetConfirmationMessage = function budgetConfirmationMessage(error) {
    if (error.status !== 409 || !error.details) return "";
    try {
      const detail = JSON.parse(error.details);
      if (detail.code !== "budget_confirmation_required") return "";
      const violations = Array.isArray(detail.violations) ? detail.violations : [];
      const lines = violations.map((item) => {
        const currency = item.currency || detail.currency || "USD";
        if (item.type === "daily_budget") {
          return `${currency} 今日已花费 ${Number(item.spent_today || 0).toFixed(4)}，本次最坏约 ${Number(item.estimated_worst_case || 0).toFixed(4)}，每日预算为 ${Number(item.budget || 0).toFixed(4)}。`;
        }
        return `${currency} 本次最坏约 ${Number(item.estimated_worst_case || 0).toFixed(4)}，单任务预算为 ${Number(item.budget || 0).toFixed(4)}。`;
      });
      return lines.join("\n");
    } catch (_) {
      return "";
    }
  }

  const settingsNavButtons = $$(".settings-nav [data-settings-target]");
  const settingsPanels = $$(".settings-panel[role='tabpanel']");
  const settingsNavElement = $(".settings-nav");

  function syncSettingsNavOrientation() {
    settingsNavElement?.setAttribute(
      "aria-orientation",
      window.innerWidth <= 900 ? "horizontal" : "vertical"
    );
  }
  syncSettingsNavOrientation();
  window.addEventListener("resize", syncSettingsNavOrientation, { passive: true });

  window.showSettingsPanel = function showSettingsPanel(
    targetId,
    { focusPanel = false } = {}
  ) {
    const target = document.getElementById(targetId || "");
    if (!target || !target.matches(".settings-panel[role='tabpanel']")) return;
    const previousPanel = activeSettingsPanelId();
    if (previousPanel && previousPanel !== target.id) {
      window.clearTimeout(settingsAutoSaveTimer);
      void window.autoSaveSettings(previousPanel);
      window.setModelEditorOpen?.(false);
    }
    settingsPanels.forEach((panel) => {
      panel.hidden = panel !== target;
    });
    settingsNavButtons.forEach((button) => {
      const active = button.dataset.settingsTarget === target.id;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    });
    const activeNav = settingsNavButtons.find(
      (button) => button.dataset.settingsTarget === target.id
    );
    const nav = $(".settings-nav", $("#settingsDialog"));
    if (activeNav && nav && nav.scrollWidth > nav.clientWidth) {
      const left = activeNav.offsetLeft - (nav.clientWidth - activeNav.offsetWidth) / 2;
      window.requestAnimationFrame(() => {
        nav.scrollTo({
          left: Math.max(0, left),
          behavior: window.prefersReducedMotion?.() ? "auto" : "smooth",
        });
      });
    }
    const content = $(".settings-content", $("#settingsDialog"));
    if (content) content.scrollTop = 0;
    const saveButton = $("#saveSettingsButton");
    if (saveButton) saveButton.textContent = settingsSaveLabel(target.id);
    const testButton = $("#testConnection");
    if (testButton) {
      testButton.hidden =
        target.id !== "settingsModels" || !modelEditorIsOpen();
    }
    if (focusPanel) target.focus({ preventScroll: true });
  }

  settingsNavButtons.forEach((button) => {
    button.addEventListener("click", () => {
      showSettingsPanel(button.dataset.settingsTarget || "");
    });
  });
  $$("[data-settings-target]").forEach((button) => {
    if (button.matches(".settings-nav [role='tab']")) return;
    button.addEventListener("click", () => {
      const targetId = button.dataset.settingsTarget || "";
      showSettingsPanel(targetId);
      document.getElementById(`settingsTab${targetId.replace("settings", "")}`)?.focus();
    });
  });
  settingsNavElement.addEventListener("keydown", (event) => {
    const current = event.target.closest("[role='tab']");
    if (!current) return;
    const index = settingsNavButtons.indexOf(current);
    let nextIndex = index;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") {
      nextIndex = (index + 1) % settingsNavButtons.length;
    } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
      nextIndex = (index - 1 + settingsNavButtons.length) % settingsNavButtons.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = settingsNavButtons.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const next = settingsNavButtons[nextIndex];
    showSettingsPanel(next.dataset.settingsTarget || "");
    next.focus();
  });
  $("#maxParallelSegments")?.addEventListener("change", (event) => {
    // Keep the in-memory value live so submissions right after a change are
    // correct; persistence follows the shared auto-save flow for the panel.
    state.maxParallelSegments = clampMaxParallelSegments(
      Number(event.target.value)
    );
  });
