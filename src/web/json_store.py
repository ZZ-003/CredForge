import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable


_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}  # 文件路径 → 锁对象 的登记表


def lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _locks_guard:  # 文件路径相同，所以 key 相同，但 threading.RLock() 每调用一次都会创建一个新的锁对象，所以这段仍需上锁处理，返回重写锁后立即解锁
        return _locks.setdefault(key, threading.RLock())


def read_json(path: Path, default: Any = None) -> Any:
    with lock_for(path):                # 同一个线程可以重复取得自己的 RLock，如果这里换成普通 Lock ，就会等自己释放锁，造成死锁
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    with lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
                name = handle.name
                json.dump(data, handle, ensure_ascii=False, indent=2, default=str)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)


def update_json(path: Path, transform: Callable[[Any], Any], default: Any = None) -> Any:
    with lock_for(path):
        data = read_json(path, default)
        updated = transform(data)
        write_json(path, updated)
        return updated


def update_job(path: Path, changes: dict[str, Any], allowed: set[str] | None = None) -> dict[str, Any]:
    with lock_for(path):
        job = read_json(path)
        if not isinstance(job, dict):
            raise FileNotFoundError(path)
        if allowed is not None and job.get("status") not in allowed:
            return job
        if job.get("status") in {"completed", "failed"}:
            return job
        job.update(changes)
        write_json(path, job)
        return job
