"""Local data snapshots, restore previews, and integrity diagnostics."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from workbench.core.common import sha256_file as _sha256
from workbench.core.common import utc_now as _now, utc_stamp as _stamp
from workbench.core.persistence import atomic_write_json, json_state_diagnostics, recover_json_file


class DataSafetyError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class DataSafetyManager:
    """Create and restore state snapshots without importing third-party modules."""

    DEFAULT_DAILY_RETENTION = 7
    DEFAULT_TOTAL_RETENTION = 24

    EXCLUDED_PARTS = {
        "backups",
        "run",
        "trash",
        "exports",
        "imports",
        "jobs",
        "batches",
        "__pycache__",
    }

    def __init__(
        self,
        workspace_root: Path,
        data_root: Path | None = None,
        *,
        daily_retention: int = DEFAULT_DAILY_RETENTION,
        total_retention: int = DEFAULT_TOTAL_RETENTION,
    ):
        self.workspace_root = Path(workspace_root).resolve()
        self.data_root = (
            Path(data_root).resolve()
            if data_root is not None
            else (self.workspace_root / "data").resolve()
        )
        self.backup_root = self.data_root / "backups"
        self.snapshot_root = self.backup_root / "snapshots"
        self.latest_root = self.backup_root / "latest"
        self.snapshot_root.mkdir(parents=True, exist_ok=True)
        self.latest_root.mkdir(parents=True, exist_ok=True)
        self.daily_retention = max(1, int(daily_retention or DEFAULT_DAILY_RETENTION))
        self.total_retention = max(
            self.daily_retention + 1,
            int(total_retention or DEFAULT_TOTAL_RETENTION),
        )
        self._lock = threading.RLock()
        self._previews: dict[str, dict] = {}
        self._migrations: dict[str, dict] = {}
        self.schema_path = self.data_root / "schema.json"

    def schema_state(self) -> dict:
        stored, diagnostic = recover_json_file(
            self.schema_path,
            {"version": 1, "schema": 1},
            lambda value: isinstance(value, dict),
        )
        return {
            "path": str(self.schema_path.relative_to(self.workspace_root))
            if self.schema_path.exists()
            else "data/schema.json",
            "schema": int((stored or {}).get("schema") or 1),
            "version": int((stored or {}).get("version") or 1),
            "writable": bool(diagnostic.get("writable", True)),
        }

    def retention_policy(self) -> dict:
        return {
            "daily_keep": self.daily_retention,
            "total_keep": self.total_retention,
            "description": (
                f"每日快照最多保留最近 {self.daily_retention} 份，"
                f"所有快照合计最多保留 {self.total_retention} 份；"
                "超出部分按创建时间自动删除最旧的快照。"
            ),
        }

    def _snapshot_dirs_newest_first(self) -> list[Path]:
        return sorted(
            (
                path
                for path in self.snapshot_root.iterdir()
                if path.is_dir() and not path.name.startswith(".")
            ),
            key=lambda path: path.name,
            reverse=True,
        )

    def _snapshot_label(self, snapshot_dir: Path) -> str:
        try:
            manifest = json.loads(
                (snapshot_dir / "manifest.json").read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return ""
        return str(manifest.get("label") or "") if isinstance(manifest, dict) else ""

    def prune_snapshots(self) -> dict:
        """Apply the automatic retention policy and return what was deleted."""
        with self._lock:
            pruned: list[dict] = []
            ordered = self._snapshot_dirs_newest_first()
            daily_seen = 0
            kept: list[Path] = []
            for snapshot_dir in ordered:
                label = self._snapshot_label(snapshot_dir)
                if label == "daily":
                    if daily_seen >= self.daily_retention:
                        pruned.append(
                            {
                                "snapshot_id": snapshot_dir.name,
                                "label": "daily",
                                "reason": "daily_retention",
                            }
                        )
                        continue
                    daily_seen += 1
                kept.append(snapshot_dir)
            for snapshot_dir in kept[self.total_retention :]:
                pruned.append(
                    {
                        "snapshot_id": snapshot_dir.name,
                        "label": self._snapshot_label(snapshot_dir),
                        "reason": "total_retention",
                    }
                )
            for row in pruned:
                shutil.rmtree(
                    self.snapshot_root / row["snapshot_id"],
                    ignore_errors=True,
                )
            latest_pointer = self.latest_root / "manifest.json"
            try:
                pointer = json.loads(latest_pointer.read_text(encoding="utf-8"))
                deleted_ids = {row["snapshot_id"] for row in pruned}
                if str(pointer.get("snapshot_id") or "") in deleted_ids:
                    remaining = [
                        path for path in self._snapshot_dirs_newest_first()
                        if path.name not in deleted_ids
                    ]
                    if remaining:
                        next_id, next_manifest = self._manifest(remaining[0].name)
                        atomic_write_json(
                            latest_pointer,
                            {
                                "version": 1,
                                "snapshot_id": next_id,
                                "created_at": next_manifest.get("created_at") or _now(),
                            },
                        )
                    elif latest_pointer.exists():
                        latest_pointer.unlink()
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            return {
                "pruned": pruned,
                "pruned_count": len(pruned),
                "kept_count": len(
                    [path for path in self._snapshot_dirs_newest_first()]
                ),
                "policy": self.retention_policy(),
            }

    def schema_migrations(self) -> list[dict]:
        current = self.schema_state()
        rows = []
        for target in (2,):
            rows.append(
                {
                    "id": f"schema-{target}",
                    "from_schema": current["schema"],
                    "to_schema": target,
                    "status": "ready" if target > current["schema"] else "already_applied",
                    "requires_snapshot": True,
                    "summary": "规范化数据目录元数据并记录迁移历史。",
                }
            )
        return rows

    def migration_preview(self, target_schema: Any) -> dict:
        try:
            target = int(target_schema)
        except (TypeError, ValueError) as exc:
            raise DataSafetyError("目标 schema 必须是整数。", 400) from exc
        current = self.schema_state()["schema"]
        if target <= current:
            raise DataSafetyError("目标 schema 必须高于当前版本。", 409)
        if target != 2:
            raise DataSafetyError("当前仅支持迁移到 schema 2。", 422)
        token = uuid.uuid4().hex
        migration = {
            "id": f"schema-{target}",
            "from_schema": current,
            "to_schema": target,
            "changes": [
                {"path": "data/schema.json", "action": "upsert", "detail": "写入 schema 版本标记。"},
                {"path": "data/workspace.json", "action": "normalize", "detail": "补齐默认字段。"},
            ],
            "counts": {"files": 2, "add": 1, "overwrite": 1, "skip": 0},
            "requires_snapshot": True,
            "summary": "本次迁移只更新元数据，不移动文章文件。",
        }
        self._migrations[token] = {
            **migration,
            "expires_at": time.time() + 600,
        }
        return {"migration": migration, "token": token}

    def migration_apply(self, *, token: Any, target_schema: Any) -> dict:
        preview = self._migrations.get(str(token or ""))
        if not preview or preview.get("expires_at", 0) < time.time():
            raise DataSafetyError("迁移预览已失效，请重新预览。", 409)
        if int(preview.get("to_schema") or 0) != int(target_schema or 0):
            raise DataSafetyError("迁移 token 与目标版本不匹配。", 400)
        with self._lock:
            snapshot = self.create_snapshot(
                label=f"pre-schema-{target_schema}",
                include_articles=False,
            )
            current = self.schema_state()["schema"]
            if int(target_schema) <= current:
                raise DataSafetyError("目标 schema 必须高于当前版本。", 409)
            atomic_write_json(
                self.schema_path,
                {
                    "version": 1,
                    "schema": int(target_schema),
                    "migrated_at": _now(),
                    "previous_schema": current,
                },
            )
            self._migrations.pop(str(token), None)
        return {
            "applied": True,
            "schema": int(target_schema),
            "previous_schema": current,
            "pre_migration_snapshot": snapshot["id"],
            "migrated_at": _now(),
        }

    @staticmethod
    def _safe_snapshot_id(snapshot_id: Any) -> str:
        value = str(snapshot_id or "").strip()
        if (
            not value
            or value.startswith(".")
            or "/" in value
            or "\\" in value
            or len(value) > 160
        ):
            raise DataSafetyError("快照 ID 无效。", 400)
        return value

    def _state_files(self, include_articles: bool) -> list[Path]:
        files: list[Path] = []
        if self.data_root.exists():
            for path in self.data_root.rglob("*"):
                if not path.is_file():
                    continue
                relative = path.relative_to(self.workspace_root)
                if any(part in self.EXCLUDED_PARTS for part in relative.parts):
                    continue
                name = path.name
                if (
                    name == ".DS_Store"
                    or name.endswith((".tmp", ".log", ".pid", ".bak.1", ".bak.2"))
                    or ".corrupt-" in name
                ):
                    continue
                if path.suffix.lower() in {".json", ".db", ".sqlite", ".sqlite3"}:
                    files.append(path)
        return sorted(set(files))

    @staticmethod
    def _replace_with_retry(source: Path, destination: Path, attempts: int = 6) -> None:
        """Move a file into place even if the OS briefly keeps a handle open."""
        for attempt in range(attempts):
            try:
                os.replace(source, destination)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))

    @classmethod
    def _copy_sqlite(cls, source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".snapshot-tmp")
        if temporary.exists():
            temporary.unlink()
        try:
            # ``with sqlite3.connect(...)`` only manages the transaction; the
            # connection itself stays open until garbage collection. On Windows
            # an open handle blocks ``os.replace`` with WinError 32, so both
            # connections must be closed explicitly before swapping the file in.
            with closing(
                sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=15)
            ) as src:
                with closing(sqlite3.connect(temporary, timeout=15)) as dst:
                    src.backup(dst)
            cls._replace_with_retry(temporary, destination)
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    @staticmethod
    def _is_sqlite(path: Path) -> bool:
        return path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}

    def create_snapshot(
        self,
        *,
        label: str = "manual",
        include_articles: bool = True,
    ) -> dict:
        clean_label = "".join(
            char for char in str(label or "manual").lower() if char.isalnum() or char == "-"
        )[:30] or "manual"
        snapshot_id = f"{_stamp()}-{clean_label}-{uuid.uuid4().hex[:6]}"
        destination = self.snapshot_root / snapshot_id
        temporary = self.snapshot_root / f".tmp-{snapshot_id}"
        files = self._state_files(include_articles)
        with self._lock:
            if temporary.exists():
                shutil.rmtree(temporary)
            temporary.mkdir(parents=True)
            manifest_files = []
            try:
                for source in files:
                    relative = source.relative_to(self.workspace_root)
                    target = temporary / "files" / relative
                    is_sqlite = self._is_sqlite(source)
                    if is_sqlite:
                        self._copy_sqlite(source, target)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, target)
                    manifest_files.append(
                        {
                            "path": relative.as_posix(),
                            "size": target.stat().st_size,
                            "sha256": _sha256(target),
                            "sqlite": is_sqlite,
                        }
                    )
                manifest = {
                    "version": 1,
                    "id": snapshot_id,
                    "label": clean_label,
                    "created_at": _now(),
                    "include_articles": bool(include_articles),
                    "file_count": len(manifest_files),
                    "total_bytes": sum(item["size"] for item in manifest_files),
                    "files": manifest_files,
                }
                atomic_write_json(temporary / "manifest.json", manifest)
                os.replace(temporary, destination)
            except Exception as exc:
                if temporary.exists():
                    shutil.rmtree(temporary, ignore_errors=True)
                if isinstance(exc, OSError):
                    raise DataSafetyError(
                        f"创建数据快照失败，请稍后重试：{exc}", 409
                    ) from exc
                raise
            atomic_write_json(
                self.latest_root / "manifest.json",
                {
                    "version": 1,
                    "snapshot_id": snapshot_id,
                    "created_at": manifest["created_at"],
                },
            )
            self.prune_snapshots()
        return manifest

    def list_snapshots(self, limit: int = 30) -> list[dict]:
        rows = []
        for path in sorted(self.snapshot_root.glob("*/manifest.json"), reverse=True):
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(manifest, dict):
                rows.append(manifest)
        return rows[: max(1, min(200, int(limit)))]

    def delete_snapshot(self, snapshot_id: Any, *, confirmation: Any) -> dict:
        if str(confirmation or "") != "DELETE":
            raise DataSafetyError("删除快照需要明确确认。", 400)
        safe_id, manifest = self._manifest(snapshot_id)
        snapshot_dir = self.snapshot_root / safe_id
        with self._lock:
            if not snapshot_dir.is_dir():
                raise DataSafetyError("没有找到要删除的快照。", 404)
            shutil.rmtree(snapshot_dir)
            remaining = sorted(
                (
                    path
                    for path in self.snapshot_root.iterdir()
                    if path.is_dir() and not path.name.startswith(".")
                ),
                key=lambda path: path.name,
                reverse=True,
            )
            latest_pointer = self.latest_root / "manifest.json"
            points_to_deleted = False
            try:
                pointer = json.loads(latest_pointer.read_text(encoding="utf-8"))
                points_to_deleted = str(pointer.get("snapshot_id") or "") == safe_id
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                points_to_deleted = False
            if points_to_deleted:
                if remaining:
                    next_id, next_manifest = self._manifest(remaining[0].name)
                    atomic_write_json(
                        latest_pointer,
                        {
                            "version": 1,
                            "snapshot_id": next_id,
                            "created_at": next_manifest.get("created_at") or _now(),
                        },
                    )
                elif latest_pointer.exists():
                    latest_pointer.unlink()

            log_path = self.backup_root / ".deletion_log.json"
            stored, _diagnostic = recover_json_file(
                log_path,
                {"version": 1, "records": []},
                lambda value: isinstance(value, dict)
                and isinstance(value.get("records", []), list),
            )
            records = (
                stored.get("records")
                if isinstance(stored, dict) and isinstance(stored.get("records"), list)
                else []
            )
            receipt = {
                "snapshot_id": safe_id,
                "label": str(manifest.get("label") or ""),
                "created_at": str(manifest.get("created_at") or ""),
                "deleted_at": _now(),
                "file_count": int(manifest.get("file_count") or 0),
                "total_bytes": int(manifest.get("total_bytes") or 0),
            }
            atomic_write_json(
                log_path,
                {
                    "version": 1,
                    "records": [receipt, *records][:500],
                },
            )
        return {
            "deleted": True,
            "snapshot_id": safe_id,
            "receipt": receipt,
            "remaining": len(remaining),
        }

    def _manifest(self, snapshot_id: Any) -> tuple[str, dict]:
        safe_id = self._safe_snapshot_id(snapshot_id)
        path = self.snapshot_root / safe_id / "manifest.json"
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataSafetyError("没有找到可用的数据快照。", 404) from exc
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
            raise DataSafetyError("快照清单结构无效。", 422)
        return safe_id, manifest

    def _destination_for_relative(self, relative_value: Any) -> Path:
        relative = Path(str(relative_value or ""))
        if relative.is_absolute() or ".." in relative.parts:
            raise DataSafetyError("快照包含不安全路径。", 422)
        destination = (self.workspace_root / relative).resolve()
        allowed_data = destination == self.data_root or self.data_root in destination.parents
        if not allowed_data:
            raise DataSafetyError("快照文件超出允许恢复范围。", 422)
        if any(part in self.EXCLUDED_PARTS for part in relative.parts):
            raise DataSafetyError("快照文件位于受保护目录。", 422)
        return destination

    def preview_restore(self, snapshot_id: Any) -> dict:
        safe_id, manifest = self._manifest(snapshot_id)
        snapshot_dir = self.snapshot_root / safe_id / "files"
        changes = []
        counts = {"add": 0, "overwrite": 0, "skip": 0, "missing_source": 0}
        for item in manifest["files"]:
            if not isinstance(item, dict):
                continue
            relative = str(item.get("path") or "")
            if {"jobs", "batches"} & set(Path(relative).parts):
                action = "skip"
                counts[action] += 1
                changes.append(
                    {
                        "path": relative,
                        "action": action,
                        "reason": "ephemeral_task_state",
                        "size": int(item.get("size") or 0),
                        "sqlite": bool(item.get("sqlite")),
                    }
                )
                continue
            destination = self._destination_for_relative(relative)
            source = snapshot_dir / relative
            if not source.is_file():
                action = "missing_source"
            elif not destination.exists():
                action = "add"
            elif _sha256(source) == _sha256(destination):
                action = "skip"
            else:
                action = "overwrite"
            counts[action] += 1
            changes.append(
                {
                    "path": relative,
                    "action": action,
                    "size": int(item.get("size") or 0),
                    "sqlite": bool(item.get("sqlite")),
                }
            )
        token = uuid.uuid4().hex
        with self._lock:
            self._previews[token] = {
                "snapshot_id": safe_id,
                "expires_at": time.time() + 600,
                "changes": changes,
            }
            cutoff = time.time()
            self._previews = {
                key: value
                for key, value in self._previews.items()
                if value.get("expires_at", 0) > cutoff
            }
        return {
            "snapshot": manifest,
            "token": token,
            "counts": counts,
            "changes": changes[:500],
            "requires_confirmation": True,
        }

    def restore(self, *, snapshot_id: Any, token: Any, confirmation: Any) -> dict:
        if str(confirmation or "") != "RESTORE":
            raise DataSafetyError("恢复确认无效。", 400)
        safe_id, manifest = self._manifest(snapshot_id)
        with self._lock:
            preview = self._previews.get(str(token or ""))
            if not preview or preview.get("snapshot_id") != safe_id:
                raise DataSafetyError("恢复预览已失效，请重新预览。", 409)
            if preview.get("expires_at", 0) < time.time():
                raise DataSafetyError("恢复预览已过期，请重新预览。", 409)
            pre_restore = self.create_snapshot(
                label="pre-restore",
                include_articles=bool(manifest.get("include_articles")),
            )
            snapshot_dir = self.snapshot_root / safe_id / "files"
            restored = 0
            skipped = 0
            for change in preview["changes"]:
                if change["action"] in {"skip", "missing_source"}:
                    skipped += 1
                    continue
                relative = change["path"]
                source = snapshot_dir / relative
                destination = self._destination_for_relative(relative)
                if change.get("sqlite"):
                    self._copy_sqlite(source, destination)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    temporary = destination.with_name(destination.name + ".restore-tmp")
                    shutil.copy2(source, temporary)
                    os.replace(temporary, destination)
                restored += 1
            self._previews.pop(str(token), None)
        return {
            "restored": restored,
            "skipped": skipped,
            "pre_restore_snapshot": pre_restore["id"],
            "restored_at": _now(),
        }

    def latest_snapshot(self) -> dict | None:
        path = self.latest_root / "manifest.json"
        try:
            pointer = json.loads(path.read_text(encoding="utf-8"))
            snapshot_id = self._safe_snapshot_id(pointer.get("snapshot_id"))
            _safe_id, manifest = self._manifest(snapshot_id)
            return manifest
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, DataSafetyError):
            return None

    def ensure_daily_snapshot(self) -> dict | None:
        today = datetime.now(timezone.utc).date().isoformat()
        for manifest in self.list_snapshots(limit=50):
            if (
                manifest.get("label") == "daily"
                and str(manifest.get("created_at") or "").startswith(today)
            ):
                self.prune_snapshots()
                return None
        return self.create_snapshot(label="daily", include_articles=False)

    def diagnostics(self) -> dict:
        corrupt_files = []
        backup_files = []
        invalid = []
        if self.data_root.exists():
            for path in self.data_root.rglob("*"):
                if not path.is_file():
                    continue
                if ".corrupt-" in path.name:
                    corrupt_files.append(str(path.relative_to(self.workspace_root)))
                elif path.name.endswith((".bak.1", ".bak.2")):
                    backup_files.append(str(path.relative_to(self.workspace_root)))
                elif path.suffix.lower() == ".json" and not any(
                    part in self.EXCLUDED_PARTS for part in path.parts
                ):
                    try:
                        json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        invalid.append(
                            {
                                "path": str(path.relative_to(self.workspace_root)),
                                "error": str(exc),
                            }
                        )
        db_checks = []
        for path in self.data_root.rglob("*"):
            if not path.is_file() or not self._is_sqlite(path):
                continue
            try:
                with closing(
                    sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
                ) as db:
                    check = db.execute("PRAGMA quick_check").fetchone()
                db_checks.append(
                    {
                        "path": str(path.relative_to(self.workspace_root)),
                        "ok": bool(check and check[0] == "ok"),
                        "result": check[0] if check else "unknown",
                    }
                )
            except sqlite3.Error as exc:
                db_checks.append(
                    {
                        "path": str(path.relative_to(self.workspace_root)),
                        "ok": False,
                        "result": str(exc),
                    }
                )
        states = json_state_diagnostics()
        read_only = [row for row in states if row.get("status") == "read_only"]
        latest = self.latest_snapshot()
        healthy = not invalid and not corrupt_files and not read_only and all(
            item["ok"] for item in db_checks
        )
        return {
            "ok": healthy,
            "checked_at": _now(),
            "snapshot_policy": self.retention_policy(),
            "json_states": states,
            "read_only_files": read_only,
            "invalid_json": invalid,
            "corrupt_copies": sorted(corrupt_files),
            "sidecar_backups": sorted(backup_files),
            "sqlite_checks": db_checks,
            "latest_snapshot": latest,
            "snapshot_count": len(self.list_snapshots(limit=200)),
        }
