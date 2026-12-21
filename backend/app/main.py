from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.router import api_router
from app.core.config import APP_NAME, PROJECT_ROOT, ensure_runtime_dirs
from app.db.database import init_db
from app.services.operation_guard import business_operation
from app.services.scoring_job_service import recover_interrupted_jobs
from app.services.automatic_backup_service import automatic_backup


class MaintenanceGateMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            host = headers.get(b"host", b"").decode("latin-1")
            local_hosts = {"localhost", "127.0.0.1", "::1"}
            try:
                target = urlsplit("http://" + host)
                is_test_client = (scope.get("client") or (None,))[0] == "testclient" and target.hostname == "testserver"
                valid_host = target.hostname in local_hosts or is_test_client
                origin = headers.get(b"origin")
                valid_origin = True
                if origin and scope.get("method") not in {"GET", "HEAD", "OPTIONS"}:
                    source = urlsplit(origin.decode("latin-1"))
                    valid_origin = source.scheme in {"http", "https"} and (
                        (source.hostname in local_hosts and (source.port or 80) in {(target.port or 80), 5173})
                        or (is_test_client and source.hostname == "testserver")
                    )
            except ValueError:
                valid_host = valid_origin = False
            if not valid_host or not valid_origin:
                response = JSONResponse(status_code=403, content={"ok": False, "message": "仅允许从本机实验智评页面执行此操作。", "data": None})
                await response(scope, receive, send)
                return
        maintenance_paths = {
            "/api/system-data/restore",
            "/api/system-data/clear/grading",
            "/api/system-data/clear/business",
        }
        path = scope.get("path", "")
        status_paths = {"/api/system-data/auto-backup", "/api/system-data/diagnostics"}
        if scope["type"] != "http" or not path.startswith("/api/") or (
            scope.get("method") == "POST" and path in maintenance_paths
        ) or (scope.get("method") == "GET" and path in status_paths
        ):
            await self.app(scope, receive, send)
            return
        guard = business_operation()
        try:
            guard.__enter__()
        except ValueError as exc:
            response = JSONResponse(status_code=409, content={"ok": False, "message": str(exc), "data": None})
            await response(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            guard.__exit__(None, None, None)


def create_app() -> FastAPI:
    ensure_runtime_dirs()
    init_db()
    recover_interrupted_jobs()
    @asynccontextmanager
    async def lifespan(_app):
        automatic_backup.start()
        try:
            yield
        finally:
            automatic_backup.stop()

    app = FastAPI(title=APP_NAME, version="2.1.0", lifespan=lifespan)
    app.add_middleware(MaintenanceGateMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router, prefix="/api")
    _mount_frontend_dist(app)

    @app.exception_handler(ValueError)
    async def validation_exception_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"ok": False, "message": str(exc), "data": None})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "message": f"系统内部错误：{exc}", "data": None},
        )

    return app


def _mount_frontend_dist(app: FastAPI) -> None:
    dist_dir = PROJECT_ROOT / "frontend" / "dist"
    index_file = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"
    if not index_file.exists():
        return
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    favicon_headers = {"Cache-Control": "no-store, max-age=0"}

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon_ico() -> FileResponse:
        return FileResponse(
            dist_dir / "favicon.ico",
            media_type="image/x-icon",
            headers=favicon_headers,
        )

    @app.get("/favicon.svg", include_in_schema=False)
    def serve_favicon_svg() -> FileResponse:
        return FileResponse(
            dist_dir / "favicon.svg",
            media_type="image/svg+xml",
            headers=favicon_headers,
        )

    @app.get("/favicon.png", include_in_schema=False)
    def serve_favicon_png() -> FileResponse:
        return FileResponse(
            dist_dir / "favicon.png",
            media_type="image/png",
            headers=favicon_headers,
        )

    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(index_file)

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str) -> FileResponse:
        requested_file = (dist_dir / full_path).resolve()
        if requested_file.is_relative_to(dist_dir.resolve()) and requested_file.is_file():
            return FileResponse(requested_file)
        return FileResponse(index_file)


app = create_app()
