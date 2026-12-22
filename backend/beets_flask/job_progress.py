"""Publish lightweight, transient import progress through RQ job metadata."""

import os
import time

from rq import get_current_job

from beets_flask.logger import log

STAGES = {
    10: "Reading audio",
    11: "Grouping albums",
    12: "Looking up metadata",
    13: "Checking duplicates",
    20: "Matching complete",
    21: "Undo complete",
    30: "Choosing a match",
    31: "Checking match confidence",
    32: "Applying match",
    33: "Running early plugins",
    34: "Running plugins",
    35: "Moving and tagging",
    40: "Imported",
    50: "Undoing import",
}


def update(*, force=False, **values):
    """Update progress without allowing monitoring failures to break an import."""
    job = get_current_job()
    if job is None:
        return
    now = time.time()
    progress = job.meta.setdefault("progress", {"started_at": now})
    previous = (progress.get("stage"), progress.get("plugin"))
    progress.update(values)
    if previous != (progress.get("stage"), progress.get("plugin")):
        progress["stage_started_at"] = now
        events = progress.setdefault("events", [])
        events.append(
            {
                "time": now,
                "message": progress.get("stage", "Starting"),
                "plugin": progress.get("plugin"),
            }
        )
        progress["events"] = events[-20:]
        force = True
    progress["updated_at"] = now
    if force or now - progress.get("_saved_at", 0) >= 0.5:
        progress["_saved_at"] = now
        try:
            job.save_meta()
        except Exception as error:
            log.debug("Could not save job progress: %s", error)


def increment(field, amount=1, *, force=False):
    job = get_current_job()
    if job:
        value = job.meta.get("progress", {}).get(field, 0) + amount
        update(force=force, **{field: value})


def stage(code, *, plugin=None, album=None):
    update(
        force=True,
        stage=STAGES.get(code, "Processing"),
        plugin=plugin,
        current_album=album,
        current_file=None,
    )


def start_files(paths, operation):
    job = get_current_job()
    if job:
        progress = job.meta.setdefault("progress", {})
        progress["_processed"] = []
    update(
        force=True,
        stage="Moving and tagging" if operation else "Writing tags",
        phase="files",
        files_processed=0,
        files_processing_total=len(paths),
        current_file=os.fsdecode(paths[0]) if paths else None,
        operation=operation.name.lower() if operation else "in place",
        phase_started_at=time.time(),
        plugin=None,
    )


def before_move(item, source, destination, **kwargs):
    update(
        force=True,
        current_file=os.fsdecode(source),
        destination=os.fsdecode(destination),
    )


def file_moved(item, source, destination, **kwargs):
    job = get_current_job()
    if not job:
        return
    progress = job.meta.get("progress", {})
    if progress.get("phase") != "files":
        return
    key = os.fsdecode(source)
    processed = progress.setdefault("_processed", [])
    if key not in processed:
        processed.append(key)
        values = {}
        if "batch_files_total" in progress:
            values["batch_files_processed"] = (
                progress.get("batch_files_processed", 0) + 1
            )
        update(
            files_processed=len(processed),
            current_file=key,
            destination=os.fsdecode(destination),
            **values,
        )


def before_write(item, path, **kwargs):
    update(force=True, current_file=os.fsdecode(path))


def after_write(item, path, **kwargs):
    job = get_current_job()
    if job:
        progress = job.meta.setdefault("progress", {})
        written = progress.setdefault("_written", [])
        key = str(item.id) if item.id else os.fsdecode(path)
        if key not in written:
            written.append(key)
            update(tags_written=len(written))


def register_file_events():
    """Observe Beets file operations without changing their implementation."""
    from beets.plugins import BeetsPlugin

    events = {
        "before_item_moved": before_move,
        "write": before_write,
        "after_write": after_write,
    }
    for name in [
        "item_moved",
        "item_copied",
        "item_linked",
        "item_hardlinked",
        "item_reflinked",
    ]:
        events[name] = file_moved
    for name, callback in events.items():
        if callback not in BeetsPlugin.listeners[name]:
            BeetsPlugin.listeners[name].append(callback)


def finish(job, result):
    """Retain a final, useful snapshot for the recent-activity list."""
    progress = job.meta.setdefault("progress", {})
    error = (
        result
        if isinstance(result, dict) and "type" in result and "message" in result
        else None
    )
    progress.update(
        updated_at=time.time(),
        finished_at=time.time(),
        phase="done",
        stage="Needs review"
        if error
        and error["type"] in {"NotImportedException", "NoCandidatesFoundException"}
        else "Failed"
        if error
        else "Completed",
        error=error.get("message") if error else None,
    )
    job.save_meta()


def snapshot(job):
    """Derive elapsed time and honest, phase-specific estimates from counters."""
    now = time.time()
    progress = {
        key: value
        for key, value in job.meta.get("progress", {}).items()
        if not key.startswith("_")
    }
    started = progress.get("started_at")
    if started is None and job.started_at:
        started = job.started_at.timestamp()
    end = progress.get("finished_at", now)
    progress["elapsed_seconds"] = max(0, end - started) if started else 0
    progress["stage_elapsed_seconds"] = max(
        0, end - progress.get("stage_started_at", end)
    )
    done = (
        progress.get("files_processed", 0)
        if progress.get("phase") == "files"
        else progress.get("files_scanned", 0)
    )
    total = (
        progress.get("files_processing_total")
        if progress.get("phase") == "files"
        else progress.get("files_total")
    )
    progress["remaining_files"] = (
        max(0, total - done)
        if total is not None
        and (
            progress.get("phase") == "files" or progress.get("stage") == "Reading audio"
        )
        else None
    )
    progress["percent"] = (
        min(100, done / total * 100)
        if total
        and (
            progress.get("phase") == "files" or progress.get("stage") == "Reading audio"
        )
        else None
    )
    # Metadata lookups/plugins have variable network latency. Never extrapolate
    # a completed file-reading pass into a whole-import ETA.
    estimating = (
        progress.get("phase") == "files" or progress.get("stage") == "Reading audio"
    )
    phase_start = (
        progress.get("phase_started_at")
        if progress.get("phase") == "files"
        else progress.get("scan_started_at")
    )
    elapsed = (
        (max(0, now - phase_start) if phase_start else 0)
        if progress.get("phase") == "files"
        else progress.get("scan_seconds", 0)
    )
    progress["eta_seconds"] = (
        elapsed / done * max(0, total - done)
        if estimating and done >= 2 and total
        else None
    )
    return progress
