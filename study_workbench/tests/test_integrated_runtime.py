"""Contracts for the study runtime bundled with the project."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import server  # noqa: E402


class IntegratedStudyRuntimeTests(unittest.TestCase):
    def test_required_runtime_assets_are_present_in_checkout(self):
        root = server.BUNDLED_SKILL_DIR
        required = (
            root / "scripts" / "generate_html.py",
            root / "scripts" / "collins_dict.py",
            root / "assets" / "study.js",
            root / "assets" / "study.css",
            root / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.js",
            root / "dict" / "柯林斯高阶英汉词典.mdx.browser-index.json.gz",
        )
        for path in required:
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), path)
                self.assertGreater(path.stat().st_size, 0, path)

    def test_renderer_uses_project_bundle_instead_of_host_environment(self):
        with patch.dict(
            os.environ,
            {"ENGLISH_STUDY_SKILL_DIR": "/tmp/external-codex-skill"},
        ):
            self.assertEqual(
                server._locate_skill_dir(),
                server.BUNDLED_SKILL_DIR.resolve(),
            )
        self.assertEqual(
            server.RENDERER.skill_dir,
            server.BUNDLED_SKILL_DIR.resolve(),
        )
        self.assertEqual(
            server.HTML_EXPORT.skill_dir,
            server.BUNDLED_SKILL_DIR.resolve(),
        )

    def test_server_has_no_personal_skill_lookup(self):
        source = (APP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("ENGLISH_STUDY_SKILL_DIR", source)
        self.assertNotIn("Path.home()", source)
        self.assertNotIn(".codex", source)
        self.assertNotIn(".Codex", source)


if __name__ == "__main__":
    unittest.main()
