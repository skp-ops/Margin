/** Validate same-origin study iframe messages before dispatching notebook actions. */

const STUDY_MESSAGE_TYPES = new Set([
  "periodical-collect-vocab",
  "periodical-collect-text",
  "periodical-collect-pattern",
  "periodical-annotation-create",
  "periodical-annotation-draft",
  "periodical-annotation-select",
  "periodical-qa-paragraph",
  "periodical-dismiss-drawers",
]);
const STUDY_MESSAGE_MAX_BYTES = 16_000;

function boundedText(value, maximum) {
  return String(value ?? "").trim().slice(0, maximum);
}

function normalizeAlternative(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const alternative = {
    expr: boundedText(value.expr || value.expression, 300),
    usage: boundedText(value.usage || value.note, 1_200),
    example: boundedText(value.example || value.example_en || value.example_cn, 2_000),
  };
  return Object.values(alternative).some(Boolean) ? alternative : {};
}

function normalizeStudyPayload(type, raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  if (type === "periodical-dismiss-drawers") return {};
  if (type === "periodical-collect-vocab") {
    const term = boundedText(raw.term, 120);
    if (!term) return null;
    const context = raw.context && typeof raw.context === "object" ? raw.context : {};
    return {
      term,
      meaning: boundedText(raw.meaning, 2_000),
      pos: boundedText(raw.pos, 200),
      phonetic: boundedText(raw.phonetic, 200),
      tier: ["must_master", "writing_upgrade", "obscure"].includes(raw.tier)
        ? raw.tier
        : "must_master",
      writing_alt: normalizeAlternative(raw.writing_alt),
      spoken_alt: normalizeAlternative(raw.spoken_alt),
      context: {
        article_id: boundedText(context.article_id, 160),
        paragraph: Math.max(0, Number(context.paragraph) || 0),
      },
    };
  }
  if (type === "periodical-collect-text") {
    const text = boundedText(raw.text, 160);
    if (!text) return null;
    const context = raw.context && typeof raw.context === "object" ? raw.context : {};
    return {
      text,
      context: {
        article_id: boundedText(context.article_id, 160),
        paragraph: Math.max(0, Number(context.paragraph) || 0),
        sentence: boundedText(context.sentence, 4_000),
      },
    };
  }
  if (type === "periodical-qa-paragraph") {
    const articleId = boundedText(raw.article_id, 160);
    const paragraphIndex = Number(raw.paragraph_index);
    const active = state.activeArticle;
    if (
      !articleId ||
      !active ||
      ![active.id, active.article_uid].filter(Boolean).includes(articleId) ||
      !Number.isInteger(paragraphIndex) ||
      paragraphIndex < 0
    ) {
      return null;
    }
    let selection = null;
    if (raw.selection != null) {
      if (
        typeof raw.selection !== "object" ||
        Array.isArray(raw.selection)
      ) {
        return null;
      }
      const quote = boundedText(raw.selection.quote, 4_000);
      const startOffset = Math.max(0, Number(raw.selection.start_offset) || 0);
      const endOffset = Math.max(
        startOffset,
        Number(raw.selection.end_offset) || startOffset
      );
      if (!quote) return null;
      selection = {
        quote,
        text_kind: raw.selection.text_kind === "cn" ? "cn" : "en",
        start_offset: startOffset,
        end_offset: endOffset,
      };
    }
    return {
      article_uid: active.article_uid || active.id,
      paragraph_index: paragraphIndex,
      selection,
    };
  }
  if (type.startsWith("periodical-annotation-")) {
    if (type === "periodical-annotation-select") {
      const annotationId = boundedText(raw.annotation_id, 160);
      return annotationId ? { annotation_id: annotationId } : null;
    }
    const articleId = boundedText(raw.article_id, 160);
    const quote = boundedText(raw.quote, 4_000);
    const paragraphIndex = Number(raw.paragraph_index);
    if (
      !articleId ||
      !quote ||
      !Number.isInteger(paragraphIndex) ||
      paragraphIndex < 0
    ) {
      return null;
    }
    const active = state.activeArticle;
    if (
      !active ||
      ![active.id, active.article_uid].filter(Boolean).includes(articleId)
    ) {
      return null;
    }
    const startOffset = Math.max(0, Number(raw.start_offset) || 0);
    const endOffset = Math.max(startOffset, Number(raw.end_offset) || startOffset);
    return {
      article_uid: active.article_uid || active.id,
      paragraph_index: paragraphIndex,
      quote,
      start_offset: startOffset,
      end_offset: endOffset,
      text_kind: raw.text_kind === "cn" ? "cn" : "en",
      color: ["argument", "evidence", "turn", "question"].includes(raw.color)
        ? raw.color
        : "argument",
    };
  }
  const pattern = boundedText(raw.pattern, 2_000);
  if (!pattern) return null;
  return {
    pattern,
    source_sentence: boundedText(raw.source_sentence, 4_000),
    usage: boundedText(raw.usage, 2_000),
    source_article_id: boundedText(raw.source_article_id, 160),
  };
}

window.handleStudyMessage = function handleStudyMessage(event) {
  if (event.origin !== window.location.origin) return false;
  const frame = $("#studyFrame");
  if (!frame || event.source !== frame.contentWindow) return false;
  const message = event.data;
  if (!message || !STUDY_MESSAGE_TYPES.has(message.type)) return false;
  let serialized;
  try {
    serialized = JSON.stringify(message);
  } catch (_) {
    return false;
  }
  if (!serialized || serialized.length > STUDY_MESSAGE_MAX_BYTES) return false;
  const payload = normalizeStudyPayload(message.type, message.payload);
  if (!payload) return false;
  if (message.type === "periodical-collect-vocab") {
    void collectVocabFromStudy(payload);
  } else if (message.type === "periodical-collect-text") {
    void collectTextFromStudy(payload);
  } else if (message.type === "periodical-collect-pattern") {
    void collectPatternFromStudy(payload);
  } else if (message.type === "periodical-annotation-create") {
    void createAnnotationFromStudy(payload);
  } else if (message.type === "periodical-annotation-draft") {
    openAnnotationDraft(payload);
  } else if (message.type === "periodical-qa-paragraph") {
    openQaDrawerForParagraph(payload);
  } else if (message.type === "periodical-dismiss-drawers") {
    const qaDrawer = $("#qaDrawer");
    if (qaDrawer && !qaDrawer.hidden) {
      closeQaDrawer({ restoreFocus: false });
    }
    const annotationDrawer = $("#annotationDrawer");
    if (annotationDrawer && !annotationDrawer.hidden) {
      closeAnnotationDrawer({ restoreFocus: false });
    }
  } else {
    focusAnnotation(annotationIdFor(payload));
  }
  return true;
};

function annotationIdFor(payload) {
  return String(payload?.annotation_id || "");
}
