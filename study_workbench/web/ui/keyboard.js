/** Keyboard navigation and route-level focus management. */

window.getFocusableElements = function getFocusableElements(root) {
  if (!root) return [];
  return $$(
    'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), ' +
      "select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])",
    root
  ).filter((element) => {
    if (element.hidden || element.getAttribute("aria-hidden") === "true") return false;
    const style = window.getComputedStyle(element);
    return style.display !== "none" && style.visibility !== "hidden";
  });
};

window.focusDialogEntry = function focusDialogEntry(dialog) {
  if (!dialog?.open) return;
  const preferred = $(
    "[autofocus], textarea:not([disabled]), input:not([disabled]):not([type='hidden']), " +
      "select:not([disabled]), .primary-button:not([disabled])",
    dialog
  );
  const target = preferred || window.getFocusableElements(dialog)[0];
  if (target) {
    target.focus({ preventScroll: true });
    return;
  }
  dialog.tabIndex = -1;
  dialog.focus({ preventScroll: true });
};

window.focusMainViewHeading = function focusMainViewHeading(viewId) {
  const view = document.getElementById(viewId);
  if (!view) return;
  const heading = view.querySelector("h1, h2, [data-view-heading]");
  const target = heading || $("#mainContent");
  if (!target) return;
  if (!target.hasAttribute("tabindex")) target.setAttribute("tabindex", "-1");
  target.focus({ preventScroll: true });
};

window.installRovingKeyboardNavigation = function installRovingKeyboardNavigation(
  container,
  itemSelector,
  { orientation = "vertical" } = {}
) {
  if (!container || container.dataset.keyboardNavigation === "true") return;
  container.dataset.keyboardNavigation = "true";
  const previousKey = orientation === "horizontal" ? "ArrowLeft" : "ArrowUp";
  const nextKey = orientation === "horizontal" ? "ArrowRight" : "ArrowDown";
  container.setAttribute(
    "aria-keyshortcuts",
    `${previousKey} ${nextKey} Home End`
  );
  container.addEventListener("keydown", (event) => {
    if (![previousKey, nextKey, "Home", "End"].includes(event.key)) return;
    if (event.target.closest("input, textarea, select")) return;
    const items = $$(itemSelector, container).filter(
      (item) => !item.disabled && item.getClientRects().length
    );
    if (!items.length) return;
    const current = event.target.closest(itemSelector);
    const index = Math.max(0, items.indexOf(current));
    let nextIndex = index;
    if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = items.length - 1;
    else {
      nextIndex =
        event.key === nextKey
          ? (index + 1) % items.length
          : (index - 1 + items.length) % items.length;
    }
    event.preventDefault();
    items[nextIndex].focus({ preventScroll: true });
    items[nextIndex].scrollIntoView({ block: "nearest", inline: "nearest" });
  });
};

window.installKeyboardNavigation = function installKeyboardNavigation() {
  window.installRovingKeyboardNavigation(
    $("#articleList"),
    ".article-item"
  );
  window.installRovingKeyboardNavigation(
    $("#recentGrid"),
    ".recent-card"
  );
  window.installRovingKeyboardNavigation(
    $("#managementGrid"),
    "[data-open-management-article]"
  );
  window.installRovingKeyboardNavigation(
    $("#assessmentQuestionCard"),
    ".assessment-option"
  );
  window.installRovingKeyboardNavigation(
    $("#notebookList"),
    "[data-notebook-toggle]"
  );
};
