"""Background analysis queue with model chains, review, and local persistence."""

from __future__ import annotations

import queue
import shutil
import threading
import traceback
import uuid
from pathlib import Path
from typing import Any

from workbench.core.common import empty_usage as _empty_usage
from workbench.core.common import list_value as _as_list, utc_now as _now
from workbench.llm.client import (
    ModelError,
    analyze_article,
    normalize_model_chain,
    public_api_config,
)
from workbench.core.persistence import UsageLedger, atomic_write_json, recover_json_file
from workbench.jobs.checkpoints import SegmentCheckpoints, cleanup_expired, has_plan
from workbench.llm.analyze import AnalysisCancelled
from workbench.llm.focus import normalize_focus_presets
from workbench.llm.prompts import (
    DEFAULT_EXERCISE_LEVEL,
    PROMPT_VERSION,
    normalize_exercise_level,
)


# Job id prefix used by the retired capability-assessment question generation.
LEGACY_EXAM_JOB_PREFIX = "exam-"


class AnalysisJobManager:
    """Run analyses sequentially while exposing safe, serializable status."""

    def __init__(
        self,
        keep_finished: int = 60,
        notify_callback: Any = None,
        persist_path: Path | None = None,
        usage_ledger: UsageLedger | None = None,
        checkpoints_root: Path | None = None,
    ):
        self._jobs: dict[str, dict] = {}
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.RLock()
        self._keep_finished = max(5, int(keep_finished))
        self._notify_callback = notify_callback
        self._persist_path = Path(persist_path).resolve() if persist_path else None
        self._usage_ledger = usage_ledger
        self._checkpoints_root = (
            Path(checkpoints_root).resolve() if checkpoints_root else None
        )
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._load_persisted()
        self._cleanup_checkpoints_locked()
        self._worker = threading.Thread(
            target=self._work_loop,
            name="periodical-analysis-worker",
            daemon=True,
        )
        self._worker.start()

    def _load_persisted(self) -> None:
        if not self._persist_path:
            return
        stored, _diagnostic = recover_json_file(
            self._persist_path,
            {"version": 1, "jobs": []},
            lambda value: isinstance(value, dict)
            and isinstance(value.get("jobs", []), list),
        )
        rows = stored.get("jobs") if isinstance(stored, dict) else stored
        if not isinstance(rows, list):
            return
        for raw in rows:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            if str(raw.get("id")).startswith(LEGACY_EXAM_JOB_PREFIX):
                # Retired capability-assessment generation jobs. The frontend no
                # longer filters them, so drop them here instead of surfacing
                # them as single-article analysis jobs after the upgrade.
                continue
            job = dict(raw)
            if job.get("saved_input"):
                job["_article_text"] = str(job.get("saved_input") or "")
            job["raw_input_saved"] = bool(job.get("saved_input"))
            job["_save_raw_input"] = bool(job.get("saved_input"))
            job.pop("saved_input", None)
            if job.get("status") in {"queued", "running", "needs_review", "saving"}:
                job.update(
                    {
                        "status": "interrupted",
                        "stage": "本地服务重启，任务已中断",
                        "progress": 100,
                        "completed_at": _now(),
                        "error": "服务重启前任务未完成。原始输入未开启落盘时，请重新提交该文章。",
                    }
                )
            self._jobs[str(job["id"])] = job

    def _persist_locked(self) -> None:
        if not self._persist_path:
            return
        rows = []
        for job in self._jobs.values():
            row = {key: value for key, value in job.items() if not key.startswith("_")}
            row["model_attempts"] = [
                {
                    key: value
                    for key, value in attempt.items()
                    if key not in {"raw_response", "details"}
                }
                for attempt in _as_list(row.get("model_attempts"))
                if isinstance(attempt, dict)
            ]
            row["model_chain"] = [
                {
                    key: value
                    for key, value in model.items()
                    if key not in {"api_key", "ca_file"}
                }
                for model in _as_list(row.get("model_chain"))
                if isinstance(model, dict)
            ]
            if job.get("_save_raw_input") and job.get("_article_text"):
                row["saved_input"] = job["_article_text"]
                row["raw_input_saved"] = True
            else:
                row.pop("saved_input", None)
                row["raw_input_saved"] = False
            rows.append(row)
        atomic_write_json(self._persist_path, {"version": 1, "jobs": rows})

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(changes)
                self._persist_locked()

    @staticmethod
    def _public(job: dict, *, include_details: bool = False) -> dict:
        public = {key: value for key, value in job.items() if not key.startswith("_")}
        public.pop("saved_input", None)
        public["model_attempts"] = [
            {
                key: value
                for key, value in attempt.items()
                if key not in {"raw_response", "details"}
            }
            for attempt in _as_list(public.get("model_attempts"))
            if isinstance(attempt, dict)
        ]
        details = str(public.get("details") or "")
        if include_details:
            public["details"] = details
            public["has_details"] = bool(details)
        else:
            public.pop("details", None)
            public["has_details"] = bool(details)
        return public

    def submit(
        self,
        *,
        article_text: str,
        title_hint: str,
        source_hint: str,
        focus: str,
        exercise_count: int | None = None,
        exercise_level: str = DEFAULT_EXERCISE_LEVEL,
        focus_presets: list[str] | None = None,
        analysis_depth: str = "standard",
        learner_description: str = "",
        api_config: Any,
        library: Any,
        fallback_limit: int = 2,
        max_attempts: int = 3,
        batch_id: str = "",
        save_raw_input: bool = False,
        resume_from: str | None = None,
        max_parallel_segments: int = 1,
    ) -> dict:
        chain = normalize_model_chain(
            api_config,
            fallback_limit=fallback_limit,
            max_attempts=max_attempts,
        )
        public_chain = [public_api_config(config) for config in chain]
        # Resume: `resume_from` accepts either a checkpoint directory (retry
        # path) or the original job id (frontend path). The original text and
        # the "save raw input" flag are restored from the checkpoint plan, so
        # a resume request may arrive with an empty article body.
        if resume_from:
            raw = str(resume_from)
            resume_dir = (
                Path(raw).resolve()
                if Path(raw).is_absolute()
                else self._checkpoint_dir(raw)
            )
            checkpoints = SegmentCheckpoints(resume_dir)
            stored = checkpoints.load_plan() if checkpoints.enabled else None
            if not stored:
                raise ModelError(
                    "没有找到该任务的断点文件，无法从断点继续解析。",
                    409,
                    kind="config",
                )
            blocks = stored.get("blocks")
            restored_text = (
                "\n\n".join(str(block) for block in blocks if str(block).strip())
                if isinstance(blocks, list)
                else ""
            )
            if not restored_text.strip():
                raise ModelError(
                    "断点文件里没有可复用的原文，请重新提交这篇文章。",
                    409,
                    kind="config",
                )
            article_text = restored_text
            save_raw_input = True
            resume_from = str(resume_dir)
        level = normalize_exercise_level(exercise_level)
        focus_ids, focus_warnings = normalize_focus_presets(focus_presets)
        job_id = uuid.uuid4().hex[:16]
        job = {
            "id": job_id,
            "batch_id": batch_id,
            "status": "queued",
            "stage": "等待后台解析",
            "progress": 2,
            "title_hint": title_hint or "待命名精读",
            "analysis_depth": analysis_depth or "standard",
            "exercise_level": level,
            "focus_presets": focus_ids,
            "analysis_mode": "",
            "segment_plan": None,
            "segment_progress": None,
            "segment_states": [],
            "model": chain[0]["model"],
            "model_chain": public_chain,
            "model_attempts": [],
            "attempt_count": 0,
            "usage": _empty_usage(),
            "calls": 0,
            "estimated_cost": 0.0,
            "cost_by_currency": {},
            "currency": chain[0]["currency"],
            "fallback_limit": min(fallback_limit, max(0, len(chain) - 1)),
            "max_attempts": max_attempts,
            "created_at": _now(),
            "started_at": "",
            "completed_at": "",
            "article": None,
            "warnings": list(focus_warnings),
            "error": "",
            "details": "",
            "repair_fields": [],
            "repair_diffs": [],
            "repairs": [],
            "review_status": "",
            "raw_input_saved": bool(save_raw_input),
            "_article_text": article_text,
            "_source_hint": source_hint,
            "_focus": focus,
            "_exercise_count": exercise_count,
            "_exercise_level": level,
            "_focus_presets": focus_ids,
            "_focus_preset_warnings": focus_warnings,
            "_learner_description": learner_description,
            "_api_configs": chain,
            "_library": library,
            "_save_raw_input": bool(save_raw_input),
            "_resume_from": str(resume_from) if resume_from else "",
            "_max_parallel_segments": max(1, min(3, int(max_parallel_segments or 1))),
        }
        with self._lock:
            self._jobs[job_id] = job
            self._prune_locked()
            self._persist_locked()
        self._queue.put(job_id)
        return self._public(job)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._public(job, include_details=True) if job else None

    def list(self) -> list[dict]:
        with self._lock:
            jobs = [self._public(job, include_details=False) for job in self._jobs.values()]
        return sorted(jobs, key=lambda item: item.get("created_at", ""), reverse=True)

    def clear_finished(self) -> int:
        with self._lock:
            removable = [
                job_id
                for job_id, job in self._jobs.items()
                if job.get("status") in {"completed", "failed", "canceled", "interrupted"}
            ]
            for job_id in removable:
                self._jobs.pop(job_id, None)
                self._delete_checkpoint(job_id)
            if removable:
                self._persist_locked()
            return len(removable)

    def _checkpoint_dir(self, job_id: str) -> Path | None:
        if not self._checkpoints_root:
            return None
        return self._checkpoints_root / str(job_id)

    def _delete_checkpoint(self, job_id: str) -> None:
        directory = self._checkpoint_dir(job_id)
        if directory and directory.exists():
            shutil.rmtree(directory, ignore_errors=True)

    def _cleanup_checkpoints_locked(self) -> None:
        if not self._checkpoints_root:
            return
        keep = {
            str(job_id)
            for job_id, job in self._jobs.items()
            if job.get("status")
            not in {"completed", "failed", "canceled", "interrupted"}
        }
        try:
            cleanup_expired(self._checkpoints_root, keep_job_ids=keep)
        except OSError:
            pass

    def pause(self) -> None:
        self._resume_event.clear()

    def resume(self) -> None:
        self._resume_event.set()

    @property
    def paused(self) -> bool:
        return not self._resume_event.is_set()

    def cancel_queued(self, *, batch_id: str = "", job_id: str = "") -> int:
        canceled = 0
        with self._lock:
            for current_id, job in self._jobs.items():
                if job.get("status") != "queued":
                    continue
                if batch_id and job.get("batch_id") != batch_id:
                    continue
                if job_id and current_id != job_id:
                    continue
                job.update(
                    {
                        "status": "canceled",
                        "stage": "未开始任务已取消",
                        "progress": 100,
                        "completed_at": _now(),
                        "error": "",
                    }
                )
                canceled += 1
            if canceled:
                self._persist_locked()
        return canceled

    def cancel(self, job_id: str) -> dict:
        """Cancel a queued or running job (spec 2.10).

        Queued jobs use the existing cancellation; running jobs set the
        ``_cancel_requested`` flag so the segment runner stops after the
        in-flight segment and keeps its checkpoints.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ModelError("没有找到该后台任务。", 404, kind="config")
            if job.get("status") == "queued":
                self.cancel_queued(job_id=job_id)
                return self._public(
                    self._jobs.get(job_id) or job,
                    include_details=True,
                )
            if job.get("status") == "running":
                job["_cancel_requested"] = True
                self._persist_locked()
                return self._public(job, include_details=True)
            raise ModelError("该任务当前状态无法取消。", 409, kind="config")

    def retry(
        self,
        job_id: str,
        *,
        api_config: Any | None = None,
        batch_id: str | None = None,
        library: Any | None = None,
    ) -> dict:
        with self._lock:
            old = self._jobs.get(job_id)
            if not old:
                raise ModelError("没有找到可重试的后台任务。", 404, kind="config")
            article_text = str(old.get("_article_text") or "")
            library = library or old.get("_library")
            api_configs = api_config if api_config is not None else old.get("_api_configs")
            source_hint = str(old.get("_source_hint") or "")
            focus = str(old.get("_focus") or "")
            exercise_count = old.get("_exercise_count")
            if exercise_count is not None:
                try:
                    exercise_count = int(exercise_count)
                except (TypeError, ValueError):
                    exercise_count = None
            exercise_level = str(
                old.get("_exercise_level") or old.get("exercise_level") or "medium"
            )
            focus_presets = old.get("_focus_presets")
            if not isinstance(focus_presets, list):
                focus_presets = old.get("focus_presets")
            focus_preset_warnings = list(old.get("_focus_preset_warnings") or [])
            analysis_depth = str(old.get("analysis_depth") or "standard")
            learner_description = str(old.get("_learner_description") or "")
            title_hint = str(old.get("title_hint") or "")
            fallback_limit = int(old.get("fallback_limit") or 2)
            max_attempts = int(old.get("max_attempts") or 3)
            save_raw_input = bool(old.get("_save_raw_input"))
            max_parallel_segments = int(old.get("_max_parallel_segments") or 1)
            use_batch = old.get("batch_id") if batch_id is None else batch_id
            resume_from = ""
            if save_raw_input and self._checkpoints_root:
                candidate = self._checkpoint_dir(job_id)
                if has_plan(candidate):
                    resume_from = str(candidate)
        if not article_text or library is None or not api_configs:
            raise ModelError(
                "该任务没有可复用的原始输入或模型密钥。请回到批量/新建精读窗口重新提交。",
                409,
                kind="config",
            )
        submitted = self.submit(
            article_text=article_text,
            title_hint=title_hint,
            source_hint=source_hint,
            focus=focus,
            exercise_count=exercise_count,
            exercise_level=exercise_level,
            focus_presets=focus_presets,
            analysis_depth=analysis_depth,
            learner_description=learner_description,
            api_config=api_configs,
            library=library,
            fallback_limit=fallback_limit,
            max_attempts=max_attempts,
            batch_id=str(use_batch or ""),
            save_raw_input=save_raw_input,
            resume_from=resume_from or None,
            max_parallel_segments=max_parallel_segments,
        )
        if focus_preset_warnings:
            # Presets are stored normalized, so re-submitting cannot reproduce
            # the original normalization warnings; carry them over verbatim.
            with self._lock:
                current = self._jobs.get(submitted["id"])
                if current:
                    current["warnings"] = list(focus_preset_warnings)
                    current["_focus_preset_warnings"] = focus_preset_warnings
                    self._persist_locked()
            submitted = self._public(current or submitted)
        return submitted

    def resolve_repair(self, job_id: str, *, accept: bool) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") != "needs_review":
                raise ModelError("该任务不在待确认状态。", 409, kind="config")
            pending = job.get("_pending_completion")
            if not isinstance(pending, dict):
                raise ModelError("待确认的修复结果已不存在，请重试任务。", 409, kind="config")
            if not accept:
                job.update(
                    {
                        "status": "failed",
                        "stage": "已拒绝局部修复",
                        "progress": 100,
                        "completed_at": _now(),
                        "error": "修复结果未被接受，原 JSON 没有被保存。",
                        "review_status": "rejected",
                        "details": "用户拒绝了自动局部 JSON Patch；原模型数据未被覆盖。",
                    }
                )
                self._pending_to_public(job, pending)
                self._persist_locked()
            else:
                job["status"] = "saving"
                job["stage"] = "正在保存已确认的修复结果"
                job["review_status"] = "accepted"
                self._persist_locked()
        if not accept:
            self._record_usage(job_id)
            with self._lock:
                return self._public(self._jobs.get(job_id) or job, include_details=True)
        try:
            self._complete_job(job_id, pending)
        except Exception as exc:
            self._update(
                job_id,
                status="failed",
                stage="确认后保存失败",
                progress=100,
                completed_at=_now(),
                error="已接受字段修复，但写入文章库失败。",
                details=str(exc),
            )
            self._record_usage(job_id)
        with self._lock:
            return self._public(self._jobs.get(job_id) or job, include_details=True)

    def _prune_locked(self) -> None:
        finished = [
            job
            for job in self._jobs.values()
            if job.get("status") in {"completed", "failed", "canceled", "interrupted"}
        ]
        finished.sort(key=lambda item: item.get("completed_at", ""), reverse=True)
        for stale in finished[self._keep_finished :]:
            self._jobs.pop(stale["id"], None)
            self._delete_checkpoint(str(stale["id"]))
        self._cleanup_checkpoints_locked()

    def _work_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                while not self._resume_event.wait(timeout=0.5):
                    with self._lock:
                        job = self._jobs.get(job_id)
                        if not job or job.get("status") == "canceled":
                            break
                self._run_job(job_id)
            finally:
                self._queue.task_done()

    def _pending_to_public(self, job: dict, pending: dict) -> None:
        meta = pending.get("meta") if isinstance(pending.get("meta"), dict) else {}
        job.update(
            {
                "model": meta.get("model", job.get("model", "")),
                "model_attempts": meta.get("model_attempts", []),
                "attempt_count": meta.get("attempt_count", 0),
                "usage": meta.get("usage", job.get("usage", _empty_usage())),
                "calls": meta.get("calls", 0),
                "estimated_cost": meta.get("estimated_cost", 0.0),
                "cost_by_currency": meta.get("cost_by_currency", {}),
                "currency": meta.get("currency", "USD"),
                "repair_fields": meta.get("repaired_fields", []),
                "repair_diffs": meta.get("repair_diffs", []),
                "repairs": meta.get("repairs", []),
            }
        )

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") != "queued":
                return
            job.update(
                {
                    "status": "running",
                    "stage": "模型正在分析文章",
                    "progress": 18,
                    "started_at": _now(),
                }
            )
            self._persist_locked()
            article_text = job["_article_text"]
            source_hint = job["_source_hint"]
            focus = job["_focus"]
            exercise_count = job["_exercise_count"]
            exercise_level = str(job.get("_exercise_level") or job.get("exercise_level") or "medium")
            focus_presets = job.get("_focus_presets")
            focus_preset_warnings = list(job.get("_focus_preset_warnings") or [])
            analysis_depth = str(job.get("analysis_depth") or "standard")
            learner_description = str(job.get("_learner_description") or "")
            api_configs = job["_api_configs"]
            library = job["_library"]
            fallback_limit = int(job.get("fallback_limit") or 2)
            max_attempts = int(job.get("max_attempts") or 3)
            title_hint = job["title_hint"]
            max_parallel_segments = int(job.get("_max_parallel_segments") or 1)
            resume_from = str(job.get("_resume_from") or "")
            save_raw_input = bool(job.get("_save_raw_input"))

        checkpoint_dir: Path | None = None
        if save_raw_input and self._checkpoints_root:
            checkpoint_dir = Path(resume_from) if resume_from else self._checkpoint_dir(job_id)

        def cancel_check() -> bool:
            with self._lock:
                current = self._jobs.get(job_id)
                return bool(current and current.get("_cancel_requested"))

        def progress_callback(stage: str, info: dict) -> None:
            if stage == "segment":
                completed = max(0, int(info.get("completed") or 0))
                total = max(1, int(info.get("total") or 1))
                reused = max(0, int(info.get("reused") or 0))
                progress = 18 + int(62 * completed / total)
                next_segment = min(total, completed + 1)
                self._update(
                    job_id,
                    progress=progress,
                    stage=f"分段解析 {completed}/{total} · 正在处理第 {next_segment} 段",
                    segment_progress={
                        "completed": completed,
                        "reused": reused,
                        "failed": 0,
                        "running": max(0, min(int(info.get("running") or 0), total - completed)),
                    },
                )
                return
            if stage == "meta":
                self._update(
                    job_id,
                    progress=84,
                    stage="正在合成全文概览",
                )

        try:
            data, warnings, api_meta = analyze_article(
                article_text,
                api_configs,
                title_hint=title_hint,
                source_hint=source_hint,
                focus=focus,
                exercise_count=exercise_count,
                exercise_level=exercise_level,
                focus_presets=focus_presets,
                analysis_depth=analysis_depth,
                learner_description=learner_description,
                fallback_limit=fallback_limit,
                max_attempts=max_attempts,
                progress_callback=progress_callback,
                checkpoint_dir=checkpoint_dir,
                cancel_check=cancel_check,
                max_parallel_segments=max_parallel_segments,
            )
            if focus_preset_warnings:
                warnings = list(dict.fromkeys(focus_preset_warnings + warnings))
            self._update(
                job_id,
                model=api_meta["model"],
                model_attempts=api_meta.get("model_attempts", []),
                attempt_count=api_meta.get("attempt_count", 0),
                usage=api_meta.get("usage", _empty_usage()),
                calls=api_meta.get("calls", 0),
                estimated_cost=api_meta.get("estimated_cost", 0.0),
                cost_by_currency=api_meta.get("cost_by_currency", {}),
                currency=api_meta.get("currency", "USD"),
                repair_fields=api_meta.get("repaired_fields", []),
                repair_diffs=api_meta.get("repair_diffs", []),
                repairs=api_meta.get("repairs", []),
                analysis_mode=api_meta.get("analysis_mode", "single"),
                segment_plan=api_meta.get("segment_plan"),
                segment_states=api_meta.get("segment_states", []),
                segment_progress=None,
            )
            if api_meta.get("review_repairs"):
                pending = {
                    "data": data,
                    "warnings": warnings,
                    "meta": api_meta,
                }
                self._update(
                    job_id,
                    status="needs_review",
                    stage="局部 JSON 修复等待人工确认",
                    progress=82,
                    review_status="pending",
                    warnings=warnings,
                    _pending_completion=pending,
                )
                self._notify(
                    "精读修复等待确认",
                    f"《{title_hint or data.get('meta', {}).get('title_en') or '待命名精读'}》有局部字段修复待确认。",
                )
                self._record_usage(job_id)
                return
            self._complete_job(
                job_id,
                {
                    "data": data,
                    "warnings": warnings,
                    "meta": api_meta,
                },
                library=library,
            )
        except AnalysisCancelled as exc:
            total = max(1, int(exc.total or 1))
            completed = max(0, int(exc.completed or 0))
            segment_states = getattr(exc, "segment_states", None)
            self._update(
                job_id,
                status="canceled",
                stage=f"任务已取消，已完成 {completed}/{total} 段（断点已保留）",
                progress=18 + int(62 * completed / total),
                completed_at=_now(),
                error="任务已取消。",
                segment_progress={
                    "completed": completed,
                    "reused": 0,
                    "failed": 0,
                    "running": 0,
                },
                segment_states=list(segment_states) if segment_states else [],
            )
            self._record_usage(job_id)
            self._notify("精读解析已取消", f"任务已取消，已完成 {completed}/{total} 段。")
        except ModelError as exc:
            segment_states = getattr(exc, "segment_states", None)
            self._update(
                job_id,
                status="failed",
                stage="解析失败",
                progress=100,
                completed_at=_now(),
                error=str(exc),
                details=exc.details,
                model_attempts=exc.model_attempts,
                attempt_count=len(exc.model_attempts),
                usage=exc.usage,
                calls=exc.calls,
                segment_states=list(segment_states) if segment_states else [],
                estimated_cost=round(
                    sum(float(item.get("estimated_cost") or 0) for item in exc.model_attempts),
                    8,
                ),
                cost_by_currency={
                    currency: round(
                        sum(
                            float(item.get("estimated_cost") or 0)
                            for item in exc.model_attempts
                            if str(item.get("currency") or "USD") == currency
                        ),
                        8,
                    )
                    for currency in {
                        str(item.get("currency") or "USD")
                        for item in exc.model_attempts
                    }
                },
            )
            self._record_usage(job_id)
            self._notify("精读解析失败", exc)
        except Exception as exc:
            traceback.print_exc()
            self._update(
                job_id,
                status="failed",
                stage="解析失败",
                progress=100,
                completed_at=_now(),
                error="后台解析发生意外错误。",
                details=str(exc),
            )
            self._notify("精读解析失败", str(exc))
        finally:
            with self._lock:
                self._prune_locked()
                self._persist_locked()

    def _complete_job(
        self,
        job_id: str,
        pending: dict,
        *,
        library: Any = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            data = pending["data"]
            warnings = pending.get("warnings", [])
            api_meta = pending.get("meta", {})
            library = library or job.get("_library")
            batch_id = job.get("batch_id", "")
            title_hint = job.get("title_hint", "")
            analysis_depth = str(job.get("analysis_depth") or "standard")
            exercise_level = str(job.get("_exercise_level") or job.get("exercise_level") or "medium")
            focus_presets = job.get("_focus_presets") or job.get("focus_presets") or []
        self._update(job_id, stage="正在校验并保存 JSON", progress=90)
        source_words = len(
            [
                word
                for paragraph in _as_list(data.get("paragraphs"))
                for word in str(paragraph.get("en", "")).split()
            ]
        )
        entry = library.save(
            data,
            metadata={
                "generator": "study-workbench-background",
                "prompt_version": PROMPT_VERSION,
                "model": api_meta["model"],
                "api_mode": api_meta["api_mode"],
                "source_text_words": source_words,
                "model_chain": api_meta.get("model_chain", []),
                "model_attempts": api_meta.get("model_attempts", []),
                "attempt_count": api_meta.get("attempt_count", 0),
                "usage": api_meta.get("usage", {}),
                "calls": api_meta.get("calls", 0),
                "estimated_cost": api_meta.get("estimated_cost", 0.0),
                "cost_by_currency": api_meta.get("cost_by_currency", {}),
                "currency": api_meta.get("currency", "USD"),
                "analysis_depth": analysis_depth,
                "exercise_level": exercise_level,
                "focus_presets": focus_presets,
                "analysis_mode": api_meta.get("analysis_mode", "single"),
                "segment_plan": api_meta.get("segment_plan"),
                "segment_states": api_meta.get("segment_states", []),
                "repaired_fields": api_meta.get("repaired_fields", []),
                "repair_diffs": api_meta.get("repair_diffs", []),
                "repairs": api_meta.get("repairs", []),
                "batch_id": batch_id,
            },
        )
        self._update(
            job_id,
            status="completed",
            stage="解析完成",
            progress=100,
            completed_at=_now(),
            article=entry,
            warnings=warnings,
            error="",
            details="",
            review_status="accepted" if api_meta.get("repaired_fields") else "",
            _pending_completion=None,
        )
        self._record_usage(job_id)
        self._notify("精读解析完成", f"《{entry.get('title') or title_hint}》已加入文章库。")

    def _record_usage(self, job_id: str) -> None:
        if not self._usage_ledger:
            return
        with self._lock:
            job = self._jobs.get(job_id)
            snapshot = dict(job) if job else None
        if snapshot:
            self._usage_ledger.record(snapshot)

    def _notify(self, title: str, message: Any) -> None:
        if not self._notify_callback:
            return
        text = str(message or "").strip()
        if len(text) > 180:
            text = text[:177] + "..."

        def send() -> None:
            try:
                self._notify_callback(title, text)
            except Exception:
                pass

        threading.Thread(target=send, name="periodical-job-notify", daemon=True).start()
