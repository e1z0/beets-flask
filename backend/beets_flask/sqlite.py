"""SQLite settings for concurrent library readers and import writers."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

SQLITE_BUSY_TIMEOUT = 30


def enable_wal(path: str | bytes | Path) -> None:
    """Enable persistent WAL mode before starting database worker processes."""
    filename = os.fsdecode(path)
    if filename == ":memory:":
        return
    Path(filename).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(filename, timeout=SQLITE_BUSY_TIMEOUT)) as connection:
        mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if mode.lower() != "wal":
            raise RuntimeError(
                f"Could not enable SQLite WAL mode for {filename}: {mode}"
            )
