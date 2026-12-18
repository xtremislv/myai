# Session wrap-up: state of the platform on 2026-11-17

> **2026-12-17: the server lost its disk and was rebuilt from scratch on branch `server-recovery`.** All data and
> secrets are new; the tunnel is back (tw-ai.in live again, 2026-12-17). Read `docs/recovery/HANDOVER.md`
> first (next steps, WhatsApp plan), then `docs/recovery/LOG.md`: where it disagrees with the rest of this file, it is right.

Read this first in the next session. It is the short, current picture. `docs/HANDOFF.md` has the detailed
history of each change, `CLAUDE.md` the coding conventions, `docs/SERVER_SETUP.md` the setup steps.
`ARCHITECTURE.md` and `docs/PROGRESS_AND_ROADMAP.md` are older (they assume Docker); where they disagree with
this file, this file is right.

- **Moved (2026-11-17):** tw-ai.in now runs on the no-GPU server (E2E Networks, India; 8 vCPU / 14 GB / 140 GB,
  Ubuntu 24.04) with Claude through the Anthropic API (`LLM_PROVIDER=anthropic`). Live checkout `/root/myai` on branch
  **`claude-api-migration`**, started by systemd `ai-platform.service`; nightly backup timer active (02:30 IST, still
  on-server only: `BACKUP_DEST` empty). Runbook used: `docs/MIGRATION_CLAUDE.md` (rehearsal + `--final` cutover).
  The old vast.ai server has `TUNNEL_OFF=1` and `SCHEDULER_OFF=1`; keep it a few days for rollback, then stop renting.
  Bundles were shredded on the new server. Claude Code guide: `docs/CLAUDE_CODE_SERVER.md`.
  Model manager (`app/llm/model_manager.py`): Haiku/Sonnet/Opus/Fable per call, mix ceilings 50/35/10/5%, budget
  50,000 INR/month (owner's figure, read as rupees) with admin alerts at projected-over, 80% and 100%.
- **Latency on Claude (2026-11-17):** a message waits for two API round trips before its first word (Haiku triage +
  tool picking side by side, then Sonnet). The API is ~180 ms away and a new connection costs ~0.6 s, so calls share
  one HTTP/2 connection kept 5 minutes (`anthropic_backend._http_client`, warmed by /readyz each minute). Opus (asked
  for by words like "compare", "analyze", "plan") always thinks, so its start is slower.
- **Prompt caching (2026-11-17):** only the automatic breakpoint (after each request's unique tail) was sent, so every
  call wrote and none read. Now also explicit breakpoints on the system prompt (with tools) and on the latest user
  message before its `[Now: ...]` stamp (`anthropic_backend.params`/`_mark_history`). Check reads in
  `llm_usage.jsonl` ("cached"); a different tool-group mix still misses the system entry.
- **Mail speed and full text (2026-11-18):** summaries waited 38-65 s before the first model call (llm_usage.jsonl):
  one IMAP FETCH per email, 256 KB each. Now emails are read by structure (`app/mail/imapparse.py`, BODYSTRUCTURE):
  one small FETCH for headers + structure, then only each email's text part, whole (up to 2 MB), never attachments;
  a server without BODYSTRUCTURE falls back to the raw email. Summaries get up to 20,000 characters per email (was
  3,000). `open_mail` shows the whole text (60k-character parts: `part=2`...), lists attachments with sizes, reads up to
  10 ids per call, and reads one attachment on request (`attachment=<name or number>`: PDF, Word, Excel, text,
  forwarded email; images can't be read). Signed-in IMAP connections are reused for 2 minutes
  (`connector._session`; test doubles are never pooled), all summary batches run at once (`summary.PARALLEL` 10), and
  urgent/to-do emails show as live steps (`summary.early_notes`). Not yet timed on a real mailbox.
  Access log masks secret query values (`observability.RedactQueryFilter`).
- **Prompt cache (2026-11-18):** tool rounds after a turn's first call read back only up to the person's previous
  message: the clock stamp was split off the latest message only while it was the last turn (`_mark_history`), each
  round shortened the previous round's results (`compact_tool_results`), and a minute ticking over changed the stamp.
  Now this turn's results stay whole (up to 80k characters), the stamp is split the same way every round and fixed
  per turn (`clock.turn_stamp`). Still open: a different tool-group mix between messages (toolsel) changes the
  tools at the very start, so the next message's first call misses everything; options in the 2026-11-18 session.
- **Security audit (2026-11-18):** fixed: IMAP command injection through line breaks in folder/search (mail tools),
  /metrics was public on port 9100 (now 127.0.0.1), no limit on wrong passwords (login, phone login, recovery,
  change-password, recovery-code, wallet reveal: `app/auth/attempts.py`) and timing showed which usernames exist,
  WhatsApp link codes now used up after 5 wrong tries, quadratic WhatsApp link regex, chat messages capped at
  200k characters, `/v1/*` no-store (and `/r/` really no-store), JWT algorithm allowlist. Not done (owner's call):
  username normalisation; SSH (root password login, firewall off: the owner said leave E2E ports alone); Cloudflare
  rate-limit rule and HSTS; rotating the WhatsApp verify token.
- **WhatsApp browser, screenshots, photos/videos, blocked sites (2026-11-18):** the agent has a background browser on
  WhatsApp (scope `whatsapp`, no saved logins) and `show_person` sends screenshots with up to 3 reply buttons; photos
  and videos sent to the bot go to Claude as pictures (video: 16 frames + Whisper words; ~₹2 a reel); blocked pages
  are classified (address/CAPTCHA/sign-in/busy) with a "try other sources first" playbook (District, PVR INOX for
  BookMyShow). Instagram links give caption + comments only (rendered page); the video must be forwarded. Sites
  guess the city from the proxy's address (abroad): the playbook says to pick the city first. Paying stays in the app.
- **Getting unstuck and an Indian browser (2026-11-18):** a stuck turn (2 failed steps, or 1 after 5 rounds) gets, once
  per request: one tier up (Sonnet->Opus, Opus->Fable, within the budget/mix rules), a brief to diagnose, search the web
  and forums (Reddit/Stack Exchange/GitHub) for a fix and take another route, the search tools and 4 more rounds;
  specialists too. Claude API failures (overloaded/5xx/429/timeout) are retried once on another model if no words were
  shown yet. The browser now has a location in India (BROWSER_LOCATION, default Noida) and en-IN/hi languages: District
  showed Hong Kong before (the proxy and this server are both Indian addresses; the browser had no location).
- **Recovery step tightened (2026-11-18, evening):** its first live run was a false alarm (BookMyShow blocked while
  District/PVR worked) and kept a WhatsApp booking on Fable for 6 minutes (~INR 160; stopped by a gateway restart, no
  reply sent). Now: stuck = last 2 rounds failed completely; 3 stepped-up calls of the stuck agent only; Opus first from
  the model in use; caps INR 25 (Fable) / INR 50 (any step-up) per request; WhatsApp instructions for specialists and
  supervisor; WhatsApp bookings run as the single agent. Replayed on the real request: never stuck.
  `RESCUE_ENABLED=false` on the server until the owner turns it back on. No way to cancel one running request except
  a gateway restart.
- **Popups and work purchases (2026-11-18, late):** District's "Introducing Best Seats" popup (blurred page, an × and
  "Continue booking" as plain divs) hid the seat map and the agent kept sending screenshots of it: popups are now
  detected and reported first with clickable controls, screenshots wait until they're gone, and popup steps are safe
  clicks. A personal WhatsApp movie booking had gone to the Accounts inbox (department task 1ba47072…, kind service):
  purchases now go to Accounts only when the person said they're for work (`guards.says_work`).
- **Prepaid credit alerts (2026-11-17):** `app/llm/credit.py`, `scripts/llm_credit.py`; balance set to $49.43 on
  2026-11-17 ($50 top-up minus $0.57 already spent). Reset it after every top-up. See CLAUDE_CODE_SERVER.md.
- **Scouts paused (owner, 2026-11-17):** all three `enabled=false`; resume from the Scouts page.
- Repo: GitHub `xtremislv/myai`. Never push to `main` (owner's rule). Branch map: `BRANCHES.md`.
- Android app: see `docs/ANDROID_APP.md`. **1.0.81** is published (2026-11-14: voice input via the server's Whisper,
  RECORD_AUDIO). 1.0.71 was published 2026-11-13. 1.0.70 crashed right after sign-in
  on Android 13+ (fixed in 1.0.71, see
  "Tests, crash reports and debugging" there); phones now send crash traces to the gateway log ("ANDROID CRASH").
- Tests: **778 passed, 13 skipped** (on `claude-api-migration`; `tests/conftest.py` forces the mocked model, so tests never call Claude) (`.venv/bin/python -m pytest tests/ -q`). The 13 skipped are the Postgres
  integration tests: they pass on a throwaway database (see "Gotchas"). Lint clean (`.venv/bin/ruff check .`).
- Triage eval on the real model: **450/450**, 0 personal messages sorted as work (`scripts/eval_triage.py`).

---

## 1. Resume in five minutes

```bash
cd /root/myai
scripts/start_native.sh status          # every line should say "up"; prints the public URLs
scripts/start_native.sh                 # (re)start anything that's down: safe to rerun
curl -s localhost:8000/readyz           # {"ready":true,...}
.venv/bin/python -m scripts.check_connectivity   # what the agents can reach right now
```

- **App (public):** **https://tw-ai.in/ui/** (fixed since 2026-11-10: named Cloudflare tunnel `tw-ai`, config
  `~/.cloudflared/tw-ai.yml`, `CF_TUNNEL` in `.env`; SERVER_SETUP 9b). Remove `CF_TUNNEL` to fall back to quick tunnels.
- **Grafana:** **https://grafana.tw-ai.in/** (user `admin`, password `GRAFANA_PASSWORD` in `.env`).
- **Logs:** `/var/log/ai-platform/<service>.log`; PIDs next to them.
- **Container restarts:** `/etc/rc.local` (copy of `deploy/native/rc.local`) runs `start_native.sh` at container
  start, and `scripts/watchdog.sh` restarts what goes down, emails the admin new links, and after every container
  start emails "back up after a restart" (with the tw-ai.in links) once all services are up, from `mail/notify` only
  (SERVER_SETUP "Auto-start"); alerts and welcome emails use the same sender. **Never use official mailboxes
  (`mail/contact`, `mail/career`, ...) for service mail, or touch them at all, without asking the owner.** Before that existed, an outage on 2026-11-04 (stopped ~16:58 UTC, back 20:36)
  left everything down until a manual start. Postgres recovers from WAL by itself; Redis only keeps its last RDB
  snapshot. vLLM takes ~2 min to load; a quick tunnel can need ~1 min to register (530 until then).
- **UI caching:** Cloudflare makes browsers keep static files for 4 h, so `/ui/` serves `index.html` with
  `app.js?v=<hash>`/`style.css?v=<hash>` (`app/main.py`, `_ui_page`); UI edits show on the next page load.
- **Prompt caching (speed):** every call carries ~6.4k tokens of tool definitions, and this GPU prefills only
  ~1,000 tokens/s, so a cache miss costs ~6-8 s and a hit ~0.5 s. Keep the system prompt identical between calls:
  the time goes on the latest user message at send time (`app/orchestrator/clock.py`, `place_clock`), never in the
  system prompt. The native gateway runs with `OTEL_TRACES_EXPORT=false` (Alloy has no trace backend).
- **Security fixes (2026-11-13):** data/log folders are root-only (`start_native.sh` re-applies `chmod 700`), and the
  code sandbox may read only its own folder and Python/system libraries (`app/sandbox.py`). Redis has a password
  (`requirepass` in /etc/redis/redis.conf = `REDIS_PASSWORD` in .env; redis-cli uses `REDISCLI_AUTH`). Tokens carry
  `sv` = `users.session_version`, bumped by a password change, recovery, admin reset and web sign-out (password change
  and recovery also sign out phones); browser sessions end 30 days after the password was entered. The Google mail
  callback only finishes in the browser that started it (`tw_oauth` cookie). Attachment text goes on the latest user
  message, not the system prompt (keeps the prompt cache).
- **Tool selection (2026-11-13):** the single agent sees only the tool groups a message needs
  (`app/orchestrator/toolsel.py`: web, mail, files, reminders, data, templates; sorted by a short model call that
  runs alongside triage), plus ungrouped/department tools, groups used in the last 3 turns, and groups it asks for
  with `more_tools`. Dispatch and ACL are unchanged. Answers ~35-45% faster. After changing its prompt or groups run
  `.venv/bin/python -m scripts.eval_toolgroups` (60 cases, 58/60 at release). No faster attention backend works on
  this GPU (FlashInfer/Flex/SDPA/fp8 KV all tested 2026-11-13): stay on Triton.
- **After code changes:** restart the gateway: `kill $(cat /var/log/ai-platform/gateway.pid); scripts/start_native.sh`.
  After changing `app/departments/packs.py`: `.venv/bin/python -m scripts.seed_departments`. After a model change in
  `app/db/session.py`: `alembic revision --autogenerate`, then `alembic upgrade head`.
- **Test accounts** for live end-to-end runs: `e2e_res` (researcher), `e2e_acct`, `e2e_logi`, `e2e_hr`, `e2e_none`
  (their password is in the owner's notes, not in the repo). Real accounts: `admin`, `techwiser`.

---

## 2. What the owner wants (motives and requirements)

**The goal:** a self-hosted AI assistant for a small company, running on one rented GPU, where each person has
one chat box that handles both their **private life** (encrypted, nobody else can read it) and **company work**
(routed to the right department, with approvals, audit and limits), and agents that actually *do* things: research
the web, read and answer mail, manage files, make documents from templates, set reminders, shop and order.

**Decisions the owner made (don't reverse without asking):**

| Area | Decision |
|---|---|
| Privacy | Private chat text kept forever, encrypted per person (only their password or recovery code unlocks it). Attachments deleted after 3 days. No logging or audit of private content. |
| Triage | One chat box; the model sorts each message. When unsure, it stays private. NSFW = explicit or illegal: blocked and that one message reported to HR + admin. |
| Department data | A department's official mailbox (finance@ = Accounts, careers = HR, contact@ = Admin) and its documents (shared files, templates, records) are for its members only: not the superuser department, and not the admin unless also a member (owner, 2026-11-04). Members connect their department mailbox under Settings. |
| Admin | Exactly one admin, who may approve their own requests. Accounts is notified of the admin's finance work. The admin can't read anyone's private chats, personal files, personal mail, mailbox logins or saved website logins. |
| Approvals | `initiate_payment`, `manage_bill`, `manage_order`, `book_service` always need approval. `send_mail`, `delete_file`, `browser_commit` always need a go-ahead: an approver at work, the person themselves in private chat. |
| Logins | No limit on failed logins (owner declined it). |
| Departments | `account, hr, logistics, researcher, superuser, admin`; a person can hold several; roles read from the DB on every request. |
| Department mailboxes in private chat | Members may read, summarize and send from their department's official mailbox in private chat too; sending is confirmed on a card that names the mailbox. With more than one mailbox and none named, the agent asks which (owner, 2026-11-04). |
| Private chat may use | Read-only web, the person's OWN mailbox, files, reminders and templates, product research, **personal shopping/ordering** (confirmed by the person). Never company data. |
| Files | Agents create/edit/move/restore freely (versions kept); deleting needs a go-ahead. |
| Reminders | In-app bell + browser pop-up, optional email, opt-in morning mail digest. |
| Alerts | Server alerts go to the admin's in-app bell. |
| Ordering | Every order asks **"personal or work?"** (agent asks first; the order card enforces it with "Personal: place it" / "Work: send to Accounts"). Personal orders use the person's **saved details** (logins, cards, UPI, addresses), encrypted with their key; only they can view them (after re-entering their password). The agent fills them into pages without seeing them, and only on the right site. Secrets that aren't saved, CVVs and OTPs are asked through a **secure box** in the chat (typed straight into the page). Work orders go to Accounts with company details. CVVs are never stored. |
| Mail setup | "Sign in with Google / Microsoft" (OAuth; the company's app clients are `GOOGLE_OAUTH_*`, `MICROSOFT_OAUTH_*` in `.env`), or address + app password (Gmail first, then the provider named by the domain). Outlook only via Microsoft sign-in. |
| Data | Agents may run Python (pandas/numpy) in a sandbox and show **temporary dashboards** under replies (owner, 2026-11-04). |
| Network | The owner rents a VPS in Mumbai and asked for the agents' web traffic to go through it (done). |
| Infra | Grafana on the server only. No Docker on this host (it's a container). |

---

## 3. Current status

| Thing | State |
|---|---|
| Host | vast.ai container behind aiccloud.in. Quadro RTX 8000 48 GB (Turing, CC 7.5). No Docker, no systemd. Disk 40 GB, **~4.3 GB free** on 2026-11-13 (watch it; `/tmp/pip-unpack-*` holds 1.4 GB of stale pip temp files the owner may delete). |
| Model | `google/gemma-4-26B-A4B-it`, AWQ/compressed-tensors INT4 (`cyankiwi/...qat-AWQ-INT4` in `/root/models/gemma-4-26b`), vLLM 0.32.0 in `/root/vllm-env`, `--dtype half`, Turing patch applied, **64k context** (`LLM_CONTEXT_TOKENS` must match), KV cache 683k tokens, `--max-num-seqs 16`, tool parser `gemma4`. |
| Speed | 1 chat ~73 tok/s; 16 at once ~15 tok/s each (215 total); first word < 0.6 s for ~1.5k-token prompts, ~7.6 s for 8k-token prompts. |
| Sandbox | `/opt/agent-sandbox` (system Python 3.10 + numpy, pandas) for `run_python`, run as `nobody`; install with `scripts/setup_sandbox.sh`. |
| Services | postgres, redis, minio, vllm, gateway, retention, **scheduler**, loki, alloy, prometheus, grafana, app-tunnel, grafana-tunnel, **proxy-tunnel**, **watchdog**: all started by `scripts/start_native.sh`. |
| Database | Postgres 16, migration **0013** (head, channel_videos + channel_syncs for scout coverage). |
| Network | Agents' web traffic goes through the owner's VPS (see §5.6). Without it this network poisons DNS and cuts many sites. |
| Backups | `scripts/backup.sh` works natively and was verified with `restore.sh --verify`; **no off-server destination set** (`BACKUP_DEST` empty), no schedule on this host. |

---

## 4. Capabilities (what a person can do today)

**Chat**
- One box; replies stream and render as formatted Markdown (tables, lists, links). Modes: `single` agent,
  `agents` (supervisor + specialists, chosen automatically for multi-step requests), `team` (on request).
- Live progress steps ("Searching the web for…", "Reading…").
- Attachments (text, PDF, Word, Excel): read for 3 days, encrypted.
- New chat shows "Recent chats" under the box (6 newest, "Show all", search); click to reopen.
- Files of any size: `summarize_large` splits them into parts (24k chars), condenses each, combines, and
  answers in chat, as a Word document, or as an Excel/CSV table of records (`app/bigsummary.py`).

**Research** (all departments with web access, and private chat)
- `web_search` (Tavily/Serper if a key is in the vault; else DuckDuckGo HTML → Bing RSS → Bing News → rendered
  Bing, keeping only relevant, reachable results), `news_search` (Bing News RSS; `source=` one outlet),
  `scholar_search` (arXiv + Crossref + PubMed), `fetch_page` / `scrape_page` (Chromium fallback for bot checks
  and JS pages; block pages reported as blocked), `weather` (Open-Meteo), interactive browser.
- Agents that only searched are made to open 2-3 sources before answering.
- **Forums and code hosts** (`app/browsing/community.py`, 2026-11-05): `forum_search` (Hacker News via Algolia
  incl. "Show HN" launches, Reddit, Lemmy, and ANY other site named in `sites=`: Discourse forums through
  their JSON, everything else through a site-limited web search), `read_thread` (any link: HN/Reddit/Lemmy
  threads with top comments, Discourse topics, GitHub READMEs, else the general page reader with its
  Chromium fallback), `github_search` (stars, created/pushed dates, topics; `created_after` for new projects).
  Reddit: its JSON/HTML answer 403 here, so without a key we read its public RSS, one request every 6 s,
  cached 15 min, and a 429 is reported (never retried around). Optional vault secrets: `reddit/oauth`
  (`{"client_id","client_secret"}` of an app from reddit.com/prefs/apps: official API with scores) and
  `github/token` (higher rate limit).
- **`web_research`** (`app/research.py`): a topic across many sites at once, in the background: finds
  sources (forums, any named domains, GitHub, 4 web-search phrasings, news), the model picks the most
  useful from their titles, reads up to 60 (4 at a time), extracts rows from each (bigsummary's row
  extraction), merges duplicates across sources and saves an Excel sheet ranked by how many sources
  mention each item, with links. `criteria=` (plus the person's own words) filters sources, rows and the
  final list. Live 2026-11-05: "android apps", 20 sources -> 58 apps in ~5 min.

**Gadget and product research** (2026-11-14, the owner's main research use)
- `gadget_search` (`app/browsing/stores.py`): ~20 Indian brand stores at once through Shopify's public storefront
  JSON (boAt, Noise, Portronics, Zebronics, Ambrane, UGREEN India, Stuffcool, Callmate, Wecool, Ultraprolink,
  Lifelong, Agaro = agarolifestyle.com, Bigsmall, Atomberg, Geeklane = geeklane.in, Sharge, Conceptkart, Instacuppa,
  Xech; DailyObjects via site-limited web search). Price, MRP, discount, stock, listing date, link; sorts, price
  filters, `days` for newest listings, `save=true` for a sheet. ~10 s for all stores. List: `GADGET_STORES` in .env.
  Left out: octor.in (now an unrelated blog). Shopify throttles bursts from this server (429
  "local_rate_limited", product `.js` pages most): answers cached 10 min; `product_page` falls back to the browser.
- `web_research` adds store products as rows (sites "all" includes `stores`; `sites="stores"` alone).
- Prompts (`PRODUCT_HINT`): brand stores first, then `product_search` (Amazon/Flipkart/Reliance), `product_page`,
  YouTube reviews. The research specialist now really has `product_search`/`product_page`.
- **Link check** (`app/orchestrator/links.py`): every final answer's links are compared with this turn's tool
  results; a link on a returned site that isn't one of them (Gemma shortens long Shopify links) is replaced by
  the closest real one.

**YouTube** (2026-11-14, `app/browsing/youtube.py`, official YouTube Data API v3, key = `YOUTUBE_API_KEY` in `.env`)
- The company's channels are **TechWiser** (`@techwiser`) and **GadgetWiser** (`@wisergadget`, chosen 2026-11-14: the
  `@gadgetwiser` handle is an empty channel); change them with `YOUTUBE_OWN_CHANNELS`. Agents call them "ours".
- `youtube_channel` (subs, views, latest uploads with views/day, Shorts vs long, engagement, upload pace; "ours" or
  any channel), `youtube_search` (video links + stats; order, days, channel), `youtube_video` (details, tags,
  description, top comments). Public numbers only: watch time, CTR, revenue and audience need the YouTube Analytics
  API with the channel owner's OAuth sign-in (not built). Quota 10k units/day, a search = 100; answers cached 10 min.
- `fetch_page` on a watch link also shows YouTube's shopping shelf (products with shop links), which the API lacks.
  Instagram and TikTok send everything to a login page from here.
- Questions about "our channel" triage as **work** (admin/researcher); other channels and topics stay private.

**Scouts: research that keeps running** (2026-11-14, `app/scout.py`, page **Scouts**, `routes_scouts.py`)
- A department's standing research task. The owner's two (Research), separate in everything (findings, runs,
  file, notifications, review lessons; all keyed by scout id, never mixed in a prompt):
  - **"TechWiser Instagram"** (was "Rare gadget finds"; old file `Scout/Rare gadget finds.xlsx` left in place):
    Reels brief, `count` rule, any 2 of the weighted criteria below, plus (owner, 2026-11-16) **"Orderable in India"
    required** (sold in India, or imported via `import_sites` ubuy.co.in / desertcart.in, or the maker ships here;
    each product gets an extra site-limited search), a **budget**: `price_cap` ₹1,00,000 (no ₹ price found = not
    kept), over `premium_from` ₹50,000 only with weighted score ≥ `premium_score` 7.5 and `premium_needs` (Multiple
    talking points, Camera wow) met; and **no video needed** (`require_video` off): a find without one needs
    `no_video_score` 8. Weight-0 criteria are yes/no checks and don't count towards N. `scout.recheck` re-judges
    unreviewed finds after rule changes (reuses stored videos, no YouTube quota); it was run on 2026-11-16.
  - A third scout, **"TechWiser YouTube"**, was made by the team on the Scouts page (score rule, like GadgetWiser).
- **Scouts in the chat** (2026-11-16, `app/orchestrator/scout_tools.py`, tool group `scouts`, Research tools and the
  research specialist): `scout_info` (all scouts, or one in full incl. learned rules and recent rounds),
  `scout_findings` (status/query/sort/max_price, review reasons), `update_scout` (JSON `changes`: settings keys,
  `criteria` by name with null = remove, `add_ideas`, `enabled`) is a **critical tool**: it waits for the admin on
  the Approvals page; `update_scout_precheck` refuses invalid changes before anyone is asked. Only the working
  department's scouts are reachable (`scout.allowed`, members only). Triage: the Research description names the
  scouts; adding a scouts sentence to `TRIAGE_PROMPT` itself broke "research files" cases (w11-w13), so don't.
  Eval: triage 566/570, 0 personal as work (miss: vague "which scout finds cost under 5000" stays private);
  toolgroups 62/64.
- **Scout evidence**: for market India each product also gets `product_search` (Amazon.in/Flipkart/Reliance, ₹
  listings); the judge counts only the exact product. Keyless web search is near-useless from the VPS right now
  (Bing gives the data-centre IP junk; DuckDuckGo hung ~136 s per search, now skipped 15 min after a failure or
  20 s wait, `search.DDG_WAIT/DDG_PAUSE`). ubuy.co.in and xech.com answered 429 to the VPS. **A Tavily/Serper key
  is the real fix** (next steps #3).
- Scouts page: Rounds card is last and folded by default; settings card's last section tidied.
- **Token use by task** (2026-11-16): `app/llm/client.py` tags every call with the app function that asked
  (`caller_task`, e.g. `scout.judge`), counts it in `llm_task_tokens_total{task,kind}` and appends counts only
  (never content) to `LLM_USAGE_LOG` (/var/log/ai-platform/llm_usage.jsonl, all processes).
  `.venv/bin/python -m scripts.llm_cost [--hours 24] [--by task]` prices it for Claude Opus 5.5 / Sonnet 5.5 /
  Haiku 5.5 (assumptions in its docstring). Measured: typical day ~2.4M input / 0.23M output tokens, ~90% scouts.
  **Scout waste:** rounds keep searching after the day's video lookups are used (GadgetWiser every 20 min,
  Instagram every 40): ~35K input tokens per round for nothing (owner not yet asked to fix).
- **Coverage and competitors** (2026-11-16, `app/coverage.py`, tables `channel_videos`/`channel_syncs`, migration
  0013): uploads of our channels (`own_channels`, "ours" = TechWiser 2,025 + GadgetWiser 146 videos) and each scout's
  `competitor_channels` are synced via the YouTube API at most daily (new pages until a known upload; views re-read
  weekly; first sync of ours ~90 units/2 min, Beebom + Sillycorns ~130 units/3 min). Each round: candidates whose
  distinctive words match our titles/descriptions go to the model (`already_covered`, same product, not same kind);
  covered ones are stored as below with source `covered: <url>` (not counted against daily lookups) and earlier
  `new` finds we covered since move below (`drop_covered_finds`). `hits_per_round` competitor hits (≥ `hit_views`
  1M, older than `hit_age_days` 180, taken in turn, non-product videos skipped) become searches for better or
  similar products (`from_hit`); such finds carry `competitor hit: ...` in `source`, an "Idea from" link in the UI and
  a comparison in the summary. TechWiser Instagram's competitors (owner, 2026-11-16): **@beebomco** (Beebom) and
  **@sillycornsmedia** (Sillycorns; `@sillycornmedia` is an empty look-alike). 568 hits at setup. Instagram itself
  can't be read, so "covered" = our YouTube videos incl. Shorts.
  - **"GadgetWiser"**: `score` rule, weights affordable 30 / everyday problem 25 / aesthetic 22 / looks one way,
    acts another 18 / fresh 15, pass mark 6.5, plus **"Available in India" required** (weight 0, met at 7); market
    "India" adds a "<product> price India" web search to the evidence. Presets: `scout.PRESETS`.
- Per scout: `brief` (who it's for, in every prompt), `market`, criteria with weight 0-100, "Met at" and a
  `required` flag (must be met under either rule). Every
  `interval_minutes` (default 120) the scheduler (`scripts/scheduler.py`, own thread per scout) runs a round:
  search ideas (round-robin + model's fresh ones) → YouTube results page, Reddit, gadget stores, web → specific
  products named by the model → **shortlist** of the most promising → per product a reference video (YouTube API,
  must really show it) + store/web evidence → each criterion scored 0-10.
- **Pass rule** (owner): `count` = at least `min_met` (2) criteria met, each met at its "Met at" score (7); or
  `score` = weighted average ≥ threshold and every criterion met. Criteria: daily use, multi-feature, transformation,
  rare find, unexpected function, camera wow, cool factor. All editable on the Scouts page; editing re-sorts the
  judged findings at once (`scout.rescore`); people keep/reject finds (rejections steer later searches), with an
  optional **reason** (`review_note`): `scout.lessons` feeds this scout's own kept/rejected finds and reasons into its
  idea, pick, shortlist and judge prompts, and `scout.learned_rules` has the model distil up to 60 reviews (reasons
  outweigh guesses) into 3-8 rules sent with every prompt, rewritten only when reviews change (cached in memory per
  scout), so it learns the team's taste. **Bug fixed 2026-11-16:** the Keep/Reject buttons read the reason box when the
  card was drawn, so every reason typed before 2026-11-16 was sent empty and is lost (the owner had given reasons for
  all 31 Instagram rejections). Each person can **mute** each scout
  (`scout_mutes`, `PUT /v1/scouts/{id}/mute`); the bell skips them for that scout only.
- The Scouts page never reloads itself (owner): rounds run in the background and new finds arrive as a
  notification; the page changes only on Refresh. Keep/Reject/reason/Mute update just that card or button.
- Everything judged is stored (`scout_findings`, statuses new/kept/rejected/below), so nothing is judged twice;
  rounds in `scout_runs` (migration **0011**). Report file `shared/<dept>/Scout/<name>.xlsx` (Findings, Below
  threshold, Runs, Settings) rewritten every round; department members get a bell notification for new finds.
- Access = the department's files ACL on `Scout/` (members only). YouTube budget: `daily_lookups` (30 each) video
  searches per scout per day (100 units each of the shared 10k: two scouts = 6k, the rest for chat). Run now on a paused scout runs one round, then pauses.

**Voice input** (2026-11-14): a mic button in the chat box on the website and in the Android app. The recording goes
to `POST /v1/voice/transcribe` (`routes_voice.py`: signed in, 12 MB, 20 a minute per person) → the local Whisper
service `scripts/stt_server.py` (127.0.0.1:8011, **Whisper large-v3-turbo** via faster-whisper on the GPU, ~2.3 GB,
~0.5 s for 11 s of speech; CPU int8 fallback). Text lands in the box to check and send (then the usual triage);
audio and text are never stored or logged. Android records AAC in the app (RECORD_AUDIO) and falls back to the
phone's recognizer if the mic can't be used. Setup: docs/SERVER_SETUP.md "Voice input".

**Sharing with colleagues** (2026-11-05)
- "Send this to sayan": `share_with` delivers a note and files to another user (notification + Files > Shared
  with me). Private chat: the sender confirms; work: same-department members only. Accounts: notifications
  only, no files, nothing crucial (patterns + model check). Nobody shares passwords, OTPs or card numbers.

**Long tasks in the background** (2026-11-05)
- `start_background_task` (`app/background.py`): any big task; the agent works alone for up to 30 tool
  rounds (no approvals/confirmations/live browser/wallet, no nested jobs) and saves a Word document, an
  Excel sheet or both. `save_table` saves a table the agent compiled as .xlsx/.csv.
- Every job (`app/jobs.py`, also mail_to_sheet) ends with the bell + browser pop-up; with `email=true` the
  result is emailed (from `mail/notify`) and with `remind_at` a reminder to look at it is set.

**Shopping**
- `product_search`, `product_page`. From this server (2026-11-04): Reliance Digital works to checkout;
  Flipkart search works but its product pages are blocked (429); Amazon and Croma block the browser. Blocked
  shops are reported as such, with a fallback to Reliance Digital and the shop's link for the person.
- A shopping specialist asks "personal or work?", fills the cart, signs in and pays with the person's **saved
  details** (`list_saved_details`, `fill_saved`: values never reach the model; logins only on their own site,
  cards/UPI only on known shops and payment gateways), asks for CVV/OTP/unsaved passwords through a **secure box**
  (`ask_person_for_secret`), and places the order with `browser_commit` after the Personal/Work card.
- `ask_person_to_browse` shows the **live browser** for CAPTCHAs and app approvals.
- Saved website sessions (cookies): private ones encrypted with the person's key; work ones in the vault.
- My account > **Saved details**: add/delete logins, cards, UPI IDs, addresses; "Show" needs the account password.

**Mail** (real IMAP/SMTP once a mailbox is connected)
- People connect their own mailbox under My account: **Sign in with Google** (paste back the 127.0.0.1 address
  the browser ends on) or **Sign in with Microsoft** (device code), logging in with XOAUTH2 and refreshing
  tokens automatically (`app/mail/oauth.py`); or address + **app password** (provider chosen from the address,
  `app/mail/providers.py`). The sign-in buttons stay grey until `GOOGLE_OAUTH_CLIENT_ID` / `MICROSOFT_OAUTH_CLIENT_ID` are in `.env`
  (docs/SERVER_SETUP.md "Mail sign-in"). Gmail answers a normal password with AUTHENTICATIONFAILED (explained to
  the person); Outlook refuses passwords entirely.
- `summarize_mail` (gist, action, deadline per email), read, search, open, mark, send (confirmed).
- **Counting by time** (2026-11-05): `read_mail`/`search_mail`/`summarize_mail` take `hours` (24 = last day):
  exact arrival time (IMAP INTERNALDATE), read and unread, every folder on Gmail minus sent/drafts. Before
  this, "how many emails in the last hours" made the agent call `summarize_mail`, which by default counts only
  UNREAD mail, and it told the admin contact@/career@ were empty. An empty unread-only result now says read
  mail may exist.
- Opt-in morning digest that also sets reminders for deadlines found in mail.

**Files and documents**
- "My files": encrypted with the person's key, 5 versions, 7-day trash, 500 MB each; View/Upload/Download in UI.
- Work: department folder `shared/<dept>/` (+ data areas like `research/`), undo copies kept 30 days.
- Templates: `{{ placeholders }}` filled exactly (text and Word, line-item table rows), or an example document
  imitated (Word layout kept); batches from a JSON list or CSV. Company templates on the Templates page.

**Data and dashboards**
- `run_python`: pandas/numpy code in a sandbox (`app/sandbox.py`: user `nobody`, no network, rlimits, 60 s, audit
  hook), with copies of chosen files (attachments, My files, department files) in `input/`; `output/` files can
  be saved. `make_dashboard`: KPIs, bar/hbar/line charts, tables, notes (`app/dashboards.py`), drawn under the
  reply by `renderDashboard` (hover tooltips, data tables, CSV download, light/dark). Dashboards are stored on the
  final assistant message (encrypted with private chats). An `analyst` specialist uses both.

**Reminders and notifications**
- Natural times ("tomorrow 9am", "every weekday"), repeats, bell + pop-ups, optional email.

**Work and admin**
- Departments with quotas, approvals (Approvals page), accounts inbox (forwarded orders/bills/bookings), NSFW
  reports, Users page (departments, reset password, disable, **erase data**), Credentials page (vault),
  Overview dashboard, server alerts under the admin's bell.

**Operations**
- Grafana dashboards (LLM & ACL; Diagnostics & Logs), Prometheus alert rules (incl. disk space) delivered to the
  admin bell, backups with verified restore, vault key rotation script, load test, connectivity check.

---

## 5. Architecture

### 5.1 Processes and ports (all on this one host, all bound to 127.0.0.1)

```
                     Internet
                        │  (Cloudflare quick tunnels: random https URLs)
          ┌─────────────┴───────────────┐
     app-tunnel                  grafana-tunnel
          │                             │
   gateway :8000  (FastAPI, uvicorn) ── metrics :9100 ◄── prometheus :9090 ──► alert rules
     │   │   │  └─ /ui/  (plain JS, strict CSP)          │        └─► POST /v1/ops/alerts (admin bell)
     │   │   │                                           └──► grafana :3000 ◄── loki :3100 ◄── alloy :4317 (OTLP logs)
     │   │   └──────► vLLM :8001  (Gemma 4 26B INT4, GPU)
     │   └──────────► postgres :5432 (app tables + LangGraph checkpoints)
     │               redis :6379 (quotas, concurrency slots)
     │               minio :9000 (attachments, files, versions, saved logins; encrypted blobs)
     │
     └──► agents' web traffic ──► SOCKS 127.0.0.1:1080 ══SSH══► owner's VPS (Mumbai) ──► websites
          (httpx + headless Chromium, through the network guard)

   scheduler  (scripts/scheduler.py): due reminders every 30 s, digests every 5 min, cleanup hourly, scouts
   stt :8011  (scripts/stt_server.py): Whisper speech to text for the chat box's mic, GPU
   retention  (scripts/purge_history.py hourly): deletes attachments older than 3 days
```

### 5.2 A chat message, end to end

```
POST /v1/chat/stream ── app/api/routes_chat.py
  │ token → subject (roles re-read from DB) + chat key (sealed in the JWT)
  ▼
guards.triage (LLM, app/request_manager/guards.py) ── NSFW? → block + report to hr/admin
  │                                       │
  │ private (default)                     │ work (company data/systems) or company purchase
  ▼                                       ▼
execution.run(chat_key=…)                Request Manager (app/request_manager/router.py)
 checkpoint "private:<user>:<thread>"     authorize department → quota → concurrency → run graph
 encrypted with the person's key          checkpoint "<user>:<thread>" (NOT encrypted: an approver
 tools = PRIVATE_TOOLS                     must resume it); tools = DEPARTMENT_TOOLS[dept]
  │                                       │ order/bill/booking from anyone → accounts inbox
  ▼                                       ▼
LangGraph graph: single (agent ⇄ tools) | agents (supervisor → specialist ⇄ tools → writer) | team
  │ every tool: ACL check (app/acl/engine.py) + department/private scoping (app/orchestrator/tools.py)
  │ critical tool → interrupt() → pause
  │    private: confirm card → POST /v1/chat/threads/<id>/confirm → execution.resume_private
  │    work:    Approvals page → /v1/approvals/<id>/approve → execution.resume
  ▼
reply streamed (Markdown) → UI; work exchanges are also copied into the encrypted chat
```

### 5.3 Code map

| Path | What |
|---|---|
| `app/main.py` | FastAPI app, routers, CSP headers, error handling |
| `app/api/` | `routes_chat` (chat, confirm, attachments), `routes_request` (/v1/request, approvals, inbox, reports), `routes_auth` (login, users, erase), `routes_admin` (policies, vault secrets), `routes_me` (prefs, mailbox, notifications, reminders, My files), `routes_templates`, `routes_browser` (live view), `routes_ops` (alerts), `routes_dashboard` |
| `app/request_manager/` | `guards` (triage, NSFW, forwarding), `router` (RM pipeline), `approvals`, `quota`, `concurrency`, `retention` |
| `app/orchestrator/` | `tools.py` (all 53 tools, ACL-gated, `DEPARTMENT_TOOLS`), `nodes.py` (single agent, run_tool + interrupt), `specialists.py` (9 specialists + supervisor + writer), `graph.py`/`agents_graph.py`/`multi_graph.py`, `execution.py` (run/resume, private confirm), `context.py` (context vars that must never enter state), `progress.py` |
| `app/departments/packs.py` | **source of truth** for departments, grants, tools, critical tools, `PRIVATE_TOOLS` |
| `app/acl/engine.py` | deny-by-default PDP; `$self` owner rules; audit log |
| `app/browsing/` | `netguard` (public addresses only; DoH via proxy), `fetch` (httpx, proxy-aware), `search` (DDG/Bing/APIs/scholarly), `extract` (text, block-page detection), `browser` (Chromium sessions, commit/sensitive rules, live view), `products`, `logins`, `weather` |
| `app/mail/` | `connector` (IMAP/SMTP, password or XOAUTH2, guarded for self-configured boxes), `oauth` (Google/Microsoft sign-in, token refresh), `providers`, `summary` (LLM reading of batches) |
| `app/sandbox.py`, `app/dashboards.py` | code runner for agents; dashboard spec checking |
| `app/storage/` | `objects` (MinIO + ACL), `attachments`, `userfiles` (My files), `deptfiles` |
| `app/documents/` | `engine` (sandboxed Jinja, Word fill/imitate), `store` (company templates) |
| `app/reminders/` | `when` (time parsing), `service` (reminders, notifications, delivery), `delivery` (email), `digest` |
| `app/vault/` | `aesgcm_vault` (envelope encryption, master key in .env), `user_keys` (per-person chat key), `notes` (server notes key) |
| `app/privacy.py` | erase a person's data |
| `app/web/` | `index.html`, `app.js` (no framework; `md()` renderer, live browser panel, `renderDashboard`), `style.css` ("Executive Slate" light / "Executive Dark Slate" dark design, TW-ai brand, theme toggle kept in localStorage), `fonts/` (Newsreader, Geist, JetBrains Mono, bundled: OFL). Icons are Material Symbols paths inlined in `MI` (app.js). |
| `scripts/` | `start_native.sh`, `run_vllm.sh`, `scheduler.py`, `backup.sh`/`restore.sh`, `rotate_vault_key.py`, `eval_triage.py`, `load_test.py`, `check_connectivity.py`, `seed_departments.py`, `init_db.py`, `generate_env.py` |
| `deploy/native/` | prometheus (incl. alerting → gateway), loki, alloy, grafana provisioning; `deploy/prometheus-rules.yml` |

### 5.4 Data (Postgres tables, migrations 0001-0007)

`users` (roles, wrapped chat keys, prefs, digest time), `acl_policies`, `departments`, `vault_secrets`,
`approvals`, `department_tasks` (accounts inbox), `reports` (NSFW, finance notices), `audit_log`, `chat_threads`
(encrypted titles), `chat_history` (attachment refs), `user_files`, `reminders`, `notifications`, `ops_alerts`,
`doc_templates`, `wallet_items` (saved details, encrypted per person; migration 0008), plus LangGraph's `checkpoints`, `checkpoint_writes`, `checkpoint_blobs`.

MinIO keys: `chat_attachments/<user>/<id>`, `userfiles/<user>/<id>/<version>`, `browserstate/<user>`,
`shared/<dept>/…`, `research/…`, `reports/…`, `_versions/<key>/<time>`.

### 5.5 Who can read what (encryption layers)

| Data | Protected by | Readable by |
|---|---|---|
| Private chats, chat titles, attachments, My files, private saved website sessions, **saved details** (logins, cards, UPI, addresses) | the person's **chat key** (scrypt-wrapped by password and recovery code; carried sealed in the JWT) | only that person (and the server while handling their request) |
| Vault secrets: mailbox logins, search keys, work saved logins, notes key | **vault master key** (`VAULT_MASTER_KEY` in `.env`) | the server; admin can't read `mail/personal/*`, `system/*`, `browser/*` |
| Reminders, notifications | **notes key** (a vault secret) | the server (so they fire while the person is away) |
| Work runs, approvals, inbox, reports, audit | plain DB rows | the department / approver / admin per ACL |

`.env` is not in backups; with the DB it unlocks the vault, so keep them apart.

### 5.6 Network path

This server's own network poisons DNS (Wikipedia, Google → Facebook/Twitter IPs) even with 1.1.1.1 configured,
cuts TLS to many sites, and has hour-long outages. So the agents' traffic goes through **the owner's VPS** in Mumbai:
`start_native.sh` keeps `ssh -N -D 127.0.0.1:1080` to it up (host, port and key are `PROXY_SSH*` in `.env`; the
VPS user may only port-forward), and `OUTBOUND_PROXY=socks5h://127.0.0.1:1080`
routes httpx, the search APIs and Chromium through it. The network guard still refuses private addresses,
re-checking names over DNS-over-HTTPS through the proxy. Model server, DB, MinIO, mail and tunnels stay direct.
Through the proxy (2026-11-05): 28 test sites OK, Booking.com and Amazon OK in Chromium only (AWS WAF's
JS check passes by itself: `browser._pass_challenge` waits up to 12 s for it), 7 refuse even Chromium.
**Why they refuse** (diagnosed 2026-11-05): the VPS is an OVH address (AS16276, a data-centre network).
MakeMyTrip, IRCTC and Croma sit behind Akamai, which answers "Access Denied" at the edge to data-centre
addresses before any page code runs; Reuters (DataDome), NDTV, The Hindu, Britannica likewise. No browser
setting changes that. Not built, on purpose: stealth plugins, CAPTCHA solvers, fingerprint spoofing or
rotating residential proxies (evasion; against the sites' terms; risks people's accounts). Real routes:
official/partner APIs (Booking Demand/Affiliate API, Amadeus Self-Service for flights/hotels, IRCTC
authorised agents), or handing the link to the person (shops already do this).

---

## 6. Limitations and known gaps

**Not verified end to end**
- Signing in with saved details and paying through the secure box on a real shop (unit-tested with a fake
  browser; the agent was seen asking "personal or work?" live).
- A real order on any shop (product search works on Amazon/Flipkart/Reliance; checkout + live-panel sign-in +
  confirm path is built and unit-tested, not run against a real account).
- Mail summaries and the digest against a real mailbox (no test mailbox exists).
- Google/Microsoft sign-in with a real account (needs the owner's app registrations; flows unit-tested, and
  both IMAP servers checked live to accept the XOAUTH2 handshake).
- The Docker/compose path (no Docker here) and a full (non-verify) restore.

**Stubs (need vendor accounts):** payment gateway, SMS, ERP/ledger (`balance_lookup`, `manage_order`,
`manage_bill`, `inventory_*`, `track_shipment`, `send_notification` return `[stub]`).

**Security / ops gaps**
- Public login page on https://tw-ai.in (no Cloudflare Access yet, also not on Grafana), no failed-login limit (owner's choice).
- DNS-rebinding window between the guard's check and Chromium's/the proxy's own lookup.
- Saved details are typed by the server into pages the agent chooses: the site checks (login = its own site;
  card/UPI = allowlisted shops and gateways in `app/wallet.py`) are the main defence against a page tricking the
  agent; review the allowlist before adding sites.
- The leak guard (refusing long URLs/queries after reading mail or files) is a partial defence against
  prompt-injected exfiltration, not a proof.
- The code sandbox is user `nobody` + rlimits + an audit hook, not kernel isolation (no user namespaces,
  seccomp or firewall rights in this container). Code that defeats the hook could reach 127.0.0.1 services as
  `nobody` (Redis has a password since 2026-11-13).
- Backups stay on this server (`BACKUP_DEST` empty), and nothing runs them on a schedule here.
- `GatewayDown` can't reach the admin bell (it's delivered by the gateway). No email/chat alert channel.
- The proxy depends on one VPS with a shared IP; if it's down, agents' web access fails (no automatic fallback
  to direct).
- Disk: ~3.9 GB free of 40 GB (2026-11-14).

**Product limits**
- 64k context; pages are clipped (20,000 chars per page, older tool results to 3,000); overlong prompts drop their oldest turns. Prompts near 50k tokens take minutes to prefill on the Quadro.
- Gemma sometimes needs nudges (it asked "are you sure?" in words before deleting; fixed by prompt wording).
- Keyless web search is decent through DuckDuckGo but rate-limits; a Tavily/Serper key would be better.
- Reloading the app keeps you signed in for as long as the session is valid (1 h, renewed while open).
- Keyless Reddit is RSS only (no scores) and rate-limited: a second request straight after the first gets 429.
  A `reddit/oauth` app key fixes both. Background jobs live in memory: a gateway restart loses them.
- Many shops/news sites block automated browsers regardless of network.
- Department mailboxes have no automatic digest; reminders are per person (no team reminders).
- Attachments in work chats aren't read (private only). Bell polls once a minute; pop-ups only while the app is open.
- Each work request runs in one department.

---

## 7. Next steps (suggested order)

00. **Move to the Claude server** (`docs/MIGRATION_CLAUDE.md`): install, rehearsal export/import with
    `TUNNEL_OFF`/`SCHEDULER_OFF`, then `migrate_export.sh --final` + import. Needs the owner's Anthropic API key
    and the new server; the owner should accept that model calls (private chats included) then go to Anthropic.

0. **Register the mail sign-in apps** (Google Cloud: Desktop OAuth client, Gmail API, publish the consent screen;
   Entra: public client, IMAP.AccessAsUser.All + SMTP.Send) and put `GOOGLE_OAUTH_*`, `MICROSOFT_OAUTH_*` in
   `.env`; then connect a real mailbox both ways.
1. **Try a real personal order** (cheap item) via the globe button: sign in to Amazon in the live panel, ask
   the assistant to order, confirm the card. Fix whatever the real checkout throws up.
2. **Connect a real mailbox** (sign-in or app password) and check `summarize_mail` + the morning digest.
3. **Add a Tavily (free tier) key** on the Credentials page as `search/tavily`; optionally `reddit/oauth` and
   `github/token` for forum/GitHub research (see §4 Research).
4. **Off-server backups:** set `BACKUP_DEST` (rclone) and run `backup.sh` daily from the scheduler or
   `onstart.sh`.
5. **Cloudflare Access** in front of grafana.tw-ai.in (and maybe the app). Domain + named tunnel: done 2026-11-10.
6. **Proxy resilience:** health-check the tunnel and fall back to direct (or alert the admin) when it's down.
7. **Disk space:** clear caches (`uv cache clean`, old logs, `/root/.cache`), or move weights.
8. Vendor integrations when accounts exist (payments, SMS, ERP).

---

## 8. Gotchas for the next session

- **Specialists that answer without a tool** (2026-11-14): Gemma refused a research task naming 2026 as "the
  future" without searching, and the refusal became the answer. `specialists.NO_TOOL_NUDGE` sends a first reply
  without a tool call back once. Gemma follows the supervisor's task wording far more than the system prompt:
  routing hints (e.g. "use youtube_search") belong in `SUPERVISOR_PROMPT`.

- **Never run `tests/test_postgres.py` against the live DB.** Use a throwaway one:
  `su postgres -c "createdb -O ai ai_platform_itest"`, run with
  `POSTGRES_INTEGRATION=1 POSTGRES_DSN=<.env DSN with /ai_platform_itest>`, then `dropdb`. A run against the live
  DB on 2026-11-03 left a `user-<hex>` test account and checkpoints; deleting them needs the owner's OK
  (SQL in that day's conversation: delete rows whose ids start with `user-`).
- **Don't `source .env` in shell scripts:** `VLLM_EXTRA_ARGS` has spaces. Read KEY=value lines (see `backup.sh`).
- **After changing the triage prompt**, rerun `scripts/eval_triage.py` (~3 min). Watch "personal sorted as WORK":
  it must stay 0.
- **Chat requests run independently of the browser** (`routes_chat.chat_stream` worker thread,
  `app/inflight.py`): never start work from inside the streaming generator again.
- **Per-request graph state** (counters, reports, tasks) is reset on every new message in `execution.run`
  (`state.TURN_COUNTERS`/`TURN_LISTS`). Add any new per-request field there, or long threads stop working.
- **Python edits with `str.replace` can silently miss.** Assert the old text exists. And watch apostrophes inside
  single-quoted prompt strings (broke `guards.py` once).
- **`cloudflared tunnel login` can't finish here** (login.cloudflareaccess.org is unreachable): the owner
  downloads `cert.pem` in the browser and uploads it to `~/.cloudflared/`. The tunnel API itself works directly.
- **The network flaps.** If many sites fail at once, check `start_native.sh status` (proxy-tunnel) and
  `check_connectivity.py` before blaming code.
- **Context vars, not state:** the chat key (`user_key`), attachments (`attachment_text`, `attachment_files`) and
  the browser handover (`browser_request`) live in `app/orchestrator/context.py`; anything in graph state is
  checkpointed forever (and `str` fields are stored unencrypted).
- **Commits:** use the repo's existing author identity (see `git log`; no global git identity is set); push with
  plain `git push` (credentials in a repo-local helper, never print it). Live branch: `android-app`; never `main`.
- Routing around this network's filtering *on Claude's own initiative* was blocked as containment escape on
  2026-11-03; the VPS proxy was set up at the owner's explicit request with their own server.
