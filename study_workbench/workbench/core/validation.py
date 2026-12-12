"""Path-level study validation and safe local JSON Patch helpers."""

from __future__ import annotations

import copy
import re
from typing import Any

from workbench.core.common import list_value as _as_list, strict_text_value as _text
from workbench.core.exercises import exercise_prompts


def _issue(
    path: str,
    message: str,
    category: str,
    *,
    repairable: bool = True,
    paragraph_index: int | None = None,
) -> dict:
    return {
        "path": path,
        "message": message,
        "category": category,
        "repairable": repairable,
        "paragraph_index": paragraph_index,
    }


def _pointer_escape(value: Any) -> str:
    return str(value).replace("~", "~0").replace("/", "~1")


def _join(path: str, part: Any) -> str:
    return f"{path}/{_pointer_escape(part)}" if path else f"/{_pointer_escape(part)}"


def _validate_meta(meta: Any) -> list[dict]:
    if not isinstance(meta, dict):
        return [_issue("/meta", "meta 必须是对象", "meta", repairable=False)]
    issues: list[dict] = []
    if not _text(meta.get("title_en")) and not _text(meta.get("title_cn")):
        issues.append(_issue("/meta/title_en", "meta 至少需要 title_en 或 title_cn", "meta"))
    for key in ("source", "difficulty", "category", "background", "reading_question"):
        if key in meta and not isinstance(meta.get(key), (str, type(None))):
            issues.append(_issue(f"/meta/{key}", f"meta.{key} 必须是字符串", "meta"))
    if "argument_map" in meta and not isinstance(meta.get("argument_map"), list):
        issues.append(_issue("/meta/argument_map", "meta.argument_map 必须是数组", "meta"))
    return issues


def _valid_choice_answer(answer: Any, options: list[Any]) -> bool:
    if isinstance(answer, bool) or not options:
        return False
    if isinstance(answer, int):
        return 0 <= answer < len(options) or 1 <= answer <= len(options)
    value = _text(answer).upper()
    if value in {chr(65 + index) for index in range(len(options))}:
        return True
    if value.isdigit():
        number = int(value)
        return 0 <= number < len(options) or 1 <= number <= len(options)
    option_values = {
        _text(option.get("text") if isinstance(option, dict) else option).upper()
        for option in options
    }
    return value in option_values


def _validate_exercise(exercise: Any, path: str, *, paragraph_index: int | None = None) -> list[dict]:
    if not isinstance(exercise, dict):
        return [
            _issue(path, "练习必须是对象", "exercises", paragraph_index=paragraph_index)
        ]
    issues: list[dict] = []
    ex_type = _text(exercise.get("type")).lower().replace("-", "_")
    aliases = {
        "multiple_choice": "choice",
        "translation": "c2e",
        "chinese_to_english": "c2e",
        "grammar_correction": "correction",
    }
    ex_type = aliases.get(ex_type, ex_type)
    if not ex_type:
        issues.append(_issue(_join(path, "type"), "练习缺少 type", "exercises", paragraph_index=paragraph_index))
    if not any(exercise_prompts(exercise)):
        issues.append(_issue(_join(path, "prompt_cn"), "练习缺少中文题干", "exercises", paragraph_index=paragraph_index))
    if ex_type == "choice":
        options = _as_list(exercise.get("options"))
        if len(options) not in {3, 4}:
            issues.append(
                _issue(
                    _join(path, "options"),
                    f"选择题需要 3-4 个选项，当前为 {len(options)} 个",
                    "exercises",
                    paragraph_index=paragraph_index,
                )
            )
        answer = exercise.get("answer")
        answer_index = exercise.get("answer_index")
        if answer_index is None:
            answer_index = exercise.get("correct")
        candidate = answer_index if answer_index is not None else answer
        if not _valid_choice_answer(candidate, options):
            issues.append(
                _issue(
                    _join(path, "answer"),
                    "选择题答案缺失或超出选项范围",
                    "exercises",
                    paragraph_index=paragraph_index,
                )
            )
    elif ex_type and ex_type not in {"choice"}:
        if not _text(
            exercise.get("answer_en")
            or exercise.get("reference")
            or exercise.get("answer")
        ):
            issues.append(
                _issue(
                    _join(path, "answer_en"),
                    "练习缺少参考答案",
                    "exercises",
                    paragraph_index=paragraph_index,
                )
            )
    return issues


def _validate_vocab(item: Any, path: str, paragraph_index: int) -> list[dict]:
    if not isinstance(item, dict):
        return [
            _issue(path, "词汇条目必须是对象", "vocab", paragraph_index=paragraph_index)
        ]
    issues: list[dict] = []
    term = _text(item.get("term"))
    if not term:
        issues.append(
            _issue(_join(path, "term"), "词汇条目缺少 term", "vocab", paragraph_index=paragraph_index)
        )
    for key in ("kind", "tier", "pos", "meaning", "example_en", "example_cn"):
        if key in item and not isinstance(item.get(key), (str, type(None))):
            issues.append(
                _issue(
                    _join(path, key),
                    f"词汇字段 {key} 必须是字符串",
                    "vocab",
                    paragraph_index=paragraph_index,
                )
            )
    return issues


def _validate_short_sentence(
    sentence: Any,
    path: str,
    source: str,
    paragraph_index: int,
) -> list[dict]:
    if not isinstance(sentence, dict):
        return [
            _issue(path, "短句条目必须是对象", "short_sentences", paragraph_index=paragraph_index)
        ]
    issues: list[dict] = []
    en = _text(sentence.get("en"))
    if not en:
        issues.append(
            _issue(_join(path, "en"), "短句缺少英文摘录", "short_sentences", paragraph_index=paragraph_index)
        )
    elif source and re.sub(r"\s+", " ", en) not in re.sub(r"\s+", " ", source):
        issues.append(
            _issue(
                _join(path, "en"),
                "短句不是该段英文原文的精确摘录",
                "short_sentences",
                paragraph_index=paragraph_index,
            )
        )
    if not _text(sentence.get("cn")):
        issues.append(
            _issue(_join(path, "cn"), "短句缺少中文释义", "short_sentences", paragraph_index=paragraph_index)
        )
    return issues


def _validate_grammar(item: Any, path: str, paragraph_index: int) -> list[dict]:
    if not isinstance(item, dict):
        return [
            _issue(path, "句式条目必须是对象", "grammar", paragraph_index=paragraph_index)
        ]
    issues: list[dict] = []
    if not _text(item.get("point") or item.get("pattern")):
        issues.append(
            _issue(_join(path, "point"), "句式条目缺少 point", "grammar", paragraph_index=paragraph_index)
        )
    if not _text(item.get("explanation")):
        issues.append(
            _issue(
                _join(path, "explanation"),
                "句式条目缺少 explanation",
                "grammar",
                paragraph_index=paragraph_index,
            )
        )
    return issues


def _validate_paragraph(paragraph: Any, index: int) -> list[dict]:
    path = f"/paragraphs/{index}"
    paragraph_index = index + 1
    if not isinstance(paragraph, dict):
        return [
            _issue(path, f"paragraphs[{index}] 必须是对象", "paragraphs", paragraph_index=paragraph_index)
        ]
    issues: list[dict] = []
    if not _text(paragraph.get("en")):
        issues.append(
            _issue(
                _join(path, "en"),
                f"paragraphs[{index}].en 缺失",
                "paragraphs",
                repairable=False,
                paragraph_index=paragraph_index,
            )
        )
    if not _text(paragraph.get("cn")):
        issues.append(
            _issue(
                _join(path, "cn"),
                f"paragraphs[{index}].cn 缺失",
                "paragraphs",
                paragraph_index=paragraph_index,
            )
        )
    for key in ("index", "topic", "reading_note", "vocab", "short_sentences", "grammar", "exercises", "c2e_practice"):
        if key not in paragraph:
            continue
        expected = list if key in {"vocab", "short_sentences", "grammar", "exercises", "c2e_practice"} else None
        if expected and not isinstance(paragraph.get(key), list):
            issues.append(
                _issue(
                    _join(path, key),
                    f"paragraphs[{index}].{key} 必须是数组",
                    key if key != "c2e_practice" else "exercises",
                    paragraph_index=paragraph_index,
                )
            )
    for item_index, item in enumerate(_as_list(paragraph.get("vocab"))):
        issues.extend(_validate_vocab(item, f"{path}/vocab/{item_index}", paragraph_index))
    source = _text(paragraph.get("en"))
    for item_index, item in enumerate(_as_list(paragraph.get("short_sentences"))):
        issues.extend(
            _validate_short_sentence(
                item,
                f"{path}/short_sentences/{item_index}",
                source,
                paragraph_index,
            )
        )
    for item_index, item in enumerate(_as_list(paragraph.get("grammar"))):
        issues.extend(_validate_grammar(item, f"{path}/grammar/{item_index}", paragraph_index))
    for item_index, item in enumerate(_as_list(paragraph.get("exercises"))):
        issues.extend(
            _validate_exercise(
                item,
                f"{path}/exercises/{item_index}",
                paragraph_index=paragraph_index,
            )
        )
    for item_index, item in enumerate(_as_list(paragraph.get("c2e_practice"))):
        issues.extend(
            _validate_exercise(
                item,
                f"{path}/c2e_practice/{item_index}",
                paragraph_index=paragraph_index,
            )
        )
    return issues


def validate_study_fields(data: Any) -> list[dict]:
    """Validate a parsed study object and return path-addressed field errors."""
    if not isinstance(data, dict):
        return [_issue("", "顶层必须是 JSON 对象", "root", repairable=False)]
    issues = _validate_meta(data.get("meta"))
    paragraphs = data.get("paragraphs")
    if not isinstance(paragraphs, list) or not paragraphs:
        return issues + [
            _issue("/paragraphs", "paragraphs 必须是非空数组", "paragraphs", repairable=False)
        ]
    for index, paragraph in enumerate(paragraphs):
        issues.extend(_validate_paragraph(paragraph, index))
    for index, exercise in enumerate(_as_list(data.get("exercises"))):
        issues.extend(_validate_exercise(exercise, f"/exercises/{index}"))
    return issues


def _parse_pointer(path: str) -> list[str]:
    if not isinstance(path, str) or (path and not path.startswith("/")):
        raise ValueError("Patch path 必须是非空 JSON Pointer")
    if not path:
        return []
    return [part.replace("~1", "/").replace("~0", "~") for part in path[1:].split("/")]


def _pointer_get(document: Any, path: str) -> Any:
    current = document
    for part in _parse_pointer(path):
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(path)
    return current


def _pointer_parent(document: Any, path: str) -> tuple[Any, str]:
    parts = _parse_pointer(path)
    if not parts:
        raise ValueError("不允许替换整个 JSON 根对象")
    current = document
    for part in parts[:-1]:
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(path)
    return current, parts[-1]


def _copy_json(value: Any) -> Any:
    return copy.deepcopy(value)


def _apply_one(document: Any, operation: dict) -> Any:
    op = _text(operation.get("op")).lower()
    path = _text(operation.get("path"))
    if op == "test":
        if _pointer_get(document, path) != operation.get("value"):
            raise ValueError(f"test 操作失败：{path}")
        return document
    parent, key = _pointer_parent(document, path)
    if op == "replace":
        if "value" not in operation:
            raise ValueError(f"replace 缺少 value：{path}")
        if isinstance(parent, list):
            index = int(key)
            if index < 0 or index >= len(parent):
                raise ValueError(f"数组下标越界：{path}")
            parent[index] = _copy_json(operation["value"])
        elif isinstance(parent, dict):
            if key not in parent:
                raise ValueError(f"replace 目标不存在：{path}")
            parent[key] = _copy_json(operation["value"])
        else:
            raise ValueError(f"无效 Patch 父级：{path}")
    elif op == "add":
        if "value" not in operation:
            raise ValueError(f"add 缺少 value：{path}")
        value = _copy_json(operation["value"])
        if isinstance(parent, list):
            if key == "-":
                parent.append(value)
            else:
                index = int(key)
                if index < 0 or index > len(parent):
                    raise ValueError(f"数组下标越界：{path}")
                parent.insert(index, value)
        elif isinstance(parent, dict):
            parent[key] = value
        else:
            raise ValueError(f"无效 Patch 父级：{path}")
    elif op == "remove":
        if isinstance(parent, list):
            index = int(key)
            if index < 0 or index >= len(parent):
                raise ValueError(f"数组下标越界：{path}")
            parent.pop(index)
        elif isinstance(parent, dict):
            if key not in parent:
                raise ValueError(f"remove 目标不存在：{path}")
            parent.pop(key)
        else:
            raise ValueError(f"无效 Patch 父级：{path}")
    else:
        raise ValueError(f"不支持的 Patch 操作：{op or '[空]'}")
    return document


def apply_json_patch(document: dict, operations: Any) -> dict:
    """Apply a conservative subset of RFC 6902 to a deep copy."""
    if not isinstance(operations, list) or not operations:
        raise ValueError("Patch 必须是非空数组")
    patched = copy.deepcopy(document)
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("Patch 的每个操作都必须是对象")
        patched = _apply_one(patched, operation)
    return patched


def _path_is_allowed(path: str, issue_path: str) -> bool:
    return path == issue_path or path.startswith(issue_path + "/")


def validate_patch_scope(operations: list[dict], issues: list[dict], document: dict) -> list[str]:
    """Reject patches that touch fields outside the reported error paths."""
    errors: list[str] = []
    allowed_roots = [issue["path"] for issue in issues if issue.get("repairable") and issue.get("path")]
    if not allowed_roots:
        return ["没有允许局部修复的字段"]
    protected_en = {
        path
        for path in _walk_paths(document)
        if re.match(r"^/paragraphs/\d+/en$", path)
    }
    protected_valid_cn = {
        path
        for path in _walk_paths(document)
        if re.match(r"^/paragraphs/\d+/cn$", path)
        and _safe_pointer_get(document, path, None)
    }
    for operation in operations:
        path = _text(operation.get("path"))
        if any(path == protected or protected.startswith(path + "/") for protected in protected_en):
            errors.append(f"Patch 试图改动受保护的英文原文：{path}")
            continue
        if any(path == protected or protected.startswith(path + "/") for protected in protected_valid_cn):
            errors.append(f"Patch 试图改动已通过校验的中文译文：{path}")
            continue
        if not any(_path_is_allowed(path, root) for root in allowed_roots):
            errors.append(f"Patch 改动了未报告字段：{path}")
    return errors


def _safe_pointer_get(document: Any, path: str, default: Any) -> Any:
    try:
        return _pointer_get(document, path)
    except (KeyError, IndexError, TypeError, ValueError):
        return default


def _walk_paths(value: Any, path: str = "") -> list[str]:
    rows = [path]
    if isinstance(value, dict):
        for key, child in value.items():
            rows.extend(_walk_paths(child, _join(path, key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            rows.extend(_walk_paths(child, _join(path, index)))
    return rows


def diff_json(before: Any, after: Any, path: str = "") -> list[dict]:
    """Return field-level before/after changes for UI review."""
    if type(before) is not type(after):
        return [{"path": path, "before": before, "after": after}]
    if isinstance(before, dict):
        changes: list[dict] = []
        for key in sorted(set(before) | set(after)):
            child_path = _join(path, key)
            if key not in before:
                changes.append({"path": child_path, "before": None, "after": after[key], "change": "added"})
            elif key not in after:
                changes.append({"path": child_path, "before": before[key], "after": None, "change": "removed"})
            else:
                changes.extend(diff_json(before[key], after[key], child_path))
        return changes
    if isinstance(before, list):
        changes = []
        length = max(len(before), len(after))
        for index in range(length):
            child_path = _join(path, index)
            if index >= len(before):
                changes.append({"path": child_path, "before": None, "after": after[index], "change": "added"})
            elif index >= len(after):
                changes.append({"path": child_path, "before": before[index], "after": None, "change": "removed"})
            else:
                changes.extend(diff_json(before[index], after[index], child_path))
        return changes
    if before != after:
        return [{"path": path, "before": before, "after": after}]
    return []


def issue_paths(issues: list[dict]) -> list[str]:
    return list(dict.fromkeys(issue["path"] for issue in issues if issue.get("path")))


def issues_by_paragraph(issues: list[dict]) -> dict[int | None, list[dict]]:
    grouped: dict[int | None, list[dict]] = {}
    for issue in issues:
        grouped.setdefault(issue.get("paragraph_index"), []).append(issue)
    return grouped
