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
    const remaining = Math.max(0, cap - earned);
    const isMax = current >= maxLevel;
    return `
      <article class="dashboard-card level-card level-card-showcase ${extraClass} level-theme-${tier}"
               style="--level-progress-angle:${progress * 3.6}deg"
               data-level-card>
        <span class="level-particles" aria-hidden="true">
          ${"<i></i>".repeat(LEVEL_PARTICLE_COUNT)}
        </span>
        <div class="level-card-topline">
          <span class="section-kicker">CURRENT LEVEL</span>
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
          <div class="level-score-orbit">
            <div>
              <strong>${formatNumber(level.xp)}</strong>
              <span>累计 XP</span>
            </div>
          </div>
        </div>
        <div class="level-progress">
          <span>${isMax ? "最高等级" : `Lv.${current} → Lv.${current + 1}`}</span>
          <i><b style="width:${progress}%"></b></i>
        </div>
        <div class="level-card-footer">
          <span>今日经验 ${formatNumber(earned)} / ${formatNumber(cap)}</span>
          <span>${remaining ? `今日还可获得 ${formatNumber(remaining)} XP` : "今日已达上限"}</span>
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
    const items = Array.isArray(state.profile?.achievements) ? state.profile.achievements : [];
    if (!items.length) {
      container.innerHTML = '<div class="chart-empty">正在读取成就…</div>';
      return;
    }
    const unlocked = items.filter((item) => item.unlocked).length;
    container.innerHTML = `
      <p class="achievement-summary">已解锁 <strong>${unlocked}</strong> / ${items.length}</p>
      <ul class="achievement-list">
        ${items
          .map(
            (item) => `
            <li class="achievement-item ${item.unlocked ? "is-unlocked" : ""}">
              <svg aria-hidden="true"><use href="#${item.unlocked ? "i-star-fill" : "i-star"}"/></svg>
              <span>
                <strong>${escapeHTML(item.title)}</strong>
                <small>${escapeHTML(item.description)}</small>
              </span>
              <b>+${formatNumber(item.xp)}</b>
            </li>`
          )
          .join("")}
      </ul>`;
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
