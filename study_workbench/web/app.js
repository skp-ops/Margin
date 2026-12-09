/** Application entry point: load feature modules in dependency order, then start. */
import "./core/runtime.js";
import "./core/api-theme-sidebar.js";
import "./ui/safe-dom.js";
import "./ui/keyboard.js";
import "./features/state-models.js";
import "./features/data-safety.js";
import "./features/html-export.js";
import "./features/imports.js";
import "./ui/dialog.js";
import "./features/library.js";
import "./features/annotations.js";
import "./ui/toast.js";
import "./features/settings.js";
import "./features/jobs-batches.js";
import "./features/stats-plan-dashboard.js";
import "./features/assessment.js";
import "./features/notebook-patterns.js";
import "./features/search.js";
import "./features/qa.js";
import "./features/insights-board.js";
import "./features/learning-center.js";
import "./core/router-accessibility.js";
import "./core/iframe-bridge.js";
import "./features/events.js";
import "./bootstrap/init.js";

await window.init();
