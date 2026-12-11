"""Delayed re-test of an article's own exercises.

No model calls are involved: the questions are the auto-gradable choice
exercises that were generated together with the article. Exercise ids follow
the same ``exercise-N`` order the study page renders, so re-test attempts
merge with the learner's normal answer history.
"""

from __future__ import annotations

from typing import Any

from workbench.core.common import list_value as _as_list, text_value as _text


RETEST_QUESTION_LIMIT = 5
RETEST_MIN_DAYS_AFTER_COMPLETION = 7
RETEST_MIN_DAYS_BETWEEN = 30


class RetestError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _option_rows(exercise: dict) -> list[dict]:
    """Mirror of the renderer's option normalization."""
    raw_options = _as_list(exercise.get("options"))
    correct = str(exercise.get("answer", "")).strip()
    correct_index = exercise.get("answer_index")
    output = []
    for index, option in enumerate(raw_options):
        if isinstance(option, dict):
            text = str(option.get("text", option.get("label", "")))
            label = str(option.get("key", option.get("id", chr(65 + index))))
        else:
            text = str(option)
            label = chr(65 + index)
        is_correct = False
        if isinstance(correct_index, int) and not isinstance(correct_index, bool):
            is_correct = index == correct_index
        elif correct in {label, chr(65 + index), text}:
            is_correct = True
        output.append({"id": label, "text": text, "correct": is_correct})
    return output


def collect_exercises(data: dict) -> list[dict]:
    """Exercises in the order and with the ids the study page uses."""
    output: list[dict] = []
    for paragraph in _as_list(data.get("paragraphs")):
        if not isinstance(paragraph, dict):
            continue
        index = paragraph.get("index", "")
        for source in _as_list(paragraph.get("exercises")):
            if not isinstance(source, dict):
                continue
            item = dict(source)
            item.setdefault("type", "cloze")
            item["_paragraph"] = index
            output.append(item)
        for source in _as_list(paragraph.get("c2e_practice")):
            if not isinstance(source, dict):
                continue
            output.append(
                {
                    "type": "c2e",
                    "prompt_cn": source.get("prompt_cn", ""),
                    "hints": source.get("hints", []),
                    "answer_en": source.get("answer_en", ""),
                    "explanation": source.get("explanation", ""),
                    "_paragraph": index,
                }
            )
    for source in _as_list(data.get("exercises")):
        if not isinstance(source, dict):
            continue
        item = dict(source)
        item.setdefault("type", "cloze")
        item["_paragraph"] = item.get("_paragraph", "-")
        output.append(item)
    for number, item in enumerate(output, start=1):
        item["_id"] = f"exercise-{number}"
    return output


def _choice_question(exercise: dict) -> dict | None:
    if _text(exercise.get("type")).lower() != "choice":
        return None
    options = _option_rows(exercise)
    if len(options) < 2:
        return None
    correct = [option for option in options if option["correct"]]
    if len(correct) != 1:
        return None
    prompt_cn = _text(exercise.get("prompt_cn") or exercise.get("prompt"))
    prompt_en = _text(exercise.get("prompt_en") or exercise.get("question_en"))
    return {
        "exercise_id": str(exercise.get("_id") or ""),
        "type": "choice",
        "paragraph": str(exercise.get("_paragraph") or ""),
        "prompt": prompt_cn or prompt_en,
        "prompt_cn": prompt_cn,
        "prompt_en": prompt_en,
        "options": [
            {"id": option["id"], "text": option["text"]} for option in options
        ],
        "answer": correct[0]["id"],
        "explanation": _text(exercise.get("explanation")),
    }


def build_questions(data: dict, limit: int = RETEST_QUESTION_LIMIT) -> list[dict]:
    """Auto-gradable questions for one article, answers included."""
    questions = []
    for exercise in collect_exercises(data):
        question = _choice_question(exercise)
        if question:
            questions.append(question)
        if len(questions) >= max(1, int(limit)):
            break
    return questions


def public_questions(questions: list[dict]) -> list[dict]:
    """Questions without the answer key, for sending to the browser."""
    return [
        {
            "exercise_id": question["exercise_id"],
            "type": question["type"],
            "paragraph": question["paragraph"],
            "prompt": question["prompt"],
            "prompt_cn": question["prompt_cn"],
            "prompt_en": question["prompt_en"],
            "options": question["options"],
        }
        for question in questions
    ]


def grade(data: dict, answers: Any, limit: int = RETEST_QUESTION_LIMIT) -> list[dict]:
    """Grade submitted answers against the article's own exercises."""
    if not isinstance(answers, list) or not answers:
        raise RetestError("请先作答再提交复测。", 400)
    questions = {question["exercise_id"]: question for question in build_questions(data, limit)}
    results = []
    seen: set[str] = set()
    for answer in answers:
        if not isinstance(answer, dict):
            continue
        exercise_id = str(answer.get("exercise_id") or "")
        if not exercise_id or exercise_id in seen:
            continue
        question = questions.get(exercise_id)
        if not question:
            raise RetestError("提交的题目不属于这次复测。", 400)
        seen.add(exercise_id)
        selected = str(answer.get("option_id") or "").strip()
        if selected not in {option["id"] for option in question["options"]}:
            raise RetestError("提交的选项无效。", 400)
        results.append(
            {
                "exercise_id": exercise_id,
                "prompt": question["prompt"],
                "selected": selected,
                "correct": selected == question["answer"],
                "answer": question["answer"],
                "explanation": question["explanation"],
            }
        )
    if not results:
        raise RetestError("请先作答再提交复测。", 400)
    return results
