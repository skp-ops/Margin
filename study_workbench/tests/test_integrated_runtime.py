"""Contracts for the study runtime bundled with the project."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import workbench.learner.retest as retest  # noqa: E402
import workbench.render.renderer as renderer_module  # noqa: E402
import server  # noqa: E402
from workbench.core.paths import BUNDLED_SKILL_DIR


class IntegratedStudyRuntimeTests(unittest.TestCase):
    def test_required_runtime_assets_are_present_in_checkout(self):
        root = BUNDLED_SKILL_DIR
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
                renderer_module.locate_skill_dir(),
                BUNDLED_SKILL_DIR.resolve(),
            )
        self.assertEqual(
            server.CTX.renderer.skill_dir,
            BUNDLED_SKILL_DIR.resolve(),
        )
        self.assertEqual(
            server.CTX.html_export.skill_dir,
            BUNDLED_SKILL_DIR.resolve(),
        )

    def test_server_has_no_personal_skill_lookup(self):
        source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                APP_DIR / "server.py",
                APP_DIR / "workbench" / "render" / "renderer.py",
            )
        )
        self.assertNotIn("ENGLISH_STUDY_SKILL_DIR", source)
        self.assertNotIn("Path.home()", source)
        self.assertNotIn(".codex", source)
        self.assertNotIn(".Codex", source)


class RetestParityTests(unittest.TestCase):
    """The re-test must see the same exercise ids and answers as the page."""

    @staticmethod
    def _renderer_module():
        scripts_dir = str(BUNDLED_SKILL_DIR / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        source = BUNDLED_SKILL_DIR / "scripts" / "generate_html.py"
        spec = importlib.util.spec_from_file_location(
            "periodical_generate_html_retest_parity", source
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _study() -> dict:
        return {
            "meta": {"title_en": "Parity", "title_cn": "一致性"},
            "paragraphs": [
                {
                    "index": 1,
                    "exercises": [
                        {
                            "type": "choice",
                            "prompt_cn": "选择 1",
                            "prompt_en": "Item 1",
                            "options": ["reduce", "expand", "ignore"],
                            "answer": "B",
                            "explanation": "解析 1",
                        },
                        {
                            "type": "cloze",
                            "prompt_cn": "填空",
                            "answer_en": "answer",
                        },
                    ],
                    "c2e_practice": [
                        {"prompt_cn": "翻译", "answer_en": "translation"}
                    ],
                },
                {
                    "index": 2,
                    "exercises": [
                        {
                            "type": "choice",
                            "prompt_cn": "选择 2",
                            "options": ["a", "b", "c", "d"],
                            "answer": "D",
                        }
                    ],
                },
            ],
            "exercises": [
                {
                    "type": "choice",
                    "prompt_cn": "文章级选择",
                    "options": ["x", "y", "z"],
                    "answer": "A",
                }
            ],
        }

    def test_retest_ids_and_answers_match_the_study_renderer(self):
        renderer = self._renderer_module()
        data = self._study()
        rendered = renderer.collect_exercises(data)
        mirrored = retest.collect_exercises(data)
        self.assertEqual(
            [item["_id"] for item in mirrored],
            [item["_id"] for item in rendered],
        )
        self.assertEqual(
            [item["_id"] for item in mirrored],
            ["exercise-1", "exercise-2", "exercise-3", "exercise-4", "exercise-5"],
        )

        questions = {row["exercise_id"]: row for row in retest.build_questions(data, 10)}
        self.assertEqual(sorted(questions), ["exercise-1", "exercise-4", "exercise-5"])
        for item in rendered:
            if item.get("type") != "choice":
                continue
            expected = {
                row["label"]: row["correct"] for row in renderer.option_rows(item)
            }
            question = questions[item["_id"]]
            correct = [option["id"] for option in question["options"] if expected[option["id"]]]
            self.assertEqual([question["answer"]], correct)
            self.assertNotIn("answer", retest.public_questions([question])[0])


class RendererMarkupTests(unittest.TestCase):
    """The study page keeps QA wire indexes while section filtering is 1-based."""

    def _render(self, study: dict) -> str:
        module = RetestParityTests._renderer_module()
        return module.build_html(study, "", "none", "", "")

    @staticmethod
    def _paragraphs(count: int) -> list[dict]:
        return [
            {
                "index": index,
                "topic": f"主题 {index}",
                "en": f"Sentence number {index} continues with more words. " * 3,
                "cn": f"译文 {index}",
                "reading_note": "",
                "vocab": [],
                "short_sentences": [],
                "grammar": [],
                "exercises": [],
                "c2e_practice": [],
            }
            for index in range(1, count + 1)
        ]

    def test_reading_cards_carry_wire_and_display_paragraph_positions(self):
        study = {
            "meta": {"title_en": "Positions", "title_cn": "位置"},
            "paragraphs": self._paragraphs(3),
        }
        html = self._render(study)
        for position in range(3):
            self.assertIn(f'data-paragraph="{position}"', html)
            self.assertIn(f'data-paragraph-index="{position + 1}"', html)
        # The 1-based display index must never leak into the wire position.
        self.assertNotIn('data-paragraph="3"', html)

    def test_chapter_nav_renders_blocks_for_sectioned_studies(self):
        study = {
            "meta": {"title_en": "Sections", "title_cn": "分章"},
            "paragraphs": self._paragraphs(6),
            "sections": [
                {"title": "Chapter 1", "start": 1, "end": 3},
                {"title": "Part II", "start": 4, "end": 6},
            ],
        }
        html = self._render(study)
        self.assertIn('class="chapter-nav"', html)
        self.assertIn("第一章", html)
        self.assertIn("第二部", html)
        self.assertIn('data-section-index="0"', html)
        self.assertIn('data-section-index="1"', html)
        self.assertIn('data-section-start="1"', html)
        self.assertIn('data-section-end="3"', html)
        self.assertIn('data-section-start="4"', html)
        self.assertIn('data-section-end="6"', html)
        self.assertIn("第 1–3 段", html)
        self.assertIn("第 4–6 段", html)
        self.assertEqual(html.count('class="chapter-block'), 2)
        self.assertEqual(html.count('class="chapter-block active"'), 1)
        self.assertEqual(html.count("data-section-index="), 2)

    def test_nine_sections_render_nine_page_buttons(self):
        sections = [
            {"title": title, "start": index, "end": index}
            for index, title in enumerate(
                [
                    "Chapter 1",
                    "Chapter 1",
                    "Chapter 2",
                    "Chapter 3",
                    "Chapter 3",
                    "Chapter 4",
                    "Chapter 5",
                    "Chapter 10",
                    "Chapter 6",
                ],
                start=1,
            )
        ]
        study = {
            "meta": {"title_en": "Nine pages", "title_cn": "九页"},
            "paragraphs": self._paragraphs(9),
            "sections": sections,
        }
        html = self._render(study)
        self.assertEqual(html.count('class="chapter-block'), 9)
        self.assertEqual(html.count("data-section-index="), 9)
        for label in "一二三四五六七八九":
            self.assertEqual(html.count(f"<b>第{label}章</b>"), 1)
        self.assertNotIn("<b>第十章</b>", html)
        self.assertIn("第九章", html)
        self.assertIn("sectionReadRatios", html)
        self.assertIn("progressBar.dataset.progress", html)

    def test_section_filters_have_paragraph_anchors_on_every_study_view(self):
        study = {
            "meta": {"title_en": "Anchors", "title_cn": "锚点"},
            "paragraphs": self._paragraphs(2),
            "sections": [
                {"title": "Chapter 1", "start": 1, "end": 1},
                {"title": "Chapter 2", "start": 2, "end": 2},
            ],
            "vocab_summary": {"notes": "", "extra_items": []},
        }
        first, second = study["paragraphs"]
        first["vocab"] = [
            {"term": "alpha", "meaning": "甲", "kind": "word", "tier": "must_master"}
        ]
        second["vocab"] = [
            {"term": "beta", "meaning": "乙", "kind": "word", "tier": "must_master"}
        ]
        first["exercises"] = [
            {
                "type": "choice",
                "question": "Which word belongs to paragraph one?",
                "options": ["alpha", "beta", "gamma"],
                "answer": "A",
            }
        ]
        second["exercises"] = [
            {
                "type": "choice",
                "stem_cn": "哪一个词属于第二段？",
                "options": ["alpha", "beta", "gamma"],
                "answer": "B",
            }
        ]
        html = self._render(study)
        self.assertIn(
            'class="analysis-card" data-kind="vocab-word" data-paragraph-index="1"',
            html,
        )
        self.assertIn(
            'class="analysis-card" data-kind="vocab-word" data-paragraph-index="2"',
            html,
        )
        self.assertIn("Which word belongs to paragraph one?", html)
        self.assertIn("哪一个词属于第二段？", html)
        self.assertIn('data-tab-count="practice"', html)
        self.assertIn('data-practice-count="all"', html)

    def test_chapter_nav_hidden_without_sections(self):
        study = {
            "meta": {"title_en": "Plain", "title_cn": "普通"},
            "paragraphs": self._paragraphs(3),
        }
        self.assertNotIn('class="chapter-nav"', self._render(study))

    def test_legacy_long_study_gets_fallback_chapters(self):
        study = {
            "meta": {"title_en": "Legacy", "title_cn": "旧长文"},
            "paragraphs": self._paragraphs(5),
            "_workspace": {"source_text_words": 78_000},
        }
        html = self._render(study)
        self.assertIn('class="chapter-nav"', html)
        self.assertIn("第一章", html)
        self.assertIn("第五章", html)
        self.assertIn("第 1–1 段", html)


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
