"""Verify an actual release ZIP and first BAT launch in an isolated directory."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import zipfile


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def clean_environment():
    env = dict(os.environ)
    for key in list(env):
        if key.upper().startswith(("AIGRADER_", "PYTHON")):
            env.pop(key)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONNOUSERSITE": "1"})
    # Exercise the bundled runtime, not Python/Node/Office from the host PATH.
    windows = env.get("SystemRoot", r"C:\Windows")
    env["PATH"] = ";".join([windows, str(Path(windows) / "System32"),
                            str(Path(windows) / "System32/WindowsPowerShell/v1.0")])
    return env


def formats(root):
    import tempfile
    sys.path.insert(0, str(root / "backend"))
    from docx import Document
    from PIL import Image
    from app.services import report_parser, docx_preview_service
    assert Path(sys.executable).is_relative_to(root)
    converter = docx_preview_service._find_office_converter()
    assert converter and Path(converter).is_relative_to(root / "runtime/libreoffice")
    with tempfile.TemporaryDirectory(prefix="aigrader_release_formats_") as folder:
        work = Path(folder)
        sample = work / "测试报告.docx"
        picture = work / "picture.png"
        Image.new("RGB", (120, 80), "blue").save(picture)
        doc = Document()
        doc.add_paragraph("PORTABLE REPORT 实验报告")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "TABLE RESULT"
        doc.add_picture(str(picture))
        doc.save(sample)
        preview = docx_preview_service.get_docx_pdf_preview_path(sample)
        assert preview.read_bytes().startswith(b"%PDF-")
        converted = subprocess.run([converter, f"-env:UserInstallation={(work / 'profile').as_uri()}",
            "--headless", "--nologo", "--nofirststartwizard", "--convert-to", "doc:MS Word 97",
            "--outdir", str(work), str(sample)], capture_output=True, timeout=120,
            creationflags=subprocess.CREATE_NO_WINDOW)
        assert converted.returncode == 0 and sample.with_suffix(".doc").exists()
        for report in (sample, sample.with_suffix(".doc"), preview):
            parsed = report_parser.extract_report(report, work / f"images-{report.suffix[1:]}")
            assert "PORTABLE REPORT" in parsed.text and "TABLE RESULT" in parsed.text
            assert parsed.image_paths
            for picture in parsed.image_paths:
                with Image.open(picture) as bitmap:
                    bitmap.verify()
            print(f"PASS {report.suffix} text/table/image via extracted runtime", flush=True)
        print("PASS bundled LibreOffice PDF preview", flush=True)


def check_archive(archive, output):
    expected = archive.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    assert sha256(archive) == expected, "Archive checksum mismatch"
    with zipfile.ZipFile(archive) as package:
        root_name = archive.stem
        info = json.loads(package.read(f"{root_name}/BUILD_INFO.json"))
        for name in package.namelist():
            relative = Path(name)
            assert not relative.is_absolute() and ".." not in relative.parts
            assert relative.parts[0] == root_name
            assert not any(part in {"__pycache__", "node_modules", ".runtime", ".env"} for part in relative.parts)
            assert relative.suffix.lower() not in {".db", ".sqlite", ".sqlite3", ".log", ".pyc"}
        actual = {name[len(root_name) + 1:] for name in package.namelist() if not name.endswith("/")}
        expected_members = {item["path"] for item in info["files"]} | {"BUILD_INFO.json", "使用说明.txt"}
        assert actual == expected_members
        for script in ("start.ps1", "stop.ps1"):
            assert package.read(f"{root_name}/scripts/{script}").startswith(b"\xef\xbb\xbf")
        package.extractall(output)
    root = output / archive.stem
    for item in info["files"]:
        target = root / item["path"]
        assert target.stat().st_size == item["bytes"] and sha256(target) == item["sha256"], item["path"]
    for directory in ("backend/data", "backend/uploads", "backend/exports"):
        assert not list((root / directory).iterdir()), f"Nonempty clean data directory: {directory}"
    print(f"PASS checksum, {len(info['files'])} member hashes, licenses, UTF-8 BOM, clean data directories", flush=True)
    return root


def request_json(path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:8000" + path, timeout=5) as response:
        return json.load(response)


def verify(archive, output):
    output.mkdir(parents=True, exist_ok=False)
    root = check_archive(archive, output)
    env = clean_environment()
    for launch in (1, 2):
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", 8000)) != 0, "Port 8000 is already in use; no process was stopped"
        out_path = output / f"launch-{launch}.stdout.log"
        err_path = output / f"launch-{launch}.stderr.log"
        start = time.monotonic()
        with out_path.open("wb") as out, err_path.open("wb") as err:
            # This is the same BAT entry a recipient double-clicks; hide only the QA host window.
            process = subprocess.Popen([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(root / "启动实验智评V2.bat")],
                cwd=root, env=env, stdout=out, stderr=err, stdin=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline = start + 180
                while True:
                    try:
                        health = request_json("/api/health")
                        break
                    except (OSError, ValueError):
                        if time.monotonic() > deadline or process.poll() is not None:
                            raise AssertionError("BAT did not start successfully; inspect isolated launch logs")
                        time.sleep(1)
                assert health["ok"]
                assert Path(health["database"]) == root / "backend/data/app.db"
                assert Path(health["docx_preview_converter"]["path"]).is_relative_to(root)
                assert request_json("/api/ai-providers")["data"] == []
                assert request_json("/api/courses")["data"] == []
                assert request_json("/api/grading-tasks")["data"] == []
                db = sqlite3.connect((root / "backend/data/app.db").as_uri() + "?mode=ro", uri=True)
                try:
                    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    for table in ("courses", "teaching_classes", "students", "submissions", "ai_provider_configs", "ai_scores", "teacher_scores", "scoring_jobs"):
                        assert db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0, table
                finally:
                    db.close()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open("http://127.0.0.1:8000", timeout=5) as response:
                    html = response.read().decode("utf-8")
                assert '<div id="app"></div>' in html
                for asset in re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html):
                    with opener.open("http://127.0.0.1:8000" + asset, timeout=5) as response:
                        assert response.status == 200 and response.read()
                print(f"PASS BAT launch {launch}: {time.monotonic() - start:.1f}s, empty database, local converter, frontend assets", flush=True)
                if launch == 1:
                    subprocess.run([str(root / "runtime/python/python.exe"), "-B", "-X", "utf8", str(Path(__file__).resolve()),
                        "--formats-root", str(root)], cwd=root, env=env, check=True, timeout=180)
                # Wait for the readiness/browser message, rather than stopping immediately at HTTP readiness.
                for _ in range(15):
                    if "系统已就绪" in out_path.read_text(encoding="utf-8", errors="replace"):
                        break
                    time.sleep(1)
                log = out_path.read_text(encoding="utf-8")
                assert "系统网址" in log and "系统已就绪" in log and "请不要关闭" in log
                assert "\x1b" not in log and "\ufffd" not in log
                assert not err_path.read_bytes(), "Launcher stderr was not empty"
            finally:
                stopped = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "scripts/stop.ps1")],
                    cwd=root, env=env, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                if process.stdin:
                    try:
                        process.communicate(input=b"\r\n", timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                assert stopped.returncode == 0, "Isolated server stop failed"
        time.sleep(1)
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", 8000)) != 0, "Test server did not stop"
        print(f"PASS launch {launch} Chinese output without ANSI codes and owned server shutdown", flush=True)
    result = {"archive": str(archive), "sha256": sha256(archive), "extracted_root": str(root),
              "result": "passed", "tested_at": datetime.now().astimezone().isoformat(timespec="seconds"),
              "scope": "Same Windows host, clean extraction, Chinese/spaced path, BAT twice, bundled runtime and converter; no real AI API"}
    (output / "verification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--formats-root", type=Path)
    arguments = parser.parse_args()
    if arguments.formats_root:
        formats(arguments.formats_root.resolve())
    else:
        assert arguments.archive and arguments.output
        verify(arguments.archive.resolve(), arguments.output.resolve())
