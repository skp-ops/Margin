import { expect, test } from "@playwright/test";

async function waitForStartup(page) {
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#articleList .article-item").first()).toBeVisible();
}

async function configureBrowserModel(page) {
  await page.addInitScript(() => {
    const modelId = "qa-browser-model";
    localStorage.setItem(
      "periodical_workbench_models_v1",
      JSON.stringify({
        version: 1,
        selectedId: modelId,
        models: [
          {
            id: modelId,
            name: "QA Browser Model",
            baseUrl: "https://example.invalid/v1",
            model: "qa-browser-v1",
            apiMode: "chat",
            apiKeyStorage: "session",
            rememberKey: false,
            fallbackPriority: 0,
            inputPrice: 1,
            outputPrice: 2,
            currency: "USD",
          },
        ],
      })
    );
    sessionStorage.setItem(
      `periodical_workbench_model_key_v1_${modelId}`,
      "qa-browser-secret"
    );
  });
}

test("startup loads split ES modules and focuses the page heading", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await waitForStartup(page);
  await expect(page).toHaveTitle(/Margin/);
  const heroHeading = page.getByRole("heading", { level: 1 });
  await expect(heroHeading).toBeFocused();
  await expect(heroHeading).toContainText("AI 驱动英语外刊学习工作站");
  await expect(page.locator("#rendererStatus")).toHaveCount(0);
  expect(await page.evaluate(() => typeof window.requestJSON)).toBe("function");
  expect(await page.evaluate(() => document.querySelectorAll('script[type="module"]').length)).toBe(1);
  expect(errors).toEqual([]);
});

test("dialog contains focus and restores the trigger after Escape", async ({ page }) => {
  await waitForStartup(page);
  const trigger = page.locator("#openSettings");
  await trigger.focus();
  await trigger.press("Enter");
  const dialog = page.locator("#settingsDialog");
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute("aria-modal", "true");
  await expect(dialog).toHaveAttribute("aria-labelledby", /settingsDialog-accessibility-title/);
  await expect(page.locator("#libraryPath")).toBeFocused();
  await page.evaluate(() =>
    document
      .querySelector("#settingsDialog")
      .dispatchEvent(new MouseEvent("click", { bubbles: true }))
  );
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(trigger).toBeFocused();
});

test("key storage options explain session, Keychain, and no-save boundaries", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsModels"]');
  await page.click("#addModelButton");
  const storage = page.locator("#apiKeyStorage");
  await expect(storage).toBeVisible();
  await storage.selectOption("keychain");
  await expect(page.locator("#apiKeyStorageHelp")).toContainText("macOS 钥匙串");
  await expect(page.locator("#apiKeyStorageHelp")).toContainText("不读取或回显密钥");
  await storage.selectOption("none");
  await expect(page.locator("#apiKeyStorageHelp")).toContainText("刷新或关闭页面后必须重新输入");
  await storage.selectOption("session");
  await expect(page.locator("#apiKeyStorageHelp")).toContainText("sessionStorage");
});

test("session-only API keys do not cross top-level browsing contexts", async ({ context, page }) => {
  await waitForStartup(page);
  await page.evaluate(() => {
    const modelId = "session-only-model";
    localStorage.setItem(
      "periodical_workbench_models_v1",
      JSON.stringify({
        version: 1,
        selectedId: modelId,
        models: [
          {
            id: modelId,
            name: "Session only",
            baseUrl: "https://example.invalid/v1",
            model: "session-model",
            apiMode: "chat",
            apiKeyStorage: "session",
            rememberKey: false,
            fallbackPriority: 0,
          },
        ],
      })
    );
    sessionStorage.setItem(
      "periodical_workbench_model_key_v1_session-only-model",
      "session-secret"
    );
  });
  await page.close();
  const nextPage = await context.newPage();
  await waitForStartup(nextPage);
  const loaded = await nextPage.evaluate(() => ({
    apiKey: window.state.config.apiKey,
    sessionKey: sessionStorage.getItem(
      "periodical_workbench_model_key_v1_session-only-model"
    ),
    localKey: localStorage.getItem(
      "periodical_workbench_model_key_v1_session-only-model"
    ),
  }));
  expect(loaded.apiKey).toBe("");
  expect(loaded.sessionKey).toBeNull();
  expect(loaded.localKey).toBeNull();
});

test("article list supports arrow-key navigation", async ({ page }) => {
  await waitForStartup(page);
  const articles = page.locator("#articleList .article-item");
  await articles.nth(0).focus();
  await page.keyboard.press("ArrowDown");
  await expect(articles.nth(1)).toBeFocused();
  await page.keyboard.press("End");
  await expect(articles.last()).toBeFocused();
});

test("mobile sidebar opens with focus and Escape returns it to the trigger", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForStartup(page);
  await page.click("#openSidebar");
  await expect(page.locator("body")).toHaveClass(/sidebar-open/);
  await expect(page.locator("[data-close-sidebar]").last()).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator("body")).not.toHaveClass(/sidebar-open/);
  await expect(page.locator("#openSidebar")).toBeFocused();
});

test("mobile import manager has no horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForStartup(page);
  await page.evaluate(() => window.showImportManager());
  await expect(page.getByRole("heading", { name: "导入管理" })).toBeFocused();
  const dimensions = await page.evaluate(() => ({
    documentWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    viewWidth: document.querySelector("#importsView").scrollWidth,
    viewClientWidth: document.querySelector("#importsView").clientWidth,
  }));
  expect(dimensions.documentWidth).toBeLessThanOrEqual(dimensions.viewportWidth + 1);
  expect(dimensions.viewWidth).toBeLessThanOrEqual(dimensions.viewClientWidth + 1);
});

test("tablet landing keeps the hero compact and exposes today's plan", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await waitForStartup(page);
  const metrics = await page.evaluate(() => ({
    heroHeight: document.querySelector(".hero-panel").getBoundingClientRect().height,
    todayTop: document.querySelector("#todayPlanPanel").getBoundingClientRect().top,
    viewportHeight: window.innerHeight,
  }));
  expect(metrics.heroHeight).toBeLessThanOrEqual(380);
  expect(metrics.todayTop).toBeLessThan(metrics.viewportHeight);
});

test("learning map presents a fixed daily route and separates knowledge by task", async ({
  page,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningOverviewTab")).toHaveAttribute(
    "aria-selected",
    "true"
  );
  await expect(page.locator("#learningNextHeading")).not.toHaveText(
    "正在安排今日学习…"
  );
  await expect(page.locator("#learningRouteTrack .learning-route-stop").first()).toBeVisible();
  await expect(page.locator("#statsGrid")).toHaveCount(0);
  await expect(page.locator("[data-stats-layout-mode]")).toHaveCount(0);
  await expect(page.locator(".stats-drag-handle")).toHaveCount(0);

  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#learningLibraryPanel")).toBeVisible();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  await expect(page.locator("#statsQaList")).toBeHidden();
  await page.locator("#learningTabVocabulary").focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#learningTabPatterns")).toBeFocused();
  await expect(page.locator("#learningPanelPatterns")).toBeVisible();
  await expect(page.locator("#learningPanelVocabulary")).toBeHidden();

  await page.locator("#learningOverviewTab").click();
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningLibraryPanel")).toBeHidden();
  expect(errors).toEqual([]);
});


test("mobile annotation drawer uses the full viewport without horizontal overflow", async ({ page }) => {
  await page.route("**/api/annotations?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ annotations: [], count: 0, article_uid: "" }),
    });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForStartup(page);
  await page.click("#openSidebar");
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  const dimensions = await page.evaluate(() => ({
    drawerWidth: document.querySelector("#annotationDrawer").getBoundingClientRect().width,
    viewportWidth: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dimensions.drawerWidth).toBe(dimensions.viewportWidth);
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth + 1);
});


test("route changes focus the destination heading", async ({ page }) => {
  await waitForStartup(page);
  await page.evaluate(() => window.showNotebookView());
  await expect(page.getByRole("heading", { name: "词汇本", exact: true })).toBeFocused();
  await page.evaluate(() => window.showPatternsView());
  await expect(page.getByRole("heading", { name: "句型收藏", exact: true })).toBeFocused();
});

test("theme, font size, sidebar width, and reading progress survive reload", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsAppearance"]');
  await page.locator('label.theme-option:has(input[value="forest"])').click();
  await page.locator('#fontSizeControl [data-font-size="xlarge"]').click();
  await page.keyboard.press("Escape");
  await expect(page.locator("#settingsDialog")).toBeHidden();
  await page.locator("#sidebarWidthResize").focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(() => window.state.learningSync.initialized === true);
  const before = await page.evaluate(() => {
    const articleId = window.state.articles[0].id;
    const current = window.state.progress[articleId] || {};
    window.state.progress[articleId] = {
      ...current,
      reading: 55,
      activeParagraph: 2,
    };
    window.persistProgress();
    return {
      articleId,
      sidebarWidth: window.state.sidebarLayout.width,
    };
  });
  await page.route("**/api/state/bootstrap?*", async (route) => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.progress = {};
    payload.server_progress = [];
    await route.fulfill({ response, json: payload });
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.locator("#articleList .article-item").first()).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "forest");
  await expect(
    page.locator('#fontSizeControl [data-font-size="xlarge"]')
  ).toHaveAttribute("aria-checked", "true");
  const after = await page.evaluate((articleId) => ({
    sidebarWidth: window.state.sidebarLayout.width,
    reading: Number(window.state.progress[articleId]?.reading || 0),
  }), before.articleId);
  expect(after.sidebarWidth).toBe(before.sidebarWidth);
  expect(after.reading).toBe(55);
});

test("reduced motion suppresses interaction ripples", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await waitForStartup(page);
  await page.click("#topbarNewStudy");
  await expect(page.locator("#analysisDialog")).toBeVisible();
  await expect(page.locator(".press-ripple")).toHaveCount(0);
  const animationDuration = await page.evaluate(
    () => getComputedStyle(document.querySelector("#analysisDialog")).animationDuration
  );
  expect(Number.parseFloat(animationDuration)).toBeLessThanOrEqual(0.001);
});

test("toasts announce status without stealing focus", async ({ page }) => {
  await waitForStartup(page);
  await page.evaluate(() => window.showToast("已保存", "学习进度已同步。", "success", 800));
  const success = page.locator("#toastRegion .toast.success");
  await expect(success).toHaveAttribute("role", "status");
  await expect(success).toContainText("已保存");
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  await page.evaluate(() => window.showToast("保存失败", "请重试。", "error", 800));
  await expect(page.locator("#toastRegion .toast.error")).toHaveAttribute("role", "alert");
});

test("study iframe bridge rejects wrong origins, sources, schemas, and oversized payloads", async ({ page }) => {
  await waitForStartup(page);
  await page.route("**/api/notebook/items/from-text", async (route) => {
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        dictionary: { meaning: "政策", pos: "noun", example_en: "Policy matters." },
      }),
    });
  });
  await page.route("**/api/state/activity", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true }),
    });
  });
  await page.route("**/api/stats/activity", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true }),
    });
  });
  const result = await page.evaluate(async () => {
    const frame = document.querySelector("#studyFrame");
    frame.srcdoc = "<!doctype html><title>frame</title>";
    await new Promise((resolve) => frame.addEventListener("load", resolve, { once: true }));
    const source = frame.contentWindow;
    const message = {
      type: "periodical-collect-text",
      payload: { text: "policy", context: { paragraph: 1, sentence: "Policy matters." } },
    };
    const acceptedShape = window.handleStudyMessage({
      origin: window.location.origin,
      source,
      data: message,
    });
    const rejectedOrigin = window.handleStudyMessage({
      origin: "https://example.invalid",
      source,
      data: message,
    });
    const rejectedSource = window.handleStudyMessage({
      origin: window.location.origin,
      source: window,
      data: message,
    });
    const rejectedSchema = window.handleStudyMessage({
      origin: window.location.origin,
      source,
      data: { type: "periodical-collect-text", payload: { value: "policy" } },
    });
    const rejectedSize = window.handleStudyMessage({
      origin: window.location.origin,
      source,
      data: { type: "periodical-collect-text", payload: { text: "x".repeat(20_000) } },
    });
    return { acceptedShape, rejectedOrigin, rejectedSource, rejectedSchema, rejectedSize };
  });
  expect(result.rejectedOrigin).toBe(false);
  expect(result.rejectedSource).toBe(false);
  expect(result.rejectedSchema).toBe(false);
  expect(result.rejectedSize).toBe(false);
  expect(result.acceptedShape).toBe(true);
});

test("library mirrors section-aware reading progress from the study frame", async ({ page }) => {
  await waitForStartup(page);
  const result = await page.evaluate(async () => {
    const articleId = window.state.articles[0].id;
    const frame = document.querySelector("#studyFrame");
    frame.srcdoc = `
      <!doctype html>
      <section id="view-reading" class="active">
        <div id="reading-progress-bar" data-progress="100"></div>
        <article class="reading-card" data-paragraph-index="1"></article>
      </section>`;
    await new Promise((resolve) => frame.addEventListener("load", resolve, { once: true }));

    let captured = null;
    const original = window.updateArticleProgress;
    window.updateArticleProgress = (id, patch) => {
      captured = { id, patch };
    };
    try {
      window.syncFrameReadingProgress(articleId);
    } finally {
      window.updateArticleProgress = original;
    }
    return captured;
  });

  expect(result?.id).toBeTruthy();
  expect(result?.patch?.reading).toBe(100);
});

test("library replaces a stale completed value with authoritative section progress", async ({ page }) => {
  await waitForStartup(page);
  const result = await page.evaluate(async () => {
    const articleId = window.state.articles[0].id;
    window.state.progress[articleId] = {
      ...(window.state.progress[articleId] || {}),
      reading: 100,
      activeParagraph: 3,
    };
    const frame = document.querySelector("#studyFrame");
    frame.srcdoc = `
      <!doctype html>
      <section id="view-reading" class="active">
        <div id="reading-progress-bar" data-progress="0"></div>
        <article class="reading-card" data-paragraph-index="1"></article>
        <article class="reading-card" data-paragraph-index="2"></article>
        <article class="reading-card" data-paragraph-index="3"></article>
      </section>`;
    await new Promise((resolve) => frame.addEventListener("load", resolve, { once: true }));

    let captured = null;
    const original = window.updateArticleProgress;
    window.updateArticleProgress = (id, patch) => {
      captured = { id, patch };
    };
    try {
      window.syncFrameReadingProgress(articleId);
    } finally {
      window.updateArticleProgress = original;
    }
    return captured;
  });

  expect(result?.id).toBeTruthy();
  expect(result?.patch?.reading).toBe(0);
  expect(result?.patch?.readingAuthoritative).toBe(true);
});

test("selection toolbar creates a paragraph note, renders its highlight, and restores it after reload", async ({ page }) => {
  let annotations = [];
  await page.route("**/api/annotations?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: annotations[0]?.article_uid || "",
        annotations,
        count: annotations.length,
      }),
    });
  });
  await page.route("**/api/annotations", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fallback();
      return;
    }
    const payload = route.request().postDataJSON();
    annotations = [
      {
        annotation_id: "ann_browser_contract",
        article_uid: payload.article_uid,
        paragraph_index: payload.paragraph_index,
        text_kind: payload.text_kind,
        quote: payload.quote,
        start_offset: payload.start_offset,
        end_offset: payload.end_offset,
        color: payload.color,
        color_label: payload.color === "evidence" ? "证据" : "论点",
        note: payload.note,
        tags: payload.tags,
        anchor_status: "active",
        created_at: "2026-12-08T12:00:00Z",
        updated_at: "2026-12-08T12:00:00Z",
      },
    ];
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({ annotation: annotations[0] }),
    });
  });

  await waitForStartup(page);
  const studyFramePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  await expect(page.locator("#studyFrame")).toBeVisible();
  const studyFrame = await studyFramePromise;
  await studyFrame.locator(".english-text").first().waitFor();
  await studyFrame.locator(".english-text").first().scrollIntoViewIfNeeded();
  await studyFrame.locator(".english-text").first().evaluate((element) => {
    const text = element.textContent || "";
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    const node = walker.nextNode();
    if (!node) throw new Error("no text node");
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(48, node.data.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  });

  const toolbar = studyFrame.locator(".workbench-annotation-toolbar");
  await expect(toolbar).toBeVisible();
  await studyFrame.getByRole("button", { name: "写笔记" }).click();
  const drawer = page.locator("#annotationDrawer");
  await expect(drawer).toBeVisible();
  await expect(page.locator("#annotationNoteInput")).toBeFocused();
  await page.locator("#annotationNoteInput").fill("这里把政策目标与后果分开。");
  await page.locator('label.annotation-color-choice.evidence').click();
  await page.locator("#annotationTagsInput").fill("policy，argument");
  await page.click("#saveAnnotation");

  await expect(page.locator("#annotationList .annotation-item").first()).toContainText(
    "这里把政策目标与后果分开。"
  );
  await expect(
    page.locator("#annotationList .annotation-tags span")
  ).toHaveText(["policy", "argument"]);
  await expect(
    studyFrame.locator('mark[data-workbench-annotation-id="ann_browser_contract"]')
  ).toHaveCount(1);
  await page.click("#toggleAnnotationVisibility");
  await expect(studyFrame.locator("mark[data-workbench-annotation-id]")).toHaveCount(0);
  await page.click("#toggleAnnotationVisibility");
  await expect(studyFrame.locator("mark[data-workbench-annotation-id]")).toHaveCount(1);

  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.locator("#articleList .article-item").first()).toBeVisible();
  await expect(page.locator("#annotationCount")).toHaveText("1");
});

test("selection toolbar quick highlight saves without opening the note drawer", async ({ page }) => {
  let annotations = [];
  await page.route("**/api/annotations?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ annotations, count: annotations.length, article_uid: "" }),
    });
  });
  await page.route("**/api/annotations", async (route) => {
    const payload = route.request().postDataJSON();
    annotations = [
      {
        annotation_id: "ann_browser_highlight",
        article_uid: payload.article_uid,
        paragraph_index: payload.paragraph_index,
        text_kind: payload.text_kind,
        quote: payload.quote,
        start_offset: payload.start_offset,
        end_offset: payload.end_offset,
        color: "argument",
        color_label: "论点",
        note: "",
        tags: [],
        anchor_status: "active",
        created_at: "2026-12-08T12:00:00Z",
        updated_at: "2026-12-08T12:00:00Z",
      },
    ];
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({ annotation: annotations[0] }),
    });
  });

  await waitForStartup(page);
  const studyFramePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await studyFramePromise;
  const english = studyFrame.locator(".english-text").first();
  await english.waitFor();
  await english.scrollIntoViewIfNeeded();
  await english.evaluate((element) => {
    const node = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
    if (!node) throw new Error("no text node");
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(36, node.data.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  });
  await expect(studyFrame.locator(".workbench-annotation-toolbar")).toBeVisible();
  await studyFrame.getByRole("button", { name: "高亮", exact: true }).click();
  await expect(page.locator("#annotationDrawer")).toBeHidden();
  await expect(page.locator("#annotationCount")).toHaveText("1");
  await expect(
    studyFrame.locator('mark[data-workbench-annotation-id="ann_browser_highlight"]')
  ).toHaveCount(1);
});

test("command palette groups results, navigates by keyboard, clears filters, and rebuilds the index", async ({ page }) => {
  let rebuildCalls = 0;
  const row = (kind, label, index) => ({
    id: `browser-search-${kind}`,
    kind,
    kind_label: label,
    title: kind === "article" ? "Mitigation Policy" : `mitigate ${label} ${index}`,
    snippet: "The policy was designed to mitigate a visible risk.",
    article_uid: "",
    article_title: "",
    source: "Browser Journal / 2026",
    year: "2026",
    reading_status: "reading",
    paragraph_index: kind === "paragraph" ? 0 : 0,
    target_id: "mitigate",
    route: kind === "annotation" ? "#/study/browser" : "",
    match_rank: index,
  });
  const results = [
    row("article", "文章", 4),
    row("paragraph", "段落", 1),
    row("vocabulary", "词汇", 3),
    row("pattern", "句型", 3),
    row("mistake", "错题", 3),
    row("annotation", "批注", 3),
  ];
  await page.route("**/api/search/suggest?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        suggestions: [{ text: "mitigate", kind: "vocabulary", kind_label: "词汇" }],
      }),
    });
  });
  await page.route("**/api/search?*", async (route) => {
    const url = new URL(route.request().url());
    const query = url.searchParams.get("q") || "";
    const type = url.searchParams.get("type") || "all";
    const hasResults = query !== "definitely-missing";
    const filtered = hasResults
      ? type === "all"
        ? results
        : results.filter((item) => item.kind === type)
      : [];
    const groups = {
      articles: filtered.filter((item) => item.kind === "article"),
      paragraphs: filtered.filter((item) => item.kind === "paragraph"),
      vocabulary: filtered.filter((item) => item.kind === "vocabulary"),
      patterns: filtered.filter((item) => item.kind === "pattern"),
      mistakes: filtered.filter((item) => item.kind === "mistake"),
      annotations: filtered.filter((item) => item.kind === "annotation"),
    };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        query,
        type,
        groups,
        results: filtered,
        total: filtered.length,
        facets: {
          sources: ["Browser Journal / 2026"],
          years: ["2026"],
          reading_statuses: ["reading"],
        },
        empty_recovery: hasResults
          ? {}
          : { clear_filters: true, rebuild_index: true },
      }),
    });
  });
  await page.route("**/api/search/rebuild", async (route) => {
    rebuildCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ rebuilt: true, index: { ok: true } }),
    });
  });

  await waitForStartup(page);
  await page.keyboard.press("Meta+k");
  const dialog = page.locator("#commandPaletteDialog");
  await expect(dialog).toBeVisible();
  await expect(page.locator("#commandPaletteInput")).toBeFocused();
  await page.locator("#commandPaletteInput").fill("mitigate");
  await expect(page.getByRole("heading", { name: "文章" })).toBeVisible();
  for (const label of ["段落", "词汇", "句型", "错题", "批注"]) {
    await expect(page.locator(".command-result-group h3", { hasText: label })).toBeVisible();
  }
  await expect(page.locator("#commandSuggestions")).toContainText("mitigate");
  await page.locator("#commandPaletteInput").press("ArrowDown");
  await expect(page.locator(".command-search-result").first()).toBeFocused();

  await page.locator("#commandSearchType").selectOption("annotation");
  await expect(page.locator(".command-result-group h3")).toHaveText(["批注"]);
  await page.locator("#commandPaletteInput").fill("definitely-missing");
  await expect(page.locator("#commandSearchEmpty")).toBeVisible();
  await page.click("#emptyClearCommandFilters");
  await expect(page.locator("#commandSearchType")).toHaveValue("all");
  await page.click("#emptyRebuildSearchIndex");
  await expect.poll(() => rebuildCalls).toBe(1);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("command palette paragraph result opens the article and focuses the matching paragraph", async ({ page }) => {
  await waitForStartup(page);
  const firstArticle = await page.evaluate(() => ({
    id: window.state.articles[0].id,
    article_uid: window.state.articles[0].article_uid,
  }));
  await page.route("**/api/search/suggest?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ suggestions: [] }),
    });
  });
  await page.route("**/api/search?*", async (route) => {
    const result = {
      id: "paragraph-result",
      kind: "paragraph",
      kind_label: "段落",
      title: "Mitigation Policy · P2",
      snippet: "A paragraph selected from the full-text index.",
      article_uid: firstArticle.article_uid,
      article_title: "Mitigation Policy",
      source: "Browser Journal / 2026",
      year: "2026",
      reading_status: "unread",
      paragraph_index: 1,
      target_id: "1",
      route: `#/study/${firstArticle.id}`,
      match_rank: 1,
    };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        query: "mitigation",
        groups: {
          articles: [],
          paragraphs: [result],
          vocabulary: [],
          patterns: [],
          mistakes: [],
          annotations: [],
        },
        results: [result],
        total: 1,
        facets: { sources: [], years: [], reading_statuses: [] },
        empty_recovery: {},
      }),
    });
  });

  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.click("#openCommandPalette");
  await page.locator("#commandPaletteInput").fill("mitigation");
  await page.locator(".command-search-result").click();
  const studyFrame = await framePromise;
  await expect(page.locator("#commandPaletteDialog")).toBeHidden();
  await expect(studyFrame.locator(".reading-card").nth(1)).toHaveClass(/focus-flash/);
});

test("command palette dictionary result opens a vocabulary detail even before it is saved", async ({ page }) => {
  await page.route("**/api/search?*", async (route) => {
    const result = {
      id: "dictionary-vocabulary-result",
      kind: "vocabulary",
      kind_label: "词汇",
      title: "mitigate",
      snippet: "缓解；减轻。mitigate risk 表示降低风险。",
      article_uid: "",
      article_title: "",
      source: "本地词典",
      year: "",
      reading_status: "all",
      paragraph_index: 0,
      target_id: "mitigate",
      route: "#/notebook",
      match_rank: 3,
    };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        query: "mitigate",
        groups: {
          articles: [],
          paragraphs: [],
          vocabulary: [result],
          patterns: [],
          mistakes: [],
          annotations: [],
        },
        results: [result],
        total: 1,
        facets: { sources: ["本地词典"], years: [], reading_statuses: [] },
        empty_recovery: {},
      }),
    });
  });
  await page.route("**/api/notebook/items", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [],
        summary: { items: 0, mastered: 0, due_today: 0, patterns: 0 },
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#openCommandPalette");
  await page.locator("#commandPaletteInput").fill("mitigate");
  await page.locator(".command-search-result").click();
  await expect(page.getByRole("heading", { name: "词汇本", exact: true })).toBeVisible();
  await expect(page.locator("#notebookSearchDetail")).toBeVisible();
  await expect(page.locator("#notebookSearchDetail")).toBeFocused();
  await expect(page.locator("#notebookSearchDetailTerm")).toHaveText("mitigate");
  await expect(page.locator("#notebookSearchDetailMeaning")).toContainText("缓解");
});

test("paragraph ask button shows estimate, cites evidence, jumps to a citation, and allows unlimited follow-ups with history", async ({ page }) => {
  await configureBrowserModel(page);
  let estimateCalls = 0;
  let answerCalls = 0;
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations:
          answerCalls > 0
            ? [
                {
                  thread_id: "qa-browser-thread",
                  article_uid: new URL(route.request().url()).searchParams.get(
                    "article_uid"
                  ),
                  paragraph_index: 0,
                  created_at: "2026-12-09T08:00:00+00:00",
                  turns: [
                    {
                      question: "作者为什么在这里改变论证方向？",
                      answer: "测试会话",
                    },
                  ],
                },
              ]
            : [],
        total: answerCalls > 0 ? 1 : 0,
      }),
    });
  });
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      estimateCalls += 1;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          estimated_input_tokens: 240,
          estimated_output_tokens: 1200,
          estimated_cost: 0.00264,
          currency: "USD",
          models: [{ name: "QA Browser Model", model: "qa-browser-v1" }],
        }),
      });
      return;
    }
    answerCalls += 1;
    const followup = Boolean(body.thread_id);
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: "qa-browser-thread",
        turn_id: `qa-browser-turn-${answerCalls}`,
        turn_index: followup ? 1 : 0,
        question: body.question,
        answer: followup
          ? "第二段用 however 把结论限制为有条件成立。[P2]"
          : "作者先用第一段提出风险，再用第二段引入限制。[P1][P2]",
        evidence_paragraphs: followup ? [2] : [1, 2],
        confidence: followup ? "medium" : "high",
        external_context_needed: false,
        reliable: true,
        warning: "",
        cache_hit: false,
        model: "qa-browser-v1",
        model_id: "qa-browser-model",
        usage: { input_tokens: 240, output_tokens: 90, total_tokens: 330 },
        calls: 1,
        estimated_cost: 0.00042,
        currency: "USD",
      }),
    });
  });

  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await expect(studyFrame.getByRole("button", { name: "问这一段" }).first()).toBeVisible();
  await studyFrame.getByRole("button", { name: "问这一段" }).first().click();
  const drawer = page.locator("#qaDrawer");
  await expect(drawer).toBeVisible();
  await expect(page.locator("#qaQuestionInput")).toBeFocused();
  await page.locator("#qaQuestionInput").fill("作者为什么在这里改变论证方向？");
  await expect(page.locator("#qaEstimateText")).toContainText("240 + 1200 tokens");
  await expect(page.locator("#qaEstimateText")).toContainText("USD");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator(".qa-turn")).toHaveCount(1);
  await expect(page.locator(".qa-ai-label")).toContainText("AI 回答");
  await expect(page.locator(".qa-citations button")).toHaveCount(2);
  await page.locator('.qa-citations button[data-qa-evidence="2"]').click();
  await expect(studyFrame.locator(".reading-card").nth(1)).toHaveClass(/focus-flash/);

  await page.locator("#qaQuestionInput").fill("这个限制具体落在哪一段？");
  await expect(page.locator("#qaEstimateText")).toContainText("240 + 1200 tokens");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator(".qa-turn")).toHaveCount(2);
  await expect(page.locator("#qaQuestionInput")).toBeEnabled();
  await page.locator("#qaQuestionInput").fill("这个转折的结论可以迁移到写作中吗？");
  await expect(page.locator("#qaEstimateText")).toContainText("240 + 1200 tokens");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator(".qa-turn")).toHaveCount(3);
  await expect(page.locator("#qaHistoryBar")).toBeVisible();
  await page.click("#newQaConversation");
  await expect(page.locator(".qa-turn")).toHaveCount(0);
  expect(estimateCalls).toBe(3);
  expect(answerCalls).toBe(3);
});

test("question drawer shows the exact selected paragraph before asking", async ({ page }) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  const secondCard = studyFrame.locator(".reading-card").nth(1);
  await secondCard.scrollIntoViewIfNeeded();
  const selectedEnglish = await secondCard.locator(".english-text").textContent();
  const selectedTopic = await secondCard.locator(".paragraph-title-wrap h3").textContent();
  await secondCard.getByRole("button", { name: "问这一段" }).click();
  await expect(page.locator("#qaCurrentParagraph")).toBeVisible();
  await expect(page.locator("#qaCurrentParagraphHeading")).toContainText("P2");
  await expect(page.locator("#qaCurrentParagraphTopic")).toHaveText(selectedTopic.trim());
  await expect(page.locator("#qaParagraphContent")).toBeHidden();
  await expect(page.locator("#qaToggleParagraph")).toHaveText("展开原文");
  expect(
    (await page.locator("#qaCurrentParagraphEn").textContent()).trim()
  ).toBe(selectedEnglish.trim());
  await page.click("#qaToggleParagraph");
  await expect(page.locator("#qaParagraphContent")).toBeVisible();
  await expect(page.locator("#qaToggleParagraph")).toHaveText("收起原文");
  await page.click("#qaLocateCurrentParagraph");
  await expect(secondCard).toHaveClass(/focus-flash/);
});

test("reading paragraph actions are buttons and the translation button toggles content", async ({
  page,
}) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  const card = studyFrame
    .locator(".reading-card")
    .filter({ has: studyFrame.locator(".inline-analysis-panel") })
    .first();
  await card.scrollIntoViewIfNeeded();
  const translation = card.getByRole("button", { name: /中文译文/ });
  await expect(translation).toBeVisible();
  // The fold's own summary is the single control for the paragraph analysis.
  const analysisSummary = card.locator(".inline-analysis-panel > summary");
  await expect(analysisSummary).toBeVisible();
  await expect(analysisSummary).toContainText("本段解析");
  await expect(card.locator("[data-inline-analysis-toggle]")).toHaveCount(0);
  await expect(card.getByRole("button", { name: /练本段表达/ })).toBeVisible();
  await expect(card.getByRole("button", { name: "问这一段" })).toBeVisible();
  expect(await translation.evaluate((element) => element.tagName)).toBe("BUTTON");

  const contentId = await translation.getAttribute("aria-controls");
  const translationContent = studyFrame.locator(`#${contentId}`);
  await expect(translation).toHaveAttribute("aria-expanded", "false");
  await expect(translationContent).toBeHidden();
  await translation.click();
  await expect(translation).toHaveAttribute("aria-expanded", "true");
  await expect(translationContent).toBeVisible();
  await expect(translationContent.locator(".chinese-text")).not.toHaveText("");
});

test("vocabulary paragraph focus temporarily boxes and bolds the source phrase", async ({
  page,
}) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  const term = (
    await studyFrame.locator(".reading-card .inline-term").first().textContent()
  ).trim();
  expect(term).not.toBe("");
  await page.evaluate(
    ({ paragraphIndex, phrase }) => {
      document.querySelector("#studyFrame").contentWindow.postMessage(
        {
          type: "periodical-focus-paragraph",
          paragraph_index: paragraphIndex,
          term: phrase,
        },
        window.location.origin
      );
    },
    { paragraphIndex: 0, phrase: term }
  );
  const highlighted = studyFrame.locator("mark.workbench-term-focus");
  await expect(highlighted).toBeVisible();
  await expect(highlighted).toContainText(term);
  const styles = await highlighted.evaluate((element) => {
    const style = getComputedStyle(element);
    return { fontWeight: style.fontWeight, borderStyle: style.borderStyle };
  });
  expect(Number(styles.fontWeight)).toBeGreaterThanOrEqual(700);
  expect(styles.borderStyle).toBe("solid");
  await expect(highlighted).toHaveCount(0, { timeout: 5000 });
});

test("selected sentence question sends the exact quote and stays focused on that passage", async ({ page }) => {
  await configureBrowserModel(page);
  let estimatedSelection = null;
  let answeredSelection = null;
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      estimatedSelection = body.selection;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          scope: "selected_passage",
          selected_passage: body.selection,
          estimated_input_tokens: 210,
          estimated_output_tokens: 1200,
          estimated_cost: 0.002,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
        }),
      });
      return;
    }
    answeredSelection = body.selection;
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: "qa-selection-thread",
        turn_id: "qa-selection-turn",
        turn_index: 0,
        question: body.question,
        scope: "selected_passage",
        selected_passage: body.selection,
        answer: "这句话先提出政策目标，为下一句转折建立前提。[P1]",
        evidence_paragraphs: [1],
        confidence: "high",
        external_context_needed: false,
        reliable: true,
        warning: "",
        cache_hit: false,
        model: "qa-browser-v1",
        usage: { total_tokens: 300 },
        calls: 1,
        estimated_cost: 0.0004,
        currency: "USD",
      }),
    });
  });

  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  const english = studyFrame.locator(".english-text").first();
  await english.scrollIntoViewIfNeeded();
  const selectedQuote = await english.evaluate((element) => {
    const node = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
    if (!node) throw new Error("no text node");
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(52, node.data.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    return range.toString().replace(/\s+/g, " ").trim();
  });
  await expect(studyFrame.getByRole("button", { name: "提问", exact: true })).toBeVisible();
  await studyFrame.getByRole("button", { name: "提问", exact: true }).click();
  await expect(page.locator("#qaSelectedPassage")).toBeVisible();
  await expect(page.locator("#qaSelectedPassageText")).toHaveText(selectedQuote);
  await expect(page.locator("#qaContextLabel")).toContainText("围绕选区");
  await page.locator("#qaQuestionInput").fill("这句话在论证中起什么作用？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  expect(estimatedSelection.quote).toBe(selectedQuote);
  await page.click("#submitQaQuestion");
  await expect(page.locator("#qaContextLabel")).toContainText("围绕选区");
  await page.locator(".qa-turn-details summary").click();
  await expect(page.locator(".qa-turn-details")).toContainText("选区提问");
  expect(answeredSelection.quote).toBe(selectedQuote);
  await page.click("#qaUseWholeParagraph");
  await expect(page.locator("#qaSelectedPassage")).toBeHidden();
  await expect(page.locator("#qaQuestionInput")).toHaveValue("");
});

test("first and last paragraph selections carry zero-based indexes into questions and highlights", async ({ page }) => {
  await configureBrowserModel(page);
  const estimatePayloads = [];
  let highlightPayload = null;
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    estimatePayloads.push(body);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        cache_hit: false,
        scope: body.selection ? "selected_passage" : "whole_paragraph",
        selected_passage: body.selection || null,
        estimated_input_tokens: 210,
        estimated_output_tokens: 1200,
        estimated_cost: 0.002,
        currency: "USD",
        models: [{ name: "QA Browser Model" }],
      }),
    });
  });
  await page.route("**/api/annotations", async (route) => {
    if (route.request().method() === "POST") {
      highlightPayload = route.request().postDataJSON();
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({ annotation: { id: "ann-browser" }, count: 1 }),
      });
      return;
    }
    const annotations = highlightPayload
      ? [
          {
            annotation_id: "ann-browser",
            article_uid: highlightPayload.article_uid,
            paragraph_index: highlightPayload.paragraph_index,
            text_kind: highlightPayload.text_kind,
            quote: highlightPayload.quote,
            start_offset: highlightPayload.start_offset,
            end_offset: highlightPayload.end_offset,
            color: highlightPayload.color,
            color_label: highlightPayload.color,
            note: "",
            tags: [],
            anchor_status: "active",
            created_at: "2026-12-11T09:00:00+00:00",
            updated_at: "2026-12-11T09:00:00+00:00",
          },
        ]
      : [];
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ annotations, count: annotations.length }),
    });
  });

  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  const cards = studyFrame.locator(".reading-card");
  const cardCount = await cards.count();
  const selectText = (card) =>
    card.locator(".english-text").evaluate((element) => {
      const node = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
      if (!node) throw new Error("no text node");
      const range = document.createRange();
      range.setStart(node, 0);
      range.setEnd(node, Math.min(52, node.data.length));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
      return range.toString().replace(/\s+/g, " ").trim();
    });

  // First paragraph: the estimate must address paragraph index 0, not 1.
  await cards.first().scrollIntoViewIfNeeded();
  await selectText(cards.first());
  const askButton = studyFrame.getByRole("button", { name: "提问", exact: true });
  await expect(askButton).toBeVisible();
  await askButton.click();
  await expect(page.locator("#qaSelectedPassage")).toBeVisible();
  await page.locator("#qaQuestionInput").fill("这句话在说什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await expect.poll(() => estimatePayloads.at(-1)?.paragraph_index).toBe(0);
  await page.click("#closeQaDrawer");

  // Last paragraph: index cardCount - 1, never out of range.
  await cards.nth(cardCount - 1).scrollIntoViewIfNeeded();
  await selectText(cards.nth(cardCount - 1));
  await expect(askButton).toBeVisible();
  await askButton.click();
  await expect(page.locator("#qaSelectedPassage")).toBeVisible();
  await page.locator("#qaQuestionInput").fill("这句话在说什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await expect.poll(() => estimatePayloads.at(-1)?.paragraph_index).toBe(cardCount - 1);
  await page.click("#closeQaDrawer");

  // Quick highlight in the first paragraph: anchored to index 0 and the
  // annotation count badge reflects the saved highlight.
  await cards.first().scrollIntoViewIfNeeded();
  await selectText(cards.first());
  const highlightButton = studyFrame.locator(
    '.workbench-annotation-toolbar [data-annotation-action="highlight"]'
  );
  await expect(highlightButton).toBeVisible();
  await highlightButton.click();
  await expect(page.locator("#toastRegion")).toContainText("高亮已保存");
  await expect.poll(() => highlightPayload?.paragraph_index).toBe(0);
  await expect(page.locator("#annotationCount")).toBeVisible();
  await expect(page.locator("#annotationCount")).toHaveText("1");
});

test("cached paragraph context is replaced when the selection moves to another paragraph", async ({ page }) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  // Open the drawer on P1 so the P1 context gets cached.
  await studyFrame.locator(".reading-card").first().getByRole("button", { name: "问这一段" }).click();
  await expect(page.locator("#qaCurrentParagraphHeading")).toContainText("P1");
  const firstTopic = (await page.locator("#qaCurrentParagraphTopic").textContent()).trim();
  expect(firstTopic).not.toBe("");
  // Now select a sentence in P2 and ask about it.
  const secondCard = studyFrame.locator(".reading-card").nth(1);
  await secondCard.scrollIntoViewIfNeeded();
  const secondTopic = (await secondCard.locator(".paragraph-title-wrap h3").textContent()).trim();
  const selectedQuote = await secondCard.locator(".english-text").evaluate((element) => {
    const node = document.createTreeWalker(element, NodeFilter.SHOW_TEXT).nextNode();
    if (!node) throw new Error("no text node");
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(40, node.data.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    return range.toString().replace(/\s+/g, " ").trim();
  });
  await studyFrame.getByRole("button", { name: "提问", exact: true }).click();
  // The card must now describe P2, not the cached P1 context.
  await expect(page.locator("#qaCurrentParagraphHeading")).toContainText("P2");
  await expect(page.locator("#qaCurrentParagraphTopic")).toHaveText(secondTopic);
  await expect(page.locator("#qaSelectedPassageText")).toHaveText(selectedQuote);
});

test("question drawer recovers from a 409 conversation conflict", async ({ page }) => {
  await configureBrowserModel(page);
  let submits = 0;
  let releaseAnswer;
  const answerGate = new Promise((resolve) => {
    releaseAnswer = resolve;
  });
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          scope: "whole_paragraph",
          selected_passage: null,
          estimated_input_tokens: 180,
          estimated_output_tokens: 1200,
          estimated_cost: 0.002,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
        }),
      });
      return;
    }
    submits += 1;
    if (submits === 1) {
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({ error: "追问必须来自同一篇文章的同一段落。" }),
      });
      return;
    }
    await answerGate;
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: "qa-conflict-recovered-thread",
        turn_id: "qa-conflict-recovered-turn",
        turn_index: 0,
        question: body.question,
        scope: "whole_paragraph",
        selected_passage: null,
        answer: "冲突恢复后的回答。[P1]",
        evidence_paragraphs: [1],
        confidence: "high",
        external_context_needed: false,
        reliable: true,
        warning: "",
        cache_hit: false,
        model: "qa-browser-v1",
        usage: { total_tokens: 300 },
        calls: 1,
        estimated_cost: 0.0004,
        currency: "USD",
      }),
    });
  });
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await studyFrame.locator(".reading-card").first().getByRole("button", { name: "问这一段" }).click();
  await page.locator("#qaQuestionInput").fill("第一段的主要观点是什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator("#qaThread")).toContainText("第一段的主要观点是什么？");
  await expect(page.locator(".qa-ai-answer.is-pending")).toContainText(
    "正在阅读当前段落"
  );
  await expect(page.locator("#submitQaQuestion")).toBeDisabled();
  await expect.poll(() => submits).toBe(2);
  releaseAnswer();
  await expect(page.locator(".qa-turn")).toHaveCount(1);
  await expect(page.locator("#qaThread")).toContainText("冲突恢复后的回答");
  await expect(page.locator("#qaError")).toBeHidden();
  expect(submits).toBe(2);
});

test("question drawer confirms a budget 409 without resetting the conversation", async ({ page }) => {
  await configureBrowserModel(page);
  const answerRequests = [];
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          scope: "whole_paragraph",
          selected_passage: null,
          estimated_input_tokens: 180,
          estimated_output_tokens: 1200,
          estimated_cost: 0.02,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
        }),
      });
      return;
    }
    answerRequests.push(body);
    if (answerRequests.length === 1) {
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({
          error: "预计最坏费用超过预算限制，需要二次确认后才能提交。",
          details: JSON.stringify({
            code: "budget_confirmation_required",
            currency: "USD",
            violations: [
              {
                type: "task_budget",
                currency: "USD",
                budget: 0.01,
                estimated_worst_case: 0.02,
              },
            ],
          }),
        }),
      });
      return;
    }
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: "qa-budget-confirmed-thread",
        turn_id: "qa-budget-confirmed-turn",
        turn_index: 0,
        question: body.question,
        scope: "whole_paragraph",
        selected_passage: null,
        answer: "预算确认后的回答。[P1]",
        evidence_paragraphs: [1],
        confidence: "high",
        external_context_needed: false,
        reliable: true,
        warning: "",
        cache_hit: false,
        model: "qa-browser-v1",
        usage: { total_tokens: 300 },
        calls: 1,
        estimated_cost: 0.0004,
        currency: "USD",
      }),
    });
  });
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await studyFrame.locator(".reading-card").first().getByRole("button", { name: "问这一段" }).click();
  await page.locator("#qaQuestionInput").fill("这段的核心论点是什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  page.once("dialog", async (dialog) => {
    expect(dialog.message()).toContain("仍要确认超预算提交这次问答吗");
    await dialog.accept();
  });
  await page.click("#submitQaQuestion");
  await expect(page.locator(".qa-turn")).toHaveCount(1);
  await expect(page.locator("#qaError")).toBeHidden();
  expect(answerRequests).toHaveLength(2);
  expect(answerRequests[0].options?.budget_confirmed).toBeUndefined();
  expect(answerRequests[1].options?.budget_confirmed).toBe(true);
});

test("article question marks uncited external answer as unreliable", async ({ page }) => {
  await configureBrowserModel(page);
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          estimated_input_tokens: 180,
          estimated_output_tokens: 1200,
          estimated_cost: 0.001,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
        }),
      });
      return;
    }
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: "qa-unreliable-thread",
        turn_id: "qa-unreliable-turn",
        turn_index: 0,
        question: body.question,
        answer: "这类政策在其他国家也有先例。[外部背景]",
        evidence_paragraphs: [],
        confidence: "low",
        external_context_needed: true,
        reliable: false,
        warning: "这条回答未引用原文中的有效段落，结论不可靠，请回到原文核对。",
        cache_hit: false,
        model: "qa-browser-v1",
        usage: { total_tokens: 210 },
        calls: 1,
        estimated_cost: 0.0002,
        currency: "USD",
      }),
    });
  });
  await waitForStartup(page);
  await page.locator("#articleList .article-item").first().click();
  await expect(page.locator("#openQaDrawer")).toBeVisible();
  await page.click("#openQaDrawer");
  await page.locator("#qaQuestionInput").fill("别的国家会采用吗？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator(".qa-context-badge")).toContainText("含外部背景");
  await expect(page.locator(".qa-unreliable-warning")).toContainText("不可靠");
  await expect(page.locator(".qa-unreliable-warning")).toContainText("未引用原文");
});

test("question service failure keeps the article readable and shows retry recovery", async ({ page }) => {
  await configureBrowserModel(page);
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          estimated_input_tokens: 160,
          estimated_output_tokens: 1200,
          estimated_cost: 0.001,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
        }),
      });
      return;
    }
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ error: "模型服务暂时不可用" }),
    });
  });
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await page.click("#openQaDrawer");
  await page.locator("#qaQuestionInput").fill("这一段的核心论点是什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await expect(page.locator("#qaError")).toContainText("原文阅读不会受影响");
  await expect(page.locator("#qaError")).toContainText("重试");
  await expect(studyFrame.locator(".reading-card").first()).toBeVisible();
});

test("mobile command palette uses the full viewport without horizontal overflow", async ({ page }) => {
  await page.route("**/api/search?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        groups: {
          articles: [],
          paragraphs: [],
          vocabulary: [],
          patterns: [],
          mistakes: [],
          annotations: [],
        },
        results: [],
        total: 0,
        facets: { sources: [], years: [], reading_statuses: [] },
        empty_recovery: {},
      }),
    });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForStartup(page);
  await page.click("#openCommandPalette");
  await expect(page.locator("#commandPaletteDialog")).toBeVisible();
  await page.waitForTimeout(220);
  const dimensions = await page.evaluate(() => {
    const dialog = document.querySelector("#commandPaletteDialog").getBoundingClientRect();
    return {
      dialogWidth: dialog.width,
      dialogHeight: dialog.height,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    };
  });
  expect(Math.abs(dimensions.dialogWidth - dimensions.viewportWidth)).toBeLessThanOrEqual(8);
  expect(Math.abs(dimensions.dialogHeight - dimensions.viewportHeight)).toBeLessThanOrEqual(8);
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth + 1);
});

test("mobile article question drawer uses the full viewport without horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForStartup(page);
  await page.click("#openSidebar");
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openQaDrawer");
  await expect(page.locator("#qaDrawer")).toBeVisible();
  const dimensions = await page.evaluate(() => {
    const drawer = document.querySelector("#qaDrawer").getBoundingClientRect();
    return {
      drawerWidth: drawer.width,
      drawerHeight: drawer.height,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    };
  });
  expect(Math.abs(dimensions.drawerWidth - dimensions.viewportWidth)).toBeLessThanOrEqual(8);
  expect(Math.abs(dimensions.drawerHeight - dimensions.viewportHeight + 64)).toBeLessThanOrEqual(8);
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth + 1);
});

test("source import dialog previews URL content before confirming", async ({ page }) => {
  await page.route("**/api/import/url", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        preview: {
          title: "Imported preview article",
          source: "example.com",
          word_count: 34,
          duplicate: false,
          estimated_model_cost: 0,
          staged: true,
          body: "This is a previewed article body.",
        },
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#openImportManager");
  await expect(page.locator("#importsView")).toBeVisible();
  await page.click("#openSourceImportEntry");
  await expect(page.locator("#sourceImportDialog")).toBeVisible();
  await page.fill("#sourceImportUrl", "https://example.com/article");
  await page.click("#previewSourceImport");
  await expect(page.locator(".source-preview-row")).toContainText("Imported preview article");
  await page.click('[data-import-kind="epub"]');
  await expect(page.locator('[data-import-panel="epub"]')).toBeVisible();
});

test("single sidebar entry opens the import manager with JSON, batch, and source actions", async ({
  page,
}) => {
  await waitForStartup(page);
  await expect(page.locator("#openBatchImport, #openSourceImport")).toHaveCount(0);
  await page.click("#openImportManager");
  await expect(page.locator("#importsView")).toBeVisible();
  expect(new URL(page.url()).hash).toBe("#/imports");
  await expect(page.locator(".import-method-card")).toHaveCount(3);
  await expect(page.locator("#importJsonFromManager")).toBeVisible();
  await expect(page.locator("#openBatchImportEntry")).toBeVisible();
  await expect(page.locator("#openSourceImportEntry")).toBeVisible();
  await expect(page.locator("#jsonFileInput")).toHaveAttribute("multiple", "");
  const fileChooserPromise = page.waitForEvent("filechooser");
  await page.click("#importJsonFromManager");
  expect((await fileChooserPromise).isMultiple()).toBeTruthy();

  await page.click("#openBatchImportEntry");
  await expect(page.locator("#batchDialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.click("#openSourceImportEntry");
  await expect(page.locator("#sourceImportDialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("#importsView")).toBeVisible();
});

test("vocabulary notebook exposes expandable writing and spoken alternatives", async ({ page }) => {
  await page.route("**/api/vocabulary/catalog", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            normalized: "hold the line",
            term: "hold the line",
            article_count: 2,
            paragraph_count: 3,
            meanings: ["守住立场"],
            pos: ["phrase"],
            tiers: ["writing_upgrade"],
            occurrences: [
              {
                article_id: "catalog-article",
                article_title: "Catalog article",
                paragraph_index: 2,
              },
            ],
            writing_alternatives: [],
            spoken_alternatives: [],
          },
        ],
        total: 1,
      }),
    });
  });
  await page.route("**/api/notebook/items", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            term: "make a concession",
            lemma: "make a concession",
            meaning: "作出让步",
            pos: "phrase",
            tier: "must_master",
            mastered: true,
            notes: "常见于谈判和论证语境。",
            custom_example:
              "We made a concession on the deadline to keep the talks moving.",
            contexts: [],
            writing_alt: {
              expr: "concede a point",
              usage: "正式写作中用于承认对方某一点。",
              example: "The minister conceded a point during the debate.",
            },
            spoken_alt: {
              expr: "give a little",
              usage: "口语中表示愿意在某个问题上松动。",
              example: "We can give a little on the deadline.",
            },
          },
        ],
        summary: { items: 1, mastered: 1, due_today: 0, patterns: 0 },
      }),
    });
  });
  await waitForStartup(page);
  await page.evaluate(() => window.showNotebookView());
  await expect(page.locator(".notebook-item", { hasText: "hold the line" })).toBeVisible();
  const item = page.locator(".notebook-item", { hasText: "make a concession" });
  await expect(item).toBeVisible();
  await expect(
    item.locator('[data-notebook-mastered="make a concession"]')
  ).toBeChecked();
  await expect(item.locator(".notebook-saved-details")).toContainText(
    "常见于谈判和论证语境"
  );
  await expect(item.locator(".notebook-saved-details")).toContainText(
    "We made a concession"
  );
  await page.locator('[data-notebook-scope="saved"]').click();
  await expect(page.locator(".notebook-item", { hasText: "hold the line" })).toHaveCount(0);
  await expect(item).toBeVisible();
  await page.locator('[data-notebook-scope="all"]').click();
  await expect(page.locator(".notebook-item", { hasText: "hold the line" })).toBeVisible();
  const writingButton = item.getByRole("button", { name: "书面表达" });
  const spokenButton = item.getByRole("button", { name: "口语表达" });
  const beforeHeight = (await item.boundingBox()).height;
  await writingButton.click();
  const popover = page.locator(".vocab-expression-panel[data-vocab-expression-open]");
  await expect(popover).toBeVisible();
  await expect(popover).toContainText("concede a point");
  expect(
    await popover.evaluate((element) => getComputedStyle(element).position)
  ).toBe("fixed");
  const afterHeight = (await item.boundingBox()).height;
  expect(Math.abs(afterHeight - beforeHeight)).toBeLessThanOrEqual(1);
  await expect(writingButton).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(popover).toBeHidden();
  await expect(writingButton).toBeFocused();
  await spokenButton.click();
  await expect(page.locator(".vocab-expression-panel[data-vocab-expression-open]")).toContainText(
    "give a little"
  );
  await expect(writingButton).toHaveAttribute(
    "aria-expanded",
    "false"
  );
});

test("pattern page removes read-along and uses the shared mastery checkbox without incrementing reviews", async ({ page }) => {
  await configureBrowserModel(page);
  const pattern = {
    id: "pattern-browser",
    pattern: "The policy was designed to __X__, but __Y__.",
    slots: ["X", "Y"],
    source_sentence: "The policy was designed to mitigate risk, but its effects varied.",
    mastered: false,
    reviews: 2,
  };
  await page.route("**/api/notebook/patterns/pattern-browser/attempts", async (route) => {
    const body = route.request().postDataJSON();
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        attempt: {
          attempt_id: "pattern-browser-attempt",
          pattern_id: pattern.id,
          user_sentence: body.user_sentence,
          ai_review: {
            score: 0.86,
            feedback: "句型结构完整，替换自然；第二个分句可以再具体一些。",
            correct: true,
            model: "QA Browser Model",
          },
        },
      }),
    });
  });
  await page.route("**/api/notebook/patterns", async (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON();
      if (!body.pattern) {
        await route.fulfill({
          status: 400,
          contentType: "application/json",
          body: JSON.stringify({ error: "缺少句型模板。" }),
        });
        return;
      }
      if (body.id === pattern.id) pattern.mastered = Boolean(body.mastered);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ pattern }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ patterns: [pattern] }),
    });
  });
  await waitForStartup(page);
  await page.evaluate(() => window.showPatternsView());
  await expect(page.locator(".pattern-card")).toContainText("SLOT PRACTICE");
  await expect(page.locator(".pattern-card")).not.toContainText("复习 2 次");
  await expect(page.locator("[data-pattern-imitation]")).toBeVisible();
  await expect(page.locator('[data-pattern-score="pattern-browser"]')).toBeVisible();
  await expect(page.locator(".pattern-speech-row, [data-pattern-rate], [data-pattern-speak]")).toHaveCount(0);
  expect(await page.evaluate(() => typeof window.speakPattern)).toBe("undefined");
  await page.locator('[data-pattern-score="pattern-browser"]').click();
  await expect(page.locator('[data-pattern-error="pattern-browser"]')).toContainText(
    "请先写一句完整英文"
  );
  await page.locator("[data-pattern-imitation]").fill(
    "The campaign was designed to reduce costs, but it delayed delivery."
  );
  await page.locator('[data-pattern-score="pattern-browser"]').click();
  await expect(page.locator("[data-pattern-review]")).toBeVisible();
  await expect(page.locator("[data-pattern-review]")).toContainText("86");
  await expect(page.locator("[data-pattern-review]")).toContainText("句型结构完整");
  const masteryRequest = page.waitForRequest(
    (request) => request.method() === "POST" && request.url().endsWith("/api/notebook/patterns")
  );
  await page.locator('[data-pattern-mastered="pattern-browser"]').check();
  const requestBody = (await masteryRequest).postDataJSON();
  expect(requestBody).toEqual({
    id: "pattern-browser",
    pattern: "The policy was designed to __X__, but __Y__.",
    mastered: true,
  });
  await expect(page.locator('[data-pattern-mastered="pattern-browser"]')).toBeChecked();
  await expect(page.locator(".pattern-card")).not.toContainText("复习 2 次");
  await expect(page.locator("[data-pattern-history]")).toHaveCount(0);
});

test("weekly goals save and render the local guidance report", async ({ page }) => {
  await page.route("**/api/stats/weekly-report?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        period: { week_start: "2026-12-02", week_end: "2026-12-08" },
        goals: { sessions: 3, minutes: 120, vocab_reviews: 40 },
        completion: { sessions: 1, minutes: 22, vocab_reviews: 8 },
        declining_question_types: [],
        repeatedly_forgotten_words: [],
        reread_candidates: [],
        suggestions: [
          {
            rule_id: "declining_type",
            text: "choice 最近正确率低于 60%，重做 5 道该题型。",
            action: { label: "打开", route: "#/notebook" },
          },
        ],
        insufficient_data_reason: "",
        message: "本周报告。",
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await page.locator(".weekly-goal-editor summary").click();
  await expect(page.locator("#weeklyGoalSessions")).toBeVisible();
  await page.fill("#weeklyGoalSessions", "5");
  const requestPromise = page.waitForRequest(
    (request) =>
      request.method() === "PATCH"
      && request.url().includes("/api/stats/weekly-goals")
  );
  await page.click("#saveWeeklyGoals");
  await requestPromise;
  await expect(page.locator("#weeklyReport")).toContainText("1 / 3 篇");
});

test("data center shows diagnostics and migration controls", async ({ page }) => {
  await page.route("**/api/health/data", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ok: true,
        orphan_references: [],
        duplicate_articles: [],
        missing_vocabulary_contexts: [],
        schema_migrations: [{ id: "schema-2", from_schema: 1, to_schema: 2, status: "ready" }],
        invalid_json: [],
        corrupt_copies: [],
        read_only_files: [],
        latest_snapshot: null,
        snapshot_count: 0,
      }),
    });
  });
  await page.route("**/api/data/snapshots?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ snapshots: [], latest: null }),
    });
  });
  await page.route("**/api/trash", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [], count: 0 }),
    });
  });
  await waitForStartup(page);
  await page.click("#openDataSafety");
  await expect(page.locator("#dataSafetyDialog")).toBeVisible();
  await expect(page.locator("#dataDiagnosticsList")).toContainText("孤立引用");
  await expect(page.locator("#dataMigrationSummary")).toContainText("1 个可应用");
});

test("standalone HTML export dialog lists all dictionary modes", async ({ page }) => {
  await page.route("**/api/export/html/options?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: "browser-article",
        filename: "export-article-2026-12-09-offline.html",
        options: [
          { dictionary_mode: "none", available: true, estimated_size_bytes: 120000, offline_ready: true },
          { dictionary_mode: "builtin", available: true, estimated_size_bytes: 8200000, offline_ready: true },
          { dictionary_mode: "custom", available: false, estimated_size_bytes: 120000, offline_ready: false },
        ],
        custom: [],
      }),
    });
  });
  await waitForStartup(page);
  await page.evaluate(() => window.selectArticle(window.state.articles[0].id));
  await page.click("#openHtmlExport");
  await expect(page.locator("#htmlExportDialog")).toBeVisible();
  for (const text of ["不内嵌离线词典", "内嵌内置柯林斯词典", "内嵌自定义词典", "允许在线词典兜底"]) {
    await expect(page.locator("#htmlExportDialog")).toContainText(text);
  }
  await expect(page.locator('input[name="htmlExportMode"]')).toHaveCount(3);
});

test("question drawer locates the paragraph even when the study iframe shows a non-reading tab", async ({ page }) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await studyFrame.locator('.main-tab[data-view="practice"]').click();
  await expect(studyFrame.locator("#view-reading")).not.toHaveClass(/active/);
  await page.evaluate(() => window.openQaDrawer({ paragraphIndex: 1 }));
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await expect(page.locator("#qaCurrentParagraph")).toBeVisible();
  await page.click("#qaLocateCurrentParagraph");
  await expect(studyFrame.locator("#view-reading")).toHaveClass(/active/);
  await expect(studyFrame.locator(".reading-card").nth(1)).toHaveClass(/focus-flash/);
});

test("standalone HTML export downloads the generated file", async ({ page }) => {
  await page.route("**/api/export/html/options?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: "browser-article",
        filename: "browser-export.html",
        options: [
          { dictionary_mode: "none", available: true, estimated_size_bytes: 120000, offline_ready: true },
          { dictionary_mode: "builtin", available: true, estimated_size_bytes: 8200000, offline_ready: true },
          { dictionary_mode: "custom", available: false, estimated_size_bytes: 120000, offline_ready: false },
        ],
        custom: [],
      }),
    });
  });
  await page.route("**/api/export/html", async (route) => {
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        task: {
          task_id: "html_export_browser",
          status: "ready",
          filename: "browser-export.html",
          size_bytes: 12345,
        },
      }),
    });
  });
  await page.route(
    "**/api/export/html/tasks/html_export_browser/download",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/html",
        headers: {
          "Content-Disposition":
            "attachment; filename=\"browser-export.html\"; filename*=UTF-8''browser-export.html",
        },
        body: "<!doctype html><html><body>offline study</body></html>",
      });
    }
  );
  await waitForStartup(page);
  await page.evaluate(() => window.selectArticle(window.state.articles[0].id));
  await page.click("#openHtmlExport");
  await expect(page.locator("#htmlExportDialog")).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.click("#generateHtmlExport");
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("browser-export.html");
  await expect(page.locator("#htmlExportStage")).toContainText("正在下载");
});

test("insights board lists conversations and annotations and jumps back to the article", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: [
          {
            thread_id: "qa_board_thread",
            article_uid: uid,
            paragraph_index: 1,
            created_at: "2026-12-08T12:00:00+00:00",
            turns: [
              {
                turn_id: "qa_board_turn",
                turn_index: 0,
                question: "作者为什么在这里转折？",
                answer: "为了限定前一句的适用范围。[P2]",
                evidence_paragraphs: [2],
                scope: "whole_paragraph",
                selected_passage: null,
                confidence: "high",
                reliable: true,
                warning: "",
                external_context_needed: false,
                cache_hit: false,
                model: "qa-browser-v1",
                model_id: "qa-browser-model",
                estimated_cost: 0.0001,
                currency: "USD",
                created_at: "2026-12-08T12:00:00+00:00",
              },
            ],
          },
        ],
      }),
    });
  });
  await page.route("**/api/annotations/all**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        annotations: [
          {
            annotation_id: "ann_board_1",
            article_uid: uid,
            paragraph_index: 1,
            quote: "board annotation quote",
            note: "看板批注",
            color: "argument",
            color_label: "论点",
            tags: ["board"],
            created_at: "2026-12-08T12:00:00+00:00",
            updated_at: "2026-12-08T12:00:00+00:00",
          },
        ],
        count: 1,
      }),
    });
  });
  await page.route("**/api/qa/thread**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        thread: {
          thread_id: "qa_board_thread",
          article_uid: uid,
          paragraph_index: 1,
          selected_passage: null,
          created_at: "2026-12-08T12:00:00+00:00",
          turns: [
            {
              turn_id: "qa_board_turn",
              turn_index: 0,
              question: "作者为什么在这里转折？",
              answer: "为了限定前一句的适用范围。[P2]",
              evidence_paragraphs: [2],
              scope: "whole_paragraph",
              selected_passage: null,
              confidence: "high",
              reliable: true,
              warning: "",
              external_context_needed: false,
              cache_hit: false,
              model: "qa-browser-v1",
              model_id: "qa-browser-model",
              estimated_cost: 0.0001,
              currency: "USD",
              created_at: "2026-12-08T12:00:00+00:00",
            },
          ],
        },
      }),
    });
  });
  await page.route("**/api/annotations?**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: uid,
        annotations: [
          {
            annotation_id: "ann_board_1",
            article_uid: uid,
            paragraph_index: 1,
            quote: "board annotation quote",
            note: "看板批注",
            color: "argument",
            color_label: "论点",
            tags: ["board"],
            created_at: "2026-12-08T12:00:00+00:00",
            updated_at: "2026-12-08T12:00:00+00:00",
          },
        ],
        count: 1,
      }),
    });
  });
  await page.evaluate(() => window.showInsightsView());
  await expect(page.locator("#insightsView")).toBeVisible();
  await expect(page.locator("#insightsQaList")).toContainText("作者为什么在这里转折");
  await expect(page.locator("#insightsAnnotationList")).toContainText("board annotation quote");
  const locateAnnotation = page.locator(
    "#insightsAnnotationList [data-insights-open-annotation]"
  );
  await expect(locateAnnotation).toHaveAccessibleName("打开并定位批注");
  await expect(locateAnnotation).toHaveText("");
  await expect(locateAnnotation.locator("svg")).toBeVisible();
  await page.locator("#insightsQaList [data-insights-open-conversation]").click();
  await expect(page.locator("#studyView")).toBeVisible();
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await expect(page.locator(".qa-turn")).toHaveCount(1);
  await page.evaluate(() => window.showInsightsView());
  await page.locator("#insightsAnnotationList [data-insights-open-annotation]").click();
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await expect(page.locator("#annotationList .annotation-item")).toHaveCount(1);
});

test("data safety dialog body scrolls when the snapshot list is long", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#openDataSafety");
  await expect(page.locator("#dataSafetyDialog")).toBeVisible();
  const result = await page.evaluate(async () => {
    const list = document.querySelector("#dataSnapshotList");
    let rows = "";
    for (let index = 0; index < 40; index += 1) {
      rows += `<div class="data-safety-row"><span class="data-safety-row-copy"><strong>快照 ${index}</strong><small>详情</small></span></div>`;
    }
    list.innerHTML = rows;
    const body = document.querySelector("#dataSafetyDialog .dialog-body");
    const before = body.scrollTop;
    body.scrollTop = body.scrollHeight;
    await new Promise((resolve) => setTimeout(resolve, 120));
    return {
      scrollHeight: body.scrollHeight,
      clientHeight: body.clientHeight,
      overflowY: getComputedStyle(body).overflowY,
      scrolled: body.scrollTop,
      before,
    };
  });
  expect(result.overflowY).toBe("auto");
  expect(result.scrollHeight).toBeGreaterThan(result.clientHeight);
  expect(result.scrolled).toBeGreaterThan(result.before);
});

test("annotation list writes a local browser mirror for offline reading", async ({ page }) => {
  await waitForStartup(page);
  await page.evaluate(() => window.selectArticle(window.state.articles[0].id));
  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await expect(page.locator("#annotationListSummary")).not.toContainText("正在读取");
  const mirror = await page.evaluate(() => {
    const key = Object.keys(localStorage).find((item) =>
      item.startsWith("periodical_workbench_annotations_v1_")
    );
    return key ? JSON.parse(localStorage.getItem(key)) : null;
  });
  expect(Array.isArray(mirror)).toBe(true);
});

test("learning dashboard consolidates vocabulary cards, patterns, conversations, annotations, and the level card", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  await page.route("**/api/learning-stats", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        stats: {
          summary: {
            learned_article_count: 3,
            article_count: 10,
            reading_average: 62,
            exercise_completion_rate: 48,
            exercise_completed: 12,
            exercise_total: 25,
            vocab_mastery_rate: 31,
            vocab_mastered: 8,
            vocab_total: 26,
            streak_days: 4,
            active_last_7_days: 5,
            articles_with_wrong_answers: 2,
          },
          trend_30_days: [],
          practice_types: [],
          completion_distribution: {},
          high_frequency_unmastered: [],
          writing_expressions: [],
          mastered_but_rare: [],
          repeated_mistakes: [],
          vocabulary: [
            {
              normalized: "mitigate",
              term: "mitigate",
              article_count: 3,
              paragraph_count: 4,
              meanings: ["缓解；减轻"],
              pos: ["verb"],
              tiers: ["must_master"],
              writing_alternatives: [
                {
                  expr: "temper the impact",
                  usage: "用于正式写作中的风险或影响。",
                  example: "The measures tempered the impact of the shock.",
                },
              ],
              spoken_alternatives: [
                {
                  expr: "take the edge off",
                  usage: "口语中表示让负面影响没那么强。",
                  example: "The aid took the edge off the price rise.",
                },
              ],
              occurrences: [
                {
                  article_id: uid,
                  article_title: "Dashboard article",
                  paragraph_index: 2,
                  term: "mitigate",
                  meaning: "缓解；减轻",
                  tier: "must_master",
                },
              ],
            },
          ],
          generated_at: "2026-12-09T10:00:00+00:00",
        },
      }),
    });
  });
  await page.route("**/api/stats/overview", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        overview: {
          level: {
            level: 12,
            max_level: 999,
            xp: 2400,
            progress: 0.42,
            xp_to_next: 230,
          },
          accuracy_by_type_7d: {},
          weekly_report: null,
        },
      }),
    });
  });
  await page.route("**/api/notebook/items", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            term: "sage",
            lemma: "sage",
            meaning: "智者；贤哲",
            pos: "noun",
            phonetic: "/seɪdʒ/",
            tier: "writing_upgrade",
            mastered: false,
            notes: "用于描述经验丰富的人。",
            contexts: [
              {
                article_id: uid,
                article_title: "Dashboard article",
                paragraph: 3,
                sentence: "The sage advice came too late.",
              },
            ],
          },
        ],
        summary: { items: 1, mastered: 0, due_today: 1, patterns: 1 },
      }),
    });
  });
  await page.route("**/api/notebook/patterns", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        patterns: [
          {
            id: "pattern_stats_1",
            pattern: "__X__ is not so much __Y__ as __Z__.",
            slots: [{ name: "X" }, { name: "Y" }, { name: "Z" }],
            source_sentence: "Success is not so much luck as preparation.",
            usage: "用 not so much ... as ... 做对比判断。",
            mastered: false,
            reviews: 2,
          },
        ],
      }),
    });
  });
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: [
          {
            thread_id: "stats_qa_thread",
            article_uid: uid,
            paragraph_index: 1,
            created_at: "2026-12-09T08:00:00+00:00",
            turns: [
              {
                question: "作者为什么要用让步？",
                answer: "让步让结论显得更有条件。[P2]",
                created_at: "2026-12-09T08:00:00+00:00",
              },
            ],
          },
        ],
      }),
    });
  });
  await page.route("**/api/annotations/all**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        annotations: [
          {
            annotation_id: "stats_annotation_1",
            article_uid: uid,
            paragraph_index: 1,
            quote: "The evidence remains limited.",
            note: "证据有限是核心限制。",
            color_label: "证据",
            tags: ["evidence"],
            created_at: "2026-12-09T08:00:00+00:00",
            updated_at: "2026-12-09T08:00:00+00:00",
          },
        ],
        count: 1,
      }),
    });
  });
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningView")).toBeVisible();
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningSummary .learning-summary-card")).toHaveCount(4);
  await expect(page.locator("#learningNextHeading")).toContainText("复习");
  await expect(
    page.locator("#openNotebook, #openPatterns, #openInsightsBoard")
  ).toHaveCount(0);
  await expect(page.locator("#vocabularyCardGrid .vocab-card")).toHaveCount(2);
  await expect(page.locator("#statsPatternGrid .stats-pattern-card")).toHaveCount(1);
  await expect(page.locator("#statsQaList .stats-qa-card")).toHaveCount(1);
  await expect(page.locator("#statsAnnotationList .stats-annotation-card")).toHaveCount(1);
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  const statsLocateAnnotation = page.locator(
    "#statsAnnotationList [data-stats-annotation-open]"
  );
  await expect(statsLocateAnnotation).toHaveAttribute(
    "aria-label",
    "打开并定位批注"
  );
  await expect(statsLocateAnnotation).toHaveText("");
  await page.locator('[data-learning-library-tab="annotations"]').click();
  await expect(page.locator("#learningPanelAnnotations")).toBeVisible();
  await expect(statsLocateAnnotation).toHaveAccessibleName("打开并定位批注");
  await expect(statsLocateAnnotation.locator("svg")).toBeVisible();
  await page.locator('[data-learning-library-tab="vocabulary"]').click();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  const mitigateCard = page.locator("#vocabularyCardGrid .vocab-card", { hasText: "mitigate" });
  await expect(mitigateCard.getByRole("button", { name: "书面表达" })).toBeVisible();
  await expect(mitigateCard.getByRole("button", { name: "口语表达" })).toBeVisible();
  await mitigateCard.getByRole("button", { name: "书面表达" }).click();
  const expressionPopover = page.locator(
    ".vocab-expression-panel[data-vocab-expression-open]"
  );
  await expect(expressionPopover).toContainText("temper the impact");
  expect(
    await expressionPopover.evaluate((element) => getComputedStyle(element).position)
  ).toBe("fixed");
  expect(await expressionPopover.evaluate((element) => element.parentElement === document.body)).toBe(
    true
  );
  await expect(mitigateCard.getByRole("button", { name: "书面表达" })).toHaveAttribute(
    "aria-expanded",
    "true"
  );
  await mitigateCard.getByRole("button", { name: "口语表达" }).click();
  await expect(expressionPopover).toContainText("take the edge off");
  await expect(mitigateCard.getByRole("button", { name: "书面表达" })).toHaveAttribute(
    "aria-expanded",
    "false"
  );
  await expect(page.locator("#learningView table")).toHaveCount(0);
  const sageCard = page.locator("#vocabularyCardGrid .vocab-card", { hasText: "sage" });
  await expect(sageCard).toBeVisible();
  await expect(page.locator("[data-stats-vocab-notebook]")).toHaveCount(0);
  await expect(page.locator("#statsOpenNotebook")).toHaveAccessibleName(
    "打开完整词汇本"
  );
  await page.locator("#statsOpenNotebook").click();
  await expect(page.locator("#notebookView")).toBeVisible();
  expect(new URL(page.url()).hash).toBe("#/notebook");
  await expect(page.locator("#notebookSearch")).toHaveValue("");
  await expect(page.locator('[data-notebook-scope="all"]')).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  await page.locator("#notebookSearch").fill("sage");
  await expect(
    page
      .locator(".notebook-item.is-saved .notebook-term strong")
      .filter({ hasText: /^sage$/ })
  ).toBeVisible();
});

test("learning map paginates conversations and annotations while leading with annotation text", async ({
  page,
}) => {
  await waitForStartup(page);
  const article = await page.evaluate(() => ({
    id: window.state.articles[0].article_uid || window.state.articles[0].id,
    title: window.articleTitle(window.state.articles[0]),
  }));
  const conversations = Array.from({ length: 13 }, (_, index) => ({
    thread_id: `qa_page_${index}`,
    article_uid: article.id,
    paragraph_index: index % 3,
    created_at: `2026-12-${String(20 - index).padStart(2, "0")}T08:00:00+00:00`,
    turns: [
      {
        question: `分页问题 ${index}`,
        answer: `分页回答 ${index}`,
        created_at: "2026-12-09T08:00:00+00:00",
      },
    ],
  }));
  const annotations = Array.from({ length: 13 }, (_, index) => ({
    annotation_id: `ann_page_${index}`,
    article_uid: article.id,
    paragraph_index: index % 3,
    quote: `Annotation evidence ${index}`,
    note: `批注说明 ${index}`,
    color_label: "证据",
    tags: ["evidence"],
    created_at: "2026-12-09T08:00:00+00:00",
    updated_at: "2026-12-09T08:00:00+00:00",
  }));
  const offsets = { conversations: [], annotations: [] };
  await page.route("**/api/qa/history**", async (route) => {
    const url = new URL(route.request().url());
    const limit = Number(url.searchParams.get("limit")) || 12;
    const offset = Number(url.searchParams.get("offset")) || 0;
    offsets.conversations.push(offset);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: conversations.slice(offset, offset + limit),
        total: conversations.length,
        limit,
        offset,
      }),
    });
  });
  await page.route("**/api/annotations/all**", async (route) => {
    const url = new URL(route.request().url());
    const limit = Number(url.searchParams.get("limit")) || 12;
    const offset = Number(url.searchParams.get("offset")) || 0;
    offsets.annotations.push(offset);
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        annotations: annotations.slice(offset, offset + limit),
        count: Math.min(limit, annotations.length - offset),
        total: annotations.length,
        limit,
        offset,
      }),
    });
  });

  await page.click("#learningStatsButton");
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#statsQaList .stats-qa-card")).toHaveCount(12);
  await expect(
    page.locator("#statsAnnotationList .stats-annotation-card")
  ).toHaveCount(12);
  await expect(page.locator("#statsQaPagination")).toContainText("1–12 / 共 13 条");
  await expect(page.locator("#statsAnnotationPagination")).toContainText(
    "1–12 / 共 13 条"
  );
  await expect(
    page.locator('#learningPanelConversations [data-stats-open-conversations]')
  ).toHaveText(/打开完整对话/);

  await page.locator('[data-learning-library-tab="annotations"]').click();
  await expect(page.locator("#learningPanelAnnotations")).toBeVisible();
  const firstAnnotation = page
    .locator("#statsAnnotationList .stats-annotation-card")
    .first();
  const firstAnnotationText = await firstAnnotation.innerText();
  expect(firstAnnotationText.indexOf("Annotation evidence 0")).toBe(0);
  expect(firstAnnotationText.indexOf(article.title)).toBeGreaterThan(
    firstAnnotationText.indexOf("Annotation evidence 0")
  );

  await page.locator('[data-learning-library-tab="conversations"]').click();
  await expect(page.locator("#learningPanelConversations")).toBeVisible();
  await page
    .locator('#statsQaPagination [data-stats-feed-page="2"]')
    .click();
  await expect(page.locator("#statsQaList .stats-qa-card")).toHaveCount(1);
  await expect(page.locator("#statsQaList")).toContainText("分页问题 12");
  expect(offsets.conversations).toContain(12);

  await page.locator('[data-learning-library-tab="annotations"]').click();
  await expect(page.locator("#learningPanelAnnotations")).toBeVisible();
  await page
    .locator('#statsAnnotationPagination [data-stats-feed-page="2"]')
    .click();
  await expect(
    page.locator("#statsAnnotationList .stats-annotation-card")
  ).toHaveCount(1);
  await expect(page.locator("#statsAnnotationList")).toContainText(
    "Annotation evidence 12"
  );
  expect(offsets.annotations).toContain(12);
});

test("learning map keeps its fixed information order after reload", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  const overviewOrder = await page.evaluate(() =>
    [...document.querySelector("#learningOverviewPanel").children]
      .filter((element) => !element.hidden)
      .map((element) => element.className)
  );
  expect(overviewOrder[0]).toContain("learning-command");
  expect(overviewOrder[1]).toContain("learning-progress-section");
  expect(overviewOrder[2]).toContain("learning-momentum-grid");
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.locator("#articleList .article-item").first()).toBeVisible();
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningSummary .learning-summary-card")).toHaveCount(4);
  await expect(page.locator(".stats-drag-handle, [data-stats-resize]")).toHaveCount(0);
});

test("learning map sections remain in normal flow without overlap or horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 1000 });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningSummary .learning-summary-card")).toHaveCount(4);
  await page.waitForTimeout(300);
  const layout = await page.evaluate(() => {
    const overview = document.querySelector("#learningOverviewPanel");
    const sections = [...overview.children]
      .filter((element) => !element.hidden && element.getBoundingClientRect().height)
      .map((element) => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom };
      });
    let overlaps = 0;
    for (let left = 0; left < sections.length; left += 1) {
      for (let right = left + 1; right < sections.length; right += 1) {
        const vertical =
          Math.min(sections[left].bottom, sections[right].bottom) -
          Math.max(sections[left].top, sections[right].top);
        if (vertical > 2) overlaps += 1;
      }
    }
    return {
      overlaps,
      documentWidth: document.documentElement.scrollWidth,
      viewportWidth: document.documentElement.clientWidth,
      canvasWidth: document.querySelector("#learningMapCanvas").scrollWidth,
      canvasClientWidth: document.querySelector("#learningMapCanvas").clientWidth,
    };
  });
  expect(layout.overlaps).toBe(0);
  expect(layout.documentWidth).toBeLessThanOrEqual(layout.viewportWidth + 1);
  expect(layout.canvasWidth).toBeLessThanOrEqual(layout.canvasClientWidth + 1);

  const drawer = page.locator(".learning-signal-drawer");
  await drawer.scrollIntoViewIfNeeded();
  await drawer.locator("summary").click();
  await expect(drawer).toHaveAttribute("open", "");
  await expect(drawer.locator(".learning-signal-grid article")).toHaveCount(4);
});

test("learning map keeps the daily route and knowledge library on mobile without horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 1000 });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator("#learningNextHeading")).toBeVisible();
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  const dimensions = await page.evaluate(() => ({
    documentWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    canvasWidth: document.querySelector("#learningMapCanvas").scrollWidth,
    canvasClientWidth: document.querySelector("#learningMapCanvas").clientWidth,
  }));
  expect(dimensions.documentWidth).toBeLessThanOrEqual(
    dimensions.viewportWidth + 1
  );
  expect(dimensions.canvasWidth).toBeLessThanOrEqual(
    dimensions.canvasClientWidth + 1
  );
});

test("learning map switches between overview and task-oriented library tabs", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningLevelRow .level-card")).toHaveCount(1);
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  await page.locator('[data-learning-library-tab="patterns"]').click();
  await expect(page.locator("#learningPanelPatterns")).toBeVisible();
  await expect(page.locator("#learningPanelVocabulary")).toBeHidden();
  await page.locator("#learningOverviewTab").click();
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningLibraryPanel")).toBeHidden();
  await expect(page.locator('[data-stats-filter]')).toHaveCount(0);
});

test("data center migration preview calls the preview endpoint without the old missing-route error", async ({ page }) => {
  let previewCalls = 0;
  await page.route("**/api/health/data", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ok: true,
        latest_snapshot: null,
        read_only_files: [],
        corrupt_copies: [],
        invalid_json: [],
        orphan_references: [],
        duplicate_articles: [],
        missing_vocabulary_contexts: [],
        schema_migrations: [
          { id: "schema-2", from_schema: 1, to_schema: 2, status: "ready" },
        ],
      }),
    });
  });
  await page.route("**/api/data/snapshots?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ snapshots: [], latest: null, policy: {} }),
    });
  });
  await page.route("**/api/trash", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [], count: 0 }),
    });
  });
  await page.route("**/api/data/migrations/preview", async (route) => {
    previewCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        migration: {
          from_schema: 1,
          to_schema: 2,
          changes: [{ detail: "写入 schema 版本标记。" }],
        },
        token: "migration-preview-token",
      }),
    });
  });
  page.on("dialog", (dialog) => dialog.dismiss());
  await waitForStartup(page);
  await page.click("#openDataSafety");
  await expect(page.locator("#dataSafetyDialog")).toBeVisible();
  await expect(page.locator("#previewDataMigration")).toBeEnabled();
  await page.click("#previewDataMigration");
  await expect.poll(() => previewCalls).toBe(1);
  await expect(page.locator(".toast.is-error, .toast.error")).toHaveCount(0);
});

test("learning map keeps the level showcase, vocabulary search, and weekly goals focused", async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 1000 });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await expect(page.locator("#learningLevelRow .level-card")).toHaveCount(1);
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator(".vocabulary-tools .vocabulary-search")).toBeVisible();
  await expect(page.locator(".vocabulary-filter-group .vocabulary-select")).toHaveCount(2);
  await expect(page.locator("#statsVocabularyReview")).toBeVisible();
  await expect(page.locator("#exportVocabulary")).toBeVisible();
  await page.locator("#learningOverviewTab").click();
  await page.locator(".weekly-goal-editor summary").click();
  await expect(page.locator(".weekly-goals .weekly-goal")).toHaveCount(3);
  const inputTops = await page.evaluate(() =>
    [...document.querySelectorAll(".weekly-goals .weekly-goal input")].map(
      (input) => Math.round(input.getBoundingClientRect().top)
    )
  );
  expect(Math.max(...inputTops) - Math.min(...inputTops)).toBeLessThanOrEqual(2);
  await page.click("#topbarNewStudy");
  await expect(page.locator("#analysisDialog")).toBeVisible();
  await expect(page.locator("#analysisDialog .contract-card")).toHaveCount(0);
  await expect(page.locator("#analysisDialog")).not.toContainText("本次会生成");
});

test("settings dialog groups controls into navigable sections", async ({ page }) => {
  await waitForStartup(page);
  await page.click("#openSettings");
  await expect(page.locator("#settingsDialog")).toBeVisible();
  await expect(page.locator(".settings-nav [data-settings-target]")).toHaveCount(7);
  await expect(page.locator("#settingsLibrary")).toBeVisible();
  await expect(page.locator("#settingsModels")).toBeHidden();
  await expect(page.locator("#settingsLibrary .inline-check")).toHaveCount(0);
  await page.click('[data-settings-target="settingsBilling"]');
  await expect(page.locator('[data-settings-target="settingsBilling"]')).toHaveClass(
    /is-active/
  );
  await expect(page.locator("#settingsBilling")).toBeVisible();
  await expect(page.locator("#settingsLibrary")).toBeHidden();
  await expect(page.locator('[data-settings-target="settingsBilling"]')).toHaveAttribute(
    "aria-selected",
    "true"
  );
  for (const id of [
    "settingsLibrary",
    "settingsAppearance",
    "settingsLearning",
    "settingsModels",
    "settingsBilling",
    "settingsNotifications",
    "settingsSafety",
  ]) {
    await expect(page.locator(`#${id}`)).toHaveCount(1);
  }
  await page.click('[data-settings-target="settingsAppearance"]');
  await expect(page.locator("#fontSizeControl [role='radio']")).toHaveCount(3);
  await expect(page.locator("#fontSizeControl")).toContainText("小");
  await expect(page.locator("#fontSizeControl")).toContainText("中");
  await expect(page.locator("#fontSizeControl")).toContainText("大");
  await expect(page.locator("#motionControl [role='radio']")).toHaveCount(2);
  await expect(page.locator("#motionControl")).toContainText("开");
  await expect(page.locator("#motionControl")).toContainText("关");
  const fontSizeBox = await page.locator("#fontSizeControl").boundingBox();
  const motionBox = await page.locator("#motionControl").boundingBox();
  expect(motionBox.width).toBeLessThan(fontSizeBox.width);
  expect(motionBox.width).toBeLessThanOrEqual(180);
  for (const box of await page.locator("#motionControl [role='radio']").evaluateAll(
    (buttons) => buttons.map((button) => button.getBoundingClientRect().width)
  )) {
    expect(box).toBeGreaterThanOrEqual(78);
  }
  await page.click('[data-settings-target="settingsLearning"]');
  await expect(page.locator("#defaultAnalysisDepthControl [role='radio']")).toHaveCount(3);
  await expect(page.locator("#maxParallelSegments")).toHaveValue("3");
});

test("model center follows configuration order and makes the top card the primary model", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const models = ["alpha", "bravo", "charlie"].map((name, index) => ({
      id: `model-${name}`,
      name: name[0].toUpperCase() + name.slice(1),
      baseUrl: "https://example.invalid/v1",
      model: `${name}-model`,
      apiMode: "chat",
      apiKey: `key-${name}`,
      apiKeyStorage: "none",
      fallbackPriority: index,
      inputPrice: index + 1,
      outputPrice: index + 2,
      currency: "USD",
    }));
    localStorage.setItem(
      "periodical_workbench_models_v1",
      JSON.stringify({ version: 1, selectedId: "model-alpha", models })
    );
  });
  await waitForStartup(page);
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsModels"]');
  await expect(page.locator("#modelLibraryView")).toBeVisible();
  await expect(page.locator("#modelEditorSheet")).toBeHidden();
  await expect(page.locator(".model-workflow-step")).toHaveCount(3);
  await expect(page.locator("#modelProfileList .model-profile-card")).toHaveCount(3);
  await expect(page.locator("#modelProfileList .model-profile-card").first()).toContainText(
    "主模型"
  );

  await page
    .locator('[data-model-id="model-charlie"] [data-move-direction="up"]')
    .click();
  await page
    .locator('[data-model-id="model-charlie"] [data-move-direction="up"]')
    .click();
  await expect(page.locator("#modelProfileList .model-profile-card").first()).toHaveAttribute(
    "data-model-id",
    "model-charlie"
  );
  await expect(page.locator("#quickModelSwitch")).toHaveValue("model-charlie");

  await page.locator('[data-model-id="model-bravo"]').dragTo(
    page.locator('[data-model-id="model-charlie"]'),
    { targetPosition: { x: 80, y: 2 } }
  );
  const order = await page.evaluate(() => window.state.models.map((model) => model.id));
  expect(order).toEqual(["model-bravo", "model-charlie", "model-alpha"]);
  await page.locator("#modelProfileList .model-profile-main").first().click();
  await expect(page.locator("#modelLibraryView")).toBeHidden();
  await expect(page.locator("#modelEditorSheet")).toBeVisible();
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();
  const storedOrder = await page.evaluate(() =>
    JSON.parse(localStorage.getItem("periodical_workbench_models_v1")).models.map(
      (model) => model.id
    )
  );
  expect(storedOrder).toEqual(["model-bravo", "model-charlie", "model-alpha"]);
});

test("additional workspace preferences persist after saving settings", async ({ page }) => {
  await waitForStartup(page);

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsAppearance"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await page.locator('#motionControl [data-motion="reduced"]').click();
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();
  await expect(page.locator("html")).toHaveAttribute("data-motion", "reduced");

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLearning"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await page.locator('#defaultAnalysisDepthControl [data-default-depth="advanced"]').click();
  // Practice volume is a segmented level control now.
  await page.locator('#defaultExerciseLevelControl [data-level="many"]').click();
  await expect(
    page.locator('#defaultExerciseLevelControl [data-level="many"]')
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    page.locator('#defaultExerciseLevelControl [data-level="medium"]')
  ).toHaveAttribute("aria-checked", "false");
  // Focus presets: two selected stay enabled, the third still selects, and
  // everything else disables at the cap of three.
  await page
    .locator('[data-focus-preset-group="settings"] [data-focus-preset="kaoyan"]')
    .click();
  await page
    .locator('[data-focus-preset-group="settings"] [data-focus-preset="ielts_reading"]')
    .click();
  await expect(
    page.locator('[data-focus-preset-group="settings"] [data-focus-preset="kaoyan"]')
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.locator('[data-focus-preset-group="settings"] [data-focus-preset="cet6"]')
  ).toBeEnabled();
  await page
    .locator('[data-focus-preset-group="settings"] [data-focus-preset="cet4"]')
    .click();
  await expect(
    page.locator('[data-focus-preset-group="settings"] [data-focus-preset="cet6"]')
  ).toBeDisabled();
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsNotifications"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await page.uncheck("#notifyJobFailures");
  await page.check("#systemNotifications");
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLibrary"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await page.selectOption("#managementPageSizeSelect", "20");
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();

  const saved = await page.evaluate(() => ({
    motion: document.documentElement.dataset.motion,
    depth: window.state.defaultAnalysisDepth,
    exerciseLevel: window.state.defaultExerciseLevel,
    focusPresets: window.state.defaultFocusPresets,
    pageSize: window.state.managementPageSize,
    notifyJobFailures: window.state.route.notifyJobFailures,
    systemNotifications: window.state.route.systemNotifications,
  }));
  expect(saved).toEqual({
    motion: "reduced",
    depth: "advanced",
    exerciseLevel: "many",
    focusPresets: ["kaoyan", "ielts_reading", "cet4"],
    pageSize: 20,
    notifyJobFailures: false,
    systemNotifications: true,
  });

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLearning"]');
  await expect(
    page.locator('#defaultAnalysisDepthControl [data-default-depth="advanced"]')
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    page.locator('#defaultExerciseLevelControl [data-level="many"]')
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    page.locator('[data-focus-preset-group="settings"] [data-focus-preset="kaoyan"]')
  ).toHaveAttribute("aria-pressed", "true");
  const stored = await page.evaluate(() => ({
    level: localStorage.getItem("periodical_workbench_default_exercise_level_v1"),
    presets: JSON.parse(
      localStorage.getItem("periodical_workbench_default_focus_presets_v1") || "[]"
    ),
  }));
  expect(stored).toEqual({ level: "many", presets: ["kaoyan", "ielts_reading", "cet4"] });

  // The saved defaults, not the last per-article choice, prefill a new close reading.
  await page.locator("#settingsDialog .dialog-footer [data-close-dialog]").click();
  await page.click("#topbarNewStudy");
  await expect(
    page.locator('#exerciseLevelControl [data-level="many"]')
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    page.locator('[data-focus-preset-group="analysis"] [data-focus-preset="kaoyan"]')
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.locator('#analysisDepthControl [aria-checked="true"]')
  ).toHaveAttribute("data-depth", "advanced");
});

test("exercise level and focus presets reach the analysis request body", async ({ page }) => {
  await configureBrowserModel(page);
  let requestBody = null;
  await page.route("**/api/analyze-jobs", async (route) => {
    if (route.request().method() === "POST") {
      requestBody = JSON.parse(route.request().postData() || "{}");
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          job: {
            id: "level-contract-job",
            status: "queued",
            stage: "排队中",
            model: "qa-browser-v1",
            model_chain: [
              { name: "QA Browser Model", model: "qa-browser-v1" },
            ],
            article: null,
            created_at: "2026-12-11T09:00:00+00:00",
            progress: 0,
            warnings: [],
            repair_fields: [],
            repair_diffs: [],
            repairs: [],
          },
        }),
      });
    } else {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ jobs: [], batches: [], queue_paused: false }),
      });
    }
  });
  await waitForStartup(page);
  await page.click("#topbarNewStudy");
  await page.locator('#exerciseLevelControl [data-level="few"]').click();
  await expect(
    page.locator('#exerciseLevelControl [data-level="few"]')
  ).toHaveAttribute("aria-checked", "true");
  await page
    .locator('[data-focus-preset-group="analysis"] [data-focus-preset="kaoyan"]')
    .click();
  await page
    .locator('[data-focus-preset-group="analysis"] [data-focus-preset="ielts_reading"]')
    .click();
  await expect(
    page.locator('[data-focus-preset-group="analysis"] [data-focus-preset="kaoyan"]')
  ).toHaveAttribute("aria-pressed", "true");
  await page
    .locator('[data-focus-preset-group="analysis"] [data-focus-preset="cet4"]')
    .click();
  await expect(
    page.locator('[data-focus-preset-group="analysis"] [data-focus-preset="cet6"]')
  ).toBeDisabled();
  await page
    .locator("#articleText")
    .fill(
      "This is a complete English article paragraph used for contract testing. ".repeat(4)
    );
  await page.click("#generateStudy");
  await expect.poll(() => requestBody).not.toBeNull();
  expect(requestBody.options.exercise_level).toBe("few");
  expect(requestBody.options.focus_presets).toEqual(["kaoyan", "ielts_reading", "cet4"]);
  expect(requestBody.options.exercise_count).toBeUndefined();
  expect(requestBody.options.focus).toBe("");
});

test("settings auto-save persists changes without pressing save and keeps the dialog open", async ({
  page,
}) => {
  await waitForStartup(page);
  // A fresh install falls back to the documented defaults, not the clamp floor.
  await page.click("#topbarNewStudy");
  await expect(
    page.locator('#exerciseLevelControl [data-level="medium"]')
  ).toHaveAttribute("aria-checked", "true");
  await page.locator("#analysisDialog .dialog-close").click();
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsAppearance"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await expect(page.locator("#settingsAutoSaveStatus")).toContainText("自动保存");
  await page.locator('#motionControl [data-motion="reduced"]').click();
  await expect(page.locator("#settingsAutoSaveStatus")).toContainText("已自动保存", {
    timeout: 10_000,
  });
  await expect(page.locator("#settingsDialog")).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-motion", "reduced");
  // The footer label is unified across every settings section.
  await page.click('.settings-nav [data-settings-target="settingsModels"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
  await expect(page.locator("#modelLibraryView")).toBeVisible();
  await expect(page.locator("#modelEditorSheet")).toBeHidden();
  if (await page.locator("#modelProfileList .model-profile-main").count()) {
    await page.locator("#modelProfileList .model-profile-main").first().click();
  } else {
    await page.click("#addModelButton");
  }
  await expect(page.locator(".settings-output-panel")).toContainText("大模型上下文与输出");
  await expect(page.locator("#maxTokens")).toBeVisible();
  await expect(page.locator("#contextWindow")).toBeVisible();
  await page.click('.settings-nav [data-settings-target="settingsLibrary"]');
  await expect(page.locator("#saveSettingsButton")).toHaveText("保存");
});


test("incomplete model configuration does not block learning defaults", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem(
      "periodical_workbench_models_v1",
      JSON.stringify({
        version: 1,
        selectedId: "incomplete-model",
        models: [
          {
            id: "incomplete-model",
            name: "尚未完成的模型",
            baseUrl: "",
            model: "",
            apiKeyStorage: "none",
            fallbackPriority: 0,
          },
        ],
      })
    );
    localStorage.setItem("periodical_workbench_analysis_depth_v1", "standard");
    // The legacy exact-count key migrates to the level key on startup.
    localStorage.setItem("periodical_workbench_default_exercise_count_v1", "14");
  });
  await waitForStartup(page);
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLearning"]');
  await page.locator('#defaultAnalysisDepthControl [data-default-depth="advanced"]').click();
  await page.locator('#defaultExerciseLevelControl [data-level="many"]').click();
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();
  const saved = await page.evaluate(() => ({
    depth: localStorage.getItem(
      "periodical_workbench_default_analysis_depth_v1"
    ),
    exerciseLevel: localStorage.getItem(
      "periodical_workbench_default_exercise_level_v1"
    ),
    legacyCount: localStorage.getItem(
      "periodical_workbench_default_exercise_count_v1"
    ),
  }));
  expect(saved).toEqual({ depth: "advanced", exerciseLevel: "many", legacyCount: null });

  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLearning"]');
  await expect(
    page.locator('#defaultAnalysisDepthControl [data-default-depth="advanced"]')
  ).toHaveAttribute("aria-checked", "true");
  await expect(
    page.locator('#defaultExerciseLevelControl [data-level="many"]')
  ).toHaveAttribute("aria-checked", "true");
});

test("data center previews restore file actions and delete targets before confirmation", async ({ page }) => {
  const snapshot = {
    id: "snap_preview_test",
    label: "daily",
    created_at: "2026-12-09T09:00:00+00:00",
    file_count: 4,
    total_bytes: 4096,
  };
  await page.route("**/api/health/data", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ok: true,
        latest_snapshot: snapshot,
        read_only_files: [],
        corrupt_copies: [],
        invalid_json: [],
        orphan_references: [],
        duplicate_articles: [],
        missing_vocabulary_contexts: [],
        schema_migrations: [],
      }),
    });
  });
  await page.route("**/api/data/snapshots?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        snapshots: [snapshot],
        latest: snapshot,
        policy: { daily_keep: 7, total_keep: 24 },
      }),
    });
  });
  await page.route("**/api/trash", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            trash_id: "trash_preview_test",
            title: "待删除文章",
            file_name: "deleted-article.json",
            source: "精读文章库",
            deleted_at: "2026-12-09T09:00:00+00:00",
            size: 2048,
            original_path: "data/trash/deleted-article.json",
          },
        ],
        count: 1,
      }),
    });
  });
  await page.route("**/api/data/restore/preview", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 350));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        snapshot,
        token: "restore-preview-token",
        counts: { add: 1, overwrite: 1, skip: 1, missing_source: 1 },
        changes: [
          { path: "data/added.json", action: "add" },
          { path: "data/overwritten.json", action: "overwrite" },
          { path: "data/same.json", action: "skip" },
          { path: "data/missing.json", action: "missing_source" },
        ],
        requires_confirmation: true,
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#openDataSafety");
  await expect(page.locator("#dataSafetyDialog")).toBeVisible();
  await page.click("[data-restore-snapshot]");
  await expect(page.locator("#restorePreviewSection")).toBeVisible();
  await expect(page.locator("#restorePreviewLoading")).toBeVisible();
  await expect(page.locator("#confirmRestorePreview")).toBeEnabled({ timeout: 5000 });
  await expect(page.locator("#restorePreviewStats")).toContainText("新增");
  await expect(page.locator("#restorePreviewStats")).toContainText("覆盖");
  await expect(page.locator("#restorePreviewList .restore-preview-row")).toHaveCount(4);
  await expect(page.locator("#restorePreviewList")).toContainText("data/overwritten.json");
  await expect(page.locator("#restorePreviewList")).toContainText("源文件缺失");
  await page.click("#closeRestorePreview");
  await expect(page.locator("#restorePreviewSection")).toBeHidden();
  await page.click("[data-delete-snapshot]");
  await expect(page.locator("#dataDeletePreviewDialog")).toBeVisible();
  await expect(page.locator("#dataDeletePreviewDetails")).toContainText("4 个");
  await expect(page.locator("#dataDeletePreviewDetails")).toContainText("4.0 KB");
  await page.keyboard.press("Escape");
  await expect(page.locator("#dataDeletePreviewDialog")).toBeHidden();
  await page.click("[data-delete-trash]");
  await expect(page.locator("#dataDeletePreviewDialog")).toBeVisible();
  await expect(page.locator("#dataDeletePreviewDetails")).toContainText(
    "待删除文章"
  );
  await expect(page.locator("#dataDeletePreviewDetails")).toContainText(
    "data/trash/deleted-article.json"
  );
});

test("learning map uses the homepage-style level showcase and makes the vocabulary search prominent", async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 1000 });
  await waitForStartup(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await page.waitForTimeout(500);
  await page.locator("#learningLibraryTab").click();
  const dimensions = await page.evaluate(() => {
    const search = document.querySelector("#vocabularySearch").getBoundingClientRect();
    return {
      searchHeight: Math.round(search.height),
      searchWidth: Math.round(search.width),
      particles: document.querySelectorAll("#learningLevelRow .level-particles i").length,
    };
  });
  expect(dimensions.particles).toBe(8);
  await expect(
    page.locator("#learningMapCanvas > .learning-map-header h1")
  ).toBeVisible();
  await expect(
    page.locator("#learningMapCanvas > .learning-map-header h1")
  ).toHaveText("学习地图");
  await expect(page.locator(".stats-layout-hint, #statsLayoutHint")).toHaveCount(0);
  expect(dimensions.searchHeight).toBeGreaterThanOrEqual(36);
  expect(dimensions.searchWidth).toBeGreaterThan(300);
  await expect(page.locator(".vocabulary-search-label")).toHaveText("搜索词汇与语境");
  await page.evaluate(() => window.showNotebookView());
  const notebookSearch = await page.evaluate(() => {
    const input = document.querySelector("#notebookSearch").getBoundingClientRect();
    return { height: Math.round(input.height), width: Math.round(input.width) };
  });
  expect(notebookSearch.height).toBeGreaterThanOrEqual(36);
  expect(notebookSearch.width).toBeGreaterThan(200);
});

test("learning map shows XP toasts and grades a delayed re-test quiz", async ({ page }) => {
  await waitForStartup(page);
  const profilePayload = (level, xp) => ({
    profile_id: "local",
    level: { level, max_level: 999, xp, progress: 0.42, xp_to_next: 230 },
    xp,
    ability: 1180,
    recommended_depth: "standard",
    today: { date: "2026-12-10", earned: 40, cap: 150, remaining: 110, sources: {} },
    counters: {},
    achievements: [
      {
        id: "reading_volume_1",
        series_id: "reading_volume",
        series: "精读里程",
        category: "深耕阅海",
        type: "regular",
        type_label: "常规阶梯",
        tier: 1,
        tier_title: "初窥门径",
        title: "初窥门径",
        description: "完成 1 篇精读",
        xp: 80,
        unlocked: true,
        unlocked_at: "2026-12-01T00:00:00+00:00",
        current: 1,
        target: 1,
        progress: 1,
      },
      {
        id: "reading_volume_10",
        series_id: "reading_volume",
        series: "精读里程",
        category: "深耕阅海",
        type: "regular",
        type_label: "常规阶梯",
        tier: 4,
        tier_title: "十篇立基",
        title: "十篇立基",
        description: "完成 10 篇精读",
        xp: 253,
        unlocked: false,
        unlocked_at: "",
        current: 3,
        target: 10,
        progress: 0.3,
      },
      {
        id: "precise_answers_100",
        series_id: "precise_answers",
        series: "精准狙击",
        category: "百炼成钢",
        type: "regular",
        type_label: "常规阶梯",
        tier: 3,
        tier_title: "百题校准",
        title: "百题校准",
        description: "累计答对 100 题",
        xp: 800,
        unlocked: false,
        unlocked_at: "",
        current: 40,
        target: 100,
        progress: 0.4,
      },
    ],
    level_ups: [],
    rules: { daily_cap: 150, plan_bonus_min_learning_xp: 20, sources: {} },
  });
  await page.route("**/api/profile", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ profile: profilePayload(12, 2400) }),
    });
  });
  await page.route("**/api/retest/next", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        eligible: 1,
        quiz: {
          article_uid: "art_retest",
          title: "复测文章",
          questions: [
            {
              exercise_id: "exercise-1",
              type: "choice",
              paragraph: "1",
              prompt: "选择正确答案。",
              prompt_cn: "选择正确答案。",
              prompt_en: "The policy will ___ the risk.",
              options: [
                { id: "A", text: "reduce" },
                { id: "B", text: "expand" },
              ],
            },
          ],
        },
      }),
    });
  });
  await page.route("**/api/retest/submit", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: "art_retest",
        total: 1,
        correct: 1,
        results: [
          {
            exercise_id: "exercise-1",
            prompt: "选择正确答案。",
            selected: "A",
            correct: true,
            answer: "A",
            explanation: "reduce 表示降低风险。",
          },
        ],
        xp: {
          changed: true,
          awards: [
            {
              key: "retest:art_retest:exercise-1:2026-12-10",
              source: "retest_correct",
              label: "记忆复测答对",
              requested: 3,
              granted: 3,
              capped: false,
            },
          ],
          achievements: [],
          level_ups: [{ from_level: 12, to_level: 13, at: "2026-12-10T00:00:00+00:00" }],
          plan_bonus_pending: false,
          profile: profilePayload(13, 2403),
        },
      }),
    });
  });

  await page.click("#learningStatsButton");
  await page.waitForSelector("#learningLevelRow .level-card");
  await expect(page.locator("#learningLevelRow .level-card")).toContainText("Lv.12");
  // The achievements card shows compact achievement cards, not the full list.
  await expect(page.locator("#achievementsPanel .achievement-summary")).toContainText(
    "已解锁"
  );
  await expect(
    page.locator("#achievementsPanel .achievement-progress-lg[role='progressbar']")
  ).toHaveCount(1);
  await expect(
    page.locator("#achievementsPanel .achievement-preview .achievement-card")
  ).toHaveCount(2);
  await page.click("#achievementsPanel [data-open-achievements]");
  await expect(page.locator("#achievementsView")).toBeVisible();
  await expect(page).toHaveURL(/#\/achievements$/);
  await expect(
    page.locator("#achievementsPageGrid .achievement-card")
  ).toHaveCount(3);
  await expect(
    page.locator("#achievementsPageGrid .achievement-progress-sm[role='progressbar']")
  ).toHaveCount(3);
  await expect(page.locator("#achievementsPageGrid .achievement-card-detail")).toHaveCount(3);
  await expect(
    page.locator("#achievementsPageGrid .achievement-card-detail:visible")
  ).toHaveCount(0);
  // Clicking a card expands its detail on the dedicated achievements page.
  await page.locator('[data-achievement-toggle="reading_volume_10"]').click();
  await expect(page.locator("#achievement-detail-reading_volume_10")).toBeVisible();
  await expect(
    page.locator('[data-achievement-toggle="reading_volume_10"]')
  ).toHaveAttribute("aria-expanded", "true");
  await page.locator('[data-achievement-toggle="reading_volume_10"]').click();
  await expect(page.locator("#achievement-detail-reading_volume_10")).toBeHidden();
  await page.click('[data-achievement-filter="unlocked"]');
  await expect(
    page.locator("#achievementsPageGrid .achievement-card")
  ).toHaveCount(1);
  await page.click('[data-achievement-filter="all"]');
  await page.click("#achievementsBackToMap");
  await expect(page.locator("#learningView")).toBeVisible();
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  // A preview card jumps straight to the same page and expands that achievement.
  await page.locator("#achievementsPanel [data-open-achievement]").first().click();
  await expect(page.locator("#achievementsView")).toBeVisible();
  await expect(
    page.locator("#achievementsPageGrid .achievement-card-detail:visible")
  ).toHaveCount(1);
  await page.click("#achievementsBackToMap");
  await expect(page.locator("#learningView")).toBeVisible();
  await page.click("[data-retest-start]");
  await expect(page.locator("#retestDialog")).toBeVisible();
  await page.locator('#retestQuestions input[value="A"]').check();
  await page.click("#retestSubmit");
  await expect(page.locator("#retestResults")).toContainText("答对");
  await expect(page.locator("#toastRegion")).toContainText("+3 XP");
  await expect(page.locator("#toastRegion")).toContainText("升级到 Lv.13");
  await expect(page.locator("#learningLevelRow .level-card")).toContainText("Lv.13");
});

test("sidebar prioritizes article management and learning map under the Margin brand", async ({ page }) => {
  await waitForStartup(page);
  await expect(page).toHaveTitle(/Margin/);
  await expect(page.locator(".brand-copy strong")).toHaveText("MARGIN");
  await expect(page.locator(".brand-copy small")).toHaveText("深读工作台");
  const order = await page.evaluate(() =>
    [
      ...document.querySelectorAll(
        "#sidebarUpperScroll > button, .sidebar-workflows > button"
      ),
    ].map((element) => element.id)
  );
  expect(order.slice(0, 2)).toEqual(["openLibraryManager", "learningStatsButton"]);
  await expect(page.locator("#newStudyButton")).toHaveCount(0);
  await expect(page.locator("#landingView .theme-option")).toHaveCount(0);
  await page.click("#openLibraryManager");
  await expect(page.locator("#libraryView")).toBeVisible();
  await expect(
    page.locator("#libraryImportButton, #libraryNewStudyButton")
  ).toHaveCount(0);
  await expect(page.locator("#topbarNewStudy")).toBeVisible();
  await page.click("#openSettings");
  await expect(page.locator("#settingsDialog .theme-option")).toHaveCount(4);
});

test("QA and annotation drawers toggle and dismiss when clicking the article", async ({ page }) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await expect(studyFrame.locator(".reading-card").first()).toBeVisible();
  await expect(studyFrame.locator(".brand")).toContainText("MARGIN");
  await expect(studyFrame.locator(".brand")).toContainText("深读工作台");
  await expect(studyFrame.locator(".brand")).not.toContainText("PERIODICAL");

  await page.click("#openQaDrawer");
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await page.click("#openQaDrawer");
  await expect(page.locator("#qaDrawer")).toBeHidden();
  await page.click("#openQaDrawer");
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await studyFrame.locator(".reading-card").first().click();
  await expect(page.locator("#qaDrawer")).toBeHidden();

  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeHidden();
  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await studyFrame.locator(".reading-card").nth(1).click();
  await expect(page.locator("#annotationDrawer")).toBeHidden();
});

test("immersive mode keeps AI conversation and annotation controls available", async ({ page }) => {
  await waitForStartup(page);
  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  await framePromise;
  await page.click("#toggleImmersiveMode");
  await expect(page.locator("body")).toHaveClass(/immersive-mode/);
  await expect(page.locator("#immersiveOpenQa")).toBeVisible();
  await expect(page.locator("#immersiveOpenAnnotations")).toBeVisible();

  await page.click("#immersiveOpenQa");
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await expect(page.locator("#qaParagraphContent")).toBeHidden();
  await page.click("#closeQaDrawer");
  await page.click("#immersiveOpenAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await page.click("#closeAnnotations");
  await page.click("#exitImmersiveMode");
  await expect(page.locator("body")).not.toHaveClass(/immersive-mode/);
});

test("annotation cards locate the article directly and use a rounded red delete action", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  await page.route("**/api/annotations?**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: uid,
        annotations: [
          {
            annotation_id: "ann_clickable_card",
            article_uid: uid,
            paragraph_index: 0,
            quote: "A clickable annotation quote.",
            note: "点击卡片定位。",
            color: "argument",
            color_label: "论点",
            tags: [],
            anchor_status: "active",
            start_offset: 0,
            end_offset: 10,
            created_at: "2026-12-09T08:00:00+00:00",
            updated_at: "2026-12-09T08:00:00+00:00",
          },
        ],
        count: 1,
      }),
    });
  });
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openAnnotations");
  const card = page.locator("#annotationList .annotation-item").first();
  await expect(card).toContainText("点击卡片定位");
  await expect(page.locator("[data-annotation-goto]")).toHaveCount(0);
  const deleteStyle = await page
    .locator("[data-annotation-delete]")
    .evaluate((button) => {
      const style = getComputedStyle(button);
      return {
        radius: Number.parseFloat(style.borderRadius),
        background: style.backgroundColor,
      };
    });
  expect(deleteStyle.radius).toBeGreaterThanOrEqual(12);
  expect(deleteStyle.background).not.toBe("rgba(0, 0, 0, 0)");
  await card.locator("blockquote").click();
  await expect(card).toHaveClass(/is-focused/);
});

test("editing a lower annotation opens an inline editor without jumping to the top", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  const annotations = Array.from({ length: 18 }, (_, index) => ({
    annotation_id: `ann_inline_${index}`,
    article_uid: uid,
    paragraph_index: Math.min(index, 5),
    quote: `Annotation quote ${index}`,
    note: `Note ${index}`,
    color: "argument",
    color_label: "论点",
    tags: [],
    anchor_status: "active",
    start_offset: 0,
    end_offset: 8,
    created_at: "2026-12-09T08:00:00+00:00",
    updated_at: "2026-12-09T08:00:00+00:00",
  }));
  await page.route("**/api/annotations?**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ article_uid: uid, annotations, count: annotations.length }),
    });
  });
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openAnnotations");
  const body = page.locator(".annotation-drawer-body");
  await page.evaluate(() => {
    const element = document.querySelector(".annotation-drawer-body");
    element.scrollTop = element.scrollHeight;
  });
  const before = await body.evaluate((element) => element.scrollTop);
  expect(before).toBeGreaterThan(100);
  await page.locator("[data-annotation-edit]").last().click();
  await expect(page.locator(".annotation-inline-editor")).toBeVisible();
  const after = await body.evaluate((element) => element.scrollTop);
  expect(after).toBeGreaterThan(100);
  expect(Math.abs(after - before)).toBeLessThanOrEqual(40);
  const inlineEditor = page.locator(".annotation-inline-editor");
  await inlineEditor.locator(".annotation-color-choice.evidence").click();
  await expect(
    inlineEditor.locator('input[name="inlineAnnotationColor"][value="evidence"]')
  ).toBeChecked();
  await inlineEditor.locator(".annotation-color-choice.question").click();
  await expect(
    inlineEditor.locator('input[name="inlineAnnotationColor"][value="question"]')
  ).toBeChecked();
});

test("AI conversations open as a dedicated page and resume into the article", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: [
          {
            thread_id: "qa_conversation_page",
            article_uid: uid,
            paragraph_index: 1,
            created_at: "2026-12-09T08:00:00+00:00",
            turns: [
              {
                question: "作者为什么在这里转折？",
                answer: "为了限制上一句的适用范围。[P2]",
                evidence_paragraphs: [2],
                cache_hit: false,
              },
            ],
          },
        ],
      }),
    });
  });
  await page.route("**/api/qa/thread**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        thread: {
          thread_id: "qa_conversation_page",
          article_uid: uid,
          paragraph_index: 1,
          selected_passage: null,
          created_at: "2026-12-09T08:00:00+00:00",
          turns: [
            {
              question: "作者为什么在这里转折？",
              answer: "为了限制上一句的适用范围。[P2]",
              evidence_paragraphs: [2],
              reliable: true,
              confidence: "high",
              scope: "whole_paragraph",
              cache_hit: false,
            },
          ],
        },
      }),
    });
  });
  await page.locator("#articleList .article-item").first().click();
  await expect(page.locator("#openConversationHistory")).toHaveCount(0);
  await page.click("#openQaDrawer");
  await page.click("#expandQaConversation");
  await expect(page.locator("#conversationView")).toBeVisible();
  await expect(page.locator("#conversationArticleFilter")).toHaveValue(uid);
  const conversationSearch = await page
    .locator("#conversationSearch")
    .evaluate((input) => {
      const rect = input.getBoundingClientRect();
      return { width: Math.round(rect.width), height: Math.round(rect.height) };
    });
  expect(conversationSearch.width).toBeGreaterThan(300);
  expect(conversationSearch.height).toBeGreaterThanOrEqual(36);
  await expect(page.locator("#conversationList")).toContainText("作者为什么在这里转折");
  await expect(page.locator("#conversationChat .conversation-turn")).toHaveCount(1);
  const questionHeight = await page
    .locator("#conversationChat .conversation-question p")
    .first()
    .evaluate((element) => Math.round(element.getBoundingClientRect().height));
  expect(questionHeight).toBeLessThan(80);
  await expect(page.locator("#conversationView details")).toHaveCount(0);
  await page.click("#conversationContinue");
  await expect(page.locator("#studyView")).toBeVisible();
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await expect(page.locator(".qa-turn")).toHaveCount(1);
});

test("unknown expressions ask for a user-written definition before joining the notebook", async ({ page }) => {
  await page.route("**/api/notebook/items/from-text", async (route) => {
    await route.fulfill({
      status: 409,
      contentType: "application/json",
      body: JSON.stringify({ error: "柯林斯词典未收录该表达。" }),
    });
  });
  await page.route("**/api/notebook/items", async (route) => {
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({ item: { term: "take a toll" }, summary: {} }),
    });
  });
  await waitForStartup(page);
  await page.locator("#articleList .article-item").first().click();
  await page.evaluate(() =>
    window.collectTextFromStudy({
      text: "take a toll",
      context: { paragraph: 1, sentence: "The delays began to take a toll." },
    })
  );
  await expect(page.locator("#manualVocabDialog")).toBeVisible();
  await expect(page.locator("#manualVocabTerm")).toHaveValue("take a toll");
  await page.locator("#manualVocabMeaning").fill("造成损耗；产生负面影响");
  await page.locator("#manualVocabPos").fill("phrase");
  await page.click("#saveManualVocab");
  await expect(page.locator("#manualVocabDialog")).toBeHidden();
  await expect(page.locator("#toastRegion")).toContainText("已加入词汇本");
});

test("conversation page deletes the selected thread after confirmation", async ({ page }) => {
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  let deleted = false;
  let deleteCalls = 0;
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: deleted
          ? []
          : [
              {
                thread_id: "qa_delete_me",
                article_uid: uid,
                paragraph_index: 0,
                created_at: "2026-12-09T08:00:00+00:00",
                turns: [
                  {
                    question: "介绍一下这个人",
                    answer: "这是人物介绍。[P1]",
                    evidence_paragraphs: [1],
                  },
                ],
              },
            ],
      }),
    });
  });
  await page.route("**/api/qa/threads/**", async (route) => {
    deleteCalls += 1;
    deleted = true;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        deleted: true,
        thread_id: "qa_delete_me",
        removed_turns: 1,
      }),
    });
  });
  page.on("dialog", (dialog) => dialog.accept());
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openQaDrawer");
  await page.click("#expandQaConversation");
  await expect(page.locator("#conversationList")).toContainText("介绍一下这个人");
  await page.click("#conversationDelete");
  await expect.poll(() => deleteCalls).toBe(1);
  await expect(page.locator("#conversationEmpty")).toBeVisible();
  await expect(page.locator("#conversationEmpty")).toContainText("暂无对话");
});

test("expanded conversation page keeps a composer, quotes paragraphs, and shows the memory badge", async ({ page }) => {
  await configureBrowserModel(page);
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  const threadTurns = [
    {
      turn_id: "page-turn-1",
      question: "第一段的主要观点是什么？",
      answer: "第一段提出目标。[P1]",
      evidence_paragraphs: [1],
      confidence: "high",
      scope: "whole_paragraph",
      selected_passage: null,
      cache_hit: false,
      model: "qa-browser-v1",
    },
  ];
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: [
          {
            thread_id: "qa_page_thread",
            article_uid: uid,
            paragraph_index: 0,
            created_at: "2026-12-09T08:00:00+00:00",
            turns: threadTurns,
            memory: { summary: "已确认 P1 的目标与让步结构。", covered_count: 2 },
          },
        ],
      }),
    });
  });
  await page.route("**/api/qa/thread**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        thread: {
          thread_id: "qa_page_thread",
          article_uid: uid,
          paragraph_index: 0,
          selected_passage: null,
          created_at: "2026-12-09T08:00:00+00:00",
          turns: threadTurns,
          memory: { summary: "已确认 P1 的目标与让步结构。", covered_count: 2 },
        },
      }),
    });
  });
  let submittedThread = null;
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          scope: body.selection ? "selected_passage" : "whole_paragraph",
          selected_passage: body.selection || null,
          estimated_input_tokens: 300,
          estimated_output_tokens: 1200,
          estimated_cost: 0.002,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
          history_compression: {
            needed: true,
            turns_to_compress: 3,
            estimated_input_tokens: 60,
            estimated_output_tokens: 800,
            estimated_cost: 0.0001,
          },
        }),
      });
      return;
    }
    submittedThread = body;
    if (body.selection) {
      threadTurns.push({
        turn_id: `page-turn-${threadTurns.length + 1}`,
        question: body.question,
        answer: "针对引用的回答，证据在第二段。[P2]",
        evidence_paragraphs: [2],
        confidence: "high",
        scope: "selected_passage",
        selected_passage: body.selection,
        cache_hit: false,
        model: "qa-browser-v1",
      });
    }
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify({
        thread_id: body.thread_id || "qa_page_thread",
        turn_id: threadTurns[threadTurns.length - 1].turn_id,
        question: body.question,
        scope: body.selection ? "selected_passage" : "whole_paragraph",
        selected_passage: body.selection || null,
        answer: "针对引用的回答，证据在第二段。[P2]",
        evidence_paragraphs: [2],
        confidence: "high",
        external_context_needed: false,
        reliable: true,
        warning: "",
        cache_hit: false,
        model: "qa-browser-v1",
        usage: { total_tokens: 300 },
        calls: 1,
        estimated_cost: 0.0004,
        currency: "USD",
        conversation_memory: {
          summary: "已确认 P1 的目标与让步结构。",
          covered_turns: 2,
        },
      }),
    });
  });

  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await studyFrame.locator(".reading-card").first().getByRole("button", { name: "问这一段" }).click();
  await page.locator("#qaQuestionInput").fill("第一段的主要观点是什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await expect(page.locator("#qaEstimateText")).toContainText("将先压缩 3 轮历史");
  await page.click("#submitQaQuestion");
  await expect(page.locator("#qaMemoryBadge")).toBeVisible();
  await expect(page.locator("#qaMemoryCount")).toHaveText("2");

  await page.click("#expandQaConversation");
  await expect(page.locator("#conversationView")).toBeVisible();
  await expect(page.locator("#conversationComposer")).toBeVisible();
  await expect(page.locator("#conversationSourcePane")).toBeVisible();
  await expect(page.locator(".conversation-memory-badge")).toContainText("已压缩 2 轮");
  await expect(page.locator("#conversationChat .conversation-chat-turn")).toHaveCount(1);

  // Quote a whole paragraph from the source pane; the thread was at P1, so a
  // P2 quote must switch to a new conversation.
  const paragraphTwo = await page.evaluate(() => {
    const paragraph = window.state.insights.conversationSession.paragraphs[1];
    return { en: paragraph.en };
  });
  await page.click('[data-quote-paragraph="1"]');
  await expect(page.locator("#conversationQuoteBar")).toBeVisible();
  await expect(page.locator("#conversationQuoteScope")).toContainText("P2");
  await expect(page.locator("#conversationQuoteText")).toHaveText(
    paragraphTwo.en.replace(/\s+/g, " ").trim()
  );
  await expect(page.locator("#toastRegion")).toContainText("将开启新对话");

  await page.locator("#conversationQuestionInput").fill("第二段的转折如何支撑结论？");
  await expect(page.locator("#conversationSend")).toBeEnabled();
  await page.click("#conversationSend");
  await expect(page.locator("#conversationChat .conversation-chat-turn")).toHaveCount(2);
  expect(submittedThread.thread_id).toBe("");
  expect(submittedThread.paragraph_index).toBe(1);
  expect(
    String(submittedThread.selection?.quote || "").replace(/\s+/g, " ").trim()
  ).toBe(paragraphTwo.en.replace(/\s+/g, " ").trim());
  await expect(page.locator(".conversation-turn-quote")).toBeVisible();

  // The composer quote can be removed and the thread continues as a whole-paragraph ask.
  await page.click("#conversationQuoteClear");
  await expect(page.locator("#conversationQuoteBar")).toBeHidden();

  // Selecting a sentence inside the source pane must not rebuild the pane and
  // toss the paragraph currently being read upward (scroll jump regression).
  const sourceState = () =>
    page.evaluate(() => {
      const card = document.querySelectorAll(".conversation-source-paragraph")[0];
      const list = document.querySelector("#conversationSourceList");
      return {
        top: Math.round(card.getBoundingClientRect().top),
        scroll: list ? list.scrollTop : 0,
      };
    });
  const beforeSelect = await sourceState();
  const selectedSentence = await page.evaluate(() => {
    const text = document.querySelectorAll(
      ".conversation-source-text[data-text-kind='en']"
    )[0];
    const node = document.createTreeWalker(text, NodeFilter.SHOW_TEXT).nextNode();
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(30, node.data.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    return range.toString().replace(/\s+/g, " ").trim();
  });
  await expect(page.locator("#conversationQuoteBar")).toBeVisible();
  await expect(page.locator("#conversationQuoteText")).toHaveText(selectedSentence);
  const afterSelect = await sourceState();
  expect(Math.abs(afterSelect.top - beforeSelect.top)).toBeLessThan(4);
  expect(afterSelect.scroll).toBe(beforeSelect.scroll);
});

test("conversation composer sends a question and the answer stays visible in the chat pane", async ({ page }) => {
  await configureBrowserModel(page);
  await waitForStartup(page);
  const uid = await page.evaluate(
    () => window.state.articles[0]?.article_uid || window.state.articles[0]?.id || ""
  );
  const threadTurns = [];
  const answer = (body) => ({
    thread_id: body.thread_id || "composer_thread",
    turn_id: `composer-turn-${threadTurns.length + 1}`,
    question: body.question,
    scope: body.selection ? "selected_passage" : "whole_paragraph",
    selected_passage: body.selection || null,
    answer: "第二段用转折展开论证。[P2]",
    evidence_paragraphs: [2],
    confidence: "high",
    external_context_needed: false,
    reliable: true,
    warning: "",
    cache_hit: false,
    model: "qa-browser-v1",
    usage: { total_tokens: 300 },
    calls: 1,
    estimated_cost: 0.0004,
    currency: "USD",
    conversation_memory: null,
  });
  await page.route("**/api/qa/history**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        conversations: [
          {
            thread_id: "composer_thread",
            article_uid: uid,
            paragraph_index: 0,
            created_at: "2026-12-09T08:00:00+00:00",
            turns: threadTurns,
            memory: null,
          },
        ],
      }),
    });
  });
  await page.route("**/api/qa/thread**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        thread: {
          thread_id: "composer_thread",
          article_uid: uid,
          paragraph_index: 0,
          selected_passage: null,
          created_at: "2026-12-09T08:00:00+00:00",
          turns: threadTurns,
          memory: null,
        },
      }),
    });
  });
  let submitted = null;
  let releaseAnswer;
  const answerGate = new Promise((resolve) => {
    releaseAnswer = resolve;
  });
  await page.route("**/api/qa", async (route) => {
    const body = route.request().postDataJSON();
    if (body.estimate_only) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cache_hit: false,
          scope: "whole_paragraph",
          selected_passage: null,
          estimated_input_tokens: 300,
          estimated_output_tokens: 1200,
          estimated_cost: 0.002,
          currency: "USD",
          models: [{ name: "QA Browser Model" }],
          history_compression: null,
        }),
      });
      return;
    }
    submitted = body;
    if (body.question === "第二段如何展开？") {
      await answerGate;
    }
    threadTurns.push(answer(body));
    await route.fulfill({
      status: 201,
      contentType: "application/json",
      body: JSON.stringify(answer(body)),
    });
  });

  const framePromise = page.waitForEvent("framenavigated", {
    predicate: (frame) =>
      frame !== page.mainFrame() &&
      frame.url().includes("/api/articles/") &&
      frame.url().includes("/study"),
  });
  await page.locator("#articleList .article-item").first().click();
  const studyFrame = await framePromise;
  await studyFrame.locator(".reading-card").first().getByRole("button", { name: "问这一段" }).click();
  await page.locator("#qaQuestionInput").fill("第一段的主要观点是什么？");
  await expect(page.locator("#submitQaQuestion")).toBeEnabled();
  await page.click("#submitQaQuestion");
  await page.click("#expandQaConversation");
  await expect(page.locator("#conversationView")).toBeVisible();
  // The opened thread must be selected on the board, otherwise the chat pane
  // shows the "选择一段对话" placeholder and the composer looks broken.
  await expect(page.locator("#conversationChat .conversation-chat-turn")).toHaveCount(1);
  await expect(page.locator("#conversationChat")).toContainText("第一段的主要观点是什么？");

  await page.locator("#conversationQuestionInput").fill("第二段如何展开？");
  await expect(page.locator("#conversationSend")).toBeEnabled();
  await page.click("#conversationSend");
  // The user's half of the turn appears before the delayed answer resolves.
  await expect(page.locator("#conversationChat .conversation-chat-turn")).toHaveCount(2);
  await expect(page.locator("#conversationChat")).toContainText("第二段如何展开？");
  await expect(page.locator(".conversation-answer.is-pending")).toContainText(
    "正在组织回答"
  );
  await expect(page.locator("#conversationSend")).toHaveText("正在生成…");
  releaseAnswer();
  await expect(page.locator(".conversation-answer.is-pending")).toHaveCount(0);
  await expect(page.locator("#conversationChat")).toContainText(
    "第二段用转折展开论证"
  );
  // The request must continue the existing thread.
  await expect.poll(() => submitted?.thread_id).toBe("composer_thread");
});

test("segmented estimate shows the segment notice and auto-selects raw input saving", async ({ page }) => {
  await configureBrowserModel(page);
  await page.route("**/api/estimate", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        estimate: {
          analysis_mode: "segmented",
          segment_plan: {
            total: 40,
            call_budget: 16000,
            safe_budget: 12800,
            segments: [
              { index: 0, words: 1800, est_output_min: 2000, est_output_max: 5000 },
            ],
          },
          estimated_input_tokens: 160000,
          estimated_output_tokens_min: 80000,
          estimated_output_tokens_max: 200000,
          estimated_calls_expected: 49,
          estimated_calls_max: 81,
          estimated_paragraphs: 400,
          currencies: { USD: { minimum: 0.8, maximum: 2.4 } },
          exercise_count_min: 20,
          exercise_count_max: 40,
        },
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#topbarNewStudy");
  await page
    .locator("#articleText")
    .fill(
      "This is a complete English article paragraph used for contract testing. ".repeat(12)
    );
  const notice = page.locator("#analysisSegmentedNotice");
  await expect(notice).toBeVisible();
  await expect(notice).toContainText("预计分 40 段调用模型");
  await expect(notice).toContainText("单次输出上限 16,000 tokens");
  await expect(notice).toContainText("49 次调用");
  await expect(notice).toContainText("预计费用 USD");
  await expect(notice).toContainText("提高「单次最大输出 tokens」可减少调用次数");
  await expect(notice.getByRole("button")).toHaveAttribute(
    "aria-label",
    "前往设置调整单次最大输出 tokens"
  );
  await expect(page.locator("#analysisSaveRawInput")).toBeChecked();
  const reason = page.locator("#analysisSaveRawInputReason");
  await expect(reason).toBeVisible();
  await expect(reason).toContainText("分段任务需要保存原文才能断点续跑");
  // The notice never blocks submission: the submit button stays enabled.
  await expect(page.locator("#generateStudy")).toBeEnabled();
});

test("segmented job card shows progress, failed segments, and cancel requests the cancel route", async ({ page }) => {
  let cancelCalls = 0;
  const segmentedJob = {
    id: "segmented-job-1",
    status: "running",
    stage: "分段解析 12/40 · 正在处理第 13 段",
    progress: 30,
    analysis_mode: "segmented",
    segment_plan: {
      total: 40,
      call_budget: 16000,
      safe_budget: 12800,
      plan_hash: "sha256:test",
      mode: "segmented",
      reason: "text-too-long",
    },
    segment_progress: { completed: 12, reused: 2, failed: 1, running: 1 },
    segment_states: [
      { index: 0, status: "completed", model: "qa-browser-v1", calls: 1, usage: {}, duration_ms: 0, warnings: [], paragraphs: 4, words: 320 },
      { index: 1, status: "completed", reused: true, model: "qa-browser-v1", calls: 0, usage: {}, duration_ms: 0, warnings: [], paragraphs: 5, words: 410 },
      { index: 2, status: "failed", model: "qa-browser-v1", calls: 2, usage: {}, duration_ms: 0, warnings: [], paragraphs: 6, words: 500, error: "模型超时" },
      { index: 3, status: "completed", model: "qa-browser-v1", calls: 1, usage: {}, duration_ms: 0, warnings: [], paragraphs: 7, words: 610 },
    ],
    title_hint: "Segmented essay",
    model: "qa-browser-v1",
    model_chain: [{ name: "QA Browser Model", model: "qa-browser-v1" }],
    analysis_depth: "standard",
    exercise_level: "medium",
    focus_presets: [],
    fallback_limit: 0,
    max_attempts: 3,
    raw_input_saved: true,
    created_at: "2026-12-11T09:00:00+00:00",
    warnings: [],
    error: "",
    article: null,
  };
  await page.route("**/api/analyze-jobs", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ jobs: [segmentedJob], batches: [], queue_paused: false }),
      });
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ job: segmentedJob, estimate: null }),
    });
  });
  await page.route("**/api/analyze-jobs/*/cancel", async (route) => {
    cancelCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        job: { ...segmentedJob, status: "canceled", stage: "已取消" },
        jobs: [{ ...segmentedJob, status: "canceled", stage: "已取消" }],
      }),
    });
  });
  // Keep the SSE stream silent so the mocked snapshot stays the source of truth.
  await page.route("**/api/analyze-jobs/events", (route) => route.abort());
  await waitForStartup(page);
  await page.click("#jobCenterButton");
  await expect(page.locator("#jobsDialog")).toBeVisible();
  const card = page.locator(".job-card", { hasText: "Segmented essay" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("分段 12/40");
  await expect(card).toContainText("复用 2 段");
  await expect(card).toContainText("失败 1 段");
  await expect(card).toContainText("失败段：第 3 段");
  // One small block per segment, each carrying its paragraph count.
  await expect(card.locator(".segment-grid")).toBeVisible();
  await expect(card.locator(".segment-block")).toHaveCount(40);
  await expect(card.locator(".segment-block").first()).toHaveAttribute(
    "title",
    "第 1 段 · 4 个段落 · 已完成"
  );
  await expect(card.locator(".segment-block.is-reused")).toHaveAttribute(
    "title",
    "第 2 段 · 5 个段落 · 已复用"
  );
  await expect(card.locator(".segment-block.is-failed")).toHaveAttribute(
    "title",
    "第 3 段 · 6 个段落 · 解析失败"
  );
  const cancelButton = card.getByRole("button", {
    name: "取消任务《Segmented essay》",
  });
  await expect(cancelButton).toBeVisible();
  await cancelButton.click();
  await expect.poll(() => cancelCalls).toBe(1);
  // After the mocked cancel response, the card switches to the resume footer
  // (12 completed segments + 1 = resume from segment 13).
  await expect(card.getByRole("button", { name: /从第 13 段继续解析/ })).toBeVisible();
});

test("finished batches can be cleared from the job center", async ({ page }) => {
  const finishedBatch = {
    id: "batch-finished-1",
    status: "partial",
    created_at: "2026-12-11T09:00:00+00:00",
    summary: { completed: 1, failed: 1, total: 2, active: 0, terminal: 2 },
    children: [
      { id: "child-1", status: "completed", title_hint: "First child", stage: "完成" },
      { id: "child-2", status: "failed", title_hint: "Second child", stage: "失败" },
    ],
  };
  let cleared = 0;
  await page.route("**/api/analyze-jobs", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          jobs: [],
          batches: cleared ? [] : [finishedBatch],
          queue_paused: false,
        }),
      });
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ job: {}, estimate: null }),
    });
  });
  await page.route("**/api/batches/clear-finished", async (route) => {
    cleared += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ removed: 1, batches: [], jobs: [] }),
    });
  });
  await page.route("**/api/analyze-jobs/events", (route) => route.abort());
  await waitForStartup(page);
  await page.click("#jobCenterButton");
  await expect(page.locator("#jobsDialog")).toBeVisible();
  await expect(page.locator(".batch-card")).toHaveCount(1);
  const clearButton = page.locator("#clearFinishedBatches");
  await expect(clearButton).toBeVisible();
  await expect(clearButton).toBeEnabled();
  await clearButton.click();
  await expect.poll(() => cleared).toBe(1);
  await expect(page.locator(".batch-card")).toHaveCount(0);
  await expect(page.locator("#toastRegion")).toContainText("批次记录已清除");
});

test("EPUB import offers a merged selection that reaches the preview body", async ({ page }) => {
  let previewBody = null;
  await page.route("**/api/import/epub/preview", async (route) => {
    previewBody = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        import_id: "epub-browser-import",
        status: "preview",
        preview: {
          articles: [
            {
              title: "Merged book",
              source: "book.epub",
              word_count: 120000,
              duplicate: false,
              estimated_model_cost: 0.05,
              staged: false,
              body: "Merged chapter one text. Merged chapter two text.",
            },
          ],
          duplicate_count: 0,
          estimated_model_cost: 0.05,
          staged: false,
        },
      }),
    });
  });
  await waitForStartup(page);
  await page.click("#openImportManager");
  await page.click("#openSourceImportEntry");
  await expect(page.locator("#sourceImportDialog")).toBeVisible();
  await page.click('[data-import-kind="epub"]');
  await expect(page.locator('[data-import-panel="epub"]')).toBeVisible();
  const mergedOption = page.locator('input[name="epubSelection"][value="merged"]');
  await expect(mergedOption).toBeVisible();
  await expect(
    page.locator(".epub-selection-options label", { hasText: "合并为一篇" })
  ).toBeVisible();
  await page.check('input[name="epubSelection"][value="merged"]');
  const hint = page.locator("#epubMergedHint");
  await expect(hint).toBeVisible();
  await expect(hint).toContainText("所有章节将按顺序合并为一篇超长精读（分段解析）");
  await page.fill("#sourceImportEpubPath", "book.epub");
  await page.click("#previewSourceImport");
  await expect.poll(() => previewBody).not.toBeNull();
  expect(previewBody.selection).toBe("merged");
  await expect(page.locator(".source-preview-row")).toContainText("Merged book");
});

test("parallel segments setting persists and reaches the analysis request body", async ({ page }) => {
  await configureBrowserModel(page);
  let requestBody = null;
  await page.route("**/api/analyze-jobs", async (route) => {
    if (route.request().method() === "POST") {
      requestBody = JSON.parse(route.request().postData() || "{}");
      await route.fulfill({
        status: 202,
        contentType: "application/json",
        body: JSON.stringify({
          job: {
            id: "parallel-contract-job",
            status: "queued",
            stage: "等待后台解析",
            model: "qa-browser-v1",
            model_chain: [{ name: "QA Browser Model", model: "qa-browser-v1" }],
            article: null,
            analysis_depth: "standard",
            created_at: "2026-12-11T09:00:00+00:00",
            progress: 0,
            warnings: [],
            error: "",
          },
          estimate: null,
        }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jobs: [], batches: [], queue_paused: false }),
    });
  });
  await waitForStartup(page);
  await page.click("#openSettings");
  await page.click('.settings-nav [data-settings-target="settingsLearning"]');
  const subsection = page.locator(".segmented-settings-subsection");
  await expect(subsection).toContainText("长文与分段");
  await expect(subsection).toContainText("240 段");
  await expect(subsection).toContainText("7 天");
  await page.selectOption("#maxParallelSegments", "3");
  await page.click("#saveSettingsButton");
  await expect(page.locator("#settingsDialog")).toBeHidden();
  const stored = await page.evaluate(() =>
    localStorage.getItem("periodical_workbench_max_parallel_segments_v1")
  );
  expect(stored).toBe("3");

  await page.click("#topbarNewStudy");
  await page
    .locator("#articleText")
    .fill(
      "This is a complete English article paragraph used for contract testing. ".repeat(4)
    );
  await page.click("#generateStudy");
  await expect.poll(() => requestBody).not.toBeNull();
  expect(requestBody.options.max_parallel_segments).toBe(3);
});
