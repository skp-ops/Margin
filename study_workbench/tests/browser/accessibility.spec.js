import { expect, test } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const currentDir = path.dirname(fileURLToPath(import.meta.url));
const axePath = path.resolve(currentDir, "../../node_modules/axe-core/axe.min.js");

async function runAxe(page, contextSelector = "") {
  await page.addScriptTag({ path: axePath });
  return page.evaluate(async (selector) => {
    const context = selector ? document.querySelector(selector) : document;
    const result = await axe.run(context, {
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"],
      },
    });
    return result.violations.map((violation) => ({
      id: violation.id,
      impact: violation.impact,
      targets: violation.nodes.map((node) => node.target),
    }));
  }, contextSelector);
}

async function openWorkbench(page) {
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#articleList .article-item").first()).toBeVisible();
}

test("all four reading themes pass WCAG A/AA automated checks", async ({ page }) => {
  await openWorkbench(page);
  for (const theme of ["paper", "forest", "midnight", "sea"]) {
    await page.click("#openSettings");
    await expect(page.locator("#settingsDialog")).toBeVisible();
    await page.click('.settings-nav [data-settings-target="settingsAppearance"]');
    await page.locator(`label.theme-option:has(input[value="${theme}"])`).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await page.keyboard.press("Escape");
    await expect(page.locator("#settingsDialog")).toBeHidden();
    await page.waitForTimeout(320);
    expect(await runAxe(page), `theme ${theme}`).toEqual([]);
  }
});

test("settings dialog passes WCAG A/AA automated checks", async ({ page }) => {
  await openWorkbench(page);
  await page.click("#openSettings");
  await expect(page.locator("#settingsDialog")).toBeVisible();
  await page.waitForTimeout(260);
  expect(await runAxe(page), "settings dialog").toEqual([]);
  for (const panelId of [
    "settingsAppearance",
    "settingsLearning",
    "settingsModels",
    "settingsBilling",
    "settingsNotifications",
    "settingsSafety",
  ]) {
    await page.click(`.settings-nav [data-settings-target="${panelId}"]`);
    await page.waitForTimeout(220);
    expect(
      await runAxe(page, `#${panelId}`),
      `settings panel ${panelId}`
    ).toEqual([]);
  }
});

test("learning map overview and knowledge library pass WCAG A/AA automated checks", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1100 });
  await openWorkbench(page);
  await page.click("#learningStatsButton");
  await expect(page.locator("#learningOverviewPanel")).toBeVisible();
  await page.waitForTimeout(500);
  expect(await runAxe(page), "learning map overview").toEqual([]);
  await page.locator("#learningLibraryTab").click();
  await expect(page.locator("#learningPanelVocabulary")).toBeVisible();
  await page.waitForTimeout(300);
  expect(await runAxe(page), "learning map vocabulary").toEqual([]);
  for (const tab of ["patterns", "conversations", "annotations"]) {
    await page.locator(`[data-learning-library-tab="${tab}"]`).click();
    await expect(
      page.locator(`[data-learning-library-panel="${tab}"]`)
    ).toBeVisible();
    await page.waitForTimeout(180);
    expect(await runAxe(page), `learning map ${tab}`).toEqual([]);
  }
});

test("achievements page passes WCAG A/AA automated checks", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1100 });
  await openWorkbench(page);
  await page.click("#learningStatsButton");
  await page.locator("#achievementsPanel [data-open-achievements]").click();
  await expect(page.locator("#achievementsView")).toBeVisible();
  await expect(page.locator("#achievementsPageGrid .achievement-card").first()).toBeVisible();
  await page.waitForTimeout(320);
  expect(await runAxe(page, "#achievementsView"), "achievements page").toEqual([]);
  await page.locator("[data-achievement-toggle]").first().click();
  await page.waitForTimeout(200);
  expect(await runAxe(page, "#achievementsView"), "expanded achievement card").toEqual([]);
});

test("vocabulary expression popover passes automated checks and closes with Escape", async ({
  page,
}) => {
  await openWorkbench(page);
  await page.click("#learningStatsButton");
  await page.locator("#learningLibraryTab").click();
  await page.locator('[data-learning-library-tab="vocabulary"]').click();
  const trigger = page.locator(".vocab-expression-button").first();
  await expect(trigger).toBeVisible();
  await trigger.click();
  const popover = page.locator(".vocab-expression-panel[data-vocab-expression-open]");
  await expect(popover).toBeVisible();
  await page.waitForTimeout(200);
  expect(await runAxe(page, ".vocab-expression-panel[data-vocab-expression-open]")).toEqual(
    []
  );
  await page.keyboard.press("Escape");
  await expect(popover).toBeHidden();
  await expect(trigger).toBeFocused();
});

test("annotation drawer passes WCAG A/AA automated checks", async ({ page }) => {
  await page.route("**/api/annotations?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ annotations: [], count: 0, article_uid: "" }),
    });
  });
  await openWorkbench(page);
  await page.locator("#articleList .article-item").first().click();
  await expect(page.locator("#openAnnotations")).toBeVisible();
  await page.click("#openAnnotations");
  await expect(page.locator("#annotationDrawer")).toBeVisible();
  await page.waitForTimeout(220);
  expect(await runAxe(page), "annotation drawer").toEqual([]);
});


test("command palette passes WCAG A/AA automated checks", async ({ page }) => {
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
        facets: {
          sources: ["Policy Journal"],
          years: ["2026"],
          reading_statuses: [],
        },
        empty_recovery: {},
      }),
    });
  });
  await openWorkbench(page);
  await page.click("#openCommandPalette");
  await expect(page.locator("#commandPaletteDialog")).toBeVisible();
  await expect(page.locator("#commandPaletteInput")).toBeFocused();
  await page.waitForTimeout(220);
  expect(await runAxe(page), "command palette").toEqual([]);
});

test("article question drawer passes WCAG A/AA automated checks", async ({ page }) => {
  await openWorkbench(page);
  await page.evaluate(() =>
    window.applyTheme("midnight", { persist: false })
  );
  await page.locator("#articleList .article-item").first().click();
  await expect(page.locator("#openQaDrawer")).toBeVisible();
  await page.click("#openQaDrawer");
  await expect(page.locator("#qaDrawer")).toBeVisible();
  await expect(page.locator("#qaQuestionInput")).toBeFocused();
  await page.waitForTimeout(220);
  expect(await runAxe(page), "midnight article question drawer").toEqual([]);
  await page.click("#closeQaDrawer");
  await page.evaluate(() => window.setImmersiveMode(true));
  await expect(page.locator("#immersiveOpenQa")).toBeVisible();
  await page.waitForTimeout(220);
  expect(await runAxe(page), "midnight immersive controls").toEqual([]);
});

test("source import and HTML export dialogs pass WCAG A/AA automated checks", async ({ page }) => {
  await page.route("**/api/export/html/options?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        article_uid: "browser-article",
        filename: "article-2026-12-09-offline.html",
        options: [
          { dictionary_mode: "none", available: true, estimated_size_bytes: 120000, offline_ready: true },
          { dictionary_mode: "builtin", available: true, estimated_size_bytes: 8200000, offline_ready: true },
          { dictionary_mode: "custom", available: false, estimated_size_bytes: 120000, offline_ready: false },
        ],
        custom: [],
      }),
    });
  });
  await openWorkbench(page);
  await page.click("#openImportManager");
  await expect(page.locator("#importsView")).toBeVisible();
  await page.waitForTimeout(220);
  expect(await runAxe(page, "#importsView"), "import manager").toEqual([]);
  await page.click("#openSourceImportEntry");
  await expect(page.locator("#sourceImportDialog")).toBeVisible();
  await page.waitForTimeout(220);
  expect(await runAxe(page, "#sourceImportDialog"), "source import dialog").toEqual([]);
  await page.keyboard.press("Escape");
  await page.locator("#articleList .article-item").first().click();
  await page.click("#openHtmlExport");
  await expect(page.locator("#htmlExportDialog")).toBeVisible();
  await page.waitForTimeout(220);
  expect(await runAxe(page, "#htmlExportDialog"), "html export dialog").toEqual([]);
});
