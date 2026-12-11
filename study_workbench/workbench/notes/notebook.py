"""Cross-article vocabulary notebook and sentence-pattern collection.

The server-side JSON file under ``data/learning/notebook.json`` is the source
of truth. One vocabulary item is kept per normalized lemma with multiple
contexts; patterns are stored as reusable templates with slots.
"""

from __future__ import annotations

import copy
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import list_value as _as_list
from workbench.core.common import text_value as _text, utc_now as _now
from workbench.core.persistence import atomic_write_json, recover_json_file


def _detect_slots(pattern: str) -> list[str]:
    slots: list[str] = []
    seen: set[str] = set()
    for match in re.findall(r"__([A-Za-z][A-Za-z0-9_]*)__", str(pattern or "")):
        if match in seen:
            continue
        seen.add(match)
        slots.append(match)
    return slots


from workbench.core.text import normalize_term

def _normalize_alternative(value: Any) -> dict:
    if isinstance(value, str):
        expression = _text(value)
        return {"expr": expression, "usage": "", "example": ""} if expression else {}
    if not isinstance(value, dict):
        return {}
    alternative = {
        "expr": _text(value.get("expr") or value.get("expression")),
        "usage": _text(value.get("usage") or value.get("note")),
        "example": _text(
            value.get("example")
            or value.get("example_en")
            or value.get("example_cn")
        ),
    }
    return alternative if any(alternative.values()) else {}


class NotebookError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _default_srs() -> dict:
    return {
        "interval_days": 0,
        "ease": 2.3,
        "lapses": 0,
        "next_review_at": _now(),
        "last_reviewed_at": "",
        "repetitions": 0,
    }


def apply_srs(previous: dict, quality: int) -> dict:
    """SM-2 style interval scheduling; quality is 0-5."""
    srs = dict(previous or _default_srs())
    quality = max(0, min(5, int(quality)))
    ease = float(srs.get("ease") or 2.3)
    repetitions = int(srs.get("repetitions") or 0)
    lapses = int(srs.get("lapses") or 0)
    if quality < 3:
        repetitions = 0
        lapses += 1
        interval = 1
        ease = max(1.3, ease - 0.2)
    else:
        if repetitions == 0:
            interval = 1
        elif repetitions == 1:
            interval = 6
        else:
            interval = round(max(2.0, float(srs.get("interval_days") or 1) * ease))
        ease = max(
            1.3,
            min(
                2.5,
                ease + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)),
            ),
        )
        repetitions += 1
    now = datetime.now(timezone.utc).replace(microsecond=0)
    next_review = now + timedelta(days=interval)
    return {
        "interval_days": interval,
        "ease": round(ease, 3),
        "lapses": lapses,
        "next_review_at": next_review.isoformat(),
        "last_reviewed_at": now.isoformat(),
        "repetitions": repetitions,
        "interval_days_scheduled": interval,
    }


class Notebook:
    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "notebook.json"
        self._lock = threading.RLock()
        self._data = {
            "version": 1,
            "items": {},
            "patterns": {},
            "mastered_terms": {},
        }
        self._load()

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            {"version": 1, "items": {}, "patterns": {}},
            lambda value: isinstance(value, dict),
        )
        items = stored.get("items") if isinstance(stored.get("items"), dict) else {}
        patterns = stored.get("patterns") if isinstance(stored.get("patterns"), dict) else {}
        mastered_terms = stored.get("mastered_terms")
        if not isinstance(mastered_terms, dict):
            mastered_terms = {}
        self._data = {
            "version": int(stored.get("version") or 1),
            "items": {key: value for key, value in items.items() if isinstance(value, dict)},
            "patterns": {
                key: value for key, value in patterns.items() if isinstance(value, dict)
            },
            "pattern_attempts": {
                str(key): value
                for key, value in (
                    (stored.get("pattern_attempts") or {}).items()
                )
                if isinstance(value, dict)
            },
            "mastered_terms": {
                str(key): str(value)
                for key, value in mastered_terms.items()
                if isinstance(value, str)
            },
        }
        # Profiles written before cumulative mastery existed only carry the
        # current flag; seed the history from it without losing the timestamp.
        for key, item in self._data["items"].items():
            if item.get("mastered"):
                self._data["mastered_terms"].setdefault(
                    str(key), _now()
                )

    def _persist(self) -> None:
        atomic_write_json(self.path, self._data)

    def _remember_mastered(self, key: str, item: dict) -> None:
        """Keep a cumulative set of terms that were ever marked mastered."""
        if item.get("mastered"):
            self._data["mastered_terms"].setdefault(str(key), _now())

    def _find_item(self, term: Any) -> str | None:
        key = normalize_term(term)
        if key in self._data["items"]:
            return key
        return None

    def items(self) -> list[dict]:
        with self._lock:
            return sorted(
                (
                    copy.deepcopy(item)
                    for item in self._data["items"].values()
                ),
                key=lambda item: (
                    ((item.get("srs") or {}).get("next_review_at") or "") > _now(),
                    item.get("term", "").casefold(),
                ),
            )

    def get_item(self, term: Any) -> dict | None:
        with self._lock:
            key = self._find_item(term)
            return copy.deepcopy(self._data["items"][key]) if key else None

    def add_item(self, payload: dict) -> dict:
        """Add a vocabulary item or merge another context into an existing one."""
        term = _text(payload.get("term"))
        if not term:
            raise NotebookError("缺少要收藏的词汇。", 400)
        key = normalize_term(term)
        with self._lock:
            existing = self._data["items"].get(key)
            if existing:
                item = existing
            else:
                item = {
                    "term": term,
                    "lemma": key,
                    "phonetic": _text(payload.get("phonetic")),
                    "pos": _text(payload.get("pos")),
                    "meaning": _text(payload.get("meaning")),
                    "tier": _text(payload.get("tier")) or "must_master",
                    "writing_alt": _normalize_alternative(payload.get("writing_alt")),
                    "spoken_alt": _normalize_alternative(payload.get("spoken_alt")),
                    "contexts": [],
                    "notes": _text(payload.get("notes")),
                    "custom_example": _text(payload.get("custom_example")),
                    "created_at": _now(),
                    "mastered": False,
                    "srs": _default_srs(),
                }
            if payload.get("meaning"):
                item["meaning"] = _text(payload.get("meaning"))
            if payload.get("pos"):
                item["pos"] = _text(payload.get("pos"))
            if payload.get("phonetic"):
                item["phonetic"] = _text(payload.get("phonetic"))
            if payload.get("tier"):
                item["tier"] = _text(payload.get("tier"))
            for field in ("writing_alt", "spoken_alt"):
                if payload.get(field) is not None:
                    item[field] = _normalize_alternative(payload.get(field))
            if payload.get("notes") is not None:
                item["notes"] = _text(payload.get("notes"))
            if payload.get("custom_example") is not None:
                item["custom_example"] = _text(payload.get("custom_example"))
            if payload.get("mastered") is not None:
                item["mastered"] = bool(payload.get("mastered"))
            context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
            article_id = _text(context.get("article_id"))
            if article_id:
                try:
                    paragraph_index = int(
                        context.get("paragraph_index", context.get("paragraph")) or 0
                    )
                except (TypeError, ValueError):
                    paragraph_index = 0
                duplicate = any(
                    existing_context.get("article_id") == article_id
                    and int(existing_context.get("paragraph") or 0) == paragraph_index
                    for existing_context in item["contexts"]
                )
                if not duplicate:
                    item["contexts"].append(
                        {
                            "article_id": article_id,
                            "article_title": _text(context.get("article_title")),
                            "paragraph": paragraph_index,
                            "sentence": _text(context.get("sentence")),
                            "topic": _text(context.get("topic")),
                        }
                    )
            self._data["items"][key] = item
            self._remember_mastered(key, item)
            self._persist()
            return copy.deepcopy(item)

    def remove_item(self, term: Any) -> dict:
        with self._lock:
            key = self._find_item(term)
            if not key:
                raise NotebookError("词汇本中没有这个条目。", 404)
            removed = self._data["items"].pop(key)
            self._persist()
            return {"removed": True, "term": removed.get("term") or term}

    def remove_items(self, terms: Any) -> dict:
        """Batch-remove vocabulary entries; unknown terms are ignored."""
        removed_terms: list[str] = []
        with self._lock:
            for term in _as_list(terms):
                key = self._find_item(term)
                if not key:
                    continue
                removed = self._data["items"].pop(key)
                removed_terms.append(removed.get("term") or term)
            if removed_terms:
                self._persist()
        return {"removed": len(removed_terms), "terms": removed_terms}

    def review_queue(self, limit: int = 30) -> tuple[list[dict], int]:
        now = _now()
        with self._lock:
            due = [
                copy.deepcopy(item)
                for item in self._data["items"].values()
                if not item.get("mastered") and (item.get("srs") or {}).get("next_review_at", "") <= now
            ]
        due.sort(key=lambda item: (item.get("srs") or {}).get("next_review_at", ""))
        return due[: max(1, min(120, int(limit)))], len(due)

    def review(self, term: Any, quality: int) -> dict:
        with self._lock:
            key = self._find_item(term)
            if not key:
                raise NotebookError("词汇本中没有这个条目。", 404)
            item = self._data["items"][key]
            item["srs"] = apply_srs(item.get("srs") or {}, quality)
            if quality >= 4 and int(item["srs"].get("repetitions") or 0) >= 3:
                item["mastered"] = True
                self._remember_mastered(key, item)
            self._persist()
            return copy.deepcopy(item)

    def reset_srs(self, term: Any) -> dict:
        with self._lock:
            key = self._find_item(term)
            if not key:
                raise NotebookError("词汇本中没有这个条目。", 404)
            item = self._data["items"][key]
            item["srs"] = _default_srs()
            item["mastered"] = False
            self._persist()
            return copy.deepcopy(item)

    def patterns(self) -> list[dict]:
        with self._lock:
            rows = []
            for pattern_id, source in self._data["patterns"].items():
                item = copy.deepcopy(source)
                attempts = self._data["pattern_attempts"].get(pattern_id, {})
                if isinstance(attempts, dict) and attempts:
                    item["last_attempt"] = copy.deepcopy(
                        max(
                            attempts.values(),
                            key=lambda attempt: attempt.get("created_at", ""),
                        )
                    )
                rows.append(item)
            return sorted(
                rows,
                key=lambda item: item.get("created_at", ""),
                reverse=True,
            )

    def add_pattern(self, payload: dict) -> dict:
        pattern = _text(payload.get("pattern"))
        pattern_id = _text(payload.get("id"))
        if not pattern and not pattern_id:
            raise NotebookError("缺少句型模板。", 400)
        if not pattern_id:
            pattern_id = re.sub(
                r"[^a-z0-9]+", "-", pattern.casefold()
            ).strip("-") or f"p_{uuid.uuid4().hex[:10]}"
        with self._lock:
            existing = self._data["patterns"].get(pattern_id)
            if existing is None and not pattern:
                raise NotebookError("句型收藏中没有这个条目。", 404)
            item = existing if existing else {
                "id": pattern_id,
                "pattern": pattern,
                "slots": _as_list(payload.get("slots")) or _detect_slots(pattern),
                "source_article_id": _text(payload.get("source_article_id")),
                "source_sentence": _text(payload.get("source_sentence")),
                "usage": _text(payload.get("usage")),
                "notes": _text(payload.get("notes")),
                "created_at": _now(),
                "mastered": False,
                "reviews": 0,
                "last_reviewed_at": "",
                "next_review_at": _now(),
            }
            if payload.get("pattern"):
                item["pattern"] = pattern
            for field in (
                "slots",
                "source_article_id",
                "source_sentence",
                "usage",
                "notes",
            ):
                if payload.get(field) is not None:
                    if field == "slots":
                        item["slots"] = _as_list(payload.get(field))
                    else:
                        item[field] = _text(payload.get(field))
            if payload.get("mastered") is not None:
                item["mastered"] = bool(payload.get("mastered"))
            self._data["patterns"][pattern_id] = item
            self._persist()
            return copy.deepcopy(item)

    def create_pattern_attempt(self, pattern_id: str, payload: dict) -> dict:
        user_sentence = " ".join(str(payload.get("user_sentence") or "").split())
        if not user_sentence:
            raise NotebookError("请先写出替换槽位后的句子。", 400)
        with self._lock:
            if pattern_id not in self._data["patterns"]:
                raise NotebookError("句型收藏中没有这个条目。", 404)
            item = self._data["patterns"][pattern_id]
            slots = _as_list(item.get("slots")) or _detect_slots(
                str(item.get("pattern") or "")
            )
            raw_blanks = (
                payload.get("blanks")
                if isinstance(payload.get("blanks"), dict)
                else {}
            )
            blanks = {
                str(key): " ".join(str(value or "").split())
                for key, value in raw_blanks.items()
                if str(value or "").strip()
            }
            unknown = [key for key in blanks if key not in slots]
            if unknown:
                raise NotebookError(
                    f"槽位不存在：{', '.join(unknown[:5])}。",
                    422,
                )
            self_rating = max(1, min(5, int(payload.get("self_rating") or 3)))
            attempts = self._data["pattern_attempts"].setdefault(pattern_id, {})
            attempt_count = len(attempts)
            next_review_in_days = [1, 3, 7][
                min(attempt_count, 2)
            ] if attempt_count < 3 else 7
            review_at = datetime.now(timezone.utc) + timedelta(
                days=next_review_in_days
            )
            attempt = {
                "attempt_id": "pa_" + uuid.uuid4().hex[:20],
                "pattern_id": pattern_id,
                "user_sentence": user_sentence,
                "blanks": blanks,
                "rubric": {
                    "self_rating": self_rating,
                    "next_review_in_days": next_review_in_days,
                },
                "next_review_in_days": next_review_in_days,
                "created_at": _now(),
                "next_review_at": review_at.replace(microsecond=0).isoformat(),
            }
            ai_review = payload.get("ai_review")
            if isinstance(ai_review, dict):
                try:
                    score = max(0.0, min(1.0, float(ai_review.get("score") or 0)))
                except (TypeError, ValueError):
                    score = 0.0
                attempt["ai_review"] = {
                    "score": round(score, 4),
                    "feedback": _text(ai_review.get("feedback"))[:4000],
                    "correct": bool(ai_review.get("correct")) or score >= 0.6,
                    "model": _text(ai_review.get("model"))[:200],
                    "usage": (
                        copy.deepcopy(ai_review.get("usage"))
                        if isinstance(ai_review.get("usage"), dict)
                        else {}
                    ),
                    "calls": max(0, int(ai_review.get("calls") or 0)),
                }
            attempts[attempt["attempt_id"]] = attempt
            item["reviews"] = int(item.get("reviews") or 0) + 1
            item["last_reviewed_at"] = attempt["created_at"]
            item["next_review_at"] = attempt["next_review_at"]
            self._persist()
            return copy.deepcopy(attempt)

    def pattern_history(self, pattern_id: str) -> list[dict]:
        with self._lock:
            if pattern_id not in self._data["patterns"]:
                raise NotebookError("句型收藏中没有这个条目。", 404)
            attempts = self._data["pattern_attempts"].get(pattern_id, {})
            return sorted(
                (copy.deepcopy(item) for item in attempts.values()),
                key=lambda item: item.get("created_at", ""),
            )

    def remove_pattern(self, pattern_id: str) -> dict:
        with self._lock:
            if pattern_id not in self._data["patterns"]:
                raise NotebookError("句型收藏中没有这个条目。", 404)
            removed = self._data["patterns"].pop(pattern_id)
            self._data["pattern_attempts"].pop(pattern_id, None)
            self._persist()
            return {"removed": True, "pattern": removed.get("pattern") or pattern_id}

    def remove_patterns(self, pattern_ids: Any) -> dict:
        """Batch-remove pattern templates; unknown ids are ignored."""
        removed_ids: list[str] = []
        with self._lock:
            for pattern_id in _as_list(pattern_ids):
                if pattern_id not in self._data["patterns"]:
                    continue
                self._data["patterns"].pop(pattern_id)
                self._data["pattern_attempts"].pop(pattern_id, None)
                removed_ids.append(pattern_id)
            if removed_ids:
                self._persist()
        return {"removed": len(removed_ids), "ids": removed_ids}

    def review_pattern(self, pattern_id: str, quality: int) -> dict:
        with self._lock:
            if pattern_id not in self._data["patterns"]:
                raise NotebookError("句型收藏中没有这个条目。", 404)
            item = self._data["patterns"][pattern_id]
            item["reviews"] = int(item.get("reviews") or 0) + 1
            item["last_reviewed_at"] = _now()
            # quality < 4 also revokes a previously mastered state so the
            # learner can always cancel mastery.
            item["mastered"] = bool(quality >= 4)
            self._persist()
            return copy.deepcopy(item)

    def export(self, *, kind: str = "tsv") -> tuple[str, str]:
        """Return (content, filename) for TSV or Anki export."""
        items = self.items()
        date = datetime.now().astimezone().strftime("%Y-%m-%d")
        if kind == "anki":
            lines = [
                "#separator:tab",
                "#html:false",
                "#columns:front\tback",
            ]
            for item in items:
                front = item.get("term") or ""
                back_parts = [item.get("meaning") or ""]
                if item.get("custom_example"):
                    back_parts.append(item["custom_example"])
                elif item.get("contexts"):
                    back_parts.append(item["contexts"][0].get("sentence") or "")
                lines.append(f"{front}\t{' / '.join(part for part in back_parts if part)}")
            return "\n".join(lines), f"periodical-notebook-anki-{date}.txt"
        header = [
            "term",
            "phonetic",
            "pos",
            "meaning",
            "tier",
            "context_count",
            "mastered",
            "interval_days",
            "notes",
            "custom_example",
        ]
        rows = [header]
        for item in items:
            rows.append(
                [
                    item.get("term") or "",
                    item.get("phonetic") or "",
                    item.get("pos") or "",
                    item.get("meaning") or "",
                    item.get("tier") or "",
                    str(len(_as_list(item.get("contexts")))),
                    "yes" if item.get("mastered") else "no",
                    str((item.get("srs") or {}).get("interval_days", 0)),
                    (item.get("notes") or "").replace("\t", " "),
                    (item.get("custom_example") or "").replace("\t", " "),
                ]
            )
        content = "\n".join("\t".join(row) for row in rows)
        return content, f"periodical-notebook-{date}.tsv"

    def summary(self) -> dict:
        with self._lock:
            items = list(self._data["items"].values())
            patterns = list(self._data["patterns"].values())
            now = _now()
            return {
                "items": len(items),
                "mastered": sum(1 for item in items if item.get("mastered")),
                "mastered_total": len(self._data["mastered_terms"]),
                "due_today": sum(
                    1
                    for item in items
                    if not item.get("mastered")
                    and (item.get("srs") or {}).get("next_review_at", "") <= now
                ),
                "patterns": len(patterns),
                "patterns_mastered": sum(1 for item in patterns if item.get("mastered")),
            }
