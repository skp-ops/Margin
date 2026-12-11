/** Learning map knowledge library: vocabulary, patterns, QA, and annotations. */
  const LEARNING_LIBRARY_TABS = [
    "vocabulary",
    "patterns",
    "conversations",
    "annotations",
  ];

  function setRovingTabState(buttons, activeButton) {
    buttons.forEach((button) => {
      const active = button === activeButton;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    });
  }

  window.setLearningMapSurface = function setLearningMapSurface(
    surface,
    { announce = false, focus = false } = {}
  ) {
    const next = surface === "library" ? "library" : "overview";
    state.learningCenter.surface = next;
    const tabs = $$("[data-learning-surface]");
    const activeTab = tabs.find((button) => button.dataset.learningSurface === next);
    setRovingTabState(tabs, activeTab);
    for (const panel of $$("[data-learning-surface-panel]")) {
      panel.hidden = panel.dataset.learningSurfacePanel !== next;
    }
    $("#learningOverviewPanel").hidden = next !== "overview";
    $("#learningLibraryPanel").hidden = next !== "library";
    if (focus && activeTab) activeTab.focus();
    if (announce) {
      $("#learningSurfaceStatus").textContent =
        next === "library" ? "已打开知识库" : "已打开学习全貌";
    }
  };

  window.setLearningLibraryTab = function setLearningLibraryTab(
    tab,
    { announce = false, focus = false } = {}
  ) {
    const next = LEARNING_LIBRARY_TABS.includes(tab) ? tab : "vocabulary";
    state.learningCenter.libraryTab = next;
    const tabs = $$("[data-learning-library-tab]");
    const activeTab = tabs.find(
      (button) => button.dataset.learningLibraryTab === next
    );
    setRovingTabState(tabs, activeTab);
    for (const panel of $$("[data-learning-library-panel]")) {
      panel.hidden = panel.dataset.learningLibraryPanel !== next;
    }
    if (focus && activeTab) activeTab.focus();
    if (announce) {
      const label = activeTab?.textContent?.trim().split(/\s+/)[0] || "知识库";
      $("#learningSurfaceStatus").textContent = `已打开${label}`;
    }
  };

  function bindLearningMapTabs() {
    const surfaceTabs = $$("[data-learning-surface]");
    surfaceTabs.forEach((button) => {
      button.addEventListener("click", () => {
        window.setLearningMapSurface(button.dataset.learningSurface, {
          announce: true,
        });
      });
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const index = surfaceTabs.indexOf(button);
        const nextIndex =
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? surfaceTabs.length - 1
              : (index + (event.key === "ArrowRight" ? 1 : -1) + surfaceTabs.length) %
                surfaceTabs.length;
        const next = surfaceTabs[nextIndex];
        window.setLearningMapSurface(next.dataset.learningSurface, {
          announce: true,
          focus: true,
        });
      });
    });

    const libraryTabs = $$("[data-learning-library-tab]");
    libraryTabs.forEach((button) => {
      button.addEventListener("click", () => {
        window.setLearningLibraryTab(button.dataset.learningLibraryTab, {
          announce: true,
        });
      });
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const index = libraryTabs.indexOf(button);
        const nextIndex =
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? libraryTabs.length - 1
              : (index + (event.key === "ArrowRight" ? 1 : -1) + libraryTabs.length) %
                libraryTabs.length;
        const next = libraryTabs[nextIndex];
        window.setLearningLibraryTab(next.dataset.learningLibraryTab, {
          announce: true,
          focus: true,
        });
      });
    });
  }

  function updateLearningLibraryCounts() {
    const center = state.learningCenter;
    const counts = {
      vocabulary: Array.isArray(center.notebookItems) ? center.notebookItems.length : 0,
      patterns: Array.isArray(center.patterns) ? center.patterns.length : 0,
      conversations: Math.max(0, Number(center.conversationTotal) || 0),
      annotations: Math.max(0, Number(center.annotationTotal) || 0),
    };
    const labels = {
      vocabulary: "#learningVocabCount",
      patterns: "#learningPatternCount",
      conversations: "#learningConversationCount",
      annotations: "#learningAnnotationCount",
    };
    for (const [key, selector] of Object.entries(labels)) {
      const element = $(selector);
      if (element) element.textContent = String(counts[key]);
    }
    const total = $("#learningLibraryTotal");
    if (total) {
      total.textContent = String(
        counts.vocabulary + counts.patterns + counts.conversations + counts.annotations
      );
    }
  }

  const STATS_LAYOUT_KEY = "periodical_workbench_stats_layout_v1";
  const STATS_GAP = 10;
  const STATS_MIN_SPAN = 3;
  const STATS_MIN_WIDTH = 280;
  const STATS_MIN_HEIGHT = 128;
  const STATS_DRAG_THRESHOLD = 5;
  const STATS_SNAP_DISTANCE = 8;
  const STATS_FEED_PAGE_SIZE = 12;
  const STATS_DEFAULT_ORDER = [
    "overview",
    "level",
    "achievements",
    "retest",
    "weekly",
    "trend",
    "accuracy",
    "practice",
    "completion",
    "highFrequency",
    "writing",
    "mastered",
    "mistakes",
    "vocabulary",
    "patterns",
    "qa",
    "annotations",
  ];
  const STATS_DEFAULT_SPANS = {
    overview: 12,
    level: 4,
    achievements: 4,
    retest: 4,
    weekly: 6,
    trend: 6,
    accuracy: 3,
    practice: 3,
    completion: 3,
    highFrequency: 3,
    writing: 4,
    mastered: 4,
    mistakes: 4,
    vocabulary: 12,
    patterns: 6,
    qa: 6,
    annotations: 12,
  };
  const STATS_V3_DEFAULT_SPANS = {
    overview: 12,
    level: 4,
    achievements: 4,
    retest: 4,
    weekly: 8,
    trend: 8,
    accuracy: 4,
    practice: 4,
    completion: 4,
    highFrequency: 4,
    writing: 4,
    mastered: 4,
    mistakes: 4,
    vocabulary: 12,
    patterns: 6,
    qa: 6,
    annotations: 12,
  };
  const STATS_PREVIOUS_DEFAULT_SPANS = {
    overview: 12,
    level: 6,
    achievements: 6,
    retest: 6,
    weekly: 12,
    trend: 12,
    accuracy: 6,
    practice: 6,
    completion: 6,
    highFrequency: 6,
    writing: 6,
    mastered: 6,
    mistakes: 6,
    vocabulary: 12,
    patterns: 12,
    qa: 12,
    annotations: 12,
  };
  const LEGACY_SIZE_SPANS = { sm: 4, md: 6, lg: 12 };
  let statsLayoutFrame = 0;
  let statsLayoutRunning = false;
  let statsResizeObserver = null;
  let statsUndoSnapshot = null;
  let statsActivePointer = null;
  let statsResizeFrame = 0;

  function statsLayout() {
    return state.statsLayout;
  }

  function clampStatsSpan(value, fallback = 6) {
    const numeric = Math.round(Number(value) || fallback);
    return Math.max(STATS_MIN_SPAN, Math.min(12, numeric));
  }

  function defaultStatsLayout() {
    return {
      order: [...STATS_DEFAULT_ORDER],
      spans: { ...STATS_DEFAULT_SPANS },
      collapsed: {},
      filter: "all",
      mode: "smart",
      snap: true,
      positions: {},
      z: {},
    };
  }

  function readStoredStatsLayout() {
    try {
      const raw = localStorage.getItem(STATS_LAYOUT_KEY);
      const parsed = raw ? JSON.parse(raw) : null;
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function persistStatsLayout() {
    const layout = statsLayout();
    try {
      localStorage.setItem(
        STATS_LAYOUT_KEY,
        JSON.stringify({
          version: 4,
          order: layout.order,
          spans: layout.spans,
          collapsed: layout.collapsed,
          filter: layout.filter,
          mode: layout.mode,
          snap: layout.snap,
          positions: layout.positions,
          z: layout.z,
        })
      );
    } catch (_) {}
  }

  function migrateStoredStatsLayout(stored) {
    if (!stored || typeof stored !== "object") return stored;
    const rename = (map) => {
      if (!map || typeof map !== "object" || !("rank" in map)) return map;
      const next = { ...map };
      if (!("level" in next)) next.level = next.rank;
      delete next.rank;
      return next;
    };
    return {
      ...stored,
      order: Array.isArray(stored.order)
        ? stored.order.map((id) => (id === "rank" ? "level" : id))
        : stored.order,
      spans: rename(stored.spans),
      sizes: rename(stored.sizes),
      collapsed: rename(stored.collapsed),
      positions: rename(stored.positions),
      z: rename(stored.z),
    };
  }

  function previousStatsDefaultSpans(storedVersion) {
    return Number(storedVersion) < 3
      ? STATS_PREVIOUS_DEFAULT_SPANS
      : STATS_V3_DEFAULT_SPANS;
  }

  function mergeStatsLayout(stored) {
    const merged = defaultStatsLayout();
    if (!stored) return merged;
    stored = migrateStoredStatsLayout(stored);
    const known = new Set(STATS_DEFAULT_ORDER);
    const order = Array.isArray(stored.order)
      ? stored.order.filter((id) => known.has(id))
      : [];
    for (const id of STATS_DEFAULT_ORDER) {
      if (!order.includes(id)) order.push(id);
    }
    merged.order = order;
    const storedVersion = Number(stored.version || 1);
    const previousDefaults = previousStatsDefaultSpans(storedVersion);
    for (const id of STATS_DEFAULT_ORDER) {
      const legacy =
        LEGACY_SIZE_SPANS[stored.sizes?.[id]] || STATS_DEFAULT_SPANS[id];
      const storedSpan = stored.spans?.[id];
      const wasPreviousDefault =
        storedVersion < 4 &&
        storedSpan !== undefined &&
        storedSpan === previousDefaults[id];
      merged.spans[id] = clampStatsSpan(
        wasPreviousDefault
          ? STATS_DEFAULT_SPANS[id]
          : storedSpan ?? legacy,
        STATS_DEFAULT_SPANS[id]
      );
      if (stored.collapsed?.[id]) merged.collapsed[id] = true;
      const position = stored.positions?.[id];
      if (position && typeof position === "object") {
        merged.positions[id] = {
          x: Math.max(0, Number(position.x) || 0),
          y: Math.max(0, Number(position.y) || 0),
          w: Math.max(STATS_MIN_WIDTH, Number(position.w) || 0),
          h: Math.max(STATS_MIN_HEIGHT, Number(position.h) || 0),
        };
      }
      if (Number.isFinite(Number(stored.z?.[id]))) {
        merged.z[id] = Math.max(1, Math.round(Number(stored.z[id])));
      }
    }
    merged.filter = ["all", "progress", "assets", "insights", "test"].includes(
      stored.filter
    )
      ? stored.filter
      : "all";
    merged.mode = stored.mode === "free" ? "free" : "smart";
    merged.snap = stored.snap !== false;
    return merged;
  }

  function decorateStatsCard(card) {
    const tools = card.querySelector(".stats-card-tools");
    if (!tools || tools.dataset.ready === "true") return;
    tools.dataset.ready = "true";
    tools.innerHTML = `
      <button type="button" data-stats-move="-1" title="前移卡片" aria-label="前移卡片">←</button>
      <button type="button" data-stats-move="1" title="后移卡片" aria-label="后移卡片">→</button>
      <button type="button" data-stats-size title="恢复推荐宽度与高度" aria-label="恢复推荐宽度与高度">
        <svg aria-hidden="true"><use href="#i-expand"/></svg>
      </button>
      <button type="button" data-stats-collapse title="折叠或展开卡片" aria-label="折叠卡片" aria-expanded="true">−</button>`;
    if (!card.querySelector("[data-stats-resize]")) {
      card.insertAdjacentHTML(
        "beforeend",
        '<button class="stats-resize-handle" type="button" data-stats-resize aria-label="调整卡片尺寸" title="拖动调整尺寸；方向键移动，Alt + 方向键缩放"></button>'
      );
    }
    const handle = card.querySelector(".stats-drag-handle");
    if (handle) {
      handle.dataset.statsDrag = "";
      handle.draggable = false;
      handle.title = "拖动调整位置或顺序；方向键可微调";
      handle.setAttribute(
        "aria-keyshortcuts",
        "ArrowUp ArrowDown ArrowLeft ArrowRight"
      );
    }
    const resizeHandle = card.querySelector("[data-stats-resize]");
    if (resizeHandle) {
      resizeHandle.setAttribute(
        "aria-keyshortcuts",
        "ArrowUp ArrowDown ArrowLeft ArrowRight"
      );
    }
  }

  function syncStatsCard(card) {
    const layout = statsLayout();
    const id = card.dataset.statsCard;
    const span = clampStatsSpan(
      layout.spans[id],
      STATS_DEFAULT_SPANS[id] || 6
    );
    layout.spans[id] = span;
    card.dataset.span = String(span);
    const collapsed = Boolean(layout.collapsed[id]);
    card.classList.toggle("is-collapsed", collapsed);
    const sizeButton = card.querySelector("[data-stats-size]");
    if (sizeButton) {
      sizeButton.title = `当前宽度 ${span}/12 列，点击恢复推荐尺寸`;
    }
    const collapseButton = card.querySelector("[data-stats-collapse]");
    if (collapseButton) {
      collapseButton.textContent = collapsed ? "+" : "−";
      collapseButton.setAttribute("aria-expanded", String(!collapsed));
      collapseButton.setAttribute("aria-label", collapsed ? "展开卡片" : "折叠卡片");
    }
    const resizeButton = card.querySelector("[data-stats-resize]");
    if (resizeButton) {
      resizeButton.setAttribute(
        "aria-label",
        statsLayout().mode === "free"
          ? "自由调整卡片宽高"
          : "拖动调整卡片宽度"
      );
    }
  }

  function syncStatsLayoutToolbar() {
    const layout = statsLayout();
    const grid = $("#statsGrid");
    const compact = (grid?.clientWidth || window.innerWidth) < 860;
    $$("[data-stats-layout-mode]").forEach((button) => {
      const active = button.dataset.statsLayoutMode === layout.mode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
      button.disabled = compact;
      button.title = compact ? "窄屏会自动使用单列智能排布" : "";
    });
    const snapButton = $("[data-stats-snap]");
    if (snapButton) {
      snapButton.classList.toggle("active", layout.snap);
      snapButton.setAttribute("aria-pressed", String(layout.snap));
      snapButton.disabled = layout.mode !== "free" || compact;
      snapButton.textContent = layout.snap ? "吸附中" : "自由移动";
      snapButton.title =
        layout.mode === "free"
          ? layout.snap
            ? "已开启边缘与网格吸附"
            : "已关闭吸附，可像素级移动"
          : "切换到自由贴纸后可调整吸附";
    }
    if (grid) grid.dataset.layoutMode = layout.mode;
  }

  function announceStatsLayout(message) {
    const status = $("#statsLayoutStatus");
    if (status) status.textContent = message;
  }

  function observeStatsCard(card) {
    if (!window.ResizeObserver) return;
    if (!statsResizeObserver) {
      statsResizeObserver = new ResizeObserver(() => scheduleStatsGridLayout());
    }
    if (card.dataset.statsObserved === "true") return;
    card.dataset.statsObserved = "true";
    statsResizeObserver.observe(card);
  }

  function scheduleStatsGridLayout() {
    if (statsLayoutFrame) return;
    statsLayoutFrame = window.requestAnimationFrame(() => {
      statsLayoutFrame = 0;
      layoutStatsGrid({ preserveScroll: true });
    });
  }

  function statsGridIsCompact(width) {
    return width < 860;
  }

  function layoutSmartStatsGrid(grid, width) {
    const columns = statsGridIsCompact(width) ? 1 : 12;
    const columnWidth = (width - STATS_GAP * (columns - 1)) / columns;
    const heights = new Array(columns).fill(0);
    const cards = $$("#statsGrid .stats-card").filter(
      (card) => !card.classList.contains("is-filtered-out")
    );
    cards.forEach((card, index) => {
      const id = card.dataset.statsCard;
      const span =
        columns === 1
          ? 1
          : Math.max(
              STATS_MIN_SPAN,
              Math.min(columns, Math.round(statsLayout().spans[id] || 6))
            );
      let bestStart = 0;
      let bestY = Infinity;
      const lastStart = columns - span;
      for (let start = 0; start <= lastStart; start += 1) {
        let y = 0;
        for (let offset = 0; offset < span; offset += 1) {
          y = Math.max(y, heights[start + offset]);
        }
        if (y < bestY - 0.5) {
          bestY = y;
          bestStart = start;
        }
      }
      const cardWidth = columnWidth * span + STATS_GAP * (span - 1);
      card.style.width = `${Math.max(0, cardWidth)}px`;
      card.style.height = "";
      card.style.zIndex = String(index + 1);
      const height = card.getBoundingClientRect().height;
      const x = bestStart * (columnWidth + STATS_GAP);
      card.style.transform = `translate3d(${x}px, ${bestY}px, 0)`;
      card.dataset.layoutX = String(x);
      card.dataset.layoutY = String(bestY);
      card.dataset.layoutW = String(cardWidth);
      card.dataset.layoutH = String(height);
      for (let offset = 0; offset < span; offset += 1) {
        heights[bestStart + offset] = bestY + height + STATS_GAP;
      }
    });
    const totalHeight = Math.max(200, Math.max(0, ...heights) - STATS_GAP);
    grid.style.height = `${totalHeight}px`;
  }

  function recommendedStatsCardWidth(id, gridWidth) {
    const columnWidth = (gridWidth - STATS_GAP * 11) / 12;
    const span = clampStatsSpan(
      statsLayout().spans[id],
      STATS_DEFAULT_SPANS[id] || 6
    );
    return Math.max(
      STATS_MIN_WIDTH,
      Math.min(
        gridWidth,
        columnWidth * span + STATS_GAP * (span - 1)
      )
    );
  }

  function ensureStatsFreePositions(cards, width) {
    const layout = statsLayout();
    let nextY = 0;
    cards.forEach((card) => {
      const id = card.dataset.statsCard;
      if (layout.positions[id]) {
        nextY = Math.max(
          nextY,
          layout.positions[id].y + layout.positions[id].h + STATS_GAP
        );
      }
    });
    cards.forEach((card, index) => {
      const id = card.dataset.statsCard;
      if (layout.positions[id]) return;
      const fallbackWidth = Math.min(
        width,
        Number(card.dataset.layoutW) ||
          recommendedStatsCardWidth(id, width)
      );
      const fallbackHeight = Math.max(
        STATS_MIN_HEIGHT,
        Number(card.dataset.layoutH) || 220
      );
      const fallbackX = Math.min(
        Math.max(0, Number(card.dataset.layoutX) || 0),
        Math.max(0, width - fallbackWidth)
      );
      const fallbackY =
        Number(card.dataset.layoutY) >= 0
          ? Number(card.dataset.layoutY)
          : nextY;
      layout.positions[id] = {
        x: fallbackX,
        y: fallbackY,
        w: fallbackWidth,
        h: fallbackHeight,
      };
      layout.z[id] = Math.max(1, Number(layout.z[id]) || index + 1);
    });
  }

  function layoutFreeStatsGrid(grid, width) {
    const cards = $$("#statsGrid .stats-card").filter(
      (card) => !card.classList.contains("is-filtered-out")
    );
    ensureStatsFreePositions(cards, width);
    const layout = statsLayout();
    let bottom = 520;
    cards.forEach((card, index) => {
      const id = card.dataset.statsCard;
      const position = layout.positions[id];
      const cardWidth = Math.max(
        Math.min(STATS_MIN_WIDTH, width),
        Math.min(width, Number(position.w) || recommendedStatsCardWidth(id, width))
      );
      position.w = cardWidth;
      position.x = Math.max(0, Math.min(width - cardWidth, Number(position.x) || 0));
      position.y = Math.max(0, Number(position.y) || 0);
      card.style.width = `${cardWidth}px`;
      card.style.height = layout.collapsed[id] ? "" : `${Math.max(STATS_MIN_HEIGHT, Number(position.h) || STATS_MIN_HEIGHT)}px`;
      const measuredHeight = card.getBoundingClientRect().height;
      if (!layout.collapsed[id]) {
        position.h = Math.max(STATS_MIN_HEIGHT, Number(position.h) || measuredHeight);
      }
      const z = Math.max(1, Number(layout.z[id]) || index + 1);
      layout.z[id] = z;
      card.style.zIndex = String(z);
      card.style.transform = `translate3d(${position.x}px, ${position.y}px, 0)`;
      card.dataset.layoutX = String(position.x);
      card.dataset.layoutY = String(position.y);
      card.dataset.layoutW = String(cardWidth);
      card.dataset.layoutH = String(measuredHeight);
      bottom = Math.max(bottom, position.y + measuredHeight + 24);
    });
    grid.style.height = `${bottom}px`;
  }

  function layoutStatsGrid({ preserveScroll = true } = {}) {
    const grid = $("#statsGrid");
    if (!grid || statsLayoutRunning) return;
    const scroller = $("#learningView");
    const scrollTop = preserveScroll ? scroller?.scrollTop || 0 : 0;
    statsLayoutRunning = true;
    try {
      const width = grid.clientWidth;
      if (!width) {
        grid.classList.remove("is-ready");
        return;
      }
      const free =
        statsLayout().mode === "free" && !statsGridIsCompact(width);
      grid.classList.toggle("is-free", free);
      $$("#statsGrid .stats-card").forEach((card) => {
        card.classList.toggle("is-free-sized", free);
      });
      if (free) {
        layoutFreeStatsGrid(grid, width);
      } else {
        layoutSmartStatsGrid(grid, width);
      }
      syncStatsLayoutToolbar();
      grid.classList.add("is-ready");
    } finally {
      statsLayoutRunning = false;
      if (preserveScroll && scroller) {
        if (scroller.scrollTop !== scrollTop) scroller.scrollTop = scrollTop;
      }
    }
  }

  function syncStatsDomOrder() {
    const grid = $("#statsGrid");
    if (!grid) return;
    const scroller = $("#learningView");
    const scrollTop = scroller?.scrollTop || 0;
    const cards = new Map(
      $$("#statsGrid .stats-card").map((card) => [card.dataset.statsCard, card])
    );
    const ordered = statsLayout().order
      .map((id) => cards.get(id))
      .filter(Boolean);
    ordered.forEach((card) => grid.appendChild(card));
    if (scroller) {
      scroller.scrollTop = scrollTop;
      window.requestAnimationFrame(() => {
        scroller.scrollTop = scrollTop;
      });
    }
  }

  function applyStatsFilter({ relayout = true } = {}) {
    const layout = statsLayout();
    $$("#statsGrid .stats-card").forEach((card) => {
      const category = card.dataset.category || "";
      card.classList.toggle(
        "is-filtered-out",
        layout.filter !== "all" && category !== layout.filter
      );
    });
    $$("[data-stats-filter]").forEach((button) => {
      const active = button.dataset.statsFilter === layout.filter;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    if (relayout) scheduleStatsGridLayout();
  }

  function cloneStatsLayout(layout = statsLayout()) {
    return JSON.parse(
      JSON.stringify({
        order: layout.order,
        spans: layout.spans,
        collapsed: layout.collapsed,
        filter: layout.filter,
        mode: layout.mode,
        snap: layout.snap,
        positions: layout.positions,
        z: layout.z,
      })
    );
  }

  function rememberStatsLayoutUndo() {
    statsUndoSnapshot = cloneStatsLayout();
    const undo = $("#statsUndoLayout");
    if (undo) undo.hidden = false;
  }

  function undoStatsCardLayout() {
    if (!statsUndoSnapshot) return;
    const snapshot = statsUndoSnapshot;
    statsUndoSnapshot = null;
    Object.assign(statsLayout(), cloneStatsLayout(snapshot));
    const undo = $("#statsUndoLayout");
    if (undo) undo.hidden = true;
    persistStatsLayout();
    $$("#statsGrid .stats-card").forEach((card) => syncStatsCard(card));
    syncStatsDomOrder();
    applyStatsFilter({ relayout: false });
    layoutStatsGrid({ preserveScroll: true });
    announceStatsLayout("已撤销上一次布局调整");
    showToast("布局已撤销", "卡片位置、尺寸和顺序已回到上一次状态。", "success", 2200);
  }

  function setStatsLayoutMode(mode) {
    const nextMode = mode === "free" ? "free" : "smart";
    if (statsLayout().mode === nextMode) return;
    rememberStatsLayoutUndo();
    const grid = $("#statsGrid");
    if (nextMode === "free" && grid) {
      const cards = $$("#statsGrid .stats-card").filter(
        (card) => !card.classList.contains("is-filtered-out")
      );
      ensureStatsFreePositions(cards, grid.clientWidth);
    }
    statsLayout().mode = nextMode;
    persistStatsLayout();
    layoutStatsGrid({ preserveScroll: true });
    announceStatsLayout(
      nextMode === "free"
        ? "已切换到自由贴纸布局，可拖动标题区移动卡片"
        : "已切换到智能排布布局"
    );
  }

  window.restoreStatsCardLayout = function restoreStatsCardLayout({
    preserveScroll = true,
  } = {}) {
    const grid = $("#statsGrid");
    if (!grid) return;
    Object.assign(statsLayout(), mergeStatsLayout(readStoredStatsLayout()));
    const cards = new Map(
      $$("#statsGrid .stats-card").map((card) => [card.dataset.statsCard, card])
    );
    for (const id of statsLayout().order) {
      const card = cards.get(id);
      if (!card) continue;
      decorateStatsCard(card);
      syncStatsCard(card);
      observeStatsCard(card);
    }
    syncStatsDomOrder();
    applyStatsFilter({ relayout: false });
    syncStatsLayoutToolbar();
    const undo = $("#statsUndoLayout");
    if (undo) undo.hidden = !statsUndoSnapshot;
    layoutStatsGrid({ preserveScroll });
  }

  function moveStatsCard(id, delta) {
    const layout = statsLayout();
    const order = [...layout.order];
    const index = order.indexOf(id);
    if (index < 0) return;
    const next = Math.max(0, Math.min(order.length - 1, index + Number(delta)));
    if (next === index) return;
    rememberStatsLayoutUndo();
    order.splice(index, 1);
    order.splice(next, 0, id);
    layout.order = order;
    persistStatsLayout();
    syncStatsDomOrder();
    layoutStatsGrid({ preserveScroll: true });
  }

  function applyStatsDrop(draggedId, targetId, before) {
    const layout = statsLayout();
    const order = layout.order.filter((id) => id !== draggedId);
    let index = order.indexOf(targetId);
    if (index < 0) index = order.length;
    if (!before) index += 1;
    order.splice(index, 0, draggedId);
    layout.order = order;
  }

  function bringStatsCardFront(card, { persist = false } = {}) {
    const id = card.dataset.statsCard;
    if (!id) return 1;
    const layout = statsLayout();
    const z = Math.max(1, ...Object.values(layout.z).map(Number)) + 1;
    layout.z[id] = z;
    card.style.zIndex = String(z);
    if (persist) persistStatsLayout();
    return z;
  }

  function nearestSnap(raw, size, targets, threshold = STATS_SNAP_DISTANCE) {
    const edges = [
      { offset: 0, position: raw },
      { offset: size / 2, position: raw + size / 2 },
      { offset: size, position: raw + size },
    ];
    let best = null;
    edges.forEach((edge) => {
      targets.forEach((target) => {
        const delta = target - edge.position;
        if (
          Math.abs(delta) <= threshold &&
          (!best || Math.abs(delta) < Math.abs(best.delta))
        ) {
          best = { start: raw + delta, guide: target, delta };
        }
      });
    });
    return best;
  }

  function snapStatsCardPosition(card, rawX, rawY, width, height) {
    const grid = $("#statsGrid");
    if (!grid || !statsLayout().snap) {
      return { x: rawX, y: rawY, guideX: null, guideY: null };
    }
    const boardWidth = grid.clientWidth;
    const targetsX = [0, boardWidth / 2, boardWidth];
    const targetsY = [0];
    $$("#statsGrid .stats-card").forEach((other) => {
      if (
        other === card ||
        other.classList.contains("is-filtered-out")
      ) {
        return;
      }
      const x = Number(other.dataset.layoutX) || 0;
      const y = Number(other.dataset.layoutY) || 0;
      const w = Number(other.dataset.layoutW) || other.offsetWidth;
      const h = Number(other.dataset.layoutH) || other.offsetHeight;
      targetsX.push(x, x + w / 2, x + w);
      targetsY.push(y, y + h / 2, y + h);
    });
    const xSnap = nearestSnap(rawX, width, targetsX);
    const ySnap = nearestSnap(rawY, height, targetsY);
    const x = Math.max(
      0,
      Math.min(boardWidth - width, xSnap ? xSnap.start : rawX)
    );
    const y = Math.max(0, ySnap ? ySnap.start : rawY);
    return {
      x,
      y,
      guideX: xSnap ? xSnap.guide : null,
      guideY: ySnap ? ySnap.guide : null,
    };
  }

  function showStatsSnapGuide(axis, position) {
    const guide = $(
      `[data-stats-snap-guide="${axis === "x" ? "x" : "y"}"]`
    );
    if (!guide || position === null || position === undefined) return;
    guide.classList.add("is-visible");
    guide.style.transform =
      axis === "x"
        ? `translate3d(${position}px, 0, 0)`
        : `translate3d(0, ${position}px, 0)`;
  }

  function clearStatsSnapGuides() {
    $$("[data-stats-snap-guide]").forEach((guide) => {
      guide.classList.remove("is-visible");
    });
  }

  function statsDropTargetAt(clientX, clientY, draggedCard) {
    const cards = $$("#statsGrid .stats-card").filter(
      (card) =>
        card !== draggedCard && !card.classList.contains("is-filtered-out")
    );
    let nearest = null;
    let nearestDistance = Infinity;
    for (const card of cards) {
      const rect = card.getBoundingClientRect();
      if (
        clientX >= rect.left &&
        clientX <= rect.right &&
        clientY >= rect.top &&
        clientY <= rect.bottom
      ) {
        return { card, before: clientY < rect.top + rect.height / 2 };
      }
      const distance = Math.hypot(
        clientX - (rect.left + rect.width / 2),
        clientY - (rect.top + rect.height / 2)
      );
      if (distance < nearestDistance) {
        nearestDistance = distance;
        nearest = { card, before: clientY < rect.top + rect.height / 2 };
      }
    }
    return nearestDistance <= 180 ? nearest : null;
  }

  function markStatsDropTarget(target) {
    $$("#statsGrid .stats-card").forEach((card) => {
      card.classList.remove("drop-before", "drop-after");
    });
    if (!target) return;
    target.card.classList.toggle("drop-before", target.before);
    target.card.classList.toggle("drop-after", !target.before);
  }

  function startStatsDrag(event, card) {
    if (event.button !== 0 || statsActivePointer) return;
    const grid = $("#statsGrid");
    if (!grid) return;
    const free = grid.classList.contains("is-free");
    const idleZ = card.style.zIndex;
    const baseX = Number(card.dataset.layoutX) || 0;
    const baseY = Number(card.dataset.layoutY) || 0;
    const cardWidth = Number(card.dataset.layoutW) || card.offsetWidth;
    const cardHeight = Number(card.dataset.layoutH) || card.offsetHeight;
    const startX = event.clientX;
    const startY = event.clientY;
    let started = false;
    let dropTarget = null;
    statsActivePointer = { type: "drag", card, pointerId: event.pointerId };
    card.style.zIndex = "10000";

    const move = (moveEvent) => {
      if (moveEvent.pointerId !== event.pointerId) return;
      const dx = moveEvent.clientX - startX;
      const dy = moveEvent.clientY - startY;
      if (!started && Math.hypot(dx, dy) < STATS_DRAG_THRESHOLD) return;
      if (!started) {
        started = true;
        card.classList.add(
          "is-dragging",
          free ? "is-free-dragging" : "is-smart-dragging"
        );
        grid.classList.add("is-interacting");
        card.style.willChange = "transform";
        document.body.classList.add("stats-card-dragging");
        announceStatsLayout(
          free ? "正在移动卡片，松开后会吸附对齐" : "正在调整卡片顺序"
        );
      }
      if (free) {
        const rawX = baseX + dx;
        const rawY = baseY + dy;
        const snapped = snapStatsCardPosition(
          card,
          rawX,
          rawY,
          cardWidth,
          cardHeight
        );
        card.dataset.dragX = String(snapped.x);
        card.dataset.dragY = String(snapped.y);
        card.style.transform = `translate3d(${snapped.x}px, ${snapped.y}px, 0) scale(1.006)`;
        clearStatsSnapGuides();
        showStatsSnapGuide("x", snapped.guideX);
        showStatsSnapGuide("y", snapped.guideY);
      } else {
        card.style.transform = `translate3d(${baseX + dx}px, ${baseY + dy}px, 0) scale(1.012)`;
        dropTarget = statsDropTargetAt(
          moveEvent.clientX,
          moveEvent.clientY,
          card
        );
        markStatsDropTarget(dropTarget);
      }
    };

    const finish = (endEvent, cancelled = false) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", cancel);
      statsActivePointer = null;
      document.body.classList.remove("stats-card-dragging");
      clearStatsSnapGuides();
      if (!started) {
        card.style.zIndex = idleZ;
        return;
      }
      grid.classList.remove("is-interacting");
      card.classList.remove(
        "is-dragging",
        "is-free-dragging",
        "is-smart-dragging"
      );
      card.style.removeProperty("will-change");
      if (cancelled) {
        card.style.transform = `translate3d(${baseX}px, ${baseY}px, 0)`;
        card.style.zIndex = idleZ;
        return;
      }
      if (free) {
        const id = card.dataset.statsCard;
        const x = Math.max(
          0,
          Math.min(
            grid.clientWidth - cardWidth,
            Number(card.dataset.dragX) || baseX
          )
        );
        const y = Math.max(0, Number(card.dataset.dragY) || baseY);
        rememberStatsLayoutUndo();
        Object.assign(statsLayout().positions[id], {
          x,
          y,
          w: cardWidth,
          h: cardHeight,
        });
        bringStatsCardFront(card, { persist: false });
        persistStatsLayout();
        layoutStatsGrid({ preserveScroll: true });
        announceStatsLayout(
          `卡片已移动到 ${Math.round(x)}，${Math.round(y)}`
        );
      } else if (dropTarget) {
        const id = card.dataset.statsCard;
        const targetId = dropTarget.card.dataset.statsCard;
        rememberStatsLayoutUndo();
        applyStatsDrop(id, targetId, dropTarget.before);
        persistStatsLayout();
        markStatsDropTarget(null);
        layoutStatsGrid({ preserveScroll: true });
        announceStatsLayout("卡片顺序已更新");
      } else {
        card.style.transform = `translate3d(${baseX}px, ${baseY}px, 0)`;
        card.style.zIndex = idleZ;
      }
      delete card.dataset.dragX;
      delete card.dataset.dragY;
    };

    const cancel = (cancelEvent) => {
      if (cancelEvent.pointerId === event.pointerId) finish(cancelEvent, true);
    };
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerup", finish, { once: true });
    window.addEventListener("pointercancel", cancel, { once: true });
  }

  function startStatsResize(event, card) {
    if (event.button !== 0 || statsActivePointer) return;
    const grid = $("#statsGrid");
    if (!grid) return;
    const free = grid.classList.contains("is-free");
    const id = card.dataset.statsCard;
    const startX = event.clientX;
    const startY = event.clientY;
    const startWidth = Number(card.dataset.layoutW) || card.offsetWidth;
    const startHeight = Number(card.dataset.layoutH) || card.offsetHeight;
    const startSpan = clampStatsSpan(statsLayout().spans[id]);
    const resizeHandle = card.querySelector("[data-stats-resize]");
    const startPosition = statsLayout().positions[id]
      ? { ...statsLayout().positions[id] }
      : null;
    const startZ = Math.max(1, ...Object.values(statsLayout().z).map(Number));
    let started = false;
    let pendingSpan = startSpan;
    statsActivePointer = { type: "resize", card, pointerId: event.pointerId };
    card.style.zIndex = "10001";

    const move = (moveEvent) => {
      if (moveEvent.pointerId !== event.pointerId) return;
      const dx = moveEvent.clientX - startX;
      const dy = moveEvent.clientY - startY;
      if (!started && Math.hypot(dx, dy) < 2) return;
      if (!started) {
        started = true;
        card.classList.add("is-resizing");
        grid.classList.add("is-interacting");
        card.style.willChange = "width, height, transform";
        document.body.classList.add("stats-card-resizing");
        announceStatsLayout(
          free ? "正在调整卡片宽高" : "正在调整卡片宽度"
        );
      }
      if (free) {
        const boardWidth = grid.clientWidth;
        let width = Math.max(
          Math.min(STATS_MIN_WIDTH, boardWidth),
          Math.min(boardWidth, startWidth + dx)
        );
        let height = Math.max(STATS_MIN_HEIGHT, startHeight + dy);
        if (moveEvent.shiftKey) {
          const ratio = startWidth / Math.max(1, startHeight);
          if (Math.abs(dx) >= Math.abs(dy)) height = width / ratio;
          else width = Math.min(boardWidth, height * ratio);
        }
        if (statsLayout().snap) {
          width = Math.round(width / 8) * 8;
          height = Math.round(height / 8) * 8;
        }
        width = Math.max(
          Math.min(STATS_MIN_WIDTH, boardWidth),
          Math.min(boardWidth, width)
        );
        height = Math.max(STATS_MIN_HEIGHT, height);
        card.style.width = `${width}px`;
        card.style.height = `${height}px`;
        card.dataset.layoutW = String(width);
        card.dataset.layoutH = String(height);
        if (resizeHandle) {
          resizeHandle.dataset.resizeReadout = `${Math.round(width)} × ${Math.round(height)}`;
        }
        const position = statsLayout().positions[id];
        if (position) {
          position.w = width;
          position.h = height;
        }
        grid.style.height = `${Math.max(
          Number.parseFloat(grid.style.height) || 520,
          (Number(card.dataset.layoutY) || 0) + height + 24
        )}px`;
      } else {
        const columnWidth = (grid.clientWidth - STATS_GAP * 11) / 12;
        const span = clampStatsSpan(
          startSpan +
            Math.round(dx / Math.max(1, columnWidth + STATS_GAP))
        );
        if (span !== pendingSpan) {
          pendingSpan = span;
          statsLayout().spans[id] = span;
          syncStatsCard(card);
          if (!statsResizeFrame) {
            statsResizeFrame = window.requestAnimationFrame(() => {
              statsResizeFrame = 0;
              layoutStatsGrid({ preserveScroll: true });
            });
          }
        }
      }
    };

    const finish = (endEvent, cancelled = false) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", cancel);
      statsActivePointer = null;
      document.body.classList.remove("stats-card-resizing");
      if (!started) {
        card.style.zIndex = String(startZ);
        return;
      }
      grid.classList.remove("is-interacting");
      card.classList.remove("is-resizing");
      card.style.removeProperty("will-change");
      if (cancelled) {
        statsLayout().spans[id] = startSpan;
        if (free && startPosition) {
          statsLayout().positions[id] = startPosition;
        }
        if (resizeHandle) delete resizeHandle.dataset.resizeReadout;
        persistStatsLayout();
        layoutStatsGrid({ preserveScroll: true });
        return;
      }
      rememberStatsLayoutUndo();
      if (free) {
        bringStatsCardFront(card, { persist: false });
        const width = Math.round(card.getBoundingClientRect().width);
        const height = Math.round(card.getBoundingClientRect().height);
        announceStatsLayout(`卡片尺寸为 ${width} × ${height}`);
      } else {
        announceStatsLayout(`卡片宽度为 ${pendingSpan} / 12 列`);
      }
      persistStatsLayout();
      layoutStatsGrid({ preserveScroll: true });
      if (resizeHandle) delete resizeHandle.dataset.resizeReadout;
    };

    const cancel = (cancelEvent) => {
      if (cancelEvent.pointerId === event.pointerId) finish(cancelEvent, true);
    };
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerup", finish, { once: true });
    window.addEventListener("pointercancel", cancel, { once: true });
  }

  function fitStatsCard(card) {
    if (!card) return;
    const id = card.dataset.statsCard;
    const grid = $("#statsGrid");
    if (!id || !grid) return;
    rememberStatsLayoutUndo();
    statsLayout().spans[id] = STATS_DEFAULT_SPANS[id] || 6;
    if (statsLayout().mode === "free") {
      const position = statsLayout().positions[id];
      if (position) {
        position.w = recommendedStatsCardWidth(id, grid.clientWidth);
        card.style.height = "";
        card.style.width = `${position.w}px`;
        position.h = Math.max(
          STATS_MIN_HEIGHT,
          card.getBoundingClientRect().height
        );
      }
    }
    persistStatsLayout();
    layoutStatsGrid({ preserveScroll: true });
    announceStatsLayout("已恢复卡片推荐尺寸");
  }

  function nudgeStatsCard(card, dx, dy, resize = false) {
    if (!card) return;
    const id = card.dataset.statsCard;
    const grid = $("#statsGrid");
    const position = statsLayout().positions[id];
    if (!id || !grid || !position) return;
    rememberStatsLayoutUndo();
    if (resize) {
      position.w = Math.max(
        Math.min(STATS_MIN_WIDTH, grid.clientWidth),
        Math.min(grid.clientWidth, position.w + dx)
      );
      position.h = Math.max(STATS_MIN_HEIGHT, position.h + dy);
    } else {
      position.x = Math.max(
        0,
        Math.min(grid.clientWidth - position.w, position.x + dx)
      );
      position.y = Math.max(0, position.y + dy);
      bringStatsCardFront(card, { persist: false });
    }
    persistStatsLayout();
    layoutStatsGrid({ preserveScroll: true });
    announceStatsLayout(
      resize
        ? `卡片尺寸为 ${Math.round(position.w)} × ${Math.round(position.h)}`
        : `卡片位置为 ${Math.round(position.x)}，${Math.round(position.y)}`
    );
  }

  function statsArticle(articleUid) {
    return (
      state.articles.find(
        (item) => item.article_uid === articleUid || item.id === articleUid
      ) || null
    );
  }

  function statsArticleTitle(articleUid) {
    const article = statsArticle(articleUid);
    return article ? articleTitle(article) : String(articleUid || "未知文章");
  }

  window.loadLearningCenter = async function loadLearningCenter() {
    const center = state.learningCenter;
    if (center.loading) return;
    center.loading = true;
    center.error = "";
    renderLearningCenterCards();
    const conversationOffset =
      (Math.max(1, Number(center.conversationPage) || 1) - 1) *
      STATS_FEED_PAGE_SIZE;
    const annotationOffset =
      (Math.max(1, Number(center.annotationPage) || 1) - 1) *
      STATS_FEED_PAGE_SIZE;
    const results = await Promise.allSettled([
      requestJSON("/api/notebook/items"),
      requestJSON("/api/notebook/patterns"),
      requestJSON(
        `/api/qa/history?limit=${STATS_FEED_PAGE_SIZE}&offset=${conversationOffset}`
      ),
      requestJSON(
        `/api/annotations/all?limit=${STATS_FEED_PAGE_SIZE}&offset=${annotationOffset}`
      ),
    ]);
    if (results[0].status === "fulfilled") {
      center.notebookItems = Array.isArray(results[0].value.items)
        ? results[0].value.items
        : [];
      center.notebookSummary = results[0].value.summary || {};
    }
    if (results[1].status === "fulfilled") {
      center.patterns = Array.isArray(results[1].value.patterns)
        ? results[1].value.patterns
        : [];
    }
    if (results[2].status === "fulfilled") {
      center.conversations = Array.isArray(results[2].value.conversations)
        ? results[2].value.conversations
        : [];
      center.conversationTotal = Math.max(
        0,
        Number(results[2].value.total ?? center.conversations.length)
      );
    }
    if (results[3].status === "fulfilled") {
      center.annotations = Array.isArray(results[3].value.annotations)
        ? results[3].value.annotations
        : [];
      center.annotationTotal = Math.max(
        0,
        Number(results[3].value.total ?? center.annotations.length)
      );
    }
    center.error = results
      .filter((result) => result.status === "rejected")
      .map((result) => result.reason?.message || "读取失败")
      .join("；");
    center.loadedAt = new Date().toISOString();
    center.loading = false;
    renderLearningCenterCards();
    renderVocabularyTable();
    if (center.error) {
      showToast("部分学习内容读取失败", center.error, "error", 4200);
    }
  }

  window.refreshLearningCenter = async function refreshLearningCenter() {
    await Promise.all([
      loadLearningStats(),
      loadExtendedStats(),
      loadLearningCenter(),
      loadTodayPlan({ quiet: false }),
      loadProfile({ silent: true }),
      loadRetest(),
    ]);
    showToast(
      "学习地图已刷新",
      state.learningCenter.error || "今日路线、学习进度和知识库都已同步到本机。",
      state.learningCenter.error ? "error" : "success",
      2600
    );
  }

  function renderLearningCenterCards() {
    const center = state.learningCenter;
    const loading = center.loading;
    updateLearningLibraryCounts();
    const patternEmpty = $("#statsPatternEmpty");
    if (patternEmpty) patternEmpty.hidden = loading || center.patterns.length > 0;
    const qaEmpty = $("#statsQaEmpty");
    if (qaEmpty) qaEmpty.hidden = loading || center.conversationTotal > 0;
    const annotationEmpty = $("#statsAnnotationEmpty");
    if (annotationEmpty) {
      annotationEmpty.hidden = loading || center.annotationTotal > 0;
    }
    renderStatsPatterns();
    renderStatsConversations();
    renderStatsAnnotations();
    renderStatsFeedPagination("conversations");
    renderStatsFeedPagination("annotations");
  }

  function renderStatsPatterns() {
    const grid = $("#statsPatternGrid");
    if (!grid) return;
    const patterns = state.learningCenter.patterns || [];
    if (state.learningCenter.loading && !patterns.length) {
      grid.innerHTML = '<p class="stats-empty-line">正在读取句型收藏…</p>';
      return;
    }
    grid.innerHTML = patterns
      .slice(0, 12)
      .map((pattern) => {
        const slots = Array.isArray(pattern.slots) ? pattern.slots : [];
        return `
          <article class="stats-pattern-card ${pattern.mastered ? "is-mastered" : ""}">
            <header>
              <code>${escapeHTML(pattern.pattern || "")}</code>
              ${pattern.mastered ? '<span class="stats-chip is-mastered">已掌握</span>' : ""}
            </header>
            ${pattern.source_sentence ? `<blockquote>${escapeHTML(pattern.source_sentence)}</blockquote>` : ""}
            ${pattern.usage ? `<p>${escapeHTML(pattern.usage)}</p>` : ""}
            <footer>
              <small>${formatNumber(slots.length)} 个槽位${pattern.notes ? ` · ${escapeHTML(String(pattern.notes).slice(0, 40))}` : ""}</small>
              <div class="stats-pattern-actions">
                <button class="subtle-button" type="button" data-stats-pattern-practice="${escapeHTML(pattern.id)}">去练习</button>
                <label class="inline-check compact-check pattern-master-toggle">
                  <input type="checkbox"
                         data-pattern-mastered="${escapeHTML(pattern.id)}"
                         ${pattern.mastered ? "checked" : ""}>
                  <span><strong>已掌握</strong></span>
                </label>
              </div>
            </footer>
          </article>`;
      })
      .join("");
    if (patterns.length > 12) {
      grid.insertAdjacentHTML(
        "beforeend",
        `<button class="stats-more-button" type="button" data-stats-open-patterns>查看全部 ${formatNumber(patterns.length)} 个句型</button>`
      );
    }
  }

  function renderStatsConversations() {
    const grid = $("#statsQaList");
    if (!grid) return;
    const conversations = state.learningCenter.conversations || [];
    if (state.learningCenter.loading && !conversations.length) {
      grid.innerHTML = '<p class="stats-empty-line">正在读取 AI 对话…</p>';
      return;
    }
    grid.innerHTML = conversations
      .map((conversation) => {
        const turns = Array.isArray(conversation.turns) ? conversation.turns : [];
        const first = turns[0] || {};
        const last = turns[turns.length - 1] || {};
        return `
          <article class="stats-qa-card">
            <header>
              <strong>${escapeHTML(statsArticleTitle(conversation.article_uid))} · P${Number(conversation.paragraph_index) + 1}</strong>
              <span class="stats-chip">${formatNumber(turns.length)} 轮</span>
            </header>
            <p class="stats-card-question">${escapeHTML(first.question || "未命名对话")}</p>
            ${last.answer ? `<p class="stats-card-answer">${escapeHTML(String(last.answer).slice(0, 160))}</p>` : ""}
            <footer>
              <small>${escapeHTML(formatDate(conversation.created_at || last.created_at || ""))}</small>
              <button class="secondary-button" type="button" data-stats-qa-open="${escapeHTML(conversation.thread_id)}">继续对话</button>
            </footer>
          </article>`;
      })
      .join("");
  }

  function renderStatsAnnotations() {
    const grid = $("#statsAnnotationList");
    if (!grid) return;
    const annotations = state.learningCenter.annotations || [];
    if (state.learningCenter.loading && !annotations.length) {
      grid.innerHTML = '<p class="stats-empty-line">正在读取批注…</p>';
      return;
    }
    grid.innerHTML = annotations
      .map(
        (annotation) => `
          <article class="stats-annotation-card">
            <blockquote>${escapeHTML(annotation.quote || "")}</blockquote>
            ${annotation.note ? `<p>${escapeHTML(annotation.note)}</p>` : ""}
            <footer>
              <span class="stats-annotation-source">
                <b>${escapeHTML(annotation.color_label || "批注")}</b>
                <small class="stats-annotation-article">${escapeHTML(statsArticleTitle(annotation.article_uid))} · P${Number(annotation.paragraph_index) + 1}</small>
                ${Array.isArray(annotation.tags) && annotation.tags.length ? `<small class="stats-annotation-tags">${escapeHTML(annotation.tags.join("、"))}</small>` : ""}
              </span>
              <button class="annotation-locate-button" type="button"
                      data-stats-annotation-open="${escapeHTML(annotation.annotation_id)}"
                      aria-label="打开并定位批注" title="打开并定位">
                <svg aria-hidden="true"><use href="#i-arrow-up-right"/></svg>
              </button>
            </footer>
          </article>`
      )
      .join("");
  }

  function statsFeedConfig(kind) {
    const conversations = kind === "conversations";
    return {
      key: conversations ? "conversations" : "annotations",
      pageKey: conversations ? "conversationPage" : "annotationPage",
      totalKey: conversations ? "conversationTotal" : "annotationTotal",
      endpoint: conversations
        ? "/api/qa/history"
        : "/api/annotations/all",
      container: conversations
        ? "#statsQaPagination"
        : "#statsAnnotationPagination",
      check: conversations
        ? "#statsQaEmpty"
        : "#statsAnnotationEmpty",
    };
  }

  function statsFeedPageNumbers(current, totalPages) {
    const pages = new Set([1, totalPages]);
    for (let page = current - 2; page <= current + 2; page += 1) {
      if (page >= 1 && page <= totalPages) pages.add(page);
    }
    return [...pages].sort((left, right) => left - right);
  }

  function renderStatsFeedPagination(kind) {
    const config = statsFeedConfig(kind);
    const center = state.learningCenter;
    const container = $(config.container);
    if (!container) return;
    const total = Math.max(0, Number(center[config.totalKey]) || 0);
    if (!total) {
      container.hidden = true;
      container.innerHTML = "";
      return;
    }
    const totalPages = Math.max(
      1,
      Math.ceil(total / STATS_FEED_PAGE_SIZE)
    );
    const current = Math.max(
      1,
      Math.min(totalPages, Number(center[config.pageKey]) || 1)
    );
    center[config.pageKey] = current;
    const start = (current - 1) * STATS_FEED_PAGE_SIZE + 1;
    const end = Math.min(total, current * STATS_FEED_PAGE_SIZE);
    const pageButtons = [];
    let previous = 0;
    for (const page of statsFeedPageNumbers(current, totalPages)) {
      if (page - previous > 1) {
        pageButtons.push('<span class="pagination-ellipsis">…</span>');
      }
      pageButtons.push(
        `<button type="button" data-stats-feed-page="${page}" data-feed-kind="${kind}" ${page === current ? 'class="active"' : ""}>${page}</button>`
      );
      previous = page;
    }
    container.hidden = false;
    container.innerHTML = `
      <span>${formatNumber(start)}–${formatNumber(end)} / 共 ${formatNumber(total)} 条</span>
      <div class="vocab-pages">${pageButtons.join("")}</div>
      <div class="vocab-jump">
        <label>第 <input id="stats-${kind}-jump" type="number" min="1" max="${totalPages}" value="${current}"> / ${totalPages} 页</label>
        <button type="button" data-stats-feed-jump="${kind}" data-feed-kind="${kind}">跳转</button>
      </div>`;
  }

  async function loadLearningCenterFeed(kind, page = 1) {
    const config = statsFeedConfig(kind);
    const center = state.learningCenter;
    const safePage = Math.max(1, Number(page) || 1);
    const sequence = ++center.feedSeq[kind];
    const offset = (safePage - 1) * STATS_FEED_PAGE_SIZE;
    try {
      const payload = await requestJSON(
        `${config.endpoint}?limit=${STATS_FEED_PAGE_SIZE}&offset=${offset}`
      );
      if (sequence !== center.feedSeq[kind]) return;
      const rows = Array.isArray(payload[config.key])
        ? payload[config.key]
        : [];
      const total = Math.max(
        0,
        Number(payload.total ?? rows.length)
      );
      center[config.key] = rows;
      center[config.totalKey] = total;
      center[config.pageKey] = safePage;
      const totalPages = Math.max(
        1,
        Math.ceil(total / STATS_FEED_PAGE_SIZE)
      );
      if (total > 0 && safePage > totalPages) {
        await loadLearningCenterFeed(kind, totalPages);
        return;
      }
      if (kind === "conversations") renderStatsConversations();
      else renderStatsAnnotations();
      renderStatsFeedPagination(kind);
      const empty = $(config.check);
      if (empty) empty.hidden = center[config.totalKey] > 0;
      scheduleStatsGridLayout();
    } catch (error) {
      if (sequence !== center.feedSeq[kind]) return;
      showToast("读取更多内容失败", error.message, "error", 3200);
    }
  }

  function openStatsConversation(threadId) {
    const conversation = (state.learningCenter.conversations || []).find(
      (item) => item.thread_id === threadId
    );
    window.openArticleConversation(conversation);
  }

  async function openStatsAnnotation(annotationId) {
    const annotation = (state.learningCenter.annotations || []).find(
      (item) => item.annotation_id === annotationId
    );
    await window.openArticleAnnotation(annotation);
  }

  function locateStatsVocabulary(button) {
    const articleId = button.dataset.articleId;
    const paragraphIndex = Math.max(0, Number(button.dataset.paragraphIndex) || 0);
    const term = button.dataset.term || "";
    const article = state.articles.find((item) => item.id === articleId);
    if (!article) {
      showToast("找不到来源文章", "文章可能已被移动。", "error");
      return;
    }
    selectArticle(article.id);
    window.setTimeout(
      () => window.focusStudyParagraph?.(paragraphIndex, term),
      700
    );
  }

  async function toggleStatsVocabularyMastered(input) {
    const term = input.dataset.statsVocabMastered;
    const mastered = input.checked;
    try {
      await requestJSON("/api/notebook/items", {
        method: "POST",
        body: JSON.stringify({
          term,
          mastered,
          meaning: input.dataset.vocabMeaning || "",
          pos: input.dataset.vocabPos || "",
          tier: input.dataset.vocabTier || "must_master",
        }),
      });
      await loadLearningCenter();
      showToast(
        mastered ? "已标记为掌握" : "已回到未掌握",
        term,
        "success",
        2000
      );
    } catch (error) {
      showToast("更新词汇状态失败", error.message, "error");
    }
  }

  window.addEventListener("resize", () => scheduleStatsGridLayout());

  for (const kind of ["conversations", "annotations"]) {
    const config = statsFeedConfig(kind);
    const container = $(config.container);
    container?.addEventListener("click", (event) => {
      const pageButton = event.target.closest("[data-stats-feed-page]");
      if (pageButton && !pageButton.disabled) {
        void loadLearningCenterFeed(
          pageButton.dataset.feedKind,
          Number(pageButton.dataset.statsFeedPage)
        );
        return;
      }
      const jumpButton = event.target.closest("[data-stats-feed-jump]");
      if (!jumpButton) return;
      const total = Math.max(
        0,
        Number(state.learningCenter[config.totalKey]) || 0
      );
      const totalPages = Math.max(
        1,
        Math.ceil(total / STATS_FEED_PAGE_SIZE)
      );
      const input = $(`#stats-${kind}-jump`);
      const target = Math.max(
        1,
        Math.min(totalPages, Number(input?.value) || 1)
      );
      void loadLearningCenterFeed(kind, target);
    });
    container?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.target.id !== `stats-${kind}-jump`) {
        return;
      }
      event.preventDefault();
      const total = Math.max(
        0,
        Number(state.learningCenter[config.totalKey]) || 0
      );
      const totalPages = Math.max(
        1,
        Math.ceil(total / STATS_FEED_PAGE_SIZE)
      );
      const target = Math.max(
        1,
        Math.min(totalPages, Number(event.target.value) || 1)
      );
      void loadLearningCenterFeed(kind, target);
    });
  }

  $("#learningMapCanvas")?.addEventListener("click", (event) => {
    const planOpen = event.target.closest("[data-learning-plan-open]");
    if (planOpen) {
      void window.openPlanTask?.(planOpen.dataset.learningPlanOpen);
      return;
    }
    if (event.target.closest("[data-learning-plan-adjust]")) {
      window.openPlanAdjustmentDialog?.();
      return;
    }
    if (event.target.closest("[data-learning-new-study]")) {
      window.openAnalysisDialog?.();
      return;
    }
    if (event.target.closest("[data-learning-review]")) {
      showNotebookView();
      window.setTimeout(() => window.openNotebookReview?.(), 320);
      return;
    }
    const learningArticle = event.target.closest("[data-learning-article]");
    if (learningArticle) {
      selectArticle(learningArticle.dataset.learningArticle);
      return;
    }
    const move = event.target.closest("[data-stats-move]");
    if (move) {
      moveStatsCard(
        move.closest(".stats-card")?.dataset.statsCard,
        Number(move.dataset.statsMove)
      );
      return;
    }
    const size = event.target.closest("[data-stats-size]");
    if (size) {
      fitStatsCard(size.closest(".stats-card"));
      return;
    }
    const collapse = event.target.closest("[data-stats-collapse]");
    if (collapse) {
      const card = collapse.closest(".stats-card");
      const id = card?.dataset.statsCard;
      if (!card || !id) return;
      rememberStatsLayoutUndo();
      const wasCollapsed = Boolean(statsLayout().collapsed[id]);
      if (
        !wasCollapsed &&
        statsLayout().mode === "free" &&
        statsLayout().positions[id]
      ) {
        statsLayout().positions[id].h = Math.max(
          STATS_MIN_HEIGHT,
          card.getBoundingClientRect().height
        );
      }
      statsLayout().collapsed[id] = !wasCollapsed;
      syncStatsCard(card);
      persistStatsLayout();
      layoutStatsGrid({ preserveScroll: true });
      announceStatsLayout(wasCollapsed ? "卡片已展开" : "卡片已折叠");
      return;
    }
    const expression = event.target.closest("[data-vocab-expression]");
    if (expression) {
      toggleVocabularyAlternative(expression);
      return;
    }
    const vocabLocate = event.target.closest("[data-stats-vocab-locate]");
    if (vocabLocate) {
      locateStatsVocabulary(vocabLocate);
      return;
    }
    const patternPractice = event.target.closest("[data-stats-pattern-practice]");
    if (patternPractice) {
      void focusPattern(patternPractice.dataset.statsPatternPractice);
      return;
    }
    const qaOpen = event.target.closest("[data-stats-qa-open]");
    if (qaOpen) {
      openStatsConversation(qaOpen.dataset.statsQaOpen);
      return;
    }
    const annotationOpen = event.target.closest("[data-stats-annotation-open]");
    if (annotationOpen) {
      void openStatsAnnotation(annotationOpen.dataset.statsAnnotationOpen);
      return;
    }
    if (event.target.closest("[data-stats-open-patterns]")) {
      showPatternsView();
      return;
    }
    if (event.target.closest("[data-stats-open-conversations]")) {
      showConversationView();
      return;
    }
    if (event.target.closest("[data-stats-open-insights]")) {
      showInsightsView();
    }
  });

  $("#learningMapCanvas")?.addEventListener("pointerdown", (event) => {
    if (window.innerWidth <= 860) return;
    const resizeHandle = event.target.closest("[data-stats-resize]");
    const card = resizeHandle?.closest(".stats-card");
    if (resizeHandle && card) {
      event.preventDefault();
      event.stopPropagation();
      resizeHandle.focus({ preventScroll: true });
      bringStatsCardFront(card);
      startStatsResize(event, card);
      return;
    }
    const cardFromTarget = event.target.closest(".stats-card");
    if (!cardFromTarget) return;
    const grid = $("#statsGrid");
    const free = grid?.classList.contains("is-free");
    const handle = event.target.closest("[data-stats-drag]");
    const header = event.target.closest(".stats-card-header");
    const interactive = event.target.closest(
      "button:not([data-stats-drag]), input, select, textarea, a, label, [contenteditable='true']"
    );
    if (!handle && !(free && header && !interactive)) return;
    event.preventDefault();
    event.stopPropagation();
    handle?.focus({ preventScroll: true });
    bringStatsCardFront(cardFromTarget);
    startStatsDrag(event, cardFromTarget);
  });

  $("#learningMapCanvas")?.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) {
      return;
    }
    const dragHandle = event.target.closest("[data-stats-drag]");
    const resizeHandle = event.target.closest("[data-stats-resize]");
    const card = event.target.closest(".stats-card");
    const grid = $("#statsGrid");
    if (!card || !grid) return;
    const free = grid.classList.contains("is-free");
    const horizontal =
      event.key === "ArrowLeft" || event.key === "ArrowRight";
    const direction =
      event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 1;
    if (dragHandle) {
      event.preventDefault();
      if (!free) {
        moveStatsCard(card.dataset.statsCard, direction);
        return;
      }
      const step = event.shiftKey ? 40 : 12;
      nudgeStatsCard(
        card,
        horizontal ? direction * step : 0,
        horizontal ? 0 : direction * step,
        event.altKey
      );
      return;
    }
    if (!resizeHandle) return;
    event.preventDefault();
    if (!free) {
      if (!horizontal) return;
      const id = card.dataset.statsCard;
      rememberStatsLayoutUndo();
      statsLayout().spans[id] = clampStatsSpan(
        clampStatsSpan(statsLayout().spans[id]) + direction
      );
      persistStatsLayout();
      layoutStatsGrid({ preserveScroll: true });
      announceStatsLayout(
        `卡片宽度为 ${statsLayout().spans[id]} / 12 列`
      );
      return;
    }
    const step = event.shiftKey ? 40 : 8;
    nudgeStatsCard(
      card,
      horizontal ? direction * step : 0,
      horizontal ? 0 : direction * step,
      true
    );
  });

  $("#learningMapCanvas")?.addEventListener("change", (event) => {
    const patternMastered = event.target.closest("[data-pattern-mastered]");
    if (patternMastered) {
      void setPatternMastered(patternMastered.dataset.patternMastered, patternMastered.checked);
      return;
    }
    const mastered = event.target.closest("[data-stats-vocab-mastered]");
    if (mastered) {
      void toggleStatsVocabularyMastered(mastered);
    }
  });

  $$("[data-stats-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      statsLayout().filter = button.dataset.statsFilter;
      persistStatsLayout();
      applyStatsFilter();
    });
  });

  $$("[data-stats-layout-mode]").forEach((button) => {
    button.addEventListener("click", () => {
      setStatsLayoutMode(button.dataset.statsLayoutMode);
    });
  });

  $("[data-stats-snap]")?.addEventListener("click", () => {
    if (statsLayout().mode !== "free") return;
    statsLayout().snap = !statsLayout().snap;
    persistStatsLayout();
    syncStatsLayoutToolbar();
    announceStatsLayout(statsLayout().snap ? "已开启卡片吸附" : "已关闭卡片吸附");
  });

  $("#statsUndoLayout")?.addEventListener("click", undoStatsCardLayout);

  $("#resetStatsLayout")?.addEventListener("click", () => {
    rememberStatsLayoutUndo();
    Object.assign(statsLayout(), defaultStatsLayout());
    persistStatsLayout();
    window.restoreStatsCardLayout({ preserveScroll: true });
    showToast("已恢复默认布局", "需要时可点“撤销布局”回到刚才的编排。", "success", 2600);
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "z") {
      return;
    }
    if (
      !event.target.closest?.("#statsGrid") ||
      event.target.closest(
        "input, textarea, select, [contenteditable='true']"
      )
    ) {
      return;
    }
    event.preventDefault();
    undoStatsCardLayout();
  });

  $("#statsOpenNotebook")?.addEventListener("click", () => {
    closeVocabularyAlternative();
    state.notebook.scope = "all";
    state.notebook.status = "all";
    state.notebook.tier = "all";
    state.notebook.query = "";
    state.notebook.page = 1;
    showNotebookView();
  });

  $("#statsVocabularyReview")?.addEventListener("click", () => {
    showNotebookView();
    window.setTimeout(() => window.openNotebookReview?.(), 320);
  });

  $("#learningLibraryRefresh")?.addEventListener("click", () => {
    void window.loadLearningCenter?.();
  });

  bindLearningMapTabs();
  window.setLearningMapSurface(state.learningCenter.surface || "overview");
  window.setLearningLibraryTab(state.learningCenter.libraryTab || "vocabulary");
  updateLearningLibraryCounts();
