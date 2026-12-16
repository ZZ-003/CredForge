import logging
import os
import queue
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.web.json_store import read_json, update_job


class QueueFullError(Exception):
    """等待队列没有足够名额时抛出，由 Web 接口转换为 HTTP 429"""
    pass


class AuditScheduler:
    """单进程审计调度器: JSON 保存任务状态，内存队列只保存 job_id"""
    def __init__(self, audit_dir: Path, lock_path: Path, concurrency: int, capacity: int, run_file: Callable[[str], None], run_repository: Callable[[str], None], memory_clear_on_start: bool = False):
        self.audit_dir = audit_dir
        self.lock_path = lock_path
        self.concurrency = concurrency
        self.capacity = capacity
        self.run_file = run_file
        self.run_repository = run_repository
        self.memory_clear_on_start = memory_clear_on_start
        self.queue: queue.Queue[str] = queue.Queue(maxsize=capacity)
        # 保护容量预留、任务发布和领取的交接；它只作用于当前 Python 进程。
        self.lock = threading.RLock()
        self.stopping = threading.Event()  # 创建一个“是否正在停止”的信号；set() 后表示要停
        self.started = False
        self.workers: list[threading.Thread] = [] # 保存创建出来的工作线程对象
        self.lock_file = None
        self.reserved = 0  # 已被提交请求预订、尚未正式入队的名额数
        self.active_ids: set[str] = set()  # 已被工作线程领取的 job_id 集合
        self._reservation_stack = threading.local() # 每个提交线程自己记录“我还预留了几个”
        self._published = threading.local() # 每个提交线程自己记录“我已发布了几个”

    def _acquire_instance(self) -> None:
        """锁住数据目录，防止两个服务进程同时恢复或执行同一批任务。"""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_file = self.lock_path.open("a+b")
        try:
            if self.lock_path.stat().st_size == 0:
                self.lock_file.write(b"0")
                self.lock_file.flush()
            self.lock_file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as exc:
            self.lock_file.close()
            self.lock_file = None
            raise RuntimeError("Another CredForge server already owns this data directory") from exc

    def _release_instance(self) -> None:
        """正常关闭时释放进程级文件锁。"""
        if self.lock_file is None:
            return
        try:
            self.lock_file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            self.lock_file.close()
            self.lock_file = None

    def start(self) -> None:
        """先从磁盘恢复任务，再启动固定数量的工作线程"""
        self._acquire_instance()
        try:
            if self.memory_clear_on_start:
                raise RuntimeError("Disable clear_memory_on_start before starting the audit worker pool")
            jobs = []
            for path in self.audit_dir.glob("*.json"):
                # 磁盘 JSON 是持久记录；重启后内存队列本身已经消失。
                job = read_json(path)
                if not isinstance(job, dict) or job.get("id") != path.stem:
                    raise ValueError(f"Invalid audit job: {path}")
                if job.get("status") == "queued":
                    jobs.append(job)
                elif job.get("status") == "running":
                    # 中途断开的任务不自动重跑，避免重复进行外部验证。
                    update_job(path, {"status": "failed", "finished_at": datetime.now().isoformat(timespec="seconds"), "error": "服务中断，任务未完成", "phase": None}, {"running"})
            
            if len(jobs) > self.capacity:
                raise RuntimeError("Queued audits exceed configured max_queued_audits")
            
            for job in sorted(jobs, key=lambda item: (item.get("created_at") or "", item["id"])):
                self.queue.put_nowait(job["id"])  # 只把 ID 重新放入队列；执行时再按 ID 读取完整任务
            self.reserved = 0
            for index in range(self.concurrency):
                worker = threading.Thread(target=self._work, name=f"audit-worker-{index}", daemon=True)
                worker.start()
                self.workers.append(worker)
            self.started = True
        except Exception:
            self._release_instance()
            raise

    @contextmanager
    def reservation(self, amount: int):
        """提前预留待入队名额；退出 with 时返还未发布的部分"""
        with self.lock:  # 表示同一时刻只允许一个线程执行这段容量计算
            waiting = self.queue.qsize() - sum(1 for job_id in self.queue.queue if job_id in self.active_ids)
            # 判断服务是否正在关闭，以及 已在等待的任务数 + 已被别人预留但尚未入队的名额 + 本次申请数 是否大于容量
            if self.stopping.is_set() or waiting + self.reserved + amount > self.capacity:
                raise QueueFullError("审计等待队列已满")
            self.reserved += amount
            # 线程局部的栈允许同一线程嵌套使用 reservation。
            stack = getattr(self._reservation_stack, "amounts", [])
            stack.append(amount)
            self._reservation_stack.amounts = stack
            published = getattr(self._published, "counts", [])
            published.append(0)
            self._published.counts = published
        try:
            yield
        finally:
            with self.lock:
                stack = getattr(self._reservation_stack, "amounts", [])
                if stack:
                    remaining = stack.pop()
                    self._reservation_stack.amounts = stack
                    published = getattr(self._published, "counts", [])
                    if published:
                        published.pop()
                    self._published.counts = published
                    self.reserved = max(0, self.reserved - remaining)

    def publish(self, ids: list[str]) -> None:
        """将已落盘的 job_id 整批发布到内存队列"""
        with self.lock:
            waiting = self.queue.qsize() - sum(1 for job_id in self.queue.queue if job_id in self.active_ids)
            if self.stopping.is_set() or waiting + len(ids) > self.capacity:
                raise RuntimeError("Audit queue reservation is no longer valid")
            self.queue.mutex.acquire()
            try:
                stack = getattr(self._reservation_stack, "amounts", [])
                published = getattr(self._published, "counts", [])
                if not stack or len(ids) > stack[-1]:
                    raise RuntimeError("Audit queue reservation is no longer valid")
                # 直接操作 Queue 内部结构，让一个批次一次性可见；必须同步维护计数并通知等待者。
                self.queue.queue.extend(ids)
                self.queue.unfinished_tasks += len(ids)
                self.queue.not_empty.notify_all()

                stack[-1] -= len(ids)
                published[-1] += len(ids)
                self.reserved -= len(ids)
                
                self._reservation_stack.amounts = stack
                self._published.counts = published
            finally:
                self.queue.mutex.release()

    def _work(self) -> None:
        """工作线程循环领取队列中的 job_id, 按任务类型调用对应的审计函数"""
        while not self.stopping.is_set():  # 一直循环，一直处理队列中的 job_id
            with self.lock:
                try:
                    job_id = self.queue.get_nowait()
                    self.active_ids.add(job_id)
                    active = True
                except queue.Empty:
                    active = False

            if not active:
                self.stopping.wait(0.1) # 队列为空时短暂等待；停止信号到来时可提前醒来。
                continue

            try:
                job = read_json(self.audit_dir / f"{job_id}.json")
                if not job or job.get("status") != "queued":
                    continue
                if job.get("kind") == "repository":
                    self.run_repository(job_id)
                else:
                    self.run_file(job_id)
            except Exception:
                logging.getLogger("AuditScheduler").exception("Audit worker failed for job %s", job_id)
                try:
                    update_job(self.audit_dir / f"{job_id}.json", {"status": "failed", "error": "审计工作线程异常", "finished_at": datetime.now().isoformat(timespec="seconds")}, {"queued", "running"})
                except Exception:
                    logging.getLogger("AuditScheduler").exception("Could not mark job failed: %s", job_id)
            finally:
                if active:
                    with self.lock:
                        self.active_ids.discard(job_id)
                self.queue.task_done()

    def close(self) -> None:
        """停收任务、清空内存待办并等待正在执行的线程结束"""
        self.stopping.set()
        queued_ids = self.queued_ids()
        with self.queue.mutex:
            self.queue.queue.clear()
            self.queue.unfinished_tasks = max(0, self.queue.unfinished_tasks - len(queued_ids))
            self.queue.all_tasks_done.notify_all()
            self.queue.not_full.notify_all()
        for worker in self.workers:
            worker.join()
        self._release_instance()

    def queued_ids(self) -> list[str]:
        """在队列自身的锁内复制当前待领取的 job_id"""
        with self.queue.mutex:
            return list(self.queue.queue)
