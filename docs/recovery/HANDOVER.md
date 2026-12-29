# Handover for the next session (written 2026-12-17, updated 2026-12-18)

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
- Tests: 899 passed, 13 skipped. Lint clean. GitHub CI green again since 2026-12-18 (tests no longer touch the
  real database).
- Scouts: "GadgetWiser Scout" (called "TechWiser Instagram" until 2026-12-29) runs every 40 min; a round with no YouTube key or no video lookups left is skipped.

## Since 2026-12-23
- Live checkout is branch **`signin-fix`** (since 2026-12-29 17:06; = `whatsapp-queue` + `login-link`, the secure login form), built on `shorts-scout`
  (to go back: check out `shorts-scout` and restart the gateway; no migration), built on `audit-fixes`, built on `gadget-ratings` (2026-12-24; = `payments` + the `gadget_ratings` tool: the team's Gadget
  Rating website, read-only, key `GADGET_RATING_API_KEY` in `.env`; pasted in chat, so rotate it with the others).
- Below it, branch **`payments`** (= `whatsapp-otp` + paying: card form, payment frames, Pay / Cancel and
  UPI QR on WhatsApp, company cards for Accounts; CLAUDE.md "Payments"). Below it **`whatsapp-otp`** (OTPs on
  WhatsApp typed into the page without the model, docs/WHATSAPP.md). Below it, **`obscura-browser`** (= `server-recovery` + Obscura). Agents browse in Obscura first,
  Chromium when a page fails there: `docs/OBSCURA.md`. Off switch: `BROWSER_ENGINE=chromium` in `.env` + restart.
- WhatsApp notifications fail with Meta error 132001 since 2026-12-20 (template not found): item 2 below is urgent.

- Branch **`shorts-scout`** (live since 2026-12-29 15:52): scouts from competitors' YouTube Shorts (1M+ views, older than 180
  days) to products available in India, with the matching Instagram reel added by a person (page or WhatsApp). The scout itself is
  not made yet: in Research, make "TechWiser Instagram" from its preset. To go back: `alembic downgrade 0014` first (drops saved
  reel links), then check out `audit-fixes` in `/root/myai` and restart the gateway and the scheduler.
- Branch **`audit-fixes`** (live 2026-12-29 14:53, now part of `shorts-scout`): fixes for an audit of 15 security findings and 33 bugs (LOG
  2026-12-29). To go back: check out `gadget-ratings` in `/root/myai` and restart the gateway and the scheduler (not during a scout
  round). No migration, no new packages. Includes "Send as work / Keep private" before
  any chat message becomes work, in the app and on WhatsApp (S6, owner's choice).
  The shelved Android app doesn't know this question: its buttons fail there, but typing "work" or "private" works.

## Start here next session (left by the owner on 2026-12-18 evening)
1. **Rotate keys** (owner): the YouTube key (it was in the logs), plus the GitHub token, Anthropic key and tunnel
   token pasted in chat on 2026-12-17. Update `.env` / the credential and tunnel files, restart, check.
2. **WhatsApp**: link the admin's number, then check the `twai_notification` template (section below).
3. **Scouts** (offered, not yet asked for): the same product under a store-prefixed name ("Geeklane FlexiKettle" vs
   "FlexiKettle") is judged twice and costs a video lookup; `key_of`/`_seen` could ignore store names.
4. The rest of "Other open items" below (team accounts, proxy VPS, credit, backups last).

## Secrets on this server (never print, commit or send them)
| What | Where |
|---|---|
| Settings and keys (`ANTHROPIC_API_KEY`, `VAULT_MASTER_KEY`, DB/Redis/MinIO/Grafana passwords, `CF_TUNNEL`; since 2026-12-18 also `YOUTUBE_API_KEY`, `WHATSAPP_*`, `GOOGLE_OAUTH_*`) | `/root/myai/.env` (600). Restart after changing (`scripts/start_native.sh`) |
| Alert mailbox, people's mailboxes, notes key | the vault (Credentials page shows `mail/notify` only) |
| Cloudflare tunnel credentials and config | `/root/.cloudflared/<tunnel-id>.json` and `.yml` (made from a dashboard token; no `cert.pem`, so the tunnel is run by ID) |
| GitHub token for pushing | `/root/.config/git/myai-credentials` (repo-local credential helper) |
| Obscura CDP token (`OBSCURA_CDP_TOKEN`) | `/root/myai/.env` |

The owner pasted the GitHub token, Anthropic key and tunnel token in chat on 2026-12-17: remind them to rotate
them, then update `.env`, the credential file and the tunnel files.
The YouTube API key was written to the scheduler and gateway logs on 2026-12-18 (fixed, lines redacted): rotate it
too, then update `YOUTUBE_API_KEY` in `.env` and restart.

## WhatsApp (set up 2026-12-18)
Settings are `WHATSAPP_*` in `.env` (moved out of the vault by the owner's decision, 2026-12-18). The webhook answers
401 unsigned, 403 to a wrong verify token and 200 when signed; Meta's webhook was still pointed at tw-ai.in with
`messages` subscribed. Still to do:
1. **Link numbers**: admin first (approval buttons go only to linked admins): app > Settings > WhatsApp >
   enter number > send `LINK <code>` to the bot > send "hi". Watch `/var/log/ai-platform/gateway.log` for
   errors (never log message text).
2. Check the template `twai_notification` is APPROVED (needs the WhatsApp Business Account ID:
   `GET /<waba_id>/message_templates`, token as a header, never in a URL or log).
Full guide: `docs/WHATSAPP.md`.

## Other open items (waiting on the owner)
1. ~~`mail/notify`~~ done 2026-12-18 (Gmail alert account, app password). Never
   use the official mailboxes (`mail/contact`, `mail/career`, `mail/finance`) without asking.
2. Add the team under Users (each sets their own password on first sign-in).
3. Proxy VPS for agents' web traffic: `PROXY_SSH`, `PROXY_SSH_PORT`, key at `/root/.ssh/proxy_vps`.
4. ~~Android signing key~~: the Android app is **shelved** (owner, 2026-12-18): phones use WhatsApp and the website. Nothing is published, so the website offers no download; the code stays. Don't publish, sign or generate a key unless the owner revives it.
5. Backups (**owner decided 2026-12-18: set up once everything else is done, when the owner says so**). Destination: the **owner's laptop**, as a physical copy, over SSH: the nightly backup (`/var/backups/ai-platform/*.tar`: database dump incl. the vault, MinIO files) **and** `.env` (+ `/root/.cloudflared/`). Plan: the laptop pulls (it is behind NAT; it already reaches the server by SSH), with a key limited to the backup folder; `.env` copied encrypted (gpg passphrase only the owner knows) and kept apart from the database copies; laptop disk encryption on; test a restore. Ask the laptop's OS first.: both an off-server copy of `.env` (`VAULT_MASTER_KEY` unlocks the vault) and off-server database backups via `BACKUP_DEST` (rclone crypt remote). Until then nightly backups stay on this server. Also ask the
   owner to keep a copy of `.env` off the server: losing it is why the old data can't be read.
6. ~~Prepaid credit tracking~~ on since 2026-12-29. After each top-up: `.venv/bin/python -m scripts.llm_credit set <USD from the Console>`.
7. Optional: `search/tavily` or `search/serper` (Credentials page); Microsoft sign-in (`MICROSOFT_OAUTH_CLIENT_ID` in `.env`).
   Google sign-in and YouTube are done (2026-12-18, `.env`).
8. Optional cleanup: Docker was installed during the first wrong attempt and is unused (no containers or
   volumes). `docker-compose.yml` still names a MinIO image that can no longer be pulled.

## Things learned in the rebuild
- `main` is the old Docker/GPU version. The newest branch is `claude-api-migration` (contains all others).
- MinIO has no free binaries or images any more: `scripts/install_server.sh` builds it from source.
- OpenTelemetry 1.46 broke imports (`LoggingHandler`): capped at `<1.46` / `<0.67` in `pyproject.toml`.
- A Cloudflare dashboard token (`cloudflared tunnel run --token ...`) decodes to account ID, tunnel ID and secret:
  written as a credentials JSON + config so `start_native.sh` and the watchdog manage the tunnel.
- After a fresh database: `alembic upgrade head`, `scripts.seed_departments`, then `scripts.init_db --admin-pass`.
