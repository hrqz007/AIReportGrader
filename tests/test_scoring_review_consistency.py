"""Isolated R06/R07/R09/R10/R12 regressions; no production DB or external API.

Run: runtime/python/python.exe -X utf8 -m unittest discover -s tests -p test_scoring_review_consistency.py -v
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import database
from app.models.schemas import ReviewSave
from app.services import ai_client, operation_guard, review_service as reviews, scoring_service as scoring
from app.utils.json_utils import extract_json_from_text, validate_and_normalize_ai_score
from pydantic import ValidationError


RUBRIC = [
    {"id": 1, "item_name": "Evidence", "max_score": 60, "requires_review": 0},
    {"id": 2, "item_name": "Analysis", "max_score": 40, "requires_review": 1},
]


def ai_payload():
    return {"rubric_scores": [
        {"rubric_item_id": item["id"], "ai_score": item["max_score"] * 0.8,
         "confidence": "高", "need_teacher_review": False, "deduction_reason": "Synthetic evidence"}
        for item in RUBRIC
    ]}


def ai_result():
    return {"ok": True, "content": json.dumps(ai_payload()), "raw": {"finish_reason": "stop"}}


class JsonContractTests(unittest.TestCase):
    def test_missing_empty_and_partial_results_are_rejected(self):
        for value in ({}, {"rubric_scores": []}, {"rubric_scores": {}}, {"rubric_scores": ai_payload()["rubric_scores"][:1]}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_and_normalize_ai_score(value, RUBRIC)

    def test_duplicates_foreign_and_malformed_items_are_rejected(self):
        first = ai_payload()["rubric_scores"][0]
        for rows in ([first, first], [first, {**first, "rubric_item_id": 999}], [first, None]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                validate_and_normalize_ai_score({"rubric_scores": rows}, RUBRIC)
        for item_id in (None, True, 1.1, "1", -1):
            payload = ai_payload()
            payload["rubric_scores"][0]["rubric_item_id"] = item_id
            with self.subTest(item_id=item_id), self.assertRaises(ValueError):
                validate_and_normalize_ai_score(payload, RUBRIC)

    def test_bad_scores_are_rejected_without_clamping(self):
        for score in (None, True, "48", -1, 61, float("nan"), float("inf"), float("-inf"), 10 ** 1000):
            payload = ai_payload()
            payload["rubric_scores"][0]["ai_score"] = score
            with self.subTest(score=score), self.assertRaises(ValueError):
                validate_and_normalize_ai_score(payload, RUBRIC)

    def test_authoritative_fields_and_conservative_flags(self):
        payload = ai_payload()
        payload["rubric_scores"][0].update(item_name="Forged", max_score=999, confidence="invalid", need_teacher_review=False)
        result = validate_and_normalize_ai_score(payload, RUBRIC)
        self.assertEqual(result["total_ai_score"], 80)
        first, second = result["rubric_scores"]
        self.assertEqual((first["item_name"], first["max_score"], first["confidence"]), ("Evidence", 60, "低"))
        self.assertTrue(first["need_teacher_review"])
        self.assertTrue(second["need_teacher_review"])
        for flag in (None, "false", 0, [], True):
            payload = ai_payload()
            payload["rubric_scores"][0]["need_teacher_review"] = flag
            self.assertTrue(validate_and_normalize_ai_score(payload, RUBRIC)["rubric_scores"][0]["need_teacher_review"])

    def test_strict_json_and_code_fences(self):
        for text in ('{"score": NaN}', '{"score": Infinity}', '{"x": 1, "x": 2}'):
            self.assertIsNone(extract_json_from_text(text))
        self.assertEqual(extract_json_from_text('```json\n{"x": 1}\n```'), {"x": 1})

    def test_review_payload_contract(self):
        valid = {"score_rows": [{"rubric_item_id": 1, "teacher_score": 20}]}
        self.assertIsNone(ReviewSave.model_validate(valid).expected_revision)
        for rows in ([], [{"teacher_score": 2}], [{"rubric_item_id": 1}], [{"rubric_item_id": True, "teacher_score": 2}]):
            with self.subTest(rows=rows), self.assertRaises(ValidationError):
                ReviewSave.model_validate({"score_rows": rows})
        for score in (float("nan"), float("inf"), -1, True, "2"):
            with self.subTest(score=score), self.assertRaises(ValidationError):
                ReviewSave.model_validate({"score_rows": [{"rubric_item_id": 1, "teacher_score": score}]})
        for revision in (-1, True, "1", 0.1):
            with self.subTest(revision=revision), self.assertRaises(ValidationError):
                ReviewSave.model_validate({**valid, "expected_revision": revision})


class BackendConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aigrader_scoring_review_")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.db"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        with self.connection() as conn:
            conn.executescript(database.SCHEMA_SQL)
            conn.execute("INSERT INTO courses (id, name, course_name) VALUES (1, 'Course', 'Course')")
            conn.execute("INSERT INTO teaching_classes (id, name, class_name) VALUES (1, 'Class', 'Class')")
            conn.execute("INSERT INTO experiments (id, course_id, title, special_notes) VALUES (1, 1, 'Experiment', 'SPECIAL_NOTES_SENTINEL')")
            conn.execute("INSERT INTO grading_tasks (id, task_name, course_id, class_id, experiment_id) VALUES (1, 'Task', 1, 1, 1)")
            for item in RUBRIC:
                conn.execute("INSERT INTO rubric_items (id, experiment_id, item_name, max_score, requires_review) VALUES (?, 1, ?, ?, ?)",
                             (item["id"], item["item_name"], item["max_score"], item["requires_review"]))
            conn.execute("INSERT INTO submissions (id, task_id, original_filename, stored_file_path, match_status, parse_status, anonymized_text) VALUES (1, 1, 'report.docx', 'unused', ?, ?, 'Synthetic report')",
                         (scoring.MATCHED, scoring.PARSE_DONE))
        for module in (database, scoring, reviews):
            for name, replacement in (("get_connection", self.connection), ("fetch_one", self.one), ("fetch_all", self.all), ("execute", self.execute)):
                if hasattr(module, name):
                    self.stack.enter_context(patch.object(module, name, replacement))
        self.config = {"id": 7, "enabled": 1, "text_model": "mock-text", "vision_model": "mock-vision",
                       "supports_vision": 1, "provider_name": "mock", "api_key": "NEVER_PERSIST_THIS_KEY"}
        self.stack.enter_context(patch.object(scoring, "get_default_config", return_value=self.config))
        self.ai = self.stack.enter_context(patch.object(scoring, "chat_completion_stream", side_effect=lambda **kwargs: ai_result()))
        self.stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("External network prohibited")))
        result = scoring.score_submission(1)
        self.assertTrue(result["ok"], result)
        self.ai.reset_mock()

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def one(self, sql, params=()):
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def all(self, sql, params=()):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def execute(self, sql, params=()):
        with self.connection() as conn:
            cursor = conn.execute(sql, params)
            return cursor.rowcount

    def submission(self):
        return self.one("SELECT * FROM submissions WHERE id = 1")

    def rows(self, score=45):
        return [{"rubric_item_id": 1, "teacher_score": score}, {"rubric_item_id": 2, "teacher_score": 30}]

    def snapshot(self):
        return (self.submission(), self.all("SELECT * FROM ai_scores"), self.all("SELECT * FROM teacher_scores"))

    def test_initial_score_metadata_prompt_and_separation(self):
        submission = self.submission()
        self.assertEqual(submission["row_revision"], 2)
        self.assertEqual(submission["ai_total_score"], 80)
        self.assertIsNone(submission["teacher_total_score"])
        self.assertEqual(submission["review_status"], reviews.REVIEW_NOT_STARTED)
        raw = json.loads(submission["ai_raw_response"])
        meta = raw["raw"]["scoring_context"]
        self.assertEqual((meta["model"], meta["config_id"], meta["sent_image_count"]), ("mock-text", 7, 0))
        self.assertTrue(meta["run_id"])
        self.assertNotIn(self.config["api_key"], submission["ai_raw_response"])
        messages = scoring.build_scoring_prompt({}, {"special_notes": "SPECIAL_NOTES_SENTINEL"}, RUBRIC, "report", {}, [])
        self.assertIn("SPECIAL_NOTES_SENTINEL", messages[-1]["content"])

    def test_review_uses_ai_snapshot_not_current_rubric_or_client_metadata(self):
        self.execute("UPDATE rubric_items SET item_name = 'Changed', max_score = 999 WHERE id = 1")
        rows = self.rows()
        rows[0].update(item_name="Forged", max_score=999, ai_score=999, confidence="低", deduction_reason="Forged", need_teacher_review=True)
        result = reviews.save_teacher_scores(1, rows, expected_revision=2)
        self.assertTrue(result["ok"], result)
        detail = reviews.get_review_detail(1)
        self.assertEqual(result["row_revision"], 3)
        self.assertEqual(detail["submission"]["row_revision"], 3)
        first = detail["teacher_items"][0]
        self.assertEqual((first["item_name"], first["max_score"], first["ai_score"]), ("Evidence", 60, 48))
        self.assertEqual(first["deduction_reason"], "Synthetic evidence")
        self.assertEqual(detail["submission"]["ai_total_score"], 80)
        self.assertEqual(detail["submission"]["teacher_total_score"], 75)

    def test_invalid_review_rows_do_not_mutate_any_score(self):
        before = self.snapshot()
        cases = [[], self.rows()[:1], self.rows() + self.rows()[:1], [{"rubric_item_id": 999, "teacher_score": 2}],
                 [{"rubric_item_id": None, "teacher_score": 2}], [None]]
        for score in (None, True, "45", -1, 61, 999, float("nan"), float("inf"), float("-inf")):
            cases.append(self.rows(score))
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertFalse(reviews.save_teacher_scores(1, rows)["ok"])
                self.assertEqual(self.snapshot(), before)

    def test_review_rejects_ineligible_current_state(self):
        original = self.submission()
        for field, value in (("match_status", "未匹配"), ("match_status", "重复作废"), ("ai_status", scoring.AI_RUNNING),
                             ("ai_status", scoring.AI_NOT_STARTED), ("ai_status", scoring.AI_FAILED)):
            self.execute(f"UPDATE submissions SET {field} = ? WHERE id = 1", (value,))
            before = self.snapshot()
            self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])
            self.assertFalse(reviews.initialize_teacher_scores_from_ai(1)["ok"])
            self.assertEqual(self.snapshot(), before)
            self.execute(f"UPDATE submissions SET {field} = ? WHERE id = 1", (original[field],))

    def test_no_ai_snapshot_cannot_be_confirmed(self):
        self.execute("DELETE FROM ai_scores")
        self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])
        self.assertFalse(reviews.initialize_teacher_scores_from_ai(1)["ok"])

    def test_corrupt_ai_snapshot_cannot_be_confirmed(self):
        self.execute("UPDATE ai_scores SET ai_score = ? WHERE rubric_item_id = 1", (float("inf"),))
        self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])
        self.execute("UPDATE ai_scores SET ai_score = 48, rubric_item_id = 2 WHERE rubric_item_id = 1")
        self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])

    def test_score_protection_for_drafts_and_reviewed_status(self):
        self.assertTrue(reviews.initialize_teacher_scores_from_ai(1)["ok"])
        before = self.snapshot()
        self.assertFalse(scoring.score_submission(1)["ok"])
        self.assertFalse(scoring.reset_submission_ai_status(1)["ok"])
        self.assertFalse(reviews.initialize_teacher_scores_from_ai(1, force=True)["ok"])
        self.assertEqual(self.snapshot(), before)
        self.ai.assert_not_called()
        self.assertTrue(reviews.reset_review(1)["ok"])
        self.execute("UPDATE submissions SET review_status = ? WHERE id = 1", (reviews.REVIEW_DONE,))
        before = self.snapshot()
        self.assertFalse(scoring.score_submission(1)["ok"])
        self.assertFalse(scoring.reset_submission_ai_status(1)["ok"])
        self.assertEqual(self.snapshot(), before)

    def test_explicit_reset_allows_ai_reset_and_rescore(self):
        self.assertTrue(reviews.save_teacher_scores(1, self.rows())["ok"])
        self.assertTrue(reviews.reset_review(1, expected_revision=3)["ok"])
        self.assertEqual(self.submission()["row_revision"], 4)
        self.assertIsNone(self.submission()["reviewed_at"])
        self.assertTrue(scoring.reset_submission_ai_status(1, expected_revision=4)["ok"])
        self.assertEqual(self.submission()["row_revision"], 5)
        self.assertEqual(self.all("SELECT * FROM ai_scores"), [])
        self.assertTrue(scoring.score_submission(1)["ok"])
        self.assertEqual(self.submission()["row_revision"], 7)
        self.assertIsNone(self.submission()["teacher_total_score"])

    def test_resume_skip_and_stale_ai_reset_leave_existing_scores_unchanged(self):
        before = self.snapshot()
        result = scoring.score_submission(1, rescore=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertFalse(scoring.reset_submission_ai_status(1, expected_revision=1)["ok"])
        self.assertEqual(self.snapshot(), before)
        self.ai.assert_not_called()

    def test_stale_revision_rejected_even_when_timestamp_did_not_change(self):
        before = self.submission()
        self.assertTrue(reviews.save_teacher_scores(1, self.rows(), expected_revision=2)["ok"])
        self.execute("UPDATE submissions SET updated_at = ? WHERE id = 1", (before["updated_at"],))
        current = self.snapshot()
        result = reviews.save_teacher_scores(1, self.rows(12), expected_revision=2, expected_updated_at=before["updated_at"])
        self.assertEqual(result["error_type"], "conflict")
        self.assertEqual(self.snapshot(), current)
        self.assertFalse(reviews.reset_review(1, expected_revision=2)["ok"])
        self.assertFalse(reviews.initialize_teacher_scores_from_ai(1, expected_revision=2)["ok"])

    def test_optional_versions_and_fingerprint(self):
        detail = reviews.get_review_detail(1)
        submission = detail["submission"]
        self.assertEqual(len(submission["ai_fingerprint"]), 64)
        for kwargs in ({"expected_ai_scored_at": "old"}, {"expected_updated_at": "old"}, {"expected_ai_fingerprint": "old"}):
            self.assertEqual(reviews.save_teacher_scores(1, self.rows(), **kwargs)["error_type"], "conflict")
        self.assertTrue(reviews.save_teacher_scores(
            1, self.rows(), expected_revision=2, expected_ai_scored_at=submission["ai_scored_at"],
            expected_updated_at=submission["updated_at"], expected_ai_fingerprint=submission["ai_fingerprint"],
        )["ok"])
        self.assertTrue(reviews.save_teacher_scores(1, self.rows(40))["ok"])
        self.assertEqual(reviews.get_review_detail(1)["submission"]["ai_fingerprint"], submission["ai_fingerprint"])

    def test_fingerprint_canonical_and_new_run_changes_it(self):
        detail = reviews.get_review_detail(1)
        first = detail["submission"]["ai_fingerprint"]
        changed = dict(detail["submission"])
        changed["ai_raw_response"] = json.dumps(json.loads(changed["ai_raw_response"]), indent=2, sort_keys=True)
        self.assertEqual(reviews.ai_score_fingerprint(changed, list(reversed(detail["ai_scores"]))), first)
        self.assertTrue(scoring.score_submission(1)["ok"])
        self.assertNotEqual(reviews.get_review_detail(1)["submission"]["ai_fingerprint"], first)

    def test_legacy_ai_fingerprint_includes_report_and_student_identity(self):
        submission = {**self.submission(), "ai_raw_response": None, "ai_scored_at": None, "ai_prompt_version": None}
        scores = self.all("SELECT * FROM ai_scores")
        original = reviews.ai_score_fingerprint(submission, scores)
        for field, value in (
            ("id", 2), ("task_id", 2), ("student_id", 101), ("student_no", "20260002"),
            ("student_name", "Restored Student"), ("original_filename", "restored.docx"),
            ("anonymized_text", "恢复后的另一份脱敏报告"),
        ):
            with self.subTest(field=field):
                self.assertNotEqual(reviews.ai_score_fingerprint({**submission, field: value}, scores), original)

    def test_fingerprint_resolves_legacy_task_id(self):
        submission = {**self.submission(), "task_id": None, "grading_task_id": 1, "ai_raw_response": None}
        scores = self.all("SELECT * FROM ai_scores")
        original = reviews.ai_score_fingerprint(submission, scores)
        self.assertNotEqual(reviews.ai_score_fingerprint({**submission, "grading_task_id": 2}, scores), original)
        self.assertEqual(reviews.ai_score_fingerprint({**submission, "task_id": 1, "grading_task_id": None}, scores), original)

    def test_restore_reusing_ids_and_revision_rejects_old_student_fingerprint(self):
        self.execute("UPDATE submissions SET ai_raw_response = NULL, student_id = 101, student_no = '20260001' WHERE id = 1")
        old_page = reviews.get_review_detail(1)["submission"]
        # Simulate a legacy backup reusing report/task/student IDs, revision and AI scores.
        self.execute("UPDATE submissions SET student_no = '20260002' WHERE id = 1")
        restored = self.snapshot()
        self.assertEqual(restored[0]["row_revision"], old_page["row_revision"])
        result = reviews.save_teacher_scores(
            1, self.rows(), expected_revision=old_page["row_revision"],
            expected_ai_scored_at=old_page["ai_scored_at"], expected_updated_at=old_page["updated_at"],
            expected_ai_fingerprint=old_page["ai_fingerprint"],
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "conflict")
        self.assertEqual(self.snapshot(), restored)
        refreshed = reviews.get_review_detail(1)["submission"]
        self.assertTrue(reviews.save_teacher_scores(
            1, self.rows(), expected_revision=refreshed["row_revision"],
            expected_ai_fingerprint=refreshed["ai_fingerprint"],
        )["ok"])
        self.assertEqual(self.submission()["student_no"], "20260002")

    def test_draft_clears_final_timestamp_but_preserves_ai(self):
        ai_before = self.all("SELECT * FROM ai_scores")
        self.assertTrue(reviews.save_teacher_scores(1, self.rows())["ok"])
        self.assertTrue(reviews.save_teacher_scores(1, self.rows(), mark_completed=False)["ok"])
        self.assertIsNone(self.submission()["reviewed_at"])
        self.assertEqual(self.submission()["review_status"], reviews.REVIEW_NOT_STARTED)
        self.assertIsNone(reviews.list_review_submissions(1)[0]["final_teacher_total_score"])
        self.assertEqual(self.all("SELECT * FROM ai_scores"), ai_before)

    def test_inactive_tasks_and_missing_submissions_reject_writes(self):
        operations = [lambda sid: scoring.score_submission(sid), lambda sid: scoring.reset_submission_ai_status(sid),
                      lambda sid: reviews.save_teacher_scores(sid, self.rows()), lambda sid: reviews.reset_review(sid),
                      lambda sid: reviews.initialize_teacher_scores_from_ai(sid)]
        for status in ("已归档", "已结束"):
            self.execute("UPDATE grading_tasks SET status = ? WHERE id = 1", (status,))
            before = self.snapshot()
            for operation in operations:
                self.assertFalse(operation(1)["ok"])
                self.assertFalse(operation(999)["ok"])
            self.assertEqual(self.snapshot(), before)
        self.ai.assert_not_called()

    def test_task_status_rechecked_inside_transaction(self):
        def changed_task(task_id):
            self.execute("UPDATE grading_tasks SET status = '已归档' WHERE id = ?", (task_id,))
            return {"id": task_id}
        with patch.object(operation_guard, "assert_task_active", side_effect=changed_task):
            self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])
        self.assertEqual(self.all("SELECT * FROM teacher_scores"), [])
        self.assertEqual(self.submission()["row_revision"], 2)

    def test_save_transaction_rolls_back_on_teacher_insert_failure(self):
        self.execute("CREATE TRIGGER reject_teacher BEFORE INSERT ON teacher_scores BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
        before = self.snapshot()
        with self.assertRaises(sqlite3.IntegrityError):
            reviews.save_teacher_scores(1, self.rows())
        self.assertEqual(self.snapshot(), before)

    def test_conditional_update_failure_does_not_write_teacher_record(self):
        self.execute("CREATE TRIGGER reject_update BEFORE UPDATE ON submissions BEGIN SELECT RAISE(IGNORE); END")
        before = self.snapshot()
        result = reviews.save_teacher_scores(1, self.rows())
        self.assertEqual(result["error_type"], "conflict")
        self.assertEqual(self.snapshot(), before)

    def test_empty_and_partial_ai_results_fail_with_original_response(self):
        for content in ("{}", json.dumps({"rubric_scores": ai_payload()["rubric_scores"][:1]}), "not JSON"):
            self.ai.side_effect = lambda **kwargs: {"ok": True, "content": content}
            before_revision = self.submission()["row_revision"]
            result = scoring.score_submission(1)
            self.assertFalse(result["ok"], result)
            submission = self.submission()
            self.assertEqual(submission["ai_status"], scoring.AI_FAILED)
            self.assertEqual(submission["row_revision"], before_revision + 2)
            self.assertEqual(json.loads(submission["ai_raw_response"])["content"], content)
            self.assertFalse(reviews.save_teacher_scores(1, self.rows())["ok"])

    def test_duplicate_run_and_review_operations_do_not_fail_running_report(self):
        entered, release = Event(), Event()
        def delayed(**kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test release not received")
            return ai_result()
        self.ai.side_effect = delayed
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(scoring.score_submission, 1)
            try:
                self.assertTrue(entered.wait(5))
                before = self.snapshot()
                self.assertEqual(before[0]["ai_status"], scoring.AI_RUNNING)
                for operation in (lambda: scoring.score_submission(1), lambda: scoring.reset_submission_ai_status(1),
                                  lambda: reviews.save_teacher_scores(1, self.rows()), lambda: reviews.reset_review(1),
                                  lambda: reviews.initialize_teacher_scores_from_ai(1)):
                    self.assertFalse(operation()["ok"])
                    self.assertEqual(self.snapshot(), before)
            finally:
                release.set()
            self.assertTrue(future.result(timeout=5)["ok"])
        self.assertEqual(self.ai.call_count, 1)

    def test_same_thread_reentrance_and_running_state_guard(self):
        with operation_guard.submission_operation(1):
            self.assertTrue(reviews.initialize_teacher_scores_from_ai(1)["ok"])
            self.assertTrue(reviews.reset_review(1)["ok"])
            self.assertTrue(scoring.score_submission(1)["ok"])
        self.execute("UPDATE submissions SET ai_status = ? WHERE id = 1", (scoring.AI_RUNNING,))
        before = self.snapshot()
        self.assertFalse(scoring.score_submission(1)["ok"])
        self.assertEqual(self.snapshot(), before)

    def test_maintenance_gate_rejects_without_mutation(self):
        before = self.snapshot()
        with ThreadPoolExecutor(max_workers=1) as pool, operation_guard.maintenance_operation():
            operations = [lambda: scoring.score_submission(1), lambda: scoring.reset_submission_ai_status(1),
                          lambda: reviews.save_teacher_scores(1, self.rows()), lambda: reviews.reset_review(1),
                          lambda: reviews.initialize_teacher_scores_from_ai(1)]
            for operation in operations:
                self.assertFalse(pool.submit(operation).result(timeout=5)["ok"])
        self.assertEqual(self.snapshot(), before)

    def test_out_of_band_revision_change_cannot_be_overwritten_by_ai(self):
        def changed(**kwargs):
            self.execute("UPDATE submissions SET row_revision = row_revision + 1, ai_status = ? WHERE id = 1", (scoring.AI_NOT_STARTED,))
            return ai_result()
        self.ai.side_effect = changed
        before_scores = self.all("SELECT * FROM ai_scores")
        self.assertFalse(scoring.score_submission(1)["ok"])
        self.assertEqual(self.submission()["ai_status"], scoring.AI_NOT_STARTED)
        self.assertEqual(self.submission()["row_revision"], 4)
        self.assertEqual(self.all("SELECT * FROM ai_scores"), before_scores)

    def test_two_review_writers_cannot_both_save_same_revision(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda score: reviews.save_teacher_scores(1, self.rows(score), expected_revision=2), (20, 30)))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual(self.submission()["row_revision"], 3)

    def test_invalid_and_missing_images_fail_before_ai_request(self):
        corrupt = Path(self.tmp.name) / "bad.png"
        corrupt.write_bytes(b"not an image")
        for image in (corrupt, Path(self.tmp.name) / "missing.png"):
            self.execute("UPDATE submissions SET image_paths = ? WHERE id = 1", (json.dumps([str(image)]),))
            before = self.snapshot()
            with patch.object(scoring, "resolve_stored_file_path", side_effect=Path):
                result = scoring.score_submission(1, use_vision=True)
            self.assertFalse(result["ok"])
            self.assertIn("重新解析", result["message"])
            after = self.snapshot()
            self.assertEqual(after[1:], before[1:])
            self.assertEqual(after[0]["ai_status"], scoring.AI_FAILED)
            self.assertEqual(after[0]["row_revision"], before[0]["row_revision"] + 2)
        self.ai.assert_not_called()

    def test_score_claim_precedes_experiment_and_rubric_reads(self):
        reads = []
        def checked_one(sql, params=()):
            if "FROM experiments" in sql or "FROM courses" in sql:
                reads.append(sql)
                self.assertEqual(self.submission()["ai_status"], scoring.AI_RUNNING)
            return self.one(sql, params)
        def checked_all(sql, params=()):
            if "FROM rubric_items" in sql:
                reads.append(sql)
                self.assertEqual(self.submission()["ai_status"], scoring.AI_RUNNING)
            return self.all(sql, params)
        with patch.object(scoring, "fetch_one", side_effect=checked_one), patch.object(scoring, "fetch_all", side_effect=checked_all):
            self.assertTrue(scoring.score_submission(1)["ok"])
        self.assertEqual(len(reads), 3)

    def test_preflight_failure_keeps_previous_ai_items(self):
        before_scores = self.all("SELECT * FROM ai_scores")
        with patch.object(scoring, "_get_rubric_items", return_value=[]):
            result = scoring.score_submission(1)
        self.assertFalse(result["ok"])
        self.assertEqual(self.all("SELECT * FROM ai_scores"), before_scores)
        self.assertEqual(self.submission()["ai_status"], scoring.AI_FAILED)
        self.ai.assert_not_called()

    def test_ai_insert_failure_rolls_back_old_item_deletion(self):
        before_scores = self.all("SELECT * FROM ai_scores")
        self.execute("CREATE TRIGGER reject_ai BEFORE INSERT ON ai_scores BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
        self.assertFalse(scoring.score_submission(1)["ok"])
        self.assertEqual(self.all("SELECT * FROM ai_scores"), before_scores)
        self.assertEqual(self.submission()["ai_status"], scoring.AI_FAILED)

    def test_valid_vision_sends_exact_selected_count_and_actual_mime(self):
        from PIL import Image
        paths = [Path(self.tmp.name) / f"image{i}.dat" for i in range(4)]
        for path in paths:
            Image.new("RGB", (2, 2), "red").save(path, format="PNG")
        self.execute("UPDATE submissions SET image_paths = ? WHERE id = 1", (json.dumps([str(path) for path in paths]),))
        with patch.object(scoring, "resolve_stored_file_path", side_effect=Path):
            result = scoring.score_submission(1, use_vision=True, image_mode="custom", image_indices=[2, 4])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["sent_image_count"], 2)
        parts = self.ai.call_args.kwargs["messages"][-1]["content"]
        self.assertEqual(sum(part["type"] == "image_url" for part in parts), 2)
        self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/png;base64,"))
        meta = json.loads(self.submission()["ai_raw_response"])["raw"]["scoring_context"]
        self.assertEqual((meta["model"], meta["sent_image_count"]), ("mock-vision", 2))

    def test_truncated_text_forces_review(self):
        self.execute("UPDATE submissions SET anonymized_text = ? WHERE id = 1", ("x" * (scoring.MAX_TEXT_CHARS + 1),))
        self.assertTrue(scoring.score_submission(1)["ok"])
        for row in self.all("SELECT * FROM ai_scores"):
            self.assertTrue(row["need_teacher_review"])
            self.assertNotEqual(row["confidence"], "高")

    def test_route_forwards_revision_and_returns_conflict(self):
        from fastapi import HTTPException
        from app.api.routes import reviews as routes
        payload = ReviewSave(score_rows=self.rows(), expected_revision=2)
        self.assertTrue(routes.save_teacher_scores(1, payload)["ok"])
        with self.assertRaises(HTTPException) as caught:
            routes.save_teacher_scores(1, payload)
        self.assertEqual(caught.exception.status_code, 409)


class AIClientTests(unittest.TestCase):
    def test_stream_failure_preserves_partial_response_and_served_model(self):
        def interrupted():
            yield SimpleNamespace(model="served-model", id="response-1", choices=[
                SimpleNamespace(delta=SimpleNamespace(content='{"rubric_scores":'), finish_reason=None),
            ])
            raise TimeoutError("synthetic timeout")
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=interrupted()))), close=Mock())
        with patch.object(ai_client, "OpenAI", return_value=client), patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited")):
            result = ai_client.chat_completion_stream({"base_url": "https://invalid.example", "api_key": "mock", "text_model": "mock"}, [])
        self.assertFalse(result["ok"])
        self.assertEqual(result["content"], '{"rubric_scores":')
        self.assertEqual(result["raw"]["model"], "served-model")
        self.assertEqual(result["raw"]["id"], "response-1")
        client.close.assert_called_once()

    def test_finish_reason_and_empty_response_are_not_success(self):
        for reason in ("length", "content_filter", "tool_calls", None):
            result = ai_client._completed_response("{}", {"finish_reason": reason}, reason)
            self.assertFalse(result["ok"])
            self.assertEqual(result["content"], "{}")
        self.assertFalse(ai_client._completed_response(" ", {}, "stop")["ok"])
        self.assertTrue(ai_client._completed_response("{}", {}, "stop")["ok"])

    def test_stream_tracks_terminal_reason_and_closes_client(self):
        for reason in ("stop", "length", None):
            chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="{}"), finish_reason=None)]),
                      SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=reason)]),
                      SimpleNamespace(choices=[])]
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=Mock(return_value=iter(chunks)))), close=Mock())
            with patch.object(ai_client, "OpenAI", return_value=client), patch.object(socket.socket, "connect", side_effect=AssertionError("Network prohibited")):
                result = ai_client.chat_completion_stream({"base_url": "https://invalid.example", "api_key": "mock", "text_model": "mock"}, [])
            self.assertEqual(result["ok"], reason == "stop")
            self.assertEqual(result["raw"]["finish_reason"], reason)
            self.assertEqual(result["content"], "{}")
            client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
