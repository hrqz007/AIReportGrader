"""Local operation/job/parser regression tests. No external AI or production DB."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(prefix="aigrader_operation_tests_")
WORK = Path(TEMP.name)
os.environ.update({
    "AIGRADER_DATA_DIR": str(WORK / "data"),
    "AIGRADER_DB_PATH": str(WORK / "data/app.db"),
    "AIGRADER_UPLOADS_DIR": str(WORK / "uploads"),
    "AIGRADER_EXPORTS_DIR": str(WORK / "exports"),
})
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient
from docx import Document
from app.main import app
from app.db.database import execute, fetch_one, get_connection, init_db
from app.services import course_service, class_service, student_service, experiment_service
from app.services import rubric_service, grading_task_service, submission_service, scoring_service
from app.services import scoring_job_service as jobs, report_parser
from app.services.operation_guard import maintenance_operation, submission_operation


def seed():
    course = course_service.create_course("Operation test", "实验类课程", "2026-2027第一学期", None)
    klass = class_service.create_class(f"Class {course}", course_id=course)
    experiment = experiment_service.create_experiment(course, "Experiment")
    rubric_service.create_rubric_item(experiment, "Result", 100)
    task = grading_task_service.create_grading_task("Operation task", course, klass, experiment)
    ids = []
    for index in range(3):
        number = f"{course:04d}{index:04d}"
        student = student_service.create_course_student(course, klass, number, f"Student{index}")
        path = WORK / "uploads" / f"{number}.docx"
        doc = Document()
        doc.add_paragraph("Paragraph before table")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Table evidence"
        doc.add_paragraph("Paragraph after table")
        doc.save(path)
        sub = submission_service.create_submission(task, path.name, path, student_id=student,
            student_no=number, student_name=f"Student{index}", anonymous_id=f"S{index:03d}", match_status="已匹配")
        assert submission_service.parse_submission(sub)["ok"]
        ids.append(sub)
    return task, ids


def wait_finished(job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = jobs.get_job(job_id)
        if result["status"] not in jobs.ACTIVE_STATUSES:
            # The worker releases the maintenance reservation just after persisting completion.
            time.sleep(0.03)
            return result
        time.sleep(0.02)
    raise AssertionError("Job did not finish")


class OperationTests(unittest.TestCase):
    def test_connection_closed(self):
        with get_connection() as conn:
            conn.execute("SELECT 1")
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_reads_do_not_rerun_migrations(self):
        with patch("app.db.database.run_compatibility_migrations") as migrate:
            init_db()
            fetch_one("SELECT COUNT(*) AS count FROM courses")
            migrate.assert_not_called()

    def test_parser_preserves_order(self):
        task, ids = seed()
        text = submission_service.get_submission(ids[0])["plain_text"]
        self.assertLess(text.index("Paragraph before table"), text.index("Table evidence"))
        self.assertLess(text.index("Table evidence"), text.index("Paragraph after table"))

    def test_invalid_image_is_not_renamed_png(self):
        path = WORK / "broken.docx"
        with ZipFile(path, "w") as archive:
            archive.writestr("word/media/image1.emf", b"not an image")
        with self.assertRaisesRegex(ValueError, "无法转换"):
            report_parser.extract_docx_images(path, WORK / "invalid-images")
        self.assertFalse(list((WORK / "invalid-images").glob("*.png")))

    def test_ended_task_rejects_upload(self):
        task, ids = seed()
        execute("UPDATE grading_tasks SET status = '已归档' WHERE id = ?", (task,))
        path = Path(submission_service.get_submission(ids[0])["stored_file_path"])
        response = TestClient(app).post(f"/api/submissions/upload?task_id={task}", files={"files": ("new.docx", path.read_bytes())})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(len(submission_service.list_submissions(task)), 3)

    def test_submission_lock_rejects_other_thread(self):
        entered = threading.Event()
        leave = threading.Event()
        def hold():
            with submission_operation(999999):
                entered.set()
                leave.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            with self.assertRaises(ValueError):
                with submission_operation(999999):
                    pass
        finally:
            leave.set()
            thread.join(5)

    def test_maintenance_blocks_api_requests(self):
        started, leave = threading.Event(), threading.Event()
        def maintain():
            with maintenance_operation():
                started.set()
                leave.wait(5)
        thread = threading.Thread(target=maintain)
        thread.start()
        try:
            self.assertTrue(started.wait(3))
            response = TestClient(app).get("/api/courses")
            self.assertEqual(response.status_code, 409, response.text)
        finally:
            leave.set()
            thread.join(5)

    def test_backup_upload_routes_stream_and_restore(self):
        client = TestClient(app)
        backup = client.get('/api/system-data/backup/download?include_api_keys=false')
        self.assertEqual(backup.status_code, 200)
        with patch('app.services.system_data_service.save_uploaded_backup', side_effect=AssertionError('bytes API must not be called')):
            validated = client.post('/api/system-data/backup/validate', files={'file': ('qa.zip', backup.content)})
            self.assertEqual(validated.status_code, 200, validated.text)
            self.assertTrue(validated.json()['ok'], validated.text)
            restored = client.post('/api/system-data/restore?confirm_text=确认恢复', files={'file': ('qa.zip', backup.content)})
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertTrue(restored.json()['ok'], restored.text)

    def test_external_browser_origin_cannot_clear_local_data(self):
        client = TestClient(app)
        with patch('app.services.system_data_service.clear_grading_data') as clear:
            response = client.post('/api/system-data/clear/grading?confirm_text=清空批改数据', headers={'Origin': 'https://example.invalid'})
            self.assertEqual(response.status_code, 403)
            clear.assert_not_called()
        self.assertEqual(client.get('/api/health', headers={'Host': 'example.invalid'}).status_code, 403)
        self.assertEqual(client.get('/api/health', headers={'Host': '127.0.0.1:8861'}).status_code, 200)

    def test_group_archive_respects_scoring_activity(self):
        from app.services.archive_service import archive_course_class
        task, ids = seed()
        row = fetch_one('SELECT course_id,class_id FROM grading_tasks WHERE id=?', (task,))
        execute("UPDATE submissions SET ai_status='初评中' WHERE id=?", (ids[0],))
        with self.assertRaises(ValueError):
            archive_course_class(row['course_id'], row['class_id'])
        self.assertEqual(fetch_one('SELECT status FROM grading_tasks WHERE id=?', (task,))['status'], '进行中')
        execute("UPDATE submissions SET ai_status='未初评' WHERE id=?", (ids[0],))
        self.assertEqual(archive_course_class(row['course_id'], row['class_id'])['updated_count'], 1)

    def test_batch_idempotency_cancel_and_resume(self):
        task, ids = seed()
        started, leave = threading.Event(), threading.Event()
        calls = []
        def fake_score(submission_id, **kwargs):
            calls.append(submission_id)
            started.set()
            leave.wait(5)
            execute("UPDATE submissions SET ai_status = '初评完成', ai_total_score = 80 WHERE id = ?", (submission_id,))
            return {"ok": True, "message": "Seeded result, no external API"}
        with patch.object(scoring_service, "score_submission", side_effect=fake_score):
            first = jobs.submit_job(task)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(jobs.submit_job(task)["id"], first["id"])
                with self.assertRaises(ValueError):
                    with maintenance_operation():
                        pass
                jobs.cancel_job(first["id"])
            finally:
                leave.set()
            finished = wait_finished(first["id"])
            self.assertEqual(finished["status"], "cancelled")
            self.assertEqual(finished["processed"], 1)
            second = jobs.submit_job(task)
            resumed = wait_finished(second["id"])
        self.assertEqual(resumed["success"], 2)
        self.assertEqual(resumed["skipped"], 1)
        self.assertEqual(calls, ids)
        self.assertEqual(jobs.latest_job(task)["id"], second["id"])

    def test_restart_marks_interrupted_without_replaying(self):
        task, ids = seed()
        execute("UPDATE submissions SET ai_status = '初评中' WHERE id IN (?, ?)", (ids[0], ids[1]))
        execute("INSERT INTO scoring_jobs(id,task_id,status,options_json,submission_ids_json,current_submission_id) VALUES('interrupted-test',?,'running','{}','[]',?)", (task, ids[0]))
        jobs._recovered_paths.clear()
        with patch.object(scoring_service, "score_submission") as score:
            jobs.recover_interrupted_jobs()
            score.assert_not_called()
        self.assertEqual(jobs.get_job("interrupted-test")["status"], "interrupted")
        self.assertEqual(submission_service.get_submission(ids[0])["ai_status"], "初评失败")
        self.assertEqual(submission_service.get_submission(ids[1])["ai_status"], "初评失败")


if __name__ == "__main__":
    try:
        result = unittest.main(exit=False).result
        if not result.wasSuccessful():
            raise SystemExit(1)
    finally:
        TEMP.cleanup()
