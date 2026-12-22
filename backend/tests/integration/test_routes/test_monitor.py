from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from fakeredis import FakeStrictRedis
from rq.job import Job

from beets_flask.server.routes import monitor


def noop():
    pass


async def test_activity_exposes_live_counters_and_measured_queue_eta(
    client, monkeypatch
):
    redis = FakeStrictRedis()
    now = datetime.now(UTC)
    running = Job.create(noop, connection=redis)
    running.started_at = now - timedelta(seconds=10)
    running.set_status("started")
    running.meta = {
        "folder_path": "/in/album",
        "progress": {
            "started_at": running.started_at.timestamp(),
            "stage": "Reading audio",
            "phase": "scan",
            "files_total": 10,
            "files_scanned": 4,
            "scan_seconds": 8,
            "current_file": "/in/album/track.mp3",
        },
    }
    running.save()
    completed = []
    for _ in range(3):
        job = Job.create(noop, connection=redis)
        job.started_at = now - timedelta(seconds=80)
        job.ended_at = now - timedelta(seconds=20)
        job.set_status("finished")
        job.save()
        completed.append(job.id)

    def registry(ids):
        return SimpleNamespace(count=len(ids), get_job_ids=mock.Mock(return_value=ids))

    queue = SimpleNamespace(
        name="import",
        count=2,
        started_job_registry=registry([running.id]),
        finished_job_registry=registry(completed),
        failed_job_registry=registry([]),
    )
    worker = SimpleNamespace(
        name="worker",
        queue_names=lambda: ["import"],
        get_state=lambda: "busy",
        successful_job_count=3,
        failed_job_count=0,
        last_heartbeat=now,
    )
    monkeypatch.setattr(monitor, "queues", [queue])
    monkeypatch.setattr(monitor, "redis_conn", redis)
    monkeypatch.setattr(monitor.Worker, "all", lambda **kwargs: [worker])
    response = await client.get("/api_v1/monitor/activity")
    assert response.status_code == 200
    result = await response.get_json()
    assert result["active"][0]["progress"]["current_file"] == "/in/album/track.mp3"
    assert result["active"][0]["progress"]["remaining_files"] == 6
    assert result["active"][0]["progress"]["eta_seconds"] == 12
    assert result["queues"][0]["eta_samples"] == 3
    assert result["queues"][0]["eta_seconds"] > 120
    assert len(result["recent"]) == 3
