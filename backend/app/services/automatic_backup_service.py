"""Daily local backups. Machine preferences are intentionally outside the DB snapshot."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
from threading import Event, RLock, Thread
from uuid import uuid4

from app.core.config import DATA_DIR, EXPORTS_DIR, PROJECT_ROOT, UPLOADS_DIR, get_db_path
from app.services import system_data_service as backups
from app.services.operation_guard import maintenance_operation


class AutomaticBackup:
    def __init__(self, settings_path: Path | None = None):
        self.path = settings_path or DATA_DIR / "maintenance" / "automatic_backup.json"
        self.lock = RLock()
        self.wake = Event()
        self.stop_event = Event()
        self.thread = None
        self.requested = False
        self.running = False
        self.state = "idle"
        self.message = "等待空闲时检查今日备份。"

    def _read(self):
        value = {"enabled": True, "directory": "", "retention": 7, "include_api_keys": False,
                 "last_success": None, "last_attempt": None, "last_error": "", "fingerprint": "", "history": []}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("Invalid backup settings")
                value.update(loaded)
                if (type(value["enabled"]) is not bool or type(value["include_api_keys"]) is not bool
                    or type(value["retention"]) is not int or not 1 <= value["retention"] <= 90
                    or any(not isinstance(value[key], str) for key in ("directory", "fingerprint", "last_error"))
                    or any(value[key] is not None and not isinstance(value[key], str) for key in ("last_success", "last_attempt"))
                    or not isinstance(value["history"], list)
                    or any(not isinstance(item, dict) or not isinstance(item.get("path"), str)
                           or not isinstance(item.get("created_at"), str) or type(item.get("bytes")) is not int
                           or type(item.get("include_api_keys")) is not bool for item in value["history"])):
                    raise ValueError("Invalid backup settings")
            except (OSError, ValueError):
                raise ValueError("自动备份设置文件无法读取，请保留该文件并通过运行诊断检查；未覆盖原设置。")
        return value

    def _save(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def _destination(self, value):
        if not value["directory"]:
            result = backups.BACKUP_DIR / "automatic"
            self._check_destination_links(result)
            return result
        base = Path(value["directory"]).expanduser()
        if not base.is_absolute():
            raise ValueError("备份位置必须是本机绝对路径。")
        self._check_destination_links(base)
        base = base.resolve()
        if str(base).startswith("\\\\"):
            raise ValueError("日常备份请选择本机磁盘，不支持网络共享目录。")
        allowed = backups.BACKUP_DIR.resolve()
        if not base.is_relative_to(allowed):
            for protected in (DATA_DIR, UPLOADS_DIR, EXPORTS_DIR, PROJECT_ROOT / "runtime", PROJECT_ROOT / "backend/app", PROJECT_ROOT / "frontend", PROJECT_ROOT / "scripts"):
                if base.is_relative_to(protected.resolve()):
                    raise ValueError("请勿将备份放入业务数据、上传报告、程序或导出目录内部。")
        result = base / "AIGRADER_AutoBackups"
        self._check_destination_links(result)
        return result

    @staticmethod
    def _check_destination_links(path):
        if any(backups._is_link(parent) for parent in (path, *path.parents)):
            raise ValueError("备份目录及其上级目录不能是符号链接或目录联接。")

    def status(self):
        with self.lock:
            try:
                value = self._read()
                directory = str(self._destination(value))
            except ValueError as exc:
                return {"state": "error", "message": str(exc), "enabled": False, "last_error": str(exc), "history": []}
            return {key: value[key] for key in ("enabled", "directory", "retention", "include_api_keys", "last_success", "last_attempt", "last_error", "history")} | {
                "resolved_directory": directory, "state": "running" if self.running else self.state,
                "message": self.message, "pending": self.requested,
            }

    def configure(self, enabled: bool, directory: str, retention: int, include_api_keys: bool):
        if type(enabled) is not bool or type(include_api_keys) is not bool or type(retention) is not int or not 1 <= retention <= 90:
            raise ValueError("保留份数须为 1—90 的整数。")
        with self.lock:
            if self.running:
                raise ValueError("备份进行中，请完成后再修改设置。")
            value = self._read()
            changed = (value["directory"], value["include_api_keys"]) != (directory.strip(), include_api_keys)
            value.update(enabled=enabled, directory=directory.strip(), retention=retention, include_api_keys=include_api_keys)
            self._destination(value)
            if changed:
                value["fingerprint"] = ""
                value["last_success"] = None
            self._save(value)
            self.state, self.message = "idle", "设置已保存；启用后将在空闲时检查。" if enabled else "日常自动备份已关闭。"
        self.wake.set()
        return self.status()

    def request(self):
        with self.lock:
            self._read()
            if not self.running:
                self.requested = True
                self.state, self.message = "pending", "已请求备份，等待系统空闲。"
        self.wake.set()
        return self.status()

    def _fingerprint(self):
        digest = hashlib.sha256()
        db = get_db_path()
        for path in (db, Path(str(db) + "-wal")):
            if path.exists():
                digest.update(backups._file_digest(path)["sha256"].encode("ascii"))
        if UPLOADS_DIR.exists():
            backups._check_source_tree(UPLOADS_DIR)
            for path in sorted(UPLOADS_DIR.rglob("*")):
                if path.is_file():
                    stat = path.stat()
                    digest.update(f"{path.relative_to(UPLOADS_DIR)}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8"))
        return digest.hexdigest()

    def tick(self, now: datetime | None = None):
        now = now or datetime.now().astimezone()
        with self.lock:
            if self.running:
                return
            value = self._read()
            forced = self.requested
            if not forced and (not value["enabled"] or (value["last_success"] or "")[:10] == now.date().isoformat()):
                return
            self.running = True
        acquired = False
        try:
            with maintenance_operation():
                acquired = True
                fingerprint = self._fingerprint()
                if not forced and fingerprint == value["fingerprint"]:
                    self.state, self.message = "unchanged", "教学数据未变化，无需重复备份。"
                    return
                destination = self._destination(value)
                destination.mkdir(parents=True, exist_ok=True)
                if backups._is_link(destination):
                    raise ValueError("自动备份目录不能是符号链接。")
                estimate = get_db_path().stat().st_size + backups._dir_size(UPLOADS_DIR)
                if shutil.disk_usage(destination).free < max(estimate * 2, 100 * 1024**2):
                    raise ValueError("备份磁盘剩余空间不足，请释放空间或更换备份位置。")
                with self.lock:
                    self.state, self.message = "running", "正在生成并校验日常备份，暂时保护业务数据。"
                    value["last_attempt"] = now.isoformat(timespec="seconds")
                    self._save(value)
                path = backups._create_system_backup(include_api_keys=value["include_api_keys"], include_exports=False,
                    label="daily", destination_dir=destination)
                history = [item for item in value["history"] if Path(item["path"]).is_file()]
                history.append({"path": str(path), "created_at": now.isoformat(timespec="seconds"), "bytes": path.stat().st_size,
                                "include_api_keys": value["include_api_keys"]})
                value.update(history=history, fingerprint=fingerprint, last_success=now.isoformat(timespec="seconds"), last_error="")
                with self.lock:
                    self._save(value)
                # Delete only tracked automatic backups in the current destination, never manual/safety backups.
                local = [item for item in history if Path(item["path"]).parent.resolve() == destination.resolve()]
                cleanup_error = False
                for old in local[:-value["retention"]]:
                    candidate = Path(old["path"])
                    if candidate.name.startswith("实验智评V2_系统数据备份_") and "_daily_" in candidate.name and not backups._is_link(candidate):
                        try:
                            candidate.unlink(missing_ok=True)
                            history.remove(old)
                        except OSError:
                            cleanup_error = True
                value["history"] = history
                if cleanup_error:
                    value["last_error"] = "新备份已成功，但部分过期日常备份无法删除，请检查备份目录权限或文件占用。"
                with self.lock:
                    self._save(value)
                    self.state, self.message = ("warning", value["last_error"]) if cleanup_error else ("success", "日常备份已完成并通过校验。")
        except Exception as exc:
            with self.lock:
                if acquired:
                    value.update(last_error=str(exc), last_attempt=now.isoformat(timespec="seconds"))
                    self._save(value)
                    self.state, self.message = "error", "日常备份失败，请查看错误并重试。"
                else:
                    self.state, self.message = "pending", "系统正在处理请求或批改任务，空闲后自动重试。"
        finally:
            with self.lock:
                self.running = False
                if acquired:
                    self.requested = False

    def start(self):
        if os.getenv("AIGRADER_DISABLE_AUTO_BACKUP") == "1":
            return
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.stop_event.clear()
            self.thread = Thread(target=self._loop, name="aigrader-daily-backup", daemon=True)
            self.thread.start()

    def _loop(self):
        delay = 20
        while not self.stop_event.is_set():
            self.wake.wait(delay)
            self.wake.clear()
            if self.stop_event.is_set():
                break
            try:
                self.tick()
            except Exception as exc:
                with self.lock:
                    self.state, self.message = "error", str(exc)
            delay = 10 if self.requested or self.state == "pending" else 300

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=5)


automatic_backup = AutomaticBackup()
