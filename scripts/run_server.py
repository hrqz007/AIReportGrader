from __future__ import annotations

import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
URL = "http://127.0.0.1:8000"
HEALTH_URL = f"{URL}/api/health"
LOG_DIR = ROOT / ".runtime"
SERVER_LOG = LOG_DIR / "server.log"
CONSOLE_OUT = sys.stdout


def open_browser_later() -> None:
    for _ in range(90):
        time.sleep(1)
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=2) as response:
                if 200 <= response.status < 500:
                    print("系统已就绪，正在尝试打开默认浏览器。", file=CONSOLE_OUT, flush=True)
                    webbrowser.open(URL, new=2)
                    return
        except (OSError, urllib.error.URLError):
            continue
    print("系统启动时间较长。如浏览器没有自动打开，请手动复制系统网址访问。", file=CONSOLE_OUT, flush=True)


def main() -> None:
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))

    os.environ.setdefault("NO_COLOR", "1")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("TERM", "dumb")
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    if os.environ.get("AIGRADER_STARTER_PRINTED") != "1":
        print("", flush=True)
        print("系统网址：", URL, flush=True)
        print("如果浏览器没有自动打开，请复制上面的系统网址到浏览器访问。", flush=True)
        print("请不要关闭当前命令行窗口；关闭后系统会停止运行。", flush=True)
        print(f"详细运行日志：{SERVER_LOG}", flush=True)
        print("", flush=True)

    threading.Thread(target=open_browser_later, daemon=True).start()
    with SERVER_LOG.open("a", encoding="utf-8") as log_file:
        log_file.write("\n\n=== server started ===\n")
        log_file.flush()
        sys.stdout = log_file
        sys.stderr = log_file
        uvicorn.run(
            "app.main:app",
            host="127.0.0.1",
            port=8000,
            log_level="warning",
            access_log=False,
            use_colors=False,
        )


if __name__ == "__main__":
    main()
