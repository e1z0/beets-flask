from quart import Blueprint
from rq.job import Job
from rq.worker import Worker

from beets_flask.redis import queues, redis_conn

monitor_bp = Blueprint("monitor", __name__, url_prefix="/monitor")


@monitor_bp.route("/queues", methods=["GET"])
async def get_queue_status():
    """
    Get the status of the job queues.

    Returns
    -------
        dict: A dictionary containing the status of each job queue.

    """
    # for q in queues:
    #     clean_registries(q)
    #     clean_worker_registry(q)

    ret_dict = {}
    for q in queues:
        ret_dict[q.name] = {
            "name": q.name,
            "queued": q.count,
            "queued_jobs": q.job_ids,
            "scheduled": q.scheduled_job_registry.count,
            "executing": q.started_job_registry.count,
            "finished": q.finished_job_registry.count,
            "failed": q.failed_job_registry.count,
        }

    return {"queues": ret_dict}


@monitor_bp.route("/workers", methods=["GET"])
async def get_worker_status():
    """
    Get the status of the RQ workers.

    Returns
    -------
        dict: A dictionary containing the status of each worker.

    """
    workers = Worker.all(connection=redis_conn)

    ret_dict = {}
    for w in workers:
        ret_dict[w.name] = {
            "name": w.name,
            "queues": w.queue_names(),
            "state": w.get_state(),
            "executed": w.successful_job_count,
            "failed": w.failed_job_count,
        }

    return {"workers": ret_dict}


@monitor_bp.route("/jobs", methods=["GET"])
async def get_job_status():
    """
    Get the status of the jobs in the job queues.

    Returns
    -------
        dict: A dictionary containing the status of each job in each job queue.

    """
    # https://python-rq.org/docs/job_registries/
    ret = []
    for q in queues:
        jobs = Job.fetch_many(
            q.started_job_registry.get_job_ids(), connection=redis_conn
        )
        for j in jobs:
            if j is None:
                continue
            ret.append(
                {
                    "q_name": q.name,
                    "job_id": j.id,
                    "meta": j.get_meta(False),
                }
            )

    return ret


@monitor_bp.route("/debugResetDb", methods=["GET"])
async def reset_database():
    """
    Reset the sql database.

    Returns
    -------
        dict: A dictionary containing the status of the reset operation.

    """
    from beets_flask.database.setup import _reset_database

    _reset_database()

    return {"status": "success"}


@monitor_bp.route("/activity", methods=["GET"])
async def get_activity():
    """Return bounded, inexpensive live activity and queue ETA snapshots."""
    import math
    import time

    from beets_flask.job_progress import snapshot

    now = time.time()
    workers = Worker.all(connection=redis_conn)
    active = []
    recent = []
    queue_summaries = []

    def describe(job, queue_name):
        progress = snapshot(job)
        if job.get_status(refresh=False) == "failed":
            progress["stage"] = "Failed"
        return {
            "job_id": job.id,
            "queue": queue_name,
            "folder": job.meta.get("folder_path"),
            "kind": job.meta.get("job_kind", queue_name),
            "status": job.get_status(refresh=False),
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "ended_at": job.ended_at.isoformat() if job.ended_at else None,
            "progress": progress,
            "error": job.meta.get("progress", {}).get("error")
            or (job.exc_info.splitlines()[-1] if job.exc_info else None),
        }

    for queue in queues:
        running = [
            job
            for job in Job.fetch_many(
                queue.started_job_registry.get_job_ids(), connection=redis_conn
            )
            if job
        ]
        # Negative offsets retrieve only the latest registry entries.
        finished = [
            job
            for job in Job.fetch_many(
                queue.finished_job_registry.get_job_ids(start=-20, end=-1),
                connection=redis_conn,
            )
            if job
        ]
        failed = [
            job
            for job in Job.fetch_many(
                queue.failed_job_registry.get_job_ids(start=-5, end=-1),
                connection=redis_conn,
            )
            if job
        ]
        active.extend(describe(job, queue.name) for job in running)
        recent.extend(describe(job, queue.name) for job in [*finished[-5:], *failed])
        durations = [
            (job.ended_at - job.started_at).total_seconds()
            for job in finished
            if job.started_at
            and job.ended_at
            and not job.meta.get("progress", {}).get("error")
        ]
        durations = [value for value in durations if value > 0]
        average = sum(durations) / len(durations) if len(durations) >= 3 else None
        capacity = max(1, sum(queue.name in worker.queue_names() for worker in workers))
        remaining_work = None
        if average is not None:
            remaining_work = queue.count * average + sum(
                max(average * 0.1, average - (now - job.started_at.timestamp()))
                if job.started_at
                else average
                for job in running
            )
        queue_summaries.append(
            {
                "name": queue.name,
                "queued": queue.count,
                "active": len(running),
                "finished": queue.finished_job_registry.count,
                "failed": queue.failed_job_registry.count,
                "workers": sum(
                    queue.name in worker.queue_names() for worker in workers
                ),
                "average_job_seconds": average,
                "eta_seconds": math.ceil(remaining_work / capacity)
                if remaining_work is not None
                else None,
                "eta_samples": len(durations),
            }
        )
    recent.sort(
        key=lambda job: job["ended_at"] or job["started_at"] or "", reverse=True
    )
    return {
        "updated_at": now,
        "queues": queue_summaries,
        "active": active,
        "recent": recent[:12],
        "workers": [
            {
                "name": worker.name,
                "state": worker.get_state(),
                "queues": worker.queue_names(),
                "successful": worker.successful_job_count,
                "failed": worker.failed_job_count,
                "heartbeat": worker.last_heartbeat.isoformat()
                if worker.last_heartbeat
                else None,
            }
            for worker in workers
        ],
    }
