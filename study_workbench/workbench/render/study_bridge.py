"""HTML bridge injectors for rendered periodical study pages."""

from __future__ import annotations

import json

from workbench.library.keys import legacy_study_storage_key, stable_study_storage_key


_ANNOTATION_BRIDGE_TEMPLATE = r"""
<script>
(function () {
  var ARTICLE_ID = __ARTICLE_ID__;
  var ARTICLE_UID = __ARTICLE_UID__;
  var COLOR_LABELS = {
    argument: '论点',
    evidence: '证据',
    turn: '转折',
    question: '疑问'
  };
  var pendingSelection = null;
  var selectionTimer = null;
  var termFocusTimer = null;

  var toolbar = document.createElement('div');
  toolbar.className = 'workbench-annotation-toolbar';
  toolbar.setAttribute('role', 'toolbar');
  toolbar.setAttribute('aria-label', '所选文本操作');
  toolbar.hidden = true;
  toolbar.innerHTML =
    '<button type="button" data-annotation-action="highlight">高亮</button>' +
    '<button type="button" data-annotation-action="note">写笔记</button>' +
    '<button type="button" data-annotation-action="vocab">加入词汇本</button>' +
    '<button type="button" data-annotation-action="ask">提问</button>';

  var status = document.createElement('div');
  status.className = 'workbench-annotation-status';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  document.body.appendChild(toolbar);
  document.body.appendChild(status);

  function switchToReadingView() {
    Array.prototype.slice.call(document.querySelectorAll('.main-tab')).forEach(function (tab) {
      tab.classList.toggle('active', tab.dataset.view === 'reading');
    });
    Array.prototype.slice.call(document.querySelectorAll('.view-panel')).forEach(function (panel) {
      panel.classList.toggle('active', panel.id === 'view-reading');
    });
  }

  function closeToolbar() {
    toolbar.hidden = true;
    pendingSelection = null;
  }

  function announce(message) {
    status.textContent = message;
    window.clearTimeout(status._timer);
    status._timer = window.setTimeout(function () {
      status.textContent = '';
    }, 3600);
  }

  function textContainer(node) {
    var element = node && node.nodeType === 3 ? node.parentElement : node;
    return element && element.closest
      ? element.closest('.english-text, .chinese-text')
      : null;
  }

  function annotationSelection() {
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || selection.isCollapsed) return null;
    var range = selection.getRangeAt(0);
    var container = textContainer(range.commonAncestorContainer);
    if (!container) return null;
    if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) {
      return null;
    }
    var raw = String(range.toString() || '');
    var quote = raw.replace(/\s+/g, ' ').trim();
    if (!quote || quote.length > 4000) return null;
    var card = container.closest('.reading-card');
    if (!card) return null;
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    // Prefer the explicit data-paragraph index (0-based array position in the
    // article JSON); DOM order is only a fallback for old cached pages. Values
    // outside the card range are ignored so stale one-based markup can never
    // shift every selection by one paragraph.
    var dataIndex = card.getAttribute('data-paragraph');
    var parsedIndex = dataIndex === null || dataIndex === '' ? NaN : Number(dataIndex);
    var paragraphIndex =
      Number.isFinite(parsedIndex) && parsedIndex >= 0 && parsedIndex < cards.length
        ? parsedIndex
        : cards.indexOf(card);
    if (paragraphIndex < 0) return null;
    var prefix = document.createRange();
    prefix.selectNodeContents(container);
    prefix.setEnd(range.startContainer, range.startOffset);
    var start = Math.max(0, prefix.toString().length);
    var fullOffset = String(container.textContent || '').indexOf(raw, start);
    if (fullOffset >= 0) start = fullOffset;
    var leading = raw.length - raw.replace(/^\s+/, '').length;
    start += leading;
    var end = start + raw.trim().length;
    return {
      article_id: ARTICLE_ID,
      article_uid: ARTICLE_UID,
      paragraph_index: paragraphIndex,
      quote: quote,
      start_offset: start,
      end_offset: Math.max(start, end),
      text_kind: container.classList.contains('chinese-text') ? 'cn' : 'en',
      rect: range.getBoundingClientRect()
    };
  }

  function positionToolbar(rect) {
    var margin = 10;
    var width = toolbar.offsetWidth || 330;
    var height = toolbar.offsetHeight || 40;
    var left = Math.min(
      window.innerWidth - width - margin,
      Math.max(margin, rect.left + rect.width / 2 - width / 2)
    );
    var top = rect.top - height - 8;
    if (top < margin) top = Math.min(window.innerHeight - height - margin, rect.bottom + 8);
    toolbar.style.left = left + 'px';
    toolbar.style.top = Math.max(margin, top) + 'px';
  }

  function showToolbar() {
    var next = annotationSelection();
    if (!next) {
      closeToolbar();
      return;
    }
    pendingSelection = next;
    toolbar.hidden = false;
    positionToolbar(next.rect);
  }

  function scheduleToolbar() {
    window.clearTimeout(selectionTimer);
    selectionTimer = window.setTimeout(showToolbar, 70);
  }

  function messagePayload() {
    if (!pendingSelection) return null;
    return {
      article_id: pendingSelection.article_id,
      article_uid: pendingSelection.article_uid,
      paragraph_index: pendingSelection.paragraph_index,
      quote: pendingSelection.quote,
      start_offset: pendingSelection.start_offset,
      end_offset: pendingSelection.end_offset,
      text_kind: pendingSelection.text_kind
    };
  }

  toolbar.addEventListener('mousedown', function (event) {
    event.preventDefault();
  });
  toolbar.addEventListener('click', function (event) {
    var button = event.target.closest('[data-annotation-action]');
    if (!button || button.getAttribute('aria-disabled') === 'true') return;
    var payload = messagePayload();
    if (!payload) return;
    var action = button.dataset.annotationAction;
    if (action === 'highlight' || action === 'note') {
      window.parent.postMessage({
        type: action === 'highlight'
          ? 'periodical-annotation-create'
          : 'periodical-annotation-draft',
        payload: {
          article_id: payload.article_id,
          article_uid: payload.article_uid,
          paragraph_index: payload.paragraph_index,
          quote: payload.quote,
          start_offset: payload.start_offset,
          end_offset: payload.end_offset,
          text_kind: payload.text_kind,
          color: 'argument'
        }
      }, window.location.origin);
      announce(action === 'highlight' ? '正在保存高亮…' : '已发送到批注抽屉。');
    } else if (action === 'vocab') {
      window.parent.postMessage({
        type: 'periodical-collect-text',
        payload: {
          text: payload.quote.slice(0, 160),
          context: {
            article_id: payload.article_id,
            paragraph: payload.paragraph_index + 1,
            sentence: payload.quote
          }
        }
      }, window.location.origin);
    } else if (action === 'ask') {
      window.parent.postMessage({
        type: 'periodical-qa-paragraph',
        payload: {
          article_id: payload.article_id,
          article_uid: payload.article_uid,
          paragraph_index: payload.paragraph_index,
          selection: {
            quote: payload.quote,
            text_kind: payload.text_kind,
            start_offset: payload.start_offset,
            end_offset: payload.end_offset
          }
        }
      }, window.location.origin);
    }
    closeToolbar();
  });

  function attachParagraphAskButtons() {
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    cards.forEach(function (card, paragraphIndex) {
      if (card.getAttribute('data-qa-bound')) return;
      var actions = card.querySelector('.paragraph-actions');
      if (!actions) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'paragraph-action-button workbench-ask-paragraph';
      button.textContent = '问这一段';
      button.setAttribute('aria-label', '向 AI 询问这一段');
      button.addEventListener('click', function (event) {
        event.preventDefault();
        event.stopPropagation();
        window.parent.postMessage({
          type: 'periodical-qa-paragraph',
          payload: {
            article_id: ARTICLE_ID,
            article_uid: ARTICLE_UID,
            paragraph_index: paragraphIndex
          }
        }, window.location.origin);
      });
      actions.appendChild(button);
      card.setAttribute('data-qa-bound', '1');
    });
  }

  function unwrapMarks() {
    document.querySelectorAll('mark[data-workbench-annotation-id]').forEach(function (mark) {
      var parent = mark.parentNode;
      while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
      parent.removeChild(mark);
      parent.normalize();
    });
  }

  function textNodes(container) {
    var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    var nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    return nodes;
  }

  function wrapRange(container, start, end, annotation) {
    if (start < 0 || end <= start) return false;
    var nodes = textNodes(container);
    var position = 0;
    var startNode = null;
    var startOffset = 0;
    var endNode = null;
    var endOffset = 0;
    for (var index = 0; index < nodes.length; index++) {
      var node = nodes[index];
      var next = position + node.data.length;
      if (!startNode && start >= position && start <= next) {
        startNode = node;
        startOffset = start - position;
      }
      if (end >= position && end <= next) {
        endNode = node;
        endOffset = end - position;
        break;
      }
      position = next;
    }
    if (!startNode || !endNode) return false;
    var range = document.createRange();
    range.setStart(startNode, startOffset);
    range.setEnd(endNode, endOffset);
    if (range.collapsed) return false;
    var mark = document.createElement('mark');
    mark.className = 'workbench-annotation-mark annotation-color-' + annotation.color;
    mark.dataset.workbenchAnnotationId = annotation.annotation_id;
    mark.dataset.workbenchAnnotationColor = annotation.color;
    mark.title = annotation.note
      ? COLOR_LABELS[annotation.color] + '：' + annotation.note
      : COLOR_LABELS[annotation.color] + '批注';
    mark.appendChild(range.extractContents());
    range.insertNode(mark);
    return true;
  }

  function clearTemporaryTermFocus() {
    window.clearTimeout(termFocusTimer);
    termFocusTimer = null;
    document.querySelectorAll('mark.workbench-term-focus').forEach(function (mark) {
      var parent = mark.parentNode;
      if (!parent) return;
      while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
      parent.removeChild(mark);
      parent.normalize();
    });
  }

  function highlightTemporaryTerm(card, rawTerm) {
    clearTemporaryTermFocus();
    var term = String(rawTerm || '').replace(/\s+/g, ' ').trim();
    var container = card && card.querySelector('.english-text');
    if (!term || !container) return null;
    var nodes = textNodes(container);
    var fullText = nodes.map(function (node) { return node.data; }).join('');
    var start = fullText.toLocaleLowerCase().indexOf(term.toLocaleLowerCase());
    if (start < 0) return null;
    var end = start + term.length;
    var position = 0;
    var startNode = null;
    var startOffset = 0;
    var endNode = null;
    var endOffset = 0;
    for (var index = 0; index < nodes.length; index++) {
      var node = nodes[index];
      var next = position + node.data.length;
      if (!startNode && start >= position && start <= next) {
        startNode = node;
        startOffset = start - position;
      }
      if (end >= position && end <= next) {
        endNode = node;
        endOffset = end - position;
        break;
      }
      position = next;
    }
    if (!startNode || !endNode) return null;
    var range = document.createRange();
    range.setStart(startNode, startOffset);
    range.setEnd(endNode, endOffset);
    if (range.collapsed) return null;
    var mark = document.createElement('mark');
    mark.className = 'workbench-term-focus';
    mark.title = '词汇定位：' + term;
    mark.appendChild(range.extractContents());
    range.insertNode(mark);
    termFocusTimer = window.setTimeout(clearTemporaryTermFocus, 3200);
    return mark;
  }

  function renderAnnotations(annotations, visible) {
    unwrapMarks();
    if (!visible || !Array.isArray(annotations)) return;
    var cards = Array.prototype.slice.call(document.querySelectorAll('.reading-card'));
    annotations
      .filter(function (annotation) {
        return annotation && annotation.anchor_status !== 'needs_relocation';
      })
      .sort(function (left, right) {
        return Number(right.start_offset || 0) - Number(left.start_offset || 0);
      })
      .forEach(function (annotation) {
        var card = cards[Number(annotation.paragraph_index)];
        if (!card) return;
        var selector = annotation.text_kind === 'cn' ? '.chinese-text' : '.english-text';
        var container = card.querySelector(selector);
        if (!container) return;
        wrapRange(
          container,
          Number(annotation.start_offset || 0),
          Number(annotation.end_offset || 0),
          annotation
        );
      });
  }

  document.addEventListener('mouseup', scheduleToolbar);
  document.addEventListener('pointerdown', function (event) {
    var target = event.target && event.target.nodeType === 3
      ? event.target.parentElement
      : event.target;
    if (
      target &&
      target.closest &&
      target.closest('mark[data-workbench-annotation-id], .workbench-ask-paragraph, .workbench-annotation-toolbar')
    ) {
      return;
    }
    window.parent.postMessage({
      type: 'periodical-dismiss-drawers',
      payload: {}
    }, window.location.origin);
  }, true);
  document.addEventListener('keyup', function (event) {
    if (event.shiftKey || event.key === 'Shift') scheduleToolbar();
  });
  document.addEventListener('scroll', closeToolbar, true);
  document.addEventListener('click', function (event) {
    var mark = event.target.closest && event.target.closest('mark[data-workbench-annotation-id]');
    if (mark) {
      window.parent.postMessage({
        type: 'periodical-annotation-select',
        payload: { annotation_id: mark.dataset.workbenchAnnotationId }
      }, window.location.origin);
      return;
    }
    if (!toolbar.hidden && !toolbar.contains(event.target)) closeToolbar();
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeToolbar();
  });
  window.addEventListener('resize', closeToolbar);
  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin || event.source !== window.parent) return;
    var message = event.data;
    if (!message) return;
    if (message.type === 'periodical-annotations-render') {
      renderAnnotations(message.annotations, message.visible !== false);
      return;
    }
    if (message.type === 'periodical-focus-paragraph') {
      window.__periodicalStudyFocusParagraph?.(message.paragraph_index); switchToReadingView();
      var cards = Array.prototype.slice.call(
        document.querySelectorAll('.reading-card')
      );
      var targetCard = cards[Math.max(0, Number(message.paragraph_index) || 0)];
      if (targetCard) {
        var termMark = highlightTemporaryTerm(targetCard, message.term);
        var scrollTarget = termMark || targetCard;
        scrollTarget.scrollIntoView({
          block: 'center',
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
            ? 'auto'
            : 'smooth'
        });
        targetCard.classList.remove('focus-flash');
        window.requestAnimationFrame(function () { targetCard.classList.add('focus-flash'); });
      }
      return;
    }
    if (message.type === 'periodical-annotation-focus') {
      switchToReadingView();
      var marks = Array.prototype.slice.call(
        document.querySelectorAll('mark[data-workbench-annotation-id]')
      );
      var mark = marks.find(function (item) {
        return item.dataset.workbenchAnnotationId === message.annotation_id;
      });
      if (mark) {
        mark.scrollIntoView({
          block: 'center',
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
            ? 'auto'
            : 'smooth'
        });
        mark.classList.remove('is-focused');
        window.requestAnimationFrame(function () { mark.classList.add('is-focused'); });
      }
    }
  });
  attachParagraphAskButtons();
})();
</script>
<style>
.workbench-annotation-toolbar {
  position: fixed;
  z-index: 10050;
  display: flex;
  max-width: calc(100vw - 20px);
  flex-wrap: wrap;
  gap: 4px;
  padding: 5px;
  border: 1px solid var(--line-strong, #b8b2a5);
  border-radius: 11px;
  background: var(--surface-raised, #fffefa);
  box-shadow: 0 14px 36px rgba(16, 24, 38, 0.2);
}
.workbench-annotation-toolbar[hidden] { display: none; }
.workbench-annotation-toolbar button {
  min-height: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ink, #182238);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.workbench-annotation-toolbar button:hover { background: var(--surface-soft, #f1ede4); }
.workbench-annotation-toolbar button:focus-visible {
  background: var(--accent-soft, #f9e5df);
  color: var(--accent-dark, #8f3624);
  text-decoration: underline;
  text-underline-offset: 3px;
}
.workbench-annotation-toolbar button[aria-disabled="true"] { opacity: 0.45; cursor: not-allowed; }
.workbench-ask-paragraph {
  margin-left: auto;
  color: var(--teal, #176d63) !important;
}
.workbench-ask-paragraph:focus-visible {
  background: var(--teal-soft, #e7f3ef);
  text-decoration: underline;
}
.workbench-term-focus {
  padding: 1px 4px;
  border: 2px solid var(--accent, #c34d38);
  border-radius: 5px;
  background: var(--accent-soft, #f9e5df);
  color: inherit !important;
  font-weight: 800;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}
.workbench-annotation-status {
  position: fixed;
  right: 16px;
  bottom: 16px;
  z-index: 10049;
  max-width: min(320px, calc(100vw - 32px));
  padding: 8px 12px;
  border: 1px solid var(--line, #ddd9cf);
  border-radius: 9px;
  background: var(--surface-raised, #fffefa);
  color: var(--ink-soft, #39445a);
  box-shadow: 0 8px 24px rgba(16, 24, 38, 0.14);
  font-size: 12px;
}
.workbench-annotation-status:empty { display: none; }
.workbench-annotation-mark {
  padding: 0.08em 0.12em;
  border-radius: 0.22em;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
  color: inherit;
  cursor: pointer;
  border-bottom: 2px solid currentColor;
}
.annotation-color-argument { background: rgba(194, 111, 46, 0.19); border-color: #a55a18; }
.annotation-color-evidence { background: rgba(45, 111, 97, 0.18); border-color: #2d6f61; }
.annotation-color-turn { background: rgba(59, 91, 155, 0.16); border-color: #3b5b9b; }
.annotation-color-question { background: rgba(145, 73, 145, 0.16); border-color: #914991; }
html[data-workbench-theme="midnight"] .annotation-color-argument {
  background: rgba(244, 162, 97, 0.24);
  border-color: #f4a261;
}
html[data-workbench-theme="midnight"] .annotation-color-evidence {
  background: rgba(79, 209, 197, 0.22);
  border-color: #4fd1c5;
}
html[data-workbench-theme="midnight"] .annotation-color-turn {
  background: rgba(125, 166, 255, 0.24);
  border-color: #7da6ff;
}
html[data-workbench-theme="midnight"] .annotation-color-question {
  background: rgba(216, 140, 216, 0.24);
  border-color: #d88cd8;
}
.workbench-annotation-mark:focus-visible {
  outline: none;
  background: var(--accent-soft, #f9e5df);
  text-decoration: underline;
}
.workbench-annotation-mark.is-focused {
  box-shadow: 0 0 0 3px color-mix(in srgb, currentColor 25%, transparent);
}
@media (prefers-reduced-motion: reduce) {
  .workbench-annotation-toolbar,
  .workbench-annotation-mark { transition: none !important; }
}
</style>
"""


def inject_annotation_bridge(study_html: str, entry: dict) -> str:
    """Add selection capture and non-destructive range highlighting to study HTML."""
    article_id = json.dumps(str(entry.get("id") or ""), ensure_ascii=False).replace("</", "<\\/")
    article_uid = json.dumps(
        str(entry.get("article_uid") or entry.get("id") or ""),
        ensure_ascii=False,
    ).replace("</", "<\\/")
    script = (
        _ANNOTATION_BRIDGE_TEMPLATE.replace("__ARTICLE_ID__", article_id)
        .replace("__ARTICLE_UID__", article_uid)
    )
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def inject_stable_study_storage(study_html: str, data: dict, entry: dict) -> str:
    """Point the rendered study page at an article UID and migrate old keys."""
    article_uid = str(entry.get("article_uid") or entry.get("id") or "article")
    stable_key = stable_study_storage_key(article_uid)
    legacy_keys = list(
        dict.fromkeys(
            [
                legacy_study_storage_key(data),
                *(
                    entry.get("legacy_storage_keys")
                    if isinstance(entry.get("legacy_storage_keys"), list)
                    else []
                ),
            ]
        )
    )
    old_needle = '"storageKey":' + json.dumps(
        legacy_study_storage_key(data),
        ensure_ascii=False,
    )
    new_value = '"storageKey":' + json.dumps(stable_key, ensure_ascii=False)
    if old_needle in study_html:
        study_html = study_html.replace(old_needle, new_value, 1)

    script = (
        "<script>(()=>{"
        f"const target={json.dumps(stable_key)};"
        f"const candidates={json.dumps(legacy_keys)};"
        "try{if(!localStorage.getItem(target)){"
        "for(const key of candidates){const value=localStorage.getItem(key);"
        "if(value!==null){localStorage.setItem(target,value);break;}}"
        "}}catch(_){}})();</script>\n"
    )
    marker = '<script id="study-data"'
    if marker in study_html:
        study_html = study_html.replace(marker, script + marker, 1)
    return study_html
