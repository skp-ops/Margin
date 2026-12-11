"""Achievement catalog: categories, series, tiers, and shared helpers.

The catalog is data-only: every regular series lists thresholds and tier
titles, every hidden achievement is a one-off milestone. ``profile.py`` owns
the learner state and evaluates the catalog; ``xp.py`` and the API routes only
emit the counters/context facts the catalog reads.

Metric names fall into three groups:

* profile counters (``article_complete``, ``review``, ``answer_correct`` ...);
* values derived from the profile (``level``, ``topics``, ``full_chain``,
  ``weekend_streak``);
* context facts supplied by the caller (``streak_days``, ``mastered_vocab``).

Hidden achievements stay masked in the browser until their metric reaches the
target, so their real description never leaks through the progress payload.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from typing import Any


CATEGORY_ORDER = (
    "深耕阅海",
    "百炼成钢",
    "遗忘对抗",
    "自律成习",
    "巅峰里程",
    "隐秘微光",
)

TYPE_ORDER = ("regular", "feature", "hidden")

TYPE_LABELS = {
    "regular": "常规阶梯",
    "feature": "功能拓展",
    "hidden": "隐藏彩蛋",
}

# Long sentences need at least this many English words. The same threshold is
# used when a collected pattern or an annotation is counted.
LONG_SENTENCE_WORDS = 10

# Days without any XP-bearing activity before a completion counts as returning.
RETURNING_DAYS = 30

# A hidden weekend streak needs four consecutive weekends with both days read.
WEEKEND_TARGET = 4

# Spring Festival dates (Gregorian) for the years this local-first app is
# expected to be used. Keeping a table avoids a lunar-calendar dependency.
SPRING_FESTIVAL_DATES = frozenset(
    {
        "2020-01-25",
        "2021-02-12",
        "2022-02-01",
        "2023-01-22",
        "2024-02-10",
        "2025-01-29",
        "2026-02-17",
        "2027-02-06",
        "2028-01-26",
        "2029-02-13",
        "2030-02-03",
        "2031-01-23",
        "2032-02-11",
        "2033-01-31",
        "2034-02-19",
        "2035-02-08",
        "2036-01-28",
        "2037-02-15",
        "2038-02-04",
        "2039-01-24",
        "2040-02-12",
    }
)


def _series(
    series_id: str,
    category: str,
    kind: str,
    name: str,
    metric: str,
    tiers: tuple[tuple[int, str], ...],
    unit: str,
) -> dict[str, Any]:
    return {
        "id": series_id,
        "category": category,
        "type": kind,
        "name": name,
        "metric": metric,
        "tiers": tiers,
        "unit": unit,
    }


SERIES: tuple[dict[str, Any], ...] = (
    _series(
        "reading_volume",
        "深耕阅海",
        "regular",
        "精读里程",
        "article_complete",
        (
            (1, "初窥门径"),
            (3, "循序渐进"),
            (5, "渐入佳境"),
            (10, "十篇立基"),
            (20, "熟能生巧"),
            (50, "半百书卷"),
            (100, "百篇贯通"),
            (150, "博观约取"),
            (200, "阅尽千帆"),
            (500, "精读宗师"),
        ),
        "完成 {target} 篇精读",
    ),
    _series(
        "hard_reading",
        "深耕阅海",
        "regular",
        "越级攀登",
        "hard_article",
        (
            (1, "破壁新声"),
            (3, "迎难而上"),
            (5, "初试锋芒"),
            (10, "无畏攀登"),
            (20, "越级常客"),
            (50, "啃硬骨头"),
            (100, "百战破壁"),
            (150, "高阶行者"),
            (200, "绝壁凌风"),
            (500, "巅峰征服者"),
        ),
        "完成 {target} 篇高难度精读",
    ),
    _series(
        "topic_breadth",
        "深耕阅海",
        "feature",
        "博采众长",
        "topics",
        (
            (3, "三域涉猎"),
            (5, "跨界读者"),
            (7, "百科行者"),
            (9, "博闻通才"),
        ),
        "精读覆盖 {target} 个不同主题领域",
    ),
    _series(
        "full_chain",
        "深耕阅海",
        "feature",
        "全链路闭环",
        "full_chain",
        (
            (1, "颗粒归仓"),
            (3, "首尾相衔"),
            (5, "完整闭环"),
            (10, "知行合一"),
            (20, "深耕细作"),
            (50, "滴水不漏"),
            (100, "百炼闭环"),
            (150, "融会贯通"),
            (200, "极客精研"),
            (500, "大师闭环"),
        ),
        "单篇文章走完“精读+答题+仿写+复测”闭环 {target} 篇",
    ),
    _series(
        "long_sentence",
        "深耕阅海",
        "feature",
        "长难句解剖师",
        "long_sentence",
        (
            (1, "第一把手术刀"),
            (10, "句法学徒"),
            (50, "脉络清晰"),
            (100, "百句拆解"),
            (500, "首席解剖师"),
        ),
        "累计收藏或拆解 {target} 个长难句",
    ),
    _series(
        "vocab_mastered",
        "深耕阅海",
        "feature",
        "生词收割机",
        "mastered_vocab",
        (
            (100, "词汇新兵"),
            (200, "积微成著"),
            (500, "词海捕手"),
            (1000, "千词斩"),
            (2000, "词汇富矿"),
            (3000, "三千词库"),
            (5000, "词海领主"),
            (10000, "万词收割机"),
        ),
        "生词本累计标记“已掌握” {target} 词",
    ),
    _series(
        "precise_answers",
        "百炼成钢",
        "regular",
        "精准狙击",
        "answer_correct",
        (
            (10, "初试准星"),
            (50, "稳步命中"),
            (100, "百题校准"),
            (200, "题海舵手"),
            (500, "百发百中"),
            (1000, "千题神射"),
            (2000, "绝对精准"),
        ),
        "累计答对 {target} 题",
    ),
    _series(
        "redo_mine",
        "百炼成钢",
        "regular",
        "盲区扫雷",
        "redo_correct",
        (
            (1, "首次排雷"),
            (5, "知错能改"),
            (10, "扫雷新手"),
            (20, "纠错能手"),
            (50, "错题克星"),
            (100, "百错清零"),
            (200, "细节控场"),
            (500, "无懈可击"),
        ),
        "重做并答对 {target} 道错题",
    ),
    _series(
        "pattern_output",
        "百炼成钢",
        "regular",
        "妙笔生花",
        "pattern_output",
        (
            (10, "初试仿写"),
            (50, "句法匠人"),
            (100, "行文有度"),
            (200, "词章大家"),
        ),
        "句型仿写达标 {target} 次",
    ),
    _series(
        "memory_review",
        "遗忘对抗",
        "regular",
        "记忆常客",
        "review",
        (
            (10, "初识巩固"),
            (50, "复习常客"),
            (100, "熟稔于心"),
            (200, "过目不忘"),
        ),
        "累计复习词汇或句型 {target} 次",
    ),
    _series(
        "memory_retest",
        "遗忘对抗",
        "regular",
        "记忆锚点",
        "retest",
        (
            (5, "初次回溯"),
            (10, "锚定记忆"),
            (20, "记忆考官"),
            (50, "抗遗忘先锋"),
            (100, "深层刻录"),
            (200, "记忆宫殿"),
            (500, "抗遗忘大师"),
        ),
        "完成 {target} 次记忆复测",
    ),
    _series(
        "reread",
        "遗忘对抗",
        "regular",
        "温故知新",
        "reread",
        (
            (3, "旧文新读"),
            (7, "回味余韵"),
            (15, "常读常新"),
            (50, "半百重温"),
            (75, "熟稔如初"),
            (100, "百篇回溯"),
            (200, "经典常驻"),
            (500, "温故宗师"),
        ),
        "间隔重读 {target} 篇旧文章",
    ),
    _series(
        "plan",
        "自律成习",
        "regular",
        "计划兑现",
        "plan_complete",
        (
            (7, "周度兑现"),
            (14, "双周守约"),
            (21, "三周习惯"),
            (30, "月度契约"),
            (60, "双月笃行"),
            (90, "季度履约"),
            (180, "半年不辍"),
            (365, "年度满分"),
            (1000, "千日之约"),
        ),
        "完成 {target} 次今日计划",
    ),
    _series(
        "streak",
        "自律成习",
        "regular",
        "时间之友",
        "streak_days",
        (
            (7, "微光初现"),
            (14, "双周同行"),
            (21, "习惯萌芽"),
            (30, "月光常伴"),
            (60, "步履不停"),
            (90, "季度坚守"),
            (180, "半载春秋"),
            (365, "岁岁相伴"),
            (1000, "千日长明"),
        ),
        "连续打卡 {target} 天",
    ),
    _series(
        "level",
        "巅峰里程",
        "regular",
        "学阶晋升",
        "level",
        (
            (10, "初入书林"),
            (25, "新锐学徒"),
            (50, "博闻强识"),
            (75, "学海资深"),
            (100, "百级登堂"),
            (200, "双百学者"),
            (300, "三百贤达"),
            (500, "半千大儒"),
            (700, "七百巨擘"),
            (999, "至臻殿堂"),
        ),
        "用户等级达到 {target} 级",
    ),
)


HIDDEN_ACHIEVEMENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "hidden_perfect_quiz",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "零失误通关",
        "metric": "perfect_quiz",
        "target": 1,
        "display": "弹无虚发",
        "description": "单篇文章随堂测验一次性全对（100%）。",
    },
    {
        "id": "hidden_late_night",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "深夜灯火",
        "metric": "late_night",
        "target": 1,
        "display": "凌晨的微光，照亮未眠的求知者",
        "description": "在凌晨 0:00 至 5:00 之间完成一篇精读。",
    },
    {
        "id": "hidden_morning_plan",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "晨读第一缕光",
        "metric": "morning_plan",
        "target": 1,
        "display": "一日之计在于晨",
        "description": "在早晨 6:00 至 8:00 之间完成今日计划。",
    },
    {
        "id": "hidden_weekend_scholar",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "周末学者",
        "metric": "weekend_streak",
        "target": WEEKEND_TARGET,
        "display": "别人休息时，你在悄悄拔尖",
        "description": "连续 4 个周末（周六与周日）均有精读记录。",
    },
    {
        "id": "hidden_returning",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "久别重逢",
        "metric": "returning_reader",
        "target": 1,
        "display": "欢迎回到书桌旁",
        "description": "超过 30 天未登录后，重新回来完成一篇精读。",
    },
    {
        "id": "hidden_stubborn",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "死磕到底",
        "metric": "stubborn_correct",
        "target": 1,
        "display": "不撞南墙不回头，撞破了才算本事",
        "description": "同一道错题做错 3 次以上最终答对（或仿写修改 5 次后达标）。",
    },
    {
        "id": "hidden_hard_first",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "硬核首秀",
        "metric": "hard_first",
        "target": 1,
        "display": "初生牛犊不怕虎",
        "description": "注册后的第一篇精读就选择高难度并顺利完成。",
    },
    {
        "id": "hidden_long_article",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "长篇巨制",
        "metric": "long_article",
        "target": 1,
        "display": "长卷马拉松",
        "description": "单次精读并解析一篇超过 3000 词的超长文章。",
    },
    {
        "id": "hidden_answer_streak",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "二十连击",
        "metric": "max_answer_streak",
        "target": 20,
        "display": "心流连胜",
        "description": "在测验中连续答对 20 道题无一次失误。",
    },
    {
        "id": "hidden_fast_perfect",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "秒速破局",
        "metric": "fast_perfect",
        "target": 1,
        "display": "题感拉满",
        "description": "单篇随堂测验全对，且平均每题耗时少于 10 秒。",
    },
    {
        "id": "hidden_festival",
        "category": "隐秘微光",
        "type": "hidden",
        "name": "岁月刻度",
        "metric": "festival_reading",
        "target": 1,
        "display": "这一天，用阅读给自己做标记",
        "description": "在跨年、春节当天完成一篇精读。",
    },
)


def achievement_xp(kind: str, target: int) -> int:
    """XP paid once for a tier: cheap at 1, capped at 2000."""
    if kind == "hidden":
        return 200
    value = 80 * math.sqrt(max(1, int(target)))
    return max(50, min(2000, int(round(value))))


def _flatten() -> tuple[dict[str, Any], ...]:
    rows: list[dict[str, Any]] = []
    for series in SERIES:
        for index, (target, title) in enumerate(series["tiers"], start=1):
            rows.append(
                {
                    "id": f"{series['id']}_{int(target)}",
                    "series_id": series["id"],
                    "series": series["name"],
                    "category": series["category"],
                    "type": series["type"],
                    "type_label": TYPE_LABELS[series["type"]],
                    "tier": index,
                    "tier_title": title,
                    "title": title,
                    "description": str(series["unit"]).format(target=int(target)),
                    "xp": achievement_xp(series["type"], int(target)),
                    "target": int(target),
                    "metric": series["metric"],
                    "hidden": False,
                    "display": "",
                }
            )
    for hidden in HIDDEN_ACHIEVEMENTS:
        rows.append(
            {
                "id": hidden["id"],
                "series_id": hidden["id"],
                "series": hidden["name"],
                "category": hidden["category"],
                "type": hidden["type"],
                "type_label": TYPE_LABELS[hidden["type"]],
                "tier": 1,
                "tier_title": hidden["display"],
                "title": hidden["name"],
                "description": hidden["description"],
                "xp": achievement_xp("hidden", int(hidden["target"])),
                "target": int(hidden["target"]),
                "metric": hidden["metric"],
                "hidden": True,
                "display": hidden["display"],
            }
        )
    return tuple(rows)


ACHIEVEMENTS: tuple[dict[str, Any], ...] = _flatten()

ACHIEVEMENT_BY_ID: dict[str, dict[str, Any]] = {
    row["id"]: row for row in ACHIEVEMENTS
}

# Old flat achievements from profile schema 3. Every mapped id also unlocks
# the lower tiers of its new series because reaching a threshold implies them.
LEGACY_ACHIEVEMENT_ALIASES: dict[str, tuple[str, int]] = {
    "first_article": ("reading_volume", 1),
    "articles_10": ("reading_volume", 10),
    "articles_50": ("reading_volume", 50),
    "hard_article": ("hard_reading", 1),
    "exercises_100": ("precise_answers", 100),
    "exercises_500": ("precise_answers", 500),
    "redo_10": ("redo_mine", 10),
    "reviews_100": ("memory_review", 100),
    "reviews_500": ("memory_review", 200),
    "patterns_10": ("pattern_output", 10),
    "plan_7": ("plan", 7),
    "plan_30": ("plan", 30),
    "streak_7": ("streak", 7),
    "streak_30": ("streak", 30),
    "retest_5": ("memory_retest", 5),
    "reread_5": ("reread", 3),
    "level_10": ("level", 10),
    "level_50": ("level", 50),
    "level_100": ("level", 100),
}


def series_tiers(series_id: str) -> list[dict[str, Any]]:
    """Catalog rows for one series, ordered by threshold."""
    rows = [row for row in ACHIEVEMENTS if row["series_id"] == series_id]
    return sorted(rows, key=lambda row: int(row["target"]))


def migrate_legacy_unlocks(
    stored: dict[str, str],
) -> tuple[dict[str, str], bool]:
    """Translate schema-3 achievement ids to catalog ids.

    Returns the new mapping and whether anything changed. Lower tiers are
    filled in because the old flat achievement proved the learner already
    crossed them; they do not pay XP again.
    """
    if not isinstance(stored, dict) or not stored:
        return {}, False
    output: dict[str, str] = {}
    changed = False
    for key, value in stored.items():
        achievement_id = str(key)
        timestamp = str(value)
        if achievement_id in ACHIEVEMENT_BY_ID:
            output[achievement_id] = timestamp
            continue
        alias = LEGACY_ACHIEVEMENT_ALIASES.get(achievement_id)
        if not alias:
            continue
        series_id, target = alias
        for row in series_tiers(series_id):
            if int(row["target"]) <= int(target):
                output.setdefault(row["id"], timestamp)
        changed = True
    # Keep unknown non-legacy ids? Dropping them is intentional: the catalog is
    # the source of truth, and old ids have no UI row anymore.
    return output, changed


def normalize_topic(category: Any) -> str:
    """Turn a free-form article category into one domain label.

    ``English / Environment & Politics`` becomes ``Environment & Politics``;
    an empty category becomes ``综合``. Counting is case-insensitive.
    """
    text = str(category or "").strip()
    if not text:
        return "综合"
    if "/" in text:
        text = text.rsplit("/", 1)[-1].strip()
    text = re.sub(r"^english\b[\s:：-]*", "", text, flags=re.IGNORECASE).strip(" -/|")
    return text or "综合"


def topic_key(topic: Any) -> str:
    return normalize_topic(topic).casefold()


def english_word_count(text: Any) -> int:
    return len(re.findall(r"[A-Za-z][A-Za-z'’\-]*", str(text or "")))


def is_long_sentence(text: Any) -> bool:
    return english_word_count(text) >= LONG_SENTENCE_WORDS


def local_moment() -> datetime:
    """Wall-clock time on this machine (the app is local-first)."""
    return datetime.now().astimezone()


def is_late_night(moment: datetime | None = None) -> bool:
    hour = (moment or local_moment()).hour
    return 0 <= hour < 5


def is_morning(moment: datetime | None = None) -> bool:
    hour = (moment or local_moment()).hour
    return 6 <= hour < 8


def festival_label(day: date | None = None) -> str:
    """Return 元旦 / 春节 when the date is one of the tracked milestones."""
    current = day or local_moment().date()
    iso = current.isoformat()
    if iso == f"{current.year}-01-01":
        return "元旦"
    if iso in SPRING_FESTIVAL_DATES:
        return "春节"
    return ""


def weekend_start(day: date) -> date:
    """Saturday that starts ``day``'s week (Monday-based weekday)."""
    return day - timedelta(days=(day.weekday() - 5) % 7)
