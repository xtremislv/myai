# Handover for the next session (written 2026-12-17)

Read this first after the 2026-12-17 rebuild. Then `docs/recovery/LOG.md` (what happened),
`docs/recovery/STATUS.md` (last snapshot), `docs/CLAUDE_CODE_SERVER.md` (owner's rules) and `CLAUDE.md`
(code conventions). No secrets in this file: it is pushed to GitHub.

## Where things stand
- The E2E server (Ubuntu 24.04, 8 vCPU / 14 GB / 140 GB, no GPU) lost its disk and was **rebuilt from
  scratch**. Live checkout: `/root/myai` on branch **`server-recovery`** (= `claude-api-migration` + recovery
  fixes). Never push to `main`.
- **tw-ai.in is live**: all 14 services up (`scripts/start_native.sh status`), `/readyz` ready, Claude API ok,
  Cloudflare tunnel up, Grafana at grafana.tw-ai.in. Starts on boot (`ai-platform.service`).
- **All data is new.** Old users, chats, files, reminders, scouts and vault secrets are lost for good (no
  backup existed, and the old `VAULT_MASTER_KEY` is gone). Only the `admin` account exists. The owner has
  its password and recovery code. Never write them anywhere.
- Tests: 896 passed, 13 skipped. Lint clean.

## Secrets on this server (never print, commit or send them)
| What | Where |
|---|---|
| Settings and keys (`ANTHROPIC_API_KEY`, `VAULT_MASTER_KEY`, DB/Redis/MinIO/Grafana passwords, `CF_TUNNEL`) | `/root/myai/.env` (600) |
| Cloudflare tunnel credentials and config | `/root/.cloudflared/<tunnel-id>.json` and `.yml` (made from a dashboard token; no `cert.pem`, so the tunnel is run by ID) |
| GitHub token for pushing | `/root/.config/git/myai-credentials` (repo-local credential helper) |

The owner pasted the GitHub token, Anthropic key and tunnel token in chat on 2026-12-17: remind them to rotate
them, then update `.env`, the credential file and the tunnel files.

## Tomorrow: WhatsApp (the owner's next task)
State: the webhook `https://tw-ai.in/v1/whatsapp/webhook` is reachable but answers 503 "WhatsApp is not set up":
the vault secret `whatsapp/cloud` is missing and `whatsapp_links` is empty. Meta's side (app, number, template
`twai_notification`, webhook URL) should still exist. Full guide: `docs/WHATSAPP.md`.

1. **Get from the owner** (Meta): the permanent system-user token (business.facebook.com > Settings > System
   users > Generate token, expiry Never, `whatsapp_business_messaging` + `whatsapp_business_management`), the
   **phone number ID** (developers.facebook.com > app > WhatsApp > API Setup), the **app secret** (App settings >
   Basic) and the bot's number with country code. The owner may instead add the secret on the Credentials page
   themselves; then skip step 2.
2. **Save the secret** with a new random verify token. Read the values from a file or stdin so they never
   appear in the command line or output:
   ```bash
   cd /root/myai && .venv/bin/python - <<'PY'
   import json, secrets
   from app.db.session import SessionLocal
   from app.vault.aesgcm_vault import AESGCMVault
   cfg = json.load(open("/root/wa.json"))      # token, phone_id, app_secret, display_number (mode 600)
   cfg |= {"verify_token": secrets.token_urlsafe(32), "template": "twai_notification", "template_lang": "en"}
   with SessionLocal() as s:
       AESGCMVault(s).put("whatsapp/cloud", json.dumps(cfg)); s.commit()
   PY
   shred -u /root/wa.json
   ```
   Check `app/vault/aesgcm_vault.py` (`put`) and `app/db/session.py` first: the session/commit details may
   differ. Show the owner the verify token once, privately; they need it in step 4.
3. **Check against Meta** (Graph API, token as a header, never in a URL or log): the phone number ID answers
   (`GET /<phone_id>?fields=display_phone_number,verified_name,quality_rating`), the template
   `twai_notification` is APPROVED (`GET /<waba_id>/message_templates`), and the app is subscribed
   (`GET /<waba_id>/subscribed_apps`).
4. **Owner re-verifies the webhook**: developers.facebook.com > app > WhatsApp > Configuration > Webhook > Edit:
   URL `https://tw-ai.in/v1/whatsapp/webhook`, verify token from step 2 > Verify and save. The **messages**
   webhook field must be subscribed (easy to miss). An unsigned POST to the webhook should then get 401/403
   instead of 503 (`scripts/recovery_status.sh` reports it).
5. **Link numbers again**: admin first (approval buttons go only to linked admins): app > Settings > WhatsApp >
   enter number > send `LINK <code>` to the bot > send "hi". Watch `/var/log/ai-platform/gateway.log` for
   errors (never log message text).
6. Update `docs/recovery/LOG.md`, then run `scripts/recovery_status.sh --push`.

## Other open items (waiting on the owner)
1. ~~`mail/notify`~~ done 2026-12-18 (Gmail alert account, app password). Never
   use the official mailboxes (`mail/contact`, `mail/career`, `mail/finance`) without asking.
2. Add the team under Users (each sets their own password on first sign-in).
3. Proxy VPS for agents' web traffic: `PROXY_SSH`, `PROXY_SSH_PORT`, key at `/root/.ssh/proxy_vps`.
4. ~~Android signing key~~: the Android app is **shelved** (owner, 2026-12-18): phones use WhatsApp and the website. Nothing is published, so the website offers no download; the code stays. Don't publish, sign or generate a key unless the owner revives it.
5. Backups (**owner decided 2026-12-18: set up once everything else is done, when the owner says so**). Destination: the **owner's laptop**, as a physical copy, over SSH: the nightly backup (`/var/backups/ai-platform/*.tar`: database dump incl. the vault, MinIO files) **and** `.env` (+ `/root/.cloudflared/`). Plan: the laptop pulls (it is behind NAT; it already reaches the server by SSH), with a key limited to the backup folder; `.env` copied encrypted (gpg passphrase only the owner knows) and kept apart from the database copies; laptop disk encryption on; test a restore. Ask the laptop's OS first.: both an off-server copy of `.env` (`VAULT_MASTER_KEY` unlocks the vault) and off-server database backups via `BACKUP_DEST` (rclone crypt remote). Until then nightly backups stay on this server. Also ask the
   owner to keep a copy of `.env` off the server: losing it is why the old data can't be read.
6. Prepaid credit tracking: `.venv/bin/python -m scripts.llm_credit set <USD from the Console>`.
7. Optional vault secrets: `search/tavily` or `search/serper` (`oauth/google` and `youtube/api` done 2026-12-18),
   `oauth/microsoft`.
8. Optional cleanup: Docker was installed during the first wrong attempt and is unused (no containers or
   volumes). `docker-compose.yml` still names a MinIO image that can no longer be pulled.

## Things learned in the rebuild
- `main` is the old Docker/GPU version. The newest branch is `claude-api-migration` (contains all others).
- MinIO has no free binaries or images any more: `scripts/install_server.sh` builds it from source.
- OpenTelemetry 1.46 broke imports (`LoggingHandler`): capped at `<1.46` / `<0.67` in `pyproject.toml`.
- A Cloudflare dashboard token (`cloudflared tunnel run --token ...`) decodes to account ID, tunnel ID and secret:
  written as a credentials JSON + config so `start_native.sh` and the watchdog manage the tunnel.
- After a fresh database: `alembic upgrade head`, `scripts.seed_departments`, then `scripts.init_db --admin-pass`.
