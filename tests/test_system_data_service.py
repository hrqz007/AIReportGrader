from __future__ import annotations

import importlib
import io
import json
import os
import sqlite3
import stat
import struct
import sys
import tempfile
import threading
import unittest
import warnings
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


class SystemDataServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = importlib.import_module("app.core.config")
        cls.database = importlib.import_module("app.db.database")
        cls.service = importlib.import_module("app.services.system_data_service")
        cls.guard = importlib.import_module("app.services.operation_guard")

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="aigrader_backup_test_")))
        self.data = self.root / "data"
        self.uploads = self.root / "uploads"
        self.exports = self.root / "exports"
        self.db = self.data / "app.db"
        self.stack.enter_context(patch.dict(os.environ, {
            "AIGRADER_DATA_DIR": str(self.data), "AIGRADER_DB_PATH": str(self.db),
            "AIGRADER_UPLOADS_DIR": str(self.uploads), "AIGRADER_EXPORTS_DIR": str(self.exports),
        }))
        for module in (self.config, self.service):
            for name, value in (("DATA_DIR", self.data), ("UPLOADS_DIR", self.uploads), ("EXPORTS_DIR", self.exports)):
                self.stack.enter_context(patch.object(module, name, value))
        self.stack.enter_context(patch.object(self.service, "BACKUP_DIR", self.exports / "backups"))
        self.stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("Network is forbidden in backup tests")))
        self.config.ensure_runtime_dirs()
        self.report = self.uploads / "1" / "reports" / "report.pdf"
        self.image = self.uploads / "1" / "images" / "1" / "image.png"
        for path, content in ((self.report, b"old report"), (self.image, b"old image")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (self.exports / "grades.xlsx").write_bytes(b"old export")
        self.database.init_db(force=True)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
                INSERT INTO courses (id, name) VALUES (1, 'old course');
                INSERT INTO teaching_classes (id, course_id, name) VALUES (1, 1, 'class');
                INSERT INTO course_class_links (course_id, class_id) VALUES (1, 1);
                INSERT INTO class_students (class_id, student_no, name) VALUES (1, '001', 'student');
                INSERT INTO students (id, course_id, class_id, student_no, name) VALUES (1, 1, 1, '001', 'student');
                INSERT INTO experiments (id, course_id, title) VALUES (1, 1, 'experiment');
                INSERT INTO rubric_items (id, experiment_id, item_name, max_score) VALUES (1, 1, 'rubric', 100);
                INSERT INTO grading_tasks (id, task_name, course_id, class_id, experiment_id) VALUES (1, 'task', 1, 1, 1);
                INSERT INTO ai_provider_configs (provider_name, base_url, api_key, text_model)
                    VALUES ('test only', 'http://invalid.invalid', 'synthetic-test-key', 'fake');
                INSERT INTO scoring_jobs (id, task_id, status, options_json, submission_ids_json)
                    VALUES ('finished-test-job', 1, 'completed', '{}', '[1]');
            """)
            conn.execute("INSERT INTO submissions (id, task_id, grading_task_id, student_id, original_filename, stored_file_path, image_paths) "
                         "VALUES (1, 1, 1, 1, 'report.pdf', ?, ?)", (str(self.report), json.dumps([str(self.image)])))
            conn.execute("INSERT INTO ai_scores (submission_id, task_id, rubric_item_id, ai_score) VALUES (1, 1, 1, 80)")
            conn.execute("INSERT INTO teacher_scores (submission_id, task_id, total_score) VALUES (1, 1, 80)")
            conn.commit()

    def state(self):
        files = {}
        for directory in (self.uploads, self.exports):
            for path in directory.rglob("*"):
                if path.is_file() and not path.is_relative_to(self.exports / "backups"):
                    files[path.relative_to(self.root).as_posix()] = path.read_bytes()
        return self.db.read_bytes(), files

    def legacy_manifest(self, *, include_exports=False):
        return {
            "system_name": "\u5b9e\u9a8c\u667a\u8bc4 V2", "backup_type": "full",
            "include_api_keys": True, "include_exports": include_exports,
            "created_at": "2026-05-01T12:00:00", "database": "data/app.db", "uploads": "uploads/",
        }

    def archive(self, *, db_bytes=None, manifest=None, extra=None, omit=()):
        manifest = self.legacy_manifest() if manifest is None else manifest
        contents = {
            "data/app.db": self.db.read_bytes() if db_bytes is None else db_bytes,
            "backup_manifest.json": json.dumps(manifest).encode(),
            "uploads/1/reports/report.pdf": b"old report",
            "uploads/1/images/1/image.png": b"old image",
        }
        if extra:
            contents.update(extra)
        target = self.root / f"input_{len(list(self.root.glob('input_*.zip')))}.zip"
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in contents.items():
                if name not in omit:
                    archive.writestr(name, content)
        return target

    def mutated_db(self, sql):
        target = self.root / "mutated.db"
        target.write_bytes(self.db.read_bytes())
        with closing(sqlite3.connect(target)) as conn:
            conn.executescript(sql)
            conn.commit()
        return target.read_bytes()

    def reject_unchanged(self, target):
        before = self.state()
        validation = self.service.validate_backup_zip(target)
        self.assertEqual(set(validation), {"ok", "message", "entries", "manifest"})
        self.assertFalse(validation["ok"], validation)
        result = self.service.restore_system_backup(target)
        self.assertEqual(set(result), {"ok", "message", "safety_backup"})
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["safety_backup"], "")
        self.assertEqual(before, self.state())

    def change_live(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE courses SET name = 'new course'")
            conn.commit()
        self.report.write_bytes(b"new report")
        self.image.write_bytes(b"new image")
        (self.uploads / "new-only.txt").write_bytes(b"new file")
        (self.exports / "grades.xlsx").write_bytes(b"new export")
        (self.exports / "new-only.csv").write_bytes(b"new export only")

    def assert_old_restored(self):
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM courses").fetchone()[0], "old course")
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertEqual(self.report.read_bytes(), b"old report")
        self.assertEqual(self.image.read_bytes(), b"old image")
        self.assertFalse((self.uploads / "new-only.txt").exists())

    def test_zero_byte_database_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=b""))

    def test_sqlite_without_application_tables_is_rejected(self):
        empty = self.root / "empty.db"
        with closing(sqlite3.connect(empty)) as conn:
            conn.execute("VACUUM")
        self.reject_unchanged(self.archive(db_bytes=empty.read_bytes()))

    def test_missing_core_table_and_column_are_rejected(self):
        for sql in ("DROP TABLE teacher_scores;", "ALTER TABLE courses DROP COLUMN description;"):
            with self.subTest(sql=sql):
                self.reject_unchanged(self.archive(db_bytes=self.mutated_db(sql)))

    def test_wrong_column_type_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db(
            "ALTER TABLE courses RENAME COLUMN description TO obsolete; ALTER TABLE courses ADD COLUMN description INTEGER;"
        )))

    def test_corrupt_database_is_rejected(self):
        data = bytearray(self.db.read_bytes())
        data[100] = 0xFF
        self.reject_unchanged(self.archive(db_bytes=bytes(data)))

    def test_future_database_version_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db("PRAGMA user_version = 999;")))

    def test_current_version_cannot_claim_missing_concurrency_schema(self):
        for sql in ("DROP TABLE scoring_jobs;", "ALTER TABLE submissions DROP COLUMN row_revision;"):
            with self.subTest(sql=sql):
                self.reject_unchanged(self.archive(db_bytes=self.mutated_db(sql)))

    def test_orphan_business_relationship_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db("UPDATE students SET class_id = 999;")))

    def test_cross_course_context_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db(
            "INSERT INTO courses (id, name) VALUES (2, 'other'); UPDATE experiments SET course_id = 2;"
        )))

    def test_foreign_key_violation_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db(
            "PRAGMA foreign_keys = OFF; ALTER TABLE courses ADD COLUMN invalid_ref INTEGER REFERENCES courses(id); "
            "UPDATE courses SET invalid_ref = 999;"
        )))

    def test_task_alias_conflict_is_rejected(self):
        self.reject_unchanged(self.archive(db_bytes=self.mutated_db("UPDATE submissions SET task_id = NULL, grading_task_id = NULL;")))

    def test_triggers_and_unknown_schema_are_rejected(self):
        for sql in ("CREATE TRIGGER malicious AFTER INSERT ON courses BEGIN DELETE FROM students; END;",
                    "CREATE TABLE future_table (id INTEGER PRIMARY KEY);", "CREATE VIEW future_view AS SELECT * FROM courses;"):
            with self.subTest(sql=sql):
                self.reject_unchanged(self.archive(db_bytes=self.mutated_db(sql)))

    def test_missing_referenced_uploads_are_rejected(self):
        for name in ("uploads/1/reports/report.pdf", "uploads/1/images/1/image.png"):
            with self.subTest(name=name):
                self.reject_unchanged(self.archive(omit=[name]))

    def test_invalid_image_json_and_escaping_database_path_are_rejected(self):
        for sql in ("UPDATE submissions SET image_paths = '{}';",
                    "UPDATE submissions SET stored_file_path = 'uploads/../../outside.pdf';"):
            with self.subTest(sql=sql):
                self.reject_unchanged(self.archive(db_bytes=self.mutated_db(sql)))

    def test_missing_or_incomplete_manifest_is_rejected(self):
        self.reject_unchanged(self.archive(omit=["backup_manifest.json"]))
        self.reject_unchanged(self.archive(manifest={}))
        self.reject_unchanged(self.archive(extra={"backup_manifest.json": b"{}{}"}))

    def test_incorrect_manifest_fields_are_rejected(self):
        for key, value in (("system_name", "other"), ("include_exports", "false"), ("include_api_keys", 1),
                           ("backup_type", "demo"), ("database", "data/other.db"), ("uploads", "elsewhere/"),
                           ("created_at", "invalid"), ("schema_version", 999)):
            with self.subTest(key=key):
                manifest = self.legacy_manifest()
                manifest[key] = value
                self.reject_unchanged(self.archive(manifest=manifest))

    def test_duplicate_manifest_keys_are_rejected(self):
        raw = json.dumps(self.legacy_manifest())[:-1] + ', "include_exports": true}'
        self.reject_unchanged(self.archive(extra={"backup_manifest.json": raw.encode()}))

    def test_traversal_and_windows_aliases_are_rejected(self):
        names = ["uploads/../../escape.txt", "uploads/../../../aigrader_backup_test_evil/escape.txt",
                 "uploads/../uploads/x", "/uploads/evil", "C:/evil", "uploads\\..\\evil",
                 "uploads/file.txt:stream", "uploads/NUL.txt", "uploads/trailing. /x", "uploads//x",
                 "uploads/x/./y", "uploads/x/../y", "uploads/x\x00evil", "uploads//"]
        for name in names:
            with self.subTest(name=name):
                # ZipInfo truncates NUL names on writing, so craft its raw local/central headers below instead.
                if "\x00" in name:
                    continue
                self.reject_unchanged(self.archive(extra={name: b"" if name.endswith("/") else b"evil"}))

    def test_nul_zip_path_is_rejected(self):
        target = self.archive(extra={"uploads/xXevil": b"evil"})
        target.write_bytes(target.read_bytes().replace(b"uploads/xXevil", b"uploads/x\x00evil"))
        self.reject_unchanged(target)

    def test_duplicate_and_case_conflicting_zip_entries_are_rejected(self):
        target = self.archive()
        with warnings.catch_warnings(), zipfile.ZipFile(target, "a") as archive:
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("data/app.db", self.db.read_bytes())
        self.reject_unchanged(target)
        for extra in ({"uploads/A/file": b"a", "uploads/a/other": b"b"},
                      {"uploads/a": b"a", "uploads/a/file": b"b"},
                      {"uploads/Foo": b"a", "uploads/foo": b"b"}):
            self.reject_unchanged(self.archive(extra=extra))

    def test_symlink_zip_entry_is_rejected(self):
        target = self.archive()
        info = zipfile.ZipInfo("uploads/link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(target, "a") as archive:
            archive.writestr(info, "../../outside")
        self.reject_unchanged(target)

    def test_encrypted_entry_is_rejected(self):
        target = self.archive()
        data = bytearray(target.read_bytes())
        offset = data.index(b"PK\x01\x02")
        flags = struct.unpack_from("<H", data, offset + 8)[0]
        struct.pack_into("<H", data, offset + 8, flags | 1)
        target.write_bytes(data)
        self.reject_unchanged(target)

    def test_safe_extract_supports_memory_archives_and_component_containment(self):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w") as archive:
            archive.writestr("uploads/safe.txt", b"safe")
        destination = self.root / "extracted"
        destination.mkdir()
        with zipfile.ZipFile(memory) as archive:
            self.service._safe_extract(archive, destination, ["uploads"])
        self.assertEqual((destination / "uploads" / "safe.txt").read_bytes(), b"safe")
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w") as archive:
            archive.writestr("uploads/../../extracted_evil/escape.txt", b"bad")
        with zipfile.ZipFile(memory) as archive, self.assertRaises(ValueError):
            self.service._safe_extract(archive, destination, ["uploads"])
        self.assertFalse((self.root / "extracted_evil").exists())

    def test_exports_scope_and_backup_directory_are_enforced(self):
        self.reject_unchanged(self.archive(extra={"exports/grades.xlsx": b"unexpected"}))
        for name in ("exports/backups/old.zip", "exports/Backups/old.zip"):
            self.reject_unchanged(self.archive(manifest=self.legacy_manifest(include_exports=True), extra={name: b"bad"}))

    def test_archive_member_total_count_and_manifest_limits(self):
        target = self.archive()
        for name, limit in (("MAX_ARCHIVE_BYTES", 5), ("MAX_MEMBER_BYTES", 5), ("MAX_EXTRACTED_BYTES", 5),
                            ("MAX_MEMBERS", 1), ("MAX_MANIFEST_BYTES", 5)):
            with self.subTest(name=name), patch.object(self.service, name, limit):
                self.reject_unchanged(target)

    def test_crc_corruption_is_rejected(self):
        target = self.root / "bad_crc.zip"
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("backup_manifest.json", json.dumps(self.legacy_manifest()))
            archive.writestr("data/app.db", self.db.read_bytes())
            archive.writestr("uploads/1/reports/report.pdf", b"old report")
            archive.writestr("uploads/1/images/1/image.png", b"old image")
        with zipfile.ZipFile(target) as archive:
            offset = archive.getinfo("uploads/1/reports/report.pdf").header_offset
        content = bytearray(target.read_bytes())
        name_len, extra_len = struct.unpack_from("<HH", content, offset + 26)
        content[offset + 30 + name_len + extra_len] ^= 0xFF
        target.write_bytes(content)
        self.reject_unchanged(target)

    def test_non_zip_and_truncated_zip_are_rejected(self):
        target = self.root / "invalid.zip"
        target.write_bytes(b"not a zip")
        self.reject_unchanged(target)
        target = self.archive()
        target.write_bytes(target.read_bytes()[:-12])
        self.reject_unchanged(target)

    def test_new_manifest_round_trip_and_export_restoration(self):
        target = self.service.create_system_backup(include_exports=True)
        validation = self.service.validate_backup_zip(target)
        self.assertTrue(validation["ok"], validation)
        manifest = validation["manifest"]
        self.assertEqual(manifest["format_version"], 1)
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["table_counts"]["submissions"], 1)
        self.assertIn("exports/grades.xlsx", manifest["files"])
        self.change_live()
        result = self.service.restore_system_backup(target)
        self.assertTrue(result["ok"], result)
        self.assert_old_restored()
        self.assertEqual((self.exports / "grades.xlsx").read_bytes(), b"old export")
        self.assertFalse((self.exports / "new-only.csv").exists())
        self.assertTrue(target.exists())
        safety = Path(result["safety_backup"])
        self.assertTrue(safety.exists())
        safety_validation = self.service.validate_backup_zip(safety)
        self.assertTrue(safety_validation["ok"], safety_validation)
        self.assertTrue(safety_validation["manifest"]["include_exports"])
        self.assertTrue(self.service.restore_system_backup(safety)["ok"])
        self.assertEqual(self.report.read_bytes(), b"new report")
        self.assertEqual((self.exports / "new-only.csv").read_bytes(), b"new export only")

    def test_restore_without_exports_preserves_current_exports(self):
        target = self.service.create_system_backup(include_exports=False)
        self.change_live()
        self.assertTrue(self.service.restore_system_backup(target)["ok"])
        self.assert_old_restored()
        self.assertEqual((self.exports / "grades.xlsx").read_bytes(), b"new export")
        self.assertTrue((self.exports / "new-only.csv").exists())

    def test_empty_export_scope_clears_exports_but_keeps_backups(self):
        target = self.archive(manifest=self.legacy_manifest(include_exports=True))
        self.assertTrue(self.service.restore_system_backup(target)["ok"])
        self.assertEqual([path.name for path in self.exports.iterdir()], ["backups"])
        self.assertTrue(list((self.exports / "backups").glob("*.zip")))

    def test_export_case_changes_and_file_directory_transitions(self):
        manifest = self.legacy_manifest(include_exports=True)
        target = self.archive(manifest=manifest, extra={
            "exports/GRADES.xlsx": b"upper-case export",
            "exports/folder/inside.txt": b"inside directory",
            "exports/was-directory": b"now a file",
        })
        (self.exports / "folder").write_bytes(b"was file")
        (self.exports / "was-directory").mkdir()
        (self.exports / "was-directory" / "old.txt").write_bytes(b"old nested file")
        before = self.state()
        original = os.replace

        def fail_after_case_change(source, destination):
            if Path(destination) == self.exports / "was-directory" and Path(source).parent.name == "new":
                raise OSError("injected export case rollback")
            return original(source, destination)

        with patch.object(self.service.os, "replace", side_effect=fail_after_case_change):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertEqual(before, self.state())
        result = self.service.restore_system_backup(target)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.exports / "GRADES.xlsx").read_bytes(), b"upper-case export")
        self.assertEqual((self.exports / "folder" / "inside.txt").read_bytes(), b"inside directory")
        self.assertEqual((self.exports / "was-directory").read_bytes(), b"now a file")

    def test_wal_database_backup_and_restore(self):
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0], "wal")
            conn.execute("UPDATE courses SET name = 'old course'")
            conn.commit()
        target = self.service.create_system_backup()
        self.assertTrue(self.service.validate_backup_zip(target)["ok"])
        self.change_live()
        result = self.service.restore_system_backup(target)
        self.assertTrue(result["ok"], result)
        self.assert_old_restored()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_legacy_v2_missing_new_schema_is_migrated_and_paths_rebased(self):
        data = self.mutated_db("DROP TABLE scoring_jobs; ALTER TABLE submissions DROP COLUMN row_revision; "
                               "PRAGMA user_version = 0; UPDATE submissions SET stored_file_path = 'C:/old/backend/uploads/1/reports/report.pdf', "
                               "image_paths = '[\"C:/old/backend/uploads/1/images/1/image.png\"]';")
        target = self.archive(db_bytes=data)
        self.assertTrue(self.service.validate_backup_zip(target)["ok"])
        self.change_live()
        result = self.service.restore_system_backup(target)
        self.assertTrue(result["ok"], result)
        self.assert_old_restored()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT row_revision FROM submissions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scoring_jobs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT stored_file_path FROM submissions").fetchone()[0], str(self.report))
            self.assertEqual(json.loads(conn.execute("SELECT image_paths FROM submissions").fetchone()[0]), [str(self.image)])

    def seed_running_scoring(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE submissions SET ai_status = ?, row_revision = 10, ai_total_score = 80, "
                         "ai_raw_response = 'preserved raw result', ai_overall_comment = 'preserved AI comment', "
                         "ai_error = 'previous error', teacher_total_score = 80, teacher_overall_comment = 'preserved review', "
                         "updated_at = '2026-01-01 00:00:00' WHERE id = 1", ("\u521d\u8bc4\u4e2d",))
            for submission_id, status in ((2, "\u521d\u8bc4\u4e2d"), (3, "\u521d\u8bc4\u5b8c\u6210")):
                conn.execute("INSERT INTO submissions (id, task_id, grading_task_id, original_filename, stored_file_path, "
                             "ai_status, row_revision, ai_total_score, ai_raw_response, updated_at) "
                             "VALUES (?, 1, 1, 'report.pdf', ?, ?, 7, 75, 'other result', '2026-01-01 00:00:00')",
                             (submission_id, str(self.report), status))
            for status in ("queued", "running", "failed", "cancelled", "interrupted"):
                conn.execute("INSERT INTO scoring_jobs (id, task_id, status, options_json, submission_ids_json, "
                             "total, processed, success, results_json, current_submission_id, error, updated_at) "
                             "VALUES (?, 1, ?, '{}', '[1, 3]', 2, 1, 1, '[{\"submission_id\":3,\"ok\":true}]', "
                             "1, 'previous job error', '2026-01-01 00:00:00')", ("job-" + status, status))
            conn.commit()

    def scoring_records(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return {table: {row["id"]: dict(row) for row in conn.execute(f"SELECT * FROM {table}")}
                    for table in ("submissions", "scoring_jobs", "ai_scores", "teacher_scores")}

    def test_restore_interrupts_imported_jobs_despite_recovery_cache_and_preserves_results(self):
        self.seed_running_scoring()
        before = self.scoring_records()
        job_service = importlib.import_module("app.services.scoring_job_service")
        release = self.guard.reserve_business_operation()
        try:
            target = self.service.create_system_backup()
        finally:
            release()
        archive_before = target.read_bytes()
        self.assertEqual(before, self.scoring_records())
        self.assertTrue(self.service.validate_backup_zip(target)["ok"])
        with patch.object(job_service, "_recovered_paths", {str(self.db.resolve())}), \
                patch.object(threading.Thread, "start", side_effect=AssertionError("Restore must not start AI workers")):
            job_service.recover_interrupted_jobs()
            self.assertEqual(before, self.scoring_records())
            result = self.service.restore_system_backup(target)
            self.assertTrue(result["ok"], result)
            after = self.scoring_records()
            job_service.recover_interrupted_jobs()
            self.assertEqual(after, self.scoring_records())
        self.assertEqual(target.read_bytes(), archive_before)
        self.assertEqual(before["ai_scores"], after["ai_scores"])
        self.assertEqual(before["teacher_scores"], after["teacher_scores"])
        for submission_id, old in before["submissions"].items():
            new = after["submissions"][submission_id]
            if old["ai_status"] == "\u521d\u8bc4\u4e2d":
                self.assertEqual(new["ai_status"], "\u521d\u8bc4\u5931\u8d25")
                self.assertEqual(new["row_revision"], old["row_revision"] + 1)
                self.assertNotEqual(new["ai_error"], old["ai_error"])
                self.assertNotEqual(new["updated_at"], old["updated_at"])
            else:
                for field in ("ai_status", "ai_error", "row_revision", "updated_at"):
                    self.assertEqual(old[field], new[field])
            for field in old.keys() - {"ai_status", "ai_error", "row_revision", "updated_at", "image_paths"}:
                self.assertEqual(old[field], new[field], field)
            self.assertEqual(json.loads(old["image_paths"] or "[]"), json.loads(new["image_paths"]))
        for job_id, old in before["scoring_jobs"].items():
            new = after["scoring_jobs"][job_id]
            if old["status"] in {"queued", "running"}:
                self.assertEqual(new["status"], "interrupted")
                self.assertNotEqual(new["error"], old["error"])
                self.assertNotEqual(new["updated_at"], old["updated_at"])
                for field in old.keys() - {"status", "error", "updated_at"}:
                    self.assertEqual(old[field], new[field], field)
            else:
                self.assertEqual(old, new)
        normalized_backup = self.service.create_system_backup()
        self.assertTrue(self.service.restore_system_backup(normalized_backup)["ok"])
        self.assertEqual(after, self.scoring_records())

    def test_interrupted_legacy_import_without_jobs_or_revision(self):
        self.seed_running_scoring()
        before = self.scoring_records()
        data = self.mutated_db("DROP TABLE scoring_jobs; ALTER TABLE submissions DROP COLUMN row_revision; PRAGMA user_version = 0;")
        target = self.archive(db_bytes=data)
        self.assertTrue(self.service.validate_backup_zip(target)["ok"])
        result = self.service.restore_system_backup(target)
        self.assertTrue(result["ok"], result)
        after = self.scoring_records()
        self.assertEqual(after["scoring_jobs"], {})
        self.assertEqual(before["ai_scores"], after["ai_scores"])
        self.assertEqual(before["teacher_scores"], after["teacher_scores"])
        for submission_id in (1, 2):
            self.assertEqual(after["submissions"][submission_id]["ai_status"], "\u521d\u8bc4\u5931\u8d25")
            self.assertEqual(after["submissions"][submission_id]["row_revision"], 1)
            self.assertEqual(after["submissions"][submission_id]["ai_raw_response"], before["submissions"][submission_id]["ai_raw_response"])
        self.assertEqual(after["submissions"][3]["ai_status"], "\u521d\u8bc4\u5b8c\u6210")
        self.assertEqual(after["submissions"][3]["row_revision"], 0)

    def test_restore_normalizes_only_staging_and_rollback_preserves_current_running_state(self):
        self.seed_running_scoring()
        target = self.service.create_system_backup()
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE submissions SET row_revision = 100, ai_raw_response = 'current live result' WHERE id = 1")
            conn.execute("UPDATE scoring_jobs SET processed = 0, success = 0 WHERE status IN ('queued', 'running')")
            conn.commit()
        before = self.state()
        records_before = self.scoring_records()
        original_replace = os.replace
        original_init = self.service.init_db
        for failure in ("files", "initialization"):
            with self.subTest(failure=failure):
                staged = []
                forced = []

                def replace(source, destination):
                    if Path(source) == self.db and Path(destination).name == "old.db":
                        self.assertEqual(before, self.state())
                    if Path(source).name == "new.db" and Path(destination) == self.db:
                        with closing(sqlite3.connect(Path(source).as_uri() + "?mode=ro", uri=True)) as conn:
                            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scoring_jobs WHERE status IN ('queued', 'running')").fetchone()[0], 0)
                            self.assertEqual(conn.execute("SELECT ai_status, row_revision FROM submissions WHERE id = 1").fetchone(),
                                             ("\u521d\u8bc4\u5931\u8d25", 11))
                        staged.append(True)
                    if failure == "files" and Path(source).name == "new" and Path(destination) == self.uploads:
                        raise OSError("injected file switch failure")
                    return original_replace(source, destination)

                def initialize(*args, **kwargs):
                    result = original_init(*args, **kwargs)
                    if kwargs.get("force"):
                        forced.append(True)
                        if failure == "initialization" and len(forced) == 1:
                            raise OSError("injected initialization failure")
                    return result

                with patch.object(self.service.os, "replace", side_effect=replace), patch.object(self.service, "init_db", side_effect=initialize):
                    result = self.service.restore_system_backup(target)
                self.assertFalse(result["ok"], result)
                self.assertEqual(staged, [True])
                self.assertEqual(before, self.state())
                self.assertEqual(records_before, self.scoring_records())

    def test_imported_job_normalization_failure_keeps_live_state(self):
        self.seed_running_scoring()
        target = self.service.create_system_backup()
        before = self.state()
        with patch.object(self.service, "_normalize_imported_scoring_state", side_effect=sqlite3.DatabaseError("injected staging failure")):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertIn("injected staging failure", result["message"])
        self.assertEqual(before, self.state())
        self.assertEqual(list(self.root.rglob(".aigrader_restore_*")), [])

    def test_legitimate_empty_system_backup_is_accepted(self):
        data = self.mutated_db(";".join(f'DELETE FROM "{table}"' for table in
                                       ["scoring_jobs", *self.service.CORE_TABLES, *self.service.AI_CONFIG_TABLES]) + ";")
        target = self.archive(db_bytes=data, omit=["uploads/1/reports/report.pdf", "uploads/1/images/1/image.png"])
        self.assertTrue(self.service.validate_backup_zip(target)["ok"])
        self.assertTrue(self.service.restore_system_backup(target)["ok"])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0], 0)
        self.assertEqual(list(self.uploads.iterdir()), [])

    def tamper_new_backup(self, mutate):
        source = self.service.create_system_backup()
        with zipfile.ZipFile(source) as archive:
            entries = {info.filename: archive.read(info) for info in archive.infolist()}
        manifest = json.loads(entries["backup_manifest.json"])
        mutate(manifest, entries)
        entries["backup_manifest.json"] = json.dumps(manifest).encode()
        target = self.root / "tampered.zip"
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
        return target

    def test_manifest_hash_size_inventory_counts_and_versions(self):
        mutations = [
            lambda m, e: e.__setitem__("uploads/1/reports/report.pdf", b"BAD report"),
            lambda m, e: m["files"]["data/app.db"].__setitem__("size", 0),
            lambda m, e: m["files"].pop("data/app.db"),
            lambda m, e: e.__setitem__("uploads/unlisted.txt", b"not in manifest"),
            lambda m, e: m["table_counts"].__setitem__("courses", 99),
            lambda m, e: m.__setitem__("sqlite_user_version", 0),
            lambda m, e: m.__setitem__("schema_version", 999),
            lambda m, e: m.__setitem__("format_version", 999),
            lambda m, e: m.__setitem__("format_version", True),
            lambda m, e: m.pop("format_version"),
        ]
        for index, mutation in enumerate(mutations):
            with self.subTest(index=index):
                self.reject_unchanged(self.tamper_new_backup(mutation))

    def test_demo_backup_removes_keys_and_legacy_false_declaration_is_rejected(self):
        target = self.service.create_system_backup(include_api_keys=False)
        validation = self.service.validate_backup_zip(target)
        self.assertTrue(validation["ok"], validation)
        self.assertEqual(validation["manifest"]["backup_type"], "demo")
        manifest = self.legacy_manifest()
        manifest.update(include_api_keys=False, backup_type="demo")
        self.reject_unchanged(self.archive(manifest=manifest))
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT api_key FROM ai_provider_configs").fetchone()[0], "synthetic-test-key")

    def test_safe_unique_backup_and_upload_names(self):
        with patch.object(self.service, "_now_text", return_value="same-time"):
            first = self.service.create_system_backup(label="../../bad:C/label")
            second = self.service.create_system_backup(label="../../bad:C/label")
            upload1 = self.service.save_uploaded_backup(b"first")
            upload2 = self.service.save_uploaded_backup(b"second")
        self.assertEqual(len({first, second, upload1, upload2}), 4)
        for path in (first, second, upload1, upload2):
            self.assertEqual(path.parent, self.exports / "backups")
            self.assertNotIn("..", path.name)
        self.assertEqual(upload1.read_bytes(), b"first")
        with patch.object(self.service, "MAX_ARCHIVE_BYTES", 1), self.assertRaises(ValueError):
            self.service.save_uploaded_backup(b"oversized")

    def test_stream_upload_is_chunked_and_does_not_close_or_rewind_source(self):
        reads = []

        class TrackingStream(io.BytesIO):
            def read(stream, size=-1):
                self.assertGreater(size, 0)
                reads.append(size)
                return super().read(size)

        with TrackingStream(b"skip:streamed backup content") as source:
            source.seek(5)
            with patch.object(self.service, "COPY_CHUNK_BYTES", 4):
                target = self.service.save_uploaded_backup_stream(source)
            self.assertFalse(source.closed)
            self.assertEqual(target.read_bytes(), b"streamed backup content")
            self.assertGreater(len(reads), 1)
            self.assertLessEqual(max(reads), 4)

    def test_stream_upload_exact_limit_empty_and_over_limit(self):
        with patch.object(self.service, "MAX_ARCHIVE_BYTES", 4):
            exact = self.service.save_uploaded_backup_stream(io.BytesIO(b"1234"))
            self.assertEqual(exact.read_bytes(), b"1234")
            empty = self.service.save_uploaded_backup_stream(io.BytesIO(b""))
            self.assertEqual(empty.read_bytes(), b"")
            before = {path.name for path in self.service.BACKUP_DIR.iterdir()}
            with io.BytesIO(b"12345") as source, self.assertRaises(ValueError):
                self.service.save_uploaded_backup_stream(source)
            self.assertEqual({path.name for path in self.service.BACKUP_DIR.iterdir()}, before)

    def test_stream_upload_read_failure_removes_partial_file(self):
        class FailingStream(io.BytesIO):
            def read(stream, size=-1):
                if stream.tell():
                    raise OSError("injected stream read failure")
                return super().read(2)

        with FailingStream(b"abcdef") as source:
            with self.assertRaisesRegex(OSError, "injected stream read failure"):
                self.service.save_uploaded_backup_stream(source)
            self.assertFalse(source.closed)
        self.assertEqual(list(self.service.BACKUP_DIR.iterdir()), [])

    def test_stream_upload_write_and_close_failure_remove_partial_file(self):
        original_open = Path.open
        for failure in ("write", "close"):
            with self.subTest(failure=failure):
                class FailingOutput:
                    def __init__(output, raw):
                        output.raw = raw

                    def __enter__(output):
                        return output

                    def write(output, data):
                        output.raw.write(data[:1])
                        if failure == "write":
                            raise OSError("injected stream write failure")
                        return len(data)

                    def __exit__(output, exc_type, exc, traceback):
                        output.raw.close()
                        if failure == "close":
                            raise OSError("injected stream close failure")

                def failing_open(path, mode="r", *args, **kwargs):
                    raw = original_open(path, mode, *args, **kwargs)
                    return FailingOutput(raw) if mode == "xb" else raw

                with patch.object(Path, "open", failing_open), self.assertRaisesRegex(OSError, "injected stream"):
                    self.service.save_uploaded_backup_stream(io.BytesIO(b"abcdef"))
                self.assertEqual(list(self.service.BACKUP_DIR.iterdir()), [])

    def test_stream_upload_collision_does_not_delete_existing_file(self):
        with patch.object(self.service, "_now_text", return_value="fixed"), patch.object(self.service, "uuid4") as uid:
            uid.return_value.hex = "fixed"
            first = self.service.save_uploaded_backup_stream(io.BytesIO(b"keep me"))
            with self.assertRaises(FileExistsError):
                self.service.save_uploaded_backup_stream(io.BytesIO(b"collision"))
        self.assertEqual(first.read_bytes(), b"keep me")

    def test_restore_rolls_back_every_replacement_step(self):
        target = self.service.create_system_backup(include_exports=True)
        self.change_live()
        for kind in ("old_db", "new_db", "old_uploads", "new_uploads", "exports"):
            with self.subTest(kind=kind):
                before = self.state()
                original_replace = os.replace
                failures = []

                def fail_once(source, destination):
                    source, destination = Path(source), Path(destination)
                    fail = {
                        "old_db": source == self.db,
                        "new_db": destination == self.db and source.name == "new.db",
                        "old_uploads": source == self.uploads,
                        "new_uploads": destination == self.uploads and source.name == "new",
                        "exports": destination == self.exports / "grades.xlsx" and source.parent.name == "new",
                    }[kind]
                    if fail and not failures:
                        failures.append(True)
                        raise PermissionError("injected replacement failure")
                    return original_replace(source, destination)

                with patch.object(self.service.os, "replace", side_effect=fail_once):
                    result = self.service.restore_system_backup(target)
                self.assertEqual(failures, [True])
                self.assertFalse(result["ok"], result)
                self.assertIn("injected replacement failure", result["message"])
                self.assertEqual(before, self.state())
                self.assertTrue(Path(result["safety_backup"]).exists())
                self.assertEqual(list(self.root.rglob(".aigrader_restore_*")), [])

    def test_staging_copy_failure_does_not_change_live_state(self):
        target = self.service.create_system_backup(include_exports=True)
        self.change_live()
        before = self.state()
        original = self.service.shutil.copy2

        def fail_preparation(source, destination, *args, **kwargs):
            if Path(destination).name == "new.db":
                raise OSError("injected disk full")
            return original(source, destination, *args, **kwargs)

        with patch.object(self.service.shutil, "copy2", side_effect=fail_preparation):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertIn("injected disk full", result["message"])
        self.assertEqual(before, self.state())

    def test_staging_file_copy_failure_does_not_change_live_state(self):
        target = self.service.create_system_backup(include_exports=True)
        self.change_live()
        before = self.state()
        original = self.service.shutil.copytree

        def fail_preparation(source, destination, *args, **kwargs):
            if Path(destination).name == "new" and Path(source).name in {"uploads", "exports"}:
                raise OSError("injected report copy failure")
            return original(source, destination, *args, **kwargs)

        with patch.object(self.service.shutil, "copytree", side_effect=fail_preparation):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertIn("injected report copy failure", result["message"])
        self.assertEqual(before, self.state())

    def test_safety_backup_failure_does_not_change_live_state(self):
        target = self.archive()
        before = self.state()
        with patch.object(self.service, "_create_system_backup", side_effect=OSError("injected backup failure")):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["safety_backup"], "")
        self.assertEqual(before, self.state())

    def test_failed_initialization_rolls_back_database_and_files(self):
        target = self.service.create_system_backup(include_exports=True)
        self.change_live()
        before = self.state()
        original = self.service.init_db
        forced = []

        def fail_once(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs.get("force"):
                forced.append(True)
                if len(forced) == 1:
                    raise sqlite3.DatabaseError("injected migration failure")
            return result

        with patch.object(self.service, "init_db", side_effect=fail_once):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertEqual(len(forced), 2)
        self.assertEqual(before, self.state())

    def test_failed_rollback_preserves_material_and_does_not_create_empty_database(self):
        target = self.service.create_system_backup()
        self.change_live()
        old_db = self.db.read_bytes()
        original = os.replace

        def fail_restore_and_undo(source, destination):
            source, destination = Path(source), Path(destination)
            if destination == self.uploads and source.name == "new":
                raise OSError("injected switch failure")
            if destination == self.db and source.name == "old.db":
                raise OSError("injected persistent rollback failure")
            return original(source, destination)

        with patch.object(self.service.os, "replace", side_effect=fail_restore_and_undo):
            result = self.service.restore_system_backup(target)
        self.assertFalse(result["ok"], result)
        self.assertIn("injected persistent rollback failure", result["message"])
        self.assertFalse(self.db.exists())
        candidates = list(self.root.rglob("old.db"))
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].read_bytes(), old_db)
        self.assertTrue(Path(result["safety_backup"]).exists())

    def test_clear_grading_preserves_reference_data_and_clears_jobs(self):
        result = self.service.clear_grading_data()
        self.assertTrue(result["ok"])
        with closing(sqlite3.connect(self.db)) as conn:
            for table in ("scoring_jobs", "grading_tasks", "submissions", "ai_scores", "teacher_scores"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            for table in ("courses", "students", "rubric_items", "ai_provider_configs"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1)
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertEqual((self.exports / "grades.xlsx").read_bytes(), b"old export")
        self.assertTrue(self.service.validate_backup_zip(result["safety_backup"])["ok"])

    def test_clear_business_preserves_or_clears_configuration(self):
        for include_configs in (False, True):
            result = self.service.clear_business_data(include_ai_configs=include_configs)
            self.assertTrue(result["ok"])
            with closing(sqlite3.connect(self.db)) as conn:
                for table in ["scoring_jobs", *self.service.CORE_TABLES]:
                    self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM ai_provider_configs").fetchone()[0], int(not include_configs))

    def test_clear_failure_rolls_back(self):
        before = self.state()
        original = os.replace

        def fail_upload_install(source, destination):
            if Path(destination) == self.uploads and Path(source).name == "new":
                raise OSError("injected clear failure")
            return original(source, destination)

        with patch.object(self.service.os, "replace", side_effect=fail_upload_install), self.assertRaises(OSError):
            self.service.clear_grading_data()
        self.assertEqual(before, self.state())

    def test_business_reservation_blocks_restore_and_clear(self):
        target = self.archive()
        before = self.state()
        release = self.guard.reserve_business_operation()
        try:
            self.assertFalse(self.service.restore_system_backup(target)["ok"])
            with self.assertRaises(ValueError):
                self.service.clear_grading_data()
            with self.assertRaises(ValueError):
                self.service.clear_business_data()
        finally:
            release()
        self.assertEqual(before, self.state())

    def test_maintenance_is_reentrant_and_blocks_concurrent_backup(self):
        target = self.archive()
        failures = []
        with self.guard.maintenance_operation():
            self.assertTrue(self.service.restore_system_backup(target)["ok"])

            def backup():
                try:
                    self.service.create_system_backup()
                except ValueError as exc:
                    failures.append(str(exc))

            thread = threading.Thread(target=backup)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(failures), 1)

    def test_sqlite_connections_are_closed_on_success_and_failure(self):
        opened = []
        original = sqlite3.connect

        def connect(*args, **kwargs):
            connection = original(*args, **kwargs)
            opened.append(connection)
            return connection

        with patch.object(self.service.sqlite3, "connect", side_effect=connect):
            target = self.service.create_system_backup(include_api_keys=False, include_exports=True)
            self.assertTrue(self.service.validate_backup_zip(target)["ok"])
            self.assertTrue(self.service.restore_system_backup(target)["ok"])
            self.service.get_system_overview()
            self.service.clear_grading_data()
            self.service.clear_business_data(include_ai_configs=True)
            self.assertFalse(self.service.validate_backup_zip(self.archive(db_bytes=b"not sqlite"))["ok"])
        self.assertTrue(opened)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
