/** Level card, XP notifications, achievements, and the delayed re-test. */
  const LEVEL_PARTICLE_COUNT = 8;

  window.levelShowcaseMarkup = function levelShowcaseMarkup(
    level = {},
    profile = {},
    { extraClass = "" } = {}
  ) {
    const current = Math.max(1, Math.floor(Number(level.level) || 1));
    const maxLevel = Math.max(1, Number(level.max_level) || 999);
    const tier = levelTierFor(current);
    const progress = Math.round((Number(level.progress) || 0) * 100);
    const today = profile?.today || {};
    const cap = Number(today.cap) || 150;
    const earned = Number(today.earned) || 0;
    const totalXp = Number(level.xp) || 0;
    const isMax = current >= maxLevel;
    return `
      <article class="dashboard-card level-card level-card-showcase ${extraClass} level-theme-${tier}"
               style="--level-progress-angle:${progress * 3.6}deg"
               data-level-card>
        <span class="level-card-aura" aria-hidden="true"></span>
        <span class="level-card-ornament" aria-hidden="true"></span>
        <span class="level-particles" aria-hidden="true">
          ${"<i></i>".repeat(LEVEL_PARTICLE_COUNT)}
        </span>
        <div class="level-card-topline">
          <span class="section-kicker">CURRENT LEVEL</span>
          <span class="level-tier-chip">TIER ${tier + 1} / ${LEVEL_TIER_COUNT}</span>
        </div>
        <div class="level-hero">
          <span class="level-emblem level-emblem-large">${levelIconMarkup(current)}</span>
          <div class="level-identity">
            <small>当前等级</small>
            <div class="level-badge-large">Lv.${current}</div>
            <p class="level-description">${
              isMax
                ? "已达到最高等级。"
                : `距离 Lv.${current + 1} 还差 ${formatNumber(level.xp_to_next)} XP`
            }</p>
          </div>
          <div class="level-seal" role="img"
               aria-label="Lv.${current} 本级进度 ${progress}%${isMax ? "，已满级" : ""}">
            <span class="level-seal-core">
              <strong>${progress}<i>%</i></strong>
              <small>本级进度</small>
            </span>
          </div>
        </div>
        <div class="level-progress">
          <div class="level-progress-legend">
            <span>Lv.${current}</span>
            <span>${isMax ? "最高等级" : `Lv.${current + 1}`}</span>
          </div>
          <i class="level-progress-track"><b style="width:${progress}%"></b></i>
        </div>
        <div class="level-card-footer">
          <span class="level-stat">
            <small>今日经验</small>
            <strong>${formatNumber(earned)} <i>/ ${formatNumber(cap)}</i></strong>
          </span>
          <span class="level-stat">
            <small>累计 XP</small>
            <strong>${formatNumber(totalXp)}</strong>
          </span>
        </div>
      </article>`;
  }

  window.applyXpPayload = function applyXpPayload(payload) {
    if (!payload || typeof payload !== "object") return;
    if (payload.profile) state.profile = payload.profile;
    const awards = Array.isArray(payload.awards) ? payload.awards : [];
    if (awards.length === 1) {
      showToast(`+${awards[0].granted} XP`, awards[0].label, "success", 2600);
    } else if (awards.length > 1) {
      const total = awards.reduce((sum, award) => sum + (Number(award.granted) || 0), 0);
      showToast(
        `+${total} XP`,
        awards.map((award) => `${award.label} +${award.granted}`).join(" · "),
        "success",
        3400
      );
    }
    for (const achievement of Array.isArray(payload.achievements) ? payload.achievements : []) {
      showToast(
        `成就解锁 · ${achievement.title}`,
        `${achievement.description} +${achievement.xp} XP`,
        "success",
        4600
      );
    }
    for (const levelUp of Array.isArray(payload.level_ups) ? payload.level_ups : []) {
      const gained = Number(levelUp.to_level) - Number(levelUp.from_level);
      showToast(
        `升级到 Lv.${levelUp.to_level}`,
        gained > 1 ? `连升 ${gained} 级，继续保持。` : "继续保持。",
        "success",
        4600
      );
    }
    if (payload.changed) window.refreshLevelSurfaces?.();
  }

  window.refreshLevelSurfaces = function refreshLevelSurfaces() {
    window.renderDashboard?.();
    window.renderLearningLevel?.();
    window.renderAchievementsPanel?.();
    window.renderAchievementsPage?.();
  }

  const ACHIEVEMENT_PREVIEW_LIMIT = 3;
  const ACHIEVEMENT_FILTERS = ["all", "unlocked", "locked"];
  const ACHIEVEMENT_CATEGORIES = [
    "全部",
    "深耕阅海",
    "百炼成钢",
    "遗忘对抗",
    "自律成习",
    "巅峰里程",
    "隐秘微光",
  ];
  let achievementsPageFilter = "all";
  let achievementsPageCategory = "全部";
  const achievementsExpanded = new Set();

  function achievementsItems() {
    return Array.isArray(state.profile?.achievements)
      ? state.profile.achievements
      : [];
  }

  function achievementProgressOf(item) {
    const target = Math.max(1, Math.round(Number(item?.target) || 1));
    const unlocked = Boolean(item?.unlocked);
    const rawCurrent = Math.round(Number(item?.current));
    const current = unlocked
      ? target
      : Math.max(
          0,
          Math.min(target, Number.isFinite(rawCurrent) ? rawCurrent : 0)
        );
    const rawProgress = Number(item?.progress);
    const progress = unlocked
      ? 1
      : Number.isFinite(rawProgress)
        ? Math.max(0, Math.min(1, rawProgress))
        : current / target;
    return {
      current,
      target,
      progress,
      percent: Math.round(progress * 100),
    };
  }

  function achievementBarMarkup(item, extraClass = "") {
    const { current, target, percent } = achievementProgressOf(item);
    const title = String(item?.title || "成就");
    const aria = `${title}进度 ${current} / ${target}`;
    return `<span class="achievement-progress ${extraClass}"
                 role="progressbar"
                 aria-valuemin="0"
                 aria-valuemax="${target}"
                 aria-valuenow="${current}"
                 aria-label="${escapeHTML(aria)}">
              <i class="achievement-progress-fill" style="width:${percent}%"></i>
            </span>`;
  }

  function achievementMedalMarkup(item, className = "") {
    const href = item?.unlocked ? "#i-star-fill" : "#i-star";
    return `<span class="achievement-card-medal ${className}" aria-hidden="true"><svg><use href="${href}"/></svg></span>`;
  }

  function achievementStatusText(item) {
    if (!item?.unlocked) return "进行中";
    const date = formatDate(item.unlocked_at || "");
    return date ? `已解锁 · ${date}` : "已解锁";
  }

  function achievementsTotals(items) {
    const total = items.length;
    const unlocked = items.filter((item) => item.unlocked).length;
    const progressSum = items.reduce(
      (sum, item) => sum + achievementProgressOf(item).progress,
      0
    );
    const percent = total ? Math.round((progressSum / total) * 100) : 0;
    const xpTotal = items.reduce((sum, item) => sum + (Number(item.xp) || 0), 0);
    const xpEarned = items.reduce(
      (sum, item) => sum + (item.unlocked ? Number(item.xp) || 0 : 0),
      0
    );
    return { total, unlocked, percent, xpTotal, xpEarned };
  }

  function achievementsPreview(items) {
    const locked = items
      .filter((item) => !item.unlocked && !item.secret)
      .slice()
      .sort((left, right) => {
        const delta =
          achievementProgressOf(right).progress -
          achievementProgressOf(left).progress;
        if (Math.abs(delta) > 0.0001) return delta;
        const leftProgress = achievementProgressOf(left);
        const rightProgress = achievementProgressOf(right);
        const leftRemaining = leftProgress.target - leftProgress.current;
        const rightRemaining = rightProgress.target - rightProgress.current;
        if (leftRemaining !== rightRemaining) return leftRemaining - rightRemaining;
        return String(left.title || "").localeCompare(
          String(right.title || ""),
          "zh-CN"
        );
      })
      .slice(0, ACHIEVEMENT_PREVIEW_LIMIT);
    if (locked.length) return { label: "最近可达成", items: locked };
    const recent = items
      .filter((item) => item.unlocked)
      .slice()
      .sort((left, right) =>
        String(right.unlocked_at || "").localeCompare(
          String(left.unlocked_at || "")
        )
      )
      .slice(0, ACHIEVEMENT_PREVIEW_LIMIT);
    return { label: "最近解锁", items: recent };
  }

  function achievementPreviewItemMarkup(item) {
    const progress = achievementProgressOf(item);
    const unlocked = Boolean(item.unlocked);
    return `
      <button class="achievement-card achievement-card-compact ${unlocked ? "is-unlocked" : ""}"
              type="button"
              data-open-achievement="${escapeHTML(item.id)}"
              aria-label="查看成就：${escapeHTML(item.title)}，${unlocked ? "已解锁" : `进度 ${formatNumber(progress.current)} / ${formatNumber(progress.target)}`}">
        <span class="achievement-card-topline">
          ${achievementMedalMarkup(item)}
          <span class="achievement-xp">+${formatNumber(item.xp)} XP</span>
        </span>
        <span class="achievement-card-series">${escapeHTML(item.series || item.category || "成就")}${item.hidden ? " · 隐藏彩蛋" : ` · 第 ${formatNumber(item.tier)} 阶`}</span>
        <strong class="achievement-card-title">${escapeHTML(item.title)}</strong>
        ${achievementBarMarkup(item, "achievement-progress-sm")}
        <span class="achievement-card-foot">
          <span class="achievement-card-count">${formatNumber(progress.current)} / ${formatNumber(progress.target)}</span>
          <span class="achievement-card-state ${unlocked ? "is-unlocked" : ""}">${unlocked ? "已解锁" : "进行中"}</span>
        </span>
      </button>`;
  }

  function achievementPageCardMarkup(item) {
    const progress = achievementProgressOf(item);
    const unlocked = Boolean(item.unlocked);
    const expanded = achievementsExpanded.has(item.id);
    const detailId = `achievement-detail-${escapeHTML(item.id)}`;
    const unlockedDate = unlocked ? formatDate(item.unlocked_at || "") : "";
    const tierLabel = item.hidden
      ? "隐藏彩蛋"
      : `${escapeHTML(item.series || "")} · 第 ${formatNumber(item.tier)} 阶`;
    const flavor =
      item.hidden && unlocked && item.display
        ? `<p class="achievement-card-flavor">${escapeHTML(item.display)}</p>`
        : "";
    return `
      <article class="achievement-card achievement-card-page ${unlocked ? "is-unlocked" : ""} ${expanded ? "is-expanded" : ""} ${item.hidden ? "is-hidden-achievement" : ""}"
               data-achievement-id="${escapeHTML(item.id)}">
        <button class="achievement-card-toggle" type="button"
                aria-expanded="${expanded ? "true" : "false"}"
                aria-controls="${detailId}"
                data-achievement-toggle="${escapeHTML(item.id)}">
          <span class="achievement-card-topline">
            ${achievementMedalMarkup(item)}
            <span class="achievement-card-heading">
              <strong>${escapeHTML(item.title)}</strong>
              <span class="achievement-card-series">${tierLabel}</span>
              <span class="achievement-xp">+${formatNumber(item.xp)} XP</span>
            </span>
            <svg class="achievement-card-chevron" aria-hidden="true"><use href="#i-chevron-down"/></svg>
          </span>
          ${flavor}
          ${achievementBarMarkup(item, "achievement-progress-sm")}
          <span class="achievement-card-foot">
            <span class="achievement-card-count">${formatNumber(progress.current)} / ${formatNumber(progress.target)} · ${progress.percent}%</span>
            <span class="achievement-card-state ${unlocked ? "is-unlocked" : ""}">${escapeHTML(achievementStatusText(item))}</span>
          </span>
        </button>
        <div class="achievement-card-detail" id="${detailId}" ${expanded ? "" : "hidden"}>
          <p class="achievement-card-description">${escapeHTML(item.description)}</p>
          <div class="achievement-card-facts">
            <span><small>奖励</small><strong>+${formatNumber(item.xp)} XP · 一次性</strong></span>
            <span><small>类型</small><strong>${escapeHTML(item.type_label || "成就")}</strong></span>
            <span><small>${unlocked ? "解锁时间" : "解锁状态"}</small><strong>${escapeHTML(unlocked ? unlockedDate || "已解锁" : "尚未解锁")}</strong></span>
          </div>
        </div>
      </article>`;
  }

  function achievementGroupedMarkup(items) {
    const categories = [];
    for (const category of ACHIEVEMENT_CATEGORIES.slice(1)) {
      const categoryItems = items.filter((item) => item.category === category);
      if (!categoryItems.length) continue;
      const series = [];
      for (const item of categoryItems) {
        const key = item.series_id || item.series || item.id;
        let row = series.find((entry) => entry.key === key);
        if (!row) {
          row = { key, name: item.series || item.title, type: item.type_label, items: [] };
          series.push(row);
        }
        row.items.push(item);
      }
      categories.push({ category, series });
    }
    const knownCategories = new Set(ACHIEVEMENT_CATEGORIES.slice(1));
    const other = items.filter((item) => !knownCategories.has(item.category));
    if (other.length) {
      categories.push({
        category: "其他",
        series: [{ key: "other", name: "其他成就", type: "", items: other }],
      });
    }
    return categories
      .map(({ category, series }) => {
        const all = series.flatMap((entry) => entry.items);
        const unlocked = all.filter((item) => item.unlocked).length;
        return `
          <section class="achievement-category-section" data-achievement-category="${escapeHTML(category)}">
            <header class="achievement-category-head">
              <h3>${escapeHTML(category)}</h3>
              <span>${formatNumber(unlocked)} / ${formatNumber(all.length)} 阶</span>
            </header>
            ${series
              .map((entry) => {
                const seriesUnlocked = entry.items.filter((item) => item.unlocked).length;
                return `
                  <div class="achievement-series-section" data-achievement-series="${escapeHTML(entry.key)}">
                    <header class="achievement-series-head">
                      <strong>${escapeHTML(entry.name)}</strong>
                      <span>${escapeHTML(entry.type || "")}</span>
                      <small>${formatNumber(seriesUnlocked)} / ${formatNumber(entry.items.length)} 阶</small>
                    </header>
                    <div class="achievement-card-grid">
                      ${entry.items.map(achievementPageCardMarkup).join("")}
                    </div>
                  </div>`;
              })
              .join("")}
          </section>`;
      })
      .join("");
  }

  function toggleAchievement(id) {
    if (!id) return;
    const expanded = !achievementsExpanded.has(id);
    if (expanded) achievementsExpanded.add(id);
    else achievementsExpanded.delete(id);
    const card = document.querySelector(
      `#achievementsPageGrid .achievement-card[data-achievement-id="${CSS.escape(id)}"]`
    );
    if (!card) return;
    card.classList.toggle("is-expanded", expanded);
    card
      .querySelector("[data-achievement-toggle]")
      ?.setAttribute("aria-expanded", expanded ? "true" : "false");
    const detail = card.querySelector(".achievement-card-detail");
    if (detail) detail.hidden = !expanded;
  }

  function focusAchievementCard(id) {
    const card = document.querySelector(
      `#achievementsPageGrid .achievement-card[data-achievement-id="${CSS.escape(id)}"]`
    );
    if (!card) return;
    card.scrollIntoView({
      block: "center",
      behavior: prefersReducedMotion?.() ? "auto" : "smooth",
    });
    card
      .querySelector("[data-achievement-toggle]")
      ?.focus({ preventScroll: true });
  }

  window.renderAchievementsPage = function renderAchievementsPage() {
    const grid = $("#achievementsPageGrid");
    const overview = $("#achievementsOverview");
    if (!grid || !overview) return;
    const items = achievementsItems();
    const filter = ACHIEVEMENT_FILTERS.includes(achievementsPageFilter)
      ? achievementsPageFilter
      : "all";
    if (!items.length) {
      overview.innerHTML = "";
      grid.innerHTML = `
        <div class="achievement-page-empty">
          <span class="empty-illus illus-achievements illus-sm" aria-hidden="true"></span>
          <p>正在读取成就…</p>
        </div>`;
      return;
    }
    const totals = achievementsTotals(items);
    const filterLabels = {
      all: `全部 ${formatNumber(totals.total)}`,
      unlocked: `已解锁 ${formatNumber(totals.unlocked)}`,
      locked: `未解锁 ${formatNumber(totals.total - totals.unlocked)}`,
    };
    const category = ACHIEVEMENT_CATEGORIES.includes(achievementsPageCategory)
      ? achievementsPageCategory
      : "全部";
    const visible = items.filter((item) => {
      if (category !== "全部" && item.category !== category) return false;
      if (filter === "unlocked") return Boolean(item.unlocked);
      if (filter === "locked") return !item.unlocked;
      return true;
    });
    overview.innerHTML = `
      <div class="achievements-overview-row">
        <div class="achievement-stat-row">
          <span class="achievement-stat">
            <small>已解锁</small>
            <strong>${formatNumber(totals.unlocked)}<i> / ${formatNumber(totals.total)}</i></strong>
          </span>
          <span class="achievement-stat">
            <small>平均进度</small>
            <strong>${totals.percent}<i>%</i></strong>
          </span>
          <span class="achievement-stat">
            <small>已获得成就 XP</small>
            <strong>${formatNumber(totals.xpEarned)}<i> / ${formatNumber(totals.xpTotal)}</i></strong>
          </span>
        </div>
        <div class="achievement-filter-group" role="group" aria-label="筛选成就">
          ${ACHIEVEMENT_FILTERS.map(
            (key) => `
            <button type="button"
                    class="${filter === key ? "active" : ""}"
                    data-achievement-filter="${key}"
                    aria-pressed="${filter === key}">
              ${filterLabels[key]}
            </button>`
          ).join("")}
        </div>
      </div>
      <div class="achievement-category-filters" role="group" aria-label="按分类筛选成就">
        ${ACHIEVEMENT_CATEGORIES.map((name) => {
          const count =
            name === "全部"
              ? totals.total
              : items.filter((item) => item.category === name).length;
          return `
            <button type="button"
                    class="${category === name ? "active" : ""}"
                    data-achievement-category-filter="${escapeHTML(name)}"
                    aria-pressed="${category === name}">
              ${escapeHTML(name)} <span>${formatNumber(count)}</span>
            </button>`;
        }).join("")}
      </div>
      <div class="achievement-progress achievement-progress-lg"
           role="progressbar"
           aria-valuemin="0"
           aria-valuemax="100"
           aria-valuenow="${totals.percent}"
           aria-label="全部成就平均进度 ${totals.percent}%">
        <i class="achievement-progress-fill" style="width:${totals.percent}%"></i>
      </div>`;
    grid.innerHTML = visible.length
      ? achievementGroupedMarkup(visible)
      : `<div class="achievement-page-empty">
           <span class="empty-illus illus-achievements illus-sm" aria-hidden="true"></span>
           <p>当前筛选下还没有成就。</p>
         </div>`;
  };

  function bindAchievementsPage() {
    const view = $("#achievementsView");
    if (!view || view.dataset.achievementsBound === "true") return;
    view.dataset.achievementsBound = "true";
    view.addEventListener("click", (event) => {
      const target = event.target instanceof Element ? event.target : null;
      if (!target) return;
      if (target.closest("#achievementsBackToMap")) {
        window.showLearningView?.();
        return;
      }
      const filter = target.closest("[data-achievement-filter]");
      if (filter) {
        achievementsPageFilter = ACHIEVEMENT_FILTERS.includes(
          filter.dataset.achievementFilter
        )
          ? filter.dataset.achievementFilter
          : "all";
        window.renderAchievementsPage();
        return;
      }
      const category = target.closest("[data-achievement-category-filter]");
      if (category) {
        const value = category.dataset.achievementCategoryFilter || "全部";
        achievementsPageCategory = ACHIEVEMENT_CATEGORIES.includes(value)
          ? value
          : "全部";
        window.renderAchievementsPage();
        return;
      }
      const toggle = target.closest("[data-achievement-toggle]");
      if (toggle) toggleAchievement(toggle.dataset.achievementToggle || "");
    });
  }

  window.showAchievementsView = function showAchievementsView({
    updateHistory = true,
    focusId = "",
  } = {}) {
    setImmersiveMode(false);
    state.view = "achievements";
    state.activeId = "";
    state.activeArticle = null;
    showMainView("achievementsView");
    $("#studyActions").hidden = true;
    $("#breadcrumbTitle").textContent = "成就";
    document.title = "成就 · Margin";
    if (updateHistory && window.location.hash !== "#/achievements") {
      history.pushState({}, "", "#/achievements");
    }
    closeMobileSidebar();
    achievementsPageFilter = "all";
    achievementsPageCategory = "全部";
    achievementsExpanded.clear();
    if (focusId) achievementsExpanded.add(focusId);
    window.renderAchievementsPage();
    bindAchievementsPage();
    void loadProfile({ silent: true }).finally(() => {
      window.renderAchievementsPage();
      if (focusId) window.setTimeout(() => focusAchievementCard(focusId), 40);
    });
  };

  function bindAchievementsPanel(container) {
    if (container.dataset.achievementsBound === "true") return;
    container.dataset.achievementsBound = "true";
    container.addEventListener("click", (event) => {
      const target = event.target instanceof Element ? event.target : null;
      if (!target) return;
      const card = target.closest("[data-open-achievement]");
      if (card) {
        event.preventDefault();
        window.showAchievementsView?.({
          focusId: card.dataset.openAchievement || "",
        });
        return;
      }
      if (target.closest("[data-open-achievements]")) {
        event.preventDefault();
        window.showAchievementsView?.();
      }
    });
  }

  window.renderLearningLevel = function renderLearningLevel() {
    const row = $("#learningLevelRow");
    if (!row) return;
    const level =
      state.profile?.level || state.extendedStats?.level || state.dashboard?.level;
    if (!level) {
      row.className = "level-overview-row";
      row.innerHTML = '<div class="chart-empty">正在读取等级…</div>';
      return;
    }
    row.className = "level-showcase-slot";
    row.innerHTML = window.levelShowcaseMarkup(level, state.profile || {}, {
      extraClass: "level-card-stats",
    });
  }

  window.renderAchievementsPanel = function renderAchievementsPanel() {
    const container = $("#achievementsPanel");
    if (!container) return;
    const items = achievementsItems();
    if (!items.length) {
      container.innerHTML = '<div class="chart-empty">正在读取成就…</div>';
      return;
    }
    const totals = achievementsTotals(items);
    const preview = achievementsPreview(items);
    container.innerHTML = `
      <div class="achievement-summary-row">
        <p class="achievement-summary">已解锁 <strong>${formatNumber(totals.unlocked)}</strong> / ${formatNumber(totals.total)}</p>
        <span class="achievement-total-percent">平均进度 ${totals.percent}%</span>
      </div>
      <div class="achievement-progress achievement-progress-lg"
           role="progressbar"
           aria-valuemin="0"
           aria-valuemax="100"
           aria-valuenow="${totals.percent}"
           aria-label="全部成就平均进度 ${totals.percent}%">
        <i class="achievement-progress-fill" style="width:${totals.percent}%"></i>
      </div>
      ${
        preview.items.length
          ? `
        <div class="achievement-preview">
          <p class="achievement-preview-title">${preview.label}</p>
          <div class="achievement-preview-cards">
            ${preview.items.map(achievementPreviewItemMarkup).join("")}
          </div>
        </div>`
          : ""
      }
      <button class="secondary-button achievement-open-button" type="button"
              data-open-achievements
              aria-label="打开成就页，查看全部 ${formatNumber(totals.total)} 个成就，已解锁 ${formatNumber(totals.unlocked)} 个">
        查看全部成就
        <svg aria-hidden="true"><use href="#i-arrow"/></svg>
      </button>`;
    bindAchievementsPanel(container);
  }

  window.loadRetest = async function loadRetest() {
    try {
      state.retest = await requestJSON("/api/retest/next");
    } catch (_) {
      state.retest = { eligible: 0, quiz: null, message: "暂时无法读取复测。" };
    }
    renderRetestPanel();
  }

  window.renderRetestPanel = function renderRetestPanel() {
    const container = $("#retestPanel");
    if (!container) return;
    const retest = state.retest;
    if (!retest) {
      container.innerHTML = '<div class="chart-empty">正在检查可复测的文章…</div>';
      return;
    }
    if (!retest.quiz) {
      container.innerHTML = `<p class="retest-empty">${escapeHTML(retest.message || "暂时没有可复测的文章。")}</p>`;
      return;
    }
    const count = retest.quiz.questions.length;
    container.innerHTML = `
      <p class="retest-intro">
        <strong>${escapeHTML(retest.quiz.title)}</strong>
        <small>${count} 道题 · 来自这篇文章自带的练习，不调用模型</small>
      </p>
      <button class="primary-button" type="button" data-retest-start>开始复测</button>`;
  }

  window.openRetestDialog = function openRetestDialog() {
    const quiz = state.retest?.quiz;
    if (!quiz) return;
    $("#retestTitle").textContent = `记忆复测 · ${quiz.title}`;
    $("#retestQuestions").innerHTML = quiz.questions
      .map(
        (question, index) => `
        <fieldset class="retest-question">
          <legend>
            <span class="retest-number">${String(index + 1).padStart(2, "0")}</span>
            ${escapeHTML(question.prompt_cn || question.prompt)}
          </legend>
          ${question.prompt_en ? `<p class="retest-prompt-en">${escapeHTML(question.prompt_en)}</p>` : ""}
          <div class="retest-options">
            ${question.options
              .map(
                (option) => `
                <label class="retest-option">
                  <input type="radio" name="retest-${escapeHTML(question.exercise_id)}"
                         value="${escapeHTML(option.id)}"
                         data-retest-exercise="${escapeHTML(question.exercise_id)}">
                  <span><b>${escapeHTML(option.id)}</b>${escapeHTML(option.text)}</span>
                </label>`
              )
              .join("")}
          </div>
        </fieldset>`
      )
      .join("");
    $("#retestResults").hidden = true;
    $("#retestResults").innerHTML = "";
    $("#retestError").hidden = true;
    $("#retestSubmit").disabled = false;
    $("#retestSubmit").textContent = "提交答案";
    openDialog($("#retestDialog"));
  }

  function retestAnswers(quiz) {
    const selected = new Map();
    for (const input of $$("[data-retest-exercise]", $("#retestQuestions"))) {
      if (input.checked) selected.set(input.dataset.retestExercise, input.value);
    }
    return quiz.questions.map((question) => ({
      exercise_id: question.exercise_id,
      option_id: selected.get(question.exercise_id) || "",
    }));
  }

  window.submitRetest = async function submitRetest(event) {
    event.preventDefault();
    const quiz = state.retest?.quiz;
    if (!quiz) return;
    const answers = retestAnswers(quiz);
    const missing = answers.filter((answer) => !answer.option_id).length;
    const errorBox = $("#retestError");
    if (missing) {
      errorBox.textContent = `还有 ${missing} 道题没有作答。`;
      errorBox.hidden = false;
      return;
    }
    errorBox.hidden = true;
    const submit = $("#retestSubmit");
    submit.disabled = true;
    submit.textContent = "正在判分…";
    try {
      const payload = await requestJSON("/api/retest/submit", {
        method: "POST",
        body: JSON.stringify({
          article_uid: quiz.article_uid,
          answers,
          timezone: learningTimezone(),
        }),
      });
      const results = $("#retestResults");
      results.innerHTML = `
        <p class="retest-score">答对 <strong>${payload.correct}</strong> / ${payload.total}</p>
        ${payload.results
          .map(
            (row) => `
            <div class="retest-result ${row.correct ? "is-correct" : "is-wrong"}">
              <strong>${row.correct ? "正确" : "错误"} · 正确答案 ${escapeHTML(row.answer)}</strong>
              <p>${escapeHTML(row.prompt)}</p>
              ${row.explanation ? `<small>${escapeHTML(row.explanation)}</small>` : ""}
            </div>`
          )
          .join("")}`;
      results.hidden = false;
      for (const input of $$("[data-retest-exercise]", $("#retestQuestions"))) {
        input.disabled = true;
      }
      submit.textContent = "已提交";
      applyXpPayload(payload.xp);
      state.retest = { eligible: 0, quiz: null, message: "这次复测已完成；同一篇文章 30 天后可以再测。" };
      renderRetestPanel();
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      submit.disabled = false;
      submit.textContent = "提交答案";
    }
  }
