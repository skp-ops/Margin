"""Segment job checkpoints: plan + per-segment results (spec 2.10).

Layout under ``<root>/<job_id>/``:

- ``plan.json`` — the serialized plan (``plan_hash`` + segment overview) plus
  the source blocks, so resume can rebuild segment messages without the raw
  article text.
- ``seg-0001.json`` … — one file per segment with the normalized segment
  result, usage, model, calls, and warnings.

Checkpoints contain the source text, so they are only written when the user
enabled "save raw input" for the job. A retry with a mismatched ``plan_hash``
redoes every segment; a matching hash reuses every completed one. Directories
are removed on ``clear_finished`` and after the retention window.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from workbench.core.persistence import atomic_write_json

CHECKPOINT_RETENTION_DAYS = 7
PLAN_FILENAME = "plan.json"
SEGMENT_PREFIX = "seg-"


class SegmentCheckpoints:
    """Read/write the checkpoint files of one job."""

    def __init__(self, directory: Path | None):
        self.dir = Path(directory) if directory else None

    @property
    def enabled(self) -> bool:
        return self.dir is not None

    def load_plan(self) -> dict | None:
        if not self.enabled:
            return None
        path = self.dir / PLAN_FILENAME
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def save_plan(self, plan_hash: str, plan: dict, blocks: list[str]) -> None:
        if not self.enabled:
            return
        atomic_write_json(
            self.dir / PLAN_FILENAME,
            {"plan_hash": plan_hash, "plan": plan, "blocks": blocks},
        )

    def read_segment(self, index: int) -> dict | None:
        if not self.enabled:
            return None
        path = self._segment_path(index)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def write_segment(self, index: int, result: dict) -> None:
        if not self.enabled:
            return
        atomic_write_json(self._segment_path(index), result)

    def _segment_path(self, index: int) -> Path:
        return self.dir / f"{SEGMENT_PREFIX}{int(index) + 1:04d}.json"

    def delete(self) -> None:
        if self.enabled and self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)


def has_plan(directory: Path | None) -> bool:
    """True when a checkpoint plan exists (used to offer resume)."""
    if not directory:
        return False
    return (Path(directory) / PLAN_FILENAME).is_file()


def resume_plan_hash(directory: Path | None) -> str | None:
    """The stored plan hash, or ``None`` when there is nothing to resume."""
    stored = SegmentCheckpoints(directory).load_plan()
    if not stored:
        return None
    return str(stored.get("plan_hash") or "") or None


def cleanup_expired(root: Path, *, keep_job_ids: set[str] | None = None, days: int = CHECKPOINT_RETENTION_DAYS) -> int:
    """Delete checkpoint dirs of finished jobs older than ``days``.

    Job ids present in ``keep_job_ids`` are never removed; the caller passes
    the ids that are still tracked (finished jobs are pruned elsewhere).
    """
    keep = keep_job_ids or set()
    root = Path(root)
    if not root.is_dir():
        return 0
    deadline = time.time() - days * 86400
    removed = 0
    for child in root.iterdir():
        if not child.is_dir():
            continue
        if child.name in keep:
            continue
        try:
            modified = child.stat().st_mtime
        except OSError:
            continue
        if modified < deadline:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed
