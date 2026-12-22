
#!/bin/sh
source ./common.sh

log_current_user
log_version_info

cd /repo

mkdir -p /repo/log
mkdir -p /config/beets
mkdir -p /config/beets-flask

# ------------------------------------------------------------------------------------ #
#                                     start backend                                    #
# ------------------------------------------------------------------------------------ #

# Ignore warnings for production builds
export PYTHONWARNINGS="ignore"

# running the server from inside the backend dir makes imports and redis easier
cd /repo/backend

mkdir -p /config/redis
# Migrate an existing Redis snapshot before enabling append-only persistence.
# Normal restarts load the append-only log directly.
if [ -f /config/redis/dump.rdb ] && \
    [ ! -f /config/redis/appendonly.aof ] && \
    [ ! -d /config/redis/appendonlydir ]; then
    redis-server --dir /config/redis --daemonize yes >/dev/null 2>&1
else
    redis-server --dir /config/redis --appendonly yes --daemonize yes >/dev/null 2>&1
fi
redis_ready_attempts=0
until redis-cli PING >/dev/null 2>&1; do
    redis_ready_attempts=$((redis_ready_attempts + 1))
    if [ "$redis_ready_attempts" -ge 30 ]; then
        echo "Redis did not become ready" >&2
        exit 1
    fi
    sleep 1
done
redis-cli CONFIG SET appendonly yes >/dev/null
# All workers live in this container. Remove registrations from its previous
# incarnation without discarding queued jobs or finished-job history.
python -c 'from redis import Redis; from rq import Worker; from rq.suspension import resume; r=Redis(host="127.0.0.1"); [w.register_death() for w in Worker.all(connection=r)]; resume(r)'


# Initialize databases before accepting requests.
python ./launch_db_init.py

# Start the status endpoint before jobs or the startup scan can emit updates.
uvicorn beets_flask.server.app:create_app --port 5001 \
    --host 0.0.0.0 \
    --factory \
    --workers 1 \
    --use-colors \
    --log-level info \
    --no-access-log &
web_pid=$!
trap 'kill -TERM "$web_pid" 2>/dev/null; wait "$web_pid"' INT TERM
web_ready_attempts=0
until python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:5001/ping", timeout=1).close()' >/dev/null 2>&1; do
    web_ready_attempts=$((web_ready_attempts + 1))
    if ! kill -0 "$web_pid" 2>/dev/null || [ "$web_ready_attempts" -ge 180 ]; then
        echo "Web server did not become ready" >&2
        exit 1
    fi
    sleep 1
done
python ./launch_redis_workers.py > /logs/redis_workers.log 2>&1
python ./launch_watchdog_worker.py &
wait "$web_pid"
