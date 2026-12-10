"""Learner levels (1-999) and the 0-3000 ability scale.

XP only ever grows, so a level never drops. The curve is a power law: early
levels arrive quickly, later levels cost more, and level 999 stays a long-term
goal. ``LEVEL_XP_BASE`` and ``LEVEL_XP_EXPONENT`` are the only pacing knobs.

The ability score is a separate, hidden 0-3000 estimate of reading level. It
is not the level: it only steers article recommendations, the default analysis
depth, and how much XP a finished article is worth.

Pure functions with no I/O: shared by ``profile.py`` and the difficulty index.
"""

from __future__ import annotations

import math


MAX_LEVEL = 999
LEVEL_XP_BASE = 15.0
LEVEL_XP_EXPONENT = 1.4

# Default ability for a learner with no finished articles yet (CEFR B1/B2).
DEFAULT_ABILITY = 1180.0

# How far an article may sit from the learner's ability before it counts as
# clearly below or above it.
FIT_LOWER_RATIO = 0.85
FIT_UPPER_RATIO = 1.15

DIFFICULTY_FACTORS = {"below": 0.6, "match": 1.0, "above": 1.4}

# Legacy hidden-score conversion: the retired exponential curve used K=20000.
LEGACY_SCORE_K = 20_000.0
LEGACY_XP_CAP = 20_000


def clamp_score(score: float) -> float:
    return max(0.0, min(3000.0, float(score)))


def xp_for_level(level: int) -> int:
    """Cumulative XP needed to reach ``level`` (level 1 needs nothing)."""
    bounded = max(1, min(MAX_LEVEL, int(level)))
    if bounded == 1:
        return 0
    return int(round(LEVEL_XP_BASE * (bounded - 1) ** LEVEL_XP_EXPONENT))


def level_for_xp(xp: float) -> int:
    """Highest level whose XP threshold is covered by ``xp``."""
    total = max(0, int(xp or 0))
    guess = int((total / LEVEL_XP_BASE) ** (1.0 / LEVEL_XP_EXPONENT)) + 1
    level = max(1, min(MAX_LEVEL, guess))
    while level > 1 and xp_for_level(level) > total:
        level -= 1
    while level < MAX_LEVEL and xp_for_level(level + 1) <= total:
        level += 1
    return level


def level_progress(xp: float) -> dict:
    """Level, XP, and progress toward the next level for one XP total."""
    total = max(0, int(xp or 0))
    level = level_for_xp(total)
    floor_xp = xp_for_level(level)
    if level >= MAX_LEVEL:
        return {
            "level": level,
            "max_level": MAX_LEVEL,
            "xp": total,
            "level_floor_xp": floor_xp,
            "next_level_xp": None,
            "xp_into_level": total - floor_xp,
            "xp_to_next": 0,
            "progress": 1.0,
        }
    next_xp = xp_for_level(level + 1)
    span = max(1, next_xp - floor_xp)
    return {
        "level": level,
        "max_level": MAX_LEVEL,
        "xp": total,
        "level_floor_xp": floor_xp,
        "next_level_xp": next_xp,
        "xp_into_level": total - floor_xp,
        "xp_to_next": max(0, next_xp - total),
        "progress": round(min(1.0, max(0.0, (total - floor_xp) / span)), 4),
    }


def legacy_score_to_xp(score: float) -> int:
    """XP equivalent of an old hidden score, counting only what is above default.

    A profile that never moved off the default score starts at level 1; a
    learner who had climbed above it keeps the difference as starting XP.
    """
    def _curve(value: float) -> float:
        return LEGACY_SCORE_K * math.log(3000.0 / (3000.0 - clamp_score(value)))

    earned = _curve(score) - _curve(DEFAULT_ABILITY)
    return int(max(0, min(LEGACY_XP_CAP, round(earned))))


def difficulty_fit(article_score: float, ability: float) -> str:
    """Whether an article is below, at, or above the learner's ability."""
    reference = max(300.0, float(ability or DEFAULT_ABILITY))
    ratio = float(article_score or 0.0) / reference
    if ratio < FIT_LOWER_RATIO:
        return "below"
    if ratio > FIT_UPPER_RATIO:
        return "above"
    return "match"


def difficulty_factor(article_score: float, ability: float) -> float:
    """XP multiplier for finishing an article at this difficulty."""
    return DIFFICULTY_FACTORS[difficulty_fit(article_score, ability)]


def update_ability(
    ability: float,
    article_score: float,
    accuracy: float,
    *,
    weight: float = 0.25,
) -> float:
    """Nudge the ability estimate after one finished article.

    ``accuracy`` is the share of first attempts that were correct. A learner
    who aces a hard article moves up; one who struggles with an easy article
    moves down. The step is small so a single article cannot swing it.
    """
    current = clamp_score(ability if ability is not None else DEFAULT_ABILITY)
    try:
        observed = max(0.0, min(1.0, float(accuracy)))
    except (TypeError, ValueError):
        return current
    target = clamp_score(float(article_score or 0.0) + (observed - 0.75) * 800.0)
    return round(clamp_score(current + weight * (target - current)), 1)


def default_depth_for_score(score: float) -> str:
    """Default analysis depth implied by an ability score."""
    value = clamp_score(score)
    if value < 600:
        return "basic"
    if value < 1200:
        return "standard"
    return "advanced"
