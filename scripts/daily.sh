#!/bin/sh
# Daily job: scrape, then record history and rebuild the analytics tables.
# The snapshot runs after the scrape, before the next run's 7-day expiry deletes anything.
# Used by the launchd schedule in docs/operations.md; also fine to run by hand.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# The database runs in Docker. After a reboot Docker may not be up yet: start it and wait, so the
# scrape doesn't run without the database (it would re-classify known jobs and save nothing).
PATH="/usr/local/bin:/opt/homebrew/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
if command -v docker >/dev/null 2>&1; then
  if ! docker info >/dev/null 2>&1; then
    echo "$(date '+%F %T') daily.sh: Docker not running, starting it"
    open -a Docker
    i=0
    while ! docker info >/dev/null 2>&1 && [ $i -lt 60 ]; do sleep 5; i=$((i + 1)); done
  fi
  (cd "$ROOT" && docker compose up -d db >/dev/null 2>&1)
  i=0  # wait until Postgres accepts connections
  while ! (cd "$ROOT" && docker compose exec -T db pg_isready -q) 2>/dev/null && [ $i -lt 24 ]; do sleep 5; i=$((i + 1)); done
fi

cd "$ROOT/scraper" && .venv/bin/python main.py "$@"

if [ -x "$ROOT/analytics/.venv/bin/dbt" ]; then
  cd "$ROOT/analytics" && export DBT_PROFILES_DIR=. &&
    .venv/bin/dbt snapshot && .venv/bin/dbt build
fi
