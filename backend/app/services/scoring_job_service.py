"""Persisted batch progress; model requests run outside the HTTP request."""
from __future__ import annotations

import json
import logging
from threading import Lock, Thread
import uuid

from app.core.config import get_db_path
from app.db.database import execute, fetch_all, fetch_one, get_connection
from app.services.operation_guard import assert_task_active, business_operation, reserve_business_operation

ACTIVE_STATUSES = {"queued", "running"}
_start_lock = Lock()
_recovered_paths: set[str] = set()
_logger = logging.getLogger(__name__)


def recover_interrupted_jobs() -> None:
    path = str(get_db_path().resolve())
    with _start_lock:
        if path in _recovered_paths:
            return
        with get_connection() as conn:
            conn.execute("UPDATE scoring_jobs SET status = 'interrupted', error = ?, updated_at = CURRENT_TIMESTAMP WHERE status IN ('queued', 'running')",
                         ("上次运行已中断；已完成结果保留，请重新执行未完成报告。",))
            conn.execute("UPDATE submissions SET ai_status = '初评失败', ai_error = ?, row_revision = row_revision + 1 WHERE ai_status = '初评中'",
                         ("系统重启导致初评中断，请重试。",))
        _recovered_paths.add(path)


def get_job(job_id: str) -> dict:
    row = fetch_one("SELECT * FROM scoring_jobs WHERE id = ?", (job_id,))
    if not row:
        raise ValueError("未找到批量初评记录。")
    row["options"] = json.loads(row.pop("options_json"))
    row["results"] = json.loads(row.pop("results_json"))
    row.pop("submission_ids_json", None)
    return row


def latest_job(task_id: int) -> dict | None:
    row = fetch_one("SELECT id FROM scoring_jobs WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,))
    return get_job(row["id"]) if row else None


def submit_job(task_id: int, rescore_completed: bool = False, use_vision: bool = False, image_mode: str = "first_3") -> dict:
    if image_mode not in {"first_3", "all"}:
        raise ValueError("批量截图范围仅支持前 3 张或全部截图。")
    with business_operation(), _start_lock:
        assert_task_active(task_id)
        existing = fetch_one("SELECT id FROM scoring_jobs WHERE task_id = ? AND status IN ('queued', 'running')", (task_id,))
        if existing:
            return get_job(existing["id"])
        rows = fetch_all("""SELECT s.id FROM submissions s
            WHERE COALESCE(s.task_id, s.grading_task_id) = ?
              AND s.match_status IN ('已匹配', '姓名不一致') AND s.parse_status = '解析完成'
            ORDER BY s.student_no, s.id""", (task_id,))
        if not rows:
            raise ValueError("当前任务没有已匹配且解析完成的报告。")
        job_id = uuid.uuid4().hex
        options = {"rescore_completed": rescore_completed, "use_vision": use_vision, "image_mode": image_mode}
        ids = [row["id"] for row in rows]
        execute("INSERT INTO scoring_jobs(id, task_id, status, options_json, submission_ids_json, total) VALUES (?, ?, 'queued', ?, ?, ?)",
                (job_id, task_id, json.dumps(options), json.dumps(ids), len(ids)))
        release = reserve_business_operation()
        try:
            Thread(target=_run_job, args=(job_id, ids, options, release), name=f"scoring-{job_id[:8]}", daemon=True).start()
        except Exception:
            release()
            execute("UPDATE scoring_jobs SET status = 'failed', error = '无法启动批改工作线程' WHERE id = ?", (job_id,))
            raise
        return get_job(job_id)


def cancel_job(job_id: str) -> dict:
    with business_operation():
        get_job(job_id)
        execute("UPDATE scoring_jobs SET cancel_requested = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status IN ('queued', 'running')", (job_id,))
        return get_job(job_id)


def _run_job(job_id: str, ids: list[int], options: dict, release) -> None:
    from app.services.scoring_service import score_submission
    results = []
    success = failed = skipped = 0
    try:
        execute("UPDATE scoring_jobs SET status = 'running', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (job_id,))
        for submission_id in ids:
            job = fetch_one("SELECT task_id, cancel_requested FROM scoring_jobs WHERE id = ?", (job_id,))
            if not job or job["cancel_requested"]:
                execute("UPDATE scoring_jobs SET status = 'cancelled', current_submission_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (job_id,))
                return
            assert_task_active(job["task_id"])
            submission = fetch_one("SELECT * FROM submissions WHERE id = ?", (submission_id,))
            teacher = fetch_one("SELECT id FROM teacher_scores WHERE submission_id = ?", (submission_id,))
            if not submission or teacher or submission.get("review_status") == "已复核":
                result = {"ok": True, "skipped": True, "message": "已有教师复核记录或报告已删除，已跳过。"}
            elif submission.get("ai_status") == "初评完成" and not options["rescore_completed"]:
                result = {"ok": True, "skipped": True, "message": "该报告已有初评结果，已跳过。"}
            else:
                execute("UPDATE scoring_jobs SET current_submission_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (submission_id, job_id))
                try:
                    result = score_submission(submission_id, rescore=options["rescore_completed"], use_vision=options["use_vision"], image_mode=options["image_mode"])
                except Exception as exc:
                    result = {"ok": False, "message": str(exc)}
            if result.get("skipped"):
                skipped += 1
            elif result.get("ok"):
                success += 1
            else:
                failed += 1
            results.append({"submission_id": submission_id, "filename": (submission or {}).get("original_filename", ""),
                            "ok": bool(result.get("ok")), "skipped": bool(result.get("skipped")), "message": result.get("message", "")})
            execute("""UPDATE scoring_jobs SET processed = ?, success = ?, failed = ?, skipped = ?,
                results_json = ?, current_submission_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                    (len(results), success, failed, skipped, json.dumps(results, ensure_ascii=False), job_id))
        execute("UPDATE scoring_jobs SET status = CASE WHEN cancel_requested = 1 THEN 'cancelled' ELSE 'completed' END, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (job_id,))
    except Exception as exc:
        _logger.exception("Batch scoring job failed: %s", job_id)
        execute("UPDATE scoring_jobs SET status = 'failed', error = ?, current_submission_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (str(exc)[:1000], job_id))
    finally:
        release()
