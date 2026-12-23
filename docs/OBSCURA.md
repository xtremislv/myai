# Obscura: the agents' fast browser (2026-12-23)

The owner chose [Obscura](https://github.com/h4ckf0r0day/obscura) (Rust headless browser, V8, Chrome DevTools
Protocol) for agents' browsing and background web work, **built with stealth**, with Chromium kept as the
fallback: a session opens in Obscura first and moves to Chromium when a page fails there or the person asks.
Saved sign-ins keep working in both (they are Playwright storage state, which Obscura reads and writes); if
one is lost, the person signs in again in the live view.

## How it runs
- Built from a pinned release by `scripts/install_obscura.sh` (v0.2.9 @ 96b4956; stops if the tag moves) as the
  unprivileged user `obscura`; binaries root-owned in `/opt/obscura-bin/`. Source and Rust toolchain in `/opt/obscura`.
- Started by `scripts/start_native.sh` as service `obscura` when `.env` has `BROWSER_ENGINE=obscura`:
  `obscura serve --port 9222 --stealth --workers 2`, workers recycled above 1.5 GB or after 6 h, as user
  `obscura` with a clean environment. Every port it opens is loopback-only and refuses callers without
  `OBSCURA_CDP_TOKEN` (`.env`; status checks for that 401). The watchdog restarts it like any other service.
- `RUST_LOG=off`: its log would otherwise hold page addresses and console text, which can come from private chats.
- `OUTBOUND_PROXY`, when set, is passed as `--proxy` (not yet tried: no proxy is set up on this server).
- Turn it off: `BROWSER_ENGINE=chromium` in `.env`, restart the gateway and scheduler. Nothing else changes.

## How the app uses it (`app/browsing/browser.py`)
- One CDP connection per session (pages on one connection share a thread), no user agent of ours (stealth keeps
  its own consistent). Our request and websocket guards (`netguard`) run on every request, as with Chromium;
  Obscura's own guard also refuses private addresses.
- A session moves to Chromium (`_move`, with its current cookies, at the same address) when, in Obscura:
  the page can't be opened, it answers 4xx/5xx (not 404), it is a refusal of the address or a "come back later"
  page, it is nearly empty, or any page action throws. A sign-in or CAPTCHA page is **not** a failure: it goes to
  the person in either engine. It stays in Chromium until it is closed for being idle.
- A move never repeats the failed step: the model gets the reopened page with `MOVED_NOTE` and does it again;
  a commit needs a new approval.
- `browser_open(engine=...)`: "chromium" when the person asks for it, "obscura" to go back.
- Metrics: `browser_sessions_total{engine}`, `browser_fallbacks_total{reason}` (unavailable, http, refused, empty,
  error, asked). Logs say only the reason, never the address.

## What was measured (2026-12-23, this server, no proxy)
| Site | Obscura (stealth) | Chromium |
|---|---|---|
| Amazon.in, Flipkart, Portronics | full page | full page |
| Reliance Digital, Croma | page (Croma thin) | 403 Access Denied |
| Bing results | works, slower (~14 s) | works |
| YouTube | empty: moves to Chromium | works |
| Ultraprolink | page script error: moves to Chromium | works |

Request interception covered documents, images, scripts and websockets; a page's `fetch` and websocket to
127.0.0.1 were refused. Memory: ~190 MB for the server and two idle workers.

## Sweep of 61 sites (2026-12-23, each engine alone, one run from this server)
Content checked, not just a page loading (text, controls, ₹ prices, no block page).
- Usable: Chromium 34, Obscura 33, **either one 43** (what the fallback gives).
- Chromium refused or failed, Obscura opened it with real content: Croma, Myntra, Nykaa, Pepperfry, MakeMyTrip,
  redBus, IndiGo, Zomato, DuckDuckGo. (Myntra, MakeMyTrip, redBus, Zomato reset Chromium with
  ERR_HTTP2_PROTOCOL_ERROR; Croma and Pepperfry answer it 403.)
- Reach the site but no results: Reliance Digital and JioMart (the sites' own "Oops"/"couldn't find the page"),
  Meesho (products in the text, almost no clickable controls).
- Blocked in both: Ajio, IRCTC, Swiggy, Times of India, Moneycontrol, Reuters, Reddit, Instagram, X, Google (CAPTCHA),
  Goibibo, BigBasket; GSMArena and 91mobiles came back empty in both.
- Better in Chromium (the fallback handles them): Tata CLiQ, Booking.com, BookMyShow, Quora, Lenskart, and 8 of the 20
  scout stores (all Shopify: callmate, conceptkart, sharge, boAt, geeklane, stuffcool, ultraprolink, zebronics).
  There any DOM query that matches one of their `<input>` elements throws "Illegal constructor" in Obscura
  (`querySelectorAll('input')`, `'*'`): an Obscura bug, not fixable in our script.

## Known limits (upstream docs)
Service workers, media playback, rich-text editors, some Web APIs and long-tail CSS are incomplete; file uploads
from frames are not supported; screenshots come from Obscura's own renderer and can differ from Chrome's.
Version 0.x, changing daily: upgrade only by bumping the pin in `install_obscura.sh` after reading the changes.

## Stealth (owner's decision, 2026-12-23)
Obscura runs with `--stealth` (fingerprint randomisation, tracker blocking). Unchanged: CAPTCHAs and sign-ins go
to the person and are never solved by the agent; forum and code-host research still uses official APIs only
(`community.py`), honouring rate limits.
