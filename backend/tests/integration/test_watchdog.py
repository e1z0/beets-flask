import asyncio
import os
from pathlib import Path

import pytest

from beets_flask.config import get_config
from beets_flask.config.beets_config import refresh_config
from beets_flask.watchdog.inbox import InboxHandler, register_inboxes


@pytest.fixture(scope="function")
def preview_autotag(tmpdir_factory):
    """
    Setup for the watchdog tests.
    This fixture will run before and after all tests in this module.
    """
    config = get_config()
    config["gui"]["inbox"]["folders"] = {
        "inbox1": {
            "path": tmpdir_factory.mktemp("inbox").strpath,
            "autotag": "preview",
        },
    }
    yield
    refresh_config()


from unittest import mock


@pytest.fixture(scope="function")
def mp_en():
    """
    A fixture to mock the `enqueue` function in the `invoker` module.
    This allows us to test the behavior of the inbox handler without
    actually enqueuing tasks.
    """

    calls = []

    with mock.patch(
        "beets_flask.watchdog.inbox.auto_tag",
        lambda *args, **kwargs: calls.append((*args, *kwargs)),
    ):
        yield calls


async def test_watchdog(preview_autotag, mp_en):
    """Start watching the inbox folder"""

    config = get_config()
    print("foo")
    inbox_path = Path(str(config["gui"]["inbox"]["folders"]["inbox1"]["path"].get()))
    inbox_autotag = config["gui"]["inbox"]["folders"]["inbox1"]["autotag"].get()

    assert inbox_path.is_dir(), "Inbox path should be a directory"
    assert inbox_autotag == "preview", "Inbox autotag should be set to 'preview'"

    watchdog = register_inboxes(0.1, 0.5)  # timeout=1s, debounce=30s
    assert watchdog is not None, "Watchdog should be initialized"
    assert watchdog._observer.is_alive(), "Watchdog should be running"

    # Touch file in inbox
    os.makedirs(inbox_path / "album", exist_ok=True)
    (inbox_path / "album" / "test.mp3").touch()

    h = watchdog._handler
    assert isinstance(h, InboxHandler), (
        "Handler should be an instance of AIOEventHandler"
    )
    await asyncio.sleep(0.12)  # Allow time for the observer to start task
    task = list(h.debounce.values())[0]
    assert task is not None, "Debounce should have a task after touching file"
    # Check task is running
    assert not task.done(), "Task should not be done immediately after touching file"

    # Touch again and check that task is cancelled
    (inbox_path / "album" / "test.mp3").touch()
    await asyncio.sleep(0.12)  # Allow debounce time
    assert task.cancelled(), "Task should be cancelled by new incoming ones"

    # Check that the task is not running anymore
    task_2 = list(h.debounce.values())[0]
    await asyncio.sleep(1)
    assert task_2.done(), "Task should be done after debounce time"
    assert mp_en[0][0] == (inbox_path / "album").resolve()


@pytest.mark.parametrize("name", ["#recycle", "@eaDir", "@SynoEAStream"])
async def test_ignored_tree_never_triggers_autotag(tmp_path, name):
    from watchdog.events import FileCreatedEvent

    from beets_flask.watchdog.inbox import auto_tag

    path = tmp_path / name / "album" / "track.mp3"
    handler = InboxHandler(debounce_window=0)
    with (
        mock.patch(
            "beets_flask.watchdog.inbox.send_status_update", new_callable=mock.AsyncMock
        ) as status,
        mock.patch("beets_flask.watchdog.inbox.get_inbox_for_path") as inbox,
    ):
        await handler.on_any_event(FileCreatedEvent(str(path)))
        await auto_tag(path.parent)
        status.assert_not_awaited()
        inbox.assert_not_called()
        assert not handler.debounce


async def test_video_changes_do_not_trigger_music_import(tmp_path):
    from watchdog.events import FileCreatedEvent

    handler = InboxHandler(debounce_window=0)
    movie = tmp_path / "movie.mkv"
    movie.touch()
    with mock.patch(
        "beets_flask.watchdog.inbox.send_status_update", new_callable=mock.AsyncMock
    ) as status:
        await handler.on_any_event(FileCreatedEvent(str(movie)))
        status.assert_not_awaited()
        assert not handler.debounce


async def test_startup_scan_does_not_duplicate_restored_queue(
    preview_autotag, monkeypatch
):
    from fakeredis import FakeStrictRedis
    from rq import Queue

    from beets_flask import redis as backend_redis
    from beets_flask.watchdog import inbox as inbox_module

    path = Path(str(get_config()["gui"]["inbox"]["folders"]["inbox1"]["path"].get()))
    queue = Queue(connection=FakeStrictRedis(), is_async=True)
    job = queue.enqueue("builtins.str", "unused")
    job.meta["folder_path"] = str(path)
    job.save_meta()
    monkeypatch.setattr(backend_redis, "preview_queue", queue)
    monkeypatch.setattr(inbox_module, "all_album_folders", lambda *args: [path])
    monkeypatch.setattr(inbox_module, "AIOWatchdog", mock.Mock())
    monkeypatch.setattr(inbox_module.signal, "signal", mock.Mock())
    with mock.patch.object(inbox_module.asyncio, "create_task") as create:
        inbox_module.register_inboxes()
        create.assert_not_called()


async def test_disappeared_debounced_folder_is_skipped(preview_autotag):
    from beets_flask.watchdog.inbox import auto_tag

    config = get_config()
    root = Path(config["gui"]["inbox"]["folders"]["inbox1"]["path"].get())
    with mock.patch(
        "beets_flask.watchdog.inbox.enqueue", new_callable=mock.AsyncMock
    ) as enqueue:
        await auto_tag(root / "moved-away")
        enqueue.assert_not_awaited()


async def test_auto_fallback_retries_blocked_album_without_duplicate_work(
    preview_autotag, monkeypatch
):
    from types import SimpleNamespace

    from beets_flask.importer.progress import Progress
    from beets_flask.watchdog import inbox as module

    config = get_config()
    config["import"]["quiet_fallback"] = "asis"
    root = Path(config["gui"]["inbox"]["folders"]["inbox1"]["path"].get())
    folder = root / "album"
    folder.mkdir()
    view = SimpleNamespace(
        full_path=str(folder), path=folder, hash="same", is_album=True
    )
    saved = SimpleNamespace(folder_hash="same", progress=Progress.PREVIEW_COMPLETED)
    monkeypatch.setattr(module, "fs_item_from_path", lambda *args: view)
    monkeypatch.setattr(
        module.SessionStateInDb, "get_by_hash_and_path", lambda **kwargs: saved
    )
    pending = set()
    monkeypatch.setattr(module, "pending_inbox_paths", lambda: pending)
    enqueue = mock.AsyncMock()
    monkeypatch.setattr(module, "enqueue", enqueue)
    await module.auto_tag(folder, inbox_kind="auto")
    enqueue.assert_awaited_once()
    # A queued parent batch already includes this album.
    pending.add(str(root))
    await module.auto_tag(folder, inbox_kind="auto")
    enqueue.assert_awaited_once()


async def test_startup_only_enqueues_topmost_audio_directory(
    preview_autotag, monkeypatch
):
    from beets_flask.watchdog import inbox as module

    root = Path(get_config()["gui"]["inbox"]["folders"]["inbox1"]["path"].get())
    child = root / "nested"
    child.mkdir()
    monkeypatch.setattr(
        module, "get_inboxes", lambda: [{"path": str(root), "autotag": "preview"}]
    )
    monkeypatch.setattr(module, "all_album_folders", lambda *args: [child, root])
    monkeypatch.setattr(module, "pending_inbox_paths", lambda: set())
    monkeypatch.setattr(module, "AIOWatchdog", mock.Mock())
    monkeypatch.setattr(module.signal, "signal", mock.Mock())
    coroutines = []
    monkeypatch.setattr(
        module.asyncio, "create_task", lambda coro: coroutines.append(coro)
    )
    module.register_inboxes()
    try:
        assert len(coroutines) == 1
    finally:
        for coro in coroutines:
            coro.close()
