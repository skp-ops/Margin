/** API access, storage, themes, typography, and sidebar geometry. */
  window.requestJSON = async function requestJSON(url, options = {}) {
    const requestOptions = {
      ...options,
      credentials: "same-origin",
      headers: {
        "X-Workbench-Client": "periodical-workbench-web",
        ...(options.headers || {}),
      },
    };
    if (requestOptions.body && !requestOptions.headers["Content-Type"]) {
      requestOptions.headers["Content-Type"] = "application/json";
    }
    let response;
    try {
      response = await fetch(url, requestOptions);
    } catch (error) {
      throw new ApiError("无法连接本地精读服务。请确认工作台仍在运行。", 0, error.message);
    }
    const contentType = response.headers.get("content-type") || "";
    let payload = null;
    if (contentType.includes("application/json")) {
      try {
        payload = await response.json();
      } catch (_) {
        payload = null;
      }
    } else {
      payload = { error: await response.text() };
    }
    if (!response.ok) {
      throw new ApiError(
        payload?.error || `请求失败（HTTP ${response.status}）。`,
        response.status,
        payload?.details || ""
      );
    }
    return payload;
  }

  window.debounce = (callback, delay = 150) => {
    let timer = null;
    return (...args) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => callback(...args), delay);
    };
  };

  window.prefersReducedMotion = () =>
    state.motion === "reduced" ||
    Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  window.activeThemeTransition = null;

  window.postActivity = function postActivity(payload) {
    if (!payload || typeof payload !== "object") return;
    queueLearningActivity(payload);
    requestJSON("/api/stats/activity", {
      method: "POST",
      body: JSON.stringify(payload),
    }).catch(() => {});
  }

  window.postRankEvidence = function postRankEvidence(payload) {
    if (!payload || typeof payload !== "object") return;
    requestJSON("/api/rank/evidence", {
      method: "POST",
      body: JSON.stringify(payload),
    }).catch(() => {});
  }

  window.depthLabel = function depthLabel(depth) {
    const labels = { basic: "基础", standard: "标准", advanced: "高阶" };
    return labels[depth] || depth || "标准";
  }

  window.safeStorageGet = function safeStorageGet(storage, key) {
    try {
      return storage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  window.safeStorageSet = function safeStorageSet(storage, key, value) {
    try {
      storage.setItem(key, value);
      return true;
    } catch (_) {
      return false;
    }
  }

  window.safeStorageRemove = function safeStorageRemove(storage, key) {
    try {
      storage.removeItem(key);
    } catch (_) {
      // Browser privacy settings can disable storage; the in-memory config still works.
    }
  }

  window.applyFontSize = function applyFontSize(size, { persist = true } = {}) {
    const allowed = new Set(["normal", "large", "xlarge"]);
    state.fontSize = allowed.has(size) ? size : "normal";
    document.documentElement.dataset.fontSize = state.fontSize;
    if ($("#fontSizeSelect")) $("#fontSizeSelect").value = state.fontSize;
    if (persist) safeStorageSet(localStorage, STORAGE.fontSize, state.fontSize);
    applyFrameFontSize();
  }

  window.loadFontSize = function loadFontSize() {
    const stored = safeStorageGet(localStorage, STORAGE.fontSize) || "large";
    applyFontSize(stored, { persist: false });
  }

  window.applyMotionPreference = function applyMotionPreference(value, { persist = true } = {}) {
    const allowed = new Set(["system", "reduced"]);
    state.motion = allowed.has(value) ? value : "system";
    document.documentElement.dataset.motion = state.motion;
    if ($("#motionPreference")) $("#motionPreference").value = state.motion;
    if (persist) safeStorageSet(localStorage, STORAGE.motion, state.motion);
  }

  window.loadMotionPreference = function loadMotionPreference() {
    const stored = safeStorageGet(localStorage, STORAGE.motion);
    applyMotionPreference(stored === "reduced" ? "reduced" : "system", { persist: false });
  }

  window.applyTheme = function applyTheme(themeId, { persist = true, announce = false } = {}) {
    const key = Object.prototype.hasOwnProperty.call(THEMES, themeId) ? themeId : "paper";
    const theme = THEMES[key];
    state.theme = key;
    if (persist) safeStorageSet(localStorage, STORAGE.theme, key);
    const commit = () => {
      document.documentElement.dataset.theme = key;
      document.documentElement.style.colorScheme = theme.scheme;
      const themeColor = $('meta[name="theme-color"]');
      if (themeColor) themeColor.setAttribute("content", theme.browserColor);
      $$('input[name="workbenchTheme"]').forEach((input) => {
        input.checked = input.value === key;
      });
      const status = $("#themeStatus");
      if (status) status.textContent = announce ? `${theme.label}主题已启用。` : "";
      applyThemeToStudyFrame();
    };
    if (
      announce &&
      !prefersReducedMotion() &&
      typeof document.startViewTransition === "function"
    ) {
      activeThemeTransition?.skipTransition?.();
      const transition = document.startViewTransition(commit);
      activeThemeTransition = transition;
      transition.finished.catch(() => {}).finally(() => {
        if (activeThemeTransition === transition) activeThemeTransition = null;
      });
      return;
    }
    commit();
  }

  window.loadTheme = function loadTheme() {
    const stored = safeStorageGet(localStorage, STORAGE.theme);
    applyTheme(stored || "paper", { persist: false });
  }

  window.applyThemeToStudyFrame = function applyThemeToStudyFrame() {
    const frame = $("#studyFrame");
    if (!frame) return;
    try {
      const root = frame.contentDocument?.documentElement;
      if (!root) return;
      const theme = THEMES[state.theme] || THEMES.paper;
      root.dataset.workbenchTheme = state.theme;
      root.style.colorScheme = theme.scheme;
      Object.entries(theme.studyTokens).forEach(([property, value]) => {
        root.style.setProperty(property, value);
      });
      const doc = frame.contentDocument;
      let bridge = doc.getElementById("workbench-theme-bridge");
      if (!bridge) {
        bridge = doc.createElement("style");
        bridge.id = "workbench-theme-bridge";
        (doc.head || root).append(bridge);
      }
      bridge.textContent = `
        body {
          background: linear-gradient(var(--workbench-grid-line) 1px, transparent 1px), var(--paper);
          background-size: 100% 28px;
          color: var(--ink);
        }
        .topbar {
          border-bottom-color: var(--line);
          background: var(--workbench-topbar);
        }
        .brand-mark,
        .main-tab.active,
        .btn-primary,
        .filter-pill.active {
          border-color: var(--workbench-action);
          background: var(--workbench-action);
          color: var(--workbench-on-action);
        }
        .main-tab span {
          background: color-mix(in srgb, var(--workbench-on-action) 15%, transparent);
        }
        .btn-primary:hover {
          background: var(--workbench-action-hover);
        }
        .filter-pill {
          background: var(--surface);
        }
        .analysis-body {
          background: var(--surface);
        }
        .collins-block {
          border-color: color-mix(in srgb, var(--gold) 38%, var(--line));
          background: var(--gold-soft);
          color: var(--ink-soft);
        }
        :is(
          .option-button,
          .exercise-input,
          .confidence-row button,
          .dictionary-form input,
          .dict-actions button
        ) {
          background: var(--surface-raised);
          color: var(--ink);
        }
        .dictionary-form button {
          background: var(--workbench-action);
          color: var(--workbench-on-action);
        }
        .dictionary-mode-card.is-external {
          border-color: color-mix(in srgb, var(--gold) 38%, var(--line));
          background: var(--gold-soft);
        }
        .exercise-input::placeholder,
        .dictionary-form input::placeholder {
          color: var(--muted);
        }
      `;
    } catch (_) {
      // The iframe is briefly cross-document during navigation; onload applies it again.
    }
  }

  window.sidebarWidthBounds = function sidebarWidthBounds() {
    return {
      min: 276,
      max: Math.max(360, Math.min(580, window.innerWidth * 0.48)),
    };
  }

  window.sidebarSplitBounds = function sidebarSplitBounds() {
    const sidebar = $("#librarySidebar");
    const footer = $(".library-footer", sidebar);
    const splitter = $("#sidebarRecentResize");
    if (!sidebar || !footer || !splitter) return { min: 120, max: 480 };
    const style = getComputedStyle(sidebar);
    const paddingTop = Number.parseFloat(style.paddingTop) || 0;
    const paddingBottom = Number.parseFloat(style.paddingBottom) || 0;
    const available = Math.max(
      0,
      sidebar.getBoundingClientRect().height -
        paddingTop -
        paddingBottom -
        footer.getBoundingClientRect().height -
        splitter.getBoundingClientRect().height
    );
    const min = Math.min(140, Math.max(72, available * 0.28));
    const upperMin = Math.min(260, Math.max(140, available * 0.34));
    return {
      min: Math.round(min),
      max: Math.round(Math.max(min, available - upperMin)),
    };
  }

  window.syncSidebarControls = function syncSidebarControls() {
    const isMobile = window.innerWidth <= 820;
    const collapsed = Boolean(state.sidebarLayout.collapsed);
    const expanded = isMobile
      ? document.body.classList.contains("sidebar-open")
      : !collapsed;
    const openButton = $("#openSidebar");
    const collapseButton = $("#collapseSidebar");
    if (openButton) {
      openButton.setAttribute("aria-expanded", String(expanded));
      openButton.setAttribute("aria-label", isMobile ? "打开文章库" : "展开文章库");
    }
    if (collapseButton) {
      collapseButton.setAttribute("aria-expanded", String(!collapsed));
    }
  }

  window.applySidebarLayout = function applySidebarLayout(
    { width, recentHeight, collapsed } = {},
    { persist = false } = {}
  ) {
    const widthBounds = sidebarWidthBounds();
    const nextWidth = Math.max(
      widthBounds.min,
      Math.min(widthBounds.max, Number(width) || 380)
    );
    const nextCollapsed =
      typeof collapsed === "boolean"
        ? collapsed
        : Boolean(state.sidebarLayout.collapsed);
    const splitBounds = sidebarSplitBounds();
    const nextRecentHeight = Math.max(
      splitBounds.min,
      Math.min(
        splitBounds.max,
        Number(recentHeight) || Number(state.sidebarLayout.recentHeight) || 220
      )
    );
    state.sidebarLayout = {
      width: Math.round(nextWidth),
      recentHeight: Math.round(nextRecentHeight),
      collapsed: nextCollapsed,
    };
    document.documentElement.style.setProperty(
      "--sidebar-width",
      `${state.sidebarLayout.width}px`
    );
    document.documentElement.style.setProperty(
      "--sidebar-recent-height",
      `${state.sidebarLayout.recentHeight}px`
    );
    document.body.classList.toggle(
      "sidebar-collapsed",
      nextCollapsed && window.innerWidth > 820
    );
    const widthHandle = $("#sidebarWidthResize");
    if (widthHandle) {
      widthHandle.setAttribute("aria-valuemin", String(widthBounds.min));
      widthHandle.setAttribute("aria-valuemax", String(widthBounds.max));
      widthHandle.setAttribute("aria-valuenow", String(state.sidebarLayout.width));
      widthHandle.setAttribute("aria-valuetext", `${state.sidebarLayout.width} 像素`);
      widthHandle.tabIndex = nextCollapsed ? -1 : 0;
    }
    const recentHandle = $("#sidebarRecentResize");
    if (recentHandle) {
      recentHandle.setAttribute("aria-valuemin", String(splitBounds.min));
      recentHandle.setAttribute("aria-valuemax", String(splitBounds.max));
      recentHandle.setAttribute("aria-valuenow", String(state.sidebarLayout.recentHeight));
      recentHandle.setAttribute(
        "aria-valuetext",
        `最近文章区域 ${state.sidebarLayout.recentHeight} 像素`
      );
      recentHandle.tabIndex = nextCollapsed && window.innerWidth > 820 ? -1 : 0;
    }
    syncSidebarControls();
    if (persist) {
      safeStorageSet(localStorage, STORAGE.sidebarLayout, JSON.stringify(state.sidebarLayout));
      const status = $("#sidebarResizeStatus");
      if (status) status.textContent = `文章库宽度 ${state.sidebarLayout.width} 像素。`;
    }
  }

  window.loadSidebarLayout = function loadSidebarLayout() {
    let stored = {};
    try {
      stored = JSON.parse(safeStorageGet(localStorage, STORAGE.sidebarLayout) || "{}");
    } catch (_) {
      stored = {};
    }
    applySidebarLayout(
      {
        width: Number(stored.width) || 380,
        recentHeight: Number(stored.recentHeight) || 220,
        collapsed: Boolean(stored.collapsed),
      },
      { persist: false }
    );
  }

  window.bindSidebarResizers = function bindSidebarResizers() {
    const widthHandle = $("#sidebarWidthResize");
    const recentHandle = $("#sidebarRecentResize");
    if (!widthHandle || !recentHandle) return;

    const bindDrag = (
      handle,
      bodyClass,
      axis,
      buildLayout,
      { desktopOnly = false } = {}
    ) => {
      handle.addEventListener("pointerdown", (event) => {
        if (desktopOnly && window.innerWidth <= 820) return;
        if (state.sidebarLayout.collapsed && window.innerWidth > 820) return;
        if (event.button !== undefined && event.button !== 0) return;
        event.preventDefault();
        const startPointer = axis === "x" ? event.clientX : event.clientY;
        const startLayout = {
          width: state.sidebarLayout.width,
          recentHeight: state.sidebarLayout.recentHeight,
          collapsed: false,
        };
        let pendingLayout = startLayout;
        let frame = 0;
        let finished = false;
        document.body.classList.add(bodyClass);
        handle.setPointerCapture?.(event.pointerId);

        const flush = () => {
          frame = 0;
          if (!finished) applySidebarLayout(pendingLayout);
        };
        const move = (moveEvent) => {
          pendingLayout = buildLayout(moveEvent, startLayout, startPointer);
          if (!frame) frame = window.requestAnimationFrame(flush);
        };
        const cleanup = () => {
          if (finished) return;
          finished = true;
          if (frame) window.cancelAnimationFrame(frame);
          window.removeEventListener("pointermove", move);
          window.removeEventListener("pointerup", finish);
          window.removeEventListener("pointercancel", finish);
          window.removeEventListener("keydown", cancel);
          document.body.classList.remove(bodyClass);
          try {
            handle.releasePointerCapture?.(event.pointerId);
          } catch (_) {
            // Pointer capture may already be released by the browser.
          }
        };
        const finish = () => {
          if (finished) return;
          applySidebarLayout(pendingLayout);
          cleanup();
          applySidebarLayout(pendingLayout, { persist: true });
        };
        const cancel = (keyEvent) => {
          if (keyEvent.key !== "Escape") return;
          keyEvent.preventDefault();
          if (frame) window.cancelAnimationFrame(frame);
          frame = 0;
          applySidebarLayout(startLayout);
          cleanup();
          applySidebarLayout(startLayout, { persist: true });
        };

        window.addEventListener("pointermove", move, { passive: true });
        window.addEventListener("pointerup", finish);
        window.addEventListener("pointercancel", finish);
        window.addEventListener("keydown", cancel);
        flush();
      });
    };

    bindDrag(widthHandle, "sidebar-width-resizing", "x", (event, startLayout, startPointer) => ({
      width: startLayout.width + event.clientX - startPointer,
      recentHeight: startLayout.recentHeight,
      collapsed: false,
    }), { desktopOnly: true });

    bindDrag(
      recentHandle,
      "sidebar-recent-resizing",
      "y",
      (event, startLayout, startPointer) => ({
        width: startLayout.width,
        recentHeight: startLayout.recentHeight + startPointer - event.clientY,
        collapsed: false,
      })
    );

    widthHandle.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const bounds = sidebarWidthBounds();
      applySidebarLayout(
        {
          width:
            event.key === "Home"
              ? 380
              : event.key === "End"
                ? bounds.max
                : state.sidebarLayout.width + (event.key === "ArrowRight" ? 24 : -24),
          recentHeight: state.sidebarLayout.recentHeight,
          collapsed: false,
        },
        { persist: true }
      );
    });
    widthHandle.addEventListener("dblclick", () => {
      applySidebarLayout(
        {
          width: 380,
          recentHeight: state.sidebarLayout.recentHeight,
          collapsed: false,
        },
        { persist: true }
      );
    });
    recentHandle.addEventListener("keydown", (event) => {
      if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const bounds = sidebarSplitBounds();
      applySidebarLayout(
        {
          width: state.sidebarLayout.width,
          recentHeight:
            event.key === "Home"
              ? 220
              : event.key === "End"
                ? bounds.max
                : state.sidebarLayout.recentHeight +
                  (event.key === "ArrowUp" ? 24 : -24),
          collapsed: false,
        },
        { persist: true }
      );
    });
    recentHandle.addEventListener("dblclick", () => {
      applySidebarLayout(
        {
          width: state.sidebarLayout.width,
          recentHeight: 220,
          collapsed: false,
        },
        { persist: true }
      );
    });
  }

  window.applyFrameFontSize = function applyFrameFontSize() {
    const frame = $("#studyFrame");
    const doc = frame?.contentDocument;
    if (!doc?.head) return;
    const zoom = state.fontSize === "xlarge" ? 1.14 : state.fontSize === "large" ? 1.07 : 1;
    let style = doc.getElementById("workbench-font-size-style");
    if (!style) {
      style = doc.createElement("style");
      style.id = "workbench-font-size-style";
      doc.head.appendChild(style);
    }
    style.textContent = zoom === 1 ? "" : `body { zoom: ${zoom}; }`;
  }
