/** Hash routing and reduced-motion-aware interaction feedback. */
  window.handleHashChange = function handleHashChange() {
    if (window.location.hash === "#/library") {
      showLibraryManager({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/favorites") {
      showLibraryManager({ updateHistory: false, favoritesOnly: true });
      return;
    }
    if (window.location.hash === "#/imports") {
      showImportManager({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/" || window.location.hash === "#/overview" || !window.location.hash) {
      showLanding({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/stats") {
      showLearningView({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/achievements") {
      showAchievementsView({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/notebook") {
      showNotebookView({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/patterns") {
      showPatternsView({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/insights") {
      showInsightsView({ updateHistory: false });
      return;
    }
    if (window.location.hash === "#/conversations") {
      showConversationView({ updateHistory: false });
      return;
    }
    const studyMatch = window.location.hash.match(/^#\/study\/([A-Za-z0-9_-]+)$/);
    if (studyMatch) {
      const article = state.articles.find((item) => item.id === studyMatch[1]);
      if (article) selectArticle(article.id, { historyMode: "none" });
      else showLibraryManager({ updateHistory: false });
      return;
    }
    if (
      state.activeId ||
      state.view === "stats" ||
      state.view === "achievements" ||
      state.view === "landing" ||
      state.view === "imports"
    ) {
      showLibraryManager({ updateHistory: false });
    }
  }

  window.installInteractionFeedback = function installInteractionFeedback() {
    document.addEventListener(
      "pointerdown",
      (event) => {
        if (prefersReducedMotion() || (event.button !== undefined && event.button !== 0)) return;
        const control = event.target.closest?.(
          "button:not(:disabled), label.theme-option, a.toolbar-button, a.subtle-button"
        );
        if (!control || control.matches(".sidebar-backdrop, [aria-disabled='true']")) return;
        const rect = control.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const size = Math.max(rect.width, rect.height) * 1.75;
        const ripple = document.createElement("span");
        ripple.className = "press-ripple";
        ripple.setAttribute("aria-hidden", "true");
        ripple.style.width = `${size}px`;
        ripple.style.height = `${size}px`;
        ripple.style.left = `${event.clientX - rect.left}px`;
        ripple.style.top = `${event.clientY - rect.top}px`;
        if (getComputedStyle(control).position === "static") {
          control.classList.add("ui-pressable-static");
        }
        control.classList.add("ui-pressable");
        control.appendChild(ripple);
        ripple.addEventListener("animationend", () => ripple.remove(), { once: true });
        window.setTimeout(() => ripple.remove(), 650);
      },
      { passive: true }
    );
  }
