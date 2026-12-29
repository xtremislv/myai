# Branches and recent changes

A map of the branches and what each adds, so they can be pulled and merged in the right order.
Update this file whenever a new branch is cut.

## Branch map

```
main                 6ee1b2e  first commit (the original Docker-based platform)
 └─ server-native-setup   +42 commits  (runs natively on the GPU host, tw-ai.in; everything since 2026-11-02)
     └─ android-app        +5 commits  (Android app, phone APIs, download + self-update; server-native-setup merged in)
         └─ claude-api-migration  (Claude through the Anthropic API, no-GPU server setup and migration scripts)
             └─ whatsapp-bot  (the assistant on WhatsApp: linking, replies, result page, notifications, approvals)
             └─ server-recovery  (rebuild after the 2026-12-17 disk loss: OpenTelemetry pin, recovery log)
                 └─ obscura-browser  (agents browse in Obscura first, Chromium as the fallback)
                     └─ whatsapp-otp  (OTPs sent on WhatsApp go into the page, never to the model)
                         └─ payments  (card form, payment frames, Pay buttons and UPI QR on WhatsApp, company cards)
                             └─ gadget-ratings  (the assistant reads the team's Gadget Rating catalogue)
                                 └─ audit-fixes  (fixes for the 2026-12-29 security and bug audit)
                                     └─ shorts-scout  (scouts from competitors' YouTube Shorts, with the matching reel)
                                         └─ whatsapp-queue  (WhatsApp messages sent during an answer wait in line)
                                             └─ login-link  (secure login form, by link on WhatsApp; department logins)
                                                 └─ signin-fix  (the agent uses the login form and may press Sign in)
```

`android-app` contains all of `server-native-setup` (merged in on 2026-11-10), so folding it back is a
fast-forward as long as nothing new lands on `server-native-setup` first.

| Branch | Based on | What it is | Status |
|---|---|---|---|
| `main` | — | Original platform | Owner's rule: don't push to it directly |
| `server-native-setup` | `main` @ 6ee1b2e | The platform as deployed on the server (tw-ai.in) | Live on the server |
| `android-app` | `server-native-setup` @ 83e5e06 (merged) | Android app + device sign-in and push APIs | Live on the server since 2026-11-10 |
| `claude-api-migration` | `android-app` @ cefbdbc | Claude as the model (`LLM_PROVIDER=anthropic`), install/migrate scripts for an 8 vCPU / 16 GB no-GPU Ubuntu server | Live on the Claude server since 2026-11-17 |
| `server-recovery` | `claude-api-migration` @ 4a767dc | Rebuild after the server lost its disk: `docs/recovery/LOG.md` | Live checkout since 2026-12-17 |
| `obscura-browser` | `server-recovery` @ 3c52fbe | Agents' browser: Obscura first, Chromium fallback (`docs/OBSCURA.md`) | Live 2026-12-23 |
| `whatsapp-otp` | `obscura-browser` @ eece1f8 | One-time codes on WhatsApp typed into the page without the model (`docs/WHATSAPP.md`) | Live 2026-12-23 |
| `payments` | `whatsapp-otp` @ 5952eb1 | Paying: secure card form (app and WhatsApp link), frames, Pay / Cancel on WhatsApp, UPI QR, company cards approved by Accounts | Live 2026-12-23 |
| `gadget-ratings` | `payments` @ 0c6b8f0 | Tool `gadget_ratings`: the team's Gadget Rating catalogue and scores, read-only | Live from 2026-12-24 to 2026-12-29 |
| `audit-fixes` | `gadget-ratings` @ 8e808d0 | Fixes for the audit of 2026-12-29 (`tests/test_audit_fixes.py`, `docs/recovery/LOG.md`) | Live 2026-12-29 (14:53 to 15:52) |
| `shorts-scout` | `audit-fixes` @ 96f9d4b | Scouts from competitors' YouTube Shorts that ask for the matching Instagram reel; competitor fix | Live 2026-12-29 (15:52 to 16:45) |
| `whatsapp-queue` | `shorts-scout` @ fc24fbb | WhatsApp: messages sent while one is being answered wait in line (`app/whatsapp/lanes.py`) | Live 2026-12-29 (16:45 to 16:52) |
| `login-link` | `whatsapp-queue` | Signing in to sites: secure login form (app and WhatsApp link), saved to the person's or the department's logins (`app/loginform.py`, `app/deptlogins.py`) | Live 2026-12-29 (16:52 to 17:06) |
| `signin-fix` | `login-link` | The browser's messages lead to the login form instead of "agents never sign in"; the Sign in button works after it | **Live checkout since 2026-12-29 17:06** |
| `instagram-scout` | `audit-fixes` @ 96f9d4b | The same through Meta's Instagram API; the owner doesn't want the API for now | Parked, not for merging |
| `whatsapp-bot` | `claude-api-migration` @ cdcd0e6 | The assistant on WhatsApp (Cloud API): `docs/WHATSAPP.md` | New 2026-11-17 |

## `whatsapp-bot` (2026-11-17): what changed

The assistant on WhatsApp through Meta's Cloud API; inert until the vault secret `whatsapp/cloud` exists.
Setup and decisions: `docs/WHATSAPP.md`.

- New: `app/whatsapp/` (`cloud.py` API + signatures, `links.py` linking/keys/result page, `format.py`, `bot.py`),
  `app/api/routes_whatsapp.py` (webhook, `/v1/me/whatsapp`, `/v1/whatsapp/page/<token>`), `/r/<token>` page in
  `app/main.py`, migration `0014` (`whatsapp_links`), `docs/WHATSAPP.md`, `tests/test_whatsapp.py`.
- Changed: `context.channel` + `tools_for` (WhatsApp: `WHATSAPP_PRIVATE_TOOLS`, no `PERSON_PRESENT_TOOLS`, in
  `packs.py`); `execution` keeps `user_key` unset on WhatsApp; `routes_chat._before_the_model(remember=)`;
  hooks in `service.notify`, `approvals.create`, `router.resolve_approval`, `privacy.erase_user`, scheduler
  housekeeping (`purge_pages`); Settings card and result page in `app.js`/`style.css`; `PUBLIC_APP_URL` setting.

## `claude-api-migration` (2026-11-16): what changed

Moving off the GPU host: Claude through the Anthropic API instead of Gemma on vLLM, on an ordinary Ubuntu 24.04
server. Runbook: `docs/MIGRATION_CLAUDE.md`. With `LLM_PROVIDER` unset (= `vllm`) everything behaves as before,
so the branch can be merged before the move.

- New: `app/llm/anthropic_backend.py` (OpenAI-shaped messages/tools ⇄ Messages API, thinking
  settings, prompt caching), `scripts/install_server.sh`, `scripts/migrate_export.sh`, `scripts/migrate_import.sh`,
  `scripts/env_set.py`, `deploy/systemd/ai-platform-native.service`, `deploy/systemd/ai-platform-backup-native.service`,
  `docs/MIGRATION_CLAUDE.md`, `tests/test_llm_claude.py`, `tests/test_migration.py`.
- Changed: `app/llm/client.py` (dispatch to Claude; usage log records the model), `app/config.py` (`LLM_PROVIDER`,
  `ANTHROPIC_API_KEY`, model-manager settings (`LLM_*_MODEL`, `LLM_TIER_TARGETS`, `LLM_MONTHLY_BUDGET`, ...), `LLM_THINKING`, `LLM_EFFORT`, `LLM_BACKGROUND_CONCURRENCY`),
  `app/llm/governor.py` (no vLLM metrics with Claude), `app/health.py` (`/readyz` checks the API key),
  `scripts/start_native.sh` (no vLLM with Claude, `stop`, `TUNNEL_OFF`, `SCHEDULER_OFF`, `STT_DEVICE`/`STT_MODEL`
  from .env, Prometheus without the vLLM job), `scripts/watchdog.sh` + `scripts/public_urls.sh` (`TUNNEL_OFF`),
  `scripts/generate_env.py` (`--provider anthropic`), `scripts/llm_cost.py` (actual Claude spend),
  `pyproject.toml`/`Dockerfile` (`anthropic`), `.env.example`; `backup.sh`/`restore.sh` made executable.
- Claude Code on the new server: `docs/CLAUDE_CODE_SERVER.md` (background, setup, processes, rules),
  `scripts/setup_claude_code.sh` + `deploy/claude-code/memory/` (memory seeds, no secrets), `.claude/settings.json`.
- Model manager (`app/llm/model_manager.py`): Haiku/Sonnet/Opus/Fable per call, monthly mix ceilings 50/35/10/5%,
  50,000 INR budget with admin alerts (scheduler) and economy mode, `GET /v1/admin/llm-usage`, Prometheus gauges.
- No migration, no Android change.

## `android-app` (2026-11-10): what changed

One commit, 9ac9e9b, "Add the native Android app and the phone APIs it needs".

**Server (needs a migration and a gateway restart when deployed):**
- New: `app/devices.py`, `app/push.py`, `app/api/routes_devices.py`, `migrations/versions/0009_device_sessions.py`
  (table `device_sessions`), `tests/test_devices.py` (18 tests).
- New endpoints: `POST /v1/auth/device/login`, `POST /v1/auth/device/refresh`, `GET|POST /v1/devices`,
  `DELETE /v1/devices/{id}`, `PUT /v1/devices/{id}/push`, `GET /v1/app/config`.
- Small hooks in existing files (nothing removed or renamed):
  - `app/db/session.py`: `DeviceSession` model.
  - `app/main.py`: registers `routes_devices`.
  - `app/reminders/service.py`: `notify()` sends a content-free push.
  - `app/request_manager/approvals.py`: pushes when an approval is created or decided.
  - `app/api/routes_chat.py`: pushes when a streamed reply or confirmation finishes (`_run_and_relay(..., bind=)`).
  - `app/api/routes_auth.py`: admin password reset signs the person's phones out.
  - `app/privacy.py`: erasing a person deletes their phones.
- Optional vault secret `push/fcm` (Firebase service-account JSON) turns push on; optional env `PUSH_PROXY`.

**Android app:** the whole `android/` folder (Kotlin, Jetpack Compose). Build with `cd android && ./gradlew assembleDebug`.
`android/app/google-services.json` (Firebase) is deliberately not committed.

**Download and self-update (2026-11-10):** `scripts/publish_android.sh` publishes a signed APK into
`ANDROID_RELEASE_DIR`; the website offers it (Settings, sign-in page) and the app updates itself
(`android/.../update/`). Signing key in `~/.config/twai-android/` (back it up). See ANDROID_APP "Publishing".

**Docs:** `docs/ANDROID_APP.md` (new), plus short additions to `README.md`, `CLAUDE.md`, `docs/USER_GUIDE.md` §6b.

**Verified 2026-11-10:** `./gradlew assembleDebug` builds as committed (JDK 17, SDK platform 35, AGP 8.7.3), and
every one of the 46 API calls in `data/Api.kt` matches a server route and method. The app has not yet been run on a
phone against tw-ai.in. `server-native-setup` (Help card, UI asset tagging) is merged in; 648 tests pass.
Deployed 2026-11-10 (live checkout on `android-app`, migration 0009); 1.0.70 published the same day.

**2026-11-13:** 1.0.70 crashed right after sign-in on Android 13+ (old `androidx.fragment` from `biometric`; see
docs/ANDROID_APP.md "Tests, crash reports and debugging"). Fixed, plus: response bodies read off the main thread,
crash reports (`POST /v1/app/crash`, needs a gateway restart), Robolectric tests, and the app restyled like the website.

## `server-native-setup` (2026-11-02 → 2026-11-10): what changed since `main`

42 commits. In short: runs natively on the vast.ai GPU host without Docker. Other changes:
- Gemma 4 with tool calling.
- Specialist agents (web search, browser, scraping, mail).
- Private chat with web access.
- Files, reminders and digests.
- Documents from templates.
- Shopping with a live browser and personal/work orders.
- Google/Microsoft mail sign-in.
- A Python sandbox and dashboards.
- Big-file summaries.
- Background research jobs.
- Sharing.
- The TW-ai redesign.
- Auto-start and watchdog.
- Served at tw-ai.in through a named Cloudflare tunnel.

`git log --oneline main..server-native-setup` lists every commit. `docs/SESSION_WRAPUP.md` and `docs/HANDOFF.md`
have the details.

## How to pull and merge

**Get the branches on another machine (or the server):**
```bash
git fetch origin
git switch android-app              # or: git switch -c android-app --track origin/android-app
```

**Deploy android-app on the server** (it's server-native-setup plus the phone APIs):
```bash
cd /root/myai
git fetch origin && git switch android-app && git pull
.venv/bin/alembic upgrade head      # 0009: device_sessions
kill $(cat /var/log/ai-platform/gateway.pid); scripts/start_native.sh
curl -s https://tw-ai.in/v1/app/config
scripts/publish_android.sh "First release"   # the website offers it from then on
```

**When the app is tested, fold it into server-native-setup** (fast-forward, no merge commit, no conflicts):
```bash
git switch server-native-setup && git pull
git merge --ff-only android-app
git push origin server-native-setup
```

**Bringing everything into main** (only if and when you decide to; main is protected by your rule):
```bash
git switch main && git pull
git merge --ff-only server-native-setup     # after android-app is in it
```

If `--ff-only` ever refuses, someone committed to the target branch in the meantime. Then use
`git merge android-app` (or rebase), and run `.venv/bin/python -m pytest tests/ -q` before pushing.

**Windows note:** a Linux tool may report files under `tests/` as modified when the only difference is CRLF vs LF
line endings. `git diff --ignore-cr-at-eol --stat` shows no real change in that case. Don't commit those.
