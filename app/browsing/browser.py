"""An interactive headless browser for agents: open a page, read it, click, type, choose.

One isolated browser context per person (no shared cookies), closed after
`browser_idle_seconds`. Playwright runs on its own asyncio loop in one background thread;
graph nodes call the sync helpers below from any thread.

Two engines (owner, 2026-12-23): with BROWSER_ENGINE=obscura a session first opens in Obscura (a light
Rust browser with stealth, its CDP server on loopback, one connection per session so people's pages run in
parallel). When a page fails there (an error, a refusal of the address, an empty page) or the person asks,
the session moves to Chromium with its cookies and page and stays there until it is closed for being idle.
A move never repeats the step that failed: the model reads the page again and decides (a commit needs a new
approval).

What the model sees of a page is a snapshot: the title, the readable text, and the visible
controls, each with a number (ref) it uses to act on them.

Safety rules, enforced here rather than trusted to the prompt:
  * Every request the page makes is checked by netguard (no localhost/private network),
    websockets too. Service workers and downloads are off.
  * Clicks that would commit something (book, pay, buy, send, submit a non-search form...)
    are refused by browser_click: they must go through browser_commit, which needs approval.
  * Passwords, card numbers, CVVs and one-time codes are never typed.
"""
from __future__ import annotations

import asyncio
import atexit
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.browsing import extract
from app.browsing.fetch import USER_AGENT
from app.browsing.netguard import Blocked, check_url
from app.browsing.sites import site_of
from app.config import get_settings

logger = logging.getLogger(__name__)

ENGINES = ("obscura", "chromium")
NAV_TIMEOUT_MS = 30_000
VIEWPORT = {"width": 1280, "height": 900}
# Shown above a page that is a site's block or "unavailable" answer to an automated browser. Don't
# retry or work around it: say so, and offer what still works.
BLOCKED_NOTE = (
    "{advice} This is not the real page: don't click Retry or open it again. For a product, a shop that works "
    "(product_search with site='reliancedigital') is one alternative."
)


def popup_note(popup: dict, elements: list[dict]) -> str:
    """What the agent is told when a popup covers the page: its text and its controls, first."""
    labels = {e["ref"]: e["label"] for e in elements} | {e["ref"]: e["label"] for e in popup.get("extra", [])}
    controls = ", ".join(f"[{r}] '{labels.get(r) or '(no label)'}'" for r in popup.get("refs", [])[:12]) or "none found"
    return ("POPUP: a popup/dialog covers the page" + (f" ('{popup.get('text', '')[:200]}')" if popup.get("text") else "")
            + f". Its controls: {controls}. Deal with it first: close it (its '× close' or '(icon)' control, usually at "
            "its top right) or use its own buttons (e.g. 'Continue booking', 'Accept'). Everything marked (behind the "
            "popup) can't be clicked, and a screenshot now shows only the popup.")


def indian_location(settings) -> dict:
    """The browser looks like a person in India (owner, 2026-11-18): Indian languages first, and a location in
    India for sites that ask (movie and shop sites pick the city from it). An unreadable setting is left out."""
    out: dict = {"extra_http_headers": {"Accept-Language": settings.browser_languages}}
    try:
        lat, lon = (float(x) for x in settings.browser_location.split(","))
    except (ValueError, AttributeError):
        return out
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        out.update(geolocation={"latitude": lat, "longitude": lon, "accuracy": 100}, permissions=["geolocation"])
    return out


async def _click(handle, ref: int) -> None:
    """Click like a person would. Sticky headers often cover a button that was scrolled to the top
    edge ("... intercepts pointer events"): then centre it and try again, and as a last resort
    click the element itself."""
    try:
        await handle.click(timeout=6_000)
        return
    except Exception as first:  # noqa: BLE001
        covered = "intercepts pointer events" in str(first) or "Timeout" in str(first)
        if not covered:
            raise BrowserError(f"could not click [{ref}]: {_short(first)}") from None
    try:
        await handle.evaluate("e => e.scrollIntoView({block: 'center', inline: 'center'})")
        await handle.click(timeout=4_000)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        await handle.evaluate("e => e.click()")
    except Exception as e:  # noqa: BLE001
        raise BrowserError(f"could not click [{ref}]: {_short(e)}") from None


def _site_of(url: str) -> str:
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname or "this site"
    return host.removeprefix("www.")
HUMAN_KEYS = {"Enter", "Tab", "Backspace", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Delete"}
CALL_TIMEOUT_S = 75
MAX_ELEMENTS = 60
# Controls inside frames (Browser._marks): a payment gateway's card form is usually one.
FRAME_REF_BASE = 1000
MAX_FRAMES = 6
FRAME_CONTROLS = 40
PAGE_TEXT_CHARS = 6000

_MARK_JS = r"""
(arg) => {
  // [maxCount, first ref - 1]: a frame's refs start at FRAME_REF_BASE * its number (Browser._marks).
  const [maxCount, start] = Array.isArray(arg) ? arg : [arg, 0];
  const SENSITIVE = /(password|passwd|card|cc-|cvv|cvc|security code|expiry|exp-|iban|account.?number|routing|otp|one-time|pin\b|ssn|aadhaar|pan\b|upi)/i;
  const sel = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],' +
              '[role=checkbox],[role=radio],[role=option],[role=menuitem],[role=combobox],[contenteditable=true]';
  document.querySelectorAll('[data-ai-ref]').forEach(e => e.removeAttribute('data-ai-ref'));
  // A control with no words (an icon): name it from its class/id/test id, so "×" isn't a blank button.
  const iconLabel = (el) => {
    const hint = [el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className, el.id,
                  el.getAttribute('data-testid'), el.getAttribute('data-test'), el.getAttribute('aria-describedby')]
                  .filter(Boolean).join(' ').toLowerCase();
    if (/close|dismiss|cross|cancel-icon|modal-x|btn-x/.test(hint) || (el.innerText || '').trim() === '×') return '× close';
    if (/back|arrow-left|chevron-left/.test(hint)) return '← back';
    return el.querySelector('svg,img,i') ? '(icon)' : '';
  };
  const out = []; let i = start;
  for (const el of document.querySelectorAll(sel)) {
    if (el.type === 'hidden') continue;
    // Disabled buttons stay in the list, marked: "Add to cart" is often disabled until the page
    // gets something first (a delivery pincode, a size), and the agent must know it's there.
    const off = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
    if (off && !['button', 'input'].includes(el.tagName.toLowerCase()) && el.getAttribute('role') !== 'button') continue;
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    i++; el.setAttribute('data-ai-ref', String(i));
    const tag = el.tagName.toLowerCase();
    const label = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('placeholder') ||
                   el.title || el.getAttribute('name') || el.getAttribute('alt') ||
                   (tag === 'input' && ['submit','button'].includes(el.type) ? el.value : '') || '')
                   .trim().replace(/\s+/g, ' ').slice(0, 80) || iconLabel(el);
    let value = '';
    const ident = [el.name, el.id, el.getAttribute('autocomplete'), el.getAttribute('placeholder'),
                   el.getAttribute('aria-label')].filter(Boolean).join(' ');
    const secret = el.type === 'password' || el.hasAttribute('data-tw-secret') || SENSITIVE.test(ident);
    if ((tag === 'input' || tag === 'textarea') && !secret) value = (el.value || '').slice(0, 40);
    if (secret && el.value) value = '(filled)';
    if (tag === 'select') value = (el.options[el.selectedIndex] || {}).text || '';
    const options = tag === 'select' ? Array.from(el.options).slice(0, 12).map(o => o.text.trim()) : [];
    out.push({ref: i, tag, kind: el.getAttribute('type') || el.getAttribute('role') || '', label, value, options,
              href: tag === 'a' ? (el.href || '').slice(0, 100) : '', off,
              inView: r.bottom > 0 && r.top < innerHeight});
    if (i - start >= maxCount) break;
  }
  return out;
}
"""

# A popup or dialog over the page (owner, 2026-11-18: District's seat map sat behind a blurred popup and the
# agent kept sending screenshots of it). Run after _MARK_JS: returns the popup's text and the refs of its controls,
# or null. A full-screen fixed layer holding most of the page's controls is the page itself (an app shell), not a popup.
_OVERLAY_JS = r"""
() => {
  const W = innerWidth, H = innerHeight;
  const all = document.querySelectorAll('[data-ai-ref]').length;
  const modal = (e) => e.tagName === 'DIALOG' || ['dialog', 'alertdialog'].includes(e.getAttribute('role')) ||
                       e.getAttribute('aria-modal') === 'true';
  // The nearest dialog or fixed layer above a point (any size: a popup box is often small, in front of a
  // full-screen blurred backdrop).
  const layerOf = (el) => {
    for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const st = getComputedStyle(e);
      if (modal(e) || st.position === 'fixed') return e;
    }
    return null;
  };
  const points = [[.5, .5], [.25, .35], [.75, .35], [.25, .7], [.75, .7], [.5, .85]];
  const layers = points.map(([x, y]) => layerOf(document.elementFromPoint(W * x, H * y))).filter(Boolean);
  if (layers.length < 4) return null;  // most of the screen must be covered (not just a sticky bar)
  const candidates = new Set(layers);
  document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]').forEach(d => {
    const r = d.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) candidates.add(d);
  });
  const pointers = (c) => Array.from(c.querySelectorAll('*')).filter(e => getComputedStyle(e).cursor === 'pointer').length;
  let best = null, refs = [], score = -1;
  for (const c of candidates) {
    const mine = Array.from(c.querySelectorAll('[data-ai-ref]')).map(e => +e.getAttribute('data-ai-ref'));
    if (all > 8 && mine.length > 0.8 * all) continue;  // the page's own frame (an app shell), not a popup
    const points_ = mine.length * 1000 + pointers(c) * 100 + Math.min((c.innerText || '').length, 99);
    if (points_ > score) { best = c; refs = mine; score = points_; }
  }
  if (!best || score <= 0) return null;
  // Popups are often built from plain clickable <div>s ("Continue booking", an × icon): number those too, so the
  // agent can click them. Only the outermost clickable element of each, and only inside the popup.
  const box = best.getBoundingClientRect();
  let next = Math.max(0, ...Array.from(document.querySelectorAll('[data-ai-ref]')).map(e => +e.getAttribute('data-ai-ref')));
  const extra = [];
  for (const el of best.querySelectorAll('*')) {
    if (el.hasAttribute('data-ai-ref') || el.closest('[data-ai-ref]')) continue;
    if (getComputedStyle(el).cursor !== 'pointer') continue;
    if (el.parentElement && el.parentElement !== best && getComputedStyle(el.parentElement).cursor === 'pointer') continue;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) continue;
    let label = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    if (!label) {
      const topRight = r.top < box.top + box.height * 0.25 && r.left > box.left + box.width * 0.6;
      label = (topRight || /close|dismiss|cross/i.test(String(el.className))) ? '× close' : '(icon)';
    }
    next += 1;
    el.setAttribute('data-ai-ref', String(next));
    extra.push({ref: next, label});
    refs.push(next);
    if (extra.length >= 8) break;
  }
  return {text: (best.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 240), refs, extra};
}
"""


# What an element is, for the commit and sensitive-field checks.
_INFO_JS = r"""
(el) => {
  const form = el.form || el.closest('form');
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  const text = (el.getAttribute('aria-label') || el.innerText || el.value || el.title || '').trim().replace(/\s+/g, ' ').slice(0, 120);
  let searchForm = false;
  if (form) {
    const action = (form.getAttribute('action') || '').toLowerCase();
    searchForm = form.getAttribute('role') === 'search' || action.includes('search') ||
      !!form.querySelector('input[type=search]') ||
      Array.from(form.querySelectorAll('input[name]')).some(i => /^(q|query|search|keyword|keywords|s|k)$/i.test(i.name));
  }
  const submits = (tag === 'button' && (type === '' || type === 'submit') && !!form) ||
                  (tag === 'input' && (type === 'submit' || type === 'image'));
  const field = [el.getAttribute('name'), el.id, el.getAttribute('autocomplete'), el.getAttribute('placeholder'),
                 el.getAttribute('aria-label')].filter(Boolean).join(' ').toLowerCase();
  return {tag, type, text, submits, searchForm, field, role: el.getAttribute('role') || ''};
}
"""

# Steps that move toward a purchase without making it: the agent may click these; the final
# "Place your order" / "Pay" still needs browser_commit and a person's go-ahead.
SAFE_CLICK = re.compile(
    r"^\s*(add to (?:cart|bag|basket)|go to (?:cart|bag|basket)|view (?:cart|bag|basket)|cart|"
    r"proceed to checkout|(?:secure )?checkout|check out|deliver to this address|use this address|"
    # Steps on the way to choosing seats or rooms, and popups' "I agree / continue" (2026-11-18: District's
    # "Continue booking" popup over the seat map): they choose nothing and pay nothing.
    r"continue (?:booking|to (?:book|booking|seats?|seat selection))|select seats?|choose seats?|book tickets|"
    r"(?:i )?(?:accept|agree)(?: (?:&|and) continue)?|got it|okay|ok)\b",
    re.IGNORECASE,
)
# The button that sends a login typed through the secure login form (app/loginform.py): the whole label, so
# "Sign in & pay" isn't one. Entering the login was the go-ahead; anything else in that form still needs approval.
SIGN_IN_BUTTON = re.compile(r"^\W*(?:sign ?in|log ?in|continue|next|submit)(?:\s+(?:securely|now))?\W*$", re.IGNORECASE)
_IN_LOGIN_FORM_JS = "(e) => !!(e.form || e.closest('form'))?.querySelector('[data-tw-login]')"
COMMIT_WORDS = re.compile(
    r"\b(book|booking|pay|payment|purchase|buy|place order|place your order|order now|confirm|"
    r"reserve|subscribe|send|submit|sign up|register|delete|transfer|donate|proceed to pay|"
    # Undoing what the person asked for (seen 2026-11-04: the agent clicked "Empty Cart" mid-checkout).
    r"empty (?:cart|bag|basket)|clear (?:cart|bag|basket)|remove|discard|"
    r"cancel (?:booking|order|subscription|reservation)|complete (?:booking|purchase|order)|"
    r"withdraw|authori[sz]e|approve)\b"
    # Only as the button's own action: "Blog posts", "Save 20%" and "Save for later" commit nothing (audit 2026-12-29).
    r"|^\W*(?:post|publish|save)(?:\s+(?:now|it|this|all|changes?|and \w+|& \w+|comment|reply|review|answer|ad|listing|"
    r"article|page|settings|details|address|profile|draft))?\W*$",
    re.IGNORECASE,
)
SENSITIVE_FIELD = re.compile(
    r"(password|passwd|card|cc-|cvv|cvc|security code|expiry|exp-|iban|account.?number|"
    r"routing|otp|one-time|pin\b|ssn|aadhaar|pan\b|upi)",
    re.IGNORECASE,
)
SEARCH_FIELD = re.compile(r"(search|query|\bq\b|keyword|find|destination|from|to|where|city)", re.IGNORECASE)


def commit_reason(info: dict[str, Any]) -> str | None:
    """Why clicking this element would commit something, or None if it looks safe to click."""
    text = info.get("text", "")
    if SAFE_CLICK.match(text) and not re.search(r"\b(pay|place|buy now|order now|purchase)\b", text, re.IGNORECASE):
        return None
    match = COMMIT_WORDS.search(text)
    if match:
        return f"its label says '{match.group(0)}'"
    if info.get("submits") and not info.get("searchForm"):
        return "it submits a form"
    return None


def sensitive_reason(info: dict[str, Any]) -> str | None:
    """Why this field must never be typed into by the agent, or None."""
    if info.get("type") == "password":
        return "it is a password field"
    if SENSITIVE_FIELD.search(info.get("field", "")):
        return "it asks for a password, card, bank or one-time code"
    return None


def enter_is_search(info: dict[str, Any]) -> bool:
    """Pressing Enter in this field only runs a search (safe), rather than submitting a form."""
    return (
        info.get("type") == "search"
        or info.get("role") in ("searchbox", "combobox")
        or bool(info.get("searchForm"))
        or (not info.get("submits") and bool(SEARCH_FIELD.search(info.get("field", ""))) and info.get("type") != "email")
    )


@dataclass
class _Session:
    context: Any
    page: Any
    last_used: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    engine: str = "chromium"
    conn: Any = None  # Obscura: this session's own CDP connection, closed with it
    seed: dict | None = None  # the saved login it was opened with, for a move to Chromium
    login_on: str = ""  # the site a login was typed on (fill_card login=True)


class _Moved(Exception):
    """Raised inside a session's lock when its Obscura page failed: the caller moves it to Chromium."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Shown above the page after a move to Chromium, so the model doesn't assume its step was done.
# A code the person sent (fill_value secret=True): mark the field and, for a row of one-digit boxes, the boxes
# beside it, so _MARK_JS shows their values only as "(filled)".
# Returns the field's maxlength (-1 if none), read from the attribute too: Obscura has no maxLength property.
_SECRET_JS = r"""
(el) => {
  const most = (e) => e.maxLength > 0 ? e.maxLength : parseInt(e.getAttribute('maxlength') || '-1', 10) || -1;
  el.setAttribute('data-tw-secret', '1');
  const box = el.form || (el.parentElement && el.parentElement.parentElement);
  if (box && most(el) > 0 && most(el) <= 3) {
    for (const e of box.querySelectorAll('input')) if (most(e) > 0 && most(e) <= 3) e.setAttribute('data-tw-secret', '1');
  }
  return most(el);
}
"""
SECRET_FILLED = "Entered."
SECRET_NOT_ENTERED = "NOT ENTERED: the page had to be reopened in Chromium"
MOVED_NOTE = ("The fast browser couldn't handle this page, so it was reopened in Chromium (same sign-ins, same "
              "address). Nothing from your last step was done here: read the page and do it again with the new "
              "numbers{commit}.")


class BrowserError(RuntimeError):
    """Something went wrong on the page. The message is safe to show the model."""


class Browser:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._start_lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        self._pw = None
        self._chromium = None
        self._prefer: dict[str, str] = {}  # session key -> engine chosen for it (person asked, or Obscura failed)

    # ---- loop thread ----
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._start_lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._run_loop, name="browser", daemon=True).start()
                self._ready.wait(30)
                atexit.register(self.shutdown)
        return self._loop

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.create_task(self._reaper())
        self._ready.set()
        self._loop.run_forever()

    def call(self, coro_fn, *args) -> str:
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro_fn(*args), loop)
        try:
            return future.result(CALL_TIMEOUT_S)
        except TimeoutError:
            future.cancel()
            raise BrowserError("the page took too long to respond") from None

    async def _reaper(self) -> None:
        while True:
            await asyncio.sleep(30)
            idle = get_settings().browser_idle_seconds
            for key, s in list(self._sessions.items()):
                if time.monotonic() - s.last_used > idle and not s.lock.locked():
                    await self._close(key)
                    self._prefer.pop(key, None)  # a new conversation starts with the default engine again

    def shutdown(self) -> None:
        """Close Chromium and Playwright's driver cleanly when the process exits."""
        if self._loop is None or not self._loop.is_running():
            return

        async def stop() -> None:
            for key in list(self._sessions):
                await self._close(key)
            if self._chromium is not None:
                await self._chromium.close()
            if self._pw is not None:
                await self._pw.stop()

        try:
            asyncio.run_coroutine_threadsafe(stop(), self._loop).result(10)
        except Exception:  # noqa: BLE001 - exiting anyway
            pass

    # ---- sessions ----
    async def _playwright(self):
        if self._pw is None:
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
        return self._pw

    async def _browser(self):
        if self._chromium is None or not self._chromium.is_connected():
            self._pw = await self._playwright()
            self._chromium = await self._pw.chromium.launch(
                args=["--disable-dev-shm-usage", "--no-first-run", "--disable-background-networking"],
                proxy=_chromium_proxy(),
            )
        return self._chromium

    def engine_for(self, key: str) -> str:
        """The engine a new session for `key` opens in."""
        if key in self._prefer:
            return self._prefer[key]
        return "obscura" if get_settings().browser_engine.strip().lower() == "obscura" else "chromium"

    async def _obscura(self):
        """A new CDP connection to the Obscura server (one per session: pages on one connection share a thread)."""
        settings = get_settings()
        token = settings.obscura_cdp_token
        return await (await self._playwright()).chromium.connect_over_cdp(
            settings.obscura_cdp_url, timeout=10_000,
            headers={"Authorization": f"Bearer {token}"} if token else None,
        )

    async def _context(self, engine: str, storage_state: dict | None) -> tuple[Any, Any]:
        """(context, its own connection or None) in `engine`."""
        settings = get_settings()
        common = dict(
            locale="en-IN", timezone_id=settings.timezone, viewport=VIEWPORT, accept_downloads=False,
            service_workers="block", java_script_enabled=True, storage_state=storage_state,
            **indian_location(settings),
        )
        if engine == "obscura":
            conn = await self._obscura()
            try:
                # No user agent of ours: stealth mode keeps it consistent with the rest of its fingerprint.
                return await conn.new_context(**common), conn
            except Exception:
                await _quietly(conn.close())
                raise
        return await (await self._browser()).new_context(user_agent=USER_AGENT, **common), None

    async def _session(self, key: str, create: bool = True, storage_state: dict | None = None) -> _Session:
        s = self._sessions.get(key)
        if s is not None:
            s.last_used = time.monotonic()
            return s
        if not create:
            raise BrowserError("no page is open; use browser_open first")
        if len(self._sessions) >= get_settings().browser_max_sessions:
            oldest = min(self._sessions, key=lambda k: self._sessions[k].last_used)
            await self._close(oldest)
        engine = self.engine_for(key)
        try:
            context, conn = await self._context(engine, storage_state)
        except Exception as e:  # noqa: BLE001 - Obscura down or refusing: Chromium serves this session
            if engine != "obscura":
                raise
            logger.warning("obscura unavailable, using chromium: %s", type(e).__name__)
            _count_fallback("unavailable")
            engine = "chromium"
            context, conn = await self._context(engine, storage_state)
        await context.route("**/*", _guard_request)
        await context.route_web_socket("**/*", _guard_websocket)
        page = await context.new_page()
        page.set_default_timeout(15_000)
        s = _Session(context, page, engine=engine, conn=conn, seed=storage_state)
        self._sessions[key] = s
        _count_session(engine)
        return s

    async def _close(self, key: str) -> None:
        s = self._sessions.pop(key, None)
        if s is not None:
            await _quietly(s.context.close())
            if s.conn is not None:
                await _quietly(s.conn.close())

    async def _move(self, key: str, engine: str, reason: str) -> tuple[_Session, str]:
        """Reopen `key` in `engine` with the session's current cookies (or the saved login it started with).
        Returns the new session and the address the old one was on. Never logs the address."""
        old = self._sessions.get(key)
        url, state = "", None
        if old is not None:
            url = old.page.url
            try:
                state = await old.context.storage_state()
            except Exception:  # noqa: BLE001 - a broken page: fall back to the login it was opened with
                state = old.seed
            await self._close(key)
        self._prefer[key] = engine
        if engine == "chromium":
            logger.info("browser session moved to chromium: %s", reason)
            _count_fallback(reason)
        return await self._session(key, storage_state=state), url

    async def _act(self, key: str, body, *, create: bool = False, commit: bool = False, after=None,
                   reopen: bool = True):
        """Run `body(session)` under the session's lock. When the session is in Obscura and the page fails
        there, move it to Chromium and return `after(session, note)` (default: a snapshot that says nothing
        was done): the failed step is never repeated by itself."""
        s = await self._session(key, create=create)
        async with s.lock:
            try:
                return await body(s)
            except _Moved as m:
                reason = m.reason
            except BrowserError:
                raise
            except Exception as e:  # noqa: BLE001
                if s.engine != "obscura":
                    raise
                reason = "error"
                logger.info("obscura page failed: %s", type(e).__name__)
        new, url = await self._move(key, "chromium", reason)
        note = MOVED_NOTE.format(commit=" (it needs a new approval)" if commit else "")
        async with new.lock:
            if reopen and url.startswith(("http://", "https://")):
                try:
                    await new.page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                except Exception as e:  # noqa: BLE001
                    raise BrowserError(f"could not reopen the page in Chromium: {_short(e)}") from None
                await self._settle(new.page)
            return await (after or self._snapshot)(new.page, note)

    async def _check_obscura_page(self, s: _Session, status: int | None = None) -> None:
        """In Obscura, a page that isn't usable moves the session to Chromium (raises _Moved)."""
        if s.engine != "obscura":
            return
        if status is not None and status >= 400 and status != 404:
            raise _Moved("http")
        title, text = extract.page_text(await s.page.content())
        kind = extract.block_kind(title, text)
        if kind and kind[0] in ("address", "busy"):  # a CAPTCHA or sign-in page is the person's, in any engine
            raise _Moved("refused")
        if len(text) < THIN_PAGE_CHARS and len(await s.page.evaluate(_MARK_JS, 150)) < 5:
            raise _Moved("empty")

    # ---- actions (run on the loop) ----
    async def _settle(self, page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
            await page.wait_for_load_state("networkidle", timeout=4_000)
        except Exception:  # noqa: BLE001 - busy pages never go idle; read what's there
            pass
        await _pass_challenge(page)

    async def _snapshot(self, page, note: str = "") -> str:
        elements = await self._marks(page)
        try:
            popup = await page.evaluate(_OVERLAY_JS)
        except Exception:  # noqa: BLE001 - a page mid-navigation: no popup note this time
            popup = None
        on_top = set(popup["refs"]) if popup else set()
        title, text = extract.page_text(await page.content())
        # After scrolling, show the text around where the page is now, not its top.
        ratio = await page.evaluate(
            "() => { const h = document.documentElement.scrollHeight - innerHeight;"
            " return h > 0 ? scrollY / h : 0 }"
        )
        text = text_from(text, ratio)
        # A frame's form first (a gateway's card form over the page), then what is in view, then the rest.
        visible = ([e for e in elements if e.get("frame") and e["inView"]]
                   + [e for e in elements if not e.get("frame") and e["inView"]] + [e for e in elements if not e["inView"]])
        lines = []
        for e in visible[:MAX_ELEMENTS]:
            kind = e["tag"] + (f"[{e['kind']}]" if e["kind"] else "")
            line = f"[{e['ref']}] {kind} '{e['label']}'"
            if e["value"]:
                line += f" value='{e['value']}'"
            if e["options"]:
                line += " options=" + "/".join(e["options"])
            if e["href"] and not e["label"]:
                line += f" -> {e['href']}"
            if e.get("off"):
                line += " (disabled: the page needs something first, e.g. a delivery pincode or a size)"
            if not e["inView"]:
                line += " (below)"
            if e.get("frame"):
                line += f" (in the {e['frame']} frame)"
            elif popup and e["ref"] not in on_top:
                line += " (behind the popup)"
            lines.append(line)
        more = f"\n…and {len(elements) - MAX_ELEMENTS} more controls (scroll to see them)" if len(elements) > MAX_ELEMENTS else ""
        if popup:
            note = (f"{note}\n" if note else "") + popup_note(popup, elements)
        blocked = extract.block_kind(title, text)
        if blocked:
            advice = extract.blocked_advice(_site_of(page.url), *blocked)
            # A sign-in page is a real page: its controls are what ask_person_for_login needs.
            note = (f"{note}\n" if note else "") + (
                advice if blocked[0] == "sign-in" else BLOCKED_NOTE.format(advice=advice))
        return (
            (f"{note}\n" if note else "")
            + f"PAGE: {title}\nURL: {page.url}\n\nTEXT:\n{extract.clip(text, PAGE_TEXT_CHARS)}\n\n"
            + "CONTROLS (use the [number] as ref):\n" + ("\n".join(lines) or "(none)") + more
        )

    async def _marks(self, page, limit: int = 150) -> list[dict]:
        """The page's controls, then those inside its visible frames (a payment gateway's card form is usually
        a frame from razorpay.com, payu.in...): each frame's refs start at FRAME_REF_BASE * its number, and its
        controls say which site's frame they are in."""
        elements = await page.evaluate(_MARK_JS, [limit, 0])
        n = 0
        for frame in page.frames[1:]:
            if n >= MAX_FRAMES:
                break
            try:
                if frame.is_detached() or not frame.url.startswith(("http://", "https://")):
                    continue
                box = await (await frame.frame_element()).bounding_box()
                if not box or box["width"] < 20 or box["height"] < 20:
                    continue
                found = await frame.evaluate(_MARK_JS, [FRAME_CONTROLS, FRAME_REF_BASE * (n + 1)])
            except Exception:  # noqa: BLE001 - a frame that went away or can't be read: skip it
                continue
            if not any(e["tag"] in ("input", "textarea", "select") for e in found):
                continue  # only frames with a form (payment, sign-in), not ads or videos
            n += 1
            site = _site_of(frame.url)
            for e in found:
                e["frame"] = site
            elements += found
        return elements

    async def _element(self, page, ref: int):
        """The control [ref] and its info; info["frame_url"] is set when it is inside a frame."""
        selector = f'[data-ai-ref="{int(ref)}"]'
        frames = [page.main_frame] if int(ref) < FRAME_REF_BASE else page.frames[1:]
        for frame in frames:
            try:
                handle = await frame.query_selector(selector)
            except Exception:  # noqa: BLE001 - a frame that went away
                continue
            if handle is not None:
                info = await handle.evaluate(_INFO_JS)
                if frame is not page.main_frame:
                    info["frame_url"] = frame.url
                return handle, info
        raise BrowserError(f"there is no control [{ref}] on the page now; read the page again")

    async def open(self, key: str, url: str, engine: str = "") -> str:
        """Open `url`. engine: "" = the session's engine; "chromium"/"obscura" = move the session there first
        (the person asked, or the model saw the page fail)."""
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        check_url(url)
        engine = engine.strip().lower()
        if engine and engine not in ENGINES:
            raise BrowserError(f"engine must be one of {', '.join(ENGINES)}")
        if engine == "obscura" and get_settings().browser_engine.strip().lower() != "obscura":
            raise BrowserError("the fast browser (Obscura) isn't turned on on this server; Chromium is used")
        current = self._sessions.get(key)
        if engine and (current.engine if current is not None else self.engine_for(key)) != engine:
            if current is not None:
                await self._move(key, engine, "asked")
            else:
                self._prefer[key] = engine
                if engine == "chromium":
                    _count_fallback("asked")

        async def body(s: _Session) -> str:
            try:
                resp = await s.page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            except Exception as e:  # noqa: BLE001
                if s.engine == "obscura":
                    raise _Moved("error") from None
                raise BrowserError(f"could not open {url}: {_short(e)}") from None
            await self._settle(s.page)
            await self._check_obscura_page(s, resp.status if resp is not None else None)
            status = f"(HTTP {resp.status})" if resp is not None and resp.status >= 400 else ""
            return await self._snapshot(s.page, status)

        async def reopened(page, note: str) -> str:  # a failed open: the new session opens the asked address
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            except Exception as e:  # noqa: BLE001
                raise BrowserError(f"could not open {url}: {_short(e)}") from None
            await self._settle(page)
            status = f"(HTTP {resp.status})" if resp is not None and resp.status >= 400 else ""
            return await self._snapshot(page, " ".join(x for x in ("(Opened in Chromium: the fast browser couldn't "
                                                                    "load this page.)", status) if x))

        return await self._act(key, body, create=True, after=reopened, reopen=False)

    async def read(self, key: str) -> str:
        async def body(s: _Session) -> str:
            return await self._snapshot(s.page)

        return await self._act(key, body)

    async def click(self, key: str, ref: int, commit: bool = False, expect: str = "") -> str:
        async def body(s: _Session) -> str:
            handle, info = await self._element(s.page, ref)
            if commit:
                if expect and expect.lower() not in info["text"].lower():
                    raise BrowserError(
                        f"control [{ref}] now says '{info['text']}', not '{expect}': the page changed, "
                        "so nothing was clicked. Read the page and ask again."
                    )
            else:
                said, wanted = info["text"].lower(), expect.strip().lower()
                if wanted and wanted not in said and said not in wanted:
                    raise BrowserError(
                        f"control [{ref}] says '{info['text']}', not '{expect}': read the page again for the right number"
                    )
                why = commit_reason(info)
                if why and not await self._sends_login(s, handle, info):
                    return (
                        f"NOT CLICKED: [{ref}] '{info['text']}' would commit something ({why}). "
                        "If the person asked for this, call browser_commit with this ref and its label; "
                        "a person must approve it."
                    )
            if await handle.evaluate("e => !!e.disabled || e.getAttribute('aria-disabled') === 'true'"):
                raise BrowserError(
                    f"[{ref}] '{info['text']}' is disabled: the page needs something first. Look for what it asks "
                    "for (often a delivery pincode: use the saved address's pincode, or ask the person) and do that."
                )
            await _click(handle, ref)
            await self._settle(s.page)
            note = f"Clicked [{ref}] '{info['text']}'." + (" (committed after approval)" if commit else "")
            return await self._snapshot(s.page, note)

        return await self._act(key, body, commit=commit)

    async def _sends_login(self, s: _Session, handle, info: dict[str, Any]) -> bool:
        """Whether this button only sends the login that was just typed through the secure form, on the same site."""
        if not s.login_on or s.login_on != site_of(s.page.url) or not SIGN_IN_BUTTON.match(info.get("text", "")):
            return False
        return bool(await handle.evaluate(_IN_LOGIN_FORM_JS))

    async def type(self, key: str, ref: int, text: str, press_enter: bool) -> str:
        async def body(s: _Session) -> str:
            handle, info = await self._element(s.page, ref)
            why = sensitive_reason(info)
            if why:
                return (
                    f"NOT TYPED: [{ref}] {why}, and those never go through you. This isn't the end of the task: call the "
                    "tool that has it filled in without you seeing it. Username or password: ask_person_for_login with "
                    "the sign-in fields' refs. One-time code: ask_person_for_code (WhatsApp) or ask_person_for_secret "
                    "(app). Card: ask_person_for_card. Don't tell the person it can't be done."
                )
            try:
                await handle.fill(text, timeout=10_000)
            except Exception:  # noqa: BLE001 - not a plain input (e.g. contenteditable)
                try:
                    await handle.click()
                    await s.page.keyboard.type(text, delay=20)
                except Exception as e:  # noqa: BLE001
                    if s.engine == "obscura":
                        raise _Moved("error") from None
                    raise BrowserError(f"could not type into [{ref}]: {_short(e)}") from None
            note = f"Typed into [{ref}]."
            if press_enter:
                if not enter_is_search(info):
                    note += " Did not press Enter: in this field it would submit a form. Click its button instead."
                else:
                    await handle.press("Enter")
                    await self._settle(s.page)
                    note += " Pressed Enter."
            else:
                await asyncio.sleep(0.8)  # let autocomplete suggestions appear
            return await self._snapshot(s.page, note)

        return await self._act(key, body)

    async def select(self, key: str, ref: int, option: str) -> str:
        async def body(s: _Session) -> str:
            handle, info = await self._element(s.page, ref)
            if info["tag"] != "select":
                return f"[{ref}] is not a dropdown list; click it to open it, then click the option."
            try:
                await handle.select_option(label=option, timeout=5_000)
            except Exception:  # noqa: BLE001
                try:
                    await handle.select_option(value=option, timeout=5_000)
                except Exception:  # noqa: BLE001
                    raise BrowserError(f"[{ref}] has no option '{option}'") from None
            await self._settle(s.page)
            return await self._snapshot(s.page, f"Chose '{option}' in [{ref}].")

        return await self._act(key, body)

    async def scroll(self, key: str, direction: str) -> str:
        async def body(s: _Session) -> str:
            dy = -800 if direction.lower().startswith("up") else 800
            await s.page.mouse.wheel(0, dy)
            await asyncio.sleep(0.8)
            return await self._snapshot(s.page, f"Scrolled {'up' if dy < 0 else 'down'}.")

        return await self._act(key, body)

    async def back(self, key: str) -> str:
        async def body(s: _Session) -> str:
            await s.page.go_back(timeout=NAV_TIMEOUT_MS)
            await self._settle(s.page)
            return await self._snapshot(s.page, "Went back.")

        return await self._act(key, body)

    # ---- saved details and secrets: typed by the server, never shown to the model ----
    async def url_of(self, key: str) -> str:
        s = await self._session(key, create=False)
        return s.page.url

    async def fill_value(self, key: str, ref: int, value: str, page_ok, secret: bool = False) -> str:
        """Type `value` into control [ref], if page_ok(current url) returns None (else its reason).
        Checked under the session lock, so the page can't change between the check and the typing.
        A failure in Obscura moves the session to Chromium without typing: the model fills it again.
        secret: a code the person sent (an OTP): the field is marked so snapshots show it only as "(filled)",
        a row of one-digit boxes is typed across, and only SECRET_FILLED / SECRET_NOT_ENTERED come back."""
        async def body(s: _Session) -> str:
            handle, info = await self._element(s.page, ref)
            # In a frame (a gateway's card form), the frame's site may allow it; otherwise the page's must.
            frame_url = info.get("frame_url")
            why = None if frame_url and page_ok(frame_url) is None else page_ok(s.page.url)
            if why:
                raise BrowserError(f"not filled: {why}")
            if info["tag"] not in ("input", "textarea") and info.get("role") not in ("textbox", "combobox"):
                raise BrowserError(f"[{ref}] is not a text field")
            if secret:
                most = int(await handle.evaluate(_SECRET_JS) or -1)  # marked before typing: never read unmarked
                if 0 < most < len(value):
                    # One box per digit: the page moves to the next box itself as each one is typed.
                    try:
                        await handle.click()
                        await s.page.keyboard.type(value, delay=80)
                    except Exception as e:  # noqa: BLE001
                        if s.engine == "obscura":
                            raise _Moved("error") from None
                        raise BrowserError(f"could not fill [{ref}]: {_short(e)}") from None
                    await asyncio.sleep(0.5)
                    return SECRET_FILLED
            try:
                await handle.fill(value, timeout=10_000)
            except Exception:  # noqa: BLE001
                try:
                    await handle.click()
                    await s.page.keyboard.type(value, delay=20)
                except Exception as e:  # noqa: BLE001
                    if s.engine == "obscura":
                        raise _Moved("error") from None
                    raise BrowserError(f"could not fill [{ref}]: {_short(e)}") from None
            await asyncio.sleep(0.5)
            if secret:
                return SECRET_FILLED
            return await self._snapshot(s.page, f"Filled [{ref}] '{info['text'] or info['field'][:40]}'.")

        async def not_entered(_page, _note) -> str:
            return SECRET_NOT_ENTERED

        return await self._act(key, body, after=not_entered if secret else None)

    async def fill_card(self, key: str, fields: dict, values: dict, page_ok, login: bool = False) -> str:
        """Type a card into the page's fields at once: fields = {"number": ref, "name": ref, "expiry": ref,
        "expiry_month": ref, "expiry_year": ref, "cvv": ref}, values the same names (app/cardform.py). Every
        field is checked like fill_value (the frame's site or the page's) and marked secret; dropdowns (month,
        year) get the matching option. login: it is a username and password (app/loginform.py), whose Sign in button
        may then be clicked (_sends_login). Returns SECRET_FILLED or SECRET_NOT_ENTERED; never a value or a snapshot."""
        async def body(s: _Session) -> str:
            found = []
            for name, ref in fields.items():  # check every field before typing any
                handle, info = await self._element(s.page, int(ref))
                frame_url = info.get("frame_url")
                why = None if frame_url and page_ok(frame_url) is None else page_ok(s.page.url)
                if why:
                    raise BrowserError(f"not filled: {why}")
                if info["tag"] not in ("input", "textarea", "select") and info.get("role") not in ("textbox", "combobox"):
                    raise BrowserError(f"the {name} field [{ref}] is not a text field or a dropdown")
                found.append((name, handle, info))
            for name, handle, info in found:
                value = values[name]
                if info["tag"] == "select":
                    choices = [value, value.lstrip("0"), "20" + value if len(value) == 2 and name.endswith("year") else value]
                    for choice in dict.fromkeys(choices):
                        try:
                            await handle.select_option(value=choice, timeout=3_000)
                            break
                        except Exception:  # noqa: BLE001
                            try:
                                await handle.select_option(label=choice, timeout=3_000)
                                break
                            except Exception:  # noqa: BLE001
                                continue
                    else:
                        raise BrowserError(f"the {name} dropdown has no matching option")
                    continue
                await handle.evaluate(_SECRET_JS)
                if login:
                    await handle.evaluate("e => e.setAttribute('data-tw-login', '1')")
                try:
                    await handle.fill(value, timeout=10_000)
                except Exception:  # noqa: BLE001
                    try:
                        await handle.click()
                        await s.page.keyboard.type(value, delay=40)
                    except Exception:  # noqa: BLE001
                        if s.engine == "obscura":
                            raise _Moved("error") from None
                        raise BrowserError(f"could not fill the {name} field") from None
            if login:
                s.login_on = site_of(s.page.url)
            await asyncio.sleep(0.5)
            return SECRET_FILLED

        async def not_entered(_page, _note) -> str:
            return SECRET_NOT_ENTERED

        return await self._act(key, body, after=not_entered)

    # ---- saved logins and the person's live view (app/api/routes_browser.py) ----
    def has(self, key: str) -> bool:
        return key in self._sessions

    def engine_of(self, key: str) -> str | None:
        s = self._sessions.get(key)
        return None if s is None else s.engine

    async def ensure(self, key: str, storage_state: dict | None) -> bool:
        """Open the session with a saved login (cookies) if it isn't open. True if it was created."""
        if key in self._sessions:
            return False
        await self._session(key, storage_state=storage_state)
        return True

    async def state_of(self, key: str) -> dict | None:
        """Cookies and local storage of an open session, to save its logins."""
        s = self._sessions.get(key)
        if s is None:
            return None
        try:
            return await s.context.storage_state()
        except Exception:  # noqa: BLE001 - not readable now: keep what is saved rather than save nothing
            if s.engine == "obscura":
                return None
            raise

    async def popup(self, key: str) -> str:
        """The POPUP note when a popup or dialog covers this session's page, else "" (for show_person)."""
        async def body(s: _Session) -> str:
            elements = await s.page.evaluate(_MARK_JS, 150)
            found = await s.page.evaluate(_OVERLAY_JS)
            return popup_note(found, elements) if found else ""

        async def after(page, _note: str) -> str:
            elements = await page.evaluate(_MARK_JS, 150)
            found = await page.evaluate(_OVERLAY_JS)
            return popup_note(found, elements) if found else ""

        return await self._act(key, body, after=after)

    async def screen(self, key: str) -> tuple[bytes, str, str]:
        """(JPEG of the visible page, url, title), for the person watching."""
        async def shot(page, _note: str = "") -> tuple[bytes, str, str]:
            return await page.screenshot(type="jpeg", quality=60), page.url, await page.title()

        async def body(s: _Session) -> tuple[bytes, str, str]:
            return await shot(s.page)

        return await self._act(key, body, after=shot)

    async def qr(self, key: str) -> bytes | None:
        """A PNG of the payment QR code on the page or in one of its frames (the largest square picture, canvas or
        SVG of 100 px or more in view), or None. For the person to pay from their own UPI app (tools.show_payment_qr)."""
        async def find(page):
            best, best_size = None, 0
            for frame in page.frames:
                try:
                    handles = await frame.query_selector_all("img, canvas, svg")
                except Exception:  # noqa: BLE001
                    continue
                for handle in handles[:200]:
                    try:
                        box = await handle.bounding_box()
                    except Exception:  # noqa: BLE001
                        continue
                    if not box or min(box["width"], box["height"]) < 100:
                        continue
                    if abs(box["width"] - box["height"]) > 0.15 * max(box["width"], box["height"]):
                        continue  # a QR code is square
                    size = box["width"] * box["height"]
                    if size > best_size:
                        best, best_size = handle, size
            if best is None:
                return None
            try:
                return await best.screenshot(type="png", timeout=10_000)
            except Exception:  # noqa: BLE001
                return None

        async def body(s: _Session):
            return await find(s.page)

        async def after(page, _note):
            return await find(page)

        return await self._act(key, body, after=after)

    async def human(self, key: str, action: str, x: int = 0, y: int = 0, text: str = "", url: str = "") -> str:
        """An action by the person in the live view. Nothing they type is logged or returned. In Obscura, a
        failure moves the session to Chromium and the person sees the reopened page (and does the step again)."""
        async def body(s: _Session) -> str:
            page = s.page
            if action == "open":
                target = url if url.startswith(("http://", "https://")) else "https://" + url
                check_url(target)
                try:
                    await page.goto(target, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                except Exception as e:  # noqa: BLE001
                    if s.engine == "obscura":
                        raise _Moved("error") from None
                    raise BrowserError(f"could not open {target}: {_short(e)}") from None
            elif action == "click":
                await page.mouse.click(max(0, min(x, VIEWPORT["width"])), max(0, min(y, VIEWPORT["height"])))
            elif action == "type":
                await page.keyboard.type(text[:500], delay=15)
            elif action == "key":
                if text not in HUMAN_KEYS:
                    raise BrowserError("that key isn't available")
                await page.keyboard.press(text)
            elif action == "scroll":
                await page.mouse.wheel(0, max(-3000, min(y, 3000)))
            elif action == "back":
                await page.go_back(timeout=NAV_TIMEOUT_MS)
            else:
                raise BrowserError("unknown action")
            await asyncio.sleep(0.6)
            return page.url

        async def after(page, _note: str) -> str:
            return page.url

        return await self._act(key, body, create=action == "open", after=after)

    async def html_of(self, url: str) -> str:
        """The rendered HTML of a public page, in a throwaway session (used by search)."""
        check_url(url)

        async def load(page) -> str:
            await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            try:
                await page.wait_for_load_state("load", timeout=5_000)
            except Exception:  # noqa: BLE001
                pass
            await _pass_challenge(page)
            html = await page.content()
            if len(extract.page_text(html)[1]) < THIN_PAGE_CHARS:  # results drawn by script after load
                try:
                    await page.wait_for_load_state("networkidle", timeout=6_000)
                except Exception:  # noqa: BLE001 - busy pages never go idle; read what's there
                    pass
                html = await page.content()
            return html

        async def body(s: _Session) -> str:
            html = await load(s.page)
            await self._check_obscura_page(s)
            return html

        async def again(page, _note: str) -> str:
            return await load(page)

        return await self._act("__search__", body, create=True, after=again, reopen=False)

    async def close(self, key: str) -> str:
        await self._close(key)
        return "Browser closed."


CHALLENGE_WAIT_S = 12
THIN_PAGE_CHARS = 300


async def _pass_challenge(page, wait_s: float = CHALLENGE_WAIT_S) -> None:
    """Give a self-passing interstitial (AWS WAF, Cloudflare "just a moment") time to finish:
    the site's own script checks the browser and then loads the real page. Nothing is solved,
    clicked or disguised here; hard refusals and CAPTCHAs return at once (they go to the person)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while loop.time() < deadline:
        try:
            title, text = extract.page_text(await page.content())
        except Exception:  # noqa: BLE001 - mid-navigation: the challenge is reloading the page
            title, text = "", ""
        else:
            if not extract.passing_check(title, text):
                return
        await asyncio.sleep(1)


def _chromium_proxy() -> dict | None:
    """OUTBOUND_PROXY in Playwright's form (credentials separate from the server)."""
    from urllib.parse import urlsplit

    from app.browsing.netguard import proxy_url

    raw = proxy_url()
    if not raw:
        return None
    parts = urlsplit(raw)
    scheme = "socks5" if parts.scheme.startswith("socks5") else parts.scheme or "http"
    out: dict = {"server": f"{scheme}://{parts.hostname}:{parts.port or (1080 if scheme == 'socks5' else 3128)}"}
    if parts.username:
        from urllib.parse import unquote

        out["username"], out["password"] = unquote(parts.username), unquote(parts.password or "")
    return out


async def _guard_request(route) -> None:
    url = route.request.url
    if url.startswith(("data:", "blob:", "about:")):
        await route.continue_()
        return
    try:
        await asyncio.to_thread(check_url, url)
    except Blocked:
        await route.abort("blockedbyclient")
        return
    await route.continue_()


async def _guard_websocket(ws) -> None:
    try:
        await asyncio.to_thread(check_url, ws.url.replace("wss://", "https://", 1).replace("ws://", "http://", 1))
    except Blocked:
        await ws.close(code=1008, reason="blocked")
        return
    ws.connect_to_server()


def text_from(text: str, ratio: float) -> str:
    """The page text starting near `ratio` (0 = top, 1 = bottom) of the page."""
    if ratio <= 0.05 or len(text) <= PAGE_TEXT_CHARS:
        return text
    start = min(int(len(text) * ratio), len(text) - PAGE_TEXT_CHARS)
    start = text.rfind("\n", 0, start) + 1
    return f"[… {start} characters above]\n" + text[start:]


async def _quietly(awaitable) -> None:
    try:
        await awaitable
    except Exception:  # noqa: BLE001 - closing something already broken
        pass


def _count_session(engine: str) -> None:
    try:
        from app.observability import browser_sessions_total

        browser_sessions_total.labels(engine=engine).inc()
    except Exception:  # noqa: BLE001 - metrics never break browsing
        pass


def _count_fallback(reason: str) -> None:
    try:
        from app.observability import browser_fallbacks_total

        browser_fallbacks_total.labels(reason=reason).inc()
    except Exception:  # noqa: BLE001
        pass


def _short(e: Exception) -> str:
    return str(e).split("\n", 1)[0][:200]


_browser = Browser()


def browser() -> Browser:
    return _browser
