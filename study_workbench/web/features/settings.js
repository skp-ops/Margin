/** Settings, model configuration, and cost estimates. */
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
    $("#deleteModelButton").disabled = !model.id;
    $("#modelEditorStatus").textContent = model.id
      ? model.id === state.selectedModelId
        ? "正在编辑当前模型"
        : "正在编辑已保存模型"
      : "新模型尚未保存";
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
    let text = "默认 16K；普通文章通常无需超过 64K。";
    let danger = false;
    if (requested > modelMaximum) {
      text = "单次输出超过该模型输出上限，保存时会被阻止。";
      danger = true;
    } else if (modelMaximum > contextWindow) {
      text = "模型输出上限不能大于上下文窗口。";
      danger = true;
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
    $("#includeLegacyLibrary").checked = appConfig.include_legacy !== false;
    $("#libraryPathHint").textContent = appConfig.library_dir
      ? `当前文章库：${appConfig.library_dir}`
      : "会递归扫描所选文件夹下的精读 JSON。";
    populateModelFields(state.config);
    renderModelProfileList();
    $("#fallbackLimit").value = String(state.route.fallbackLimit);
    $("#maxModelAttempts").value = String(state.route.maxAttempts);
    $("#saveRawInputs").checked = state.route.saveRawInput;
    $("#fallbackHelp").textContent =
      `最多 1 个主模型 + ${state.route.fallbackLimit} 个备用，总尝试上限 ${state.route.maxAttempts} 次。`;
    $("#connectionResult").hidden = true;
    $("#connectionResult").textContent = "";
    $("#connectionResult").classList.remove("error");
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
      libraryPath: $("#libraryPath").value.trim(),
      includeLegacy: $("#includeLegacyLibrary").checked,
    };
  }

  window.beginNewModel = function beginNewModel() {
    state.editingModelId = "";
    populateModelFields({ ...DEFAULT_CONFIG });
    renderModelProfileList();
    $("#modelEditorStatus").textContent = "新模型尚未保存";
    $("#modelProfileName").focus();
    $("#connectionResult").hidden = true;
  }

  window.editModelProfile = function editModelProfile(modelId) {
    const model = state.models.find((item) => item.id === modelId);
    if (!model) return;
    state.editingModelId = model.id;
    populateModelFields(model);
    renderModelProfileList();
    $("#connectionResult").hidden = true;
  }

  window.reorderModel = function reorderModel(modelId, targetIndex) {
    const sourceIndex = state.models.findIndex((model) => model.id === modelId);
    if (sourceIndex < 0) return;
    const boundedTarget = Math.max(0, Math.min(state.models.length - 1, targetIndex));
    if (sourceIndex === boundedTarget) return;
    const [model] = state.models.splice(sourceIndex, 1);
    state.models.splice(boundedTarget, 0, model);
    state.models.forEach((item, index) => {
      item.fallbackPriority = index;
    });
    persistModels();
    renderModelProfileList();
    renderModelChainPreviews();
    scheduleEstimate();
    showToast("备用顺序已更新", `“${modelDisplayName(model)}”现在位于第 ${boundedTarget + 1} 位。`, "success", 2200);
  }

  window.removeModelSecrets = function removeModelSecrets(modelId) {
    const secretKey = modelSecretKey(modelId);
    safeStorageRemove(localStorage, secretKey);
    safeStorageRemove(sessionStorage, secretKey);
  }

  window.deleteEditingModel = async function deleteEditingModel() {
    if (!state.editingModelId) {
      beginNewModel();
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
    showToast("模型配置已删除", "", "success", 2400);
  }

  window.openSettings = function openSettings({ fromAnalysis = false } = {}) {
    state.reopenAnalysisAfterSettings = fromAnalysis;
    state.settingsSaveCommitted = false;
    if (fromAnalysis && $("#analysisDialog").open) closeDialog($("#analysisDialog"));
    populateSettingsForm();
    openDialog($("#settingsDialog"));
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
        <span>${escapeHTML(costs || "暂无费用记录")} · ${formatNumber(usage.today_calls || 0)} 次调用 · ${formatNumber(usage.today_tokens || 0)} tokens</span>
        <small>用量包含模型链的全部实际尝试；供应商未返回 usage 时会标注为估算。</small>`;
    } catch (_) {
      container.textContent = "暂时无法读取本机用量账本。";
    }
  }

  window.testConnection = async function testConnection() {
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

  window.saveSettings = async function saveSettings() {
    const formValues = readSettingsForm();
    const config = {
      id: state.editingModelId || createModelId(),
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
        (formValues.apiKeyStorage === "keychain"
          ? state.editingModelId || createModelId()
          : ""),
      rememberKey: false,
      fallbackPriority: state.models.findIndex((model) => model.id === state.editingModelId),
      inputPrice: formValues.inputPrice,
      outputPrice: formValues.outputPrice,
      currency: formValues.currency,
      taskBudget: formValues.taskBudget,
      dailyBudget: formValues.dailyBudget,
    };
    const hasModelInput = Boolean(
      formValues.name ||
        formValues.baseUrl ||
        formValues.apiKey ||
        formValues.model ||
        formValues.caFile
    );
    const hasCredential =
      Boolean(config.apiKey) ||
      (config.apiKeyStorage === "keychain" && Boolean(config.keychainAccount));
    if (hasModelInput && (!config.name || !config.baseUrl || !config.model || !hasCredential)) {
      setConnectionResult("新模型需要配置名称、Base URL、模型名称和可用 API Key。", true);
      return;
    }
    if (
      hasModelInput &&
      config.apiKeyStorage === "keychain" &&
      !state.appConfig?.key_storage?.keychain_available
    ) {
      setConnectionResult("当前系统不支持 macOS 钥匙串，请改用会话或不保存。", true);
      return;
    }
    if (config.maxTokens > config.modelMaxTokens) {
      setConnectionResult("单次最大输出不能超过该模型的输出上限。", true);
      return;
    }
    if (config.modelMaxTokens > config.contextWindow) {
      setConnectionResult("模型输出上限不能大于上下文窗口。", true);
      return;
    }
    if (config.maxTokens > 131072 && config.timeoutSeconds < 600) {
      setConnectionResult("超过 128K 的输出建议至少设置 600 秒超时，以免后台请求过早中断。", true);
      return;
    }
    const shouldReopenAnalysis = state.reopenAnalysisAfterSettings;
    const saveButton = $("#saveSettingsButton");
    const previousLibrary = state.appConfig?.library_dir || "";
    const previousLegacy = state.appConfig?.include_legacy !== false;
    saveButton.disabled = true;
    saveButton.textContent = "正在保存…";
    setConnectionResult("正在检查文章库并保存设置…");
    try {
      const response = await requestJSON("/api/library-settings", {
        method: "POST",
        body: JSON.stringify({
          library_dir: formValues.libraryPath,
          include_legacy: formValues.includeLegacy,
        }),
      });
      state.appConfig = { ...(state.appConfig || {}), ...(response.config || {}) };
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
        fallbackLimit: formValues.fallbackLimit,
        maxAttempts: formValues.maxAttempts,
        saveRawInput: formValues.saveRawInputs,
      };
      persistRouteSettings();
      updateApiUI();
      const libraryChanged =
        previousLibrary !== (response.settings?.library_dir || "") || previousLegacy !== formValues.includeLegacy;
      if (libraryChanged) await loadArticles();
      state.settingsSaveCommitted = true;
      closeDialog($("#settingsDialog"));
      showToast(
        "设置已保存",
        libraryChanged
          ? `文章库已切换到 ${response.settings?.library_dir || formValues.libraryPath}。`
          : hasModelInput
            ? `模型“${modelDisplayName(config)}”和工作台配置已保存。`
            : "文章库配置已保存。",
        "success"
      );
      state.reopenAnalysisAfterSettings = false;
      if (shouldReopenAnalysis) {
        window.setTimeout(openAnalysisDialog, 80);
      }
    } catch (error) {
      setConnectionResult(`保存失败：${error.message}`, true);
    } finally {
      saveButton.disabled = false;
      saveButton.textContent = "保存设置";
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
      }
    } catch (error) {
      setConnectionResult(error.message, true);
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

  window.renderAnalysisEstimate = function renderAnalysisEstimate(estimate) {
    state.analysisEstimate = estimate;
    const container = $("#analysisEstimate");
    if (!container) return;
    if (!estimate) {
      container.innerHTML = `
        <div><span>预计输入</span><strong>—</strong></div>
        <div><span>预计输出</span><strong>—</strong></div>
        <div><span>最坏费用</span><strong>—</strong></div>
        <div><span>最多调用</span><strong>—</strong></div>`;
      $("#analysisEstimateNote").textContent = "填写文章后实时估算，不代表实际账单。";
      return;
    }
    container.innerHTML = `
      <div><span>预计输入</span><strong>${formatNumber(estimate.estimated_input_tokens)}</strong></div>
      <div><span>预计输出</span><strong>${formatNumber(estimate.estimated_output_tokens_min)}–${formatNumber(estimate.estimated_output_tokens_max)}</strong></div>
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
      exercise_count: Number($("#exerciseCount").value) || 14,
      analysis_depth: state.analysisDepth || "standard",
      focus: $("#analysisFocus").value.trim(),
      fallback_limit: state.route.fallbackLimit,
      max_attempts: state.route.maxAttempts,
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
    if (!safeStorageGet(localStorage, STORAGE.analysisDepth)) {
      const recommended = state.profile?.rank?.recommended_depth;
      if (recommended) state.analysisDepth = recommended;
    }
    selectAnalysisDepth(state.analysisDepth || "standard");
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

  const settingsNavButtons = $$("[data-settings-target]");
  function setActiveSettingsNav(targetId) {
    settingsNavButtons.forEach((button) => {
      const active = button.dataset.settingsTarget === targetId;
      button.classList.toggle("is-active", active);
      if (active) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    });
  }
  settingsNavButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const target = document.getElementById(button.dataset.settingsTarget || "");
      if (!target) return;
      setActiveSettingsNav(target.id);
      target.scrollIntoView({
        block: "start",
        behavior: window.prefersReducedMotion?.() ? "auto" : "smooth",
      });
    });
  });
