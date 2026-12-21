from __future__ import annotations

import json
import math
import re
from typing import Any


def extract_json_from_text(text: str) -> dict | None:
    content = (text or "").strip()
    if not content:
        return None

    try:
        parsed = _strict_json_loads(content)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass

    code_block = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, flags=re.DOTALL | re.IGNORECASE)
    if code_block:
        try:
            parsed = _strict_json_loads(code_block.group(1).strip())
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            pass

    candidate = _find_first_json_object(content)
    if not candidate:
        return None
    try:
        parsed = _strict_json_loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def validate_and_normalize_ai_score(ai_result: dict, rubric_items: list[dict]) -> dict:
    if not isinstance(ai_result, dict):
        raise ValueError("AI 评分结果必须是 JSON 对象。")

    returned_scores = ai_result.get("rubric_scores")
    if not rubric_items or not isinstance(returned_scores, list) or not returned_scores:
        raise ValueError("AI 未返回完整的评分项列表。")
    expected_ids = {positive_item_id(item.get("id")) for item in rubric_items}
    if len(expected_ids) != len(rubric_items):
        raise ValueError("评分标准包含重复评分项。")
    by_id: dict[int, dict] = {}
    for item in returned_scores:
        if not isinstance(item, dict):
            raise ValueError("AI 评分项必须是 JSON 对象。")
        item_id = positive_item_id(item.get("rubric_item_id"))
        if item_id not in expected_ids or item_id in by_id:
            raise ValueError("AI 返回了重复或不属于本次评分标准的评分项。")
        by_id[item_id] = item
    if set(by_id) != expected_ids:
        raise ValueError("AI 返回的评分项不完整，不能保存为初评完成。")

    normalized_scores: list[dict] = []
    total = 0.0
    for rubric in rubric_items:
        rubric_id = int(rubric["id"])
        item_name = str(rubric.get("item_name") or "")
        max_score = finite_number(rubric.get("max_score"), "评分项满分")
        if max_score < 0:
            raise ValueError("评分项满分不能小于 0。")
        requires_review = bool(int(rubric.get("requires_review") or 0))
        returned = by_id[rubric_id]
        score_value = finite_number(returned.get("ai_score"), "AI 建议分")
        if not 0 <= score_value <= max_score:
            raise ValueError(f"{item_name}：AI 建议分必须在 0 到 {max_score} 之间。")
        confidence = str(returned.get("confidence") or "低").strip()
        if confidence not in {"高", "中", "低"}:
            confidence = "低"
        reason = str(returned.get("deduction_reason") or "").strip()
        score = {
            "rubric_item_id": rubric_id,
            "item_name": item_name,
            "max_score": max_score,
            "ai_score": score_value,
            "deduction_reason": reason or "未说明扣分原因，需教师复核。",
            "evidence": returned.get("evidence") if isinstance(returned.get("evidence"), list) else [],
            "suggestion": str(returned.get("suggestion") or ""),
            "confidence": confidence,
            "need_teacher_review": (
                returned.get("need_teacher_review") is not False
                or requires_review or confidence == "低" or not reason
            ),
        }

        total += float(score["ai_score"])
        normalized_scores.append(score)
    finite_number(total, "AI 建议总分")

    common_error_tags = ai_result.get("common_error_tags") or []
    if not isinstance(common_error_tags, list):
        common_error_tags = [str(common_error_tags)]

    return {
        "total_ai_score": round(total, 2),
        "overall_comment": str(ai_result.get("overall_comment") or ""),
        "rubric_scores": normalized_scores,
        "common_error_tags": [str(item) for item in common_error_tags if str(item).strip()],
        "student_feedback": str(ai_result.get("student_feedback") or ""),
        "teacher_review_points": ai_result.get("teacher_review_points") if isinstance(ai_result.get("teacher_review_points"), list) else [],
    }


def _find_first_json_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是有限数值。")
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{label}必须是有限数值。") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label}必须是有限数值。")
    return number


def positive_item_id(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("评分项 ID 必须是正整数。")
    return value


def _strict_json_loads(value: str) -> Any:
    def reject_constant(constant: str) -> None:
        raise ValueError(f"无效 JSON 数值：{constant}")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict:
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError(f"重复 JSON 字段：{key}")
            result[key] = item
        return result

    return json.loads(value, parse_constant=reject_constant, object_pairs_hook=unique_object)
