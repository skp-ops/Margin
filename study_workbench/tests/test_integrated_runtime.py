"""Contracts for the study runtime bundled with the project."""

from __future__ import annotations

import os
import re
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


class LauncherContractTests(unittest.TestCase):
    def test_launcher_default_port_matches_server_and_documentation(self):
        workspace = APP_DIR.parent
        launcher = (workspace / "launch.sh").read_text(encoding="utf-8")
        launcher_port = re.search(
            r'WORKBENCH_PORT="\$\{WORKBENCH_PORT:-(\d+)\}"', launcher
        )
        self.assertIsNotNone(launcher_port, "launch.sh must set a default port")
        port = launcher_port.group(1)

        server_source = (APP_DIR / "server.py").read_text(encoding="utf-8")
        server_port = re.search(
            r'"--port",\s*type=int,\s*default=(\d+)', server_source
        )
        self.assertIsNotNone(server_port, "server.py must declare a default port")
        self.assertEqual(port, server_port.group(1))

        # A launcher on another port would start a second instance next to a
        # running one and send readers to an address nothing serves.
        for readme in (workspace / "README.md", APP_DIR / "README.md"):
            with self.subTest(readme=readme.name):
                self.assertIn(
                    f"http://127.0.0.1:{port}", readme.read_text(encoding="utf-8")
                )

    def test_launcher_keeps_lf_line_endings(self):
        raw = (APP_DIR.parent / "launch.sh").read_bytes()
        self.assertNotIn(b"\r\n", raw)
        attributes = (APP_DIR.parent / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.sh text eol=lf", attributes)


if __name__ == "__main__":
    unittest.main()
