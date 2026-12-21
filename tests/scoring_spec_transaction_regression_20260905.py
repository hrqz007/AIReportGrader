"""Exercise real SQLite/claim ordering without production data or AI requests."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch


def run() -> bool:
    with tempfile.TemporaryDirectory(prefix="aigrader_spec_transaction_", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        env = {
            "AIGRADER_DATA_DIR": str(root / "data"),
            "AIGRADER_DB_PATH": str(root / "data" / "app.db"),
            "AIGRADER_UPLOADS_DIR": str(root / "uploads"),
            "AIGRADER_EXPORTS_DIR": str(root / "exports"),
        }
        with patch.dict(os.environ, env), patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
            from app.core.config import get_db_path
            from app.db import database as db
            from app.services import experiment_service as experiments
            from app.services import rubric_service as rubrics
            from app.services import scoring_service as scoring

            class SpecTransactionRegression(unittest.TestCase):
                def setUp(self):
                    self.case = root / self.id().rsplit(".", 1)[-1]
                    self.case.mkdir()
                    self.env = patch.dict(os.environ, {"AIGRADER_DB_PATH": str(self.case / "app.db")})
                    self.env.start()
                    self.addCleanup(self.env.stop)
                    self.assertTrue(get_db_path().is_relative_to(root))
                    db.init_db()
                    self.course = db.execute("INSERT INTO courses (name) VALUES ('Synthetic course')")

                def fixture(self, operation):
                    experiment = experiments.create_experiment(self.course, operation)
                    item = None if operation == "template" else rubrics.create_rubric_item(experiment, "Content", 100)
                    task = db.execute(
                        "INSERT INTO grading_tasks (task_name, course_id, class_id, experiment_id) VALUES ('Task', ?, 1, ?)",
                        (self.course, experiment),
                    )
                    report = db.execute(
                        """INSERT INTO submissions (
                            task_id, grading_task_id, original_filename, stored_file_path,
                            match_status, parse_status, anonymized_text
                        ) VALUES (?, ?, 'synthetic.docx', ?, '已匹配', '解析完成', 'Synthetic text')""",
                        (task, task, str(self.case / "synthetic.docx")),
                    )
                    owner = experiments if operation.startswith("experiment_") else rubrics
                    actions = {
                        "create": lambda: rubrics.create_rubric_item(experiment, "New", 20),
                        "update": lambda: rubrics.update_rubric_item(item, "Updated", 200),
                        "delete": lambda: rubrics.delete_rubric_item(item),
                        "template": lambda: rubrics.create_common_report_rubric_template(experiment),
                        "experiment_update": lambda: experiments.update_experiment(experiment, "Updated experiment"),
                        "experiment_delete": lambda: experiments.delete_experiment(experiment),
                    }
                    return experiment, report, owner, actions[operation]

                def spec(self, experiment):
                    return (
                        db.fetch_one("SELECT * FROM experiments WHERE id = ?", (experiment,)),
                        db.fetch_all("SELECT * FROM rubric_items WHERE experiment_id = ? ORDER BY id", (experiment,)),
                    )

                def check_claim_after_guard(self, operation):
                    experiment, report, owner, action = self.fixture(operation)
                    before = self.spec(experiment)
                    submission = db.fetch_one("SELECT * FROM submissions WHERE id = ?", (report,))
                    attempted, finished = Event(), Event()
                    outcome = {}
                    original_guard = owner.assert_scoring_spec_editable
                    original_connection = scoring.get_connection

                    @contextmanager
                    def claim_connection():
                        with original_connection() as conn:
                            class Probe:
                                def execute(self, query, params=()):
                                    if query.strip().upper() == "BEGIN IMMEDIATE":
                                        attempted.set()
                                    return conn.execute(query, params)
                            yield Probe()

                    def claim():
                        try:
                            outcome["revision"] = scoring._claim_scoring(submission)
                            outcome["spec"] = self.spec(experiment)
                        except BaseException as exc:
                            outcome["error"] = exc
                        finally:
                            finished.set()

                    worker = Thread(target=claim)

                    def after_check(experiment_id, conn=None):
                        if conn is None:
                            original_guard(experiment_id)
                        else:
                            original_guard(experiment_id, conn=conn)
                        # Deliberately start a real scoring claim after validation,
                        # before the editing service reaches its INSERT/UPDATE/DELETE.
                        worker.start()
                        self.assertTrue(attempted.wait(5), "Claim did not attempt its write transaction")
                        self.assertFalse(finished.wait(0.2), "Claim crossed the assert-to-write window")
                        self.assertIsNotNone(conn, "Guard must use the editing connection")
                        self.assertTrue(conn.in_transaction)

                    with patch.object(owner, "assert_scoring_spec_editable", side_effect=after_check), patch.object(scoring, "get_connection", side_effect=claim_connection):
                        try:
                            if operation in {"delete", "experiment_delete"}:
                                with self.assertRaises(ValueError):
                                    action()
                            else:
                                action()
                        finally:
                            if worker.ident is not None:
                                worker.join(5)
                    self.assertFalse(worker.is_alive(), "Claim remained blocked after edit transaction ended")
                    if "error" in outcome:
                        raise outcome["error"]
                    self.assertEqual(outcome["revision"], submission["row_revision"] + 1)
                    self.assertEqual(outcome["spec"], self.spec(experiment))
                    if operation in {"delete", "experiment_delete"}:
                        self.assertEqual(before, outcome["spec"])
                    else:
                        self.assertNotEqual(before, outcome["spec"])
                    with self.assertRaisesRegex(ValueError, "冻结"):
                        action()

                def test_claim_after_create_guard(self):
                    self.check_claim_after_guard("create")

                def test_claim_after_update_guard(self):
                    self.check_claim_after_guard("update")

                def test_claim_after_delete_guard(self):
                    self.check_claim_after_guard("delete")

                def test_claim_after_template_guard(self):
                    self.check_claim_after_guard("template")

                def test_claim_after_experiment_update_guard(self):
                    self.check_claim_after_guard("experiment_update")

                def test_claim_after_experiment_delete_guard(self):
                    self.check_claim_after_guard("experiment_delete")

                def test_claim_first_rejects_every_write_without_mutation(self):
                    for operation in ("create", "update", "delete", "template", "experiment_update", "experiment_delete"):
                        with self.subTest(operation=operation):
                            experiment, report, _, action = self.fixture(operation)
                            scoring._claim_scoring(db.fetch_one("SELECT * FROM submissions WHERE id = ?", (report,)))
                            before = self.spec(experiment)
                            with self.assertRaisesRegex(ValueError, "冻结"):
                                action()
                            self.assertEqual(before, self.spec(experiment))

                def test_write_paths_never_use_separate_fetch_connections(self):
                    for operation in ("create", "update", "delete", "template", "experiment_update", "experiment_delete"):
                        with self.subTest(operation=operation):
                            _, _, _, action = self.fixture(operation)
                            with patch.object(experiments, "fetch_one", side_effect=AssertionError("Separate experiment read")), patch.object(rubrics, "fetch_one", side_effect=AssertionError("Separate rubric read")), patch.object(rubrics, "fetch_all", side_effect=AssertionError("Separate rubric list")):
                                if operation in {"delete", "experiment_delete"}:
                                    with self.assertRaises(ValueError):
                                        action()
                                else:
                                    action()

                def test_template_failure_rolls_back_all_items_and_releases_lock(self):
                    experiment, report, _, action = self.fixture("template")
                    db.execute(
                        """CREATE TRIGGER reject_second_rubric BEFORE INSERT ON rubric_items
                        WHEN (SELECT COUNT(*) FROM rubric_items WHERE experiment_id = NEW.experiment_id) > 0
                        BEGIN SELECT RAISE(ABORT, 'Synthetic second insert failure'); END"""
                    )
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "Synthetic"):
                        action()
                    self.assertEqual(rubrics.list_rubric_items(experiment), [])
                    scoring._claim_scoring(db.fetch_one("SELECT * FROM submissions WHERE id = ?", (report,)))

                def test_unreferenced_deletes_still_work(self):
                    experiment = experiments.create_experiment(self.course, "Disposable")
                    item = rubrics.create_rubric_item(experiment, "Disposable", 10)
                    rubrics.delete_rubric_item(item)
                    self.assertIsNone(rubrics.get_rubric_item(item))
                    experiments.delete_experiment(experiment)
                    self.assertIsNone(experiments.get_experiment(experiment))

            suite = unittest.defaultTestLoader.loadTestsFromTestCase(SpecTransactionRegression)
            return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
