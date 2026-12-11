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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import utc_date as _today, utc_now as _now
from workbench.learner.achievements import (
    ACHIEVEMENTS,
    CATEGORY_ORDER,
    migrate_legacy_unlocks,
    topic_key,
    weekend_start,
)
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

# Sources that only move a counter and never pay XP. They feed achievement
# metrics; ``answer_wrong`` also resets the consecutive-correct streak.
COUNTER_ONLY_SOURCES = {
    "retest",
    "hard_article",
    "answer_correct",
    "answer_wrong",
    "long_sentence",
    "perfect_quiz",
    "fast_perfect",
    "late_night",
    "morning_plan",
    "returning_reader",
    "stubborn_correct",
    "hard_first",
    "long_article",
    "festival_reading",
}

# Sources that count as real learning when deciding the daily-plan bonus.
LEARNING_SOURCES = tuple(
    source
    for source in XP_RULES
    if source not in {"plan_complete", "achievement"}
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
        migrated, changed = migrate_legacy_unlocks(profile["achievements"])
        if changed:
            profile["achievements"] = migrated
            profile["migration"]["achievements_catalog"] = "v2"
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

    def last_activity_at(self) -> str:
        with self._lock:
            return str(self._profile.get("last_activity_at") or "")

    def days_since_activity(self) -> float:
        """Days since the last XP-bearing action; 0 for a brand-new profile."""
        last = _parse_time(self.last_activity_at())
        if last is None:
            return 0.0
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - last).total_seconds() / 86400.0)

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
        counters = self._profile["counters"]
        counters[source] = _as_int(counters.get(source)) + 1
        if source == "answer_correct":
            streak = _as_int(counters.get("answer_streak")) + 1
            counters["answer_streak"] = streak
            counters["max_answer_streak"] = max(
                streak, _as_int(counters.get("max_answer_streak"))
            )
        elif source == "answer_wrong":
            counters["answer_streak"] = 0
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

    def _completed_topic_keys(self) -> set[str]:
        keys: set[str] = set()
        for row in self._profile["articles"].values():
            if not isinstance(row, dict) or not row.get("completed_at"):
                continue
            topic = str(row.get("topic") or "").strip()
            if topic:
                keys.add(topic_key(topic))
        return keys

    def _full_chain_count(self) -> int:
        count = 0
        for row in self._profile["articles"].values():
            if not isinstance(row, dict):
                continue
            if (
                row.get("completed_at")
                and row.get("imitation_passed_at")
                and row.get("last_retest_at")
            ):
                count += 1
        return count

    def _weekend_streak(self) -> int:
        """Consecutive completed weekends (Saturday and Sunday both read)."""
        days: set[date] = set()
        for row in self._profile["articles"].values():
            if not isinstance(row, dict) or not row.get("completed_at"):
                continue
            raw = str(row.get("completed_local_date") or "").strip()
            if not raw:
                moment = _parse_time(row.get("completed_at"))
                if moment is None:
                    continue
                raw = moment.date().isoformat()
            try:
                days.add(date.fromisoformat(raw))
            except ValueError:
                continue
        if not days:
            return 0
        anchor = weekend_start(max(days))
        if anchor not in days or (anchor + timedelta(days=1)) not in days:
            anchor -= timedelta(days=7)
        streak = 0
        while anchor in days and (anchor + timedelta(days=1)) in days:
            streak += 1
            anchor -= timedelta(days=7)
        return streak

    def _achievement_value(self, metric: Any, facts: dict) -> int:
        name = str(metric or "")
        if name == "level":
            return level_for_xp(self._profile["xp"])
        if name == "topics":
            return max(
                len(self._completed_topic_keys()),
                _as_int(facts.get("topics")),
            )
        if name == "full_chain":
            return self._full_chain_count()
        if name == "weekend_streak":
            return self._weekend_streak()
        if name in {"streak_days", "mastered_vocab"}:
            return _as_int(facts.get(name))
        return _as_int(self._profile["counters"].get(name))

    def _unlock_achievements(
        self, context: dict | None, awards: list[dict]
    ) -> list[dict]:
        unlocked: list[dict] = []
        facts = dict(context or {})
        # A single batch can cross many tiers at once (importing a rich profile,
        # or a level-up chain triggered by achievement XP), so keep evaluating
        # until no new row qualifies instead of stopping after a fixed 4 rounds.
        for _ in range(len(ACHIEVEMENTS) + 1):
            facts["level"] = level_for_xp(self._profile["xp"])
            new: list[dict] = []
            for achievement in ACHIEVEMENTS:
                if achievement["id"] in self._profile["achievements"]:
                    continue
                value = self._achievement_value(
                    achievement.get("metric"), facts
                )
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
                        "series": achievement["series"],
                        "category": achievement["category"],
                        "type": achievement["type"],
                        "tier": achievement["tier"],
                        "tier_title": achievement["tier_title"],
                        "title": achievement["title"],
                        "description": achievement["description"],
                        "display": achievement["display"],
                        "hidden": achievement["hidden"],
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

        ``context`` carries facts the profile cannot derive on its own:
        ``streak_days`` and the notebook's cumulative ``mastered_vocab``.
        Achievement progress falls back to 0 when a value is missing so
        callers can always omit it.
        """
        with self._lock:
            xp = _as_int(self._profile.get("xp"))
            ability = float(self._profile.get("ability") or DEFAULT_ABILITY)
            today = self.day_totals()
            unlocked = self._profile["achievements"]
            counters = dict(self._profile["counters"])
            context_values = dict(context) if isinstance(context, dict) else {}

            def achievement_progress(achievement: dict) -> tuple[int, int, float]:
                target = max(1, _as_int(achievement.get("target")) or 1)
                if achievement["id"] in unlocked:
                    return target, target, 1.0
                if achievement.get("hidden"):
                    return 0, target, 0.0
                value = self._achievement_value(
                    achievement.get("metric"), context_values
                )
                current = max(0, min(target, value))
                return current, target, round(current / target, 4)

            achievements_payload: list[dict[str, Any]] = []
            for achievement in ACHIEVEMENTS:
                current, target, progress = achievement_progress(achievement)
                is_unlocked = achievement["id"] in unlocked
                hidden = bool(achievement.get("hidden"))
                secret = hidden and not is_unlocked
                achievements_payload.append(
                    {
                        "id": achievement["id"],
                        "name": "隐藏成就" if secret else achievement["title"],
                        "title": "？？？" if secret else achievement["title"],
                        "series_id": achievement["series_id"],
                        "series": "隐藏成就" if secret else achievement["series"],
                        "category": achievement["category"],
                        "type": achievement["type"],
                        "type_label": achievement["type_label"],
                        "tier": int(achievement["tier"]),
                        "tier_title": achievement["tier_title"],
                        "metric": achievement["metric"],
                        "description": (
                            "隐藏成就，达成后揭晓。"
                            if secret
                            else achievement["description"]
                        ),
                        "display": (
                            achievement["display"] if hidden and is_unlocked else ""
                        ),
                        "hidden": hidden,
                        "secret": secret,
                        "xp": int(achievement["xp"]),
                        "unlocked": is_unlocked,
                        "unlocked_at": unlocked.get(achievement["id"], ""),
                        "current": current,
                        "target": target,
                        "progress": progress,
                    }
                )

            grouped: dict[str, list[dict[str, Any]]] = {}
            for row in achievements_payload:
                grouped.setdefault(str(row["series_id"]), []).append(row)
            series_payload: list[dict[str, Any]] = []
            for series_id in dict.fromkeys(
                str(row["series_id"]) for row in ACHIEVEMENTS
            ):
                rows = sorted(
                    grouped.get(series_id, []),
                    key=lambda item: int(item["target"]),
                )
                if not rows:
                    continue
                unlocked_rows = [row for row in rows if row["unlocked"]]
                hidden = bool(rows[0]["hidden"])
                secret = hidden and not unlocked_rows
                metric_value = (
                    0
                    if secret
                    else self._achievement_value(
                        rows[0]["metric"], context_values
                    )
                )
                final_target = max(int(row["target"]) for row in rows)
                current_value = (
                    final_target
                    if unlocked_rows and len(unlocked_rows) == len(rows)
                    else min(final_target, max(0, metric_value))
                )
                next_row = next(
                    (row for row in rows if not row["unlocked"]), None
                )
                series_payload.append(
                    {
                        "id": series_id,
                        "category": rows[0]["category"],
                        "type": rows[0]["type"],
                        "type_label": rows[0]["type_label"],
                        "name": "隐藏成就" if secret else rows[0]["series"],
                        "hidden": hidden,
                        "secret": secret,
                        "tiers": [
                            {
                                "id": row["id"],
                                "target": row["target"],
                                "title": row["title"],
                                "tier_title": row["tier_title"],
                                "xp": row["xp"],
                                "unlocked": row["unlocked"],
                                "unlocked_at": row["unlocked_at"],
                                "current": row["current"],
                                "progress": row["progress"],
                            }
                            for row in rows
                        ],
                        "unlocked": len(unlocked_rows),
                        "total": len(rows),
                        "current": current_value,
                        "target": (
                            next_row["target"] if next_row else final_target
                        ),
                        "next_target": (
                            next_row["target"] if next_row else None
                        ),
                        "next_title": (
                            next_row["title"] if next_row else ""
                        ),
                        "highest_title": (
                            unlocked_rows[-1]["title"]
                            if unlocked_rows
                            else ""
                        ),
                        "progress": (
                            round(
                                min(
                                    1.0,
                                    current_value
                                    / max(1, int(next_row["target"])),
                                ),
                                4,
                            )
                            if next_row
                            else 1.0
                        ),
                        "xp_next": next_row["xp"] if next_row else 0,
                    }
                )

            category_payload: list[dict[str, Any]] = []
            for category in CATEGORY_ORDER:
                rows = [
                    item
                    for item in series_payload
                    if item["category"] == category
                ]
                if not rows:
                    continue
                category_payload.append(
                    {
                        "name": category,
                        "series": len(rows),
                        "completed_series": sum(
                            1 for item in rows if not item["total"] - item["unlocked"]
                        ),
                        "tiers": sum(int(item["total"]) for item in rows),
                        "unlocked_tiers": sum(
                            int(item["unlocked"]) for item in rows
                        ),
                    }
                )
            xp_total = sum(int(row["xp"]) for row in achievements_payload)
            xp_earned = sum(
                int(row["xp"])
                for row in achievements_payload
                if row["unlocked"]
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
                "achievement_series": series_payload,
                "achievement_categories": category_payload,
                "achievement_totals": {
                    "series": len(series_payload),
                    "completed_series": sum(
                        1
                        for item in series_payload
                        if int(item["unlocked"]) == int(item["total"])
                    ),
                    "tiers": len(achievements_payload),
                    "unlocked_tiers": sum(
                        1
                        for row in achievements_payload
                        if row["unlocked"]
                    ),
                    "xp_total": xp_total,
                    "xp_earned": xp_earned,
                },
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
