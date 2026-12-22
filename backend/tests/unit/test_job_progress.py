from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

import pytest

from beets_flask import job_progress


@pytest.fixture
def progress_job(monkeypatch):
    job = SimpleNamespace(meta={}, started_at=datetime.now(UTC), save_meta=mock.Mock())
    monkeypatch.setattr(job_progress, "get_current_job", lambda: job)
    return job


def test_progress_counters_and_phase_eta(progress_job, monkeypatch):
    monkeypatch.setattr(job_progress.time, "time", lambda: 100)
    job_progress.update(
        force=True,
        stage="Reading audio",
        files_total=10,
        files_scanned=4,
        scan_seconds=8,
        phase="scan",
    )
    result = job_progress.snapshot(progress_job)
    assert result["percent"] == 40
    assert result["remaining_files"] == 6
    assert result["eta_seconds"] == 12
    job_progress.stage(12, album="An album")
    result = job_progress.snapshot(progress_job)
    assert result["stage"] == "Looking up metadata"
    assert result["eta_seconds"] is None
    assert result["percent"] is None
    assert result["remaining_files"] is None


def test_file_operations_are_counted_once(progress_job, monkeypatch):
    from beets.util import MoveOperation

    monkeypatch.setattr(job_progress.time, "time", lambda: 100)
    job_progress.start_files([b"/in/1.mp3", b"/in/2.mp3"], MoveOperation.MOVE)
    job_progress.file_moved(None, b"/in/1.mp3", b"/out/1.mp3")
    job_progress.file_moved(None, b"/in/1.mp3", b"/out/1.mp3")
    job_progress.before_write(SimpleNamespace(id=1), b"/out/1.mp3")
    job_progress.after_write(SimpleNamespace(id=1), b"/out/1.mp3")
    job_progress.after_write(SimpleNamespace(id=1), b"/out/1.mp3")
    result = job_progress.snapshot(progress_job)
    assert result["files_processed"] == 1
    assert result["tags_written"] == 1
    assert result["remaining_files"] == 1
    assert result["eta_seconds"] is None  # Not enough samples yet.
    assert result["current_file"] == "/out/1.mp3"
    assert not any(key.startswith("_") for key in result)


def test_monitoring_failure_does_not_abort_import(progress_job):
    progress_job.save_meta.side_effect = ConnectionError("Redis unavailable")
    job_progress.update(force=True, stage="Reading audio")
    assert progress_job.meta["progress"]["stage"] == "Reading audio"


def test_recent_result_distinguishes_review_from_failure(progress_job):
    job_progress.finish(
        progress_job, {"type": "NotImportedException", "message": "Low confidence"}
    )
    assert progress_job.meta["progress"]["stage"] == "Needs review"
    job_progress.finish(
        progress_job, {"type": "PermissionError", "message": "Cannot move"}
    )
    assert progress_job.meta["progress"]["stage"] == "Failed"
