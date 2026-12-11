"""HTML bridge injection for rendered study pages."""

from __future__ import annotations

import json
from typing import Any

import workbench.render.study_bridge as study_bridge


def inject_notebook_collector(study_html: str, data: dict, article_id: str) -> str:
    """Add a collect-to-notebook button on every vocabulary card."""
    items = []
    patterns = []
    for paragraph in data.get("paragraphs") if isinstance(data.get("paragraphs"), list) else []:
        if not isinstance(paragraph, dict):
            continue
        for item in paragraph.get("vocab") or []:
            if not isinstance(item, dict) or not str(item.get("term") or "").strip():
                continue
            items.append(
                {
                    "term": str(item.get("term") or "").strip(),
                    "meaning": str(item.get("meaning") or "").strip(),
                    "pos": str(item.get("pos") or "").strip(),
                    "phonetic": str(item.get("phonetic") or "").strip(),
                    "tier": str(item.get("tier") or "must_master"),
                    "writing_alt": item.get("writing_alt") if isinstance(item.get("writing_alt"), dict) else {},
                    "spoken_alt": item.get("spoken_alt") if isinstance(item.get("spoken_alt"), dict) else {},
                }
            )
        for item in paragraph.get("grammar") or []:
            if not isinstance(item, dict):
                continue
            pattern = str(item.get("point") or item.get("pattern") or "").strip()
            if not pattern:
                continue
            patterns.append(
                {
                    "pattern": pattern,
                    "quote": str(item.get("quote") or "").strip(),
                    "explanation": str(item.get("explanation") or "").strip(),
                }
            )
    if not items and not patterns:
        return study_html
    payload = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    patterns_payload = json.dumps(patterns, ensure_ascii=False).replace("</", "<\\/")
    script = f"""
<script>
(function () {{
  var items = {payload};
  var patterns = {patterns_payload};
  var vocabMap = Object.create(null);
  var patternMap = Object.create(null);
  for (var vi = 0; vi < items.length; vi++) {{
    if (!vocabMap[items[vi].term]) vocabMap[items[vi].term] = items[vi];
  }}
  for (var pi = 0; pi < patterns.length; pi++) {{
    if (!patternMap[patterns[pi].pattern]) patternMap[patterns[pi].pattern] = patterns[pi];
  }}
  var attachScheduled = false;
  var attach = function () {{
    attachScheduled = false;
    document.querySelectorAll('.reading-card, .analysis-card').forEach(function (card) {{
      if (card.getAttribute('aria-keyshortcuts')) return;
      card.setAttribute('aria-keyshortcuts', 'Alt+Shift+K');
      card.setAttribute('aria-description', '选中英文后按 Alt+Shift+K 打开收藏菜单。');
    }});
    document.querySelectorAll('.analysis-card[data-kind^="vocab-"]').forEach(function (card) {{
      if (card.getAttribute('data-collect-bound')) return;
      var termEl = card.querySelector('.analysis-term');
      if (!termEl) return;
      var term = (termEl.textContent || '').trim();
      var item = vocabMap[term] || null;
      if (!item) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) {{ paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0; }}
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏到词汇本';
      button.textContent = '☆ 收藏';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-vocab',
          payload: {{
            term: item.term,
            meaning: item.meaning,
            pos: item.pos,
            phonetic: item.phonetic,
            tier: item.tier,
            writing_alt: item.writing_alt,
            spoken_alt: item.spoken_alt,
            context: {{ article_id: '{article_id}', paragraph: paragraph }}
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-collect-bound', '1');
    }});
    document.querySelectorAll('.analysis-card.pattern-card').forEach(function (card) {{
      if (card.getAttribute('data-pattern-bound')) return;
      var titleEl = card.querySelector('.pattern-title');
      if (!titleEl) return;
      var title = (titleEl.textContent || '').trim();
      var patternItem = patternMap[title] || null;
      if (!patternItem) return;
      var side = card.querySelector('.analysis-summary-side');
      if (!side) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'collect-vocab-button';
      button.title = '收藏句型到句型收藏夹';
      button.textContent = '☆ 收藏句式';
      button.addEventListener('click', function (event) {{
        event.preventDefault();
        event.stopPropagation();
        button.textContent = '★ 已收藏';
        button.classList.add('collected');
        window.parent.postMessage({{
          type: 'periodical-collect-pattern',
          payload: {{
            pattern: patternItem.pattern,
            source_sentence: patternItem.quote,
            usage: patternItem.explanation,
            source_article_id: '{article_id}'
          }}
        }}, window.location.origin);
      }});
      side.appendChild(button);
      card.setAttribute('data-pattern-bound', '1');
    }});
  }};
  document.addEventListener('DOMContentLoaded', attach);
  attach();
  if (window.MutationObserver) {{
    var observer = new MutationObserver(function (mutations) {{
      if (attachScheduled) return;
      for (var mi = 0; mi < mutations.length; mi++) {{
        var added = mutations[mi].addedNodes;
        for (var ni = 0; ni < added.length; ni++) {{
          var node = added[ni];
          if (node.nodeType === 1 && (node.matches('.analysis-card, .reading-card') || node.querySelector('.analysis-card, .reading-card'))) {{
            attachScheduled = true;
            window.requestAnimationFrame(attach);
            return;
          }}
        }}
      }}
    }});
    observer.observe(document.body, {{ childList: true, subtree: true }});
  }}
  var collectMenu = null;
  var collectReturnTarget = null;
  var closeCollectMenu = function () {{
    if (collectMenu) {{
      var hadFocus = collectMenu.contains(document.activeElement);
      collectMenu.remove();
      collectMenu = null;
      if (hadFocus && collectReturnTarget && collectReturnTarget.focus) {{
        collectReturnTarget.focus({{ preventScroll: true }});
      }}
      collectReturnTarget = null;
    }}
  }};
  document.addEventListener('contextmenu', function (event) {{
    var node = event.target && event.target.nodeType === 3
      ? event.target.parentElement
      : event.target;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) {{ closeCollectMenu(); return; }}
    var selection = String(window.getSelection ? window.getSelection().toString() : '').trim();
    var text = selection;
    if (!text) {{
      var range = document.caretRangeFromPoint
        ? document.caretRangeFromPoint(event.clientX, event.clientY)
        : null;
      var textNode = range && range.startContainer;
      if (textNode && textNode.nodeType === 3) {{
        var offset = range.startOffset;
        var value = textNode.textContent || '';
        var start = offset;
        var end = offset;
        while (start > 0 && /[A-Za-z'’\\-]/.test(value[start - 1])) start--;
        while (end < value.length && /[A-Za-z'’\\-]/.test(value[end])) end++;
        text = value.slice(start, end).trim();
      }}
    }}
    text = String(text || '').replace(/\\s+/g, ' ').trim();
    if (text.length > 80 || !/^[A-Za-z][A-Za-z'’\\- ]*$/.test(text)) {{ closeCollectMenu(); return; }}
    event.preventDefault();
    event.stopPropagation();
    closeCollectMenu();
    var menu = document.createElement('div');
    menu.className = 'collect-menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', '收藏选中文本');
    menu.style.left = event.clientX + 'px';
    menu.style.top = event.clientY + 'px';
    var button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('role', 'menuitem');
    button.textContent = '收藏“' + text + '”到词汇本';
    button.addEventListener('click', function () {{
      var paraLink = card.querySelector('.para-link');
      var paragraph = 0;
      if (paraLink) paragraph = parseInt(String(paraLink.textContent).replace(/\\D/g, ''), 10) || 0;
      window.parent.postMessage({{
        type: 'periodical-collect-text',
        payload: {{
          text: text,
          paragraph: paragraph,
          context: {{ article_id: '{article_id}', paragraph: paragraph, sentence: text }}
        }}
      }}, window.location.origin);
      closeCollectMenu();
    }});
    menu.appendChild(button);
    document.body.appendChild(menu);
    collectMenu = menu;
    collectReturnTarget = card.querySelector('.para-link') || card;
    button.focus({{ preventScroll: true }});
  }});
  document.addEventListener('click', function (event) {{
    if (collectMenu && !collectMenu.contains(event.target)) closeCollectMenu();
  }});
  document.addEventListener('scroll', closeCollectMenu, true);
  document.addEventListener('keydown', function (event) {{
    if (event.key === 'Escape') {{
      closeCollectMenu();
      return;
    }}
    if (!(event.altKey && event.shiftKey && String(event.key).toLowerCase() === 'k')) return;
    var selection = window.getSelection ? window.getSelection() : null;
    if (!selection || !selection.rangeCount || !String(selection).trim()) return;
    var node = selection.anchorNode && selection.anchorNode.nodeType === 3
      ? selection.anchorNode.parentElement
      : selection.anchorNode;
    var card = node && node.closest
      ? (node.closest('.reading-card') || node.closest('.analysis-card'))
      : null;
    if (!card) return;
    var rect = selection.getRangeAt(0).getBoundingClientRect();
    event.preventDefault();
    card.dispatchEvent(new MouseEvent('contextmenu', {{
      bubbles: true,
      cancelable: true,
      clientX: Math.max(12, rect.left),
      clientY: Math.max(12, rect.bottom)
    }}));
  }});
}})();
</script>
<style>
.collect-vocab-button {{
  font: inherit; font-size: 11px; cursor: pointer; border: 1px solid var(--line, #ddd9cf);
  background: var(--surface-raised, #fcfbf7); color: var(--ink-soft, #3e485d); border-radius: 8px; padding: 3px 8px;
}}
.collect-vocab-button.collected {{
  background: var(--gold-soft, #f6ead1);
  color: var(--gold, #7a5412);
  border-color: color-mix(in srgb, var(--gold, #94601a) 35%, var(--line, #ddd9cf));
}}
.collect-menu {{
  position: fixed; z-index: 9999; min-width: 210px;
  background: var(--surface-raised, #fcfbf7); border: 1px solid var(--line-strong, #ddd9cf); border-radius: 10px;
  box-shadow: 0 12px 30px rgba(13, 20, 34, 0.22); padding: 5px;
}}
.collect-menu button {{
  display: block; width: 100%; text-align: left; font: inherit; font-size: 12px;
  color: var(--ink, #182238); background: transparent; border: 0; border-radius: 7px;
  padding: 9px 11px; cursor: pointer;
}}
.collect-menu button:hover,
.collect-menu button:focus-visible {{
  background: var(--surface-soft, #f0ece2);
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: -2px;
}}
.collect-vocab-button:focus-visible {{
  outline: 2px solid var(--teal, #2d6f61);
  outline-offset: 2px;
}}
</style>
"""
    if "</body>" in study_html:
        return study_html.replace("</body>", script + "</body>", 1)
    return study_html + script


def inject_annotation_bridge(study_html: str, entry: dict) -> str:
    """Add selection capture and non-destructive range highlighting to study HTML."""
    return study_bridge.inject_annotation_bridge(study_html, entry)


def inject_stable_study_storage(study_html: str, data: dict, entry: dict) -> str:
    """Point the rendered study page at an article UID and migrate old keys."""
    return study_bridge.inject_stable_study_storage(study_html, data, entry)


