import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from src.memory.sqlite_recipe_store import columns, connect, encode, initialize, verify


def migrate(source: Path):
    source = source.resolve()
    target = source.with_suffix(".sqlite3")
    if target.exists():
        raise FileExistsError(target)
    original = source.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    recipes = json.loads(original)
    if not isinstance(recipes, list):
        raise ValueError("Invalid recipe store")
    for recipe in recipes:
        columns(recipe)
        if not isinstance(recipe.get("code_template"), str):
            raise ValueError("Invalid recipe code_template")
        if json.loads(encode(recipe)) != recipe:
            raise ValueError("Recipe JSON roundtrip failed")
    backup_dir = source.parent / ".backup"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"{source.stem}.{digest}.json"
    if not backup.exists():
        with tempfile.NamedTemporaryFile(dir=backup_dir, delete=False) as handle:
            temporary_backup = Path(handle.name)
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_backup, backup)
    if hashlib.sha256(backup.read_bytes()).hexdigest() != digest:
        raise ValueError("Backup mismatch")
    temp_dir = Path(tempfile.mkdtemp(dir=source.parent, prefix=".recipe-migration-"))
    database = temp_dir / target.name
    try:
        conn = connect(database)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            initialize(conn)
            for recipe in recipes:
                key_type, key_signature = columns(recipe)
                conn.execute("INSERT INTO recipes(payload, key_type, key_signature) VALUES(?, ?, ?)", (encode(recipe), key_type, key_signature))
            conn.execute("INSERT INTO schema_meta VALUES('source_sha256', ?)", (digest,))
            conn.commit()
            verify(conn, recipes)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode=DELETE")
        finally:
            conn.close()
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError("Source changed during migration")
        if target.exists():
            raise FileExistsError(target)
        os.replace(database, target)
        conn = connect(target)
        try:
            verify(conn, recipes)
        finally:
            conn.close()
        return len(recipes), digest
    finally:
        shutil.rmtree(temp_dir)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    count, digest = migrate(args.source)
    print(f"Validated {count} recipes; source SHA-256 {digest}")


if __name__ == "__main__":
    main()
