"""The assistant on WhatsApp: incoming messages, replies, notifications and approvals.

A message from a linked number goes the same way as one typed in the app: guards.triage sorts it (private or
work), work goes through the Request Manager (department tools, quotas, approvals, audit), and private messages
run the agent with WHATSAPP_PRIVATE_TOOLS (context.channel = "whatsapp": no person-present tools, and the
person's own key is not used, see links.py). One conversation per person ("/reset" starts a new one).

Replies: short ones as WhatsApp text; long answers, tables and dashboards on the person's result page, with
the opening of the answer and the link in WhatsApp (format.py).

Out: every bell notification (service.notify) also goes to a linked number: as text inside WhatsApp's 24-hour
window, as the approved template outside it (cloud.Config.template). Approval requests reach linked admins with
Approve / Reject buttons; the result of approved work reaches a requester who asked on WhatsApp.

Meta's webhook must be answered at once: routes_whatsapp hands the payload to handle_payload, which queues each
new message (duplicates from Meta's retries are skipped) and returns.
"""
from __future__ import annotations

import contextvars
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy.orm import Session

from app import sortask
from app.acl.models import Subject
from app.db.session import SessionLocal, User
from app.whatsapp import cloud, lanes, links
from app.whatsapp import format as fmt
from app.whatsapp import scouts as wa_scouts

logger = logging.getLogger(__name__)

EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="whatsapp")
# Apart from the answers, which can take minutes: a few long ones must not hold up reminders or an approval.
SENDS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="whatsapp-send")
LINK_RE = re.compile(r"^[\s*_]*link\b[\s:#*_-]*(\d(?:[\s-]?\d){5})[\s*_.]*$", re.I)  # "LINK 123456", "link: 123 456"
APPROVAL_BUTTON = re.compile(r"ap:([0-9a-f]{32}):([yn])")
SEEN_SECONDS = 8 * 86400  # Meta retries undelivered webhooks for up to 7 days
STRANGER_SECONDS = 6 * 3600

HELP = ("This is TW-ai, the company assistant. Ask anything: research, products and prices, reminders, "
        "work requests for your departments.\n\n"
        "Send more while I'm working: your messages wait in line and are answered in order.\n\n"
        "Commands:\n/reset - start a new conversation (drops the messages in line)\n"
        "scout <Instagram reel link> <product> - add a reel to a scout's find (Research team)\n/page - the link to your result page\n"
        "/mute - stop notifications here\n/unmute - turn them back on\n/help - this message\n\n"
        "You can read and summarize your mail here; sending mail, your own files and saved details stay in the app.")
NOT_LINKED = ("This number isn't linked to a TW-ai account. Sign in to TW-ai, open Settings > WhatsApp, "
              "enter this number and send the code it shows here.")
ONLY_TEXT = ("I can read text, voice notes, photos, videos and documents (PDF, Word, Excel, text files) here. For "
             "other files, use the TW-ai app.")
IMAGE_MAX = 5 * 1024 * 1024    # WhatsApp's own limit for photos
VIDEO_MAX = 16 * 1024 * 1024   # and for videos
# A photo or video with no words: what most people send one for (owner, 2026-11-18: gadgets in reels).
VIDEO_ASK = "What's in this video? If it shows products or gadgets, list each one and find where to buy it."
IMAGE_ASK = "What's in this picture? If it shows products or gadgets, name each one and find where to buy it."
# Reply buttons the assistant offers with show_person (tools.show_person): the button's words are the answer.
ASK_BUTTON = "ask:"
# Pay / Cancel under the final page of a personal purchase (owner, 2026-12-23): only that tap clicks Pay.
PAY_BUTTON = "pay:"
# "Send as work" / "Keep private" under a message sorted as work (app/sortask.py): nothing is sent before the tap.
SORT_RE = re.compile(r"sort:([0-9a-f]{16}):([wp])")
SORT_EXCERPT = 300
HELD_SECONDS = 3600  # pictures wait for that answer in this process's memory only
PAY_RE = re.compile(r"pay:([0-9a-f]{16}):([yn])")
PAY_SECONDS = 15 * 60
PAY_BUSY = "Still working on your last message: nothing was clicked. Tap again once I've answered."
PAY_TEXT = 700  # longer details go in a message of their own above the buttons
VOICE_MAX = 12 * 1024 * 1024  # as the app's voice input (routes_voice.MAX_BYTES)
DOC_MAX = 20 * 1024 * 1024
NSFW_SAMPLE_CHARS = 4000
FAILED = "That request failed on the server. Try again in a moment."


# ---- one-time keys (Redis, shared by the gateway's workers; memory if Redis is down) ----
_memory: dict[str, float] = {}
_memory_lock = threading.Lock()


def _once(key: str, seconds: int) -> bool:
    """True the first time `key` is claimed within `seconds`."""
    from app.llm.model_manager import ledger

    r = ledger._r()
    if r is not None:
        try:
            return bool(r.set(key, "1", nx=True, ex=seconds))
        except Exception:  # noqa: BLE001 - fall back to this process's memory
            pass
    now = time.monotonic()
    with _memory_lock:
        for k in [k for k, until in _memory.items() if until < now]:
            del _memory[k]
        if key in _memory:
            return False
        _memory[key] = now + seconds
        return True


def _submit(fn, *args) -> None:
    """Each task in a fresh context: worker threads are reused, and context vars (channel, user_key) must not
    carry over from one person's message to the next."""
    pool = SENDS if fn in (_send_approval, _tell, _notify) or (
        fn is _received and APPROVAL_BUTTON.fullmatch(_text_of(args[0])[1])) else EXECUTOR
    pool.submit(contextvars.Context().run, _guarded, fn, *args)


def _guarded(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001 - the type only: the text could quote the message
        logger.error("whatsapp task failed: %s", type(e).__name__)


def _send(cfg: cloud.Config, phone: str, body: str) -> bool:
    try:
        cloud.send_text(cfg, phone, body)
        return True
    except (cloud.CloudError, Exception) as e:  # noqa: BLE001
        logger.warning("whatsapp send failed: %s %s", type(e).__name__, getattr(e, "code", ""))
        return False


# ---- in ----
def handle_payload(payload: dict[str, Any]) -> int:
    """Queue the new messages in a webhook call. Returns how many were queued."""
    queued = 0
    for message in cloud.incoming(payload):
        if _once(f"wa:seen:{message['id']}", SEEN_SECONDS):
            _waiting(message, True)
            _submit(_received, message)
            queued += 1
    return queued


# Messages taken on and not answered yet: Meta was told "received", so it won't send them again. Kept in Redis as
# message id -> the sender's number (never the text), for report_interrupted after a restart.
WAITING = "wa:waiting"
RESTARTED = "I was restarted before I finished. Please send again whatever I haven't answered."


def _waiting(message: dict, on: bool) -> None:
    from app.llm.model_manager import ledger

    r = ledger._r()
    if r is None:
        return
    try:
        if on:
            r.hset(WAITING, message["id"], message["from"])
        else:
            r.hdel(WAITING, message["id"])
    except Exception:  # noqa: BLE001 - only the note after a restart is lost
        logger.warning("whatsapp: waiting message not noted")


def _received(message: dict) -> None:
    """handle_message, and an answer also when it fails before getting anywhere (the database down, say)."""
    in_line = False
    try:
        in_line = handle_message(message)
    except Exception as e:  # noqa: BLE001 - the type only: the text could quote the message
        logger.error("whatsapp message failed: %s", type(e).__name__)
        with SessionLocal() as session:
            cfg = cloud.config(session)
            known = links.by_phone(session, message["from"]) is not None
        if cfg is not None and known:
            _send(cfg, message["from"], FAILED)
    finally:
        if not in_line:  # else _next does it, once it has run
            _waiting(message, False)


def report_interrupted() -> int:
    """At startup: tell the people whose messages the last stop cut off. They aren't run again by themselves: one may
    have been part-way through something."""
    from app.llm.model_manager import ledger

    r = ledger._r()
    if r is None:
        return 0
    try:
        pipe = r.pipeline()
        pipe.hvals(WAITING)
        pipe.delete(WAITING)
        phones = {p.decode() if isinstance(p, bytes) else str(p) for p in pipe.execute()[0]}
    except Exception:  # noqa: BLE001
        return 0
    if not phones:
        return 0
    with SessionLocal() as session:
        cfg = cloud.config(session)
        rows = [links.by_phone(session, p) for p in phones]
        known = [row.phone for row in rows if row is not None and links.in_window(row)]
    for phone in known if cfg is not None else []:
        SENDS.submit(_send, cfg, phone, RESTARTED)
    return len(known)


def _text_of(message: dict) -> tuple[str, str]:
    """(text, button id) of an incoming message."""
    kind = message.get("type")
    if kind == "text":
        return (message.get("text") or {}).get("body", ""), ""
    if kind == "interactive":
        reply = (message.get("interactive") or {}).get("button_reply") or {}
        return reply.get("title", ""), reply.get("id", "")
    if kind == "button":  # a quick-reply button on a template
        return (message.get("button") or {}).get("text", ""), ""
    return "", ""


def handle_message(message: dict, *, runner=None) -> bool:
    """True if the message now waits in line (lanes.py), False when it is dealt with."""
    arrived = time.monotonic()
    phone = message["from"]
    text, button = _text_of(message)
    with SessionLocal() as session:
        cfg = cloud.config(session)
        if cfg is None or (message.get("phone_id") and message["phone_id"] != cfg.phone_id):
            return False
        link = links.by_phone(session, phone)
        if link is None:
            _stranger(session, cfg, phone, text)
            return False
        user = session.get(User, link.user_id)
        if user is None or user.disabled:
            return False
        links.touch(session, link)
        cloud.mark_read(cfg, message["id"])
        pay, sort = button.startswith(PAY_BUTTON), SORT_RE.fullmatch(button)
        if button and not pay and not sort and not button.startswith(ASK_BUTTON):
            _button(session, cfg, phone, user, button)
            return False
        if pay or sort:
            user_id, thread = user.id, links.thread_id(link)
        else:
            got = _prepare(session, cfg, phone, link, user, message, text)
            if got is None:
                return False
            user_id, thread, text, heard, images, seen = got
    if pay:  # outside the database session: going on after Pay can take minutes
        answer_pay(cfg, user_id, thread, phone, button)
        return False
    if sort:
        return answer(cfg, user_id, thread, phone, "", runner=runner, message=message, arrived=arrived,
                      sort=(sort.group(1), "work" if sort.group(2) == "w" else "private"))
    if message.get("type") == "text" and (reel := wa_scouts.parse(text)) and wa_scouts.handle(
            user_id, *reel, lambda reply: _send(cfg, phone, reply)):
        sortask.drop(user_id, thread)
        return False
    return answer(cfg, user_id, thread, phone, text.strip(), runner=runner, heard=heard, images=images, seen=seen,
                  message=message, arrived=arrived)


def _prepare(session: Session, cfg: cloud.Config, phone: str, link, user: User, message: dict, text: str):
    """(user id, thread, text to answer, words heard, pictures, words seen) for a message, or None when it was dealt
    with here (a code, a command, a file kept for later, something unreadable)."""
    from app.whatsapp import codes

    if message.get("type") == "text":
        step = _code_step(cfg, phone, user.id, text)
        if step is True:
            return None
        if step:  # the code went in: tell the agent (not the code), as this turn's message
            text = step
    heard, images, seen = "", None, ""
    if message.get("type") in ("audio", "document"):
        got = _media(session, cfg, phone, link, message)
        if got is None:
            return None
        text, heard = got
        step = _code_step(cfg, phone, user.id, codes.spoken(text) if heard else text)  # said aloud, or as a caption
        if step is True:
            return None
        if step:
            text, heard = step, ""
    elif message.get("type") in ("image", "video"):
        got = _visual(session, cfg, phone, link, message)
        if got is None:
            return None
        text, images, seen = got
        if (message.get(message["type"]) or {}).get("caption"):
            step = _code_step(cfg, phone, user.id, text)
            if step is True:
                return None
            text = step or text
    elif message.get("type") not in ("text", "interactive", "button") or not text.strip():
        _send(cfg, phone, ONLY_TEXT)
        return None
    elif _command(session, cfg, phone, link, user, text):
        return None
    return user.id, links.thread_id(link), text, heard, images, seen


# ---- one-time codes (codes.py): the person's reply goes into the page, never to the model ----
CODE_ASK = ("{what} for {site}: reply with just the code. It goes straight into the page; the assistant "
            "doesn't see it. (Expires in 5 minutes. Send anything else to cancel.)")
CODE_ENTERED = ("[The person sent the code through the secure code prompt and it was typed into field [{ref}] "
                "on {site}. You don't see it. Read the page and carry on: press its Verify/Continue button if it "
                "has one.]")
CODE_LATE = ("That looks like a code, but the code prompt has expired, so I didn't use it or pass it on. If the "
             "site still needs it, ask me to carry on and I'll ask for it again (the site may send a new one).")
CODE_FAILED = "I couldn't enter the code: {why}. I didn't pass it on. Tell me to carry on to try again."


def ask_code(user_id: str, ref: int, what: str, site: str, scope: str) -> str:
    """For tools.ask_person_for_code: wait for this person's code for field [ref] and ask them for it.
    "Sent" or an ERROR line for the model."""
    from app.whatsapp import codes

    with SessionLocal() as session:
        cfg = cloud.config(session)
        link = links.get(session, user_id)
        if cfg is None or link is None or not link.phone:
            return "ERROR: this person has no linked WhatsApp number."
        if not links.in_window(link):
            return "ERROR: WhatsApp only allows replies within 24 hours of the person's last message."
        phone = link.phone
    codes.ask(user_id, ref, what, site, scope)
    if not _send(cfg, phone, CODE_ASK.format(what=what[:1].upper() + what[1:], site=site)):
        codes.cancel(user_id)
        return "ERROR: the message couldn't be sent on WhatsApp."
    lanes.asked(user_id)
    return "Sent"


def _code_step(cfg: cloud.Config, phone: str, user_id: str, text: str) -> bool | str | None:
    """Before anything else reads a text message: True if it was a code and is dealt with here (never passed on),
    a message for the agent if the code was entered, None if it goes on as usual (and cancels a waiting prompt)."""
    from app.whatsapp import codes

    code = codes.code_in(text)
    if code is None:
        if text.strip() and codes.waiting(user_id):
            codes.cancel(user_id)
        return None
    prompt = codes.take(user_id)
    if prompt is None:
        if codes.late(user_id, text):
            _send(cfg, phone, CODE_LATE)
            return True
        return None  # no prompt lately: an ordinary message with a number in it
    why = _enter_code(user_id, prompt, code)
    if why:
        _send(cfg, phone, CODE_FAILED.format(why=why))
        return True
    codes.used(user_id)
    _send(cfg, phone, "Code entered.")
    return CODE_ENTERED.format(ref=prompt["ref"], site=prompt["site"])


def _enter_code(user_id: str, prompt: dict, code: str) -> str:
    """Type the code into the prompt's field: "" when done, else why not (never the code)."""
    from app.browsing import logins
    from app.browsing.browser import SECRET_NOT_ENTERED, BrowserError, browser
    from app.wallet import insecure, site_of

    b = browser()
    key = logins.session_key(user_id, prompt["scope"])
    if not b.has(key):
        return "the browser had closed"

    def same_site(url: str) -> str | None:
        return insecure(url) if site_of(url) == prompt["site"] else "the page had moved to another site"

    try:
        done = b.call(b.fill_value, key, int(prompt["ref"]), code, same_site, True)
    except BrowserError as e:
        return str(e).removeprefix("not filled: ")
    except Exception as e:  # noqa: BLE001 - the type only
        logger.warning("whatsapp code entry failed: %s", type(e).__name__)
        return "the page didn't respond"
    if done == SECRET_NOT_ENTERED:
        return "the page had to be reopened"
    return ""


# ---- Pay / Cancel (browser_commit on WhatsApp): the person's own go-ahead, by button ----
def _wants_pay(out) -> bool:
    return out.outcome == "confirm" and out.confirm is not None and out.confirm.tool == "browser_commit"


def _sig(args: dict) -> str:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _subject_and_key(user_id: str):
    with SessionLocal() as session:
        user = session.get(User, user_id)
        return Subject(id=user.id, roles=tuple(user.roles or ())), links.chat_key(session, user_id)


def _ask_to_pay(cfg: cloud.Config, user_id: str, thread: str, phone: str, confirm) -> None:
    """The run waits on browser_commit: a screenshot of the page with what it will do, and Pay / Cancel buttons
    that work once, for this exact step (PAY_SECONDS)."""
    import json
    import secrets

    from app import shortstore
    from app.browsing import logins
    from app.browsing.browser import browser
    from app.orchestrator import execution

    subject, key = _subject_and_key(user_id)
    pending = execution.private_pending(subject, thread, key)
    if pending is None or pending["tool"] != "browser_commit":
        _send(cfg, phone, "That step is no longer waiting. Ask me to carry on.")
        return
    nonce = secrets.token_hex(8)
    shortstore.put(f"wa:pay:{nonce}", json.dumps({"user": user_id, "thread": thread, "sig": _sig(pending["args"])}),
                   PAY_SECONDS)
    lines = [str(confirm.details.get(k, "")).strip() for k in ("summary", "label")]
    what = f"*{confirm.title}*\n" + "\n".join(x for x in lines if x)
    whole = [what] if len(what) <= PAY_TEXT else fmt.chunks(what)  # they agree to all of it, so they see all of it
    caption = (what if len(what) <= PAY_TEXT else f"*{confirm.title}*\nThe full details are in the message above.") + (
        "\n\nCheck the page above. Tap *Pay* to go ahead (the button works once, for 15 minutes), or *Cancel*.")
    picture = None
    b = browser()
    session_key = logins.session_key(user_id, "whatsapp")
    if b.has(session_key):
        try:
            picture = b.call(b.screen, session_key)[0]
        except Exception:  # noqa: BLE001 - the buttons still go
            picture = None
    yes = "Pay" if confirm.purchase else "Go ahead"
    try:
        if picture is not None:
            cloud.send_image(cfg, phone, picture, "The page now")
        if len(what) > PAY_TEXT:
            for part in whole:
                cloud.send_text(cfg, phone, part)
        cloud.send_buttons(cfg, phone, caption, [(f"{PAY_BUTTON}{nonce}:y", yes), (f"{PAY_BUTTON}{nonce}:n", "Cancel")])
    except (cloud.CloudError, Exception) as e:  # noqa: BLE001
        logger.warning("whatsapp pay buttons failed: %s %s", type(e).__name__, getattr(e, "code", ""))
        _send(cfg, phone, "I couldn't show the Pay button. Ask me to carry on to try again.")


def answer_pay(cfg: cloud.Config, user_id: str, thread: str, phone: str, button: str, *, runner=None) -> None:
    from app.orchestrator.context import channel, dashboards, shown_on_whatsapp

    lane, _ = lanes.claim(user_id, thread)
    if not lane:  # a tap on Pay never waits in line: what it was for may change meanwhile
        _send(cfg, phone, PAY_BUSY)
        return
    tokens = [(var, var.set(value)) for var, value in ((channel, "whatsapp"), (dashboards, None),
                                                       (shown_on_whatsapp, []))]
    try:
        _answer_pay(cfg, user_id, thread, phone, button, runner=runner)
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
        _go_on(cfg, user_id, thread, phone, lane)


def _answer_pay(cfg: cloud.Config, user_id: str, thread: str, phone: str, button: str, *, runner=None) -> None:
    import json

    from app import inflight, shortstore
    from app.api import routes_chat
    from app.orchestrator import execution
    from app.orchestrator.context import dashboards

    match = PAY_RE.fullmatch(button)
    raw = shortstore.pop(f"wa:pay:{match.group(1)}") if match else None
    ask = json.loads(raw) if raw else None
    if ask is None or ask["user"] != user_id or ask["thread"] != thread:
        _send(cfg, phone, "That button has expired or was already used. Ask me to carry on and I'll show it again.")
        lanes.asked(user_id)  # a newer Pay question may still wait: the line stays on hold
        return
    approve = match.group(2) == "y"
    subject, key = _subject_and_key(user_id)
    with SessionLocal() as session:
        link = links.get(session, user_id)
        files = links.files_context(session, link) if link is not None else None
    pending = execution.private_pending(subject, thread, key)
    if pending is None or pending["tool"] != "browser_commit" or _sig(pending["args"]) != ask["sig"]:
        _send(cfg, phone, "That step is no longer waiting, so nothing was clicked.")
        return
    try:
        running = inflight.start(user_id, thread, "", "confirm")
    except inflight.Busy:
        _send(cfg, phone, PAY_BUSY)
        shortstore.put(f"wa:pay:{match.group(1)}", raw, PAY_SECONDS)
        return
    made: list = []
    dashboards.set(made)
    ok = False
    try:
        with routes_chat._private_slot(subject) as free:
            if not free:
                _send(cfg, phone, routes_chat.BUSY_MESSAGE)
                lanes.asked(user_id)
                shortstore.put(f"wa:pay:{match.group(1)}", raw, PAY_SECONDS)
                ok = True
                return
            _send(cfg, phone, "Going ahead…" if approve else "Cancelled: nothing was clicked.")
            resume = runner or execution.resume_private
            result = resume(subject, thread, key, approved=approve, tool=pending["tool"], args=pending["args"],
                            mode=pending["mode"], reason="" if approve else "the person tapped Cancel",
                            attachments=files)
        out = routes_chat._private_reply(thread, pending["mode"], result)
        ok = True
    except execution.StaleApproval:
        _send(cfg, phone, "That step is no longer waiting, so nothing was clicked.")
        ok = True
        return
    except Exception as e:  # noqa: BLE001 - the type only
        logger.error("whatsapp pay failed: %s", type(e).__name__)
        _send(cfg, phone, FAILED)
        return
    finally:
        inflight.finish(running, ok)
    if _wants_pay(out):
        _ask_to_pay(cfg, user_id, thread, phone, out.confirm)
        lanes.asked(user_id)
        return
    deliver(cfg, user_id, phone, _reply_text(out), list(out.dashboards or made))
    if out.outcome == "confirm":
        lanes.asked(user_id)


# ---- card payments (app/cardform.py): the card goes in on TW-ai's own page, never through WhatsApp ----
CARD_LINK = ("To pay on {site}, enter your card here: {url}\n\nYou can pick a saved card or add one (and save it). "
             "The CVV is asked each time and never saved. It goes straight into the payment page: it isn't sent "
             "on WhatsApp, and the assistant doesn't see it. The link works for 10 minutes. Never send card "
             "numbers in this chat.")


def send_card_link(user_id: str, token: str, site: str) -> str:
    """For tools.ask_person_for_card on WhatsApp. "Sent" or an ERROR line for the model."""
    base = links.base_url()
    if not base:
        return "ERROR: card forms need the server's address (PUBLIC_APP_URL), which isn't set."
    with SessionLocal() as session:
        cfg = cloud.config(session)
        link = links.get(session, user_id)
        if cfg is None or link is None or not link.phone:
            return "ERROR: this person has no linked WhatsApp number."
        if not links.in_window(link):
            return "ERROR: WhatsApp only allows replies within 24 hours of the person's last message."
        phone = link.phone
    if not _send(cfg, phone, CARD_LINK.format(site=site, url=f"{base}/ui/#card={token}")):
        return "ERROR: the message couldn't be sent on WhatsApp."
    lanes.asked(user_id)
    return "Sent"


LOGIN_LINK = ("To sign in on {site}, open this secure form: {url}\n\nPick a login {whose} or enter one (you can save it "
              "for next time). It's typed straight into {site}: it isn't sent on WhatsApp, and the assistant doesn't see "
              "it. The link works for 10 minutes. Never send passwords in this chat.")


def send_login_link(user_id: str, token: str, site: str, department: str = "") -> str:
    """For tools.ask_person_for_login on WhatsApp. "Sent" or an ERROR line for the model."""
    base = links.base_url()
    if not base:
        return "ERROR: login forms need the server's address (PUBLIC_APP_URL), which isn't set."
    with SessionLocal() as session:
        cfg = cloud.config(session)
        link = links.get(session, user_id)
        if cfg is None or link is None or not link.phone:
            return "ERROR: this person has no linked WhatsApp number."
        if not links.in_window(link):
            return "ERROR: WhatsApp only allows replies within 24 hours of the person's last message."
        phone = link.phone
    whose = "saved for your department" if department else "from your saved details"
    if not _send(cfg, phone, LOGIN_LINK.format(site=site, url=f"{base}/ui/#login={token}", whose=whose)):
        return "ERROR: the message couldn't be sent on WhatsApp."
    lanes.asked(user_id)
    return "Sent"


def carry_on(user_id: str, note: str, department: str = "") -> None:
    """The person finished something on TW-ai's page (the card or login form): run the WhatsApp agent on with `note` as
    their message, in the background like any WhatsApp message. department: the form was for that department's work, so
    the note goes there, unsorted."""
    with SessionLocal() as session:
        cfg = cloud.config(session)
        link = links.get(session, user_id)
        if cfg is None or link is None or not link.phone:
            return
        thread, phone = links.thread_id(link), link.phone
    _submit(_carry_on, cfg, user_id, thread, phone, note, department)


def _carry_on(cfg: cloud.Config, user_id: str, thread: str, phone: str, note: str, department: str) -> None:
    answer(cfg, user_id, thread, phone, note, work=department)


def _visual(session: Session, cfg: cloud.Config, phone: str, link, message: dict) -> tuple[str, list, str] | None:
    """A photo or video: (what to answer, pictures for the model, words spoken in the video), or None when
    there's nothing to answer. Nothing is stored: the pictures go to the model for this turn only."""
    from fastapi import HTTPException

    from app.request_manager import guards
    from app.whatsapp import media

    kind = message["type"]
    obj = message.get(kind) or {}
    try:
        data, mime = cloud.download_media(cfg, str(obj.get("id", "")), VIDEO_MAX if kind == "video" else IMAGE_MAX)
    except cloud.MediaTooLarge:
        _send(cfg, phone, "That's too large for me (photos up to 5 MB, videos up to 16 MB).")
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("whatsapp media download failed: %s", type(e).__name__)
        _send(cfg, phone, "I couldn't fetch that from WhatsApp. Try sending it again.")
        return None
    caption = str(obj.get("caption") or "").strip()
    spoken = ""
    try:
        if kind == "image":
            pictures = [media.image(data, mime)]
        else:
            _send(cfg, phone, "Watching the video…")
            pictures, audio, _seconds = media.video(data)
            if audio:
                from app.api import routes_voice

                try:
                    routes_voice._throttle(link.user_id)
                    spoken = str(routes_voice.transcribe(audio).get("text") or "").strip()
                except HTTPException:
                    spoken = ""  # the pictures still go; the words are a bonus
    except media.MediaError as e:
        _send(cfg, phone, str(e))
        return None
    if spoken:
        flagged, _why = guards.is_nsfw(spoken[:NSFW_SAMPLE_CHARS])
        if flagged:  # as a document: refused and reported
            guards.report_nsfw(session, link.user_id, f"[WhatsApp video, spoken words] {spoken[:2000]}")
            _send(cfg, phone, "I can't help with that video. As the company's rules require, it was reported to HR and "
                              "the admin.")
            return None
    if not pictures:
        _send(cfg, phone, "I couldn't get any pictures out of that video.")
        return None
    return caption or (VIDEO_ASK if kind == "video" else IMAGE_ASK), pictures, spoken


def _media(session: Session, cfg: cloud.Config, phone: str, link, message: dict) -> tuple[str, str] | None:
    """A voice note becomes its words (local Whisper, as the app's mic button); a document's text is kept with the
    conversation for links.FILE_DAYS. Returns (text to answer, words heard) or None when there's nothing to answer."""
    from fastapi import HTTPException

    kind = message["type"]
    obj = message.get(kind) or {}
    try:
        data, mime = cloud.download_media(cfg, str(obj.get("id", "")), VOICE_MAX if kind == "audio" else DOC_MAX)
    except cloud.MediaTooLarge:
        _send(cfg, phone, "That file is too large to read here (voice notes up to about 3 minutes, documents up to "
                          "20 MB). Upload it in the TW-ai app instead.")
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("whatsapp media download failed: %s", type(e).__name__)
        _send(cfg, phone, "I couldn't fetch that file from WhatsApp. Try sending it again.")
        return None
    if kind == "audio":
        from app.api import routes_voice

        try:
            routes_voice._throttle(link.user_id)
            heard = str(routes_voice.transcribe(data).get("text") or "").strip()
        except HTTPException as e:
            _send(cfg, phone, "Too many voice notes in a minute: wait a moment." if e.status_code == 429
                  else "Voice notes can't be transcribed right now. Type it instead.")
            return None
        if not heard:
            _send(cfg, phone, "I couldn't make out any words in that voice note.")
            return None
        return heard, heard
    from app.api.routes_chat import safe_filename
    from app.request_manager import guards
    from app.storage.attachments import extract_text

    name = safe_filename(obj.get("filename") or "document")
    text = extract_text(name, mime, data)
    if text is None:
        _send(cfg, phone, f"I can't read {name}: PDF, Word, Excel and text files work.")
        return None
    flagged, _why = guards.is_nsfw(text[:NSFW_SAMPLE_CHARS])
    if flagged:  # as an upload in the app: refused and reported
        guards.report_nsfw(session, link.user_id, f"[WhatsApp document {name}] {text[:2000]}")
        _send(cfg, phone, "I can't read that document. As the company's rules require, it was reported to HR and the admin.")
        return None
    links.add_file(session, link, name, text)
    caption = str(obj.get("caption") or "").strip()
    if not caption:
        _send(cfg, phone, f"Got {name}. Ask me about it: I'll keep it with this conversation for "
                          f"{links.FILE_DAYS} days (/reset clears it).")
        return None
    return caption, ""


def _stranger(session: Session, cfg: cloud.Config, phone: str, text: str) -> None:
    match = LINK_RE.match(text or "")
    if match:
        row = links.confirm(session, phone, re.sub(r"\D", "", match.group(1)))
        if row is not None:
            user = session.get(User, row.user_id)
            _send(cfg, phone, f"Linked to your TW-ai account ({user.username if user else row.user_id}).\n\n{HELP}")
        elif _once(f"wa:badcode:{phone}", 60):
            _send(cfg, phone, "That code didn't match, or it expired. Get a new one in TW-ai under Settings > WhatsApp, and send it "
                  "from the same WhatsApp number you entered there.")
        return
    if _once(f"wa:stranger:{phone}", STRANGER_SECONDS):
        _send(cfg, phone, NOT_LINKED)


def _command(session: Session, cfg: cloud.Config, phone: str, link, user: User, text: str) -> bool:
    cmd = text.strip().lower()
    if cmd in ("/reset", "/new"):
        dropped = _drop_line(user.id, links.thread_id(link))
        link.thread_version += 1
        links.clear_files(session, link)
        _send(cfg, phone, "New conversation started." + (f" Dropped from the line: {dropped}." if dropped else ""))
    elif cmd in ("/help", "help", "/start"):
        _send(cfg, phone, HELP)
    elif cmd == "/page":
        url = links.page_url(session, link) if links.base_url() else ""
        _send(cfg, phone, f"Your result page: {url}" if url else "Result pages aren't set up on this server yet.")
    elif cmd in ("/mute", "/stop"):
        link.notify = False
        session.commit()
        _send(cfg, phone, "Notifications here are off. They stay on in the app. Send /unmute to turn them back on.")
    elif cmd == "/unmute":
        link.notify = True
        session.commit()
        _send(cfg, phone, "Notifications here are on again.")
    elif LINK_RE.match(text):
        _send(cfg, phone, f"This number is already linked to {user.username}.")
    else:
        return False
    return True


# ---- messages sent while one is being answered (lanes.py) ----
IN_LINE = "Got it. I'll answer this as soon as I've finished your last message."
IN_LINE_AT = "Got it. This is number {place} in line."
LINE_FULL = "You already have {n} messages waiting. Send this one again once I've answered some."
ON_HOLD = "Waiting for your answer above. After that (or after any other message) I'll go on with:\n{messages}"
HOLD_EXCERPT = 80


def answer(cfg: cloud.Config, user_id: str, thread: str, phone: str, text: str, *, runner=None, heard: str = "",
           images: list | None = None, seen: str = "", sort: tuple[str, str] | None = None,
           work: str = "", message: dict | None = None, arrived: float | None = None) -> bool:
    """Answer one message now, or put it in line while another is being answered (True). `images`: pictures the model
    looks at on this turn (a photo, or a video's frames); `seen`: the words spoken in that video; `sort`: (question,
    "work" or "private"), the tap that answers _ask_sort; `work`: a department whose work goes on (carry_on); `message`: as it came from Meta; `arrived`: when
    (time.monotonic)."""
    turn = {"text": text, "runner": runner, "heard": heard, "images": images, "seen": seen, "sort": sort, "work": work}
    item = lanes.Item({"cfg": cfg, "phone": phone, "message": message, "turn": turn},
                      time.monotonic() if arrived is None else arrived)
    lane, place = lanes.claim(user_id, thread, item)
    if place:
        _send(cfg, phone, IN_LINE if place == 1 else IN_LINE_AT.format(place=place))
        return True
    if not lane:
        _send(cfg, phone, LINE_FULL.format(n=lanes.MAX_WAITING))
        return False
    _turn(cfg, user_id, thread, phone, lane, turn)
    return False


def _turn(cfg: cloud.Config, user_id: str, thread: str, phone: str, lane: str, turn: dict) -> None:
    """Triage and run one message like the app's chat box does, reply, then go on with the next in line. The WhatsApp
    context (channel, dashboards, what show_person sent) is this turn's only: put back afterwards."""
    from app.orchestrator.context import channel, dashboards, shown_on_whatsapp

    tokens = [(var, var.set(value)) for var, value in ((channel, "whatsapp"), (dashboards, None),
                                                       (shown_on_whatsapp, []))]
    try:
        _answer(cfg, user_id, thread, phone, **turn)
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
        _go_on(cfg, user_id, thread, phone, lane)


def _go_on(cfg: cloud.Config, user_id: str, thread: str, phone: str, lane: str) -> None:
    lane, item, held = lanes.release(user_id, thread, lane)
    if item is not None:
        _submit(_next, user_id, thread, lane, item)
    elif held:
        said = [" ".join(i.work["turn"]["text"].split()) or "your tap on a button" for i in held]
        _send(cfg, phone, ON_HOLD.format(messages="\n".join(
            f"- {t[:HOLD_EXCERPT]}{'…' if len(t) > HOLD_EXCERPT else ''}" for t in said)))


def _next(user_id: str, thread: str, lane: str, item: lanes.Item) -> None:
    """Run a message that waited, if the person still has this conversation on this number."""
    cfg, phone, message = item.work["cfg"], item.work["phone"], item.work["message"]
    started = False
    try:
        with SessionLocal() as session:
            user, link = session.get(User, user_id), links.get(session, user_id)
            allowed = (user is not None and not user.disabled and link is not None and link.phone == phone
                       and links.thread_id(link) == thread)
        if not allowed:
            _drop_line(user_id, thread)
            return
        if message:
            cloud.mark_read(cfg, message["id"])  # "typing..." again
        started = True
        _turn(cfg, user_id, thread, phone, lane, item.work["turn"])
    except Exception as e:  # noqa: BLE001 - the type only: the text could quote the message
        logger.error("whatsapp message in line failed: %s", type(e).__name__)
        _send(cfg, phone, FAILED)
    finally:
        if message:
            _waiting(message, False)
        if not started:  # _turn hands the lane over itself
            _go_on(cfg, user_id, thread, phone, lane)


def _drop_line(user_id: str, thread: str) -> int:
    dropped = lanes.drop(user_id, thread)
    for item in dropped:
        if item.work["message"]:
            _waiting(item.work["message"], False)
    return len(dropped)


def _answer(cfg: cloud.Config, user_id: str, thread: str, phone: str, text: str, *, runner=None, heard: str = "",
           images: list | None = None, seen: str = "", sort: tuple[str, str] | None = None, work: str = "") -> None:
    from fastapi import HTTPException

    from app import inflight
    from app.api import routes_chat
    from app.orchestrator import execution
    from app.orchestrator.context import dashboards

    with SessionLocal() as session:
        user = session.get(User, user_id)
        subject = Subject(id=user.id, roles=tuple(user.roles or ()))
        key = links.chat_key(session, user_id)
        files = links.files_context(session, links.get(session, user_id))
    made: list = []
    dashboards.set(made)
    try:
        running = inflight.start(user_id, thread, text, "whatsapp")
    except inflight.Busy:
        _send(cfg, phone, "Still working on your last message. Send this again once I've answered it.")
        return
    ok = False
    try:
        with SessionLocal() as session:
            if work:  # it is that department's already: no sorting, no question
                question = {"message": text, "mode": "single", "department": work, "action": None}
                first = routes_chat.Sorted("single", routes_chat._send_as_work(
                    thread, subject, key, session, question, remember=False), text, None)
            else:
                first = routes_chat._before_the_model(
                    routes_chat.ChatIn(message=text, thread_id=thread, question=sort[0] if sort else None,
                                       sort_as=sort[1] if sort else None), subject, key, session, remember=False)
        text, finished = first.message, first.finished
        if first.question is not None:  # their answer: the pictures sent with that message, if any
            images, seen = _held_pictures(user_id, first.question["id"])
        mode = whatsapp_mode(first.mode, text)
        if finished is None:
            with routes_chat._private_slot(subject) as free:
                if not free:
                    first.undo(subject, thread, key)
                    if first.question is not None:
                        lanes.asked(user_id)
                        if images:
                            _hold_pictures(user_id, first.question["id"], images, seen)
                    _send(cfg, phone, routes_chat.BUSY_MESSAGE)
                    ok = True
                    return
                run = runner or execution.run
                extra = {}
                if images:
                    # One agent looks at the pictures once per step; a team would send them with every call.
                    mode = "single"
                    spoken = (f"Words spoken in the video (transcribed): {seen}" if seen else "")
                    files = "\n\n".join(x for x in (files, spoken) if x) or None
                    extra["images"] = images
                result = run(subject, text, thread, mode, None, chat_key=key, attachments=files, **extra)
            out = routes_chat._private_reply(thread, mode, result)
        else:
            out = finished
        ok = True
    except HTTPException as e:  # the question was answered already, or a new message replaced it
        _send(cfg, phone, str(e.detail))
        lanes.asked(user_id)  # the newer question, if any, still waits
        ok = True
        return
    except Exception as e:  # noqa: BLE001 - the type only: the text could quote the message
        logger.error("whatsapp answer failed: %s", type(e).__name__)
        _send(cfg, phone, FAILED)
        return
    finally:
        inflight.finish(running, ok)
    if _wants_pay(out):
        _ask_to_pay(cfg, user_id, thread, phone, out.confirm)
        lanes.asked(user_id)
        return
    if out.confirm is not None and out.confirm.tool == routes_chat.SORT_QUESTION:
        if images:
            _hold_pictures(user_id, out.confirm.question, images, seen)
        _ask_sort(cfg, phone, out.confirm)
        lanes.asked(user_id)
        return
    note = f'_Heard: "{heard[:300]}{"…" if len(heard) > 300 else ""}"_' if heard else ""
    deliver(cfg, user_id, phone, _reply_text(out), list(out.dashboards or made), note=note)
    if out.outcome == "confirm":  # a go-ahead in the app
        lanes.asked(user_id)


# ---- work or private? (app/sortask.py) ----
def _ask_sort(cfg: cloud.Config, phone: str, confirm) -> None:
    said = confirm.message if len(confirm.message) <= SORT_EXCERPT else confirm.message[:SORT_EXCERPT] + "…"
    body = (f"*{confirm.title}*\n\n\"{said}\"\n\nAs work, the team can see it and it's kept in the work records. "
            "Nothing has been sent yet. Tap one, or reply *work* or *private*.")
    try:
        cloud.send_buttons(cfg, phone, body, [(f"sort:{confirm.question}:w", "Send as work"),
                                              (f"sort:{confirm.question}:p", "Keep private")])
    except Exception as e:  # noqa: BLE001 - the type only; the typed answers work without the buttons
        logger.warning("whatsapp sort question failed: %s %s", type(e).__name__, getattr(e, "code", ""))
        _send(cfg, phone, body)


_pictures: dict[str, tuple[str, float, list, str]] = {}  # person -> (question, until, pictures, words spoken)


def _hold_pictures(user_id: str, question: str, images: list, seen: str) -> None:
    now = time.monotonic()
    with _memory_lock:
        for who in [w for w, held in _pictures.items() if held[1] < now]:
            del _pictures[who]
        _pictures[user_id] = (question, now + HELD_SECONDS, images, seen)


def _held_pictures(user_id: str, question: str) -> tuple[list | None, str]:
    with _memory_lock:
        held = _pictures.pop(user_id, None)
    if held is None or held[0] != question or held[1] < time.monotonic():
        return None, ""
    return held[2], held[3]


# Booking, ordering and buying on WhatsApp go to the single agent (owner, 2026-11-18): it has the WhatsApp
# instructions in one place (show the options, ask, stop), and a team handing a booking around cost more and asked less.
BOOKING_WORDS = re.compile(r"\b(book|booking|ticket|tickets|showtimes?|seats?|reserve|reservation|order|buy|"
                           r"purchase|checkout|cab|taxi|flight|train|hotel|table for)\b", re.I)


def whatsapp_mode(mode: str, text: str) -> str:
    return "single" if mode in ("agents", "team") and BOOKING_WORDS.search(text or "") else mode


def show(user_id: str, message: str, picture: bytes | None, choices: list[str], mime: str = "image/jpeg") -> str:
    """For tools.show_person: a screenshot (or just the question) and up to three reply buttons, sent to this
    person's linked number while their 24-hour window is open. "Sent" or an ERROR line for the model."""
    with SessionLocal() as session:
        cfg = cloud.config(session)
        link = links.get(session, user_id)
        if cfg is None or link is None or not link.phone:
            return "ERROR: this person has no linked WhatsApp number."
        if not links.in_window(link):
            return "ERROR: WhatsApp only allows replies within 24 hours of the person's last message."
        phone = link.phone
    try:
        if picture is not None:
            cloud.send_image(cfg, phone, picture, message, mime=mime)
            if choices:
                cloud.send_buttons(cfg, phone, "Tap one, or type your answer.",
                                   [(f"{ASK_BUTTON}{n}", c) for n, c in enumerate(choices, 1)])
        elif choices:
            cloud.send_buttons(cfg, phone, message, [(f"{ASK_BUTTON}{n}", c) for n, c in enumerate(choices, 1)])
        else:
            cloud.send_text(cfg, phone, message)
    except (cloud.CloudError, Exception) as e:  # noqa: BLE001 - the type only: never the content
        logger.warning("whatsapp show failed: %s %s", type(e).__name__, getattr(e, "code", ""))
        return "ERROR: the picture couldn't be sent on WhatsApp. Describe the page in words instead."
    lanes.asked(user_id)
    return "Sent"


def _reply_text(out) -> str:
    if out.outcome == "flagged_nsfw":
        return "I can't help with that. As the company's rules require, this message was reported to HR and the admin."
    if out.outcome == "confirm" and out.confirm is not None:
        return f"This needs your go-ahead in the TW-ai app ({out.confirm.title}): {links.base_url()}/ui/"
    return out.reply or "Done."


def deliver(cfg: cloud.Config, user_id: str, phone: str, text: str, dashboards: list | None = None,
            title: str = "Your answer", note: str = "") -> None:
    """Send an answer: as text if it fits, else its opening plus the person's result page. `note` goes first
    (what was heard in a voice note)."""
    head = f"{note}\n\n" if note else ""
    with SessionLocal() as session:
        link = links.get(session, user_id)
        if link is not None and fmt.needs_page(text, dashboards) and links.base_url():
            url = links.save_page(session, link, fmt.title_of(text, title), text, dashboards or [])
            what = "Full answer and charts" if dashboards else "Full answer"
            _send(cfg, phone, f"{head}{fmt.preview(text)}\n\n{what}: {url}")
            return
    for part in fmt.chunks(head + fmt.to_whatsapp(text)):
        _send(cfg, phone, part)


# ---- approvals by button ----
def _button(session: Session, cfg: cloud.Config, phone: str, user: User, button: str) -> None:
    match = APPROVAL_BUTTON.fullmatch(button)
    if not match:
        _send(cfg, phone, "That button has expired.")
        return
    from app.db.session import Approval
    from app.request_manager import approvals as approvals_store
    from app.request_manager.router import resolve_approval

    pending = session.get(Approval, match.group(1))
    if pending is not None and not approvals_store.may_decide(user.roles, pending):
        _send(cfg, phone, "Only the Accounts team can approve company payments." if approvals_store.for_accounts(pending)
              else "Only the admin can approve requests.")
        return
    approve = match.group(2) == "y"
    if approve and pending is not None and approvals_store.needs_someone_else(session, pending, user.id):
        _send(cfg, phone, "You raised this payment: another Accounts member has to approve it.")
        return
    row, won = approvals_store.decide(session, match.group(1), approve=approve, decided_by=user.id,
                                      reason="decided on WhatsApp")
    if row is None:
        _send(cfg, phone, "That request no longer exists.")
        return
    if not won:
        _send(cfg, phone, f"Already {row.state}.")
        return
    _send(cfg, phone, "Approved. Running it now." if approve else "Rejected.")
    result = resolve_approval(session, row)
    if approve:
        _send(cfg, phone, {"ok": "Done.", "pending_approval": "It needs another approval (sent to you)."}.get(
            result.outcome, f"It didn't finish: {result.reason[:300]}" if result.reason else "It didn't finish."))


APPROVAL_ARGS = 500  # the details that fit a button message (1024 characters in all)


def approval_requested(session: Session, approval) -> None:
    """A work request waits for approval: Approve / Reject buttons to each linked approver (the admins; Accounts
    members for a payment with the company's card)."""
    from app.request_manager import approvals as approvals_store

    try:
        admins = approvals_store.deciders(session, approval)
        rows = [(u, links.get(session, u.id)) for u in admins]
    except Exception:  # noqa: BLE001 - never fail the request over this
        return
    targets = [(u.id, row.phone) for u, row in rows if row is not None and row.phone]
    if not targets:
        return
    requester = session.get(User, approval.subject_id)
    args = "\n".join(f"{k}: {v}" for k, v in (approval.tool_args or {}).items() if v not in ("", None))
    # They approve exactly these details, so only whole ones get an Approve button.
    whole = len(args) <= APPROVAL_ARGS
    if not whole:
        args = args[:APPROVAL_ARGS] + "… (cut short: open Approvals in the TW-ai app to read all of it and approve)"
    message = approval.message if len(approval.message) <= 200 else approval.message[:200] + "… (cut short)"
    body = (f"*Approval needed* ({approval.department})\nFrom: {requester.username if requester else approval.subject_id}\n"
            f"Action: {approval.tool}" + (f"\n{args}" if args else "") + f"\n\nRequest: {message}")
    _submit(_send_approval, session.get_bind(), approval.id, f"{approval.tool} for {approval.department}", body, targets,
            whole)


def _send_approval(bind, approval_id: str, short: str, body: str, targets: list[tuple[str, str]],
                   whole: bool = True) -> None:
    with Session(bind=bind) as session:
        cfg = cloud.config(session)
        if cfg is None:
            return
        for user_id, phone in targets:
            row = links.get(session, user_id)
            if row is None or row.phone != phone:
                continue
            if links.in_window(row):
                try:
                    cloud.send_buttons(cfg, phone, body, [(f"ap:{approval_id}:y", "Approve")] * whole
                                       + [(f"ap:{approval_id}:n", "Reject")])
                    continue
                except cloud.CloudError as e:
                    if e.code != cloud.OUTSIDE_WINDOW:
                        logger.warning("whatsapp approval message failed: %s", e.code)
                        continue
            _template(cfg, phone, f"Approval needed: {short}")


def work_result(session: Session, approval, text: str) -> None:
    """Approved (or rejected) work someone asked for on WhatsApp: tell them how it ended."""
    if not links.is_whatsapp_thread(getattr(approval, "chat_thread", None)):
        return
    try:
        row = links.get(session, approval.subject_id)
    except Exception:  # noqa: BLE001
        return
    if row is None or not row.phone:
        return
    head = {"approved": "Your request was approved.", "denied": "Your request was not approved."}.get(
        approval.state, f"Your request ended: {approval.state}.")
    reason = f" Reason: {approval.reason}" if approval.state == "denied" and approval.reason else ""
    _submit(_tell, session.get_bind(), approval.subject_id, row.phone, f"{head}{reason}\n\n{text}".strip())


def _tell(bind, user_id: str, phone: str, text: str) -> None:
    with Session(bind=bind) as session:
        cfg = cloud.config(session)
        row = links.get(session, user_id)
    if cfg is None or row is None or row.phone != phone:
        return
    if links.in_window(row):
        deliver(cfg, user_id, phone, text, title="Your request")
    else:
        _template(cfg, phone, "An update on your request")


# ---- notifications out ----
KIND_LABELS = {"reminder": "Reminder", "alert": "Alert", "scout": "New finds", "job": "Finished",
               "share": "Shared with you", "digest": "Mail digest"}


def notify(session: Session, owner_id: str, kind: str, title: str, body: str = "") -> None:
    """Called for every bell notification (service.notify). Cheap when the person has no linked number."""
    try:
        row = links.get(session, owner_id)
    except Exception:  # noqa: BLE001 - never fail a notification over WhatsApp
        return
    if row is None or not row.phone or not row.notify:
        return
    _submit(_notify, session.get_bind(), owner_id, row.phone, kind, title, body)


def _notify(bind, owner_id: str, phone: str, kind: str, title: str, body: str) -> None:
    with Session(bind=bind) as session:
        cfg = cloud.config(session)
        row = links.get(session, owner_id)
        if cfg is None or row is None or row.phone != phone:
            return
        inside = links.in_window(row)
    label = KIND_LABELS.get(kind, "")
    if inside:
        text = f"*{label + ': ' if label else ''}{title}*" + (f"\n\n{body}" if body else "")
        if fmt.needs_page(body) and links.base_url():
            deliver(cfg, owner_id, phone, f"# {title}\n\n{body}", title=title)
            return
        try:
            cloud.send_text(cfg, phone, fmt.to_whatsapp(text))
            return
        except cloud.CloudError as e:
            if e.code != cloud.OUTSIDE_WINDOW:
                logger.warning("whatsapp notification failed: %s", e.code)
                return
    _template(cfg, phone, f"{label}: {title}" if label else title)


def _template(cfg: cloud.Config, phone: str, text: str) -> None:
    """Outside the 24-hour window only an approved template may be sent (charged per message by Meta)."""
    if not cfg.template:
        return
    try:
        cloud.send_template(cfg, phone, [text])
    except (cloud.CloudError, Exception) as e:  # noqa: BLE001
        logger.warning("whatsapp template failed: %s %s", type(e).__name__, getattr(e, "code", ""))
