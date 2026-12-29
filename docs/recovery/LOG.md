# Server recovery log

Started 2026-12-17. Live stats: `docs/recovery/STATUS.md` (`scripts/recovery_status.sh --push` refreshes it).

The E2E server running tw-ai.in broke and its disk was lost: code checkout, `.env`, Postgres, MinIO, the
vault, logs, Cloudflare tunnel credentials, the proxy SSH key and the Android signing key were all gone. There
was no off-server backup (`BACKUP_DEST` was empty). This file records the rebuild. No secrets here.

## What was restored
- Same machine type: E2E, Ubuntu 24.04.4, 8 vCPU / 14 GB / 140 GB, no GPU.
- Code: `claude-api-migration` @ 4a767dc (the newest branch, which contains every other branch), checked out at
  `/root/myai`. Git push uses a repo-local credential helper (`/root/.config/git/myai-credentials`).
- `scripts/install_server.sh` ran clean: Postgres 16, Redis, MinIO **built from source**
  (`RELEASE.2025-09-06T17-38-46Z`, Go 1.26.10), cloudflared, Grafana/Loki/Alloy/Prometheus, `.venv`, Chromium,
  sandbox, Whisper (CPU), 4 GB swap, systemd units (`ai-platform.service`, nightly backup timer).
- New `.env` from `scripts/generate_env.py --native --provider anthropic --domain tw-ai.in
  --grafana-domain grafana.tw-ai.in`, so **all secrets are new**: `JWT_SECRET`, `VAULT_MASTER_KEY`, DB, Redis,
  MinIO, Grafana. A new `ANTHROPIC_API_KEY` was added and checked against the API.
- Database created and migrated to `0014`; departments seeded (6 departments, 164 policies).
- `scripts/start_native.sh status`: every service up, including `claude-api`; `/readyz` ready.
- **Tunnel restored:** the owner gave a dashboard token for the existing tunnel. It was turned into
  `~/.cloudflared/<tunnel-id>.json` (credentials) and `~/.cloudflared/<tunnel-id>.yml` (tw-ai.in → :8000,
  grafana.tw-ai.in → :3000), with `CF_TUNNEL=<tunnel-id>`: without `cert.pem` cloudflared can only run a tunnel
  by its ID, not its name. DNS was untouched. https://tw-ai.in/ui/ and https://grafana.tw-ai.in answer 200.
- Admin account `admin` created with `scripts/init_db.py`; sign-in checked. Password and recovery code are
  with the owner only.
- Tests: 896 passed, 13 skipped (Postgres integration). Ruff clean.

## Fixes needed to rebuild
- **OpenTelemetry 1.46 (2026-12-04) removed `LoggingHandler`** from `opentelemetry.sdk._logs`, so the gateway
  and scheduler crashed on import. `pyproject.toml` and `Dockerfile` now cap OpenTelemetry at `<1.46` (and the
  instrumentation packages at `<0.67`), the line the service last ran on.
- Docker images of MinIO can no longer be pulled (quay.io answers 401, Docker Hub `minio/minio` denies all
  pulls). The native setup doesn't use them; `docker-compose.yml` still names the quay.io image.

## Lost for good
All users, private chats, work requests, approvals, files, reminders, scouts and vault secrets. The
old `VAULT_MASTER_KEY` is gone, so even a found backup can't be decrypted without the old `.env`.

## Still to do (needs the owner)
1. Vault secrets on the Credentials page: `mail/notify` first (alerts, welcomes), then optional
   `whatsapp/cloud`, `push/fcm`, `youtube/api`, `search/tavily` or `search/serper`, `oauth/google`,
   `oauth/microsoft`.
2. **WhatsApp:** see the WhatsApp section below.
3. Proxy VPS for agents' web traffic: `PROXY_SSH`, `PROXY_SSH_PORT`, key at `/root/.ssh/proxy_vps`.
4. Android signing key `~/.config/twai-android/release.jks`. Without the old one, installed apps refuse updates.
5. `BACKUP_DEST` (an rclone crypt remote), and a copy of `.env` kept off the server.
6. Prepaid credit: `.venv/bin/python -m scripts.llm_credit set <USD>`.

## WhatsApp (checked 2026-12-17)
Not working yet. The webhook `https://tw-ai.in/v1/whatsapp/webhook` is reachable but answers 503 "WhatsApp is
not set up on this server": the vault secret `whatsapp/cloud` was lost with the old vault, and `whatsapp_links`
is empty (every number must be linked again). Meta's side (app, number, `twai_notification` template, webhook
URL) should still exist. Needed from the owner: permanent system-user token, phone number ID, app secret, bot
number. Then: save the secret with a new verify token, re-verify the webhook in Meta (and check the **messages**
field is subscribed), link the admin's number first (approval buttons go to linked admins only).

## Timeline (2026-12-17, IST)
- 19:34 Repo cloned; server found empty (no Docker, no data, no backups, no GPU).
- 19:35-19:45 First tried `main` in Docker: wrong branch, and MinIO images can't be pulled. Removed (no data).
- 19:50 Switched to `claude-api-migration` (newest; contains every branch). `scripts/install_server.sh` ran;
  MinIO built from source.
- 20:05 New `.env`, database created and migrated (0014). Gateway and scheduler crashed: OpenTelemetry 1.46.
  Pinned below 1.46; everything up.
- 20:15 Anthropic key added and checked; `/readyz` ready. Departments seeded. Tests 896 passed, 13 skipped.
- 20:13-20:20 Cloudflare tunnel restored from a dashboard token; tw-ai.in and grafana.tw-ai.in answer 200.
- 20:30 Admin account created; sign-in checked.
- 20:40 WhatsApp checked: needs the Meta credentials (above).

## 2026-12-18
- 10:55 Admin password reset from the server (the owner did not have it); new recovery code given to the owner. Neither is recorded anywhere.
- 11:20 Notification mailbox `mail/notify` saved in the vault (Gmail alert account, app password; IMAP and SMTP sign-in checked). Test alert sent to the admins. The admin has no email in Settings yet, so admin alerts go to the alert mailbox itself.
- 11:45 Google sign-in client `oauth/google` saved (Web application client, redirect https://tw-ai.in/v1/me/mailbox/oauth/google/callback). Google accepts the client and the redirect address; Gmail sign-in from Settings > Mailbox is available again. A real sign-in by a person is still to be tried.
- 14:20 WhatsApp configured: vault `whatsapp/cloud` saved (system-user token that never expires, phone number ID of +91 70370 34441 "Techwiser", CONNECTED, quality GREEN; app secret checked; new verify token). Meta's webhook for the app was still set to https://tw-ai.in/v1/whatsapp/webhook, active, with `messages` subscribed, so it was not re-verified. Webhook now: unsigned 401, bad verify token 403, correctly signed 200 (tested on :8000; Cloudflare blocks Python's user agent with error 1010). Not checked: the `twai_notification` template (needs the WhatsApp Business Account ID). Next: link the admin's number.
- 14:41 YouTube Data API v3 key saved as vault `youtube/api` (one search call checked). Used by youtube_search/youtube_channel/youtube_video and scouts; own channels TechWiser and GadgetWiser come from the built-in default.
- 14:46 WhatsApp "hi" failed with InvalidTag: vault `system/notes-key` had been made at 19:51 on 2026-12-17 under the install's first `.env`, whose `VAULT_MASTER_KEY` was replaced at ~20:05, so it could not be decrypted. With the owner's approval it was deleted (and 3 leftover notifications for a non-existent user `u2`); the app made a new notes key under the current master key. Encrypt/decrypt and the WhatsApp chat key checked. Lesson: after replacing `.env`, check that every vault entry still decrypts.
- 15:22 Android app shelved by the owner: WhatsApp and the website cover phones. No APK is published (the website hides the download and the app card), no devices are signed in; code kept, signing key and `push/fcm` dropped from the open items.
- 16:20-17:05 Scouts checked. The YouTube connection works (API search, results page, video match per product). TechWiser Instagram (the only scout after the rebuild) judged 30 products between 12:02 and 14:07, before the `youtube/api` key was saved at 14:41: no video was looked up, yet each counted against the 30-a-day budget, so all 30 were stored "below" (none passes without a video unless it scores 8) and every round since searched and spent tokens without judging anything. Fixed: a round with no YouTube key, or with the day's budget used up, is now skipped before searching (`scout._nothing_to_judge`). The 30 finds judged without a video are still stored as "below"; re-judging them waits for the owner. Judging resumes tomorrow.
- 16:40 The scheduler log held the YouTube API key in 226 request lines (httpx logs URLs at INFO; the gateway log and Loki had none). Lines redacted, `httpx`/`httpx2` set to WARNING in `scripts/scheduler.py`, scheduler restarted. The owner should rotate the key.
- 16:50 CI's test job had failed on every push since the rebuild: 6 tests (voice, department mailbox, WhatsApp `show_person`) reached the real database instead of their own. Now each uses its own test database; the suite passes with the real database unreachable. 897 passed, 13 skipped, lint clean.
- 17:20-17:32 With the owner's go-ahead the 30 finds judged without a video were deleted, and a round was run by hand: 10 products judged with reference videos looked up, 5 new finds (e.g. a foldable electric kettle with a 14.5M-view video, a balancing bird with 21M). The pipeline works end to end.
- 19:00-19:45 By the owner's decision, the YouTube key, the WhatsApp settings and the Google sign-in client moved from the vault to `.env` (`YOUTUBE_API_KEY`, `WHATSAPP_*`, `GOOGLE_OAUTH_*`; Microsoft sign-in likewise when it's added), so a non-technical admin can't change or delete them on the Credentials page. The page now refuses those names and says they're set on the server. Values were copied without being shown, checked identical, the services restarted, then the three vault entries were deleted. Checked live: webhook 401 unsigned / 403 wrong verify token / 200 signed, Google sign-in starts, YouTube answers.
- 19:18 The gateway also logged YouTube request URLs with the key (6 lines, after a YouTube search in chat). HTTP client loggers are now quiet in every process (`observability.quiet_http_clients`); the log file was redacted and a Loki delete request filed for those lines (Loki applies it within ~24 h). Rotate the YouTube key.

## 2026-12-23
- Checked the server after 5 days: all services up, nightly backups since 2026-12-19 (on this server only). Not
  logged here before: the team's accounts exist now (6 users) and 5 WhatsApp numbers are linked. WhatsApp
  notifications fail since 2026-12-20 with Meta error 132001 (template `twai_notification` not found for the name
  or language): the template check below is still open.
- Obscura added as the agents' browser by the owner's decision, built with stealth, Chromium kept as the fallback
  (`docs/OBSCURA.md`, branch `obscura-browser`, now the live checkout). Built as user `obscura` from v0.2.9
  (`scripts/install_obscura.sh`), service `obscura` on loopback with a token, `BROWSER_ENGINE=obscura` and
  `OBSCURA_CDP_TOKEN` in `.env`. Checked live: Amazon/Reliance Digital stay in Obscura (Chromium gets 403 at
  Reliance Digital and Croma), YouTube and Ultraprolink move to Chromium, request guard and private-address
  refusal work. Tests 910 passed, 13 skipped, lint clean.
- OTPs on WhatsApp (owner's request): the agent refused to type OTPs (by design, `sensitive_reason`) and the secure
  box and live browser exist only in the app, so WhatsApp sign-ins with an OTP stopped. New: `ask_person_for_code`
  asks on WhatsApp and the bot types the person's reply into the field before triage, so the code never reaches the
  model, history or logs (`app/whatsapp/codes.py`, docs/WHATSAPP.md). The app's secure box now also marks the field
  so snapshots show "(filled)". Checked in real Chromium and Obscura: a code field and a row of six one-digit boxes
  are filled and the agent sees only "(filled)" (Obscura has no `maxLength` property: the attribute is read). Branch
  `whatsapp-otp`, live since the gateway restart at 17:25 (all services up, readyz ready). Tests 916 passed, 13 skipped, lint clean.
- Payments (owner's request: the assistant refused to pay or enter card details). Causes: card fields sit in the
  payment gateway's frame, which page snapshots didn't read; on WhatsApp there were no cards, no Pay step and no
  QR. New, branch `payments`: snapshots and actions reach frames with a form; a secure card form
  (`ask_person_for_card`) in the chat, or by link on WhatsApp, with saved cards or a new one (saved if ticked;
  CVV never stored); Pay / Cancel buttons on WhatsApp; `show_payment_qr` for UPI; the company's cards for work,
  added and used by Accounts, each payment approved by Accounts (no longer the admin). Checked in Chromium and
  Obscura: card fields, month/year dropdowns, a form inside a cross-site frame (Chromium; Obscura can't fill in
  frames and moves to Chromium) and the QR picture. Not tried against a real payment gateway. Tests 932 passed,
  13 skipped, lint clean. Live since the gateway restart on 2026-12-23 (all services up, readyz ready).

## 2026-12-24
- Gadget Rating connected (owner's request): the assistant can list, search and open the gadgets the team saves and
  scores on gadget-rating.netlify.app, in every chat incl. WhatsApp (tool `gadget_ratings`, branch `gadget-ratings`).
  Its API is read-only, so adding and rating stay on the website. The key includes each person's own scores and notes.
  Checked against the real service (24 gadgets, 10 unrated). Tests 938 passed, 13 skipped, lint clean.

## 2026-12-29
- Audit of 15 security findings and 33 bugs (pasted by the owner): all checked against the code; all are real, S6 was
  partly by design; the owner chose a confirmation. Branch `audit-fixes`, live since 14:53 that day. What changed for people:
  - The person who sends Accounts an order sees "handled", not the assistant's answer (it could hold Accounts' data);
    the member who processed it writes to them from the inbox. The run is told the request comes from outside.
  - A company payment needs another Accounts member than the one who raised it, once Accounts has two active members.
  - Approved work runs only if the requester still has an active account in the department, with the roles held now.
  - After a restart, interrupted approvals, inbox tasks and WhatsApp messages are reported to the people, never re-run.
  - Files: old versions and the trash no longer fill the 500 MB (they have a limit of their own, 1.5 GB in all).
  - Sites are told apart with the Public Suffix List (`app/browsing/sites.py`); saved details are typed on https only.
  - A chat message sorted as work waits for "Send as work" or "Keep private" (app and WhatsApp; owner's choice for S6).
    Until then it is kept encrypted for a day and nothing is stored, logged or audited as work.
- Limits that remain: an address may still carry up to 100 characters after private data was read (S4), and S1's run
  still has Accounts' tools (mail and payments wait for approval).
- Two tests failed near a month's end (budget projection): they now run on a fixed date.
- Checked: full suite, Postgres tests on a throwaway Postgres, races (vault key, WhatsApp files, card carry-on, slots)
  with 8 threads on real Postgres and Redis. Not tried: a real payment page, WhatsApp delivery, the live site.
- 15:10 The owner had the scout "TechWiser Instagram" renamed to "GadgetWiser Scout" (name only: settings, finds and
  schedule kept; its file is now `Scout/GadgetWiser Scout.xlsx`, the old file is left in place).
- Branch `shorts-scout` (live since 15:52, below): scouts with method "shorts". The owner first wanted Instagram read with a signed-in
  browser (declined: against Instagram's terms), doesn't want Meta's API for now, and chose Shorts plus asking for the reel.
  483 Shorts of Beebom (328) and Sillycorns (155) fit the rule. Tried on 8 real Shorts without saving: 4 without a product
  skipped, one judged to the end (about 20 s of searching per product).
- Found on the way: "@beebomco, @SillycornsMedia" on one line was remembered as Sillycorns alone, so the scout lost
  Beebom after 2026-12-18. Fixed in the same branch (`coverage.resolve`, `scout.clean_settings`).
- 15:52 `shorts-scout` went live by the owner's go-ahead: database dumped first
  (`/var/backups/ai-platform/pre-shorts-scout-20261229.dump`, on this server only), gateway and scheduler restarted between scout
  rounds, migration 0015 applied. Checked: all services up, readyz ready, the website serves the new page, webhook 401 unsigned.
  Tests 1032 passed, 14 skipped, lint clean. No scout with method "shorts" exists yet; no round has run on the new code yet.
- GitHub CI's test job had failed since `audit-fixes` was pushed: two of its tests wrote to the server's real work folder
  (`/var/lib/ai-platform/work`), which works here as root but not on GitHub's machine. Every test now gets a `WORK_DIR` of
  its own (`tests/conftest.py`). Tests only: nothing in the app changed, no restart needed.
- The scout "TechWiser Instagram" (method "shorts", its preset) was created in Research and turned on by the owner's go-ahead.
- 16:33 Prepaid credit tracking turned on with the balance the owner gave (alerts to the admins at $10 and $5 left).
- Branch `whatsapp-queue` (owner's request; live since 16:45, gateway restarted, no migration): WhatsApp messages sent while one is being answered wait in line
  (up to 10) instead of "send this again". Messages written before a Pay, work-or-private, code or screenshot question stay
  on hold until the person answers it. In memory only: a restart loses them and the person is asked to send them again.
- Branch `login-link` (owner's request; live since 16:52, gateway restarted): signing in to sites through a secure login form, by link on WhatsApp.
  Personal logins go to the person's saved details (one tap each time), work logins to the department's own vault (typed in
  with no tap, except in inbox tasks). No migration. Also: after the company card form on WhatsApp the note now goes on as Accounts'
  work instead of being sorted again. Tests 1056 passed, 14 skipped, lint clean; the form and the typing tried in real
  Chromium with made-up logins. Not tried: a real site's sign-in, Obscura, WhatsApp delivery.
- Branch `signin-fix` (live since 17:06, gateway restarted): the owner reported that the bot still said signing in isn't allowed. Two causes: the browser tool's
  own messages ("Agents never sign in for people", "never enter passwords") ended the task instead of leading to the login form, and
  the Sign in button was refused as a form submit even after the login was entered. Now the messages name the form, and only the Sign in /
  Log in / Continue / Next / Submit button of the form just filled, on the same site, may be pressed without approval. Checked with a
  real sign-in on a public practice site (the-internet.herokuapp.com, its published demo login) in Obscura and Chromium. Tests 1057
  passed, 14 skipped. Google refuses sign-ins from automated browsers: not worked around.
