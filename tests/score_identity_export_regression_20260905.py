"""Standalone R03/R04/R05/R11/R12 regression tests; temporary data, no AI/network."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Thread
import unittest
from unittest.mock import patch


def run() -> bool:
    with tempfile.TemporaryDirectory(prefix="aigrader_identity_export_", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        settings = {
            "AIGRADER_DATA_DIR": str(root / "data"),
            "AIGRADER_DB_PATH": str(root / "data" / "app.db"),
            "AIGRADER_UPLOADS_DIR": str(root / "uploads"),
            "AIGRADER_EXPORTS_DIR": str(root / "exports"),
        }
        # Environment isolation must precede every app import.
        with patch.dict(os.environ, settings), patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")), patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
            from app.core import config
            from app.db import database as db
            from app.services import experiment_service as experiments
            from app.services import export_service as exports
            from app.services import grading_task_service as tasks
            from app.services import rubric_service as rubrics
            from app.services import submission_service as submissions

            class IdentityExportRegression(unittest.TestCase):
                def setUp(self):
                    self.case = root / self.id().rsplit(".", 1)[-1]
                    self.case.mkdir()
                    self.env = patch.dict(os.environ, {"AIGRADER_DB_PATH": str(self.case / "app.db")})
                    self.env.start()
                    self.addCleanup(self.env.stop)
                    self.assertTrue(config.get_db_path().is_relative_to(root))
                    self.assertTrue(config.UPLOADS_DIR.is_relative_to(root))
                    self.assertTrue(config.EXPORTS_DIR.is_relative_to(root))
                    db.init_db()
                    self.course = db.execute("INSERT INTO courses (name, course_name) VALUES ('Course', 'Course')")
                    self.other_course = db.execute("INSERT INTO courses (name, course_name) VALUES ('Other', 'Other')")
                    self.cls = db.execute("INSERT INTO teaching_classes (name, class_name) VALUES ('Class', 'Class')")
                    self.other_cls = db.execute("INSERT INTO teaching_classes (name, class_name) VALUES ('Other', 'Other')")
                    db.execute("INSERT INTO course_class_links (course_id, class_id) VALUES (?, ?)", (self.course, self.cls))
                    self.exp = experiments.create_experiment(self.course, "Experiment")
                    self.rubric = rubrics.create_rubric_item(self.exp, "Content", 100)
                    self.task = tasks.create_grading_task("Task", self.course, self.cls, self.exp)
                    self.a = self.student("001")
                    self.b = self.student("002")

                def student(self, number, course=None, cls=None):
                    return db.execute(
                        "INSERT INTO students (course_id, class_id, student_no, name, student_name, anonymous_id) VALUES (?, ?, ?, ?, ?, ?)",
                        (course or self.course, cls or self.cls, number, f"Student{number}", f"Student{number}", f"S{number}"),
                    )

                def report(self, student=None, status=None):
                    return submissions.create_submission(
                        self.task, "synthetic.docx", self.case / "synthetic.docx",
                        student_id=student, match_status=status or (submissions.MATCHED if student else submissions.UNMATCHED),
                    )

                def score(self, report, ai=80, teacher=None, confirmed=False, maximum=100):
                    if ai is not None:
                        db.execute(
                            "INSERT INTO ai_scores (submission_id, task_id, rubric_item_id, item_name, max_score, ai_score) VALUES (?, ?, ?, 'Content', ?, ?)",
                            (report, self.task, self.rubric, maximum, ai),
                        )
                        db.execute("UPDATE submissions SET ai_status = '初评完成', ai_total_score = ? WHERE id = ?", (ai, report))
                    if teacher is not None:
                        items = [{"rubric_item_id": self.rubric, "item_name": "Content", "max_score": maximum, "ai_score": ai or 0, "teacher_score": teacher}]
                        db.execute(
                            "INSERT INTO teacher_scores (submission_id, task_id, total_score, item_scores_json, feedback) VALUES (?, ?, ?, ?, 'Teacher comment')",
                            (report, self.task, teacher, json.dumps(items)),
                        )
                        db.execute(
                            "UPDATE submissions SET review_status = ?, teacher_total_score = ?, reviewed_at = '2026-09-05 00:00:00' WHERE id = ?",
                            (submissions.REVIEW_DONE if confirmed else submissions.REVIEW_NOT_STARTED, teacher, report),
                        )

                def snapshot(self, report):
                    return (
                        submissions.get_submission(report),
                        db.fetch_all("SELECT * FROM ai_scores WHERE submission_id = ?", (report,)),
                        db.fetch_all("SELECT * FROM teacher_scores WHERE submission_id = ?", (report,)),
                    )

                def test_r03_scored_rematch_and_parse_are_read_only(self):
                    report = self.report(self.a)
                    self.score(report, teacher=80, confirmed=True)
                    before = self.snapshot(report)
                    with self.assertRaisesRegex(ValueError, "重置"):
                        submissions.update_submission_match(report, self.b)
                    with self.assertRaisesRegex(ValueError, "重置"):
                        submissions.parse_submission(report)
                    self.assertEqual(before, self.snapshot(report))
                    grades = exports.build_export_data(self.task)["grades"]
                    self.assertEqual([(row["学号"], row["教师确认总分"]) for row in grades], [("001", 80)])

                def test_score_rows_block_even_without_cached_status(self):
                    for kind in ("ai", "teacher"):
                        with self.subTest(kind=kind):
                            report = self.report()
                            self.score(report, ai=80 if kind == "ai" else None, teacher=0 if kind == "teacher" else None)
                            db.execute("UPDATE submissions SET ai_status = '未初评', ai_total_score = NULL, teacher_total_score = NULL, reviewed_at = NULL WHERE id = ?", (report,))
                            before = self.snapshot(report)
                            with self.assertRaises(ValueError):
                                submissions.update_submission_match(report, self.a)
                            with self.assertRaises(ValueError):
                                submissions.parse_submission(report)
                            self.assertEqual(before, self.snapshot(report))

                def test_r03_roster_scope_status_and_unique_effective(self):
                    report = self.report()
                    outside = [self.student("003", course=self.other_course), self.student("004", cls=self.other_cls)]
                    for student in outside:
                        with self.assertRaisesRegex(ValueError, "课程及班级"):
                            submissions.update_submission_match(report, student)
                    self.report(self.a)
                    with self.assertRaisesRegex(ValueError, "有效提交"):
                        submissions.update_submission_match(report, self.a)
                    with self.assertRaises(ValueError):
                        submissions.update_submission_match(report, self.b, "unknown")
                    second = self.report(self.a)
                    self.assertEqual(submissions.get_submission(second)["match_status"], submissions.DUPLICATE)
                    self.assertIsNone(submissions.get_submission(report)["student_id"])

                def test_allowed_identity_change_clears_derived_state_and_increments_revision(self):
                    report = self.report(self.a)
                    db.execute(
                        "UPDATE submissions SET plain_text = 'old', anonymized_text = 'old', image_paths = '[\"old.png\"]', detected_flags = '{}', parse_status = '解析完成', parsed_at = CURRENT_TIMESTAMP, ai_status = '初评失败', ai_error = 'old error', ai_raw_response = 'old response', ai_prompt_version = 'old', ai_scored_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (report,),
                    )
                    before = submissions.get_submission(report)
                    submissions.update_submission_match(report, self.b)
                    after = submissions.get_submission(report)
                    self.assertEqual(after["row_revision"], before["row_revision"] + 1)
                    self.assertEqual(after["student_no"], "002")
                    self.assertEqual(after["anonymous_id"], "S002")
                    self.assertEqual(after["parse_status"], submissions.PARSE_NOT_STARTED)
                    self.assertEqual(after["ai_status"], submissions.AI_NOT_STARTED)
                    for field in ("plain_text", "anonymized_text", "image_paths", "detected_flags", "parsed_at", "ai_error", "ai_raw_response", "ai_prompt_version", "ai_scored_at"):
                        self.assertIsNone(after[field], field)

                def test_explicit_reset_allows_rematch(self):
                    report = self.report(self.a)
                    self.score(report, teacher=80, confirmed=True)
                    db.execute("DELETE FROM ai_scores WHERE submission_id = ?", (report,))
                    db.execute("DELETE FROM teacher_scores WHERE submission_id = ?", (report,))
                    db.execute("UPDATE submissions SET ai_status = '未初评', ai_total_score = NULL, review_status = '未复核', teacher_total_score = NULL, reviewed_at = NULL WHERE id = ?", (report,))
                    submissions.update_submission_match(report, self.b)
                    self.assertEqual(submissions.get_submission(report)["student_id"], self.b)

                def test_r04_any_involved_teacher_draft_or_final_blocks_replacement(self):
                    for position, confirmed in (("old", True), ("old", False), ("new", False), ("obsolete", False)):
                        with self.subTest(position=position, confirmed=confirmed):
                            student = self.student(f"case-{position}-{confirmed}")
                            old = self.report(student)
                            new = self.report(student)
                            target = new if position == "new" else old
                            self.score(target, teacher=80, confirmed=confirmed)
                            if position == "obsolete":
                                db.execute("UPDATE submissions SET match_status = ? WHERE id = ?", (submissions.OBSOLETE_DUPLICATE, old))
                            before = self.snapshot(old), self.snapshot(new)
                            result = submissions.confirm_duplicate_as_active(new)
                            self.assertFalse(result["ok"])
                            self.assertIn("教师", result["message"])
                            self.assertEqual(before, (self.snapshot(old), self.snapshot(new)))

                def test_duplicate_replacement_clears_target_ai_and_revises_both(self):
                    old = self.report(self.a)
                    new = self.report(self.a)
                    self.score(old)
                    self.score(new)
                    before_old = submissions.get_submission(old)["row_revision"]
                    before_new = submissions.get_submission(new)["row_revision"]
                    result = submissions.confirm_duplicate_as_active(new)
                    self.assertTrue(result["ok"])
                    self.assertEqual(submissions.get_submission(old)["row_revision"], before_old + 1)
                    self.assertEqual(submissions.get_submission(new)["row_revision"], before_new + 1)
                    self.assertEqual(submissions.get_submission(old)["match_status"], submissions.OBSOLETE_DUPLICATE)
                    self.assertEqual(submissions.get_submission(new)["parse_status"], submissions.PARSE_NOT_STARTED)
                    self.assertEqual(self.snapshot(new)[1], [])
                    self.assertTrue(self.snapshot(old)[1])

                def test_duplicate_rechecks_teacher_evidence_at_commit(self):
                    old = self.report(self.a)
                    new = self.report(self.a)
                    original_check = submissions._has_teacher_evidence

                    def stale_precheck(report, conn=None):
                        if conn is None:
                            if report["id"] == old:
                                self.score(old, ai=None, teacher=80, confirmed=True)
                            return False
                        return original_check(report, conn)

                    with patch.object(submissions, "_has_teacher_evidence", side_effect=stale_precheck):
                        self.assertFalse(submissions.confirm_duplicate_as_active(new)["ok"])
                    self.assertEqual(submissions.get_submission(old)["match_status"], submissions.MATCHED)
                    self.assertEqual(submissions.get_submission(new)["match_status"], submissions.DUPLICATE)

                def test_running_score_blocks_identity_duplicate_and_spec(self):
                    old = self.report(self.a)
                    new = self.report(self.a)
                    db.execute("UPDATE submissions SET ai_status = '初评中' WHERE id = ?", (old,))
                    with self.assertRaises(ValueError):
                        submissions.update_submission_match(old, self.b)
                    with self.assertRaises(ValueError):
                        submissions.parse_submission(old)
                    self.assertFalse(submissions.confirm_duplicate_as_active(new)["ok"])
                    with self.assertRaisesRegex(ValueError, "冻结"):
                        experiments.update_experiment(self.exp, "Changed")
                    with self.assertRaisesRegex(ValueError, "冻结"):
                        rubrics.create_rubric_item(self.exp, "New", 10)

                def test_r05_scoring_evidence_freezes_entire_spec_and_clone_is_editable(self):
                    unused = rubrics.create_rubric_item(self.exp, "Unused", 10)
                    report = self.report(self.a)
                    self.score(report, ai=None, teacher=80)
                    for operation in (
                        lambda: experiments.update_experiment(self.exp, "Changed name"),
                        lambda: experiments.update_experiment(self.exp, "Experiment", special_notes="Changed"),
                        lambda: experiments.delete_experiment(self.exp),
                        lambda: rubrics.create_rubric_item(self.exp, "New", 10),
                        lambda: rubrics.update_rubric_item(self.rubric, "Changed", 200),
                        lambda: rubrics.delete_rubric_item(unused),
                        lambda: rubrics.create_common_report_rubric_template(self.exp),
                    ):
                        with self.assertRaisesRegex(ValueError, "冻结"):
                            operation()
                    clone = experiments.clone_experiment_with_rubrics(self.exp, self.other_course)
                    experiments.update_experiment(clone["id"], "Next teaching")
                    rubrics.create_rubric_item(clone["id"], "New", 10)
                    self.assertEqual(rubrics.get_rubric_item(self.rubric)["max_score"], 100)

                def test_ai_evidence_freezes_other_task_and_archived_spec(self):
                    report = self.report(self.a)
                    self.score(report)
                    tasks.update_grading_task(self.task, "Task", status=tasks.TASK_ARCHIVED)
                    tasks.create_grading_task("Next task", self.course, self.cls, self.exp)
                    with self.assertRaisesRegex(ValueError, "冻结"):
                        rubrics.update_rubric_item(self.rubric, "Content", 200)

                def test_unscored_spec_is_editable_and_finite(self):
                    experiments.update_experiment(self.exp, "Changed", special_notes="Allowed")
                    rubrics.update_rubric_item(self.rubric, "Changed", 90)
                    rubrics.create_rubric_item(self.exp, "New", 10)
                    for value in (float("nan"), float("inf"), -1, 0):
                        with self.assertRaises(ValueError):
                            rubrics.create_rubric_item(self.exp, "Invalid", value)

                def test_historical_ai_and_teacher_max_snapshots_preferred(self):
                    report = self.report(self.a)
                    self.score(report, teacher=80, confirmed=True)
                    # Simulate pre-fix historical mutation, bypassing protected service.
                    db.execute("UPDATE rubric_items SET max_score = 200 WHERE id = ?", (self.rubric,))
                    for ai_present in (True, False):
                        if not ai_present:
                            db.execute("DELETE FROM ai_scores WHERE submission_id = ?", (report,))
                        data = exports.build_export_data(self.task)
                        self.assertEqual(data["summary"]["满分"], 100)
                        self.assertEqual(data["summary"]["及格率"], 100)
                        self.assertEqual(data["distribution"][1]["人数"], 1)

                def test_conflicting_historical_max_snapshots_fail_explicitly(self):
                    self.score(self.report(self.a), teacher=80, confirmed=True)
                    self.score(self.report(self.b), teacher=80, confirmed=True, maximum=200)
                    with self.assertRaisesRegex(ValueError, "快照满分不一致"):
                        exports.build_export_data(self.task)

                def test_r11_draft_is_not_confirmed_in_json_or_excel(self):
                    self.score(self.report(self.a), teacher=75)
                    data = exports.build_export_data(self.task, "all_status")
                    row = data["grades"][0]
                    self.assertEqual(row["教师确认总分"], "")
                    self.assertEqual(row["教师暂存总分"], 75)
                    self.assertEqual(row["复核时间"], "")
                    self.assertEqual(row["教师总评"], "")
                    self.assertEqual(data["summary"]["已复核人数"], 0)
                    self.assertIsNone(data["summary"]["人与AI平均差值"])
                    self.assertEqual(data["ai_diff"], [])
                    self.assertEqual(exports.build_export_data(self.task)["grades"], [])
                    self.assertIn("Content暂存分", data["items"][0])
                    from openpyxl import load_workbook
                    path = exports.export_grades_to_excel(self.task, "all_status")
                    self.assertTrue(path.is_relative_to(root))
                    book = load_workbook(path)
                    sheet = book["成绩汇总"]
                    values = list(sheet.values)
                    self.assertIsNone(values[1][values[0].index("教师确认总分")])
                    self.assertEqual(values[1][values[0].index("教师暂存总分")], 75)
                    book.close()

                def test_r11_delta_pairs_same_submission_with_missing_first_ai(self):
                    self.score(self.report(self.a), ai=None, teacher=80, confirmed=True)
                    self.score(self.report(self.b), ai=20, teacher=40, confirmed=True)
                    for mode in exports.EXPORT_MODES:
                        data = exports.build_export_data(self.task, mode)
                        self.assertEqual(data["summary"]["人与AI平均差值"], 20)
                        self.assertEqual([row["人与AI评分差值"] for row in data["ai_diff"]], [20])

                def test_export_validates_mode_status_and_effective_uniqueness(self):
                    with self.assertRaises(ValueError):
                        exports.build_export_data(self.task, "typo")
                    old = self.report(self.a)
                    new = self.report(self.a)
                    self.score(new, teacher=80, confirmed=True)
                    self.assertEqual(exports.build_export_data(self.task)["grades"], [])
                    db.execute("UPDATE submissions SET match_status = '已匹配' WHERE id = ?", (new,))
                    with self.assertRaisesRegex(ValueError, "多份有效"):
                        exports.build_export_data(self.task)
                    db.execute("UPDATE submissions SET match_status = '重复作废' WHERE id = ?", (old,))
                    db.execute("UPDATE submissions SET review_status = 'unknown' WHERE id = ?", (new,))
                    with self.assertRaisesRegex(ValueError, "状态无效"):
                        exports.build_export_data(self.task)

                def test_r12_task_context_validation_and_no_rubric_warning(self):
                    cases = [
                        (9999, self.cls, self.exp), (self.course, 9999, self.exp),
                        (self.course, self.other_cls, self.exp), (self.course, self.cls, 9999),
                    ]
                    db.execute("INSERT INTO course_class_links (course_id, class_id) VALUES (?, ?)", (self.other_course, self.cls))
                    cases.append((self.other_course, self.cls, self.exp))
                    before = db.fetch_one("SELECT COUNT(*) AS n FROM grading_tasks")["n"]
                    for course, cls, experiment in cases:
                        with self.assertRaises(ValueError):
                            tasks.create_grading_task("Invalid", course, cls, experiment)
                    self.assertEqual(db.fetch_one("SELECT COUNT(*) AS n FROM grading_tasks")["n"], before)
                    db.execute("UPDATE course_class_links SET deleted_at = CURRENT_TIMESTAMP WHERE course_id = ? AND class_id = ?", (self.course, self.cls))
                    with self.assertRaisesRegex(ValueError, "关联"):
                        tasks.create_grading_task("Unlinked", self.course, self.cls, self.exp)
                    db.execute("UPDATE course_class_links SET deleted_at = NULL WHERE course_id = ? AND class_id = ?", (self.course, self.cls))
                    from app.api.routes.grading_tasks import create_grading_task
                    from app.models.schemas import GradingTaskCreate
                    empty = experiments.create_experiment(self.course, "Empty rubric")
                    result = create_grading_task(GradingTaskCreate(task_name="Allowed", course_id=self.course, class_id=self.cls, experiment_id=empty))
                    self.assertTrue(result["ok"])
                    self.assertIn("尚未配置评分标准", result["message"])

                def test_task_status_rejects_unknown_and_blocks_submission_writes(self):
                    old = self.report(self.a)
                    new = self.report(self.a)
                    with self.assertRaises(ValueError):
                        tasks.update_grading_task(self.task, "Task", status="typo")
                    for status in (tasks.TASK_ENDED, tasks.TASK_ARCHIVED):
                        tasks.update_grading_task(self.task, "Task", status=status)
                        before = self.snapshot(old), self.snapshot(new)
                        for operation in (
                            lambda: self.report(self.b),
                            lambda: submissions.update_submission_match(old, self.b),
                            lambda: submissions.confirm_duplicate_as_active(new),
                            lambda: submissions.parse_submission(old),
                            lambda: submissions.parse_submissions_by_task(self.task, reparse=True),
                            lambda: submissions.delete_submissions([old, new]),
                        ):
                            with self.assertRaisesRegex(ValueError, "结束|归档"):
                                operation()
                        self.assertEqual(before, (self.snapshot(old), self.snapshot(new)))
                        exports.build_export_data(self.task, "all_status")

                def test_parse_success_failure_and_batch_preserve_scored_report(self):
                    from docx import Document
                    doc = Document()
                    doc.add_paragraph("Student001 001 Synthetic report content")
                    doc.save(self.case / "synthetic.docx")
                    report = self.report(self.a)
                    result = submissions.parse_submission(report)
                    self.assertTrue(result["ok"])
                    after = submissions.get_submission(report)
                    self.assertEqual(after["row_revision"], 1)
                    self.assertNotIn("Student001", after["anonymized_text"])
                    with patch.object(submissions.report_parser, "parse_report_text", side_effect=ValueError("Synthetic parse failure")):
                        self.assertFalse(submissions.parse_submission(report)["ok"])
                    after = submissions.get_submission(report)
                    self.assertEqual(after["row_revision"], 2)
                    self.assertIsNone(after["plain_text"])
                    self.assertIsNone(after["anonymized_text"])
                    self.assertEqual(after["parse_status"], submissions.PARSE_FAILED)
                    self.score(report, teacher=80)
                    before = self.snapshot(report)
                    other = self.report(self.b)
                    result = submissions.parse_submissions_by_task(self.task, reparse=True)
                    self.assertEqual((result["success"], result["failed"]), (1, 1))
                    self.assertEqual(before, self.snapshot(report))
                    self.assertEqual(submissions.get_submission(other)["row_revision"], 1)

                def test_queued_running_jobs_block_end_archive_and_spec(self):
                    for job_status in ("queued", "running"):
                        db.execute(
                            "INSERT INTO scoring_jobs (id, task_id, status, options_json, submission_ids_json) VALUES (?, ?, ?, '{}', '[]')",
                            (job_status, self.task, job_status),
                        )
                        for status in (tasks.TASK_ENDED, tasks.TASK_ARCHIVED):
                            with self.assertRaisesRegex(ValueError, "作业"):
                                tasks.update_grading_task(self.task, "Task", status=status)
                            self.assertEqual(tasks.get_grading_task(self.task)["status"], tasks.TASK_ACTIVE)
                        with self.assertRaisesRegex(ValueError, "冻结"):
                            experiments.update_experiment(self.exp, "Changed")
                        with self.assertRaisesRegex(ValueError, "冻结"):
                            rubrics.update_rubric_item(self.rubric, "Content", 200)
                        db.execute("UPDATE scoring_jobs SET status = 'completed' WHERE id = ?", (job_status,))
                    tasks.update_grading_task(self.task, "Task", status=tasks.TASK_ENDED)
                    self.assertEqual(tasks.get_grading_task(self.task)["status"], tasks.TASK_ENDED)

                def test_batch_parse_respects_internal_lock_and_lock_is_reentrant(self):
                    from app.services.operation_guard import submission_operation
                    from app.services.report_parser import ParsedReport
                    report = self.report(self.a)
                    acquired, release = Event(), Event()

                    def holder():
                        with submission_operation(report):
                            acquired.set()
                            release.wait(5)

                    thread = Thread(target=holder)
                    thread.start()
                    self.assertTrue(acquired.wait(5))
                    try:
                        before = self.snapshot(report)
                        result = submissions.parse_submissions_by_task(self.task, reparse=True)
                        self.assertEqual(result["failed"], 1)
                        self.assertEqual(result["errors"][0]["submission_id"], report)
                        self.assertEqual(before, self.snapshot(report))
                    finally:
                        release.set()
                        thread.join(5)
                    self.assertFalse(thread.is_alive())
                    with submission_operation(report), patch.object(Path, "exists", return_value=True), patch.object(submissions.report_parser, "extract_report", return_value=ParsedReport(text="Synthetic", image_paths=[])) as extract:
                        self.assertTrue(submissions.parse_submission(report)["ok"])
                    extract.assert_called_once()

                def test_concurrent_bind_and_upload_keep_one_effective_submission(self):
                    left, right = self.report(), self.report()
                    barrier = Barrier(2)

                    def initial_check(*args):
                        barrier.wait(5)
                        return False

                    def bind(report):
                        try:
                            submissions.update_submission_match(report, self.a)
                            return True
                        except ValueError:
                            return False

                    with patch.object(submissions, "_has_effective_submission", side_effect=initial_check), ThreadPoolExecutor(max_workers=2) as pool:
                        results = list(pool.map(bind, (left, right)))
                    self.assertEqual(sorted(results), [False, True])
                    with patch.object(submissions, "_has_effective_submission", side_effect=initial_check), ThreadPoolExecutor(max_workers=2) as pool:
                        reports = list(pool.map(lambda _: self.report(self.b), range(2)))
                    states = [submissions.get_submission(report)["match_status"] for report in reports]
                    self.assertEqual(states.count(submissions.MATCHED), 1)
                    self.assertEqual(states.count(submissions.DUPLICATE), 1)

            suite = unittest.defaultTestLoader.loadTestsFromTestCase(IdentityExportRegression)
            return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
