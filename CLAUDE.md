# CLAUDE.md — orientation for Claude Code sessions

**After the 2026-12-17 rebuild, read `docs/recovery/HANDOVER.md` first** (state, secrets' locations, next steps).

**On the Claude-API server read `docs/CLAUDE_CODE_SERVER.md` first** (background, setup, processes, owner's rules), then
**`docs/SESSION_WRAPUP.md`**: the current state, the owner's requirements, capabilities, architecture,
limitations and next steps in one place. `docs/HANDOFF.md` has the detailed history of each change.

## What this is
Self-hosted AI platform: vLLM-served local LLM (26B/A4B MoE default, Nemotron-switchable) on a rented
aiccloud.in GPU, FastAPI gateway, LangGraph orchestrator (single, team, and `agents`: a supervisor over research/browser/mail/booking
specialists with real web search, scraping and a headless browser in `app/browsing/`), app-managed AES-GCM vault,
deny-by-default ACL (with owner-only `$self` data), a Request Manager (department routing, quotas,
approvals, NSFW + order-forwarding guards), and OpenTelemetry → Prometheus/Loki/Grafana.

## Key docs
- `docs/HANDOFF.md` — state + next steps + limitations (start here)
- `docs/PROGRESS_AND_ROADMAP.md` — phased plan; §5 = department/data schema
- `docs/SERVER_SETUP.md` — deploy on aiccloud.in
- `docs/USER_GUIDE.md` — how users send requests
- `ARCHITECTURE.md` — design

## Conventions
- All model calls go through `app/llm/client.chat()` in the OpenAI message/tool shape. `LLM_PROVIDER=anthropic`
  sends them to Claude via `app/llm/anthropic_backend.py` (converts the shape; never replays thinking blocks;
  never sends temperature); the move to a no-GPU server is `docs/MIGRATION_CLAUDE.md`.
- Access control source of truth: `app/departments/packs.py` (grants → ACL via `registry.py`, which also
  removes built-in rows packs.py dropped). Don't hand-write ACL rows. A department's mail and documents are for
  its members only: never add `"admin" in roles` shortcuts, and never give the admin role a department's data.
- Departments: `account, hr, logistics, researcher, superuser, admin`. Governed entrypoint: `POST /v1/request`.
- Every tool is ACL-gated and listed in `DEPARTMENT_TOOLS` (`app/orchestrator/tools.py`).
- Keep logic testable without infra (inject `runner`/`quota`; back stores with a Session). Tests:
  `.venv/bin/python -m pytest tests/ -q` (Windows: `./.venv/Scripts/python.exe`) (no GPU/Redis/Postgres needed); lint: `ruff check .`.
- Metrics go in `app/observability.py`. Models live in `app/db/session.py`; after changing one, run
  `alembic revision --autogenerate -m "..."` (a test fails if models and migrations differ).
- Critical tools are listed as `tool:<name>` in `critical_resources` in `packs.py`. They pause in the graph
  (`run_tool` in `app/orchestrator/nodes.py`) until approved. Code above that interrupt re-runs on resume,
  so it must have no side effects.
- Web and browser access goes through `app/browsing/netguard.py` (public addresses only). Committing browser
  clicks and sending mail are critical tools (`browser_commit`, `send_mail`). Wrap web/mail text with `untrusted()`.
- Never use a client `thread_id` as a checkpoint key directly; use `scoped_thread()`, or `private_thread()`
  for `/v1/chat`.
- Private chat text is encrypted per user (`app/vault/user_keys.py`). Keep conversation text out of `str`
  fields on `AgentState`: PostgresSaver stores those as plain JSON, skipping encryption.
- Attachment text goes to the model through `app/orchestrator/context.py`, never graph state: state is
  checkpointed forever, and attachments must be gone after 3 days.
- The web UI is plain files in `app/web/`, served at `/ui/` under a strict CSP: no inline scripts or styles,
  no third-party assets. The token stays in JS memory because it can open private chats; a reload renews it
  from the HttpOnly `tw_session` cookie (Path `/v1/auth/session`, SameSite=Strict, `x-tw-session` header).
  Never put the token in localStorage or a readable cookie.
- Person-to-person sharing goes only through `app/sharing.py` (`share_with`): Accounts (`NOTE_ONLY_ROLES`) may
  send notifications only, never files, and `sharing.screen`/`crucial` must pass; at work, same department only.
- Chat work runs through `routes_chat._run_and_relay` (own thread, one run per chat via `app/inflight.py`,
  run ids and outcomes for `followRun` in app.js). Never start work inside a streaming generator.
- `tests/test_postgres.py` runs only with `POSTGRES_INTEGRATION=1` and a throwaway `POSTGRES_DSN`.
- `/v1/chat` is the one chat box. `guards.triage` sorts each message, defaulting to private. Private messages
  have `PRIVATE_TOOLS`: read-only web, plus the person's OWN mailbox and the official mailboxes of their own
  departments (members only, ACL-checked; `_mailbox` makes the agent ask which when unclear), files and
  reminders; no logging or audit of content; only content flagged as explicit or illegal leaves them,
  reported to hr + admin. Work runs through the Request Manager, apart from the encrypted chat because an
  approver must resume it without the user's key. There is one admin, whose finance activity as work is
  reported to accounts (`guards.notify_accounts`). A user's `roles` can hold several departments.
- Personal files (`app/storage/userfiles.py`) are encrypted with the person's chat key, which tools get from
  the `user_key` context var (`app/orchestrator/context.py`) during a private run, never from state. Work file
  tools use `app/storage/deptfiles.py` (ACL-checked, `shared/<department>/` by default, undo copies in `_versions/`).
- `ALWAYS_CRITICAL` in `packs.py` (`send_mail`, `delete_file`, `browser_commit`) pauses in every department and
  in private chat. In private chat the person confirms for themselves (`/v1/chat/threads/<id>/confirm`,
  `execution.resume_private`); a new message instead of confirming declines it.
- Reminders and notifications (`app/reminders/`) are encrypted with the notes key in the vault
  (`app/vault/notes.py`), because the scheduler (`scripts/scheduler.py`) must read them while the owner is away.
- Mailboxes a person configures are `guarded`: public addresses on mail ports only (`connector.check_servers`).
- Once a conversation has read mail or files, web tools refuse long URLs/queries (`_leaks` in `tools.py`).
- After changing the triage prompt, run `scripts/eval_triage.py` (cases in `tests/eval/triage_cases.jsonl`).
- The single agent is shown only the tool groups a message needs (`app/orchestrator/toolsel.py`); a new tool must be
  in a group in `toolsel.GROUPS` (or is always shown). After changing groups or the sorting prompt, run
  `scripts/eval_toolgroups.py`. Never log the groups of a private message.
- Templates (`app/documents/`): fill with the sandboxed Jinja env in `engine.py` only (never a plain
  `jinja2.Template`: templates come from users). Company templates are work-only; private chat uses the
  person's own templates and attachments (`attachment_files` context var).
- The UI renders model text with `md()` (app.js), which builds DOM nodes; never use innerHTML for model or page text.
- UI look: tokens at the top of `style.css` (light + dark, dark repeated under `:root[data-theme="dark"]`); use
  `mi(name)` for icons (add paths to `MI` from Material Symbols Outlined 400), `heading(title, text, {eyebrow})`
  for page titles, and only show real data (no mock status or features from the design files).
- Saved details (`app/wallet.py`) are private-chat only, encrypted with the person's key; tools fill them into
  pages via `Browser.fill_value` with a site check, and must never return values to the model.
- Website sign-ins (owner, 2026-12-29) go through `ask_person_for_login` (`app/loginform.py`, `routes_login.py`): personal
  logins from the person's saved details, work from the department's (`app/deptlogins.py`, key
  `system/dept-logins-key/<department>`, members only, never shown, typed without asking except in inbox tasks). Never
  type a password with `browser_type` or ask for one in a chat.
- Personal purchases stay private (`guards.triage` drops an action on a private route); `browser_commit` in private
  chat uses `web:commit-private` and is always confirmed by the person. Sign-in/OTP/payment are the person's, via
  the live view (`routes_browser.py`); snapshots hide sensitive field values (`_MARK_JS`).
- `OUTBOUND_PROXY` is for agents' web traffic only (fetch, search APIs, Chromium); keep internal traffic direct.
- Browser engines (owner, 2026-12-23; docs/OBSCURA.md): with `BROWSER_ENGINE=obscura` a session opens in Obscura
  (stealth, loopback CDP with `OBSCURA_CDP_TOKEN`) and `Browser._act`/`_move` move it to Chromium when a page fails
  there or the person asks (`browser_open(engine=...)`). New page actions go through `_act`; a move never repeats
  the failed step (commits need a new approval). Never log page addresses; Obscura runs with `RUST_LOG=off`.
- Payments (owner, 2026-12-23): card fields are often in a gateway's frame: `Browser._marks` lists controls of frames
  with a form (refs from `FRAME_REF_BASE`), `_element` finds them, and a fill passes if the frame's site or the page's
  is allowed. Cards are entered only through the card form (`ask_person_for_card`, `app/cardform.py`,
  `routes_card.py`, `Browser.fill_card`): never type a card or CVV with `browser_type`, never store a CVV, never
  return a value to the model. Work uses the company's cards (`app/companycards.py`, owner `dept:account`, key
  `system/company-wallet-key`), Accounts members only; `browser_commit` in the account department is approved by
  Accounts, not the admin (`approvals.may_decide`). On WhatsApp the final click waits for the person's Pay button
  (`bot._ask_to_pay`), UPI goes through `show_payment_qr`.
- Mailboxes may be signed in with OAuth (`app/mail/oauth.py`, secret `"auth": "oauth"`): always build
  `MailConfig.from_secret(raw, name=<vault name>)` so refreshed tokens are saved back. App clients are
  `GOOGLE_OAUTH_*` / `MICROSOFT_OAUTH_*` in `.env`.
- Agent code runs only through `app/sandbox.py` (as `nobody`, no network, copies of files). Never `exec` model
  code in the gateway. Dashboards are JSON specs checked by `app/dashboards.py` and drawn by `renderDashboard`
  (app.js); they ride on the final assistant message via `context.with_dashboards`, never in a `str` state field.
- Data bigger than the context goes through `app/bigsummary.py` (`summarize_large`): parts in a private temp
  folder under `WORK_DIR`, always deleted; never put the whole text in a prompt or in graph state.
- Forum/code-host research goes through `app/browsing/community.py` (official APIs/feeds only; honour 429s,
  never retry around a rate limit or disguise the client). Long work runs as a job (`app/jobs.py`) via
  `web_research` (`app/research.py`) or `start_background_task` (`app/background.py`, no critical or
  person-present tools); results are saved with `_save` and announced with `JOB_STARTED`.
- Web tools must never pass a block/CAPTCHA page off as content (`extract.block_reason`, `tools._readable`).
  `scripts/check_connectivity.py` shows what this network lets through; it changes over time.
- **Shelved 2026-12-18 (owner): phones use WhatsApp and the website; don't publish or sign the app unless the owner revives it.** The Android app (`android/`, docs/ANDROID_APP.md) signs in as a device (`app/devices.py`, `routes_devices.py`):
  only a hash of the rotating refresh part is stored, and the chat key is wrapped by the device secret the server never
  keeps. Pushes (`app/push.py`, vault `push/fcm`) carry no content, only a type and ids: never put reminder, mail or
  chat text in `push.wake(...)`. Revoke devices when a chat key changes (`devices.revoke_all`).
- Service credentials (owner, 2026-12-18): the YouTube key, WhatsApp settings and the OAuth app clients live in
  `.env` (`Settings`), never the vault: the Credentials page refuses those names (`routes_admin.IN_ENV`). HTTP client
  loggers stay at WARNING (`observability.quiet_http_clients`): request URLs can carry keys.
- Gadget Rating (owner, 2026-12-24; `app/browsing/gadgetrating.py`, tool `gadget_ratings`): the team's separate rating
  website, read-only API, key `GADGET_RATING_API_KEY` in `.env`. Everyone, every chat (`RATING_TOOLS`, ACL
  `gadget_ratings:*`), in no `toolsel` group so it is always shown. APIs that take a key in a header go through
  `fetch.get_json` (no redirects), never `fetch()`, which resends headers to the redirect's host.
- WhatsApp (`app/whatsapp/`, docs/WHATSAPP.md): linked numbers only; the bot's conversation key is derived from the
  notes key (`links.chat_key`), never the person's own, so `execution` leaves `user_key` unset when `context.channel`
  is "whatsapp" and `tools_for` drops person-present tools and the person's own data. A new tool that needs the
  person at a screen goes in `PERSON_PRESENT_TOOLS`. Never log message text; the webhook checks Meta's signature.
  The WhatsApp browser uses scope `whatsapp` (`logins.EPHEMERAL_SCOPES`: no saved logins in or out) and shows pages
  through `show_person` (`packs.WHATSAPP_ONLY_TOOLS`, left out of the app by `tools_for`). OTPs (owner, 2026-12-23):
  `ask_person_for_code` + `app/whatsapp/codes.py`; `bot._code_step` runs before triage, so a code never reaches the
  model, history or logs; keep it first for text messages, and fill codes only with `fill_value(..., secret=True)`. Photos and video frames
  reach the model only through `context.attachment_images` (+ `with_attachments`), never graph state; media decoding
  goes through `app/whatsapp/media.py` (ffmpeg as `nobody`, limits, `-protocol_whitelist file`). A blocked page is
  reported with `extract.block_kind`/`blocked_advice`; the playbook is `nodes.BLOCKED_HINT`.
- After changing `android/`, commit and run `scripts/publish_android.sh "notes"` so the website offers it and installed
  apps update themselves (`--required` if old apps would break). Never sign with another key than
  `~/.config/twai-android/release.jks`: phones refuse the update.
- Getting unstuck (owner, 2026-11-18; `RESCUE_ENABLED`): stuck = the last 2 rounds of tool calls all failed
  (`nodes.stuck_signals`). Once per request: `RESCUE_NOTE` (diagnose, search web/forums for a fix, another route; never
  bypass a block), the web/forum tools, `RESCUE_ROUNDS` more rounds, and `model_manager.escalated` for `RESCUE_STEPS`
  calls of the stuck agent only (a specialist's report ends it): one tier up from the model really in use
  (`rescue_tier`: to Opus; Fable only from Opus and under INR 25 spent by the request; nothing over INR 50 or when the
  month is over budget). `request_spend` adds up a request's cost. On WhatsApp, specialists and the supervisor get the
  WhatsApp instructions, and booking/ordering requests run as the single agent (`bot.whatsapp_mode`). An API failure
  (529/5xx/429/timeout) before any words were streamed is retried once on `FALLBACK_TIER` (`client._fallback`).
- Popups (2026-11-18): page snapshots run `_OVERLAY_JS` after `_MARK_JS`: a popup's text and controls come first
  (`popup_note`; clickable divs in it get refs, an icon in its top corner is '× close'), the rest is marked (behind the
  popup), and `show_person` won't send a screenshot while one covers the page (unless `popup_ok`). Popup steps like
  'Continue booking' / 'Accept' are `SAFE_CLICK`, paying never is.
- Purchases go to Accounts only when the person said they're for work (`guards.says_work`: the message or their last
  two); otherwise triage keeps them private and the assistant asks "personal or work?".
- Security audit 2026-11-18 rules: every password or recovery-code check goes through `attempts.guarded(...)`
  (`app/auth/attempts.py`: per account+address, account, address; Redis with in-process fallback) and
  `security.password_matches` (a missing user still costs a bcrypt check). IMAP folder names go through
  `connector._mailbox_arg` and searches through `_quote`/`_search`: control characters never reach a command line.
  `/metrics` listens on `METRICS_HOST` (127.0.0.1). `/v1/*` answers default to `Cache-Control: no-store`.
  JWTs use HS256/384/512 only. Chat messages are capped at `routes_chat.MAX_MESSAGE_CHARS`.
- Instagram (owner, 2026-12-29): never signed in to or scraped by the server, and the owner doesn't want its API for now
  (an unused version is on branch `instagram-scout`). Scouts with `method: "shorts"` (`scout._shorts_round`) work from
  competitors' YouTube Shorts and ask people for the matching reel (`ScoutFinding.reel_url`; `app/whatsapp/scouts.py`).
  Videos already looked at are the `queries` of the scout's rounds.
- Audit 2026-12-29 rules: log a failure in someone's work with `observability.where(e)`, never `logger.exception` or
  `exc_info=True` (messages quote content). A new tool that can return private data goes in `PRIVATE_DATA_TOOLS`; one
  that returns strangers' text in `OUTSIDE_TOOLS`. A department task's `result` is for its members only. Compare sites
  with `browsing/sites.site_of`; type secrets only after `wallet.insecure` passes. Server keys are made with
  `AESGCMVault.create`, never get-then-put. A chat message sorted as work is never sent on before the person taps
  "Send as work" (`app/sortask.py`, `routes_chat._before_the_model`; app and WhatsApp); the answer names the waiting
  question, so a client can't skip the sorting or its safety check. An interrupted approved action is reported, never run again.

## Build-now vs build-on-server
Pure code/config is built & tested here; GPU bring-up, real model/weights, TLS/DNS, load/security testing
happen on the server (see HANDOFF §3 and PROGRESS_AND_ROADMAP §10).
