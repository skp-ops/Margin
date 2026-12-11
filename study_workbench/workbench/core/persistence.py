"""Atomic JSON persistence and local token/cost accounting."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StateStorageError(RuntimeError):
    """Raised when a damaged state file must not be overwritten."""

    def __init__(self, message: str, status: int = 409, path: Path | None = None):
        super().__init__(message)
        self.status = status
        self.path = Path(path) if path else None


_JSON_LOCK = threading.RLock()
_JSON_DIAGNOSTICS: dict[str, dict] = {}


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _backup_paths(path: Path) -> tuple[Path, Path]:
    return (
        Path(str(path) + ".bak.1"),
        Path(str(path) + ".bak.2"),
    )


def _record_json_status(path: Path, **values: Any) -> None:
    key = str(Path(path).resolve())
    row = _JSON_DIAGNOSTICS.setdefault(key, {})
    row.update(values)
    row["path"] = key
    row["checked_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def json_state_diagnostics() -> list[dict]:
    with _JSON_LOCK:
        return [
            dict(row)
            for row in _JSON_DIAGNOSTICS.values()
            if Path(row.get("path", "")).exists()
        ]


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 128):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_corrupt(path: Path) -> Path:
    destination = Path(str(path) + f".corrupt-{_timestamp()}")
    counter = 2
    while destination.exists():
        destination = Path(str(path) + f".corrupt-{_timestamp()}-{counter}")
        counter += 1
    shutil.copy2(path, destination)
    return destination


def _write_json_raw(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temporary.write_text(data, encoding="utf-8")
    os.replace(temporary, path)


def _rotate_json_backups(path: Path) -> None:
    backup_one, backup_two = _backup_paths(path)
    if backup_two.exists():
        backup_two.unlink()
    if backup_one.exists():
        os.replace(backup_one, backup_two)
    if path.exists():
        shutil.copy2(path, backup_one)


def recover_json_file(
    path: Path,
    default: Any,
    validator: Any = None,
) -> tuple[Any, dict]:
    """Load valid JSON or recover from a sidecar backup without silent overwrite."""
    path = Path(path)
    with _JSON_LOCK:
        if not path.is_file():
            _record_json_status(
                path,
                status="missing",
                writable=True,
                source="default",
                backups=[],
            )
            return default, {"status": "missing", "source": "default", "writable": True}
        try:
            stored = _read_json(path)
            if validator and not validator(stored):
                raise ValueError("JSON 结构不符合预期")
            _record_json_status(
                path,
                status="healthy",
                writable=True,
                source="primary",
                error="",
                backups=[
                    str(candidate)
                    for candidate in _backup_paths(path)
                    if candidate.is_file()
                ],
            )
            return stored, {"status": "healthy", "source": "primary", "writable": True}
        except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            corrupt_copy = _copy_corrupt(path)
            for candidate in _backup_paths(path):
                if not candidate.is_file():
                    continue
                try:
                    stored = _read_json(candidate)
                    if validator and not validator(stored):
                        continue
                    _write_json_raw(path, stored)
                    _record_json_status(
                        path,
                        status="recovered",
                        writable=True,
                        source=str(candidate),
                        error=str(exc),
                        corrupt_copy=str(corrupt_copy),
                        backups=[str(candidate)],
                    )
                    return stored, {
                        "status": "recovered",
                        "source": str(candidate),
                        "writable": True,
                        "corrupt_copy": str(corrupt_copy),
                    }
                except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
                    continue
            _record_json_status(
                path,
                status="read_only",
                writable=False,
                source="default",
                error=str(exc),
                corrupt_copy=str(corrupt_copy),
                bad_sha256=_file_digest(path),
                backups=[],
            )
            return default, {
                "status": "read_only",
                "source": "default",
                "writable": False,
                "corrupt_copy": str(corrupt_copy),
                "error": str(exc),
            }


def mark_json_read_only(path: Path, reason: str) -> None:
    _record_json_status(
        path,
        status="read_only",
        writable=False,
        source="default",
        error=reason,
        bad_sha256=(
            _file_digest(Path(path))
            if Path(path).is_file()
            else ""
        ),
    )


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write JSON while protecting corrupt files and rotating backups."""
    path = Path(path)
    with _JSON_LOCK:
        status = _JSON_DIAGNOSTICS.get(str(path.resolve()), {})
        if status.get("status") == "read_only":
            current_digest = _file_digest(path) if path.is_file() else ""
            if not path.is_file():
                # The protected file is gone (deleted or replaced by a restore),
                # so there is nothing left to protect and a fresh write is safe.
                _record_json_status(
                    path,
                    status="healthy",
                    writable=True,
                    source="primary",
                    error="",
                )
                status = {}
            elif current_digest != status.get("bad_sha256"):
                _record_json_status(
                    path,
                    status="healthy",
                    writable=True,
                    source="primary",
                    error="",
                )
                status = {}
        if status.get("status") == "read_only":
            raise StateStorageError(
                f"{path.name} 已进入只读保护；请先通过数据恢复处理损坏文件。",
                409,
                path,
            )
        if path.exists() and path.stat().st_size:
            try:
                _read_json(path)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                corrupt_copy = _copy_corrupt(path)
                _record_json_status(
                    path,
                    status="read_only",
                    writable=False,
                    source="primary",
                    error=str(exc),
                    corrupt_copy=str(corrupt_copy),
                    bad_sha256=_file_digest(path),
                )
                raise StateStorageError(
                    f"{path.name} 已损坏，已保留副本文档，禁止覆盖原文件。",
                    409,
                    path,
                ) from exc
            _rotate_json_backups(path)
        _write_json_raw(path, payload)
        _record_json_status(
            path,
            status="healthy",
            writable=True,
            source="primary",
            error="",
            backups=[
                str(candidate)
                for candidate in _backup_paths(path)
                if candidate.is_file()
            ],
        )


class UsageLedger:
    """Append-only-by-job local ledger for actual and estimated model usage."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.RLock()
        self._records: dict[str, dict] = {}
        if path:
            stored, _diagnostic = recover_json_file(
                path,
                {"version": 1, "records": []},
                lambda value: isinstance(value, dict)
                and isinstance(value.get("records", []), list),
            )
            rows = stored.get("records") if isinstance(stored, dict) else None
            if isinstance(rows, list):
                self._records = {
                    str(row["job_id"]): row
                    for row in rows
                    if isinstance(row, dict) and row.get("job_id")
                }

    def _today(self) -> str:
        # Daily-budget accounting must match the UTC timestamps recorded by
        # jobs and batches, otherwise the budget day drifts across midnight.
        return datetime.now(timezone.utc).date().isoformat()

    def record(self, job: dict) -> dict | None:
        job_id = str(job.get("id") or "")
        if not job_id or job.get("status") not in {
            "completed",
            "failed",
            "needs_review",
            "canceled",
        }:
            return None
        usage = job.get("usage") if isinstance(job.get("usage"), dict) else {}
        cost = float(job.get("estimated_cost") or 0)
        calls = int(job.get("calls") or 0)
        if not usage.get("total_tokens") and not cost and not calls:
            return None
        row = {
            "job_id": job_id,
            "date": self._today(),
            "recorded_at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
            "title": job.get("title_hint") or (job.get("article") or {}).get("title") or "",
            "status": job.get("status"),
            "model": job.get("model", ""),
            "model_attempts": int(job.get("attempt_count") or len(job.get("model_attempts") or [])),
            "calls": calls,
            "input_tokens": int(usage.get("input_tokens", 0) or 0),
            "output_tokens": int(usage.get("output_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
            "usage_estimated": bool(usage.get("estimated")),
            "estimated_cost": round(cost, 8),
            "currency": job.get("currency") or "USD",
            "batch_id": job.get("batch_id") or "",
        }
        with self._lock:
            self._records[job_id] = row
            if self.path:
                atomic_write_json(
                    self.path,
                    {
                        "version": 1,
                        "records": list(self._records.values())[-5000:],
                    },
                )
        return row

    def today_total(self, currency: str) -> float:
        today = self._today()
        normalized_currency = str(currency or "USD").upper()
        with self._lock:
            return round(
                sum(
                    float(record.get("estimated_cost") or 0)
                    for record in self._records.values()
                    if record.get("date") == today
                    and str(record.get("currency") or "USD").upper() == normalized_currency
                ),
                8,
            )

    def summary(self) -> dict:
        today = self._today()
        with self._lock:
            rows = list(self._records.values())
        today_rows = [row for row in rows if row.get("date") == today]
        currencies: dict[str, float] = {}
        for row in today_rows:
            currency = str(row.get("currency") or "USD").upper()
            currencies[currency] = round(
                currencies.get(currency, 0.0) + float(row.get("estimated_cost") or 0),
                8,
            )
        return {
            "today_by_currency": currencies,
            "today_calls": sum(int(row.get("calls") or 0) for row in today_rows),
            "today_tokens": sum(int(row.get("total_tokens") or 0) for row in today_rows),
            "recent": sorted(rows, key=lambda row: row.get("recorded_at", ""), reverse=True)[:30],
        }
