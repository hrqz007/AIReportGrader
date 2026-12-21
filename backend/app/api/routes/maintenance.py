from __future__ import annotations

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.services.automatic_backup_service import automatic_backup
from app.services import diagnostics_service


router = APIRouter()


class BackupSettings(BaseModel):
    enabled: bool = True
    directory: str = Field(default="", max_length=500)
    retention: int = Field(default=7, ge=1, le=90)
    include_api_keys: bool = False


@router.get("/auto-backup")
def backup_status():
    return {"ok": True, "data": automatic_backup.status()}


@router.put("/auto-backup")
def backup_settings(payload: BackupSettings):
    return {"ok": True, "message": "日常备份设置已保存。", "data": automatic_backup.configure(**payload.model_dump())}


@router.post("/auto-backup/run")
def backup_run():
    return {"ok": True, "data": automatic_backup.request()}


@router.get("/diagnostics")
def diagnostic_status():
    return {"ok": True, "data": diagnostics_service.get_status()}


@router.post("/diagnostics/run")
def diagnostic_run(request: Request):
    return {"ok": True, "data": diagnostics_service.start_diagnostics(request.url.port or 8000)}


@router.get("/diagnostics/download")
def diagnostic_download():
    return Response(diagnostics_service.diagnostic_package(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="AIGRADER_diagnostics.zip"', "Cache-Control": "no-store"})
