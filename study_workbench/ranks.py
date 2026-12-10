"""Valorant-style rank ladder for the 0-3000 hidden score.

Pure functions with no I/O: shared by ``rank.py`` and the difficulty index.
"""

from __future__ import annotations


RANK_LADDER = [
    # (rank_key, display_name, min_score, max_score)
    ("iron", "黑铁", 0, 299),
    ("bronze", "青铜", 300, 599),
    ("silver", "白银", 600, 899),
    ("gold", "黄金", 900, 1199),
    ("platinum", "白金", 1200, 1499),
    ("diamond", "钻石", 1500, 1799),
    ("ascendant", "超凡", 1800, 2099),
    ("immortal", "神话", 2100, 2399),
    ("radiant", "辐能", 2400, 3000),
]

RADIANT_SUB_LABELS = {
    0: "Tier 500",
    1: "Tier 300",
    2: "Tier 1",
}


def clamp_score(score: float) -> float:
    return max(0.0, min(3000.0, float(score)))


def theta_to_score(theta: float) -> float:
    """Convert the IRT ability estimate into the 0-3000 hidden score."""
    theta = max(-4.0, min(4.0, float(theta)))
    return clamp_score(((theta + 4.0) / 8.0) * 3000.0)


def score_to_theta(score: float) -> float:
    score = clamp_score(float(score))
    return max(-4.0, min(4.0, score / 3000.0 * 8.0 - 4.0))


def rank_block(score: float) -> dict:
    score = clamp_score(float(score))
    for index, (key, name, low, high) in enumerate(RANK_LADDER):
        if low <= score <= high:
            return {
                "key": key,
                "name": name,
                "min_score": low,
                "max_score": high,
                "index": index,
            }
    return {
        "key": "radiant",
        "name": "辐能",
        "min_score": 2400,
        "max_score": 3000,
        "index": len(RANK_LADDER) - 1,
    }


def score_to_rank(score: float) -> dict:
    """Full rank descriptor, including I/II/III subdivision."""
    score = clamp_score(float(score))
    block = rank_block(score)
    span = max(1, block["max_score"] - block["min_score"] + 1)
    divisions = 3 if block["key"] != "radiant" else 3
    position = int((score - block["min_score"]) / (span / divisions))
    position = max(0, min(divisions - 1, position))
    sub_label = (
        RADIANT_SUB_LABELS[position]
        if block["key"] == "radiant"
        else ["I", "II", "III"][position]
    )
    return {
        "key": block["key"],
        "name": block["name"],
        "sub": sub_label,
        "full_name": f"{block['name']} {sub_label}".strip(),
        "min_score": block["min_score"],
        "max_score": block["max_score"],
        "index": block["index"],
        "division": position,
        "threshold": block["min_score"] + int(span / divisions) * position,
    }


def rank_at_index(index: int, division: int = 0) -> dict | None:
    """Descriptor of a ladder position, used for 'next rank' lookups."""
    if index < 0 or index >= len(RANK_LADDER):
        return None
    key, name, low, high = RANK_LADDER[index]
    divisions = 3
    division = max(0, min(divisions - 1, int(division)))
    sub_label = (
        RADIANT_SUB_LABELS[division] if key == "radiant" else ["I", "II", "III"][division]
    )
    return {
        "key": key,
        "name": name,
        "sub": sub_label,
        "full_name": f"{name} {sub_label}".strip(),
        "min_score": low,
        "max_score": high,
        "index": index,
        "division": division,
        "threshold": low + int((high - low + 1) / 3) * division,
    }


def next_rank(score: float) -> dict | None:
    """The rank subdivision immediately above the current one, if any."""
    rank = score_to_rank(score)
    block = rank_block(score)
    if rank["division"] < 2:
        return rank_at_index(block["index"], rank["division"] + 1)
    if block["index"] + 1 < len(RANK_LADDER):
        return rank_at_index(block["index"] + 1, 0)
    return None


def rank_threshold(rank_key: str, division: int = 0) -> int:
    """Minimum hidden score for entering a ladder position."""
    for key, _name, low, high in RANK_LADDER:
        if key != rank_key:
            continue
        if rank_key == "radiant":
            return low + int((high - low + 1) / 3) * max(0, min(2, int(division)))
        span = high - low + 1
        return low + int(span / 3) * max(0, min(2, int(division)))
    return 0


def progress_to_next(score: float) -> dict:
    rank = score_to_rank(score)
    target = next_rank(score)
    if target is None:
        return {"next_rank": None, "progress": 1.0, "points_to_next": 0, "rank": rank}
    target_min = target["threshold"]
    current_min = rank["threshold"]
    current_span = max(1, target_min - current_min)
    progress = clamp_score((score - current_min) / current_span)
    return {
        "next_rank": target["full_name"],
        "progress": round(min(1.0, max(0.0, progress)), 4),
        "points_to_next": max(0, int(target_min - score)),
        "rank": rank,
    }


def rank_description(rank_key: str) -> str:
    descriptions = {
        "iron": "刚起步，能辨认常用词和简单句",
        "bronze": "初级，能处理简单日常表达",
        "silver": "初级进阶，基础语法较稳",
        "gold": "中级，能读简单外刊段落",
        "platinum": "中高级，能处理一般评论文章",
        "diamond": "高级，能读复杂论证",
        "ascendant": "学术与思辨表达较强",
        "immortal": "精通，接近高水平使用者",
        "radiant": "接近母语使用者",
    }
    return descriptions.get(rank_key, "")


def default_depth_for_rank(score: float) -> str:
    """Default analysis depth implied by the learner's rank (17.2)."""
    block = rank_block(score)
    if block["key"] in {"iron", "bronze"}:
        return "basic"
    if block["key"] in {"silver", "gold"}:
        return "standard"
    return "advanced"
