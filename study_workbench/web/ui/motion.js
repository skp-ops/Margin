/** Tactile motion helpers: pointer spotlight on cards and count-up numbers.
 *
 * Purely presentational. Every effect is skipped when the reader asked for
 * reduced motion, and nothing here changes layout or data.
 */

const SPOTLIGHT_SELECTOR = [
  ".recent-card",
  ".stat-strip > div",
  ".import-method-grid > *",
  ".management-grid > *",
  ".achievement-grid > *",
  ".pattern-grid > *",
  ".data-health-grid > *",
].join(", ");

const COUNT_SELECTOR =
  "#statArticles, #statParagraphs, #statVocab, #statExercises, #heroStudyCount, #libraryCount, #favoriteCount";

const reducedMotion = () => Boolean(window.prefersReducedMotion?.());

/* ---------- Spotlight ---------- */

function markSpotlight() {
  document.querySelectorAll(SPOTLIGHT_SELECTOR).forEach((element) => {
    if (element.classList.contains("has-spotlight")) return;
    element.classList.add("has-spotlight");
    if (getComputedStyle(element).position === "static") {
      element.style.position = "relative";
    }
  });
}

let frame = 0;
let pending = null;

function applyPointer() {
  frame = 0;
  const point = pending;
  pending = null;
  if (!point || !point.element.isConnected) return;
  const box = point.element.getBoundingClientRect();
  point.element.style.setProperty("--mx", `${point.x - box.left}px`);
  point.element.style.setProperty("--my", `${point.y - box.top}px`);
}

document.addEventListener(
  "pointermove",
  (event) => {
    if (reducedMotion()) return;
    const target = event.target instanceof Element ? event.target : null;
    const element = target?.closest(".has-spotlight");
    if (!element) return;
    pending = { element, x: event.clientX, y: event.clientY };
    if (!frame) frame = requestAnimationFrame(applyPointer);
  },
  { passive: true }
);

/* ---------- Count-up numbers ---------- */

const lastText = new WeakMap();
const NUMBER_PATTERN = /^(\D*)(\d[\d,]*)(\D*)$/;

function tweenNumber(element) {
  const text = (element.textContent || "").trim();
  const entry = lastText.get(element);
  if (!entry) {
    lastText.set(element, { text, own: text, token: 0 });
    return;
  }
  // Our own animation frames echo back through the observer: ignore them.
  if (text === entry.own) {
    entry.text = text;
    return;
  }
  const previous = entry.text;
  entry.text = text;
  if (reducedMotion()) return;
  const next = NUMBER_PATTERN.exec(text);
  const before = NUMBER_PATTERN.exec(previous);
  if (!next || !before || next[2] === before[2]) return;
  const from = Number(before[2].replace(/,/g, ""));
  const to = Number(next[2].replace(/,/g, ""));
  if (!Number.isFinite(from) || !Number.isFinite(to)) return;
  const prefix = next[1];
  const suffix = next[3];
  const grouped = next[2].includes(",");
  const started = performance.now();
  const duration = 620;
  const token = (entry.token += 1);
  const step = (now) => {
    if (!element.isConnected || entry.token !== token) return;
    const progress = Math.min(1, (now - started) / duration);
    const eased = 1 - Math.pow(1 - progress, 4);
    const value = Math.round(from + (to - from) * eased);
    const frame =
      prefix + (grouped ? value.toLocaleString("en-US") : String(value)) + suffix;
    entry.own = frame;
    element.textContent = frame;
    if (progress < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

const countObserver = new MutationObserver((records) => {
  for (const record of records) {
    const node = record.target.nodeType === 1 ? record.target : record.target.parentElement;
    if (node?.matches?.(COUNT_SELECTOR)) tweenNumber(node);
  }
});

document.querySelectorAll(COUNT_SELECTOR).forEach((element) => {
  const text = (element.textContent || "").trim();
  lastText.set(element, { text, own: text, token: 0 });
  countObserver.observe(element, { childList: true, characterData: true, subtree: true });
});

/* ---------- Keep up with re-rendered cards ---------- */

markSpotlight();

let scanTimer = 0;
new MutationObserver(() => {
  window.clearTimeout(scanTimer);
  scanTimer = window.setTimeout(markSpotlight, 180);
}).observe(document.body, { childList: true, subtree: true });
