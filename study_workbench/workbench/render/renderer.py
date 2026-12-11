"""Bundled study renderer and study-page bridge injection.

The renderer loads the project-bundled ``skill/english-periodical-study``
runtime without writing HTML files. The entry point must never be imported
here; module loading goes through ``importlib`` specs so ``sys.path`` stays
untouched (an architecture rule for ``workbench/**``).
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from workbench.core.paths import BUNDLED_SKILL_DIR


def locate_skill_dir() -> Path | None:
    """Return the renderer bundled with this checkout.

    Study rendering must not depend on a developer's Codex installation. The
    runtime is versioned with the workbench so downloaded projects behave the
    same on every machine.
    """
    try:
        required = (
            BUNDLED_SKILL_DIR / "scripts" / "generate_html.py",
            BUNDLED_SKILL_DIR / "assets" / "study.js",
            BUNDLED_SKILL_DIR / "assets" / "study.css",
        )
        if all(path.is_file() for path in required):
            return BUNDLED_SKILL_DIR.resolve()
    except OSError:
        pass
    return None


class SkillRenderer:
    """Render with the project-bundled study runtime without writing HTML files."""

    def __init__(self) -> None:
        self.skill_dir = locate_skill_dir()
        self._module: Any = None
        self._lock = threading.Lock()
        self._render_cache: OrderedDict[tuple[str, int, int, str, str], str] = OrderedDict()
        self._render_cache_limit = 32
        self.error = ""
        if not self.skill_dir:
            self.error = "项目内置精读渲染器不完整。"

    @property
    def dictionary_script(self) -> Path | None:
        if not self.skill_dir:
            return None
        candidates = [
            self.skill_dir / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.js",
            self.skill_dir / "dict" / "collins.sqlite.browser-index.js",
        ]
        for path in candidates:
            try:
                if path.exists():
                    return path
            except OSError:
                continue
        return None

    def _load_module(self):
        if self._module is not None:
            return self._module
        if not self.skill_dir:
            raise RuntimeError(self.error)
        with self._lock:
            if self._module is not None:
                return self._module
            scripts_dir = self.skill_dir / "scripts"
            self._preload_script_modules(scripts_dir)
            source = scripts_dir / "generate_html.py"
            spec = importlib.util.spec_from_file_location("periodical_generate_html", source)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"无法载入精读渲染器：{source}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            self._module = module
            return module

    @staticmethod
    def _preload_script_modules(scripts_dir: Path) -> None:
        """Load script siblings by spec so they resolve without sys.path edits."""
        for name in ("collins_dict",):
            sibling = scripts_dir / f"{name}.py"
            if not sibling.is_file() or name in sys.modules:
                continue
            spec = importlib.util.spec_from_file_location(name, sibling)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)

    def render(self, data: dict) -> str:
        module = self._load_module()
        dictionary = self.dictionary_script
        if dictionary:
            return module.build_html(
                data,
                dictionary_mode="external",
                dictionary_source_path=str(dictionary),
                dictionary_source_url="/api/dictionary.js",
            )
        return module.build_html(data, dictionary_mode="none")

    def get_cached(self, key: tuple[str, int, int, str, str]) -> str | None:
        with self._lock:
            cached = self._render_cache.get(key)
            if cached is not None:
                self._render_cache.move_to_end(key)
            return cached

    def put_cached(self, key: tuple[str, int, int, str, str], html_text: str) -> None:
        with self._lock:
            self._render_cache[key] = html_text
            self._render_cache.move_to_end(key)
            while len(self._render_cache) > self._render_cache_limit:
                self._render_cache.popitem(last=False)


