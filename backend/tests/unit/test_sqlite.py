"""Readers must remain usable while the import worker writes the library."""

import sqlite3
from contextlib import closing

from beets.library import Library

from beets_flask.sqlite import enable_wal


def test_beets_library_opens_during_write(tmp_path):
    path = tmp_path / "library.db"
    enable_wal(path)
    library = Library(str(path))
    library._close()
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET title = 'uncommitted'")
        reader = Library(str(path))
        try:
            assert list(reader.items()) == []
        finally:
            reader._close()
            writer.rollback()


def test_gui_database_readers_do_not_block_on_writer(tmp_path, monkeypatch):
    from beets_flask.database import setup

    monkeypatch.setattr(setup, "engine", None)
    monkeypatch.setattr(setup, "session_factory", None, raising=False)
    monkeypatch.setattr(
        setup,
        "get_flask_config",
        lambda: {"DATABASE_URI": f"sqlite:///{tmp_path / 'gui.db'}"},
    )
    setup.__setup_factory()
    engine = setup.engine
    try:
        with engine.begin() as connection:
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000
            connection.exec_driver_sql("CREATE TABLE probe (value INTEGER)")
            connection.exec_driver_sql("INSERT INTO probe VALUES (1)")
        with engine.connect() as writer, engine.connect() as reader:
            writer.exec_driver_sql("BEGIN EXCLUSIVE")
            writer.exec_driver_sql("UPDATE probe SET value = 2")
            assert reader.exec_driver_sql("SELECT value FROM probe").scalar() == 1
            writer.rollback()
    finally:
        setup.session_factory.remove()
        engine.dispose()
