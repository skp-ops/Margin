from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from workbench.notes.annotations import AnnotationError, AnnotationManager  # noqa: E402


def article_payload() -> dict:
    return {
        "meta": {
            "title_en": "Annotation contract article",
            "title_cn": "批注契约文章",
            "source": "Contract Journal / 2026-12-08",
        },
        "paragraphs": [
            {
                "index": 1,
                "en": (
                    "The policy was designed to mitigate a visible risk. "
                    "A careful reader notices how the argument changes direction."
                ),
                "cn": "这项政策旨在缓解风险。细心的读者会注意论证的转折。",
            },
            {
                "index": 2,
                "en": "Evidence should remain attached to the claim it supports.",
                "cn": "证据应始终与它所支持的论点相连。",
            },
        ],
    }


class AnnotationManagerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.manager = AnnotationManager(self.root)
        self.article = article_payload()
        self.article_uid = "art_annotation_contract"

    def tearDown(self):
        self.temporary.cleanup()

    def test_create_persist_and_reanchor_after_text_shift(self):
        created = self.manager.create(
            {
                "article_uid": self.article_uid,
                "paragraph_index": 0,
                "quote": "A careful reader notices how the argument changes direction.",
                "start_offset": 55,
                "end_offset": 113,
                "text_kind": "en",
                "color": "turn",
                "note": "转折句。",
                "tags": ["argument"],
            },
            self.article,
        )
        self.assertEqual(created["anchor_status"], "active")
        self.assertTrue(created["annotation_id"].startswith("ann_"))

        reloaded = AnnotationManager(self.root)
        rows = reloaded.list_for_article(self.article_uid, self.article)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["note"], "转折句。")

        self.article["paragraphs"][0]["en"] = (
            "A short added preface. " + self.article["paragraphs"][0]["en"]
        )
        relocated = reloaded.list_for_article(self.article_uid, self.article)[0]
        self.assertGreater(relocated["start_offset"], 55)
        self.assertEqual(relocated["anchor_status"], "relocated")
        self.assertEqual(
            self.article["paragraphs"][0]["en"][
                relocated["start_offset"] : relocated["end_offset"]
            ],
            relocated["quote"],
        )

    def test_missing_quote_is_kept_as_needs_relocation_and_export_is_markdown(self):
        created = self.manager.create(
            {
                "article_uid": self.article_uid,
                "paragraph_index": 0,
                "quote": "The policy was designed to mitigate a visible risk.",
                "start_offset": 0,
                "end_offset": 52,
                "color": "evidence",
                "note": "政策目标。",
                "tags": ["policy", "risk"],
            },
            self.article,
        )
        self.article["paragraphs"][0]["en"] = (
            "The paragraph was replaced and no longer contains the selected quote."
        )
        stale = self.manager.list_for_article(self.article_uid, self.article)
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["annotation_id"], created["annotation_id"])
        self.assertEqual(stale[0]["anchor_status"], "needs_relocation")
        self.assertEqual(
            stale[0]["quote"],
            "The policy was designed to mitigate a visible risk.",
        )

        markdown = self.manager.export_markdown(self.article_uid, self.article)
        self.assertIn("# 批注：Annotation contract article", markdown)
        self.assertIn("Contract Journal / 2026-12-08", markdown)
        self.assertIn("> The policy was designed to mitigate a visible risk.", markdown)
        self.assertIn("政策目标。", markdown)
        self.assertIn("待重新定位", markdown)
        self.assertIn("`policy`", markdown)

    def test_update_delete_and_automatic_reanchor(self):
        created = self.manager.create(
            {
                "article_uid": self.article_uid,
                "paragraph_index": 1,
                "quote": "Evidence should remain attached to the claim it supports.",
                "start_offset": 0,
                "end_offset": 57,
                "color": "argument",
                "note": "证据关系。",
            },
            self.article,
        )
        updated = self.manager.update(
            created["annotation_id"],
            {
                "quote": "claim it supports",
                "note": "把证据和主张绑定。",
                "color": "evidence",
                "tags": ["evidence", "claim"],
            },
            self.article,
        )
        self.assertEqual(updated["color"], "evidence")
        self.assertEqual(updated["anchor_status"], "active")
        self.assertEqual(
            self.article["paragraphs"][1]["en"][
                updated["start_offset"] : updated["end_offset"]
            ],
            "claim it supports",
        )

        deleted = self.manager.delete(created["annotation_id"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(
            self.manager.list_for_article(self.article_uid, self.article),
            [],
        )
        with self.assertRaises(AnnotationError):
            self.manager.delete(created["annotation_id"])

    def test_validation_rejects_missing_quote_bad_color_and_unsafe_ranges(self):
        with self.assertRaises(AnnotationError):
            self.manager.create(
                {
                    "article_uid": self.article_uid,
                    "paragraph_index": 0,
                    "quote": "This sentence is not in the article.",
                    "start_offset": 0,
                    "end_offset": 38,
                    "color": "argument",
                },
                self.article,
            )
        with self.assertRaises(AnnotationError):
            self.manager.create(
                {
                    "article_uid": self.article_uid,
                    "paragraph_index": 0,
                    "quote": "The policy was designed",
                    "start_offset": 0,
                    "end_offset": 26,
                    "color": "red-only",
                },
                self.article,
            )
        with self.assertRaises(AnnotationError):
            self.manager.create(
                {
                    "article_uid": self.article_uid,
                    "paragraph_index": 99,
                    "quote": "The policy was designed",
                    "start_offset": 0,
                    "end_offset": 26,
                    "color": "argument",
                },
                self.article,
            )

    def test_tags_accept_chinese_commas_and_overlapping_highlights_are_rejected(self):
        created = self.manager.create(
            {
                "article_uid": self.article_uid,
                "paragraph_index": 0,
                "quote": "The policy was designed to mitigate a visible risk.",
                "start_offset": 0,
                "end_offset": 52,
                "color": "argument",
                "note": "政策目标。",
                "tags": "论证，政策, 论证",
            },
            self.article,
        )
        self.assertEqual(created["tags"], ["论证", "政策"])
        with self.assertRaisesRegex(AnnotationError, "已有批注") as raised:
            self.manager.create(
                {
                    "article_uid": self.article_uid,
                    "paragraph_index": 0,
                    "quote": "policy was designed to mitigate",
                    "start_offset": 4,
                    "end_offset": 36,
                    "color": "evidence",
                    "note": "重复区间。",
                },
                self.article,
            )
        self.assertEqual(raised.exception.status, 409)


if __name__ == "__main__":
    unittest.main()
