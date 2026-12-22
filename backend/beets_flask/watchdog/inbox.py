import asyncio
import os
import signal
from collections import OrderedDict
from pathlib import Path

from rq.job import Job
from watchdog.events import FileMovedEvent, FileSystemEvent
from watchdog.observers.polling import PollingObserver

from beets_flask import invoker
from beets_flask.config import get_config
from beets_flask.database.models.states import SessionStateInDb
from beets_flask.disk import (
    album_folders_from_track_paths,
    all_album_folders,
    archive_has_audio,
    fs_item_from_path,
    is_audio_file,
)
from beets_flask.filesystem import is_ignored
from beets_flask.importer.progress import Progress
from beets_flask.invoker import enqueue
from beets_flask.logger import log
from beets_flask.server.websocket.status import FileSystemUpdate, send_status_update
from beets_flask.watchdog.eventhandler import AIOEventHandler, AIOWatchdog

# ------------------------------------------------------------------------------------ #
#                                   init and watchdog                                  #
# ------------------------------------------------------------------------------------ #


def register_inboxes(timeout: float = 2.5, debounce: float = 30) -> AIOWatchdog | None:
    """
    Register file system watcher to monitor configured inboxes.

    Parameters
    ----------
    timeout: float
        Timeout for the polling observer in seconds (heartbeat, to recheck file system changes)
    debounce: float
        Debounce window in seconds, to wait before starting tagging operations.
        This is to avoid multiple triggers for changes in the same folder.
        You have to wait at least this long before an autotag will trigger
        after you add the last file to an inbox.
        Default is 30 seconds.

    Notes
    -----
    - This should not be called from uvicorn workers to avoid concurrency issues.
      You only want one watchdog (use separate init script).
    """
    _inboxes = get_inboxes()

    if os.environ.get("RQ_WORKER_ID", None):
        # only launch the observer on the main process
        log.exception("WTF, redis what you doing?")
        return None

    # Return early if no inboxes are configured.
    if len(_inboxes) == 0:
        log.info("Skipping watchdog, no inboxes configured")
        return None
    log.info(
        f"Registering watchdog with debounce of {debounce} seconds for "
        + f"inboxes: {[i['path'] for i in _inboxes]}"
    )

    # One observer for all inboxes.
    handler = InboxHandler(debounce_window=debounce)
    observer = PollingObserver(timeout=timeout)
    # timeout/debounce in seconds

    watchdog = AIOWatchdog(
        paths=[Path(i["path"]) for i in _inboxes],
        handler=handler,
        observer=observer,
    )

    watchdog.start()

    # Stop watchdog on exit signals.
    signal.signal(signal.SIGINT, lambda s, f: watchdog.stop())
    signal.signal(signal.SIGHUP, lambda s, f: watchdog.stop())
    signal.signal(signal.SIGTERM, lambda s, f: watchdog.stop())
    signal.signal(signal.SIGQUIT, lambda s, f: watchdog.stop())

    # user would expect autotagging inboxes to automatically scan on first launch
    startup_limit = asyncio.Semaphore(2)

    async def auto_tag_wait_for_workers(f: Path):
        # HACK: checking if redis is ready was not trivial enough, so we just wait a bit.
        await asyncio.sleep(10)
        async with startup_limit:
            await auto_tag(f)

    # Keep work restored from Redis across a restart; do not enqueue each
    # pending album a second time during the startup scan.
    pending_paths = pending_inbox_paths()

    auto_inboxes = [i for i in _inboxes if i.get("autotag", None)]

    for inbox in auto_inboxes:
        album_folders = sorted(
            all_album_folders(inbox["path"]), key=lambda path: len(path.parts)
        )
        # A directory import already visits its nested audio directories.
        # Archives are separate import tasks and must still be scheduled.
        roots = []
        for f in album_folders:
            if f.is_dir() and any(f.is_relative_to(parent) for parent in roots):
                continue
            if f.is_dir():
                roots.append(f)

            if str(f) not in pending_paths:
                asyncio.create_task(auto_tag_wait_for_workers(f))

    return watchdog


def pending_inbox_paths() -> set[str]:
    """Include running and dependent jobs when deduplicating inbox work."""
    from beets_flask import redis as backend_redis

    paths = set()
    for queue in (backend_redis.preview_queue, backend_redis.import_queue):
        ids = set(queue.job_ids)
        ids.update(queue.started_job_registry.get_job_ids())
        ids.update(queue.deferred_job_registry.get_job_ids())
        for job in Job.fetch_many(list(ids), connection=queue.connection):
            if job and job.meta.get("folder_path"):
                paths.add(job.meta["folder_path"])
    return paths


class InboxHandler(AIOEventHandler):
    debounce: dict[str, asyncio.Task]

    def __init__(self, debounce_window: float) -> None:
        super().__init__()
        self.debounce = {}
        self.debounce_window = debounce_window

    async def on_any_event(self, event: FileSystemEvent):
        log.debug("Watchdog: got %r", event)

        if isinstance(event, FileMovedEvent):
            fullpath = str(event.dest_path)
        else:
            fullpath = str(event.src_path)
        if is_ignored(fullpath):
            return

        if not event.is_directory and not (
            is_audio_file(fullpath) or archive_has_audio(fullpath)
        ):
            return

        # trigger cache clear and gui update of inbox directories
        status_update = asyncio.create_task(send_status_update(FileSystemUpdate()))

        try:
            log.debug(f"File change at {fullpath}")
            album_folder = album_folders_from_track_paths([fullpath])[0]
        except IndexError:
            log.debug(f"File change at {fullpath} but is no album_folder")
            return

        album_folder_key = str(album_folder.resolve())
        task = asyncio.create_task(self.task_func(album_folder))
        if current := self.debounce.get(album_folder_key, None):
            try:
                current.cancel()
            except Exception as e:
                log.error(f"Error cancelling previous task for {album_folder_key}: {e}")

        self.debounce[album_folder_key] = task
        await status_update

    async def task_func(self, album_folder: Path):
        await asyncio.sleep(self.debounce_window)
        log.info(f"Watchdog: Starting inbox handler task {album_folder}")
        try:
            await auto_tag(album_folder)
        except Exception as e:
            log.exception(f"Error in inbox handler task for {album_folder}", e)


async def auto_tag(folder_path: Path, inbox_kind: str | None = None):
    """Retag a (taggable) folder.

    Parameters
    ----------
    path: str
        Full path to the folder or archive file to retag.
    kind: str, optional
        If None, the configured autotag kind from the inbox this folder is in will be used.
    """
    if is_ignored(folder_path):
        return

    inbox = get_inbox_for_path(folder_path)
    if inbox is None:
        log.error(f"Path {folder_path} is not in any inbox, skipping autotagging.")
        return

    if inbox_kind is None:
        inbox_kind = inbox.get("autotag", None)

    # Infer enqueue kind from inbox kind
    enq_kind: invoker.EnqueueKind
    enq_kwargs = {}
    match inbox_kind:
        case "preview":
            enq_kind = invoker.EnqueueKind.PREVIEW
        case "auto":
            enq_kind = invoker.EnqueueKind.IMPORT_AUTO
            enq_kwargs["import_threshold"] = inbox.get("auto_threshold", None)
        case "bootleg":
            enq_kind = invoker.EnqueueKind.IMPORT_BOOTLEG
        case False | None:
            log.debug(f"Autotagging disabled for {folder_path}, skipping.")
            return
        case _:
            log.error(f"Unknown autotagging kind {inbox_kind} for {folder_path}")
            return

    try:
        folder = fs_item_from_path(folder_path)
    except FileNotFoundError:
        log.debug("Folder disappeared before autotagging: %s", folder_path)
        return
    if not folder.is_album:
        log.info(f"Path {folder_path} is not an album folder, skipping autotagging.")
        return

    # check if we have a session for this folder already.
    # if so, skip imports but update the previews.
    state = SessionStateInDb.get_by_hash_and_path(hash=None, path=folder.full_path)

    should_enqueue = state is None
    if state is not None:
        changed = folder.hash != state.folder_hash
        if enq_kind == invoker.EnqueueKind.PREVIEW:
            should_enqueue = changed
        elif enq_kind == invoker.EnqueueKind.IMPORT_AUTO:
            fallback = get_config()["import"]["quiet_fallback"].get(str) == "asis"
            should_enqueue = changed or (
                fallback and state.progress < Progress.IMPORT_COMPLETED
            )

    if should_enqueue and any(
        folder.full_path == path
        or (
            folder.path.is_dir()
            and Path(path).is_dir()
            and (
                folder.path.is_relative_to(path)
                or Path(path).is_relative_to(folder.path)
            )
        )
        for path in pending_inbox_paths()
    ):
        log.debug("Watchdog: work already pending for %s", folder.full_path)
        return

    if should_enqueue:
        log.info(f"Watchdog: Enqueuing {folder.full_path} as {enq_kind.value}")
        await enqueue(folder.hash, folder.full_path, kind=enq_kind, **enq_kwargs)
    else:
        log.info(f"Watchdog: skipping enqueue {folder.full_path}")


# ------------------------------------------------------------------------------------ #
#                                        inboxes                                       #
# ------------------------------------------------------------------------------------ #


def get_inbox_for_path(path: str | Path):
    if isinstance(path, str):
        path = Path(path)
    inbox = None
    for i in get_inboxes():
        ipath = Path(i["path"])
        if path.is_relative_to(ipath) or path == ipath:
            inbox = i
            break
    return inbox


def get_inbox_folders() -> list[str]:
    return [i["path"] for i in get_inboxes()]


def is_inbox_folder(path: str) -> bool:
    return path in get_inbox_folders()


def get_inboxes() -> list[OrderedDict]:
    return get_config()["gui"]["inbox"]["folders"].flatten().values()  # type: ignore
