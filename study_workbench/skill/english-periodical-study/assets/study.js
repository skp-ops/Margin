(() => {
  "use strict";

  const study = JSON.parse(document.getElementById("study-data").textContent);
  const storageKey = study.storageKey;
  let state = { mastered: {}, practice: {}, vocabMastered: {} };
  try {
    state = { ...state, ...JSON.parse(localStorage.getItem(storageKey) || "{}") };
  } catch (_) {
    // A blocked or malformed localStorage entry should not break the study page.
  }

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const escapeHTML = (value) =>
    String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");

  function saveState() {
    try {
      localStorage.setItem(storageKey, JSON.stringify(state));
    } catch (_) {
      // Study still works in private browsing when persistence is unavailable.
    }
  }

  const chapterBlocks = $$(".chapter-block");
  let activeSectionIndex = chapterBlocks.length ? 0 : -1;
  let sectionReadRatios = Array.isArray(state.readingSections)
    ? state.readingSections.slice(0, chapterBlocks.length)
    : [];

  function sectionRange(index = activeSectionIndex) {
    const block = chapterBlocks[index];
    if (!block) return null;
    const start = Number(block.dataset.sectionStart);
    const end = Number(block.dataset.sectionEnd);
    return Number.isFinite(start) && Number.isFinite(end) ? { start, end } : null;
  }

  function isInActiveSection(element) {
    const range = sectionRange();
    if (!range) return true;
    const paragraph = Number(element?.dataset?.paragraphIndex);
    return (
      Number.isFinite(paragraph) &&
      paragraph >= range.start &&
      paragraph <= range.end
    );
  }

  function activateSection(index, options = {}) {
    if (!chapterBlocks.length) return;
    const next = Number(index);
    if (!Number.isInteger(next) || next < 0 || next >= chapterBlocks.length) return;
    activeSectionIndex = next;
    chapterBlocks.forEach((block, blockIndex) => {
      const active = blockIndex === next;
      block.classList.toggle("active", active);
      if (active) block.setAttribute("aria-current", "page");
      else block.removeAttribute("aria-current");
    });
    applyReadingSectionFilter();
    applyAnalysisFilter();
    applyExerciseFilter();
    applyVocabFilter();
    updatePracticeProgress();
    updateSectionCounts();
    updateReadingProgress();
    if (options.scrollToStart) {
      requestAnimationFrame(() => {
        const range = sectionRange();
        const card = $$(".reading-card").find((item) => {
          const paragraph = Number(item.dataset.paragraphIndex);
          return range && paragraph >= range.start && paragraph <= range.end;
        });
        if (card) {
          card.scrollIntoView({ behavior: "smooth", block: "start" });
          card.classList.remove("focus-flash");
          requestAnimationFrame(() => {
            card.classList.add("focus-flash");
            setTimeout(() => card.classList.remove("focus-flash"), 900);
          });
          updateReadingProgress();
        }
      });
    }
  }

  function activateSectionForParagraph(paragraph, zeroBased = false) {
    const number = Number(paragraph);
    if (!Number.isFinite(number) || !chapterBlocks.length) return;
    const paragraphIndex = zeroBased ? number + 1 : number;
    const index = chapterBlocks.findIndex((block) => {
      const start = Number(block.dataset.sectionStart);
      const end = Number(block.dataset.sectionEnd);
      return paragraphIndex >= start && paragraphIndex <= end;
    });
    if (index >= 0) activateSection(index);
  }

  function applyReadingSectionFilter() {
    $$(".reading-card").forEach((card) => {
      card.hidden = !isInActiveSection(card);
    });
  }

  function updateSectionCounts() {
    const analysisCards = $$("#analysis-groups .analysis-card").filter(isInActiveSection);
    const practiceCards = $$(".exercise-card").filter(isInActiveSection);
    const vocabRows = $$(".summary-row").filter(isInActiveSection);
    const analysisCounts = {
      all: analysisCards.length,
      word: analysisCards.filter((card) => card.dataset.kind === "vocab-word").length,
      phrase: analysisCards.filter((card) => card.dataset.kind === "vocab-phrase").length,
      short_sentence: analysisCards.filter(
        (card) => card.dataset.kind === "vocab-short_sentence"
      ).length,
      pattern: analysisCards.filter((card) => card.dataset.kind === "vocab-pattern").length,
    };
    Object.entries(analysisCounts).forEach(([kind, count]) => {
      const target = $(`[data-analysis-count="${kind}"]`);
      if (target) target.textContent = String(count);
    });
    $$("[data-practice-count]").forEach((target) => {
      const type = target.dataset.practiceCount;
      target.textContent = String(
        type === "all"
          ? practiceCards.length
          : practiceCards.filter((card) => card.dataset.type === type).length
      );
    });
    $$("[data-vocab-count]").forEach((target) => {
      target.textContent = String(
        vocabRows.filter((row) => row.dataset.tier === target.dataset.vocabCount).length
      );
    });
    const tabCounts = {
      analysis: analysisCards.length,
      practice: practiceCards.length,
      vocab: vocabRows.length,
    };
    Object.entries(tabCounts).forEach(([view, count]) => {
      const target = $(`[data-tab-count="${view}"]`);
      if (target) target.textContent = String(count);
    });
  }

  function switchView(view, options = {}) {
    $$(".main-tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.view === view));
    $$(".view-panel").forEach((panel) => panel.classList.toggle("active", panel.id === `view-${view}`));
    if (!options.keepScroll) {
      const panel = document.getElementById(`view-${view}`);
      const top = panel ? panel.getBoundingClientRect().top + window.scrollY - 82 : 0;
      window.scrollTo({ top, behavior: options.instant ? "auto" : "smooth" });
    }
    if (view === "practice") updatePracticeProgress();
    if (view === "reading") updateReadingProgress();
  }

  $$(".main-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  $$("[data-goto-view]").forEach((button) => {
    button.addEventListener("click", () => {
      const view = button.dataset.gotoView;
      const paragraph = button.dataset.paragraphJump;
      activateSectionForParagraph(paragraph);
      switchView(view, { keepScroll: true });
      requestAnimationFrame(() => {
        let target = null;
        if (view === "analysis") {
          const query = $("#analysis-search");
          if (query) query.value = "";
          setAnalysisFilter("all");
          target = $(`.analysis-group[data-group-paragraph="${CSS.escape(paragraph)}"]`);
        } else if (view === "practice") {
          setExerciseFilter("all");
          const firstForParagraph = $(`.exercise-card[data-paragraph="${CSS.escape(paragraph)}"]`);
          if (firstForParagraph) {
            firstForParagraph.open = true;
            target = firstForParagraph;
          }
        }
        if (target) {
          target.scrollIntoView({ behavior: "smooth", block: "start" });
          target.classList.add("focus-flash");
          setTimeout(() => target.classList.remove("focus-flash"), 900);
        }
      });
    });
  });

  // Novel-style chapter selector: each block jumps to its chapter's first
  // paragraph and becomes the active section for every study view.
  document.addEventListener("click", (event) => {
    const block = event.target.closest(".chapter-block");
    if (!block) return;
    switchView("reading", { keepScroll: true });
    activateSection(Number(block.dataset.sectionIndex), { scrollToStart: true });
  });

  window.__periodicalStudyFocusParagraph = (paragraphIndex) => {
    activateSectionForParagraph(paragraphIndex, true);
  };

  const progressBar = $("#reading-progress-bar");
  function updateReadingProgress() {
    if (!progressBar) return;
    const readingPanel = $("#view-reading");
    if (chapterBlocks.length && !readingPanel?.classList.contains("active")) return;

    let percent = 0;
    if (chapterBlocks.length) {
      if (sectionReadRatios.length !== chapterBlocks.length) {
        sectionReadRatios = Array.from(
          { length: chapterBlocks.length },
          (_unused, index) => Number(sectionReadRatios[index]) || 0
        );
      }
      const sectionCards = $$(".reading-card").filter(isInActiveSection);
      if (sectionCards.length) {
        const first = sectionCards[0].getBoundingClientRect();
        const last = sectionCards[sectionCards.length - 1].getBoundingClientRect();
        const sectionTop = first.top + window.scrollY;
        const sectionBottom = last.bottom + window.scrollY;
        const readingAnchor = window.scrollY + Math.max(1, window.innerHeight - 24);
        let ratio = Math.min(
          1,
          Math.max(0, (readingAnchor - sectionTop) / Math.max(1, sectionBottom - sectionTop))
        );
        const atPageBottom =
          window.scrollY + window.innerHeight >=
          document.documentElement.scrollHeight - 2;
        const sectionAtViewportBottom =
          last.bottom <= window.innerHeight + 8;
        if (
          sectionAtViewportBottom ||
          (atPageBottom && activeSectionIndex === chapterBlocks.length - 1)
        ) {
          ratio = 1;
        }
        const previousRatio = sectionReadRatios[activeSectionIndex] || 0;
        if (ratio > previousRatio) {
          sectionReadRatios[activeSectionIndex] = ratio;
          state.readingSections = sectionReadRatios.slice();
          if (ratio >= 1 || ratio - previousRatio >= 0.05) saveState();
        }
      }
      const totalRatio = sectionReadRatios.reduce((total, ratio) => total + ratio, 0);
      percent = (totalRatio / chapterBlocks.length) * 100;
    } else {
      const scrollable = Math.max(
        1,
        document.documentElement.scrollHeight - window.innerHeight
      );
      percent = (window.scrollY / scrollable) * 100;
    }

    percent = Math.min(100, Math.max(0, percent));
    if (percent >= 99.95) percent = 100;
    progressBar.style.width = `${percent}%`;
    progressBar.dataset.progress = percent.toFixed(1);
  }
  window.addEventListener("scroll", updateReadingProgress, { passive: true });
  window.addEventListener("resize", updateReadingProgress);
  updateReadingProgress();

  function setTranslationOpen(toggle, open) {
    const content = document.getElementById(toggle.getAttribute("aria-controls"));
    if (!content) return;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.classList.toggle("is-open", open);
    content.hidden = !open;
  }

  $$("[data-translation-toggle]").forEach((toggle) => {
    toggle.addEventListener("click", () => {
      setTranslationOpen(toggle, toggle.getAttribute("aria-expanded") !== "true");
    });
  });

  function setAllTranslations(open) {
    $$("[data-translation-toggle]").forEach((toggle) => {
      setTranslationOpen(toggle, open);
    });
  }
  $("#open-all-translations")?.addEventListener("click", () => setAllTranslations(true));
  $("#close-all-translations")?.addEventListener("click", () => setAllTranslations(false));

  // The panel's own <summary> is the single control; just keep it in view.
  $$(".inline-analysis-panel").forEach((panel) => {
    panel.addEventListener("toggle", () => {
      if (panel.open) {
        requestAnimationFrame(() => panel.scrollIntoView({ behavior: "smooth", block: "nearest" }));
      }
    });
  });

  let analysisFilter = "all";
  const analysisSearch = $("#analysis-search");

  function applyAnalysisFilter() {
    const query = (analysisSearch?.value || "").trim().toLowerCase();
    $$("#analysis-groups .analysis-card").forEach((card) => {
      const sectionMatch = isInActiveSection(card);
      const wantsKind = analysisFilter === "all" || card.dataset.kind === `vocab-${analysisFilter}`;
      const textMatch = !query || (card.dataset.search || "").toLowerCase().includes(query);
      card.hidden = !(sectionMatch && wantsKind && textMatch);
    });
    let visibleGroups = 0;
    $$("#analysis-groups .analysis-group").forEach((group) => {
      const hasVisible = $$(".analysis-card", group).some((card) => !card.hidden);
      group.hidden = !hasVisible;
      if (hasVisible) visibleGroups += 1;
    });
    const empty = $("#analysis-empty");
    if (empty) empty.hidden = visibleGroups > 0;
  }

  function setAnalysisFilter(kind) {
    analysisFilter = kind;
    $$("[data-analysis-filter]").forEach((button) => {
      button.classList.toggle("active", button.dataset.analysisFilter === kind);
    });
    applyAnalysisFilter();
  }

  $$("[data-analysis-filter]").forEach((button) => {
    button.addEventListener("click", () => setAnalysisFilter(button.dataset.analysisFilter));
  });
  analysisSearch?.addEventListener("input", applyAnalysisFilter);

  let exerciseFilter = "all";

  function setExerciseFilter(type) {
    exerciseFilter = type;
    $$("[data-exercise-filter]").forEach((button) => {
      button.classList.toggle("active", button.dataset.exerciseFilter === type);
    });
    applyExerciseFilter();
  }

  function applyExerciseFilter() {
    const cards = $$(".exercise-card");
    cards.forEach((card) => {
      const sectionMatch = isInActiveSection(card);
      const typeMatch = exerciseFilter === "all" || card.dataset.type === exerciseFilter;
      card.hidden = !(sectionMatch && typeMatch);
    });
    const empty = $("#exercise-empty");
    if (empty) empty.hidden = cards.some((card) => !card.hidden);
  }

  $$("[data-exercise-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      setExerciseFilter(button.dataset.exerciseFilter);
    });
  });

  function updatePracticeProgress() {
    const cards = $$(".exercise-card");
    let mastered = 0;
    let sectionTotal = 0;
    cards.forEach((card) => {
      const record = state.practice[card.dataset.exerciseId] || {};
      const cardMastered =
        record.status === "correct" ||
        (card.dataset.type !== "choice" && record.confidence === "easy");
      card.classList.toggle("is-mastered", cardMastered);
      if (isInActiveSection(card)) {
        sectionTotal += 1;
        if (cardMastered) mastered += 1;
      }
      if (record.status === "correct") {
        const correctOption = $('[data-correct="true"]', card);
        if (correctOption) correctOption.classList.add("is-correct");
        $$(".option-button", card).forEach((button) => (button.disabled = true));
        const answer = $(".reference-answer", card);
        const confidence = $(".confidence-row", card);
        if (answer) answer.hidden = false;
        if (confidence) confidence.hidden = false;
      }
      $$("[data-confidence]", card).forEach((button) => {
        button.classList.toggle("selected", button.dataset.confidence === record.confidence);
      });
    });
    const text = $("#practice-progress-text");
    const bar = $("#practice-progress-bar");
    if (text) text.textContent = `${mastered} / ${sectionTotal}`;
    if (bar) {
      bar.style.width = sectionTotal ? `${(mastered / sectionTotal) * 100}%` : "0%";
    }
  }

  document.addEventListener("click", (event) => {
    const option = event.target.closest(".option-button");
    if (option) {
      const card = option.closest(".exercise-card");
      const exerciseId = card.dataset.exerciseId;
      const isCorrect = option.dataset.correct === "true";
      const record = state.practice[exerciseId] || {};
      if (record.status === "correct") return;
      $$(".option-button", card).forEach((button) => {
        if (button.dataset.correct === "true" && isCorrect) button.classList.add("is-correct");
      });
      if (isCorrect) {
        option.classList.add("is-correct");
        state.practice[exerciseId] = { ...record, status: "correct" };
        saveState();
        const feedback = $(".choice-feedback", card);
        if (feedback) {
          feedback.textContent = "判断正确。继续看参考说明，并尝试用这个表达复述一次。";
          feedback.style.color = "#0f6d63";
        }
        $$(".option-button", card).forEach((button) => (button.disabled = true));
        const answer = $(".reference-answer", card);
        const confidence = $(".confidence-row", card);
        if (answer) answer.hidden = false;
        if (confidence) confidence.hidden = false;
      } else {
        option.classList.add("is-wrong");
        const feedback = $(".choice-feedback", card);
        if (feedback) {
          feedback.textContent = "这个选项不符合语境，再看一遍搭配和句意。";
          feedback.style.color = "#a33d2c";
        }
      }
      updatePracticeProgress();
      return;
    }

    const reveal = event.target.closest(".reveal-answer");
    if (reveal) {
      const card = reveal.closest(".exercise-card");
      const answer = $(".reference-answer", card);
      const confidence = $(".confidence-row", card);
      const opening = Boolean(answer?.hidden);
      if (answer) answer.hidden = !opening;
      if (confidence) confidence.hidden = !opening;
      reveal.textContent = opening ? "收起参考" : "对照参考";
      reveal.setAttribute("aria-expanded", String(opening));
      return;
    }

    const confidence = event.target.closest("[data-confidence]");
    if (confidence) {
      const card = confidence.closest(".exercise-card");
      const exerciseId = card.dataset.exerciseId;
      state.practice[exerciseId] = {
        ...(state.practice[exerciseId] || {}),
        confidence: confidence.dataset.confidence,
      };
      saveState();
      updatePracticeProgress();
    }
  });

  $("#reset-practice")?.addEventListener("click", () => {
    state.practice = {};
    saveState();
    $$(".option-button").forEach((button) => {
      button.disabled = false;
      button.classList.remove("is-correct", "is-wrong");
    });
    $$(".choice-feedback").forEach((feedback) => (feedback.textContent = ""));
    $$(".reference-answer, .confidence-row").forEach((element) => (element.hidden = true));
    $$(".reveal-answer").forEach((button) => {
      button.disabled = false;
      button.textContent = "对照参考";
      button.setAttribute("aria-expanded", "false");
    });
    updatePracticeProgress();
  });

  let vocabFilter = "all";
  const vocabSearch = $("#vocab-search");
  function applyVocabFilter() {
    const query = (vocabSearch?.value || "").trim().toLowerCase();
    $$(".summary-row").forEach((row) => {
      const sectionMatch = isInActiveSection(row);
      const tierMatch = vocabFilter === "all" || row.dataset.tier === vocabFilter;
      const textMatch = !query || row.textContent.toLowerCase().includes(query);
      row.hidden = !(sectionMatch && tierMatch && textMatch);
    });
  }
  $$("[data-vocab-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      vocabFilter = button.dataset.vocabFilter;
      $$("[data-vocab-filter]").forEach((item) => item.classList.toggle("active", item === button));
      applyVocabFilter();
    });
  });
  vocabSearch?.addEventListener("input", applyVocabFilter);
  $$(".mastered-check").forEach((checkbox) => {
    const key = checkbox.dataset.key;
    checkbox.checked = Boolean(state.vocabMastered[key]);
    checkbox.closest("tr").classList.toggle("is-mastered", checkbox.checked);
    checkbox.addEventListener("change", () => {
      state.vocabMastered[key] = checkbox.checked;
      checkbox.closest("tr").classList.toggle("is-mastered", checkbox.checked);
      saveState();
    });
  });

  if (chapterBlocks.length) activateSection(0);
  else updateSectionCounts();

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      let copied = false;
      try {
        copied = document.execCommand("copy");
      } catch (_) {
        copied = false;
      }
      textarea.remove();
      return copied;
    }
  }

  function copyableVocabTsv() {
    const range = sectionRange();
    if (!range || !study.tsv) return study.tsv || "";
    const [header, ...rows] = String(study.tsv).split("\n");
    return [
      header,
      ...rows.filter((row) => {
        const paragraph = Number(row.split("\t")[6]);
        return Number.isFinite(paragraph) && paragraph >= range.start && paragraph <= range.end;
      }),
    ].join("\n");
  }

  $("#copy-vocab-btn")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const original = button.textContent;
    const copied = await copyText(copyableVocabTsv());
    button.textContent = copied ? "已复制，可粘贴到表格或 Anki" : "复制失败，请检查权限";
    setTimeout(() => (button.textContent = original), 2200);
  });

  const dictionaryPanel = $("#dictionary-panel");
  const dictionaryInput = $("#dictionary-input");
  const dictionaryResult = $("#dictionary-result");
  const dictionaryStatus = $("#dictionary-status");
  const dictionaryAutocomplete = $("#dictionary-autocomplete");
  let dictionaryMap = null;
  let dictionaryWords = [];
  let dictionaryLoadPromise = null;
  let dictionaryRequestId = 0;
  let autocompleteRequestId = 0;

  function openDictionary(query = "", shouldFocus = true) {
    if (window.innerWidth <= 980) {
      dictionaryPanel?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (query) {
      lookupWord(query);
    } else if (shouldFocus) {
      setTimeout(() => dictionaryInput?.focus(), 120);
    }
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideDictionaryAutocomplete();
    if (event.key === "/" && !["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) {
      event.preventDefault();
      openDictionary();
    }
  });

  async function decompressGzipBytes(bytes) {
    if (typeof DecompressionStream === "undefined") {
      throw new Error("当前浏览器不支持本地离线词典解压，请使用新版浏览器或联网查询。");
    }
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).text();
  }

  async function decompressBase64(encoded) {
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return decompressGzipBytes(bytes);
  }

  async function loadExternalDictionaryText() {
    const encoded = await new Promise((resolve, reject) => {
      if (window.__PERIODICAL_COLLINS_DICT_B64__) {
        resolve(window.__PERIODICAL_COLLINS_DICT_B64__);
        return;
      }
      const script = document.createElement("script");
      script.src = study.dictionarySourceUrl;
      script.onload = () => {
        const loaded = window.__PERIODICAL_COLLINS_DICT_B64__;
        if (loaded) resolve(loaded);
        else reject(new Error("词典脚本格式无效"));
      };
      script.onerror = () => reject(new Error("浏览器拒绝加载本地词典脚本"));
      document.head.appendChild(script);
    }).catch(() => {
      throw new Error(
        `无法读取本地词典：${study.dictionarySourcePath}。请确认文件未移动，且浏览器允许加载本地脚本；本次将使用在线查询。`
      );
    });
    const text = await decompressBase64(encoded);
    try {
      delete window.__PERIODICAL_COLLINS_DICT_B64__;
    } catch (_) {
      window.__PERIODICAL_COLLINS_DICT_B64__ = "";
    }
    return text;
  }

  async function ensureOfflineDictionary() {
    if (dictionaryMap) return true;
    if (dictionaryLoadPromise) return dictionaryLoadPromise;
    if (study.dictionaryMode === "embedded" && !study.offlineDictionary) return false;
    if (study.dictionaryMode === "external" && !study.dictionarySourceUrl) return false;
    if (study.dictionaryMode === "none") return false;
    dictionaryLoadPromise = (async () => {
      if (dictionaryStatus) {
        dictionaryStatus.textContent =
          study.dictionaryMode === "embedded" ? "正在载入内嵌柯林斯词典…" : "正在读取本地柯林斯词典…";
      }
      const text =
        study.dictionaryMode === "embedded"
          ? await decompressBase64(study.offlineDictionary)
          : await loadExternalDictionaryText();
      const entries = JSON.parse(text);
      dictionaryMap = new Map(entries.map((entry) => [entry.w.toLowerCase(), entry]));
      dictionaryWords = entries.map((entry) => entry.w.toLowerCase()).sort();
      if (dictionaryStatus) {
        const readiness = study.dictionaryMode === "embedded" ? "内嵌词典已就绪" : "本地词典已连接";
        dictionaryStatus.textContent = `${readiness} · ${entries.length.toLocaleString()} 个词条`;
      }
      return true;
    })().catch((error) => {
      if (dictionaryStatus) dictionaryStatus.textContent = error.message;
      return false;
    });
    return dictionaryLoadPromise;
  }

  function normalizeQuery(value) {
    return String(value || "")
      .trim()
      .toLowerCase()
      .replace(/^[^a-z]+|[^a-z'-]+$/g, "");
  }

  function lookupVariants(query) {
    const variants = [query];
    if (query.endsWith("ies") && query.length > 4) variants.push(`${query.slice(0, -3)}y`);
    if (query.endsWith("es") && query.length > 4) variants.push(query.slice(0, -2));
    if (query.endsWith("s") && query.length > 3) variants.push(query.slice(0, -1));
    if (query.endsWith("ing") && query.length > 5) {
      variants.push(query.slice(0, -3), `${query.slice(0, -3)}e`);
    }
    if (query.endsWith("ed") && query.length > 4) {
      variants.push(query.slice(0, -2), query.slice(0, -1));
    }
    return [...new Set(variants)];
  }

  function findOfflineEntry(query) {
    for (const variant of lookupVariants(query)) {
      if (dictionaryMap.has(variant)) return dictionaryMap.get(variant);
    }
    return null;
  }

  function offlineSuggestions(query, limit = 5) {
    if (!dictionaryWords.length || !query) return [];
    let low = 0;
    let high = dictionaryWords.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (dictionaryWords[mid] < query) low = mid + 1;
      else high = mid;
    }
    return dictionaryWords.slice(low, low + limit).filter((word) => word.startsWith(query));
  }

  let autocompleteItems = [];
  let autocompleteIndex = -1;

  function hideDictionaryAutocomplete() {
    if (!dictionaryAutocomplete) return;
    autocompleteRequestId += 1;
    dictionaryAutocomplete.hidden = true;
    dictionaryAutocomplete.innerHTML = "";
    dictionaryInput?.setAttribute("aria-expanded", "false");
    autocompleteItems = [];
    autocompleteIndex = -1;
  }

  function renderDictionaryAutocomplete(items, loading = false) {
    if (!dictionaryAutocomplete) return;
    autocompleteItems = items;
    autocompleteIndex = -1;
    if (!items.length && !loading) {
      hideDictionaryAutocomplete();
      return;
    }
    const itemHTML = items
      .map(
        (item, index) => `
        <button type="button" class="dictionary-suggestion" role="option"
                data-suggestion-index="${index}" data-lookup="${escapeHTML(item.word)}">
          <span class="suggestion-word">${escapeHTML(item.word)}</span>
          <span class="suggestion-detail">${escapeHTML(item.detail || "")}</span>
          <span class="suggestion-source">${escapeHTML(item.source || "")}</span>
        </button>`
      )
      .join("");
    dictionaryAutocomplete.innerHTML =
      itemHTML + (loading ? '<div class="autocomplete-loading">正在加载完整词库…</div>' : "");
    dictionaryAutocomplete.hidden = false;
    dictionaryInput?.setAttribute("aria-expanded", "true");
  }

  function setAutocompleteIndex(nextIndex) {
    const buttons = $$(".dictionary-suggestion", dictionaryAutocomplete);
    if (!buttons.length) return;
    autocompleteIndex = (nextIndex + buttons.length) % buttons.length;
    buttons.forEach((button, index) => {
      const active = index === autocompleteIndex;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      if (active) button.scrollIntoView({ block: "nearest" });
    });
  }

  async function updateDictionaryAutocomplete() {
    const query = normalizeQuery(dictionaryInput?.value || "");
    const requestId = ++autocompleteRequestId;
    if (!query) {
      hideDictionaryAutocomplete();
      return;
    }

    const articleMatches = Object.values(study.glossary)
      .filter((entry) => entry.term.toLowerCase().startsWith(query))
      .slice(0, 4)
      .map((entry) => ({
        word: entry.term,
        detail: entry.meaning,
        source: "本篇",
      }));

    if (!dictionaryMap && study.dictionaryMode !== "none") {
      renderDictionaryAutocomplete(articleMatches, true);
    }
    const hasOffline = await ensureOfflineDictionary();
    if (requestId !== autocompleteRequestId) return;

    const seen = new Set();
    const items = [];
    for (const item of articleMatches) {
      const key = item.word.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        items.push(item);
      }
    }
    if (hasOffline) {
      for (const word of offlineSuggestions(query, 10)) {
        if (seen.has(word)) continue;
        seen.add(word);
        const entry = dictionaryMap.get(word);
        items.push({
          word: entry?.w || word,
          detail: entry?.d?.[0]?.c || "",
          source: "Collins",
        });
        if (items.length >= 8) break;
      }
    }
    renderDictionaryAutocomplete(items.slice(0, 8));
  }

  function findGlossary(query) {
    if (study.glossary[query]) return study.glossary[query];
    for (const variant of lookupVariants(query)) {
      if (study.glossary[variant]) return study.glossary[variant];
    }
    return null;
  }

  function renderOfflineEntry(entry) {
    const senses = (entry.d || [])
      .map((sense) => {
        const example = sense.x?.[0];
        return `
          <div class="dict-sense">
            <div class="dict-sense-head"><span>${escapeHTML(sense.p || "释义")}</span></div>
            <div class="dict-sense-cn">${escapeHTML(sense.c || "—")}</div>
            <div class="dict-sense-en">${escapeHTML(sense.e || "")}</div>
            ${sense.g ? `<div class="dict-sense-en">${escapeHTML(sense.g)}</div>` : ""}
            ${
              example
                ? `<div class="dict-example">${escapeHTML(example.en)}<span>${escapeHTML(example.cn || "")}</span></div>`
                : ""
            }
          </div>`;
      })
      .join("");
    return {
      headword: entry.w,
      stars: entry.s || "",
      senses,
      source: "离线柯林斯",
    };
  }

  function renderArticleGlossary(entry, headword) {
    return `
      <div class="dict-article-meaning">
        <strong>本篇语境 · P${escapeHTML(entry.paragraph)} · ${escapeHTML(entry.kind)}</strong>
        <div class="dict-headword-row"><span class="dict-headword">${escapeHTML(headword)}</span><span>${escapeHTML(entry.phonetic || "")}</span><span>${escapeHTML(entry.pos || "")}</span></div>
        <p>${escapeHTML(entry.meaning)}</p>
        ${entry.example ? `<p class="dict-example">${escapeHTML(entry.example)}<span>${escapeHTML(entry.exampleCn || "")}</span></p>` : ""}
      </div>`;
  }

  async function fetchOnlineEntry(query) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 9000);
    try {
      const response = await fetch(`https://api.dictionaryapi.dev/api/v2/entries/en/${encodeURIComponent(query)}`, {
        signal: controller.signal,
      });
      if (!response.ok) return null;
      const data = await response.json();
      const first = data?.[0];
      if (!first) return null;
      const senses = (first.meanings || [])
        .slice(0, 3)
        .map((meaning) => {
          const definition = meaning.definitions?.[0];
          const example = definition?.example;
          return `
            <div class="dict-sense">
              <div class="dict-sense-head"><span>${escapeHTML(meaning.partOfSpeech || "")}</span></div>
              <div class="dict-sense-cn">${escapeHTML(definition?.definition || "—")}</div>
              ${example ? `<div class="dict-example">${escapeHTML(example)}</div>` : ""}
            </div>`;
        })
        .join("");
      return {
        headword: first.word || query,
        phonetic: first.phonetic || first.phonetics?.find((item) => item.text)?.text || "",
        senses,
        source: "DictionaryAPI",
      };
    } catch (_) {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  function suggestionsHTML(words) {
    if (!words.length) return "";
    return `
      <div class="dict-notice">没有精确词条，你可能想查：</div>
      <div class="word-chips">${words
        .map((word) => `<button class="word-chip" data-lookup="${escapeHTML(word)}">${escapeHTML(word)}</button>`)
        .join("")}</div>`;
  }

  async function lookupWord(rawQuery) {
    const query = normalizeQuery(rawQuery);
    dictionaryInput.value = rawQuery;
    hideDictionaryAutocomplete();
    openDictionary("", false);
    if (!query) return;
    const requestId = ++dictionaryRequestId;
    dictionaryResult.innerHTML = '<div class="dict-loading">正在查找…</div>';
    if (dictionaryStatus) dictionaryStatus.textContent = "先查本篇语境，再查离线词典";
    const glossary = findGlossary(query);
    const hasOffline = await ensureOfflineDictionary();
    if (requestId !== dictionaryRequestId) return;
    const offline = hasOffline ? findOfflineEntry(query) : null;
    if (glossary || offline) {
      const offlineView = offline ? renderOfflineEntry(offline) : null;
      const headword = glossary?.term || offlineView?.headword || rawQuery;
      dictionaryResult.innerHTML = `
        <div class="dict-headword-row">
          <span class="dict-headword">${escapeHTML(headword)}</span>
          ${offlineView?.stars ? `<span class="stars">${escapeHTML(offlineView.stars)}</span>` : ""}
          ${offlineView?.phonetic ? `<span>${escapeHTML(offlineView.phonetic)}</span>` : ""}
          <span class="dict-source">${glossary ? "本篇 + " : ""}${offlineView ? escapeHTML(offlineView.source) : ""}</span>
        </div>
        ${glossary ? renderArticleGlossary(glossary, headword) : ""}
        ${offlineView ? `<div class="dict-senses">${offlineView.senses}</div>` : ""}
        <div class="dict-actions">
          <button type="button" data-copy-word="${escapeHTML(headword)}">复制单词</button>
        </div>`;
      return;
    }

    const suggestions = offlineSuggestions(query);
    if (suggestions.length) {
      dictionaryResult.innerHTML = suggestionsHTML(suggestions);
      return;
    }
    if (dictionaryStatus) dictionaryStatus.textContent = "本地未命中，正在尝试在线词典…";
    const online = await fetchOnlineEntry(query);
    if (requestId !== dictionaryRequestId) return;
    if (!online) {
      dictionaryResult.innerHTML = `
        <div class="dict-notice">没有查到 <strong>${escapeHTML(query)}</strong>。请检查拼写，或尝试该词的词典原形。</div>`;
      if (dictionaryStatus) dictionaryStatus.textContent = study.offlineDictionary ? "离线词典与在线词典均未命中" : "在线词典未命中";
      return;
    }
    dictionaryResult.innerHTML = `
      <div class="dict-headword-row">
        <span class="dict-headword">${escapeHTML(online.headword)}</span>
        <span>${escapeHTML(online.phonetic)}</span>
        <span class="dict-source">${escapeHTML(online.source)}</span>
      </div>
      <div class="dict-senses">${online.senses}</div>
      <div class="dict-actions"><button type="button" data-copy-word="${escapeHTML(online.headword)}">复制单词</button></div>`;
    if (dictionaryStatus) dictionaryStatus.textContent = "这是在线英文释义（离线词典未收录该词）";
  }

  $("#dictionary-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    lookupWord(dictionaryInput.value);
  });
  dictionaryInput?.addEventListener("input", updateDictionaryAutocomplete);
  dictionaryInput?.addEventListener("focus", updateDictionaryAutocomplete);
  dictionaryInput?.addEventListener("keydown", (event) => {
    if (!dictionaryAutocomplete || dictionaryAutocomplete.hidden) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setAutocompleteIndex(autocompleteIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setAutocompleteIndex(autocompleteIndex - 1);
    } else if (event.key === "Enter" && autocompleteIndex >= 0) {
      event.preventDefault();
      const selected = autocompleteItems[autocompleteIndex];
      if (selected) lookupWord(selected.word);
    }
  });
  $("#clear-dictionary")?.addEventListener("click", () => {
    dictionaryInput.value = "";
    hideDictionaryAutocomplete();
    dictionaryResult.innerHTML = `
      <div class="dictionary-placeholder">
        <span class="placeholder-letter">Aa</span>
        <p>点文中的标记词，或直接输入查询。</p>
        <small>优先使用本地词条；只有未命中时才尝试在线词典。</small>
      </div>`;
    dictionaryInput.focus();
  });

  document.addEventListener("click", async (event) => {
    const lookup = event.target.closest("[data-lookup]");
    if (lookup) {
      event.preventDefault();
      lookupWord(lookup.dataset.lookup);
      return;
    }
    const copyWord = event.target.closest("[data-copy-word]");
    if (copyWord) {
      const copied = await copyText(copyWord.dataset.copyWord);
      const original = copyWord.textContent;
      copyWord.textContent = copied ? "已复制" : "复制失败";
      setTimeout(() => (copyWord.textContent = original), 1600);
      return;
    }
    if (!event.target.closest(".dictionary-search")) hideDictionaryAutocomplete();
  });

  updatePracticeProgress();
  applyAnalysisFilter();
  applyExerciseFilter();
  applyVocabFilter();
})();
