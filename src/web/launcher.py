import os
import shutil
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn


def app_root() -> Path:
    configured = os.getenv("CREDPROBE_APP_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", app_root())).resolve()


def copy_tree_if_missing(source: Path, destination: Path) -> None:
    if destination.exists() or not source.exists():
        return
    shutil.copytree(source, destination)


def bootstrap_runtime_files(root: Path) -> None:
    resources = resource_root()
    copy_tree_if_missing(resources / "config", root / "config")
    copy_tree_if_missing(resources / "runtime_build", root / "runtime_build")
    (root / "memory").mkdir(parents=True, exist_ok=True)
    (root / "web_data").mkdir(parents=True, exist_ok=True)
    memory_file = root / "memory" / "memory_store.json"
    if not memory_file.exists():
        memory_file.write_text("[]\n", encoding="utf-8")


def open_browser_later(url: str) -> None:
    time.sleep(1.2)
    webbrowser.open(url)


def main() -> None:
    root = app_root()
    os.environ.setdefault("CREDPROBE_APP_ROOT", str(root))
    bootstrap_runtime_files(root)

    host = os.getenv("CREDPROBE_WEB_HOST", "127.0.0.1")
    port = int(os.getenv("CREDPROBE_WEB_PORT", "8000"))
    url = f"http://{host}:{port}"
    if os.getenv("CREDPROBE_OPEN_BROWSER", "1") != "0":
        threading.Thread(target=open_browser_later, args=(url,), daemon=True).start()

    from src.web.app import app

    print(f"CredForge is running at {url}")
    print(f"Runtime data directory: {root}")
    uvicorn.run(app, host=host, port=port, log_level=os.getenv("CREDPROBE_LOG_LEVEL", "info"))


if __name__ == "__main__":
    main()
