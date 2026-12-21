from __future__ import annotations

from app.db.database import execute, fetch_all, fetch_one, get_connection, sqlite_utc_to_local_text

TASK_ACTIVE = "进行中"
TASK_ENDED = "已结束"
TASK_ARCHIVED = "已归档"
TASK_STATUSES = {TASK_ACTIVE, TASK_ENDED, TASK_ARCHIVED}


def _required(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"{label}不能为空。")
    return text


def _optional(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


def create_grading_task(
    task_name: str,
    course_id: int,
    class_id: int,
    experiment_id: int,
    description: str | None = None,
) -> int:
    task_name = _required(task_name, "批改任务名称")
    course = fetch_one("SELECT id FROM courses WHERE id = ? AND deleted_at IS NULL", (course_id,))
    if course is None:
        raise ValueError("未找到可用课程。")
    if fetch_one("SELECT id FROM teaching_classes WHERE id = ?", (class_id,)) is None:
        raise ValueError("未找到教学班。")
    link = fetch_one(
        "SELECT id FROM course_class_links WHERE course_id = ? AND class_id = ? AND deleted_at IS NULL",
        (course_id, class_id),
    )
    if link is None:
        raise ValueError("所选教学班尚未关联当前课程，不能创建批改任务。")
    experiment = fetch_one("SELECT course_id FROM experiments WHERE id = ?", (experiment_id,))
    if experiment is None:
        raise ValueError("未找到实验任务。")
    if experiment["course_id"] != course_id:
        raise ValueError("所选实验任务不属于当前课程，不能创建批改任务。")
    return execute(
        """
        INSERT INTO grading_tasks (
            task_name, title, course_id, class_id, experiment_id, description, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (task_name, task_name, course_id, class_id, experiment_id, _optional(description), TASK_ACTIVE),
    )


def list_grading_tasks(
    course_id: int | None = None,
    class_id: int | None = None,
    experiment_id: int | None = None,
    include_ended: bool = False,
    status: str | None = None,
) -> list[dict]:
    conditions = []
    params: list[int | str] = []
    status_text = _normalize_status(status) if status else None
    if status_text:
        conditions.append("COALESCE(gt.status, ?) = ?")
        params.extend([TASK_ACTIVE, status_text])
    elif not include_ended:
        conditions.append("COALESCE(gt.status, ?) = ?")
        params.extend([TASK_ACTIVE, TASK_ACTIVE])
    if course_id is not None:
        conditions.append("gt.course_id = ?")
        params.append(course_id)
    if class_id is not None:
        conditions.append("gt.class_id = ?")
        params.append(class_id)
    if experiment_id is not None:
        conditions.append("gt.experiment_id = ?")
        params.append(experiment_id)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = fetch_all(
        f"""
        SELECT
            gt.*,
            c.course_name,
            c.semester AS course_semester,
            tc.class_name,
            e.experiment_name
        FROM grading_tasks gt
        JOIN courses c ON c.id = gt.course_id
        JOIN teaching_classes tc ON tc.id = gt.class_id
        JOIN experiments e ON e.id = gt.experiment_id
        {where_clause}
        ORDER BY gt.created_at DESC, gt.id DESC
        """,
        tuple(params),
    )
    return [_normalize_task(row) for row in rows]


def get_grading_task(task_id: int) -> dict | None:
    row = fetch_one(
        """
        SELECT
            gt.*,
            c.course_name,
            c.semester AS course_semester,
            tc.class_name,
            e.experiment_name
        FROM grading_tasks gt
        JOIN courses c ON c.id = gt.course_id
        JOIN teaching_classes tc ON tc.id = gt.class_id
        JOIN experiments e ON e.id = gt.experiment_id
        WHERE gt.id = ?
        """,
        (task_id,),
    )
    return _normalize_task(row) if row else None


def update_grading_task(task_id: int, task_name: str, description: str | None = None, status: str = TASK_ACTIVE) -> None:
    if get_grading_task(task_id) is None:
        raise ValueError("未找到批改任务。")
    task_name = _required(task_name, "批改任务名称")
    status = _normalize_status(status)
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if status != TASK_ACTIVE:
            _assert_no_running_scoring(conn, task_id)
        conn.execute(
            """
            UPDATE grading_tasks
            SET task_name = ?,
                title = ?,
                description = ?,
                status = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (task_name, task_name, _optional(description), status, task_id),
        )


def _assert_no_running_scoring(conn, task_id: int) -> None:
    job = conn.execute(
        "SELECT id FROM scoring_jobs WHERE task_id = ? AND status IN ('queued', 'running') LIMIT 1",
        (task_id,),
    ).fetchone()
    scoring = conn.execute(
        "SELECT id FROM submissions WHERE COALESCE(task_id, grading_task_id) = ? AND ai_status = '初评中' LIMIT 1",
        (task_id,),
    ).fetchone()
    if job or scoring:
        raise ValueError("该任务仍有排队或执行中的初评作业，不能结束、归档或删除。请等待作业完成，或取消后等待停止。")


def delete_grading_task(task_id: int) -> None:
    from app.services.operation_guard import assert_task_active

    assert_task_active(task_id)
    if count_task_submissions(task_id):
        raise ValueError("该批改任务下已有提交记录，不能直接删除。")
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _assert_no_running_scoring(conn, task_id)
        conn.execute("DELETE FROM grading_tasks WHERE id = ?", (task_id,))


def count_task_submissions(task_id: int) -> int:
    row = fetch_one(
        """
        SELECT COUNT(*) AS count
        FROM submissions
        WHERE COALESCE(task_id, grading_task_id) = ?
        """,
        (task_id,),
    )
    return int(row["count"] or 0)


def _normalize_task(row: dict) -> dict:
    data = dict(row)
    data["task_name"] = data.get("task_name") or data.get("title") or ""
    data["status"] = _normalize_status(data.get("status"))
    data["created_at"] = sqlite_utc_to_local_text(data.get("created_at")) or data.get("created_at")
    data["updated_at"] = sqlite_utc_to_local_text(data.get("updated_at")) or data.get("updated_at")
    return data


def _normalize_status(value: str | None) -> str:
    text = (value or "").strip()
    if not text or text == "草稿":
        return TASK_ACTIVE
    if text not in TASK_STATUSES:
        raise ValueError("不支持的批改任务状态。")
    return text


def _normalize_existing_task_statuses() -> None:
    execute(
        """
        UPDATE grading_tasks
        SET status = ?
        WHERE status IS NULL
           OR TRIM(status) = ''
           OR status = '草稿'
        """,
        (TASK_ACTIVE,),
    )
