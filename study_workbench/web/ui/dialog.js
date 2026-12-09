/** Modal dialog lifecycle, focus containment, and restoration. */
const DIALOG_RETURN_FOCUS = new WeakMap();
const DIALOG_INITIALIZED = new WeakSet();

function prepareAccessibleDialog(dialog) {
  if (!dialog || DIALOG_INITIALIZED.has(dialog)) return;
  DIALOG_INITIALIZED.add(dialog);
  dialog.setAttribute("aria-modal", "true");
  const heading = dialog.querySelector(".dialog-header h2, h2, h1");
  if (!dialog.hasAttribute("aria-labelledby") && heading) {
    if (!heading.id) {
      heading.id = `${dialog.id || "dialog"}-accessibility-title`;
    }
    dialog.setAttribute("aria-labelledby", heading.id);
  } else if (!dialog.hasAttribute("aria-label") && !dialog.hasAttribute("aria-labelledby")) {
    dialog.setAttribute("aria-label", "工作台对话框");
  }
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const focusable = window.getFocusableElements(dialog);
    if (!focusable.length) {
      event.preventDefault();
      dialog.focus({ preventScroll: true });
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus({ preventScroll: true });
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus({ preventScroll: true });
    }
  });
  dialog.addEventListener("close", () => {
    const trigger = DIALOG_RETURN_FOCUS.get(dialog);
    DIALOG_RETURN_FOCUS.delete(dialog);
    if (trigger?.isConnected && !trigger.disabled) {
      trigger.focus({ preventScroll: true });
    }
  });
}

window.openDialog = function openDialog(dialog) {
  if (!dialog || dialog.open) return;
  prepareAccessibleDialog(dialog);
  const active = document.activeElement;
  if (active instanceof HTMLElement && !dialog.contains(active)) {
    DIALOG_RETURN_FOCUS.set(dialog, active);
  }
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
  window.requestAnimationFrame(() => window.focusDialogEntry(dialog));
};

window.closeDialog = function closeDialog(dialog) {
  if (!dialog?.open) return;
  if (typeof dialog.close === "function") dialog.close();
  else {
    dialog.removeAttribute("open");
    const trigger = DIALOG_RETURN_FOCUS.get(dialog);
    DIALOG_RETURN_FOCUS.delete(dialog);
    if (trigger?.isConnected) trigger.focus({ preventScroll: true });
  }
};

window.restoreFocusOrFallback = function restoreFocusOrFallback(
  target,
  fallbackSelector
) {
  if (target?.focus && document.contains(target)) {
    target.focus({ preventScroll: true });
    return;
  }
  $(fallbackSelector)?.focus({ preventScroll: true });
};
