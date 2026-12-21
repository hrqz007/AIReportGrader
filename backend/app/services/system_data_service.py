from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Iterable
from uuid import uuid4

from app.core.config import DATA_DIR, EXPORTS_DIR, UPLOADS_DIR, ensure_runtime_dirs, get_db_path
from app.db import database
from app.db.database import SCHEMA_SQL, init_db
from app.services.operation_guard import business_operation, maintenance_operation


BACKUP_DIR = EXPORTS_DIR / "backups"

CORE_TABLES = [
    "teacher_scores",
    "ai_scores",
    "submissions",
    "grading_tasks",
    "rubric_items",
    "experiments",
    "students",
    "class_students",
    "course_class_links",
    "teaching_classes",
    "courses",
]

AI_CONFIG_TABLES = ["ai_provider_configs"]

FORMAT_VERSION = 1
SCHEMA_VERSION = database.SCHEMA_VERSION
MAX_ARCHIVE_BYTES = 8 * 1024**3
MAX_EXTRACTED_BYTES = 16 * 1024**3
MAX_MEMBER_BYTES = 2 * 1024**3
MAX_MANIFEST_BYTES = 32 * 1024**2
MAX_MEMBERS = 100_000
COPY_CHUNK_BYTES = 1024**2
LEGACY_MANIFEST_KEYS = {
    "system_name", "backup_type", "include_api_keys", "include_exports",
    "created_at", "database", "uploads",
}
VERSIONED_MANIFEST_KEYS = {"format_version", "schema_version", "files", "table_counts", "sqlite_user_version"}


def _now_text() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _ensure_dirs() -> None:
    ensure_runtime_dirs()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def _display_size(size: int | float) -> str:
    size = float(size or 0)
    units = ["B", "KB", "MB", "GB"]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _count_table(conn: sqlite3.Connection, table_name: str) -> int:
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def _file_digest(path: Path) -> dict:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(COPY_CHUNK_BYTES), b""):
            size += len(chunk)
            digest.update(chunk)
    return {"size": size, "sha256": digest.hexdigest()}


def _write_manifest(path: Path, backup_type: str, include_api_keys: bool, include_exports: bool) -> None:
    counts, user_version = _validate_database(path.parent / "data" / "app.db", path.parent)
    manifest = {
        "system_name": "实验智评 V2",
        "backup_type": backup_type,
        "include_api_keys": include_api_keys,
        "include_exports": include_exports,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "database": "data/app.db",
        "uploads": "uploads/",
        "format_version": FORMAT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "sqlite_user_version": user_version,
        "table_counts": counts,
        "files": {
            item.relative_to(path.parent).as_posix(): _file_digest(item)
            for item in sorted(path.parent.rglob("*")) if item.is_file() and item != path
        },
    }
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _copy_database_to(target_db: Path, remove_api_keys: bool = False) -> None:
    init_db()
    source_db = get_db_path()
    target_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as source:
        with closing(sqlite3.connect(str(target_db), timeout=10)) as target:
            source.backup(target)
            target.commit()
    if remove_api_keys:
        with closing(sqlite3.connect(str(target_db), timeout=10)) as conn:
            conn.execute("UPDATE ai_provider_configs SET api_key = ''")
            conn.commit()


def _add_path_to_zip(zip_file: zipfile.ZipFile, source: Path, arc_root: str) -> None:
    if not source.exists():
        return
    if source.is_file():
        zip_file.write(source, arc_root)
        return
    for item in source.rglob("*"):
        if item.is_file():
            arc_name = str(Path(arc_root) / item.relative_to(source)).replace("\\", "/")
            zip_file.write(item, arc_name)


def create_system_backup(*, include_api_keys: bool = True, include_exports: bool = False, label: str | None = None) -> Path:
    with business_operation():
        return _create_system_backup(include_api_keys=include_api_keys, include_exports=include_exports, label=label)


def _create_system_backup(*, include_api_keys: bool = True, include_exports: bool = False, label: str | None = None, destination_dir: Path | None = None) -> Path:
    _ensure_dirs()
    timestamp = _now_text()
    backup_type = "full" if include_api_keys else "demo"
    clean_label = re.sub(r"[^a-zA-Z0-9_-]", "_", str(label or ""))[:48]
    safe_label = f"_{clean_label}" if clean_label else ""
    destination = destination_dir if destination_dir is not None else BACKUP_DIR
    destination.mkdir(parents=True, exist_ok=True)
    zip_path = destination / f"实验智评V2_系统数据备份_{backup_type}{safe_label}_{timestamp}_{uuid4().hex}.zip"

    with tempfile.TemporaryDirectory(prefix="aigrader_v2_backup_", ignore_cleanup_errors=True) as tmp_dir_name:
        tmp_dir = Path(tmp_dir_name)
        data_dir = tmp_dir / "data"
        uploads_dir = tmp_dir / "uploads"
        exports_dir = tmp_dir / "exports"

        _copy_database_to(data_dir / "app.db", remove_api_keys=not include_api_keys)
        _check_source_tree(UPLOADS_DIR)
        if UPLOADS_DIR.exists():
            shutil.copytree(UPLOADS_DIR, uploads_dir, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            uploads_dir.mkdir(parents=True, exist_ok=True)
        if include_exports and EXPORTS_DIR.exists():
            _check_source_tree(EXPORTS_DIR, exclude_backups=True)
            shutil.copytree(EXPORTS_DIR, exports_dir, ignore=lambda _, names: [
                name for name in names if name.casefold() in {"backups", "__pycache__"}
            ])
        manifest_path = tmp_dir / "backup_manifest.json"
        _write_manifest(manifest_path, backup_type, include_api_keys, include_exports)

        # Publish only a completed, validated ZIP; exclusive creation cannot overwrite a backup.
        partial = tmp_dir / "archive.zip"
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
            _add_path_to_zip(zip_file, data_dir / "app.db", "data/app.db")
            _add_path_to_zip(zip_file, uploads_dir, "uploads")
            if include_exports:
                _add_path_to_zip(zip_file, exports_dir, "exports")
            _add_path_to_zip(zip_file, manifest_path, "backup_manifest.json")
        validation = validate_backup_zip(partial)
        if not validation["ok"]:
            raise ValueError(validation["message"])
        created = False
        try:
            with zip_path.open("xb") as output:
                created = True
                with partial.open("rb") as source:
                    shutil.copyfileobj(source, output, COPY_CHUNK_BYTES)
        except BaseException:
            if created:
                zip_path.unlink(missing_ok=True)
            raise

    return zip_path


def validate_backup_zip(zip_path: Path | str) -> dict:
    zip_path = Path(zip_path)
    result = {"ok": False, "message": "", "entries": 0, "manifest": None}
    if not zip_path.exists():
        result["message"] = "备份文件不存在。"
        return result
    try:
        with tempfile.TemporaryDirectory(prefix="aigrader_v2_validate_") as tmp_dir:
            with zipfile.ZipFile(zip_path, "r") as zip_file:
                result["entries"] = len(zip_file.infolist())
                result["manifest"] = _validate_and_extract(zip_file, Path(tmp_dir))
            result["ok"] = True
            result["message"] = "备份包校验通过。"
            return result
    except Exception as exc:
        result["message"] = f"备份包读取失败：{exc}"
        return result


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _check_source_tree(root: Path, *, exclude_backups: bool = False) -> None:
    if _is_link(root):
        raise ValueError(f"不能备份链接目录：{root}")
    if not root.exists():
        return
    for current, dirs, files in os.walk(root, followlinks=False):
        if exclude_backups and Path(current) == root:
            dirs[:] = [name for name in dirs if name.casefold() != "backups"]
        for name in dirs + files:
            path = Path(current) / name
            if _is_link(path) or not (path.is_file() or path.is_dir()):
                raise ValueError(f"不能备份链接或特殊文件：{path}")


def _archive_name(name: str) -> str:
    if not name or "\\" in name or "\x00" in name or len(name) > 1024 or name.endswith("//"):
        raise ValueError(f"备份包包含不安全路径：{name!r}")
    parts = name.rstrip("/").split("/")
    for part in parts:
        if (not part or len(part) > 255 or part in {".", ".."} or part.endswith((".", " "))
                or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0])):
            raise ValueError(f"备份包包含不安全路径：{name!r}")
    return "/".join(parts)


def _zip_members(zip_file: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    position = zip_file.fp.tell()
    archive_size = zip_file.fp.seek(0, os.SEEK_END)
    zip_file.fp.seek(position)
    if archive_size > MAX_ARCHIVE_BYTES:
        raise ValueError("备份包超过大小上限。")
    members = zip_file.infolist()
    if len(members) > MAX_MEMBERS:
        raise ValueError("备份包文件数量超过上限。")
    result = {}
    aliases = {}
    total = 0
    for member in members:
        name = _archive_name(member.orig_filename)
        folded = name.casefold()
        mode = stat.S_IFMT(member.external_attr >> 16)
        if mode not in {0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG} or member.flag_bits & 1:
            raise ValueError("备份包含链接、特殊文件或加密条目。")
        if folded in aliases:
            raise ValueError(f"备份包含重复路径：{name}")
        aliases[folded] = name
        limit = MAX_MANIFEST_BYTES if name == "backup_manifest.json" else MAX_MEMBER_BYTES
        if member.file_size > limit or (member.is_dir() and member.file_size):
            raise ValueError(f"备份包条目超过大小上限：{name}")
        total += member.file_size
        if total > MAX_EXTRACTED_BYTES:
            raise ValueError("备份包解压大小超过上限。")
        if name not in {"backup_manifest.json", "data/app.db", "data", "uploads", "exports"} and not name.startswith(("uploads/", "exports/")):
            raise ValueError(f"备份包包含未知文件：{name}")
        if name in {"data", "uploads", "exports"} and not member.is_dir():
            raise ValueError(f"备份目录被文件占用：{name}")
        if name in {"data/app.db", "backup_manifest.json"} and member.is_dir():
            raise ValueError(f"备份文件被目录占用：{name}")
        if folded == "exports/backups" or folded.startswith("exports/backups/"):
            raise ValueError("备份包不能替换安全备份目录。")
        result[name] = member
    # Reject both file/directory conflicts and case aliases on Windows, including implicit directories.
    directories = {}
    for name, member in result.items():
        parts = name.split("/")
        for end in range(1, len(parts) + int(member.is_dir())):
            parent = "/".join(parts[:end])
            folded = parent.casefold()
            explicit = aliases.get(folded)
            if explicit is not None and (explicit != parent or not result[explicit].is_dir()):
                raise ValueError(f"备份包路径冲突：{name}")
            if directories.setdefault(folded, parent) != parent:
                raise ValueError(f"备份包路径大小写冲突：{name}")
    return result


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"清单含重复字段：{key}")
        result[key] = value
    return result


def _read_manifest(zip_file: zipfile.ZipFile, members: dict) -> dict:
    if not {"data/app.db", "backup_manifest.json"} <= members.keys():
        raise ValueError("备份包缺少数据库或 backup_manifest.json。")
    with zip_file.open(members["backup_manifest.json"]) as source:
        raw = source.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("备份清单超过大小上限。")
    manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
    if not isinstance(manifest, dict) or not LEGACY_MANIFEST_KEYS <= manifest.keys():
        raise ValueError("备份清单字段不完整。")
    versioned = "format_version" in manifest
    expected = LEGACY_MANIFEST_KEYS | (VERSIONED_MANIFEST_KEYS if versioned else set())
    if manifest.keys() != expected:
        raise ValueError("备份清单格式或版本不受支持。")
    if (manifest["system_name"] != "实验智评 V2" or manifest["database"] != "data/app.db"
            or manifest["uploads"] != "uploads/" or type(manifest["include_api_keys"]) is not bool
            or type(manifest["include_exports"]) is not bool
            or manifest["backup_type"] != ("full" if manifest["include_api_keys"] else "demo")):
        raise ValueError("备份清单内容不合法。")
    if not isinstance(manifest["created_at"], str):
        raise ValueError("备份清单时间不合法。")
    datetime.fromisoformat(manifest["created_at"])
    if not manifest["include_exports"] and any(name == "exports" or name.startswith("exports/") for name in members):
        raise ValueError("导出文件与清单声明不一致。")
    if versioned:
        for key, expected_version in (("format_version", FORMAT_VERSION), ("schema_version", SCHEMA_VERSION)):
            if type(manifest[key]) is not int or manifest[key] != expected_version:
                raise ValueError("不支持此备份格式或数据库结构版本。")
        files = manifest["files"]
        actual = {name for name, member in members.items() if not member.is_dir() and name != "backup_manifest.json"}
        if not isinstance(files, dict) or files.keys() != actual:
            raise ValueError("备份文件清单不匹配。")
        for name, info in files.items():
            if (not isinstance(info, dict) or info.keys() != {"size", "sha256"}
                    or type(info["size"]) is not int or info["size"] != members[name].file_size
                    or not isinstance(info["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", info["sha256"])):
                raise ValueError(f"备份文件清单不合法：{name}")
        if (type(manifest["sqlite_user_version"]) is not int or not isinstance(manifest["table_counts"], dict)
                or any(type(value) is not int or value < 0 for value in manifest["table_counts"].values())):
            raise ValueError("数据库清单不合法。")
    return manifest


def _safe_extract(zip_file: zipfile.ZipFile, destination: Path, allowed_roots: Iterable[str]) -> None:
    destination = destination.resolve()
    roots = set(root.rstrip("/") for root in allowed_roots)
    total = 0
    for name, member in _zip_members(zip_file).items():
        if name.split("/")[0] not in roots:
            continue
        target = (destination / name).resolve()
        if not target.is_relative_to(destination):
            raise ValueError(f"备份包包含不安全路径：{name}")
        if member.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with zip_file.open(member) as source, target.open("xb") as output:
            while chunk := source.read(COPY_CHUNK_BYTES):
                size += len(chunk)
                total += len(chunk)
                if size > member.file_size or size > MAX_MEMBER_BYTES or total > MAX_EXTRACTED_BYTES:
                    raise ValueError("备份包实际解压大小超过上限。")
                output.write(chunk)
        if size != member.file_size:
            raise ValueError(f"备份文件长度不匹配：{name}")


def _upload_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("数据库包含空文件路径。")
    normalized = value.replace("\\", "/")
    current_root = UPLOADS_DIR.as_posix().rstrip("/") + "/"
    if normalized.casefold().startswith(current_root.casefold()):
        tail = normalized[len(current_root):]
    else:
        parts = normalized.split("/")
        lowered = [part.casefold() for part in parts]
        tail = "/".join(parts[lowered.index("uploads") + 1:]) if "uploads" in lowered else normalized
    return _archive_name("uploads/" + tail)


def _validate_database(db_path: Path, extracted: Path) -> tuple[dict, int]:
    with db_path.open("rb") as source:
        if source.read(16) != b"SQLite format 3\x00":
            raise ValueError("数据库为空或不是有效 SQLite 数据库。")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema = OFF")
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        if user_version < 0 or user_version > SCHEMA_VERSION:
            raise ValueError("不支持此 SQLite 数据库版本。")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite 完整性校验失败。")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("SQLite 外键完整性校验失败。")
        objects = conn.execute("SELECT name, type, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
        if any(kind in {"view", "trigger"} or "CREATE VIRTUAL TABLE" in (sql or "").upper() for _, kind, sql in objects):
            raise ValueError("备份数据库包含不支持的视图、触发器或虚拟表。")
        tables = {name for name, kind, _ in objects if kind == "table"}
        required = set(CORE_TABLES + AI_CONFIG_TABLES)
        # The pre-review V2 schema is mandatory; additive concurrency fields are migratable.
        with closing(sqlite3.connect(":memory:")) as reference:
            reference.executescript(SCHEMA_SQL)
            known = {row[0] for row in reference.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} - {"sqlite_sequence"}
            if not required <= tables or not tables <= known:
                raise ValueError("备份数据库缺少必需表或包含未知结构。")
            if user_version and "scoring_jobs" not in tables:
                raise ValueError("备份数据库结构与 SQLite 版本不一致。")
            for table in sorted(tables & known):
                expected = reference.execute(f'PRAGMA table_info("{table}")').fetchall()
                actual = {row[1]: row for row in conn.execute(f'PRAGMA table_info("{table}")')}
                for row in expected:
                    if row[1] == "row_revision" and row[1] not in actual and not user_version:
                        continue
                    column = actual.get(row[1])
                    if column is None or column[2].upper() != row[2].upper() or column[5] != row[5]:
                        raise ValueError(f"备份数据库字段不匹配：{table}.{row[1]}")
                    if row[3] and conn.execute(f'SELECT 1 FROM "{table}" WHERE "{row[1]}" IS NULL LIMIT 1').fetchone():
                        raise ValueError(f"备份数据库必填字段为空：{table}.{row[1]}")
                if actual.keys() - {row[1] for row in expected} - {"row_revision"}:
                    raise ValueError(f"备份数据库包含未知字段：{table}")
        relationships = [
            ("teaching_classes", "course_id", "courses"),
            ("course_class_links", "course_id", "courses"), ("course_class_links", "class_id", "teaching_classes"),
            ("class_students", "class_id", "teaching_classes"),
            ("students", "course_id", "courses"), ("students", "class_id", "teaching_classes"),
            ("experiments", "course_id", "courses"), ("rubric_items", "experiment_id", "experiments"),
            ("grading_tasks", "course_id", "courses"), ("grading_tasks", "class_id", "teaching_classes"),
            ("grading_tasks", "experiment_id", "experiments"),
            ("submissions", "task_id", "grading_tasks"), ("submissions", "grading_task_id", "grading_tasks"),
            ("submissions", "student_id", "students"), ("ai_scores", "submission_id", "submissions"),
            ("ai_scores", "task_id", "grading_tasks"), ("ai_scores", "rubric_item_id", "rubric_items"),
            ("teacher_scores", "submission_id", "submissions"), ("teacher_scores", "task_id", "grading_tasks"),
        ]
        for table, column, parent in relationships:
            if conn.execute(f'SELECT 1 FROM "{table}" c LEFT JOIN "{parent}" p ON p.id=c."{column}" '
                            f'WHERE c."{column}" IS NOT NULL AND p.id IS NULL LIMIT 1').fetchone():
                raise ValueError(f"备份数据库关联关系损坏：{table}.{column}")
        context_checks = [
            "SELECT 1 FROM grading_tasks t JOIN experiments e ON e.id = t.experiment_id WHERE e.course_id != t.course_id",
            "SELECT 1 FROM grading_tasks t WHERE NOT EXISTS (SELECT 1 FROM course_class_links l "
            "WHERE l.course_id = t.course_id AND l.class_id = t.class_id)",
            "SELECT 1 FROM submissions s JOIN grading_tasks t ON t.id = COALESCE(s.task_id, s.grading_task_id) "
            "JOIN students st ON st.id = s.student_id WHERE st.class_id != t.class_id "
            "OR (st.course_id IS NOT NULL AND st.course_id != t.course_id)",
            "SELECT 1 FROM ai_scores a JOIN submissions s ON s.id = a.submission_id "
            "WHERE a.task_id IS NOT NULL AND a.task_id != COALESCE(s.task_id, s.grading_task_id)",
            "SELECT 1 FROM teacher_scores a JOIN submissions s ON s.id = a.submission_id "
            "WHERE a.task_id IS NOT NULL AND a.task_id != COALESCE(s.task_id, s.grading_task_id)",
            "SELECT 1 FROM ai_scores a JOIN submissions s ON s.id = a.submission_id "
            "JOIN grading_tasks t ON t.id = COALESCE(s.task_id, s.grading_task_id) "
            "JOIN rubric_items r ON r.id = a.rubric_item_id WHERE r.experiment_id != t.experiment_id",
        ]
        if any(conn.execute(query + " LIMIT 1").fetchone() for query in context_checks):
            raise ValueError("备份数据库课程、教学班或评分上下文不一致。")
        if conn.execute("SELECT 1 FROM submissions WHERE COALESCE(task_id, grading_task_id) IS NULL "
                        "OR task_id != grading_task_id LIMIT 1").fetchone():
            raise ValueError("报告与批改任务的关联关系不一致。")
        for stored_path, image_json in conn.execute("SELECT stored_file_path, image_paths FROM submissions"):
            images = json.loads(image_json or "[]")
            if not isinstance(images, list):
                raise ValueError("报告图片清单不合法。")
            for value in [stored_path, *images]:
                relative = _upload_relative_path(value)
                if not (extracted / relative).is_file():
                    raise ValueError(f"备份包缺少数据库引用文件：{relative}")
        counts = {table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in sorted(tables)}
        return counts, user_version


def _validate_and_extract(zip_file: zipfile.ZipFile, destination: Path) -> dict:
    members = _zip_members(zip_file)
    manifest = _read_manifest(zip_file, members)
    _safe_extract(zip_file, destination, ["data", "uploads", "exports"])
    for name, expected in manifest.get("files", {}).items():
        if _file_digest(destination / name) != expected:
            raise ValueError(f"备份文件哈希不匹配：{name}")
    counts, user_version = _validate_database(destination / "data" / "app.db", destination)
    if "format_version" in manifest and (counts != manifest["table_counts"] or user_version != manifest["sqlite_user_version"]):
        raise ValueError("备份数据库与清单计数或版本不一致。")
    if not manifest["include_api_keys"]:
        with closing(sqlite3.connect((destination / "data" / "app.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            if conn.execute("SELECT 1 FROM ai_provider_configs WHERE COALESCE(api_key, '') != '' LIMIT 1").fetchone():
                raise ValueError("演示备份包含清单未声明的 API Key。")
    return manifest


def restore_system_backup(zip_path: Path | str) -> dict:
    zip_path = Path(zip_path)
    safety_backup = ""
    try:
        with maintenance_operation(), tempfile.TemporaryDirectory(prefix="aigrader_v2_restore_") as tmp_dir_name:
            tmp_dir = Path(tmp_dir_name)
            # Validate the same open archive that is extracted, before touching live state.
            with zipfile.ZipFile(zip_path, "r") as zip_file:
                manifest = _validate_and_extract(zip_file, tmp_dir)
            _ensure_dirs()
            safety_backup = str(_create_system_backup(
                include_api_keys=True, include_exports=manifest["include_exports"], label="before_restore",
            ))
            _install_snapshot(tmp_dir, include_exports=manifest["include_exports"], rebase_paths=True)
        return {
            "ok": True,
            "message": "数据恢复完成。建议刷新页面，或重启系统后继续使用。",
            "safety_backup": str(safety_backup),
        }
    except Exception as exc:
        return {"ok": False, "message": f"恢复失败：{exc}", "safety_backup": str(safety_backup)}


def _normalize_imported_scoring_state(conn: sqlite3.Connection) -> None:
    # Imported workers no longer exist; never rely on the live path's startup recovery cache.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scoring_jobs'").fetchone():
        conn.execute(
            "UPDATE scoring_jobs SET status = 'interrupted', error = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE status IN ('queued', 'running')",
            ("备份恢复导致批量初评中断；已完成结果保留，请手动重试未完成报告。",),
        )
    if conn.execute("SELECT 1 FROM submissions WHERE ai_status = '初评中' LIMIT 1").fetchone():
        columns = {row[1] for row in conn.execute("PRAGMA table_info(submissions)")}
        if "row_revision" not in columns:
            conn.execute("ALTER TABLE submissions ADD COLUMN row_revision INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "UPDATE submissions SET ai_status = '初评失败', ai_error = ?, "
            "row_revision = COALESCE(row_revision, 0) + 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE ai_status = '初评中'",
            ("备份恢复导致初评中断；既有结果保留，请手动重试。",),
        )


def _install_snapshot(snapshot: Path, *, include_exports: bool, rebase_paths: bool = False) -> None:
    db_path = get_db_path()
    live_roots = [db_path.resolve(), UPLOADS_DIR.resolve(), EXPORTS_DIR.resolve()]
    for index, root in enumerate(live_roots):
        if any(root.is_relative_to(other) or other.is_relative_to(root) for other in live_roots[index + 1:]):
            raise ValueError("数据库、上传与导出路径不能互相包含。")
    for root in (db_path, UPLOADS_DIR, EXPORTS_DIR, BACKUP_DIR):
        if _is_link(root):
            raise ValueError(f"恢复目标不能是链接：{root}")

    workspaces = []
    plans = []
    moves = []
    preserve_rollback = False

    def workspace(parent: Path) -> Path:
        path = Path(tempfile.mkdtemp(prefix=".aigrader_restore_", dir=parent))
        workspaces.append(path)
        return path

    try:
        # Stage on each destination filesystem so every switch/undo is a same-volume rename.
        db_work = workspace(db_path.parent)
        prepared_db = db_work / "new.db"
        shutil.copy2(snapshot / "data" / "app.db", prepared_db)
        with closing(sqlite3.connect(str(prepared_db), timeout=10)) as conn:
            conn.execute("PRAGMA journal_mode = DELETE")
            if rebase_paths:
                _normalize_imported_scoring_state(conn)
                rows = conn.execute("SELECT id, stored_file_path, image_paths FROM submissions").fetchall()
                for submission_id, stored, images_json in rows:
                    stored = str(UPLOADS_DIR / _upload_relative_path(stored).removeprefix("uploads/"))
                    images = [str(UPLOADS_DIR / _upload_relative_path(value).removeprefix("uploads/"))
                              for value in json.loads(images_json or "[]")]
                    conn.execute("UPDATE submissions SET stored_file_path = ?, image_paths = ? WHERE id = ?",
                                 (stored, json.dumps(images, ensure_ascii=False), submission_id))
                conn.commit()
        # Sidecars belong to the old database, never the replacement database.
        sidecars = [Path(str(db_path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
        plans.extend((path, None, db_work / ("old" + path.name)) for path in sidecars)
        plans.append((db_path, prepared_db, db_work / "old.db"))

        upload_work = workspace(UPLOADS_DIR.parent)
        prepared_uploads = upload_work / "new"
        if (snapshot / "uploads").exists():
            shutil.copytree(snapshot / "uploads", prepared_uploads)
        else:
            prepared_uploads.mkdir()
        plans.append((UPLOADS_DIR, prepared_uploads, upload_work / "old"))
        if include_exports:
            export_work = workspace(EXPORTS_DIR.parent)
            prepared_exports = export_work / "new"
            if (snapshot / "exports").exists():
                shutil.copytree(snapshot / "exports", prepared_exports)
            else:
                prepared_exports.mkdir()
            old_exports = export_work / "old"
            old_exports.mkdir()
            # Retire all old names before installing new names, including Windows case-only changes.
            for path in sorted(EXPORTS_DIR.iterdir()):
                if path.name.casefold() != "backups":
                    plans.append((path, None, old_exports / path.name))
            for path in sorted(prepared_exports.iterdir()):
                plans.append((EXPORTS_DIR / path.name, path, old_exports / path.name))

        try:
            for live, prepared, rollback in plans:
                if live.exists() or live.is_symlink():
                    os.replace(live, rollback)
                    moves.append((live, rollback))
                if prepared is not None:
                    os.replace(prepared, live)
                    moves.append((prepared, live))
            init_db(force=True)
        except BaseException as exc:
            errors = []
            # Initialization can create new sidecars. Remove only those belonging to the new DB.
            if any(destination == db_path for _, destination in moves):
                for path in sidecars:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as error:
                        errors.append(str(error))
            for original, moved in reversed(moves):
                try:
                    os.replace(moved, original)
                except OSError as error:
                    errors.append(str(error))
            if not errors:
                try:
                    init_db(force=True)
                except Exception as error:
                    errors.append(str(error))
            if errors:
                preserve_rollback = True
                locations = ", ".join(str(path) for path in workspaces)
                raise RuntimeError(f"{exc}；自动回滚未完全完成：{'; '.join(errors)}；保留恢复材料：{locations}") from exc
            raise
    finally:
        if not preserve_rollback:
            for path in workspaces:
                shutil.rmtree(path, ignore_errors=True)


def _delete_table_rows(conn: sqlite3.Connection, tables: Iterable[str]) -> None:
    conn.execute("PRAGMA foreign_keys = OFF")
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table in tables:
        if table in existing:
            conn.execute(f"DELETE FROM {table}")
    for table in tables:
        if "sqlite_sequence" in existing:
            conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))


def _clear_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for item in path.iterdir():
        if item.name == ".gitkeep":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()


def clear_grading_data() -> dict:
    with maintenance_operation():
        safety_backup = _clear_data(["scoring_jobs", "teacher_scores", "ai_scores", "submissions", "grading_tasks"], "before_clear_grading")
        return {
            "ok": True,
            "message": "已清空批改任务、报告提交、AI 初评和教师复核数据；课程、教学班、学生名单、实验任务和评分标准已保留。",
            "safety_backup": str(safety_backup),
        }


def clear_business_data(*, include_ai_configs: bool = False) -> dict:
    with maintenance_operation():
        label = "before_reset_all" if include_ai_configs else "before_clear_business"
        tables = ["scoring_jobs", *CORE_TABLES]
        if include_ai_configs:
            tables = AI_CONFIG_TABLES + tables
        safety_backup = _clear_data(tables, label)
        return {
            "ok": True,
            "message": "已完成系统数据清理。清理前已自动生成安全备份。",
            "safety_backup": str(safety_backup),
        }


def _clear_data(tables: list[str], label: str) -> Path:
    _ensure_dirs()
    safety_backup = _create_system_backup(include_api_keys=True, include_exports=False, label=label)
    with tempfile.TemporaryDirectory(prefix="aigrader_v2_clear_") as tmp_dir:
        snapshot = Path(tmp_dir)
        _copy_database_to(snapshot / "data" / "app.db")
        with closing(sqlite3.connect(str(snapshot / "data" / "app.db"), timeout=10)) as conn:
            _delete_table_rows(conn, tables)
            conn.commit()
        _install_snapshot(snapshot, include_exports=False)
    return safety_backup


def get_system_overview() -> dict:
    with business_operation():
        return _get_system_overview()


def _get_system_overview() -> dict:
    _ensure_dirs()
    init_db()
    db_path = get_db_path()
    with closing(sqlite3.connect(str(db_path), timeout=10)) as conn:
        counts = {
            "courses": _count_table(conn, "courses"),
            "classes": _count_table(conn, "teaching_classes"),
            "class_students": _count_table(conn, "class_students"),
            "course_students": _count_table(conn, "students"),
            "experiments": _count_table(conn, "experiments"),
            "rubric_items": _count_table(conn, "rubric_items"),
            "grading_tasks": _count_table(conn, "grading_tasks"),
            "submissions": _count_table(conn, "submissions"),
            "ai_scores": _count_table(conn, "ai_scores"),
            "teacher_scores": _count_table(conn, "teacher_scores"),
            "ai_configs": _count_table(conn, "ai_provider_configs"),
        }
    db_size = db_path.stat().st_size if db_path.exists() else 0
    uploads_size = _dir_size(UPLOADS_DIR)
    exports_size = _dir_size(EXPORTS_DIR)
    backup_size = _dir_size(BACKUP_DIR)
    return {
        "counts": counts,
        "db_path": str(db_path),
        "db_size": db_size,
        "db_size_text": _display_size(db_size),
        "uploads_size": uploads_size,
        "uploads_size_text": _display_size(uploads_size),
        "exports_size": exports_size,
        "exports_size_text": _display_size(exports_size),
        "backup_size": backup_size,
        "backup_size_text": _display_size(backup_size),
    }


def save_uploaded_backup(data: bytes) -> Path:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("备份包超过大小上限。")
    with BytesIO(data) as source:
        return save_uploaded_backup_stream(source)


def save_uploaded_backup_stream(source: BinaryIO) -> Path:
    """Consume from the current position without closing the caller-owned stream."""
    _ensure_dirs()
    target = BACKUP_DIR / f"uploaded_restore_{_now_text()}_{uuid4().hex}.zip"
    created = False
    size = 0
    try:
        with target.open("xb") as output:
            created = True
            while chunk := source.read(min(COPY_CHUNK_BYTES, MAX_ARCHIVE_BYTES - size + 1)):
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise ValueError("备份包超过大小上限。")
                output.write(chunk)
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise
    return target
