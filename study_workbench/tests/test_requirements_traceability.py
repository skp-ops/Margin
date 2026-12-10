"""Validate that every product requirement points at executable tests.

The JSON matrix is intentionally small enough to review and strict enough to
prevent dead test IDs. It also verifies that every forward contract in
``test_contracts_*.py`` is mapped exactly once and carries an explicit expected
failure marker until the feature is actually implemented.
"""

from __future__ import annotations

import ast
import json
import re
import unittest
from collections import Counter
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = APP_DIR / "tests"
MATRIX_PATH = TESTS_DIR / "requirements_matrix.json"
EXPECTED_TITLES = {
    "R01": "统一学习档案与状态中心",
    "R02": "稳定文章身份",
    "R03": "数据备份、损坏恢复与回收区",
    "R04": "今日学习计划与复习闭环",
    "R05": "能力测试下线与等级经验",
    "R06": "前端模块化与可访问性",
    "R07": "本地端口安全、密钥与成本治理",
    "R08": "文章库索引与聚合性能",
    "R09": "精读批注、段落笔记与高亮",
    "R10": "全文检索与命令面板",
    "R11": "文章内基于原文的问答",
        "R13": "句型产出训练与掌握",
    "R14": "URL、EPUB、RSS 导入流水线",
    "R15": "数据备份、迁移与体检中心",
    "R16": "周目标、复盘点与学习建议",
    "R17": "单篇 HTML 下载与词典选择",
}
EXPECTED_STATUSES = {
    **{f"R{index:02d}": "implemented" for index in range(1, 12)},
    **{f"R{index:02d}": "implemented" for index in range(13, 18)},
}


def load_matrix() -> dict:
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def all_test_rows(matrix: dict) -> list[tuple[str, dict, dict]]:
    return [
        (requirement["id"], requirement, row)
        for requirement in matrix["requirements"]
        for row in requirement["tests"]
    ]


def contract_test_nodes() -> dict[str, bool]:
    """Map node IDs to whether the method is explicitly expected to fail."""

    nodes: dict[str, bool] = {}
    for path in sorted(TESTS_DIR.glob("test_contracts_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        relative = path.relative_to(APP_DIR).as_posix()
        for class_node in (
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef)
        ):
            for function in (
                node
                for node in class_node.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")
            ):
                decorators = {
                    ast.unparse(decorator)
                    for decorator in function.decorator_list
                }
                node_id = f"{relative}::{class_node.name}::{function.name}"
                nodes[node_id] = any(
                    decorator.endswith(".expectedFailure")
                    for decorator in decorators
                )
    return nodes


class RequirementMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.matrix = load_matrix()

    def test_matrix_has_exactly_sixteen_unique_requirements_in_order(self):
        requirements = self.matrix["requirements"]
        self.assertEqual(len(requirements), 16)
        ids = [requirement["id"] for requirement in requirements]
        self.assertEqual(
            ids,
            [f"R{index:02d}" for index in range(1, 12)]
            + [f"R{index:02d}" for index in range(13, 18)],
        )
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            {requirement["id"]: requirement["title"] for requirement in requirements},
            EXPECTED_TITLES,
        )

    def test_each_requirement_has_acceptance_and_an_honest_status(self):
        status_counts = Counter()
        for requirement in self.matrix["requirements"]:
            requirement_id = requirement["id"]
            status = requirement["implementation_status"]
            status_counts[status] += 1
            self.assertEqual(status, EXPECTED_STATUSES[requirement_id])
            self.assertIn(status, {"implemented", "partial", "not_started"})
            self.assertTrue(requirement["acceptance"], requirement_id)
            self.assertTrue(requirement["tests"], requirement_id)
            states = [row["state"] for row in requirement["tests"]]
            self.assertTrue(
                set(states) <= {"passing", "pending_contract"},
                requirement_id,
            )
            if status == "implemented":
                self.assertIn("passing", states, requirement_id)
                self.assertNotIn("pending_contract", states, requirement_id)
            elif status == "partial":
                self.assertIn("passing", states, requirement_id)
                self.assertIn("pending_contract", states, requirement_id)
            else:
                self.assertEqual(set(states), {"pending_contract"}, requirement_id)
                self.assertEqual(requirement["implementation_paths"], [], requirement_id)
        self.assertEqual(
            status_counts,
            Counter({"implemented": 16}),
        )

    def test_every_test_reference_resolves_to_a_real_test_node(self):
        seen = Counter()
        for requirement_id, _requirement, row in all_test_rows(self.matrix):
            test_id = row["id"]
            seen[test_id] += 1
            path_text, marker = test_id.split("::", 1)
            path = APP_DIR / path_text
            self.assertTrue(path.is_file(), f"{requirement_id}: {path_text}")
            source = path.read_text(encoding="utf-8")
            if path.suffix == ".py":
                parts = marker.split("::")
                self.assertEqual(len(parts), 2, test_id)
                class_name, method_name = parts
                self.assertRegex(source, rf"(?m)^class\s+{re.escape(class_name)}\b")
                self.assertRegex(
                    source,
                    rf"(?m)^\s+def\s+{re.escape(method_name)}\s*\(",
                )
            else:
                self.assertIn(f'test("{marker}"', source)
        duplicates = {
            test_id: count
            for test_id, count in seen.items()
            if count > 1
        }
        self.assertEqual(duplicates, {})

    def test_every_forward_contract_is_mapped_once_with_expected_failure(self):
        discovered = contract_test_nodes()
        mapped = {
            row["id"]: row["state"]
            for _requirement_id, _requirement, row in all_test_rows(self.matrix)
            if row["id"].startswith("tests/test_contracts_")
        }
        self.assertEqual(set(mapped), set(discovered))
        for node_id, expected_failure in discovered.items():
            expected_state = "pending_contract" if expected_failure else "passing"
            self.assertEqual(mapped[node_id], expected_state, node_id)

        pending = [
            node_id
            for node_id, expected_failure in discovered.items()
            if expected_failure
        ]
        self.assertEqual(len(pending), 0)

    def test_source_paths_in_matrix_exist_and_runtime_data_paths_are_not_required(self):
        for requirement in self.matrix["requirements"]:
            for relative in requirement["implementation_paths"]:
                if relative.startswith("data/"):
                    continue
                self.assertTrue(
                    (APP_DIR / relative).exists(),
                    f"{requirement['id']}: missing {relative}",
                )


if __name__ == "__main__":
    unittest.main()
