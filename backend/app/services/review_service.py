from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.db.database import fetch_all, fetch_one, get_connection
from app.services.file_service import resolve_stored_file_path
from app.services import operation_guard
from app.utils.json_utils import finite_number, positive_item_id

AI_DONE = "初评完成"
AI_FAILED = "初评失败"
REVIEW_NOT_STARTED = "未复核"
REVIEW_DONE = "已复核"
MATCHED = "已匹配"
NAME_MISMATCH = "姓名不一致"
OBSOLETE_DUPLICATE = "重复作废"


def list_review_submissions(task_id: int, review_status: str | None = None) -> list[dict]:
    params: list[Any] = [
        REVIEW_NOT_STARTED,
        REVIEW_DONE,
        REVIEW_NOT_STARTED,
        REVIEW_DONE,
        task_id,
        MATCHED,
        NAME_MISMATCH,
        AI_DONE,
        OBSOLETE_DUPLICATE,
    ]
    status_clause = ""
    if review_status and review_status != "全部":
        status_clause = "AND COALESCE(s.review_status, ?) = ?"
        params.extend([REVIEW_NOT_STARTED, review_status])
    rows = fetch_all(
        f"""
        SELECT
            s.*,
            CASE WHEN COALESCE(s.review_status, ?) = ? THEN COALESCE(s.teacher_total_score, ts.total_score) ELSE NULL END AS final_teacher_total_score,
            CASE WHEN COALESCE(s.review_status, ?) = ? THEN COALESCE(s.teacher_overall_comment, ts.feedback) ELSE NULL END AS final_teacher_comment,
            ts.confirmed_at AS teacher_confirmed_at
        FROM submissions s
        LEFT JOIN teacher_scores ts ON ts.submission_id = s.id
        WHERE COALESCE(s.task_id, s.grading_task_id) = ?
          AND COALESCE(s.match_status, '') IN (?, ?)
          AND COALESCE(s.ai_status, '') = ?
          AND COALESCE(s.match_status, '') != ?
          {status_clause}
        ORDER BY
          CASE COALESCE(s.review_status, '{REVIEW_NOT_STARTED}') WHEN '{REVIEW_NOT_STARTED}' THEN 0 ELSE 1 END,
          s.student_no ASC,
          s.id ASC
        """,
        tuple(params),
    )
    return [dict(row) for row in rows]


def get_review_summary(task_id: int) -> dict:
    submissions = list_review_submissions(task_id)
    total = len(submissions)
    reviewed = sum(1 for item in submissions if item.get("review_status") == REVIEW_DONE)
    scores = [float(item["final_teacher_total_score"]) for item in submissions if item.get("final_teacher_total_score") is not None]
    return {
        "total": total,
        "ai_done": sum(1 for item in submissions if item.get("ai_status") == AI_DONE),
        "ai_failed": sum(1 for item in submissions if item.get("ai_status") == AI_FAILED),
        "pending": total - reviewed,
        "reviewed": reviewed,
        "average": round(sum(scores) / len(scores), 2) if scores else None,
    }


def get_review_detail(submission_id: int) -> dict | None:
    with get_connection() as conn:
        conn.execute("BEGIN")
        row = conn.execute(
            """
            SELECT s.*,
                   gt.task_name,
                   c.course_name,
                   tc.class_name AS task_class_name,
                   e.experiment_name
            FROM submissions s
            LEFT JOIN grading_tasks gt ON gt.id = COALESCE(s.task_id, s.grading_task_id)
            LEFT JOIN courses c ON c.id = gt.course_id
            LEFT JOIN teaching_classes tc ON tc.id = gt.class_id
            LEFT JOIN experiments e ON e.id = gt.experiment_id
            WHERE s.id = ?
            """,
            (submission_id,),
        ).fetchone()
        if not row:
            return None
        submission = dict(row)
        ai_scores = _load_ai_scores(conn, submission_id)
        teacher_row = conn.execute("SELECT * FROM teacher_scores WHERE submission_id = ?", (submission_id,)).fetchone()
        teacher_score = dict(teacher_row) if teacher_row else None
    submission["ai_fingerprint"] = ai_score_fingerprint(submission, ai_scores)
    teacher_items = _loads_json(teacher_score.get("item_scores_json") if teacher_score else None, [])
    return {
        "submission": submission,
        "ai_scores": ai_scores,
        "teacher_score": teacher_score,
        "teacher_items": teacher_items,
        "image_paths": _loads_json(submission.get("image_paths"), []),
        "detected_flags": _loads_json(submission.get("detected_flags"), {}),
    }


def get_original_report_file(submission_id: int) -> tuple[Path, str]:
    submission = fetch_one("SELECT original_filename, stored_file_path FROM submissions WHERE id = ?", (submission_id,))
    if not submission:
        raise FileNotFoundError("未找到提交记录。")
    path = resolve_stored_file_path(submission.get("stored_file_path"))
    if not path.exists() or not path.is_file():
        raise FileNotFoundError("原始 Word 报告文件不存在。")
    filename = submission.get("original_filename") or path.name
    return path, filename


def get_submission_image_file(submission_id: int, image_index: int) -> Path:
    submission = fetch_one("SELECT image_paths FROM submissions WHERE id = ?", (submission_id,))
    if not submission:
        raise FileNotFoundError("未找到提交记录。")
    image_paths = _loads_json(submission.get("image_paths"), [])
    if image_index < 1 or image_index > len(image_paths):
        raise FileNotFoundError("未找到指定截图。")
    path = resolve_stored_file_path(image_paths[image_index - 1])
    if not path.exists() or not path.is_file():
        raise FileNotFoundError("截图文件不存在。")
    return path


def initialize_teacher_scores_from_ai(
    submission_id: int, force: bool = False, expected_revision: int | None = None,
) -> dict:
    try:
        with operation_guard.submission_operation(submission_id):
            _assert_task_active(submission_id)
            with get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                submission = _load_writable_submission(conn, submission_id, expected_revision)
                existing = conn.execute("SELECT 1 FROM teacher_scores WHERE submission_id = ?", (submission_id,)).fetchone()
                if existing or submission.get("review_status") == REVIEW_DONE:
                    if force:
                        raise ValueError("已有教师复核记录，请先显式重置复核，再初始化。")
                    return {"ok": True, "message": "已存在教师复核记录。", "row_revision": submission["row_revision"]}
                scores = _load_ai_scores(conn, submission_id)
                rows = [{"rubric_item_id": item["rubric_item_id"], "teacher_score": item["ai_score"]} for item in scores]
                return _save_teacher_scores(conn, submission, scores, rows, "", "", False)
    except ValueError as exc:
        return _write_failure(exc)


def save_teacher_scores(
    submission_id: int,
    score_rows: list[dict],
    overall_comment: str | None = None,
    reviewer_name: str | None = None,
    mark_completed: bool = True,
    expected_revision: int | None = None,
    expected_ai_scored_at: str | None = None,
    expected_updated_at: str | None = None,
    expected_ai_fingerprint: str | None = None,
) -> dict:
    try:
        with operation_guard.submission_operation(submission_id):
            _assert_task_active(submission_id)
            with get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                submission = _load_writable_submission(conn, submission_id, expected_revision)
                for field, expected in (("ai_scored_at", expected_ai_scored_at), ("updated_at", expected_updated_at)):
                    if expected is not None and expected != submission.get(field):
                        raise ReviewConflict("报告或复核记录已更新，请刷新后重新保存。")
                scores = _load_ai_scores(conn, submission_id)
                if expected_ai_fingerprint is not None and expected_ai_fingerprint != ai_score_fingerprint(submission, scores):
                    raise ReviewConflict("报告或 AI 评分版本已更新，请刷新后重新保存。")
                return _save_teacher_scores(conn, submission, scores, score_rows, overall_comment, reviewer_name, mark_completed)
    except ValueError as exc:
        return _write_failure(exc)


def _save_teacher_scores(
    conn, submission: dict, ai_scores: list[dict], score_rows: list[dict],
    overall_comment: str | None, reviewer_name: str | None, mark_completed: bool,
) -> dict:
    if not ai_scores or not isinstance(score_rows, list) or not score_rows:
        raise ValueError("必须提交当前 AI 快照中的全部评分项，不能为空。")
    authoritative = {}
    for item in ai_scores:
        item_id = positive_item_id(item.get("rubric_item_id"))
        if item_id in authoritative:
            raise ValueError("AI 评分快照包含重复评分项，请先修复初评结果。")
        authoritative[item_id] = item
    submitted = {}
    for row in score_rows:
        if not isinstance(row, dict):
            raise ValueError("教师评分项格式错误。")
        item_id = positive_item_id(row.get("rubric_item_id"))
        if item_id in submitted or item_id not in authoritative:
            raise ValueError("教师评分包含重复或不属于当前 AI 快照的评分项。")
        submitted[item_id] = row
    if set(submitted) != set(authoritative):
        raise ValueError("教师评分缺少当前 AI 快照中的评分项。")
    normalized_rows = []
    total = 0.0
    for item_id, item in authoritative.items():
        row = submitted[item_id]
        max_score = finite_number(item.get("max_score"), "AI 快照满分")
        ai_score = finite_number(item.get("ai_score"), "AI 快照建议分")
        teacher_score = finite_number(row.get("teacher_score"), "教师确认分")
        if not 0 <= ai_score <= max_score:
            raise ValueError("AI 评分快照中的分数或满分无效。")
        if not 0 <= teacher_score <= max_score:
            raise ValueError(f"{item.get('item_name') or '未命名评分项'}：教师确认分必须在 0 到 {max_score} 之间。")
        total += teacher_score
        confidence = item.get("confidence") or "低"
        if confidence not in {"高", "中", "低"}:
            confidence = "低"
        normalized_rows.append(
            {
                "rubric_item_id": item_id,
                "item_name": item.get("item_name") or "",
                "max_score": max_score,
                "ai_score": ai_score,
                "teacher_score": teacher_score,
                "teacher_comment": row.get("teacher_comment") or "",
                "is_modified": abs(teacher_score - ai_score) > 0.001,
                "deduction_reason": item.get("deduction_reason") or "",
                "confidence": confidence,
                "need_teacher_review": bool(item.get("need_teacher_review")) or confidence == "低",
            }
        )
    total = round(finite_number(total, "教师确认总分"), 2)
    submission_id = int(submission["id"])
    task_id = int(submission.get("task_id") or submission.get("grading_task_id"))
    status = REVIEW_DONE if mark_completed else REVIEW_NOT_STARTED
    cursor = conn.execute(
        """
        UPDATE submissions
        SET review_status = ?, teacher_total_score = ?, teacher_overall_comment = ?,
            reviewed_at = CASE WHEN ? = ? THEN CURRENT_TIMESTAMP ELSE NULL END,
            updated_at = CURRENT_TIMESTAMP, row_revision = row_revision + 1
        WHERE id = ? AND row_revision = ? AND ai_status = ?
        """,
        (status, total, overall_comment or "", status, REVIEW_DONE, submission_id, submission["row_revision"], AI_DONE),
    )
    if cursor.rowcount != 1:
        raise ReviewConflict("报告已更新，请刷新后重新保存。")
    conn.execute(
        """
        INSERT INTO teacher_scores (submission_id, task_id, total_score, item_scores_json, feedback, reviewer_name)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(submission_id) DO UPDATE SET
            task_id = excluded.task_id,
            total_score = excluded.total_score,
            item_scores_json = excluded.item_scores_json,
            feedback = excluded.feedback,
            reviewer_name = excluded.reviewer_name,
            confirmed_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        """,
        (submission_id, task_id, total, json.dumps(normalized_rows, ensure_ascii=False, allow_nan=False), overall_comment or "", reviewer_name or ""),
    )
    return {"ok": True, "message": "教师确认分已保存。", "total_score": total, "row_revision": submission["row_revision"] + 1}


def reset_review(submission_id: int, expected_revision: int | None = None) -> dict:
    try:
        with operation_guard.submission_operation(submission_id):
            _assert_task_active(submission_id)
            with get_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                submission = _load_writable_submission(conn, submission_id, expected_revision, require_ai=False)
                if submission.get("ai_status") == "初评中":
                    raise ValueError("报告正在初评，不能重置复核。")
                cursor = conn.execute(
                    """
                    UPDATE submissions
                    SET review_status = ?,
                        teacher_total_score = NULL,
                        teacher_overall_comment = NULL,
                        reviewed_at = NULL,
                        updated_at = CURRENT_TIMESTAMP,
                        row_revision = row_revision + 1
                    WHERE id = ? AND row_revision = ?
                    """,
                    (REVIEW_NOT_STARTED, submission_id, submission["row_revision"]),
                )
                if cursor.rowcount != 1:
                    raise ReviewConflict("报告已更新，请刷新后重置复核。")
                conn.execute("DELETE FROM teacher_scores WHERE submission_id = ?", (submission_id,))
            return {"ok": True, "message": "该报告复核状态已重置。", "row_revision": submission["row_revision"] + 1}
    except ValueError as exc:
        return _write_failure(exc)


class ReviewConflict(ValueError):
    pass


def _write_failure(exc: ValueError) -> dict:
    return {"ok": False, "message": str(exc), "error_type": "conflict" if isinstance(exc, ReviewConflict) else "validation"}


def _assert_task_active(submission_id: int) -> None:
    submission = fetch_one("SELECT * FROM submissions WHERE id = ?", (submission_id,))
    if not submission:
        raise ValueError("未找到提交记录。")
    operation_guard.assert_task_active(int(submission.get("task_id") or submission.get("grading_task_id")))


def _load_writable_submission(conn, submission_id: int, expected_revision: int | None, require_ai: bool = True) -> dict:
    row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
    if not row:
        raise ValueError("未找到提交记录。")
    submission = dict(row)
    task = conn.execute("SELECT status FROM grading_tasks WHERE id = ?", (submission.get("task_id") or submission.get("grading_task_id"),)).fetchone()
    # Recheck inside the write transaction; the public guard uses its own connection.
    if not task or task["status"] not in {None, "", "草稿", "进行中"}:
        raise ValueError("批改任务不在进行中，不能修改复核记录。")
    if expected_revision is not None:
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected_revision 必须是非负整数。")
        if expected_revision != submission["row_revision"]:
            raise ReviewConflict("报告或复核记录已更新，请刷新后重试。")
    if require_ai:
        if submission.get("match_status") not in {MATCHED, NAME_MISMATCH} or submission.get("ai_status") != AI_DONE:
            raise ValueError("报告必须处于可复核的匹配状态且已完成 AI 初评。")
    return submission


def _load_ai_scores(conn, submission_id: int) -> list[dict]:
    return [dict(row) for row in conn.execute("SELECT * FROM ai_scores WHERE submission_id = ? ORDER BY id ASC", (submission_id,)).fetchall()]


def ai_score_fingerprint(submission: dict, ai_scores: list[dict]) -> str:
    fields = ("rubric_item_id", "item_name", "max_score", "ai_score", "deduction_reason", "evidence_json", "suggestion", "confidence", "need_teacher_review")
    scores = [{field: row.get(field) for field in fields} for row in ai_scores]
    for score in scores:
        score["evidence_json"] = _loads_json(score["evidence_json"], score["evidence_json"])
    scores.sort(key=lambda row: json.dumps(row, sort_keys=True, ensure_ascii=False))
    payload = {
        "submission": {
            "id": submission.get("id"),
            "task_id": submission.get("task_id") or submission.get("grading_task_id"),
            "student_id": submission.get("student_id"),
            "student_no": submission.get("student_no"),
            "student_name": submission.get("student_name"),
            "original_filename": submission.get("original_filename"),
            "anonymized_text_sha256": hashlib.sha256(str(submission.get("anonymized_text") or "").encode("utf-8")).hexdigest(),
        },
        "ai_scores": scores,
        "ai_scored_at": submission.get("ai_scored_at"),
        "ai_prompt_version": submission.get("ai_prompt_version"),
        "ai_raw_response": _loads_json(submission.get("ai_raw_response"), submission.get("ai_raw_response")),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _loads_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default
