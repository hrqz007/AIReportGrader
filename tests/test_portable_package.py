"""Distribution allowlist checks; no production DB or external requests."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location("build_portable", Path(__file__).resolve().parents[1] / "scripts/build_portable.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class PackagingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="aigrader_package_policy_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in (*builder.REQUIRED, *builder.ROOT_FILES):
            self.write(name, "safe content")

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_real_data_logs_and_old_packages_are_outside_allowlist(self):
        for name in ("backend/data/app.db", "backend/uploads/student.docx", "backend/exports/grades.xlsx",
                     "release/old.zip", ".runtime/server.log", "exports/backup.zip", "tests/mock.py", ".env"):
            self.write(name, "must not ship")
        files = builder.collect_files(self.root)
        self.assertNotIn("backend/data/app.db", files)
        self.assertFalse(any("must not ship" in item.read_text(encoding="utf-8") for item in files.values()))
        self.assertIn("LICENSE", files)
        self.assertIn("README.md", files)
        self.assertNotIn("scripts/build_portable.py", files)

    def test_bytecode_and_logs_are_excluded(self):
        self.write("backend/app/__pycache__/main.pyc", "private absolute filename")
        self.write("runtime/python/Lib/module/__pycache__/test.pyc", "bytecode")
        self.write("runtime/python/test.log", "log")
        files = builder.collect_files(self.root)
        self.assertFalse(any("__pycache__" in name or name.endswith(".log") for name in files))

    def test_embedded_database_rejected(self):
        self.write("backend/app/accidental.db", "data")
        with self.assertRaisesRegex(ValueError, "database"):
            builder.collect_files(self.root)

    def test_embedded_credential_rejected_without_printing_value(self):
        key = "sk-" + "x" * 30
        self.write("backend/app/main.py", f"API_KEY = '{key}'")
        with self.assertRaises(ValueError) as caught:
            builder.collect_files(self.root)
        self.assertNotIn(key, str(caught.exception))
        self.assertIn("credential", str(caught.exception))

    def test_missing_converter_rejected(self):
        (self.root / "runtime/libreoffice/program/soffice.exe").unlink()
        with self.assertRaisesRegex(ValueError, "required"):
            builder.collect_files(self.root)


if __name__ == "__main__":
    unittest.main()
