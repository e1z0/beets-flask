"""Automatic import must move weak/unmatched audio without inventing metadata."""

import shutil
from pathlib import Path

import pytest
from beets import autotag, importer
from beets.library import Item

from beets_flask.config import get_config
from beets_flask.importer.progress import Progress
from beets_flask.importer.session import AutoImportSession, PreviewSession
from beets_flask.importer.states import SessionState
from beets_flask.server.exceptions import (
    NoCandidatesFoundException,
    NotImportedException,
)
from tests.unit.test_importer.test_states import get_album_match


def tagged_file(path, album="Original Album", title="Original Title"):
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).parents[2] / "data/audio/test.mp3", path)
    item = Item.from_path(str(path))
    item.artist = item.albumartist = "Original Artist"
    item.album = album
    item.title = title
    item.write()
    return Item.from_path(str(path))


@pytest.mark.parametrize("score", [0.14, 0.15, 0.16, 0.8, None])
@pytest.mark.parametrize("fallback", ["asis", "skip"])
async def test_auto_import_matching_and_existing_tag_fallback(
    tmp_path, monkeypatch, score, fallback
):
    config = get_config()
    original = list(config.sources)
    called = []

    def enrichment(session, task):
        called.append(True)

    from beets.plugins import BeetsPlugin

    plugin = BeetsPlugin("test_enrichment")
    plugin.early_import_stages = [enrichment]
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [plugin])
    source = tmp_path / "inbox" / "album"
    track = source / "track.mp3"
    item = tagged_file(track)
    task = importer.ImportTask(str(source).encode(), [str(source).encode()], [item])
    if score is not None:
        match = get_album_match(
            [
                autotag.TrackInfo(
                    title="Recognized Title", artist="Recognized Artist", index=1
                )
            ],
            [item],
            artist="Recognized Artist",
            album="Recognized Album",
            album_id="release-id",
        )
        match.distance.add("album", score)
        task.candidates = [match]
    state = SessionState(source)
    state.upsert_task(task).set_progress(Progress.PREVIEW_COMPLETED)
    overlay = {
        "directory": str(tmp_path / "library"),
        "library": str(tmp_path / "library.db"),
        "gui": {"inbox": {"folders": {"music": {"path": str(tmp_path / "inbox")}}}},
        "import": {
            "move": True,
            "copy": False,
            "write": True,
            "resume": False,
            "quiet_fallback": fallback,
            "duplicate_action": "keep",
        },
    }
    try:
        session = AutoImportSession(
            state, config_overlay=overlay, import_threshold=0.15
        )
        accepted = score is not None and score <= 0.15
        if not accepted and fallback == "skip":
            with pytest.raises(
                NoCandidatesFoundException if score is None else NotImportedException
            ):
                await session.run_async()
            assert track.is_file()
            assert len(session.lib.items()) == 0
            return
        await session.run_async()
        imported = list(session.lib.items())
        assert len(imported) == 1
        assert not track.exists()
        assert not source.exists()
        assert imported[0].title == (
            "Recognized Title" if accepted else "Original Title"
        )
        assert imported[0].album == (
            "Recognized Album" if accepted else "Original Album"
        )
        read_back = Item.from_path(imported[0].path)
        assert read_back.title == imported[0].title
        assert state.exc is None
        assert bool(called) is accepted
    finally:
        config.sources[:] = original


async def test_unavailable_preview_groups_existing_albums_and_keeps_duplicates(
    tmp_path, monkeypatch
):
    config = get_config()
    original = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    overlay = {
        "directory": str(tmp_path / "library"),
        "library": str(tmp_path / "library.db"),
        "import": {
            "move": True,
            "copy": False,
            "write": True,
            "resume": False,
            "quiet_fallback": "asis",
            "duplicate_action": "keep",
        },
    }
    try:
        # No preview state, two different albums in one folder.
        source = tmp_path / "mixed"
        tagged_file(source / "one.mp3", album="Album One")
        tagged_file(source / "two.mp3", album="Album Two")
        session = AutoImportSession(
            SessionState(source), config_overlay=overlay, import_threshold=0.15
        )
        await session.run_async()
        assert len(session.lib.albums()) == 2
        assert len(session.lib.items()) == 2
        original_paths = {item.path for item in session.lib.items()}
        # A duplicate recording must not delete the existing album.
        duplicate = tmp_path / "duplicate"
        tagged_file(duplicate / "one.mp3", album="Album One")
        await AutoImportSession(
            SessionState(duplicate), config_overlay=overlay, import_threshold=0.15
        ).run_async()
        items = list(session.lib.items())
        assert len(items) == 3
        assert len({item.path for item in items}) == 3
        assert all(Path(path.decode()).is_file() for path in original_paths)
        assert not (duplicate / "one.mp3").exists()
    finally:
        config.sources[:] = original


async def test_preview_no_candidates_does_not_abort_remaining_albums(
    tmp_path, monkeypatch
):
    config = get_config()
    original = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    monkeypatch.setattr(
        importer.ImportTask, "lookup_candidates", lambda self, ids: None
    )
    source = tmp_path / "mixed"
    tagged_file(source / "one.mp3", album="Album One")
    tagged_file(source / "two.mp3", album="Album Two")
    try:
        session = PreviewSession(
            SessionState(source),
            config_overlay={
                "directory": str(tmp_path / "library"),
                "library": str(tmp_path / "library.db"),
                "import": {
                    "quiet_fallback": "asis",
                    "group_albums": True,
                    "autotag": True,
                },
            },
        )
        await session.run_async()
        assert len(session.state.tasks) == 2
        assert session.state.progress == Progress.PREVIEW_COMPLETED
        assert session.state.exc is None
    finally:
        config.sources[:] = original


async def test_strong_partial_match_keeps_all_source_tracks(tmp_path, monkeypatch):
    config = get_config()
    original = list(config.sources)
    monkeypatch.setattr("beets.plugins.find_plugins", lambda: [])
    source = tmp_path / "source"
    one = tagged_file(source / "one.mp3", title="Original One")
    two = tagged_file(source / "two.mp3", title="Original Two")
    task = importer.ImportTask(str(source).encode(), [str(source).encode()], [one, two])
    match = get_album_match(
        [autotag.TrackInfo(title="Wrong Partial Match", index=1)],
        [one],
        album="Remote Album",
        artist="Remote Artist",
    )
    match.extra_items.append(two)
    match.distance.add("album", 0.01)
    task.candidates = [match]
    state = SessionState(source)
    state.upsert_task(task).set_progress(Progress.PREVIEW_COMPLETED)
    try:
        session = AutoImportSession(
            state,
            import_threshold=0.15,
            config_overlay={
                "directory": str(tmp_path / "library"),
                "library": str(tmp_path / "library.db"),
                "import": {
                    "move": True,
                    "copy": False,
                    "write": True,
                    "resume": False,
                    "quiet_fallback": "asis",
                    "duplicate_action": "keep",
                },
            },
        )
        await session.run_async()
        assert {item.title for item in session.lib.items()} == {
            "Original One",
            "Original Two",
        }
        assert not (source / "one.mp3").exists()
        assert not (source / "two.mp3").exists()
    finally:
        config.sources[:] = original
