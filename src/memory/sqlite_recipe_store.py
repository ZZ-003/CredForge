import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional


# 把字段列表规范化成稳定的 JSON 字符串，作为数据库索引键。
def signature(keys):
    if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
        raise ValueError("Invalid recipe key_keys")
    return json.dumps(sorted(set(keys)), ensure_ascii=False, separators=(",", ":"))


# 从配方正文中提取查询所需的两列
def columns(recipe):
    if not isinstance(recipe, dict) or not isinstance(recipe.get("key_type"), str):
        raise ValueError("Invalid recipe key_type")
    return recipe["key_type"], signature(recipe.get("key_keys"))

# 字典转 JSON
def encode(recipe):
    return json.dumps(recipe, ensure_ascii=False, default=str)

# 建表和索引
def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS recipes(seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL, key_type TEXT, key_signature TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recipes_match ON recipes(key_type, key_signature, seq)")
    conn.execute("CREATE TABLE IF NOT EXISTS schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO schema_meta VALUES('data_generation', '0')")
    conn.execute("PRAGMA user_version=1")

# 创建数据库连接
def connect(path):
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn

# 读取全部配方
def rows(conn):
    return [json.loads(row[0]) for row in conn.execute("SELECT payload FROM recipes ORDER BY seq")]


def verify(conn, expected):
    # integrity_check 检查 SQLite 文件内部结构；下面再检查业务数据逐条一致。
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("SQLite integrity check failed")
    actual = list(conn.execute("SELECT payload, key_type, key_signature FROM recipes ORDER BY seq"))
    if len(actual) != len(expected):
        raise ValueError("Recipe count mismatch")
    for index, ((payload, key_type, key_signature), recipe) in enumerate(zip(actual, expected)):
        if json.loads(payload) != recipe or (key_type, key_signature) != columns(recipe):
            raise ValueError(f"Recipe mismatch at index {index}")

# 跨进程文件锁用于协调不同进程
@contextmanager
def process_lock(path):
    lock_path = path.with_suffix(".mirror.lock")
    with open(lock_path, "a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            # Windows 的字节范围锁必须锁定至少一个实际字节。
            import msvcrt
            if handle.read(1) == b"":
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            # POSIX 使用 flock 对整个锁文件加排他锁。
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class SqliteRecipeStore:
    _guards = {}
    _guard_lock = threading.Lock()

    def __init__(self, store_path):
        self.store_path = Path(store_path)
        self.db_path = self.store_path.with_suffix(".sqlite3")
        self.logger = logging.getLogger("RecipeStore")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.db_path.is_file():  # 首次使用时自动导入旧 JSON。局部导入避免 migrate_recipes
            with process_lock(self.db_path):
                if not self.db_path.is_file():
                    if self.store_path.is_file():
                        from src.memory.migrate_recipes import migrate
                        migrate(self.store_path)
                    else:
                        conn = connect(self.db_path)
                        try:
                            initialize(conn)
                            conn.commit()
                        finally:
                            conn.close()
        
        with self._guard_lock:
            # 使用重入锁是为了防止同一线程下的嵌套操作
            self.guard = self._guards.setdefault(str(self.db_path.resolve()), threading.RLock())

        conn = connect(self.db_path)
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Unsupported recipe schema")
        finally:
            conn.close()

    @contextmanager
    def _connection(self, writing=False):
        with self.guard:
            with process_lock(self.db_path):
                conn = connect(self.db_path)
                try:
                    if writing:
                        conn.execute("BEGIN IMMEDIATE")

                    yield conn
                    if writing:
                        if conn.total_changes:
                            # data_generation 标记每次真正发生的数据变更。
                            conn.execute("UPDATE schema_meta SET value=CAST(value AS INTEGER)+1 WHERE key='data_generation'")
                            conn.commit()
                        else:
                            conn.rollback()
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                finally:
                    conn.close()

    def _first(self, conn, key_type, key_keys):
        # 复合索引按类型和规范化字段集合定位，再以 seq 取原列表中的首条。
        return conn.execute("SELECT seq, payload, key_type, key_signature FROM recipes WHERE key_type=? AND key_signature=? ORDER BY seq LIMIT 1", (key_type, signature(key_keys))).fetchone()

    def _decoded(self, row):
        if row is None:
            return None
        recipe = json.loads(row[1])
        # 检查索引列与配方正文仍一致，避免损坏/人工修改造成错误命中。
        if (row[2], row[3]) != columns(recipe):
            raise ValueError("Recipe index mismatch")
        return recipe

    def list_recipes(self) -> List[Dict]:
        with self._connection() as conn:
            return rows(conn)

    def _insert(self, conn, recipe):
        key_type, key_signature = columns(recipe)
        conn.execute("INSERT INTO recipes(payload, key_type, key_signature) VALUES(?, ?, ?)", (encode(recipe), key_type, key_signature))

    def append_manual(self, recipe: Dict) -> int:
        with self._connection(True) as conn:
            # API 的旧 id 是当前列表下标，因此返回插入前的条目总数。
            index = conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]
            self._insert(conn, recipe)
            return index

    def delete_at(self, index: int) -> bool:
        if index < 0:
            return False
        with self._connection(True) as conn:
            # SQLite 主键是稳定序号；按当前排序 OFFSET 找到旧 API 指定的列表位置。
            row = conn.execute("SELECT seq FROM recipes ORDER BY seq LIMIT 1 OFFSET ?", (index,)).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM recipes WHERE seq=?", (row[0],))
            return True

    # 只查询、不改变数据
    def search_no_count(self, key_type: str, key_keys: List[str]) -> Optional[Dict]:
        with self._connection() as conn:
            return self._decoded(self._first(conn, key_type, key_keys))

    # 在事务里查询并递增 hit_count
    def search(self, key_type: str, key_keys: List[str]) -> Optional[Dict]:
        with self._connection(True) as conn:
            row = self._first(conn, key_type, key_keys)
            recipe = self._decoded(row)
            if recipe is None:
                return None
            # 查找和计数更新处于同一写事务，避免并发命中时覆盖彼此的计数。
            recipe["hit_count"] = recipe.get("hit_count", 0) + 1
            conn.execute("UPDATE recipes SET payload=? WHERE seq=?", (encode(recipe), row[0]))
            return recipe

    def add_recipe(self, key_type: str, key_keys: List[str], code_template: str, commands: List[str] | None = None, template_variables: List[str] | None = None, original_code: str | None = None, metadata: Dict | None = None):
        with self._connection(True) as conn:
            # 去重检查
            if self._decoded(self._first(conn, key_type, key_keys)) is not None:
                return False
            recipe = {"key_type": key_type, "key_keys": key_keys, "code_template": code_template, "original_code": original_code, "template_variables": template_variables or [], "commands": commands or [], "description": f"Method to verify {key_type} with keys {key_keys}", "hit_count": 0, "success_count": 1}
            if metadata:
                recipe.update(metadata)
            self._insert(conn, recipe)
            return True

    def _increment(self, key_type, key_keys, field, default):
        # success_count 和 hit_count 共用相同的事务化更新逻辑。
        with self._connection(True) as conn:
            row = self._first(conn, key_type, key_keys)
            recipe = self._decoded(row)
            if recipe is None:
                return False
            recipe[field] = recipe.get(field, default) + 1
            conn.execute("UPDATE recipes SET payload=? WHERE seq=?", (encode(recipe), row[0]))
            return True

    def increment_success_count(self, key_type: str, key_keys: List[str]) -> bool:
        return self._increment(key_type, key_keys, "success_count", 1)

    def increment_hit_count(self, key_type: str, key_keys: List[str]) -> bool:
        return self._increment(key_type, key_keys, "hit_count", 0)
