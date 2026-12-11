"""Architecture guard for the ``workbench`` runtime package.

The package layout is only useful if the dependency direction is enforced.
These tests are pure AST checks: they never import the runtime, so they stay
fast and side-effect free, and they fail the build when a change quietly
re-introduces the flat layout or a forbidden dependency edge.
"""

from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = APP_DIR / "workbench"
BUDGET_PATH = Path(__file__).resolve().parent / "architecture_budget.json"

# Only the process entry points may live next to the package. Everything else
# belongs to a package under ``workbench/``.
ROOT_ENTRY_POINTS = {"server.py", "launch_server.py"}

# package -> packages it is allowed to import
ALLOWED_PACKAGE_IMPORTS = {
    # workbench/__init__.py must stay import-free: re-exporting modules there
    # would hide the real dependency edges from this check.
    "root": set(),
    "core": set(),
    "llm": {"core"},
    "platform": {"core"},
    "search": {"core"},
    "notes": {"core"},
    "learner": {"core"},
    "library": {"core", "llm"},
    "jobs": {"core", "llm"},
    "qa": {"core", "llm", "notes"},
    "app": {"core", "llm", "platform", "search", "notes", "learner", "library", "jobs", "qa"},
    "render": {"core", "library"},
    "api": {
        "app",
        "core",
        "llm",
        "platform",
        "render",
        "search",
        "notes",
        "learner",
        "library",
        "jobs",
        "qa",
    },
}

# The entry points compose the package; the package must never import them back.
FORBIDDEN_MODULE_NAMES = {"server", "launch_server"}


def runtime_modules() -> list[Path]:
    return sorted(
        path
        for path in PACKAGE_DIR.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def package_of(path: Path) -> str:
    if path == PACKAGE_DIR / "__init__.py":
        return "root"
    return path.relative_to(PACKAGE_DIR).parts[0]


def imported_modules(tree: ast.AST) -> set[str]:
    """Return every module name imported statically or through importlib."""

    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                names.add("." * node.level + (node.module or ""))
            elif node.module:
                names.add(node.module)
        elif isinstance(node, ast.Call):
            func = node.func
            called = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr if isinstance(func, ast.Attribute) else ""
            )
            if called in {"import_module", "__import__"} and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    names.add(first.value)
    return names


def touches_sys_path(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "path"
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
        ):
            return True
    return False


class RootLayoutTests(unittest.TestCase):
    def test_root_directory_only_contains_entry_points(self):
        stray = sorted(
            path.name
            for path in APP_DIR.glob("*.py")
            if path.name not in ROOT_ENTRY_POINTS
        )
        self.assertEqual(
            stray,
            [],
            "move runtime modules into a package under workbench/ instead of "
            "adding flat modules next to server.py",
        )

    def test_every_package_directory_has_an_init_module(self):
        missing = [
            str(path.relative_to(APP_DIR))
            for path in PACKAGE_DIR.rglob("*")
            if path.is_dir()
            and "__pycache__" not in path.parts
            and not (path / "__init__.py").is_file()
        ]
        self.assertEqual(missing, [])

    def test_entry_points_exist(self):
        for name in sorted(ROOT_ENTRY_POINTS):
            with self.subTest(entry_point=name):
                self.assertTrue((APP_DIR / name).is_file(), name)


class DependencyDirectionTests(unittest.TestCase):
    def test_packages_only_import_allowed_packages(self):
        violations: list[str] = []
        for path in runtime_modules():
            own = package_of(path)
            allowed = ALLOWED_PACKAGE_IMPORTS[own]
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for module in sorted(imported_modules(tree)):
                if not module.startswith("workbench."):
                    continue
                target = module.split(".")[1]
                if target == own or target in allowed:
                    continue
                violations.append(
                    f"{path.relative_to(APP_DIR)}: {own} -> {target} ({module})"
                )
        self.assertEqual(violations, [], "forbidden package dependency edges")

    def test_runtime_never_imports_the_entry_points(self):
        violations: list[str] = []
        for path in runtime_modules():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for module in sorted(imported_modules(tree)):
                head = module.split(".")[0]
                if head in FORBIDDEN_MODULE_NAMES:
                    violations.append(f"{path.relative_to(APP_DIR)} imports {module}")
        self.assertEqual(violations, [], "the package must not depend on server.py")

    def test_runtime_never_manipulates_sys_path(self):
        offenders = [
            str(path.relative_to(APP_DIR))
            for path in runtime_modules()
            if touches_sys_path(
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            )
        ]
        self.assertEqual(
            offenders,
            [],
            "only the entry point may extend sys.path (for the bundled renderer)",
        )

    def test_no_relative_imports_escape_the_package(self):
        offenders: list[str] = []
        for path in runtime_modules():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level > 2:
                    offenders.append(
                        f"{path.relative_to(APP_DIR)}:{node.lineno} level={node.level}"
                    )
        self.assertEqual(offenders, [])


class ModuleSizeBudgetTests(unittest.TestCase):
    """Ratchet: modules may shrink, but they may not silently grow again."""

    def test_modules_do_not_exceed_the_recorded_budget(self):
        budget = json.loads(BUDGET_PATH.read_text(encoding="utf-8"))["modules"]
        grown: list[str] = []
        tracked = [path for path in runtime_modules() if path.name != "__init__.py"]
        tracked.append(APP_DIR / "server.py")
        for path in tracked:
            relative = path.relative_to(APP_DIR).as_posix()
            if relative not in budget:
                grown.append(f"{relative} is not listed in {BUDGET_PATH.name}")
                continue
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if lines > budget[relative]:
                grown.append(f"{relative}: {lines} lines > budget {budget[relative]}")
        self.assertEqual(
            grown,
            [],
            "split the module instead of growing it; update the budget only "
            "when a module is deliberately restructured",
        )


if __name__ == "__main__":
    unittest.main()
