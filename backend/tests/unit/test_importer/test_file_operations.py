"""Exercise file movement through the real import and undo sessions."""

import shutil
from pathlib import Path

import pytest

from beets_flask.config import get_config
from beets_flask.database.models.states import SessionStateInDb
from beets_flask.importer.session import BootlegImportSession, UndoSession
from beets_flask.importer.states import SessionState


@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("delete_files", [False, True])
async def test_import_and_undo_files(tmp_path, move, delete_files, monkeypatch):
    config = get_config()
    original_sources = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    source = tmp_path / "inbox" / "album"
    source.mkdir(parents=True)
    track = source / "track.mp3"
    shutil.copyfile(Path(__file__).parents[2] / "data/audio/test.mp3", track)
    session = BootlegImportSession(
        SessionState(source),
        config_overlay={
            "directory": str(tmp_path / "library"),
            "library": str(tmp_path / "library.db"),
            "import": {"move": move, "copy": True, "write": False, "resume": False},
        },
    )
    try:
        await session.run_async()
        imported = Path(session.lib.items()[0].path.decode())
        assert imported.exists()
        assert track.exists() is not move
        if move and source.exists():
            source.rmdir()
        saved_state = SessionStateInDb.from_live_state(session.state).to_live_state(
            new_folder=False
        )
        await UndoSession(saved_state, delete_files=delete_files).run_async()
        assert track.exists()
        assert imported.exists() is not delete_files
        assert len(session.lib.items()) == 0
    finally:
        config.sources[:] = original_sources


async def test_import_never_reads_non_audio_metadata(tmp_path, monkeypatch):
    from beets.library import Item

    config = get_config()
    original_sources = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    source = tmp_path / "mixed"
    source.mkdir()
    sample = Path(__file__).parents[2] / "data/audio/test.mp3"
    for name in ["track.mp3", "video.mp4", "movie.mkv", "cover.jpg"]:
        shutil.copyfile(sample, source / name)
    original_read = Item.from_path
    reads = []

    def audio_only_read(path, *args, **kwargs):
        assert Path(path.decode()).suffix == ".mp3", (
            "Non-audio file reached the metadata reader"
        )
        reads.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Item, "from_path", audio_only_read)
    try:
        session = BootlegImportSession(
            SessionState(source),
            config_overlay={
                "directory": str(tmp_path / "library"),
                "library": str(tmp_path / "library.db"),
                "import": {
                    "move": True,
                    "copy": False,
                    "write": False,
                    "resume": False,
                },
            },
        )
        await session.run_async()
        assert len(reads) == 1
        assert len(session.lib.items()) == 1
        assert not (source / "track.mp3").exists()
        for name in ["video.mp4", "movie.mkv", "cover.jpg"]:
            assert (source / name).read_bytes() == sample.read_bytes()
    finally:
        config.sources[:] = original_sources


def run_monitored_import(source, destination):
    import asyncio

    from beets_flask.job_progress import update

    update(force=True, batch_files_total=2, batch_files_processed=0)
    session = BootlegImportSession(
        SessionState(Path(source)),
        config_overlay={
            "directory": destination,
            "library": destination + ".db",
            "import": {"move": True, "copy": False, "write": False, "resume": False},
        },
    )
    asyncio.run(session.run_async())


def test_real_queued_import_persists_live_file_counters(tmp_path, monkeypatch):
    from fakeredis import FakeStrictRedis
    from rq import Queue

    config = get_config()
    original_sources = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    source = tmp_path / "audio"
    source.mkdir()
    for name in ["one.mp3", "two.mp3"]:
        shutil.copyfile(
            Path(__file__).parents[2] / "data/audio/test.mp3", source / name
        )
    (source / "video.mp4").write_bytes(b"not audio")
    try:
        queue = Queue(connection=FakeStrictRedis(), is_async=False)
        job = queue.enqueue(
            run_monitored_import, str(source), str(tmp_path / "destination")
        )
        job.refresh()
        assert job.is_finished, job.exc_info
        progress = job.meta["progress"]
        assert progress["files_total"] == 2
        assert progress["files_scanned"] == 2
        assert progress["files_valid"] == 2
        assert progress["files_processed"] == 2
        assert progress["batch_files_processed"] == 2
        assert progress["batch_files_total"] == 2
        assert progress["operation"] == "move"
        assert progress["destination"].startswith(str(tmp_path / "destination"))
        assert (source / "video.mp4").read_bytes() == b"not audio"
    finally:
        config.sources[:] = original_sources


async def test_move_cleans_source_tree_and_repeated_import_is_harmless(
    tmp_path, monkeypatch, db_session
):
    config = get_config()
    original_sources = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    root = tmp_path / "inbox"
    source = root / "artist" / "album"
    (source / "empty" / "nested").mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).parents[2] / "data/audio/test.mp3", source / "track.mp3"
    )
    metadata = source / "@eaDir" / "track.mp3"
    metadata.mkdir(parents=True)
    (metadata / "SYNOINDEX_MEDIA_INFO").write_bytes(b"generated metadata")
    state = SessionState(source)
    state.exc = {"type": "RuntimeError", "message": "Old failed attempt"}
    session = BootlegImportSession(
        state,
        config_overlay={
            "directory": str(tmp_path / "library"),
            "library": str(tmp_path / "library.db"),
            "gui": {"inbox": {"folders": {"test": {"path": str(root)}}}},
            "import": {"move": True, "copy": False, "write": False, "resume": False},
        },
    )
    try:
        await session.run_async()
        assert state.exc is None
        assert root.is_dir()
        assert not (root / "artist").exists()
        imported = Path(session.lib.items()[0].path.decode())
        assert imported.is_file()
        state.exc = {
            "type": "UserError",
            "message": "Cannot redo imports. Try undo and/or retag!",
        }
        await session.run_async()
        assert state.exc is None
        assert len(session.lib.items()) == 1
        assert imported.is_file()
        db_session.add(SessionStateInDb.from_live_state(state))
        db_session.flush()
        from beets_flask.invoker.enqueue import _get_live_state_by_folder

        restored = _get_live_state_by_folder(state.folder_hash, str(source), db_session)
        await BootlegImportSession(restored).run_async()
        assert restored.exc is None
        assert imported.is_file()
        assert len(session.lib.items()) == 1
        db_session.rollback()
    finally:
        config.sources[:] = original_sources
