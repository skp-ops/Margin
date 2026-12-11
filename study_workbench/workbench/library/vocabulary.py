"""Cross-article vocabulary aggregation and learning statistics."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as eprint
from workbench.library.text import _normalize_vocabulary_alternative, _now_iso, is_study_data



class _VocabularyMixin:
    @staticmethod
    def _vocab_count(data: dict) -> int:
        seen: set[str] = set()
        for paragraph in _as_list(data.get("paragraphs")):
            for item in _as_list(paragraph.get("vocab")):
                if not isinstance(item, dict):
                    continue
                term = eprint(item.get("term")).casefold()
                if term:
                    seen.add(term)
        for item in _as_list((data.get("vocab_summary") or {}).get("extra_items")):
            if not isinstance(item, dict):
                continue
            term = eprint(item.get("term")).casefold()
            if term:
                seen.add(term)
        return len(seen)



    def vocabulary_entries(self) -> list[dict]:
        """Return cross-article vocabulary entries with writing/spoken variants."""
        self.refresh()
        return self._learning_vocabulary()



    @staticmethod
    def _normalize_vocab_term(value: Any) -> str:
        text = eprint(value).replace("’", "'").replace("‘", "'")
        return re.sub(r"\s+", " ", text).strip().casefold()



    def _learning_vocabulary(self) -> list[dict]:
        paths = self._candidate_files()
        fingerprint = self._file_fingerprint(paths)
        with self._lock:
            if self._learning_cache is not None and fingerprint == self._learning_fingerprint:
                return self._learning_cache["entries"]
            entry_lookup = {
                entry["relative_path"]: entry for entry in self._entries.values()
            }
            file_cache: dict[str, dict] = {}
            all_occurrences: list[dict] = []
            for path in paths:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                file_fingerprint = (stat.st_mtime_ns, stat.st_size)
                cache_key = str(path)
                cached = self._vocab_file_cache.get(cache_key)
                if cached and cached.get("fingerprint") == file_fingerprint:
                    occurrences = cached.get("occurrences", [])
                else:
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                        data = None
                    occurrences = []
                    if is_study_data(data):
                        relative_path = self._relative_path(path)
                        entry = entry_lookup.get(relative_path) or {}
                        article_id = eprint(entry.get("id")) or self._make_id(path)
                        title = entry.get("title") or eprint((data.get("meta") or {}).get("title_en"))
                        for paragraph_number, paragraph in enumerate(_as_list(data.get("paragraphs")), start=1):
                            if not isinstance(paragraph, dict):
                                continue
                            try:
                                paragraph_index = int(paragraph.get("index") or paragraph_number)
                            except (TypeError, ValueError):
                                paragraph_index = paragraph_number
                            for item in _as_list(paragraph.get("vocab")):
                                if not isinstance(item, dict):
                                    continue
                                occurrences.append(
                                    {
                                        "article_id": article_id,
                                        "article_title": title,
                                        "paragraph_index": paragraph_index,
                                        "term": eprint(item.get("term")),
                                        "meaning": eprint(item.get("meaning")),
                                        "pos": eprint(item.get("pos")),
                                        "kind": eprint(item.get("kind")),
                                        "tier": eprint(item.get("tier")) or "must_master",
                                        "writing_alt": _normalize_vocabulary_alternative(
                                            item.get("writing_alt")
                                        ),
                                        "spoken_alt": _normalize_vocabulary_alternative(
                                            item.get("spoken_alt")
                                        ),
                                    }
                                )
                        summary = (
                            data.get("vocab_summary")
                            if isinstance(data.get("vocab_summary"), dict)
                            else {}
                        )
                        for item in _as_list(summary.get("extra_items")):
                            if not isinstance(item, dict):
                                continue
                            occurrences.append(
                                {
                                    "article_id": article_id,
                                    "article_title": title,
                                    "paragraph_index": 0,
                                    "term": eprint(item.get("term")),
                                    "meaning": eprint(item.get("meaning")),
                                    "pos": eprint(item.get("pos")),
                                    "kind": eprint(item.get("kind")),
                                    "tier": eprint(item.get("tier")) or "must_master",
                                    "writing_alt": _normalize_vocabulary_alternative(
                                        item.get("writing_alt")
                                    ),
                                    "spoken_alt": _normalize_vocabulary_alternative(
                                        item.get("spoken_alt")
                                    ),
                                }
                            )
                file_cache[cache_key] = {
                    "fingerprint": file_fingerprint,
                    "occurrences": occurrences,
                }
                all_occurrences.extend(occurrences)
            self._vocab_file_cache = file_cache
            aggregates: dict[str, dict] = {}
            for occurrence in all_occurrences:
                normalized = self._normalize_vocab_term(occurrence.get("term"))
                if not normalized:
                    continue
                article_id = occurrence["article_id"]
                row = aggregates.setdefault(
                    normalized,
                    {
                        "normalized": normalized,
                        "term": occurrence["term"],
                        "article_ids": set(),
                        "paragraphs": set(),
                        "occurrences": [],
                        "meanings": set(),
                        "pos": set(),
                        "kinds": set(),
                        "tiers": set(),
                        "writing_alternatives": [],
                        "spoken_alternatives": [],
                        "_writing_alt_keys": set(),
                        "_spoken_alt_keys": set(),
                    },
                )
                row["article_ids"].add(article_id)
                row["paragraphs"].add((article_id, occurrence["paragraph_index"]))
                if occurrence["meaning"]:
                    row["meanings"].add(occurrence["meaning"])
                if occurrence["pos"]:
                    row["pos"].add(occurrence["pos"])
                if occurrence["kind"]:
                    row["kinds"].add(occurrence["kind"])
                if occurrence["tier"]:
                    row["tiers"].add(occurrence["tier"])
                for field, output_field, keys_field in (
                    ("writing_alt", "writing_alternatives", "_writing_alt_keys"),
                    ("spoken_alt", "spoken_alternatives", "_spoken_alt_keys"),
                ):
                    alternative = occurrence.get(field)
                    if not isinstance(alternative, dict) or not alternative.get("expr"):
                        continue
                    identity = (
                        alternative.get("expr", ""),
                        alternative.get("usage", ""),
                        alternative.get("example", ""),
                    )
                    if identity in row[keys_field]:
                        continue
                    row[keys_field].add(identity)
                    row[output_field].append(
                        {
                            **alternative,
                            "article_id": article_id,
                            "article_title": occurrence["article_title"],
                            "paragraph_index": occurrence["paragraph_index"],
                        }
                    )
                if len(row["occurrences"]) < 30:
                    row["occurrences"].append(occurrence)
            entries = []
            for row in aggregates.values():
                entries.append(
                    {
                        "normalized": row["normalized"],
                        "term": row["term"],
                        "article_count": len(row["article_ids"]),
                        "paragraph_count": len(row["paragraphs"]),
                        "article_ids": sorted(row["article_ids"]),
                        "meanings": sorted(row["meanings"]),
                        "pos": sorted(row["pos"]),
                        "kinds": sorted(row["kinds"]),
                        "tiers": sorted(row["tiers"]),
                        "writing_alternatives": row["writing_alternatives"],
                        "spoken_alternatives": row["spoken_alternatives"],
                        "occurrences": row["occurrences"],
                    }
                )
            entries.sort(
                key=lambda item: (
                    -int(item["article_count"]),
                    -int(item["paragraph_count"]),
                    item["term"].casefold(),
                )
            )
            self._learning_cache = {"entries": entries}
            self._learning_fingerprint = fingerprint
            return entries



    def learning_stats(self, progress_payload: dict | None = None) -> dict:
        """Aggregate library vocabulary with browser-supplied local learning progress."""
        self.refresh()
        payload = progress_payload if isinstance(progress_payload, dict) else {}
        articles_progress = (
            payload.get("articles")
            if isinstance(payload.get("articles"), dict)
            else {}
        )
        mastered_terms = {
            self._normalize_vocab_term(term)
            for term in _as_list(payload.get("mastered_terms"))
            if self._normalize_vocab_term(term)
        }
        vocabulary = self._learning_vocabulary()
        article_rows = self.list_entries()
        total_exercises = sum(int(article.get("exercise_count") or 0) for article in article_rows)
        total_vocab = len(vocabulary)
        practiced = 0
        vocab_mastered_count = sum(1 for item in vocabulary if item["normalized"] in mastered_terms)
        learned_articles = 0
        reading_total = 0
        activity_counts: dict[str, int] = {}
        practice_attempt_stats: dict[str, dict[str, int]] = {}
        latest_attempts: dict[tuple[str, str], dict] = {}
        completion_distribution = {"0": 0, "1-49": 0, "50-79": 0, "80-99": 0, "100": 0}
        for article in article_rows:
            record = articles_progress.get(article["id"])
            if not isinstance(record, dict):
                record = {}
            practice = min(
                int(article.get("exercise_count") or 0),
                max(0, int(record.get("practice") or 0)),
            )
            reading = max(0, min(100, int(record.get("reading") or 0)))
            vocab = max(0, int(record.get("vocab") or 0))
            practiced += practice
            reading_total += reading
            if reading or practice or vocab or record.get("lastStudiedAt"):
                learned_articles += 1
            exercise_total = int(article.get("exercise_count") or 0)
            overall = round(
                reading * 0.6 + ((practice / exercise_total) * 100 if exercise_total else 0) * 0.4
            )
            if overall <= 0:
                completion_distribution["0"] += 1
            elif overall < 50:
                completion_distribution["1-49"] += 1
            elif overall < 80:
                completion_distribution["50-79"] += 1
            elif overall < 100:
                completion_distribution["80-99"] += 1
            else:
                completion_distribution["100"] += 1
            dates = set(_as_list(record.get("activityDates")))
            last_studied = eprint(record.get("lastStudiedAt"))
            if last_studied:
                dates.add(last_studied[:10])
            for date in dates:
                if re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                    activity_counts[date] = activity_counts.get(date, 0) + 1
            for attempt in _as_list(record.get("practiceAttempts")):
                if not isinstance(attempt, dict):
                    continue
                exercise_type = eprint(attempt.get("type")) or "unknown"
                row = practice_attempt_stats.setdefault(
                    exercise_type,
                    {"attempts": 0, "correct": 0},
                )
                row["attempts"] += 1
                if attempt.get("correct") is True:
                    row["correct"] += 1
                attempt_id = eprint(attempt.get("id"))
                if attempt_id:
                    latest_attempts[(article["id"], attempt_id)] = {
                        **attempt,
                        "article_id": article["id"],
                        "article_title": article.get("title", ""),
                    }
        today = datetime.now().astimezone().date()
        streak = 0
        cursor = today
        while cursor.isoformat() in activity_counts:
            streak += 1
            cursor -= timedelta(days=1)
        if streak == 0 and (today - timedelta(days=1)).isoformat() in activity_counts:
            cursor = today - timedelta(days=1)
            while cursor.isoformat() in activity_counts:
                streak += 1
                cursor -= timedelta(days=1)
        trend = []
        for days_ago in range(29, -1, -1):
            date = (today - timedelta(days=days_ago)).isoformat()
            trend.append({"date": date, "article_count": activity_counts.get(date, 0)})
        active_last_7 = sum(row["article_count"] for row in trend[-7:])
        active_last_30 = sum(row["article_count"] for row in trend)
        mastered = [item for item in vocabulary if item["normalized"] in mastered_terms]
        unmastered = [item for item in vocabulary if item["normalized"] not in mastered_terms]
        repeated = [item for item in unmastered if item["article_count"] >= 2]
        writing_repeated = [
            item
            for item in repeated
            if "writing_upgrade" in item.get("tiers", [])
        ]
        mastered_rare = [item for item in mastered if item["article_count"] <= 1]
        wrong_ids = {
            article_id
            for article_id, record in articles_progress.items()
            if isinstance(record, dict) and _as_list(record.get("wrongExerciseIds"))
        }
        exercise_totals: dict[str, int] = {}
        for article in article_rows:
            for exercise_type, count in (article.get("exercise_types") or {}).items():
                exercise_totals[exercise_type] = exercise_totals.get(exercise_type, 0) + int(count or 0)
        for exercise_type in practice_attempt_stats:
            exercise_totals.setdefault(exercise_type, 0)
        practice_types = []
        for key, total in sorted(exercise_totals.items()):
            attempt_row = practice_attempt_stats.get(key, {"attempts": 0, "correct": 0})
            practice_types.append(
                {
                    "type": key,
                    "total": total,
                    "attempts": attempt_row["attempts"],
                    "correct": attempt_row["correct"],
                    "accuracy": (
                        round(attempt_row["correct"] / attempt_row["attempts"] * 100, 1)
                        if attempt_row["attempts"]
                        else None
                    ),
                }
            )
        repeated_mistakes: dict[str, dict] = {}
        for attempt in latest_attempts.values():
            if attempt.get("correct") is True:
                continue
            prompt = eprint(attempt.get("prompt")) or eprint(attempt.get("id"))
            normalized_prompt = re.sub(r"\s+", " ", prompt).strip().casefold()
            if not normalized_prompt:
                continue
            row = repeated_mistakes.setdefault(
                normalized_prompt,
                {
                    "prompt": prompt,
                    "type": eprint(attempt.get("type")) or "unknown",
                    "article_ids": set(),
                    "article_titles": set(),
                },
            )
            row["article_ids"].add(attempt["article_id"])
            if attempt.get("article_title"):
                row["article_titles"].add(attempt["article_title"])
        repeated_wrong_items = [
            {
                "prompt": row["prompt"],
                "type": row["type"],
                "article_count": len(row["article_ids"]),
                "article_titles": sorted(row["article_titles"]),
            }
            for row in repeated_mistakes.values()
        ]
        repeated_wrong_items.sort(
            key=lambda row: (-int(row["article_count"]), row["prompt"].casefold())
        )
        cache_fingerprint = json.dumps(self._learning_fingerprint or (), separators=(",", ":"))
        return {
            "generated_at": _now_iso(),
            "privacy": "stats-computed-locally",
            "summary": {
                "article_count": len(article_rows),
                "learned_article_count": learned_articles,
                "reading_average": round(reading_total / len(article_rows), 1) if article_rows else 0,
                "exercise_total": total_exercises,
                "exercise_completed": practiced,
                "exercise_completion_rate": round(practiced / total_exercises * 100, 1) if total_exercises else 0,
                "vocab_total": total_vocab,
                "vocab_mastered": vocab_mastered_count,
                "vocab_mastery_rate": round(vocab_mastered_count / total_vocab * 100, 1) if total_vocab else 0,
                "streak_days": streak,
                "active_last_7_days": active_last_7,
                "active_last_30_days": active_last_30,
                "articles_with_wrong_answers": len(wrong_ids),
            },
            "trend_30_days": trend,
            "completion_distribution": completion_distribution,
            "practice_types": practice_types,
            "high_frequency_unmastered": repeated[:100],
            "writing_expressions": writing_repeated[:60],
            "mastered_but_rare": mastered_rare[:60],
            "repeated_mistakes": repeated_wrong_items[:60],
            "repeated_wrong_articles": [
                article
                for article in article_rows
                if article["id"] in wrong_ids
            ][:60],
            "vocabulary": vocabulary,
            "cache": {
                "fingerprint": hashlib.sha256(cache_fingerprint.encode("utf-8")).hexdigest()[:20],
                "article_files": len(self._candidate_files()),
            },
        }



