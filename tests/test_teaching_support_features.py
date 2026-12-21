"""Isolated daily backup, local diagnostics and read-only quality regressions."""
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import socket
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_system_data_service as backup_fixture

_SOCKET_CONNECT = socket.socket.connect


class TeachingSupportTests(unittest.TestCase):
    setUpClass = backup_fixture.SystemDataServiceTests.__dict__["setUpClass"]

    def setUp(self):
        backup_fixture.SystemDataServiceTests.setUp(self)
        from app.services import automatic_backup_service as auto, diagnostics_service as diagnostics, scoring_quality_service as quality
        self.auto, self.diagnostics, self.quality = auto, diagnostics, quality
        for module in (auto, diagnostics):
            for name, value in (("DATA_DIR", self.data), ("UPLOADS_DIR", self.uploads), ("EXPORTS_DIR", self.exports)):
                self.stack.enter_context(patch.object(module, name, value))
        self.worker = auto.AutomaticBackup(self.data / "maintenance/automatic_backup.json")
        self.stack.enter_context(patch.object(diagnostics, "automatic_backup", self.worker))
        self.day = datetime(2026, 9, 5, 9, 0).astimezone()

    def sql(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(sql, args)
            conn.commit()

    def seed_review(self, teacher=70, maximum=100, ai=80):
        self.sql("UPDATE submissions SET student_no='001', student_name='SYNTHETIC_STUDENT', match_status='已匹配', parse_status='解析完成', ai_status='初评完成', review_status='已复核', ai_total_score=?, teacher_total_score=?, ai_prompt_version='v-test', ai_raw_response=? WHERE id=1",
                 (ai, teacher, json.dumps({"raw": {"scoring_context": {"model": "mock", "use_vision": False}}})))
        self.sql("UPDATE ai_scores SET max_score=?, item_name='rubric', ai_score=? WHERE submission_id=1", (maximum, ai))
        self.sql("UPDATE teacher_scores SET total_score=?, item_scores_json=? WHERE submission_id=1", (teacher, json.dumps([
            {"rubric_item_id": 1, "item_name": "rubric", "max_score": maximum, "ai_score": ai, "teacher_score": teacher}])))

    def test_daily_backup_integrity_and_default_key_redaction(self):
        before = self.db.read_bytes()
        self.worker.tick(self.day)
        status = self.worker.status()
        self.assertEqual(status["state"], "success", status)
        path = Path(status["history"][0]["path"])
        self.assertTrue(self.service.validate_backup_zip(path)["ok"])
        self.assertEqual(before, self.db.read_bytes())
        with ZipFile(path) as archive:
            self.assertFalse(json.loads(archive.read("backup_manifest.json"))["include_api_keys"])
            self.assertNotIn(b"synthetic-test-key", archive.read("data/app.db"))
            self.assertEqual(archive.read("uploads/1/reports/report.pdf"), b"old report")

    def test_daily_schedule_changes_and_disabled_manual_request(self):
        self.worker.tick(self.day)
        self.sql("UPDATE courses SET description='changed'")
        self.worker.tick(self.day + timedelta(hours=1))
        self.assertEqual(len(self.worker.status()["history"]), 1)
        self.worker.tick(self.day + timedelta(days=1))
        self.assertEqual(len(self.worker.status()["history"]), 2)
        self.worker.tick(self.day + timedelta(days=2))
        self.assertEqual(self.worker.status()["state"], "unchanged")
        self.worker.configure(False, "", 7, False)
        self.worker.tick(self.day + timedelta(days=3))
        self.assertEqual(len(self.worker.status()["history"]), 2)
        self.worker.request()
        self.worker.tick(self.day + timedelta(days=3))
        self.assertEqual(len(self.worker.status()["history"]), 3)

    def test_busy_work_is_deferred_and_manual_request_retained(self):
        self.worker.request()
        with self.guard.business_operation():
            self.worker.tick(self.day)
        self.assertTrue(self.worker.status()["pending"])
        self.assertFalse(self.worker.status()["history"])
        self.worker.tick(self.day)
        self.assertFalse(self.worker.status()["pending"])
        self.assertEqual(self.worker.status()["state"], "success")

    def test_retention_does_not_delete_manual_or_safety_backup(self):
        self.worker.configure(True, "", 2, False)
        destination = Path(self.worker.status()["resolved_directory"])
        destination.mkdir(parents=True)
        manual = destination / "manual.zip"
        manual.write_bytes(b"manual")
        for index in range(4):
            self.worker.request()
            self.worker.tick(self.day + timedelta(days=index))
        self.assertEqual(len(self.worker.status()["history"]), 2)
        self.assertEqual(len(list(destination.glob("*.zip"))), 3)
        self.assertEqual(manual.read_bytes(), b"manual")

    def test_backup_failure_preserves_last_success_and_recovers(self):
        self.worker.tick(self.day)
        old = self.worker.status()
        self.worker.request()
        with patch.object(self.service, "_create_system_backup", side_effect=OSError("synthetic failure")):
            self.worker.tick(self.day + timedelta(days=1))
        failed = self.worker.status()
        self.assertEqual(failed["last_success"], old["last_success"])
        self.assertEqual(failed["history"], old["history"])
        self.assertEqual(failed["state"], "error")
        self.worker.request()
        self.worker.tick(self.day + timedelta(days=1))
        self.assertEqual(self.worker.status()["last_error"], "")

    def test_custom_location_and_restart_persistence(self):
        self.worker.configure(True, str(self.root / "separate disk"), 3, True)
        self.worker.tick(self.day)
        restored = self.auto.AutomaticBackup(self.worker.path).status()
        self.assertEqual(restored["history"], self.worker.status()["history"])
        self.assertIn("AIGRADER_AutoBackups", restored["resolved_directory"])
        self.assertTrue(restored["include_api_keys"])

    def test_unsafe_paths_and_invalid_settings_are_rejected(self):
        for path in ("relative/path", str(self.data), str(self.uploads), str(self.exports / "nested")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.worker.configure(True, path, 7, False)
        for retention in (0, 91, True, 1.5):
            with self.subTest(retention=retention), self.assertRaises(ValueError):
                self.worker.configure(True, "", retention, False)

    def test_corrupt_settings_are_never_overwritten(self):
        self.worker.path.parent.mkdir(parents=True)
        for value in ('{broken', '{"retention": "all"}', '{"history": [{}]}'):
            self.worker.path.write_text(value, encoding="utf-8")
            self.assertEqual(self.worker.status()["state"], "error")
            with self.assertRaises(ValueError):
                self.worker.configure(True, "", 7, False)
            self.assertEqual(self.worker.path.read_text(encoding="utf-8"), value)

    def test_disk_full_does_not_make_or_remove_backups(self):
        from types import SimpleNamespace
        with patch.object(self.auto.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            self.worker.tick(self.day)
        self.assertEqual(self.worker.status()["state"], "error")
        self.assertFalse(self.worker.status()["history"])

    def test_diagnostics_are_local_allowlisted_and_do_not_mutate_db(self):
        self.seed_review()
        before = self.db.read_bytes()
        from app.services import docx_preview_service
        with patch.object(docx_preview_service, "get_preview_converter_status", return_value={"available": False}), patch.object(self.diagnostics.socket, "create_connection", side_effect=OSError("secret-key /users/sensitive/path")):
            result = self.diagnostics.collect_diagnostics(12345)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(result["state"], "completed")
        self.assertEqual(next(c for c in result["checks"] if c["code"] == "database")["status"], "pass")
        encoded = json.dumps(result)
        for secret in ("synthetic-test-key", "SYNTHETIC_STUDENT", self.root.name, "secret-key", "sensitive/path"):
            self.assertNotIn(secret, encoded)
        with patch.object(self.diagnostics, "_result", result):
            with ZipFile(BytesIO(self.diagnostics.diagnostic_package())) as package:
                self.assertEqual(set(package.namelist()), {"diagnostics.json", "README.txt"})

    def test_diagnostics_download_requires_completed_run(self):
        with patch.object(self.diagnostics, "_result", {"state": "running"}), self.assertRaises(ValueError):
            self.diagnostics.diagnostic_package()

    def test_diagnostics_detects_missing_referenced_frontend_assets(self):
        dist = self.root / "frontend/dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text('<script src="/assets/current.js"></script>', encoding="utf-8")
        (dist / "assets/obsolete.js").write_text('// old', encoding="utf-8")
        with patch.object(self.diagnostics, "PROJECT_ROOT", self.root):
            self.assertFalse(self.diagnostics._frontend_available())
            (dist / "assets/current.js").write_text('// current', encoding="utf-8")
            self.assertTrue(self.diagnostics._frontend_available())

    def test_quality_metrics_sign_and_no_writes(self):
        self.seed_review()
        before = self.db.read_bytes()
        result = self.quality.analyze_task(1)
        self.assertEqual(result["metrics"], {"count": 1, "bias": 10, "mae": 10, "within_tolerance_percent": 0, "large_difference_count": 1})
        self.assertEqual(result["groups"][0]["model"], "mock")
        self.assertEqual(result["items"][0]["bias"], 10)
        self.assertEqual(before, self.db.read_bytes())
        self.assertNotIn("synthetic-test-key", json.dumps(result))
        self.assertTrue(any("不足 5" in w for w in result["warnings"]))

    def test_normalization_and_inclusive_threshold(self):
        self.seed_review(teacher=45, maximum=50, ai=40)
        result = self.quality.analyze_task(1, tolerance=10)
        self.assertEqual(result["metrics"]["bias"], -10)
        self.assertEqual(result["metrics"]["within_tolerance_percent"], 100)
        self.assertEqual(result["issues"], [])

    def test_drafts_and_invalid_status_excluded_not_reported_as_zero(self):
        self.seed_review()
        for field, value in (("review_status", "未复核"), ("ai_status", "初评失败"), ("match_status", "重复提交"), ("parse_status", "解析失败")):
            self.seed_review()
            self.sql(f"UPDATE submissions SET {field}=?", (value,))
            result = self.quality.analyze_task(1)
            self.assertEqual(result["metrics"]["count"], 0)
            self.assertIsNone(result["metrics"]["mae"])
            self.assertTrue(result["issues"][0]["excluded"])

    def test_snapshot_inconsistency_is_excluded(self):
        for sql in ("UPDATE teacher_scores SET total_score=69", "UPDATE ai_scores SET ai_score=999", "UPDATE ai_scores SET item_name='changed'", "UPDATE teacher_scores SET item_scores_json='[]'", "UPDATE ai_scores SET task_id=999"):
            self.seed_review()
            self.sql("UPDATE ai_scores SET task_id=1")
            self.sql(sql)
            result = self.quality.analyze_task(1)
            self.assertEqual(result["metrics"]["count"], 0, sql)
            self.assertTrue(result["issues"][0]["excluded"])

    def test_corrupt_context_is_unknown_not_crash(self):
        self.seed_review()
        for context in ([], {"model": ["bad"], "use_vision": "false"}):
            self.sql("UPDATE submissions SET ai_raw_response=?", (json.dumps({"raw": {"scoring_context": context}}),))
            result = self.quality.analyze_task(1)
            self.assertEqual(result["metrics"]["count"], 1)
            self.assertEqual(result["groups"][0]["model"], "未记录")

    def test_sample_selection_and_argument_validation(self):
        self.seed_review()
        self.assertEqual(self.quality.analyze_task(1, sample_ids=[1])["sample_scope"], "selected")
        for kwargs in ({"sample_ids": []}, {"sample_ids": [999]}, {"sample_ids": [True]}, {"tolerance": -1}, {"tolerance": float("nan")}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.quality.analyze_task(1, **kwargs)
        with self.assertRaises(ValueError):
            self.quality.analyze_task(999)

    def test_duplicate_effective_student_is_excluded(self):
        self.seed_review()
        self.sql("INSERT INTO submissions(task_id,grading_task_id,student_id,original_filename,stored_file_path,match_status) VALUES(1,1,1,'duplicate.pdf','unused','已匹配')")
        result = self.quality.analyze_task(1)
        self.assertEqual(result["metrics"]["count"], 0)
        self.assertEqual(len(result["issues"]), 2)

    def test_roster_and_task_alias_mismatch_are_excluded(self):
        self.seed_review()
        self.sql("UPDATE students SET class_id=999")
        self.assertEqual(self.quality.analyze_task(1)["metrics"]["count"], 0)
        self.sql("UPDATE students SET class_id=1")
        self.sql("UPDATE submissions SET grading_task_id=999")
        self.assertEqual(self.quality.analyze_task(1)["metrics"]["count"], 0)

    def test_api_validation_and_read_only_snapshot(self):
        def loopback_only(sock, address):
            if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
                raise AssertionError("External network prohibited")
            return _SOCKET_CONNECT(sock, address)
        self.stack.enter_context(patch.object(socket.socket, "connect", loopback_only))
        from fastapi.testclient import TestClient
        from app.main import create_app
        from app.api.routes import maintenance
        self.seed_review()
        self.stack.enter_context(patch.object(maintenance, "automatic_backup", self.worker))
        client = TestClient(create_app())
        self.addCleanup(client.close)
        before = self.db.read_bytes()
        response = client.get('/api/scoring/quality/1?sample_ids=1&tolerance=10')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["metrics"]["within_tolerance_percent"], 100)
        for suffix in ('sample_ids=', 'sample_ids=invalid', 'sample_ids=999', 'tolerance=-1'):
            self.assertIn(client.get('/api/scoring/quality/1?' + suffix).status_code, (400, 422))
        self.assertEqual(before, self.db.read_bytes())
        settings = {"enabled": False, "directory": "", "retention": 3, "include_api_keys": False}
        self.assertEqual(client.put('/api/system-data/auto-backup', json=settings).status_code, 200)
        self.assertEqual(client.get('/api/system-data/auto-backup').json()["data"]["retention"], 3)
        self.assertEqual(client.post('/api/system-data/auto-backup/run').status_code, 200)
        self.assertTrue(self.worker.status()["pending"])
        with patch.object(self.guard, "_maintenance", True):
            self.assertEqual(client.get('/api/system-data/auto-backup').status_code, 200)
            self.assertEqual(client.get('/api/system-data/diagnostics').status_code, 200)
            self.assertEqual(client.get('/api/scoring/quality/1').status_code, 409)
        self.assertEqual(client.put('/api/system-data/auto-backup', json=settings, headers={"origin": "https://external.invalid"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
