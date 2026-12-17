#!/usr/bin/env bash
# Write docs/recovery/STATUS.md: a snapshot of the live server (services, public URLs, versions, resources).
# No secrets: never add .env values, tokens or the tunnel id here. The file is pushed to GitHub.
#   scripts/recovery_status.sh            # write the file
#   scripts/recovery_status.sh --push     # write, commit and push on the current branch (never main)
set -uo pipefail
cd "$(dirname "$0")/.."
out=docs/recovery/STATUS.md
mkdir -p docs/recovery

code() { curl -s -o /dev/null -w '%{http_code}' -m 15 "$@"; }
ver() { .venv/bin/python -c "import importlib.metadata as m;print(m.version('$1'))" 2>/dev/null; }

{
  echo "# Server status snapshot"
  echo
  echo "Taken $(date -u '+%Y-%m-%d %H:%M UTC') on branch \`$(git branch --show-current)\` @ $(git rev-parse --short HEAD)."
  echo "Regenerate with \`scripts/recovery_status.sh\`."
  echo
  echo "## Services (\`scripts/start_native.sh status\`)"
  echo
  echo "| Service | State |"
  echo "|---|---|"
  scripts/start_native.sh status 2>/dev/null | awk '$1=="up"||$1=="down"{print "| "$2" | "$1" |"}'
  echo
  echo "Readiness: \`$(curl -s -m 10 localhost:8000/readyz)\`"
  echo
  echo "## Public addresses"
  echo
  echo "| URL | HTTP |"
  echo "|---|---|"
  for u in https://tw-ai.in/healthz https://tw-ai.in/ui/ https://grafana.tw-ai.in/login; do
    echo "| $u | $(code "$u") |"
  done
  wa=$(code -X POST -H 'content-type: application/json' -d '{}' https://tw-ai.in/v1/whatsapp/webhook)
  case "$wa" in
    503) wa_note="not set up (no \`whatsapp/cloud\` secret)";;
    401|403) wa_note="set up (unsigned test refused, as it should be)";;
    *) wa_note="unexpected";;
  esac
  echo "| https://tw-ai.in/v1/whatsapp/webhook (unsigned POST) | $wa: $wa_note |"
  echo
  echo "## Versions"
  echo
  echo "- Database migration: $(.venv/bin/alembic current 2>/dev/null | tail -1)"
  echo "- MinIO: built from source, RELEASE.2025-09-06T17-38-46Z"
  echo "- Postgres: $(psql --version | awk '{print $3}'), Redis: $(redis-server --version | sed -E 's/.*v=([^ ]+).*/\1/'), cloudflared: $(cloudflared --version | awk '{print $3}')"
  echo "- Python packages: anthropic $(ver anthropic), fastapi $(ver fastapi), langgraph $(ver langgraph), opentelemetry-sdk $(ver opentelemetry-sdk)"
  echo
  echo "## Resources"
  echo
  free -m | awk 'NR==2{print "- RAM: "$3" MB used of "$2" MB"}'
  free -m | awk 'NR==3{print "- Swap: "$3" MB used of "$2" MB"}'
  df -h / | awk 'NR==2{print "- Disk: "$3" used of "$2" ("$5")"}'
  echo "- Uptime: $(uptime -p)"
  echo "- Boot service: $(systemctl is-enabled ai-platform 2>/dev/null); backup timer: $(systemctl is-enabled ai-platform-backup.timer 2>/dev/null), next run $(systemctl list-timers ai-platform-backup.timer --no-legend 2>/dev/null | awk '{print $1, $2, $3}')"
  echo "- Backups on this server: $(ls /var/backups/ai-platform/*.tar 2>/dev/null | wc -l); off-server destination: $(grep -q '^BACKUP_DEST=.' .env 2>/dev/null && echo set || echo 'not set')"
} > "$out"
echo "wrote $out"

if [[ "${1:-}" == "--push" ]]; then
  branch=$(git branch --show-current)
  [[ "$branch" == main ]] && { echo "refusing to push to main" >&2; exit 1; }
  git add "$out"
  git -c user.name=xtremislv -c user.email=xtremislv@users.noreply.github.com \
    commit -q -m "Status snapshot $(date -u '+%Y-%m-%d %H:%M UTC')" && git push -q && echo "pushed to $branch"
fi
