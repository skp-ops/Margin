"""Deterministic daily study planning and session persistence."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from workbench.core.common import utc_date as _today, utc_now as _now


class StudyPlanError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _safe_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return _today()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise StudyPlanError("学习日期必须是 YYYY-MM-DD。", 400) from exc
    return parsed.isoformat()


def _timezone_name(value: Any) -> str:
    name = str(value or "UTC").strip()[:80]
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise StudyPlanError("timezone 必须是有效的 IANA 时区。", 400) from exc
    return name


def _minutes(value: Any, *, minimum: int = 1, maximum: int = 600) -> int:
    try:
        parsed = int(round(float(value)))
    except (TypeError, ValueError) as exc:
        raise StudyPlanError("实际学习时长必须是数字。", 400) from exc
    return max(minimum, min(maximum, parsed))


def _task(
    task_id: str,
    kind: str,
    title: str,
    estimated_minutes: int,
    priority: float,
    reason: str,
    target: dict,
    action: dict,
) -> dict:
    return {
        "id": task_id,
        "kind": kind,
        "title": title,
        "estimated_minutes": max(1, int(estimated_minutes)),
        "priority": round(float(priority), 3),
        "reason": reason,
        "target": target,
        "action": action,
    }


def build_plan_tasks(
    *,
    articles: list[dict],
    progress: dict[str, dict],
    due_vocab: list[dict],
    due_vocab_total: int,
    patterns: list[dict],
    target_minutes: int,
    goal: str,
) -> list[dict]:
    """Build a small, explainable task set without reading article JSON."""
    target_minutes = max(5, min(120, int(target_minutes)))
    goal = goal if goal in {"balanced", "input", "output", "exam"} else "balanced"
    if not articles:
        return [
            _task(
                "first_article",
                "first_article",
                "开始第一篇精读",
                min(15, target_minutes),
                1.0,
                "文章库还是空的，先建立第一篇学习材料。",
                {},
                {"type": "new_analysis", "label": "开始精读", "route": "#/new"},
            )
        ]

    tasks: list[dict] = []
    used_article_ids: set[str] = set()

    if due_vocab and goal != "input":
        count = min(5, max(1, due_vocab_total))
        estimated = 3 if count <= 3 else 4
        tasks.append(
            _task(
                "vocab_due",
                "vocab_review",
                f"复习 {count} 个到期词汇",
                estimated,
                0.94,
                f"词汇本有 {due_vocab_total} 个词已到复习时间。",
                {
                    "count": count,
                    "terms": [str(item.get("term") or "") for item in due_vocab[:count]],
                },
                {
                    "type": "notebook_review",
                    "label": "开始复习",
                    "route": "#/notebook",
                },
            )
        )

    weak_candidates = []
    for article_id, record in progress.items():
        if not isinstance(record, dict):
            continue
        wrong_ids = [
            str(value)
            for value in (
                record.get("wrongExerciseIds")
                if isinstance(record.get("wrongExerciseIds"), list)
                else []
            )
            if value
        ]
        if not wrong_ids:
            continue
        article = next(
            (item for item in articles if str(item.get("id")) == str(article_id)),
            None,
        )
        if not article:
            continue
        attempts = [
            item
            for item in (
                record.get("practiceAttempts")
                if isinstance(record.get("practiceAttempts"), list)
                else []
            )
            if isinstance(item, dict)
        ]
        latest_wrong = next(
            (
                item
                for item in reversed(attempts)
                if item.get("correct") is False
            ),
            {},
        )
        weak_candidates.append(
            {
                "article": article,
                "wrong_ids": wrong_ids,
                "prompt": str(latest_wrong.get("prompt") or "最近做错的题目"),
                "count": len(wrong_ids),
            }
        )
    weak_candidates.sort(
        key=lambda item: (
            -int(item["count"]),
            str(item["article"].get("modified_at") or ""),
        )
    )

    reading_candidates = []
    for article in articles:
        article_id = str(article.get("id") or "")
        record = progress.get(article_id) if isinstance(progress.get(article_id), dict) else {}
        reading = max(0, min(100, int(record.get("reading") or 0)))
        total = int(article.get("exercise_count") or 0)
        practice = max(0, min(total, int(record.get("practice") or 0)))
        if reading >= 95 and (not total or practice >= total):
            continue
        reading_candidates.append(
            {
                "article": article,
                "reading": reading,
                "practice": practice,
                "started": bool(reading or practice or record.get("lastStudiedAt")),
            }
        )
    reading_candidates.sort(
        key=lambda item: (
            not item["started"],
            -item["reading"],
            str(item["article"].get("modified_at") or ""),
        ),
        reverse=False,
    )

    reading_choice = reading_candidates[0] if reading_candidates else None
    weak_choice = next(
        (
            item
            for item in weak_candidates
            if not reading_choice
            or str(item["article"].get("id")) != str(reading_choice["article"].get("id"))
        ),
        weak_candidates[0] if weak_candidates else None,
    )

    if goal in {"output", "exam"} and weak_choice:
        reading_choice = None

    if reading_choice:
        article = reading_choice["article"]
        article_id = str(article.get("id") or "")
        reading = reading_choice["reading"]
        used_article_ids.add(article_id)
        tasks.append(
            _task(
                "continue_reading",
                "reading",
                f"继续阅读《{article.get('title') or '精读文章'}》",
                10,
                0.86 if goal == "input" else 0.78,
                (
                    f"当前正文进度 {reading}%，尚未完成精读。"
                    if reading
                    else "这是一篇尚未开始的精读文章。"
                ),
                {
                    "article_id": article_id,
                    "title": article.get("title") or "",
                    "exercise_count": int(article.get("exercise_count") or 0),
                },
                {
                    "type": "open_article",
                    "label": "继续精读",
                    "route": f"#/study/{article_id}",
                },
            )
        )

    if weak_choice:
        article = weak_choice["article"]
        article_id = str(article.get("id") or "")
        if article_id not in used_article_ids or not tasks:
            used_article_ids.add(article_id)
            tasks.append(
                _task(
                    "weak_practice",
                    "weak_practice",
                    f"重做 {min(2, weak_choice['count'])} 道薄弱练习",
                    min(6, 3 + max(1, weak_choice["count"])),
                    0.9,
                    weak_choice["prompt"],
                    {
                        "article_id": article_id,
                        "exercise_ids": weak_choice["wrong_ids"][:2],
                        "count": min(2, weak_choice["count"]),
                    },
                    {
                        "type": "open_article",
                        "label": "开始重做",
                        "route": f"#/study/{article_id}",
                        "tab": "practice",
                    },
                )
            )

    available_patterns = [
        item
        for item in patterns
        if isinstance(item, dict) and not item.get("mastered")
    ]
    if available_patterns and goal != "exam":
        pattern = available_patterns[0]
        tasks.append(
            _task(
                "pattern_output",
                "pattern_production",
                "用收藏句型写一句自己的话",
                3,
                0.67,
                "通过主动产出巩固已收藏的句式。",
                {
                    "pattern_id": str(pattern.get("id") or ""),
                    "pattern": str(pattern.get("pattern") or ""),
                },
                {
                    "type": "open_patterns",
                    "label": "开始仿写",
                    "route": "#/patterns",
                },
            )
        )

    if not tasks:
        article = articles[0]
        article_id = str(article.get("id") or "")
        tasks.append(
            _task(
                "refresh_article",
                "reading",
                f"回看《{article.get('title') or '精读文章'}》",
                min(6, target_minutes),
                0.55,
                "今天没有到期复习或薄弱题，做一次低成本回看保持连续学习。",
                {"article_id": article_id, "title": article.get("title") or ""},
                {
                    "type": "open_article",
                    "label": "再看一眼",
                    "route": f"#/study/{article_id}",
                },
            )
        )

    tasks.sort(key=lambda item: (-float(item["priority"]), item["id"]))
    selected = []
    total = 0
    for task in tasks:
        if selected and total + task["estimated_minutes"] > target_minutes + 3:
            continue
        selected.append(task)
        total += task["estimated_minutes"]
    if selected and total < target_minutes:
        capacity = {
            "reading": 20,
            "weak_practice": 10,
            "pattern_production": 6,
            "vocab_review": 8,
        }
        priority = ["reading", "weak_practice", "pattern_production", "vocab_review"]
        remaining = target_minutes - total
        for kind in priority:
            for task in selected:
                if task["kind"] != kind or remaining <= 0:
                    continue
                available = max(
                    0,
                    capacity.get(kind, task["estimated_minutes"])
                    - int(task["estimated_minutes"]),
                )
                extra = min(available, remaining)
                task["estimated_minutes"] += extra
                remaining -= extra
    return selected


class TodayPlanManager:
    """Persist one idempotent plan session per local learning day."""

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / "learning" / "workbench.db"
        self._lock = threading.RLock()
        self._initialized = False

    def _ensure(self) -> None:
        if self._initialized:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # ``with sqlite3.connect(...)`` only manages the transaction, so the
            # handle must be closed explicitly before the file can be renamed
            # or deleted on Windows.
            with closing(sqlite3.connect(self.path, timeout=15)) as db:
                db.execute("PRAGMA busy_timeout = 15000")
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS plan_preferences (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        daily_minutes INTEGER NOT NULL DEFAULT 20,
                        goal TEXT NOT NULL DEFAULT 'balanced',
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS plan_sessions (
                        session_id TEXT PRIMARY KEY,
                        local_date TEXT NOT NULL UNIQUE,
                        timezone TEXT NOT NULL,
                        status TEXT NOT NULL,
                        target_minutes INTEGER NOT NULL,
                        goal TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        started_at TEXT NOT NULL DEFAULT '',
                        completed_at TEXT NOT NULL DEFAULT '',
                        actual_minutes INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS plan_tasks (
                        session_id TEXT NOT NULL,
                        task_id TEXT NOT NULL,
                        position INTEGER NOT NULL,
                        kind TEXT NOT NULL,
                        estimated_minutes INTEGER NOT NULL,
                        priority REAL NOT NULL,
                        payload_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        actual_minutes INTEGER NOT NULL DEFAULT 0,
                        completed_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (session_id, task_id),
                        FOREIGN KEY (session_id) REFERENCES plan_sessions(session_id)
                            ON DELETE CASCADE
                    );
                    """
                )
        except sqlite3.Error as exc:
            raise StudyPlanError("无法初始化今日计划数据库。", 500) from exc
        self._initialized = True

    def _connection(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 15000")
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @contextmanager
    def _database(self):
        """Yield a connection that commits on success and is always closed."""
        db = self._connection()
        try:
            with db:
                yield db
        finally:
            db.close()

    def preferences(self) -> dict:
        with self._lock:
            self._ensure()
            with self._database() as db:
                row = db.execute(
                    "SELECT * FROM plan_preferences WHERE id = 1"
                ).fetchone()
                if not row:
                    now = _now()
                    db.execute(
                        """
                        INSERT INTO plan_preferences(id, daily_minutes, goal, updated_at)
                        VALUES (1, 20, 'balanced', ?)
                        """,
                        (now,),
                    )
                    return {
                        "daily_minutes": 20,
                        "goal": "balanced",
                        "updated_at": now,
                    }
                return {
                    "daily_minutes": int(row["daily_minutes"]),
                    "goal": str(row["goal"]),
                    "updated_at": row["updated_at"],
                }

    def update_preferences(self, payload: dict) -> dict:
        current = self.preferences()
        try:
            daily_minutes = int(
                payload.get("daily_minutes", current["daily_minutes"])
            )
        except (TypeError, ValueError) as exc:
            raise StudyPlanError("每日学习时长必须是整数分钟。", 400) from exc
        daily_minutes = max(5, min(120, daily_minutes))
        goal = str(payload.get("goal") or current["goal"])
        if goal not in {"balanced", "input", "output", "exam"}:
            raise StudyPlanError("学习目标必须是 balanced、input、output 或 exam。", 400)
        now = _now()
        with self._lock:
            self._ensure()
            with self._database() as db:
                db.execute(
                    """
                    INSERT INTO plan_preferences(id, daily_minutes, goal, updated_at)
                    VALUES (1, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        daily_minutes = excluded.daily_minutes,
                        goal = excluded.goal,
                        updated_at = excluded.updated_at
                    """,
                    (daily_minutes, goal, now),
                )
        return {
            "daily_minutes": daily_minutes,
            "goal": goal,
            "updated_at": now,
        }

    @staticmethod
    def session_id(local_date: str) -> str:
        return "plan_" + local_date.replace("-", "")

    def _load_view(self, db: sqlite3.Connection, session_id: str) -> dict | None:
        session = db.execute(
            "SELECT * FROM plan_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if not session:
            return None
        rows = db.execute(
            "SELECT * FROM plan_tasks WHERE session_id = ? ORDER BY position",
            (session_id,),
        ).fetchall()
        tasks = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            tasks.append(
                {
                    **payload,
                    "status": row["status"],
                    "actual_minutes": int(row["actual_minutes"]),
                    "completed_at": row["completed_at"],
                }
            )
        completed = sum(1 for task in tasks if task["status"] == "completed")
        total = len(tasks)
        estimated = sum(int(task.get("estimated_minutes") or 0) for task in tasks)
        target = int(session["target_minutes"])
        actual = int(session["actual_minutes"])
        deviation = (
            round((actual - target) / max(1, target), 3)
            if session["status"] == "completed"
            else 0.0
        )
        suggestion = ""
        if session["status"] == "completed" and abs(deviation) > 0.2:
            adjusted = max(5, min(120, int(round(actual / 5) * 5)))
            suggestion = (
                f"本次实际 {actual} 分钟，与目标偏差较大。"
                f"可把明日目标调整为 {adjusted} 分钟。"
            )
        return {
            "session_id": session["session_id"],
            "local_date": session["local_date"],
            "timezone": session["timezone"],
            "status": session["status"],
            "target_minutes": target,
            "estimated_minutes": estimated,
            "actual_minutes": actual,
            "goal": session["goal"],
            "created_at": session["created_at"],
            "updated_at": session["updated_at"],
            "started_at": session["started_at"],
            "completed_at": session["completed_at"],
            "tasks": tasks,
            "completed_tasks": completed,
            "task_count": total,
            "completion_rate": round(completed / total, 4) if total else 0.0,
            "session_deviation": deviation,
            "adjustment_suggestion": suggestion,
        }

    def today(self, local_date: Any = None) -> dict | None:
        day = _safe_date(local_date)
        with self._lock:
            self._ensure()
            with self._database() as db:
                return self._load_view(db, self.session_id(day))

    def ensure_day(
        self,
        *,
        local_date: Any,
        timezone_name: Any,
        tasks: list[dict],
        target_minutes: int,
        goal: str,
        replace: bool = False,
    ) -> dict:
        day = _safe_date(local_date)
        tz_name = _timezone_name(timezone_name)
        session_id = self.session_id(day)
        now = _now()
        with self._lock:
            self._ensure()
            with self._database() as db:
                if replace:
                    db.execute("DELETE FROM plan_sessions WHERE session_id = ?", (session_id,))
                existing = db.execute(
                    "SELECT session_id FROM plan_sessions WHERE local_date = ?",
                    (day,),
                ).fetchone()
                if existing:
                    return self._load_view(db, existing["session_id"])
                if not tasks:
                    tasks = build_plan_tasks(
                        articles=[],
                        progress={},
                        due_vocab=[],
                        due_vocab_total=0,
                        patterns=[],
                        target_minutes=target_minutes,
                        goal=goal,
                    )
                db.execute(
                    """
                    INSERT INTO plan_sessions(
                        session_id, local_date, timezone, status, target_minutes,
                        goal, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)
                    """,
                    (session_id, day, tz_name, target_minutes, goal, now, now),
                )
                for position, task in enumerate(tasks):
                    task_payload = dict(task)
                    db.execute(
                        """
                        INSERT INTO plan_tasks(
                            session_id, task_id, position, kind,
                            estimated_minutes, priority, payload_json,
                            status, actual_minutes, completed_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, '')
                        """,
                        (
                            session_id,
                            str(task_payload["id"]),
                            position,
                            str(task_payload["kind"]),
                            int(task_payload["estimated_minutes"]),
                            float(task_payload["priority"]),
                            json.dumps(task_payload, ensure_ascii=False, separators=(",", ":")),
                        ),
                    )
                return self._load_view(db, session_id)

    def _session(self, session_id: Any) -> str:
        value = str(session_id or "").strip()
        if not value.startswith("plan_") or "/" in value or len(value) > 40:
            raise StudyPlanError("计划会话 ID 无效。", 400)
        return value

    def start(self, session_id: Any) -> dict:
        sid = self._session(session_id)
        now = _now()
        with self._lock:
            self._ensure()
            with self._database() as db:
                session = db.execute(
                    "SELECT status, started_at FROM plan_sessions WHERE session_id = ?",
                    (sid,),
                ).fetchone()
                if not session:
                    raise StudyPlanError("没有找到今日计划。", 404)
                if session["status"] == "pending":
                    db.execute(
                        """
                        UPDATE plan_sessions
                        SET status = 'active', started_at = ?, updated_at = ?
                        WHERE session_id = ?
                        """,
                        (now, now, sid),
                    )
                return self._load_view(db, sid) or {}

    def complete_task(
        self,
        session_id: Any,
        task_id: Any,
        *,
        actual_minutes: Any,
    ) -> tuple[dict, bool]:
        sid = self._session(session_id)
        tid = str(task_id or "").strip()
        if not tid or "/" in tid or len(tid) > 80:
            raise StudyPlanError("计划任务 ID 无效。", 400)
        minutes = _minutes(actual_minutes)
        now = _now()
        with self._lock:
            self._ensure()
            with self._database() as db:
                session = db.execute(
                    "SELECT status FROM plan_sessions WHERE session_id = ?",
                    (sid,),
                ).fetchone()
                if not session:
                    raise StudyPlanError("没有找到今日计划。", 404)
                task = db.execute(
                    "SELECT status FROM plan_tasks WHERE session_id = ? AND task_id = ?",
                    (sid, tid),
                ).fetchone()
                if not task:
                    raise StudyPlanError("没有找到这个计划任务。", 404)
                if task["status"] == "completed":
                    return self._load_view(db, sid) or {}, True
                db.execute(
                    """
                    UPDATE plan_tasks
                    SET status = 'completed', actual_minutes = ?, completed_at = ?
                    WHERE session_id = ? AND task_id = ?
                    """,
                    (minutes, now, sid, tid),
                )
                remaining = db.execute(
                    """
                    SELECT COUNT(*) FROM plan_tasks
                    WHERE session_id = ? AND status != 'completed'
                    """,
                    (sid,),
                ).fetchone()[0]
                if int(remaining) == 0:
                    db.execute(
                        """
                        UPDATE plan_sessions
                        SET status = 'completed',
                            started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                            completed_at = ?,
                            updated_at = ?,
                            actual_minutes = (
                                SELECT COALESCE(SUM(actual_minutes), 0)
                                FROM plan_tasks WHERE session_id = ?
                            )
                        WHERE session_id = ?
                        """,
                        (now, now, now, sid, sid),
                    )
                else:
                    db.execute(
                        """
                        UPDATE plan_sessions
                        SET status = CASE WHEN status = 'pending' THEN 'active' ELSE status END,
                            started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                            updated_at = ?,
                            actual_minutes = (
                                SELECT COALESCE(SUM(actual_minutes), 0)
                                FROM plan_tasks WHERE session_id = ?
                            )
                        WHERE session_id = ?
                        """,
                        (now, now, sid, sid),
                    )
                return self._load_view(db, sid) or {}, False

    def complete_session(
        self,
        session_id: Any,
        *,
        actual_minutes: Any,
    ) -> tuple[dict, bool]:
        sid = self._session(session_id)
        minutes = _minutes(actual_minutes)
        now = _now()
        with self._lock:
            self._ensure()
            with self._database() as db:
                session = db.execute(
                    "SELECT status FROM plan_sessions WHERE session_id = ?",
                    (sid,),
                ).fetchone()
                if not session:
                    raise StudyPlanError("没有找到今日计划。", 404)
                if session["status"] == "completed":
                    return self._load_view(db, sid) or {}, True
                db.execute(
                    """
                    UPDATE plan_tasks
                    SET status = 'skipped'
                    WHERE session_id = ? AND status != 'completed'
                    """,
                    (sid,),
                )
                db.execute(
                    """
                    UPDATE plan_sessions
                    SET status = 'completed',
                        started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                        completed_at = ?, updated_at = ?, actual_minutes = ?
                    WHERE session_id = ?
                    """,
                    (now, now, now, minutes, sid),
                )
                return self._load_view(db, sid) or {}, False
