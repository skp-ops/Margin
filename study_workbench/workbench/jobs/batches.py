"""Persisted sequential article batches built on the local analysis queue."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

from workbench.core.common import utc_now as _now
from workbench.llm.client import ModelError, normalize_model_chain, public_api_config
from workbench.core.persistence import atomic_write_json, recover_json_file
from workbench.llm.prompts import (
    DEFAULT_EXERCISE_LEVEL,
    normalize_analysis_depth,
    normalize_exercise_count,
    normalize_exercise_level,
)


class BatchManager:
    """Create and monitor batches without persisting API keys or raw text by default."""

    def __init__(self, jobs: Any, batch_dir: Path):
        self.jobs = jobs
        self.batch_dir = Path(batch_dir).resolve()
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._batches: dict[str, dict] = {}
        self._load()

    def _path(self, batch_id: str) -> Path:
        return self.batch_dir / f"{batch_id}.json"

    def _load(self) -> None:
        for path in sorted(self.batch_dir.glob("*.json")):
            data, _diagnostic = recover_json_file(
                path,
                {},
                lambda value: isinstance(value, dict),
            )
            if not isinstance(data, dict) or not data.get("id"):
                continue
            for child in data.get("children", []):
                if not isinstance(child, dict):
                    continue
                if child.get("status") in {"queued", "running", "needs_review"}:
                    child.update(
                        {
                            "status": "interrupted",
                            "error": "本地服务重启；批次任务需要重新提交或使用已保存的原始输入重试。",
                        }
                    )
            self._batches[str(data["id"])] = data
            self._refresh_locked(data)

    def _persist(self, batch: dict) -> None:
        atomic_write_json(self._path(batch["id"]), batch)

    def _child_from_job(self, child: dict, job: dict | None) -> bool:
        if not job:
            return False
        before = dict(child)
        child.update(
            {
                "status": job.get("status", child.get("status", "")),
                "stage": job.get("stage", ""),
                "progress": job.get("progress", 0),
                "model": job.get("model", child.get("model", "")),
                "model_attempts": job.get("model_attempts", []),
                "attempt_count": job.get("attempt_count", 0),
                "usage": job.get("usage", {}),
                "calls": job.get("calls", 0),
                "estimated_cost": job.get("estimated_cost", 0),
                "currency": job.get("currency", child.get("currency", "USD")),
                "article_id": (job.get("article") or {}).get("id", child.get("article_id", "")),
                "error": job.get("error", ""),
                "repair_fields": job.get("repair_fields", []),
            }
        )
        return before != child

    def _refresh_locked(self, batch: dict) -> bool:
        changed = False
        for child in batch.get("children", []):
            job = self.jobs.get(str(child.get("job_id") or ""))
            changed = self._child_from_job(child, job) or changed
        statuses = [child.get("status") for child in batch.get("children", [])]
        success = statuses.count("completed")
        failed = statuses.count("failed")
        canceled = statuses.count("canceled")
        interrupted = statuses.count("interrupted")
        running = statuses.count("running")
        queued = statuses.count("queued")
        review = statuses.count("needs_review")
        terminal_count = success + failed + canceled + interrupted
        total = len(statuses)
        if total and terminal_count == total:
            if success == total:
                status = "completed"
            elif success:
                status = "partial"
            elif interrupted == total:
                status = "interrupted"
            elif canceled + interrupted == total:
                status = "canceled"
            else:
                status = "failed"
        elif batch.get("paused"):
            status = "paused"
        elif review:
            status = "needs_review"
        elif running:
            status = "running"
        else:
            status = "queued"
        new_summary = {
            "total": total,
            "completed": success,
            "failed": failed,
            "canceled": canceled,
            "interrupted": interrupted,
            "active": running + queued + review,
            "terminal": terminal_count,
        }
        if batch.get("status") != status or batch.get("summary") != new_summary:
            batch["status"] = status
            batch["summary"] = new_summary
            batch["updated_at"] = _now()
            changed = True
        return changed

    def create(
        self,
        *,
        articles: list[dict],
        api_chain: Any,
        options: dict | None = None,
        library: Any,
        save_raw_input: bool = False,
    ) -> dict:
        if not articles:
            raise ModelError("批量任务至少需要一篇文章。", 400, kind="config")
        if len(articles) > 50:
            raise ModelError("单个批次最多支持 50 篇文章。", 400, kind="config")
        options = options if isinstance(options, dict) else {}
        fallback_limit = int(options.get("fallback_limit") or 2)
        max_attempts = int(options.get("max_attempts") or 3)
        batch_id = uuid.uuid4().hex[:12]
        default_chain = normalize_model_chain(
            api_chain,
            fallback_limit=fallback_limit,
            max_attempts=max_attempts,
        )
        normalized_articles = []
        for index, raw in enumerate(articles):
            if not isinstance(raw, dict):
                continue
            text = str(raw.get("text") or "").strip()
            if len(text) < 120:
                raise ModelError(
                    f"第 {index + 1} 篇文章内容太短，至少需要 120 个字符。",
                    400,
                    kind="config",
                )
            raw_count = raw.get("exercise_count")
            if raw_count is None:
                raw_count = options.get("exercise_count")
            raw_level = raw.get("exercise_level")
            if raw_level is None:
                raw_level = options.get("exercise_level")
            raw_presets = raw.get("focus_presets")
            if not isinstance(raw_presets, list):
                raw_presets = options.get("focus_presets")
            normalized_articles.append(
                {
                    "index": index,
                    "text": text,
                    "title_hint": str(raw.get("title_hint") or "").strip(),
                    "source_hint": str(raw.get("source_hint") or "").strip(),
                    "focus": str(raw.get("focus") or options.get("focus") or "").strip(),
                    "analysis_depth": normalize_analysis_depth(
                        raw.get("analysis_depth") or options.get("analysis_depth")
                    ),
                    "exercise_count": (
                        normalize_exercise_count(raw_count, article_text=text)
                        if raw_count is not None
                        else None
                    ),
                    "exercise_level": normalize_exercise_level(
                        raw_level if raw_level is not None else DEFAULT_EXERCISE_LEVEL
                    ),
                    "focus_presets": raw_presets,
                    "api_config": (
                        raw.get("api")
                        if isinstance(raw.get("api"), (list, dict))
                        else default_chain
                    ),
                }
            )
        if not normalized_articles:
            raise ModelError("批次中没有有效的文章输入。", 400, kind="config")
        batch = {
            "id": batch_id,
            "status": "queued",
            "created_at": _now(),
            "updated_at": _now(),
            "paused": False,
            "save_raw_input": bool(save_raw_input),
            "fallback_limit": fallback_limit,
            "max_attempts": max_attempts,
            "summary": {},
            "children": [],
        }
        for article in normalized_articles:
            try:
                chain = normalize_model_chain(
                    article["api_config"],
                    fallback_limit=fallback_limit,
                    max_attempts=max_attempts,
                )
                job = self.jobs.submit(
                    article_text=article["text"],
                    title_hint=article["title_hint"]
                    or Path(str(article.get("source_hint") or "")).stem
                    or f"批次文章 {article['index'] + 1}",
                    source_hint=article["source_hint"],
                    focus=article["focus"],
                    analysis_depth=article["analysis_depth"],
                    exercise_count=article["exercise_count"],
                    exercise_level=article["exercise_level"],
                    focus_presets=article["focus_presets"],
                    api_config=chain,
                    library=library,
                    fallback_limit=fallback_limit,
                    max_attempts=max_attempts,
                    batch_id=batch_id,
                    save_raw_input=save_raw_input,
                )
                child = {
                    "id": uuid.uuid4().hex[:10],
                    "title_hint": article["title_hint"] or f"批次文章 {article['index'] + 1}",
                    "source_hint": article["source_hint"],
                    "focus": article["focus"],
                    "analysis_depth": article["analysis_depth"],
                    "exercise_count": article["exercise_count"],
                    "exercise_level": article["exercise_level"],
                    "focus_presets": article["focus_presets"],
                    "model_chain": [public_api_config(item) for item in chain],
                    "job_id": job["id"],
                    "status": job["status"],
                    "stage": job["stage"],
                    "progress": job["progress"],
                    "model": job["model"],
                    "attempt_count": 0,
                    "usage": {},
                    "calls": 0,
                    "estimated_cost": 0.0,
                    "currency": chain[0]["currency"],
                    "article_id": "",
                    "error": "",
                    "repair_fields": [],
                }
                if save_raw_input:
                    child["raw_text"] = article["text"]
                batch["children"].append(child)
            except ModelError as exc:
                batch["children"].append(
                    {
                        "id": uuid.uuid4().hex[:10],
                        "title_hint": article["title_hint"] or f"批次文章 {article['index'] + 1}",
                        "source_hint": article["source_hint"],
                        "focus": article["focus"],
                        "exercise_count": article["exercise_count"],
                        "exercise_level": article["exercise_level"],
                        "focus_presets": article["focus_presets"],
                        "model_chain": [],
                        "job_id": "",
                        "status": "failed",
                        "stage": "提交失败",
                        "progress": 100,
                        "model": "",
                        "attempt_count": 0,
                        "usage": {},
                        "calls": 0,
                        "estimated_cost": 0.0,
                        "currency": "USD",
                        "article_id": "",
                        "error": str(exc),
                        "repair_fields": [],
                    }
                )
        with self._lock:
            self._refresh_locked(batch)
            self._batches[batch_id] = batch
            self._persist(batch)
            self._prune_locked()
        return self._public(batch)

    @staticmethod
    def _public(batch: dict) -> dict:
        return json.loads(json.dumps(batch, ensure_ascii=False))

    def list(self) -> list[dict]:
        with self._lock:
            changed = []
            for batch in self._batches.values():
                if self._refresh_locked(batch):
                    self._persist(batch)
                    changed.append(batch["id"])
            rows = [self._public(batch) for batch in self._batches.values()]
        return sorted(rows, key=lambda item: item.get("created_at", ""), reverse=True)

    def get(self, batch_id: str) -> dict:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                raise ModelError("没有找到这个批次。", 404, kind="config")
            if self._refresh_locked(batch):
                self._persist(batch)
            return self._public(batch)

    def pause(self, batch_id: str) -> dict:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                raise ModelError("没有找到这个批次。", 404, kind="config")
            batch["paused"] = True
            batch["updated_at"] = _now()
            self.jobs.pause()
            self._refresh_locked(batch)
            self._persist(batch)
            return self._public(batch)

    def resume(self, batch_id: str) -> dict:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                raise ModelError("没有找到这个批次。", 404, kind="config")
            batch["paused"] = False
            batch["updated_at"] = _now()
            self.jobs.resume()
            self._refresh_locked(batch)
            self._persist(batch)
            return self._public(batch)

    def cancel_unstarted(self, batch_id: str) -> dict:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                raise ModelError("没有找到这个批次。", 404, kind="config")
            self.jobs.cancel_queued(batch_id=batch_id)
            batch["paused"] = False
            self.jobs.resume()
            self._refresh_locked(batch)
            self._persist(batch)
            return self._public(batch)

    def clear_finished(self) -> int:
        """Remove every batch whose children all reached a terminal state."""
        finished_statuses = {"completed", "failed", "partial", "canceled", "interrupted"}
        with self._lock:
            removed = 0
            for batch_id, batch in list(self._batches.items()):
                if self._refresh_locked(batch):
                    self._persist(batch)
                if batch.get("status") not in finished_statuses:
                    continue
                self._batches.pop(batch_id, None)
                try:
                    self._path(batch_id).unlink(missing_ok=True)
                except OSError:
                    pass
                removed += 1
            return removed

    def retry_child(
        self,
        batch_id: str,
        child_id: str,
        *,
        api_chain: Any | None = None,
        library: Any | None = None,
    ) -> dict:
        with self._lock:
            batch = self._batches.get(batch_id)
            if not batch:
                raise ModelError("没有找到这个批次。", 404, kind="config")
            child = next(
                (item for item in batch.get("children", []) if item.get("id") == child_id),
                None,
            )
            if not child:
                raise ModelError("没有找到这个批次子任务。", 404, kind="config")
            job_id = str(child.get("job_id") or "")
            raw_text = str(child.get("raw_text") or "")
            fallback_limit = int(batch.get("fallback_limit") or 2)
            max_attempts = int(batch.get("max_attempts") or 3)
        job = None
        if job_id:
            try:
                job = self.jobs.retry(
                    job_id,
                    api_config=api_chain,
                    batch_id=batch_id,
                    library=library,
                )
            except ModelError:
                job = None
        if job is None:
            if not raw_text or not api_chain or library is None:
                raise ModelError(
                    "该子任务没有可复用的原始输入或模型密钥。若需要服务重启后恢复，请在提交批次时开启“保存原始输入”。",
                    409,
                    kind="config",
                )
            child_count = child.get("exercise_count")
            exercise_count = int(child_count) if child_count is not None else None
            child_presets = child.get("focus_presets")
            job = self.jobs.submit(
                article_text=raw_text,
                title_hint=str(child.get("title_hint") or ""),
                source_hint=str(child.get("source_hint") or ""),
                focus=str(child.get("focus") or ""),
                analysis_depth=str(child.get("analysis_depth") or "standard"),
                exercise_count=exercise_count,
                exercise_level=str(child.get("exercise_level") or "medium"),
                focus_presets=child_presets if isinstance(child_presets, list) else None,
                api_config=api_chain,
                library=library,
                fallback_limit=fallback_limit,
                max_attempts=max_attempts,
                batch_id=batch_id,
                save_raw_input=True,
            )
        with self._lock:
            child["job_id"] = job["id"]
            child["status"] = job["status"]
            child["error"] = ""
            self._refresh_locked(batch)
            self._persist(batch)
            return self._public(batch)

    def _prune_locked(self) -> None:
        terminal = [
            batch
            for batch in self._batches.values()
            if batch.get("status") in {"completed", "partial", "failed", "canceled", "interrupted"}
        ]
        terminal.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
        for stale in terminal[100:]:
            self._batches.pop(stale["id"], None)
