"""Local-only diagnostics with an allowlisted, shareable result; no raw logs/data."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from html.parser import HTMLParser
import importlib
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import subprocess
import tempfile
from threading import Lock, Thread
from uuid import uuid4
from urllib.parse import urlsplit

from app.core.config import DATA_DIR, EXPORTS_DIR, PROJECT_ROOT, UPLOADS_DIR, get_db_path
from app.db.database import SCHEMA_VERSION
from app.services.automatic_backup_service import automatic_backup
from app.services.operation_guard import reserve_business_operation


_lock = Lock()
_result = {"state": "idle", "checks": [], "message": "尚未运行诊断。"}


def _frontend_available():
    root = (PROJECT_ROOT / "frontend/dist").resolve()
    class References(HTMLParser):
        def __init__(self):
            super().__init__()
            self.paths = []

        def handle_starttag(self, tag, attrs):
            values = dict(attrs)
            reference = values.get("src") if tag == "script" else values.get("href") if tag == "link" else None
            if reference and not urlsplit(reference).netloc:
                self.paths.append(urlsplit(reference).path.lstrip("/"))
    try:
        parser = References()
        parser.feed((root / "index.html").read_text(encoding="utf-8-sig"))
        return any(path.endswith(".js") for path in parser.paths) and all(
            (root / path).resolve().is_relative_to(root) and (root / path).is_file() for path in parser.paths)
    except (OSError, ValueError):
        return False


def get_status():
    with _lock:
        return json.loads(json.dumps(_result))


def collect_diagnostics(port: int = 8000) -> dict:
    checks = []
    def add(code, label, status, detail, action=""):
        checks.append({"code": code, "label": label, "status": status, "detail": detail, "action": action})
    versions = {}
    for name, distribution in (("fastapi", "fastapi"), ("uvicorn", "uvicorn"), ("pandas", "pandas"),
                               ("openpyxl", "openpyxl"), ("docx", "python-docx"), ("PIL", "Pillow"),
                               ("fitz", "PyMuPDF"), ("pypdf", "pypdf"), ("openai", "openai"), ("multipart", "python-multipart")):
        try:
            importlib.import_module(name)
            versions[distribution] = importlib.metadata.version(distribution)
        except Exception:
            versions[distribution] = "不可用"
    missing = [name for name, version in versions.items() if version == "不可用"]
    add("dependencies", "内置依赖", "error" if missing else "pass", "缺少或无法导入：" + "、".join(missing) if missing else "主要依赖均可导入。", "请重新完整解压便携包，检查安全软件是否隔离文件。" if missing else "")
    for label, directory in (("数据库目录", DATA_DIR), ("上传目录", UPLOADS_DIR), ("导出目录", EXPORTS_DIR)):
        try:
            if not directory.is_dir():
                raise OSError()
            with tempfile.TemporaryFile(dir=directory) as probe:
                probe.write(b"aigrader-diagnostic")
                probe.flush()
            add("writable_" + str(len(checks)), label, "pass", "临时写入检查通过，探测文件已清理。")
        except OSError:
            add("writable_" + str(len(checks)), label, "error", "目录不可写或不存在。", "将完整程序放在本机可写目录，并检查访问权限。")
    try:
        free = shutil.disk_usage(DATA_DIR).free
        add("disk", "数据磁盘空间", "warning" if free < 2 * 1024**3 else "pass", f"剩余 {free / 1024**3:.2f} GiB。", "建议至少保留 2 GiB，报告和备份较多时需更多空间。")
    except OSError:
        add("disk", "数据磁盘空间", "error", "无法读取磁盘信息。", "检查数据盘是否连接。")
    try:
        with closing(sqlite3.connect(get_db_path().resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.execute("PRAGMA query_only=ON")
            quick = conn.execute("PRAGMA quick_check").fetchall()
            foreign = conn.execute("PRAGMA foreign_key_check").fetchone()
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        healthy = quick == [("ok",)] and foreign is None and version == SCHEMA_VERSION
        add("database", "数据库完整性", "pass" if healthy else "error", "快速完整性、外键及结构版本检查通过。" if healthy else "数据库检查未通过；原始错误内容未纳入分享包。", "先保留数据库副本，请勿直接清空或覆盖。" if not healthy else "")
    except sqlite3.Error:
        add("database", "数据库完整性", "error", "数据库无法只读打开或检查。", "关闭重复实例后重试；请保留原文件及安全备份。")
    available = _frontend_available()
    add("frontend", "前端资源", "pass" if available else "error", "首页引用的脚本、样式和图标资源存在。" if available else "缺少前端构建文件或首页引用的资源。", "重新完整解压便携包。" if not available else "")
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        add("port", "本地服务端口", "pass", f"本机 {port} 端口可连接。")
    except OSError:
        add("port", "本地服务端口", "warning", f"本机 {port} 端口未接受连接。", "核对启动窗口显示的网址；不要随意结束其他程序。")
    from app.services.docx_preview_service import get_preview_converter_status, _find_office_converter
    converter_status = get_preview_converter_status()
    if not converter_status.get("available"):
        add("converter", "文档转换实测", "error", "未发现可用文档转换器。", "检查完整便携包中的 LibreOffice。")
    else:
        try:
            converter = _find_office_converter()
            if not converter:
                raise RuntimeError()
            with tempfile.TemporaryDirectory(prefix="aigrader_diagnostic_") as folder:
                work = Path(folder)
                from docx import Document
                doc = Document()
                doc.add_paragraph("AIGRADER LOCAL DIAGNOSTIC")
                source = work / "probe.docx"
                doc.save(source)
                process = subprocess.run([converter, f"-env:UserInstallation={(work / 'profile').as_uri()}",
                    "--headless", "--nologo", "--nofirststartwizard", "--convert-to", "pdf", "--outdir", str(work), str(source)],
                    capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if process.returncode != 0 or not (work / "probe.pdf").read_bytes().startswith(b"%PDF-"):
                    raise RuntimeError()
            add("converter", "文档转换实测", "pass", "临时 DOCX 转 PDF 成功；未读取学生报告。")
        except Exception:
            add("converter", "文档转换实测", "error", "临时 DOCX 转 PDF 失败或超时。", "检查 LibreOffice 文件完整性、目录权限和安全软件隔离记录。")
    backup = automatic_backup.status()
    backup_error = backup.get("last_error") or backup.get("state") in {"error", "warning"}
    add("backup", "日常备份状态", "warning" if backup_error or not backup.get("enabled") or not backup.get("last_success") else "pass",
        "最近一次备份存在错误。" if backup_error else "日常备份已关闭。" if not backup.get("enabled") else "尚无成功的日常备份。" if not backup.get("last_success") else "已有成功的日常备份。",
        "在日常自动备份标签中核对最近成功时间和备份位置。")
    return {"state": "completed", "id": uuid4().hex, "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "environment": {"system": platform.system(), "release": platform.release(), "machine": platform.machine(), "python": platform.python_version(), "dependencies": versions},
            "checks": checks, "message": "诊断完成。", "passed": sum(c["status"] == "pass" for c in checks),
            "warnings": sum(c["status"] == "warning" for c in checks), "errors": sum(c["status"] == "error" for c in checks),
            "privacy": "仅含白名单检查项、版本和状态；不含 API Key、学生信息、报告正文、原始日志、用户名或完整本机路径。未请求外部 AI。"}


def start_diagnostics(port: int = 8000):
    global _result
    with _lock:
        if _result["state"] == "running":
            return dict(_result)
        release = reserve_business_operation()
        _result = {"state": "running", "checks": [], "message": "正在检查环境、数据库和文档转换能力。"}
    def work():
        global _result
        try:
            result = collect_diagnostics(port)
        except Exception:
            result = {"state": "failed", "checks": [], "message": "诊断未完成，请检查程序文件及目录权限。"}
        finally:
            release()
        with _lock:
            _result = result
    thread = Thread(target=work, name="aigrader-diagnostics", daemon=True)
    try:
        thread.start()
    except BaseException:
        release()
        with _lock:
            _result = {"state": "failed", "checks": [], "message": "诊断线程启动失败。"}
        raise
    return get_status()


def diagnostic_package() -> bytes:
    from io import BytesIO
    from zipfile import ZIP_DEFLATED, ZipFile
    result = get_status()
    if result["state"] != "completed":
        raise ValueError("请先完成一次运行诊断。")
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as package:
        package.writestr("diagnostics.json", json.dumps(result, ensure_ascii=False, indent=2))
        package.writestr("README.txt", result["privacy"])
    return buffer.getvalue()
