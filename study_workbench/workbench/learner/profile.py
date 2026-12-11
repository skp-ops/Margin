"""Learner profile: XP ledger, level, ability estimate, and achievements.

XP is the only thing that grows. Every award has an idempotency key, a per-day
source cap, and a shared daily cap, so retrying a request can never pay twice
and one long day cannot dominate the level. Levels (1-999) are derived from
the XP total by ``levels.py`` and never drop.

The ability estimate is a separate hidden 0-3000 score. It moves only when an
article is finished for the first time and steers recommendations and the XP
multiplier of the next article.
"""

from __future__ import annotations

import copy
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import utc_date as _today, utc_now as _now
from workbench.learner.levels import (
    DEFAULT_ABILITY,
    clamp_score,
    default_depth_for_score,
    legacy_score_to_xp,
    level_for_xp,
    level_progress,
    migrate_xp_to_current_curve,
    update_ability,
)
from workbench.core.persistence import StateStorageError, atomic_write_json, recover_json_file


PROFILE_VERSION = 3
DAILY_XP_CAP = 400
PLAN_BONUS_MIN_LEARNING_XP = 20

# XP paid for each kind of event. ``daily_cap`` is per source per day; the
# shared DAILY_XP_CAP applies on top. Achievements ignore both caps.
XP_RULES: dict[str, dict[str, Any]] = {
    "exercise_first_correct": {
        "xp": 3,
        "daily_cap": 45,
        "label": "首次答对练习",
        "description": "自动判分的选择题第一次就答对。",
    },
    "article_complete": {
        "xp": 40,
        "daily_cap": None,
        "label": "完成精读",
        "description": "首次读完一篇文章并作答练习；按文章难度乘 0.6 / 1.0 / 1.4。",
    },
    "redo_correct": {
        "xp": 6,
        "daily_cap": 40,
        "label": "错题重做答对",
        "description": "之前答错的选择题，重做时答对。",
    },
    "review": {
        "xp": 3,
        "daily_cap": 60,
        "label": "复习词汇或句型",
        "description": "完成一次间隔复习。",
    },
    "pattern_output": {
        "xp": 15,
        "daily_cap": 30,
        "label": "句型仿写达标",
        "description": "用自己的话仿写句型，AI 评分达到 80 分。",
    },
    "plan_complete": {
        "xp": 40,
        "daily_cap": 40,
        "label": "完成今日计划",
        "description": "今日计划全部完成，且当天已有实际学习经验。",
    },
    "reread": {
        "xp": 15,
        "daily_cap": 30,
        "label": "间隔重读",
        "description": "至少间隔 7 天后重读一篇已完成的文章并再次作答。",
    },
    "retest_correct": {
        "xp": 4,
        "daily_cap": 45,
        "label": "记忆复测答对",
        "description": "在延迟复测中答对文章自带的练习。",
    },
    "vocab_collect": {
        "xp": 3,
        "daily_cap": 30,
        "label": "收藏词汇",
        "description": "把精读里的词汇或短语收进词汇本。",
    },
    "pattern_collect": {
        "xp": 5,
        "daily_cap": 25,
        "label": "收藏句型",
        "description": "把值得仿写的句式收进句型本。",
    },
    "annotation_create": {
        "xp": 4,
        "daily_cap": 24,
        "label": "写批注",
        "description": "在精读原文上高亮或写一条批注。",
    },
    "qa_ask": {
        "xp": 5,
        "daily_cap": 20,
        "label": "原文问答",
        "description": "基于原文向 AI 提问并拿到有引用的回答。",
    },
    "achievement": {
        "xp": 0,
        "daily_cap": None,
        "label": "成就",
        "description": "一次性奖励，不受每日上限影响。",
    },
}

# Sources that only move a counter and never pay XP.
COUNTER_ONLY_SOURCES = {"retest", "hard_article"}

# Sources that count as real learning when deciding the daily-plan bonus.
LEARNING_SOURCES = tuple(
    source
    for source in XP_RULES
    if source not in {"plan_complete", "achievement"}
)

ACHIEVEMENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "first_article",
        "title": "第一篇精读",
        "description": "完成第一篇精读文章。",
        "xp": 100,
        "counter": "article_complete",
        "target": 1,
    },
    {
        "id": "articles_10",
        "title": "十篇精读",
        "description": "累计完成 10 篇精读文章。",
        "xp": 300,
        "counter": "article_complete",
        "target": 10,
    },
    {
        "id": "articles_50",
        "title": "五十篇精读",
        "description": "累计完成 50 篇精读文章。",
        "xp": 600,
        "counter": "article_complete",
        "target": 50,
    },
    {
        "id": "hard_article",
        "title": "迎难而上",
        "description": "完成一篇难度高于自己水平的文章。",
        "xp": 150,
        "counter": "hard_article",
        "target": 1,
    },
    {
        "id": "exercises_100",
        "title": "百题答对",
        "description": "首次答对 100 道练习。",
        "xp": 200,
        "counter": "exercise_first_correct",
        "target": 100,
    },
    {
        "id": "exercises_500",
        "title": "五百题答对",
        "description": "首次答对 500 道练习。",
        "xp": 400,
        "counter": "exercise_first_correct",
        "target": 500,
    },
    {
        "id": "redo_10",
        "title": "错题清道夫",
        "description": "重做并答对 10 道错题。",
        "xp": 150,
        "counter": "redo_correct",
        "target": 10,
    },
    {
        "id": "reviews_100",
        "title": "复习常客",
        "description": "累计复习词汇或句型 100 次。",
        "xp": 200,
        "counter": "review",
        "target": 100,
    },
    {
        "id": "reviews_500",
        "title": "复习达人",
        "description": "累计复习词汇或句型 500 次。",
        "xp": 400,
        "counter": "review",
        "target": 500,
    },
    {
        "id": "patterns_10",
        "title": "仿写能手",
        "description": "句型仿写达标 10 次。",
        "xp": 200,
        "counter": "pattern_output",
        "target": 10,
    },
    {
        "id": "plan_7",
        "title": "一周计划",
        "description": "完成 7 次今日计划。",
        "xp": 200,
        "counter": "plan_complete",
        "target": 7,
    },
    {
        "id": "plan_30",
        "title": "一月计划",
        "description": "完成 30 次今日计划。",
        "xp": 400,
        "counter": "plan_complete",
        "target": 30,
    },
    {
        "id": "streak_7",
        "title": "连续学习 7 天",
        "description": "连续 7 天有学习记录。",
        "xp": 150,
        "context": "streak_days",
        "target": 7,
    },
    {
        "id": "streak_30",
        "title": "连续学习 30 天",
        "description": "连续 30 天有学习记录。",
        "xp": 400,
        "context": "streak_days",
        "target": 30,
    },
    {
        "id": "retest_5",
        "title": "记忆复测",
        "description": "完成 5 次记忆复测。",
        "xp": 200,
        "counter": "retest",
        "target": 5,
    },
    {
        "id": "reread_5",
        "title": "温故知新",
        "description": "间隔重读 5 篇旧文章。",
        "xp": 150,
        "counter": "reread",
        "target": 5,
    },
    {
        "id": "level_10",
        "title": "10 级",
        "description": "达到 10 级。",
        "xp": 200,
        "context": "level",
        "target": 10,
    },
    {
        "id": "level_50",
        "title": "50 级",
        "description": "达到 50 级。",
        "xp": 500,
        "context": "level",
        "target": 50,
    },
    {
        "id": "level_100",
        "title": "100 级",
        "description": "达到 100 级。",
        "xp": 800,
        "context": "level",
        "target": 100,
    },
)

LEGACY_KEYS = (
    "hidden_score",
    "rank",
    "transitions",
    "history",
    "last_exam_at",
    "last_exam_kind",
    "protection_until",
    "promotion_watch",
    "demotion_watch",
)

AWARD_KEY_RETENTION_DAYS = 400
DAILY_LEDGER_RETENTION_DAYS = 90
LEVEL_UP_HISTORY_LIMIT = 50


class ProfileError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _default_profile() -> dict:
    return {
        "profile_id": "local",
        "version": PROFILE_VERSION,
        "xp": 0,
        "ability": DEFAULT_ABILITY,
        "created_at": _now(),
        "updated_at": _now(),
        "last_activity_at": "",
        "award_keys": {},
        "daily": {},
        "articles": {},
        "achievements": {},
        "counters": {},
        "level_ups": [],
        "migration": {},
    }


def _as_int(value: Any, *, minimum: int = 0) -> int:
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return minimum


def _parse_time(value: Any) -> datetime | None:
    try:
        text = str(value or "")
        if not text:
            return None
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


class LearnerProfile:
    """XP ledger, level, ability estimate, and achievements for one learner."""

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "profile.json"
        self._lock = threading.RLock()
        self._profile = _default_profile()
        self._load()

    # ------------------------------------------------------------------ load

    def _load(self) -> None:
        stored, _diagnostic = recover_json_file(
            self.path,
            _default_profile(),
            lambda value: isinstance(value, dict),
        )
        if not isinstance(stored, dict):
            return
        if "xp" in stored:
            self._profile = self._normalize(stored)
            return
        self._profile = self._migrate_legacy(stored)

    @staticmethod
    def _normalize(stored: dict) -> dict:
        profile = _default_profile()
        stored_xp = _as_int(stored.get("xp"))
        profile["xp"] = stored_xp
        try:
            profile["ability"] = round(
                clamp_score(stored.get("ability", DEFAULT_ABILITY)), 1
            )
        except (TypeError, ValueError):
            profile["ability"] = DEFAULT_ABILITY
        for key in ("created_at", "updated_at", "last_activity_at"):
            if isinstance(stored.get(key), str):
                profile[key] = stored[key]
        award_keys = stored.get("award_keys")
        if isinstance(award_keys, dict):
            profile["award_keys"] = {
                str(key): str(value)
                for key, value in award_keys.items()
                if isinstance(value, str)
            }
        daily = stored.get("daily")
        if isinstance(daily, dict):
            profile["daily"] = {
                str(day): {
                    "total": _as_int(row.get("total")),
                    "sources": {
                        str(source): _as_int(amount)
                        for source, amount in (row.get("sources") or {}).items()
                    }
                    if isinstance(row, dict)
                    else {},
                }
                for day, row in daily.items()
                if isinstance(row, dict)
            }
        articles = stored.get("articles")
        if isinstance(articles, dict):
            profile["articles"] = {
                str(uid): {
                    str(key): value
                    for key, value in row.items()
                    if isinstance(value, (str, int, float, bool))
                }
                for uid, row in articles.items()
                if isinstance(row, dict)
            }
        achievements = stored.get("achievements")
        if isinstance(achievements, dict):
            profile["achievements"] = {
                str(key): str(value)
                for key, value in achievements.items()
                if isinstance(value, str)
            }
        counters = stored.get("counters")
        if isinstance(counters, dict):
            profile["counters"] = {
                str(key): _as_int(value) for key, value in counters.items()
            }
        level_ups = stored.get("level_ups")
        if isinstance(level_ups, list):
            profile["level_ups"] = [
                row for row in level_ups if isinstance(row, dict)
            ][:LEVEL_UP_HISTORY_LIMIT]
        migration = stored.get("migration")
        if isinstance(migration, dict):
            profile["migration"] = {
                str(key): value
                for key, value in migration.items()
                if isinstance(value, (str, bool, int))
            }
        if _as_int(stored.get("version")) < PROFILE_VERSION:
            # The pacing curve changed: keep the level, keep the progress ratio.
            profile["xp"] = migrate_xp_to_current_curve(stored_xp)
            profile["migration"]["xp_curve"] = f"v{PROFILE_VERSION}"
            profile["migration"]["xp_before_curve"] = stored_xp
        return profile

    def _migrate_legacy(self, stored: dict) -> dict:
        """Convert a hidden-score profile into an XP profile.

        The old score only counted as XP where it had moved above the default,
        and it becomes the starting ability estimate. The original file is
        backed up once so nothing is lost silently.
        """
        profile = _default_profile()
        try:
            score = clamp_score(stored.get("hidden_score", DEFAULT_ABILITY))
        except (TypeError, ValueError):
            score = DEFAULT_ABILITY
        profile["xp"] = legacy_score_to_xp(score)
        profile["ability"] = round(score, 1)
        if isinstance(stored.get("updated_at"), str):
            profile["created_at"] = stored["updated_at"]
        profile["migration"] = {
            "from": "hidden_score",
            "at": _now(),
            "progress_backfill_pending": True,
        }
        legacy = sorted(key for key in LEGACY_KEYS if key in stored)
        if legacy:
            self._backup_legacy_profile(stored, legacy)
        print(
            f"学习档案已从隐藏分迁移到等级：初始经验 {profile['xp']}，能力估计 {profile['ability']}。",
            file=sys.stderr,
        )
        return profile

    def _backup_legacy_profile(self, stored: dict, legacy: list[str]) -> None:
        backup_path = self.path.with_name(f"{self.path.stem}.pre-levels.json")
        if backup_path.exists():
            return
        try:
            atomic_write_json(backup_path, dict(stored))
        except (OSError, StateStorageError) as exc:
            print(f"无法备份旧版学习档案：{exc}", file=sys.stderr)
            return
        print(
            "检测到旧版隐藏分档案字段（"
            + "、".join(legacy)
            + f"），已备份到 {backup_path.name}。",
            file=sys.stderr,
        )

    def _persist(self) -> None:
        atomic_write_json(self.path, self._profile)

    # ------------------------------------------------------------- accessors

    def xp(self) -> int:
        with self._lock:
            return int(self._profile.get("xp") or 0)

    def level(self) -> int:
        return level_for_xp(self.xp())

    def ability(self) -> float:
        with self._lock:
            return float(self._profile.get("ability") or DEFAULT_ABILITY)

    def article_state(self, article_uid: Any) -> dict | None:
        uid = str(article_uid or "")
        if not uid:
            return None
        with self._lock:
            row = self._profile["articles"].get(uid)
            return dict(row) if isinstance(row, dict) else None

    def article_completed(self, article_uid: Any) -> bool:
        state = self.article_state(article_uid)
        return bool(state and state.get("completed_at"))

    def completed_articles(self) -> dict[str, dict]:
        with self._lock:
            return {
                uid: dict(row)
                for uid, row in self._profile["articles"].items()
                if isinstance(row, dict) and row.get("completed_at")
            }

    def day_totals(self, day: Any = "") -> dict:
        date = str(day or _today())
        with self._lock:
            row = self._profile["daily"].get(date) or {}
            return {
                "date": date,
                "total": _as_int(row.get("total")),
                "sources": {
                    str(source): _as_int(amount)
                    for source, amount in (row.get("sources") or {}).items()
                },
            }

    def learning_xp(self, day: Any = "") -> int:
        """XP earned from real learning actions (no plan bonus, no achievements)."""
        sources = self.day_totals(day)["sources"]
        return sum(sources.get(source, 0) for source in LEARNING_SOURCES)

    def needs_progress_backfill(self) -> bool:
        with self._lock:
            return bool(self._profile["migration"].get("progress_backfill_pending"))

    # ---------------------------------------------------------------- awards

    def apply_events(
        self,
        events: list[dict],
        *,
        context: dict | None = None,
        article_updates: list[dict] | None = None,
    ) -> dict:
        """Apply a batch of XP events atomically and report what was granted.

        Each event is ``{"key", "source", "amount"?, "label"?, "date"?}``.
        ``article_updates`` records per-article bookkeeping such as a first
        completion or a re-test timestamp. Achievements are evaluated after
        the events and their XP is added to the same batch.
        """
        with self._lock:
            snapshot = copy.deepcopy(self._profile)
            before_level = level_for_xp(self._profile["xp"])
            awards: list[dict] = []
            changed = False
            for event in events:
                if not isinstance(event, dict):
                    continue
                award = self._apply_one(event)
                if award is not None:
                    awards.append(award)
                    changed = True
            for update in article_updates or []:
                if self._apply_article_update(update):
                    changed = True
            unlocked = self._unlock_achievements(context, awards)
            if unlocked:
                changed = True
            after_level = level_for_xp(self._profile["xp"])
            level_ups: list[dict] = []
            if after_level > before_level:
                record = {
                    "from_level": before_level,
                    "to_level": after_level,
                    "at": _now(),
                }
                self._profile["level_ups"] = [
                    record,
                    *self._profile["level_ups"],
                ][:LEVEL_UP_HISTORY_LIMIT]
                level_ups.append(record)
                changed = True
            if changed:
                self._profile["updated_at"] = _now()
                self._profile["last_activity_at"] = _now()
                self._prune_locked()
                try:
                    self._persist()
                except (OSError, StateStorageError):
                    # A failed write must not leave awarded XP in memory only.
                    self._profile = snapshot
                    raise
            return {
                "awards": awards,
                "achievements": unlocked,
                "level_ups": level_ups,
                "profile": self.view(context=context),
            }

    def _apply_one(self, event: dict) -> dict | None:
        source = str(event.get("source") or "")
        key = str(event.get("key") or "")
        date = str(event.get("date") or _today())
        if key and key in self._profile["award_keys"]:
            return None
        if source not in XP_RULES and source not in COUNTER_ONLY_SOURCES:
            return None
        if key:
            self._profile["award_keys"][key] = date
        self._profile["counters"][source] = (
            _as_int(self._profile["counters"].get(source)) + 1
        )
        if source not in XP_RULES:
            return {
                "key": key,
                "source": source,
                "label": str(event.get("label") or source),
                "requested": 0,
                "granted": 0,
                "capped": False,
                "counter_only": True,
            }
        rule = XP_RULES[source]
        requested = _as_int(event.get("amount", rule["xp"]))
        if requested <= 0:
            return None
        granted = requested
        if source != "achievement":
            row = self._profile["daily"].setdefault(
                date, {"total": 0, "sources": {}}
            )
            source_cap = rule.get("daily_cap")
            if source_cap is not None:
                granted = min(
                    granted,
                    max(0, int(source_cap) - _as_int(row["sources"].get(source))),
                )
            granted = min(granted, max(0, DAILY_XP_CAP - _as_int(row.get("total"))))
            row["total"] = _as_int(row.get("total")) + granted
            row["sources"][source] = _as_int(row["sources"].get(source)) + granted
        self._profile["xp"] = _as_int(self._profile["xp"]) + granted
        return {
            "key": key,
            "source": source,
            "label": str(event.get("label") or rule["label"]),
            "requested": requested,
            "granted": granted,
            "capped": granted < requested,
        }

    def _apply_article_update(self, update: dict) -> bool:
        if not isinstance(update, dict):
            return False
        uid = str(update.get("uid") or "")
        if not uid:
            return False
        row = self._profile["articles"].setdefault(uid, {})
        changed = False
        for key, value in update.items():
            if key == "uid":
                continue
            if row.get(key) != value:
                row[key] = value
                changed = True
        if "ability" in update:
            ability = update["ability"]
            if isinstance(ability, dict):
                try:
                    new_ability = update_ability(
                        self._profile.get("ability", DEFAULT_ABILITY),
                        float(ability.get("score") or 0.0),
                        float(ability.get("accuracy") or 0.0),
                    )
                except (TypeError, ValueError):
                    new_ability = None
                if new_ability is not None and new_ability != self._profile.get("ability"):
                    self._profile["ability"] = new_ability
                    changed = True
        return changed

    def _unlock_achievements(
        self, context: dict | None, awards: list[dict]
    ) -> list[dict]:
        unlocked: list[dict] = []
        for _ in range(4):
            facts = dict(context or {})
            facts["level"] = level_for_xp(self._profile["xp"])
            new: list[dict] = []
            for achievement in ACHIEVEMENTS:
                if achievement["id"] in self._profile["achievements"]:
                    continue
                if "counter" in achievement:
                    value = _as_int(
                        self._profile["counters"].get(achievement["counter"])
                    )
                else:
                    value = _as_int(facts.get(str(achievement.get("context"))))
                if value < int(achievement["target"]):
                    continue
                self._profile["achievements"][achievement["id"]] = _now()
                award = self._apply_one(
                    {
                        "key": f"achievement:{achievement['id']}",
                        "source": "achievement",
                        "amount": int(achievement["xp"]),
                        "label": f"成就 · {achievement['title']}",
                    }
                )
                if award is not None:
                    award["achievement_id"] = achievement["id"]
                    awards.append(award)
                new.append(
                    {
                        "id": achievement["id"],
                        "title": achievement["title"],
                        "description": achievement["description"],
                        "xp": int(achievement["xp"]),
                    }
                )
            if not new:
                break
            unlocked.extend(new)
        return unlocked

    def mark_progress_backfilled(self) -> None:
        with self._lock:
            migration = self._profile["migration"]
            if not migration.get("progress_backfill_pending"):
                return
            migration["progress_backfill_pending"] = False
            migration["progress_backfilled_at"] = _now()
            self._persist()

    def _prune_locked(self) -> None:
        cutoff = (
            datetime.now(timezone.utc).date()
            - timedelta(days=AWARD_KEY_RETENTION_DAYS)
        ).isoformat()
        self._profile["award_keys"] = {
            key: date
            for key, date in self._profile["award_keys"].items()
            if date >= cutoff
        }
        daily_cutoff = (
            datetime.now(timezone.utc).date()
            - timedelta(days=DAILY_LEDGER_RETENTION_DAYS)
        ).isoformat()
        self._profile["daily"] = {
            day: row
            for day, row in self._profile["daily"].items()
            if day >= daily_cutoff
        }

    # ------------------------------------------------------------------ view

    def view(self, context: dict | None = None) -> dict:
        """Return the profile payload.

        ``context`` carries facts the profile cannot derive on its own, such as
        ``{"streak_days": 7}``; achievement progress falls back to 0 when a
        context value is missing so callers can always omit it.
        """
        with self._lock:
            xp = _as_int(self._profile.get("xp"))
            ability = float(self._profile.get("ability") or DEFAULT_ABILITY)
            today = self.day_totals()
            unlocked = self._profile["achievements"]
            counters = dict(self._profile["counters"])
            context_values = dict(context) if isinstance(context, dict) else {}
            current_level = level_for_xp(xp)

            def achievement_progress(achievement: dict) -> tuple[int, int, float]:
                target = max(1, _as_int(achievement.get("target")) or 1)
                if achievement["id"] in unlocked:
                    return target, target, 1.0
                if "counter" in achievement:
                    value = _as_int(counters.get(str(achievement["counter"])))
                elif achievement.get("context") == "level":
                    value = current_level
                else:
                    value = _as_int(
                        context_values.get(str(achievement.get("context")))
                    )
                current = max(0, min(target, value))
                return current, target, round(current / target, 4)

            achievements_payload: list[dict[str, Any]] = []
            for achievement in ACHIEVEMENTS:
                current, target, progress = achievement_progress(achievement)
                achievements_payload.append(
                    {
                        "id": achievement["id"],
                        "title": achievement["title"],
                        "description": achievement["description"],
                        "xp": int(achievement["xp"]),
                        "unlocked": achievement["id"] in unlocked,
                        "unlocked_at": unlocked.get(achievement["id"], ""),
                        "current": current,
                        "target": target,
                        "progress": progress,
                    }
                )

            return {
                "profile_id": self._profile.get("profile_id"),
                "level": level_progress(xp),
                "xp": xp,
                "ability": round(ability, 1),
                "recommended_depth": default_depth_for_score(ability),
                "today": {
                    "date": today["date"],
                    "earned": today["total"],
                    "cap": DAILY_XP_CAP,
                    "remaining": max(0, DAILY_XP_CAP - today["total"]),
                    "sources": today["sources"],
                },
                "counters": counters,
                "achievements": achievements_payload,
                "level_ups": copy.deepcopy(self._profile["level_ups"])[:10],
                "rules": {
                    "daily_cap": DAILY_XP_CAP,
                    "plan_bonus_min_learning_xp": PLAN_BONUS_MIN_LEARNING_XP,
                    "sources": {
                        source: {
                            "xp": int(rule["xp"]),
                            "daily_cap": rule["daily_cap"],
                            "label": rule["label"],
                            "description": rule["description"],
                        }
                        for source, rule in XP_RULES.items()
                        if source != "achievement"
                    },
                },
            }

    def xp_history(self, days: int = 30) -> list[dict]:
        """XP earned per day over the last ``days`` days, oldest first."""
        today = datetime.now(timezone.utc).date()
        with self._lock:
            daily = dict(self._profile["daily"])
        output = []
        for offset in range(max(1, int(days)) - 1, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            row = daily.get(day) or {}
            output.append({"date": day, "xp": _as_int(row.get("total"))})
        return output
