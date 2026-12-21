"""Build a clean portable ZIP from an explicit distribution allowlist."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".git", "node_modules"}
ROOT_FILES = {
    "backend/requirements.txt": "backend/requirements.txt",
    "scripts/start.ps1": "scripts/start.ps1",
    "scripts/stop.ps1": "scripts/stop.ps1",
    "scripts/run_server.py": "scripts/run_server.py",
    "启动实验智评V2.bat": "启动实验智评V2.bat",
    "关闭实验智评V2.bat": "关闭实验智评V2.bat",
    "LICENSE": "LICENSE",
    "docs/便携版使用说明.md": "README.md",
}
TREES = ("backend/app", "frontend/dist", "runtime/python", "runtime/libreoffice")
REQUIRED = (
    "backend/app/main.py", "frontend/dist/index.html", "runtime/python/python.exe",
    "runtime/python/python311._pth", "runtime/python/LICENSE.txt",
    "runtime/libreoffice/program/soffice.exe", "runtime/libreoffice/license.txt",
)


def ignored(relative: Path) -> bool:
    return bool(set(relative.parts) & CACHE_DIRS) or relative.suffix.lower() in {".pyc", ".pyo", ".log"}


def collect_files(root: Path) -> dict[str, Path]:
    root = root.resolve()
    for name in (*REQUIRED, *ROOT_FILES):
        if not (root / name).is_file():
            raise ValueError(f"Missing required distribution file: {name}")
    files = {target: root / source for source, target in ROOT_FILES.items()}
    for tree in TREES:
        base = root / tree
        for path in base.rglob("*"):
            relative = path.relative_to(root)
            if path.is_symlink() or path.resolve() != path.absolute():
                raise ValueError(f"Linked runtime files are not portable: {relative}")
            if path.is_file() and not ignored(relative):
                files[relative.as_posix()] = path
    for name, source in files.items():
        if not source.resolve().is_relative_to(root):
            raise ValueError(f"Distribution source escaped project: {name}")
        if source.name.lower().startswith(".env") or source.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            raise ValueError(f"Unexpected configuration/database in distribution: {name}")
        if name.startswith(("backend/app/", "frontend/dist/", "scripts/")) and source.suffix.lower() in {".py", ".js", ".json", ".ps1", ".html"}:
            content = source.read_text(encoding="utf-8-sig")
            # Report only filenames, never the matched credential value.
            if re.search(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b", content):
                raise ValueError(f"Possible embedded credential; inspect before distribution: {name}")
    return dict(sorted(files.items()))


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(root: Path = ROOT) -> Path:
    files = collect_files(root)
    now = datetime.now().astimezone()
    build_id = now.strftime("%Y%m%d_%H%M%S")
    name = f"AIGRADER_V2_PORTABLE_{build_id}"
    output = root / "release"
    output.mkdir(exist_ok=True)
    archive = output / f"{name}.zip"
    if archive.exists():
        raise FileExistsError("A release with this timestamp already exists; nothing was overwritten.")
    manifest = []
    total = sum(path.stat().st_size for path in files.values())
    print(f"Packaging {len(files)} files ({total / 1024**3:.2f} GiB before compression)", flush=True)
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as package:
        for index, (relative, source) in enumerate(files.items(), 1):
            if source.suffix.lower() == ".ps1":
                # Windows PowerShell 5.1 needs a BOM for UTF-8 Chinese messages.
                data = source.read_text(encoding="utf-8-sig").encode("utf-8-sig")
                package.writestr(f"{name}/{relative}", data)
                size, sha256 = len(data), hashlib.sha256(data).hexdigest()
            else:
                package.write(source, f"{name}/{relative}")
                size, sha256 = source.stat().st_size, digest_file(source)
            manifest.append({"path": relative, "bytes": size, "sha256": sha256})
            if index % 2500 == 0:
                print(f"Packed {index}/{len(files)}", flush=True)
        for directory in ("backend/data", "backend/uploads", "backend/exports"):
            package.mkdir(f"{name}/{directory}/")
        info = {
            "application": "实验智评 V2", "build_id": build_id, "built_at": now.isoformat(timespec="seconds"),
            "platform": "Windows x64", "distribution": "clean-portable-local-build",
            "contains_teaching_data": False, "contains_ai_config": False,
            "bundled_runtimes": ["Python", "LibreOffice"], "files": manifest,
            "note": "本地构建编号，不代表已创建同名 GitHub 发布标签。",
        }
        package.writestr(f"{name}/BUILD_INFO.json", json.dumps(info, ensure_ascii=False, indent=2).encode("utf-8"))
        usage = (root / "docs/便携版使用说明.md").read_text(encoding="utf-8-sig")
        package.writestr(f"{name}/使用说明.txt", usage.encode("utf-8-sig"))
    print("Verifying ZIP CRC ...", flush=True)
    with zipfile.ZipFile(archive) as package:
        invalid = package.testzip()
        if invalid:
            raise RuntimeError(f"Corrupt ZIP member: {invalid}")
    sha256 = digest_file(archive)
    archive.with_suffix(".zip.sha256").write_text(f"{sha256}  {archive.name}\n", encoding="ascii")
    print(json.dumps({"archive": str(archive), "bytes": archive.stat().st_size,
                      "sha256": sha256, "file_count": len(files)}, ensure_ascii=False), flush=True)
    return archive


if __name__ == "__main__":
    try:
        build()
    except Exception as exc:
        print(f"Package build failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
