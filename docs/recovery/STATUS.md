# Server status snapshot

Taken 2026-12-17 15:08 UTC on branch `server-recovery` @ c888e1f.
Regenerate with `scripts/recovery_status.sh`.

## Services (`scripts/start_native.sh status`)

| Service | State |
|---|---|
| postgres | up |
| redis | up |
| minio | up |
| gateway | up |
| claude-api | up |
| retention | up |
| scheduler | up |
| stt | up |
| loki | up |
| alloy | up |
| prometheus | up |
| grafana | up |
| tunnel | up |
| watchdog | up |

Readiness: `{"ready":true,"checks":{"postgres":"ok","redis":"ok","object_storage":"ok","model_server":"ok"}}`

## Public addresses

| URL | HTTP |
|---|---|
| https://tw-ai.in/healthz | 200 |
| https://tw-ai.in/ui/ | 200 |
| https://grafana.tw-ai.in/login | 200 |
| https://tw-ai.in/v1/whatsapp/webhook (unsigned POST) | 503: not set up (no `whatsapp/cloud` secret) |

## Versions

- Database migration: 0014 (head)
- MinIO: built from source, RELEASE.2025-09-06T17-38-46Z
- Postgres: 16.16, Redis: 7.0.15, cloudflared: 2026.12.1
- Python packages: anthropic 2.22.0, fastapi 0.168.1, langgraph 1.3.4, opentelemetry-sdk 1.45.3

## Resources

- RAM: 2756 MB used of 14880 MB
- Swap: 0 MB used of 4095 MB
- Disk: 23G used of 140G (17%)
- Uptime: up 1 hour, 25 minutes
- Boot service: enabled; backup timer: enabled, next run Fri 2026-12-18 02:30:00
- Backups on this server: 0; off-server destination: not set
