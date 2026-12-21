"""Read-only paired comparison of AI snapshots and confirmed teacher scores."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import hashlib
import json
import math

from app.db.database import get_connection


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except (ValueError, TypeError):
        return default


def _number(value):
    if value is None or isinstance(value, bool):
        raise ValueError("分值缺失或格式错误")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("存在非有限分值")
    return result


def _metrics(differences, tolerance):
    if not differences:
        return {"count": 0, "bias": None, "mae": None, "within_tolerance_percent": None, "large_difference_count": 0}
    return {"count": len(differences), "bias": round(sum(differences) / len(differences), 2),
            "mae": round(sum(abs(d) for d in differences) / len(differences), 2),
            "within_tolerance_percent": round(100 * sum(abs(d) <= tolerance + 1e-8 for d in differences) / len(differences), 1),
            "large_difference_count": sum(abs(d) > tolerance + 1e-8 for d in differences)}


def _pair(submission, ai_items):
    teacher = _json(submission["item_scores_json"], [])
    if not ai_items or not isinstance(teacher, list) or not teacher:
        raise ValueError("缺少完整分项评分快照")
    ai_by_id, teacher_by_id = {}, {}
    for rows, mapping in ((ai_items, ai_by_id), (teacher, teacher_by_id)):
        for item in rows:
            if not isinstance(item, dict):
                raise ValueError("分项快照格式错误")
            identifier = item.get("rubric_item_id")
            if isinstance(identifier, bool) or not str(identifier).isdigit() or int(identifier) <= 0 or int(identifier) in mapping:
                raise ValueError("评分项编号缺失或重复")
            mapping[int(identifier)] = item
    if set(ai_by_id) != set(teacher_by_id):
        raise ValueError("AI 与教师评分项不对应")
    pairs = []
    for identifier, ai in ai_by_id.items():
        human = teacher_by_id[identifier]
        maximum = _number(ai.get("max_score"))
        if maximum < 0 or abs(maximum - _number(human.get("max_score"))) > .001:
            raise ValueError("AI 与教师满分快照不一致")
        a, t = _number(ai.get("ai_score")), _number(human.get("teacher_score"))
        if not 0 <= a <= maximum or not 0 <= t <= maximum:
            raise ValueError("存在越界分值")
        if human.get("ai_score") is not None and abs(a - _number(human["ai_score"])) > .001:
            raise ValueError("教师复核依据与当前 AI 快照不一致")
        if (human.get("item_name") or "") != (ai.get("item_name") or ""):
            raise ValueError("AI 与教师评分项名称不一致")
        pairs.append({"rubric_item_id": identifier, "item_name": ai.get("item_name") or "未命名评分项", "max_score": maximum,
                      "ai_score": a, "teacher_score": t, "difference": round(a - t, 2),
                      "normalized_difference": 100 * (a - t) / maximum if maximum else None})
    maximum = sum(item["max_score"] for item in pairs)
    a_total, t_total = sum(item["ai_score"] for item in pairs), sum(item["teacher_score"] for item in pairs)
    if maximum <= 0:
        raise ValueError("总满分必须大于零")
    for recorded, computed in ((submission["ai_total_score"], a_total), (submission["teacher_total_score"], t_total), (submission["confirmed_total"], t_total)):
        if abs(_number(recorded) - computed) > .011:
            raise ValueError("总分与分项合计不一致")
    return pairs, maximum, a_total, t_total


def analyze_task(task_id: int, tolerance: float = 5, sample_ids: list[int] | None = None):
    tolerance = _number(tolerance)
    if not 0 <= tolerance <= 100:
        raise ValueError("分差阈值须在 0—100 个百分点之间。")
    if sample_ids is not None and (not sample_ids or any(type(i) is not int or i <= 0 for i in sample_ids)):
        raise ValueError("请至少选择一份有效样本。")
    with get_connection() as conn:
        conn.execute("BEGIN")
        task = conn.execute("SELECT g.*, c.course_name, c.semester, t.class_name, e.experiment_name FROM grading_tasks g LEFT JOIN courses c ON c.id=g.course_id LEFT JOIN teaching_classes t ON t.id=g.class_id LEFT JOIN experiments e ON e.id=g.experiment_id WHERE g.id=?", (task_id,)).fetchone()
        if not task:
            raise ValueError("未找到批改任务。")
        rows = [dict(row) for row in conn.execute("""SELECT s.id, s.student_no, s.student_name, s.original_filename,
            s.student_id, s.task_id, s.grading_task_id, st.course_id AS student_course_id, st.class_id AS student_class_id,
            s.match_status, s.parse_status, s.ai_status, s.review_status, s.ai_total_score, s.teacher_total_score,
            s.ai_prompt_version, s.ai_raw_response, LENGTH(s.anonymized_text) AS text_length,
            t.item_scores_json, t.total_score AS confirmed_total, t.task_id AS teacher_task_id
            FROM submissions s LEFT JOIN teacher_scores t ON t.submission_id=s.id LEFT JOIN students st ON st.id=s.student_id
            WHERE COALESCE(s.task_id, s.grading_task_id)=? ORDER BY s.student_no, s.id""", (task_id,))]
        ai = [dict(row) for row in conn.execute("SELECT a.* FROM ai_scores a JOIN submissions s ON s.id=a.submission_id WHERE COALESCE(s.task_id,s.grading_task_id)=? ORDER BY a.rubric_item_id", (task_id,))]
    if sample_ids is not None and set(sample_ids) - {s["id"] for s in rows}:
        raise ValueError("所选报告不属于当前批改任务，请刷新后重新选择。")
    by_submission = defaultdict(list)
    for item in ai:
        by_submission[item["submission_id"]].append(item)
    effective_count = defaultdict(int)
    for sub in rows:
        if sub["match_status"] in {"已匹配", "姓名不一致"} and sub["student_id"]:
            effective_count[sub["student_id"]] += 1
    samples, issues, selected = [], [], []
    for sub in rows:
        reason = ""
        if sub["match_status"] not in {"已匹配", "姓名不一致"} or not sub["student_id"]:
            reason = "匹配未确认或重复记录"
        elif sub["student_course_id"] != task["course_id"] or sub["student_class_id"] != task["class_id"]:
            reason = "学生名单不属于当前课程与班级"
        elif any(sub[key] not in (None, task_id) for key in ("task_id", "grading_task_id")):
            reason = "提交记录的批改任务关联不一致"
        elif effective_count[sub["student_id"]] > 1:
            reason = "同一学生存在多条有效提交，需先确认保留记录"
        elif sub["parse_status"] != "解析完成":
            reason = "报告尚未成功解析"
        elif sub["ai_status"] != "初评完成":
            reason = "AI 初评未完成"
        elif sub["review_status"] != "已复核":
            reason = "教师尚未确认最终成绩（不使用草稿）"
        record = {key: sub[key] for key in ("id", "student_no", "student_name", "original_filename", "match_status", "parse_status", "ai_status", "review_status")}
        record.update(eligible=False, selected=False, reason=reason, flags=[])
        if not reason:
            try:
                if sub["teacher_task_id"] not in (None, task_id) or any(item.get("task_id") not in (None, task_id) for item in by_submission[sub["id"]]):
                    raise ValueError("评分快照关联了其他批改任务")
                pairs, maximum, a, t = _pair(sub, by_submission[sub["id"]])
                raw = _json(sub["ai_raw_response"], {})
                context = raw.get("raw", {}).get("scoring_context", {}) if isinstance(raw, dict) and isinstance(raw.get("raw"), dict) else {}
                if not isinstance(context, dict):
                    context = {}
                prompt = sub["ai_prompt_version"] or context.get("prompt_template_version") or "未记录"
                model = context.get("model") or "未记录"
                prompt = prompt if isinstance(prompt, str) else "未记录"
                model = model if isinstance(model, str) else "未记录"
                vision = "图文" if context.get("use_vision") is True else "文本" if context.get("use_vision") is False else "未记录"
                signature = hashlib.sha256(json.dumps([(p["rubric_item_id"], p["item_name"], p["max_score"]) for p in pairs], ensure_ascii=False).encode()).hexdigest()[:12]
                normalized = 100 * (a - t) / maximum
                record.update(eligible=True, selected=sample_ids is None or sub["id"] in sample_ids, max_score=maximum,
                              ai_total=round(a, 2), teacher_total=round(t, 2), difference=round(a-t, 2), normalized_difference=round(normalized, 2),
                              prompt_version=prompt, model=model, scoring_mode=vision, spec_version=signature, items=pairs)
                if abs(normalized) > tolerance + 1e-8:
                    record["flags"].append("总分分差超过阈值")
                if any(p["normalized_difference"] is not None and abs(p["normalized_difference"]) > tolerance + 1e-8 for p in pairs):
                    record["flags"].append("存在分项分差超过阈值")
                sent = context.get("sent_text_length")
                if isinstance(sent, int) and (sub["text_length"] or 0) > sent:
                    record["flags"].append("AI 输入文本曾被截断")
                if prompt == "未记录" or model == "未记录" or vision == "未记录":
                    record["flags"].append("历史调用信息不完整")
                if sub["match_status"] == "姓名不一致":
                    record["flags"].append("姓名不一致，请核对身份")
                if record["selected"]:
                    selected.append((record, normalized))
            except (ValueError, TypeError, OverflowError) as exc:
                record["reason"] = str(exc)
        samples.append(record)
        if record["reason"] or record["flags"]:
            issues.append({"id": record["id"], "student_no": record["student_no"], "student_name": record["student_name"],
                           "reason": record["reason"] or "；".join(record["flags"]), "excluded": not record["eligible"]})
    item_groups, model_groups = {}, {}
    for sample, difference in selected:
        group_key = (sample["model"], sample["prompt_version"], sample["scoring_mode"], sample["spec_version"])
        group = model_groups.setdefault(group_key, {"model": group_key[0], "prompt_version": group_key[1], "scoring_mode": group_key[2], "spec_version": group_key[3], "differences": []})
        group["differences"].append(difference)
        for item in sample["items"]:
            key = (sample["spec_version"], item["rubric_item_id"])
            group = item_groups.setdefault(key, {"spec_version": sample["spec_version"], "item_name": item["item_name"], "max_score": item["max_score"], "differences": []})
            if item["normalized_difference"] is not None:
                group["differences"].append(item["normalized_difference"])
    def finish(groups):
        results = []
        for group in groups.values():
            differences = group.pop("differences")
            results.append(group | _metrics(differences, tolerance))
        return results
    warnings = ["比较依据是教师已复核成绩，不是独立盲评真值；阈值内比例不代表 AI 评分准确率。"]
    if len(selected) < 5:
        warnings.append("有效样本不足 5 份，仅供逐份检查，不宜推断整体评分倾向。")
    else:
        warnings.append("建议覆盖高、中、低分及不同报告质量，避免仅选容易评分的样本。")
    if len(model_groups) > 1:
        warnings.append("所选样本包含不同模型、Prompt、评分模式或评分快照，请优先查看分组结果。")
    return {"task": {key: dict(task).get(key) for key in ("id", "task_name", "course_name", "semester", "class_name", "experiment_name", "status")},
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"), "tolerance": tolerance,
            "sample_scope": "all" if sample_ids is None else "selected", "total_reports": len(rows),
            "eligible_reports": sum(s["eligible"] for s in samples), "metrics": _metrics([d for _, d in selected], tolerance),
            "samples": samples, "issues": issues, "items": finish(item_groups), "groups": finish(model_groups), "warnings": warnings}
