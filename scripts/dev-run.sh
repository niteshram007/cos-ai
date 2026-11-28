#!/usr/bin/env bash
# Run API (:8000), Celery worker with the scheduler embedded, and the Next.js dev server (:3000)
# together for local testing. Ctrl+C stops everything. Logs: .dev-logs/
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[[ -f .env ]] || { echo "No .env. Run: python3 scripts/configure_env.py"; exit 1; }
set -a; . ./.env; set +a

backend/.venv/bin/python - <<'PY' || { echo "Redis is not reachable at $REDIS_URL (sudo apt install -y redis-server)"; exit 1; }
import os, redis
redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")).ping()
PY

mkdir -p .dev-logs
pids=()
cleanup() { echo; echo "Stopping..."; kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

(cd backend && exec .venv/bin/uvicorn app.main:app --port 8000 --reload) > .dev-logs/api.log 2>&1 &
pids+=($!)
(cd backend && exec .venv/bin/celery -A app.workers.celery_app worker -B \
  -Q webhooks,ingestion,enrichment,embedding,agent,maintenance --concurrency 2 \
  --schedule "$ROOT/.dev-logs/celerybeat-schedule" -l INFO) > .dev-logs/worker.log 2>&1 &
pids+=($!)
(cd apps/web && API_INTERNAL_URL=http://localhost:8000 exec npm run dev) > .dev-logs/web.log 2>&1 &
pids+=($!)

echo "API    http://localhost:8000   (log: .dev-logs/api.log)"
echo "Worker + scheduler             (log: .dev-logs/worker.log)"
echo "Web    http://localhost:3000   (log: .dev-logs/web.log)"
echo "Open ${PUBLIC_BASE_URL:-http://localhost:3000} and sign in. Ctrl+C to stop."
tail -n 0 -F .dev-logs/api.log .dev-logs/worker.log &
pids+=($!)
wait "${pids[0]}"
