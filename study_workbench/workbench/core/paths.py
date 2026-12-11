"""Project path anchors shared by the entry point and the runtime package.

Every module resolves project files through these constants instead of its own
``Path(__file__)``. Moving a module between packages therefore cannot silently
change which directory it reads from or writes to.
"""

from __future__ import annotations

from pathlib import Path

# workbench/core/paths.py -> core -> workbench -> study_workbench
APP_DIR = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = APP_DIR.parent
WEB_ROOT = APP_DIR / "web"
DATA_ROOT = WORKSPACE_ROOT / "data"
STUDY_DIR = DATA_ROOT / "studies"
WORKSPACE_SETTINGS_FILE = DATA_ROOT / "workspace.json"
BUNDLED_SKILL_DIR = APP_DIR / "skill" / "english-periodical-study"
RUNTIME_PACKAGE_DIR = APP_DIR / "workbench"

__all__ = [
    "APP_DIR",
    "BUNDLED_SKILL_DIR",
    "DATA_ROOT",
    "RUNTIME_PACKAGE_DIR",
    "STUDY_DIR",
    "WEB_ROOT",
    "WORKSPACE_ROOT",
    "WORKSPACE_SETTINGS_FILE",
]
