#!/bin/sh
# Start the indexer and reviewer workers (restarted if they crash), then the API in the foreground.
run_forever() {
  name="$1"; dir="$2"
  while true; do
    (cd "$dir" && PYTHONPATH="/app/shared:$dir" python -m app.main) || true
    echo "[$name] exited; restarting in 5s" >&2
    sleep 5
  done
}

run_forever indexer /app/worker &
run_forever reviewer /app/reviewer &

cd /app/api
export PYTHONPATH=/app/api:/app/shared
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips '*'
