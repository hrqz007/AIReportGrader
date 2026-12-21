from __future__ import annotations

from fastapi import APIRouter, Query

from app.services import scoring_service, scoring_job_service, scoring_quality_service

router = APIRouter()


@router.get("/quality/{task_id}")
def score_quality(task_id: int, tolerance: float = Query(default=5, ge=0, le=100), sample_ids: str | None = Query(default=None, max_length=20000)):
    selected = None
    if sample_ids is not None:
        try:
            selected = list(dict.fromkeys(int(item) for item in sample_ids.split(",")))
        except ValueError:
            raise ValueError("样本编号格式不正确。")
    return {"ok": True, "data": scoring_quality_service.analyze_task(task_id, tolerance, selected)}


@router.get("/settings")
def get_scoring_settings() -> dict:
    return {"ok": True, "data": {
        "prompt_version": scoring_service.PROMPT_TEMPLATE_VERSION,
        "max_text_chars": scoring_service.MAX_TEXT_CHARS,
        "max_output_tokens": scoring_service.MAX_OUTPUT_TOKENS,
    }}


@router.get("/summary/{task_id}")
def get_ai_summary(task_id: int) -> dict:
    return {"ok": True, "data": scoring_service.get_ai_summary(task_id)}


@router.get("/scores/{submission_id}")
def list_ai_scores(submission_id: int) -> dict:
    return {"ok": True, "data": scoring_service.list_ai_scores(submission_id)}


@router.post("/submissions/{submission_id}/score")
def score_submission(
    submission_id: int,
    rescore: bool = Query(default=True),
    use_vision: bool = Query(default=False),
    image_mode: str = Query(default="first_3"),
    image_indices: str | None = Query(default=None),
) -> dict:
    selected_indices = _parse_image_indices(image_indices)
    return scoring_service.score_submission(
        submission_id,
        rescore=rescore,
        use_vision=use_vision,
        image_mode=image_mode,
        image_indices=selected_indices,
    )


@router.post("/tasks/{task_id}/score")
def score_task(
    task_id: int,
    rescore_completed: bool = Query(default=False),
    use_vision: bool = Query(default=False),
    image_mode: str = Query(default="first_3"),
) -> dict:
    result = scoring_job_service.submit_job(
        task_id,
        rescore_completed=rescore_completed,
        use_vision=use_vision,
        image_mode=image_mode,
    )
    return {"ok": True, "message": "批量初评已提交，可查看实时进度。", "data": result}


@router.get("/jobs/{job_id}")
def get_scoring_job(job_id: str) -> dict:
    return {"ok": True, "data": scoring_job_service.get_job(job_id)}


@router.get("/tasks/{task_id}/latest-job")
def latest_scoring_job(task_id: int) -> dict:
    return {"ok": True, "data": scoring_job_service.latest_job(task_id)}


@router.post("/jobs/{job_id}/cancel")
def cancel_scoring_job(job_id: str) -> dict:
    return {"ok": True, "message": "已请求停止，正在处理的单份报告完成后停止。", "data": scoring_job_service.cancel_job(job_id)}


@router.post("/submissions/{submission_id}/reset")
def reset_submission_ai_status(submission_id: int) -> dict:
    return scoring_service.reset_submission_ai_status(submission_id)


@router.post("/test-default")
def test_default_config() -> dict:
    return scoring_service.test_default_config()


def _parse_image_indices(value: str | None) -> list[int]:
    if not value:
        return []
    indices: list[int] = []
    for part in value.split(","):
        try:
            index = int(part.strip())
        except ValueError:
            continue
        if index > 0:
            indices.append(index)
    return indices
