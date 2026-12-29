"""One-time codes on WhatsApp (owner, 2026-12-23): the person sends an OTP and it never reaches the model.

The agent calls tools.ask_person_for_code on the page's code field: that saves a prompt here (the field's ref, the
site, the browser scope; never a code) for PROMPT_SECONDS and sends the person "Reply with the code". The bot
(bot.handle_message) checks every text message against the prompt BEFORE anything else sees it: a code is typed
straight into that field (Browser.fill_value with secret=True: the page's own snapshot shows it only as "(filled)"),
and the agent is told only that it was entered. The message is never added to the conversation, the history or a
log. A message that isn't a code cancels the prompt and goes to the agent as usual.

For RECENT_SECONDS after a prompt, a code sent after it expired is still held back from the model (and the person
is told to ask for a new one), so a late OTP doesn't end up in the conversation.
"""
from __future__ import annotations

import json
import re

from app import shortstore

PROMPT_SECONDS = 300
RECENT_SECONDS = 1800

# The whole message is the code: "123456", "123 456", "12-34-56", "AB12CD".
_WHOLE = re.compile(r"^[\s*_`\"'.]*([A-Za-z0-9](?:[ -]?[A-Za-z0-9]){3,9})[\s*_`\"'.]*$")
# Or it says it's the code: "otp is 123456", "the code: 4821", "verification code 123-456".
# Not a postal "pin code", which has the same six digits, nor a coupon or product code.
_WORD = (r"(?:otp|passcode|pin(?![ -]?code)|"
         r"(?<!pin )(?<!pin-)(?<!zip )(?<!area )(?<!postal )(?<!coupon )(?<!promo )(?<!product )(?<!dress )code)")
_SAID = re.compile(rf"\b{_WORD}\b\D{{0,20}}?(\d(?:[ -]?\d){{3,9}})(?!\d)", re.I)
# Or the other way round: "482913 is my otp", "482913 is the verification code".
_SAID_AFTER = re.compile(
    rf"(?<!\d)(\d(?:[ -]?\d){{3,9}})\s*(?:-|:|=|,)?\s*(?:(?:is|was|as|my|the|your|this|it's|[a-z]{{3,12}})\s+){{0,4}}{_WORD}\b", re.I)

_set, _pop, _exists = shortstore.put, shortstore.pop, shortstore.exists


def code_in(text: str) -> str | None:
    """The one-time code in a message, spaces and dashes taken out, or None if it isn't one."""
    text = text or ""
    match = _WHOLE.match(text) or _SAID.search(text) or _SAID_AFTER.search(text)
    if not match:
        return None
    code = re.sub(r"[ -]", "", match.group(1))
    digits = sum(c.isdigit() for c in code)
    # Four digits or more, or a capitals-and-digits code ("AB12CD"); not "iphone 15" or "PS5".
    return code if digits >= 4 or (digits and code.isupper() and len(code) >= 6) else None


def spoken(text: str) -> str:
    """A voice note's words with digits read one by one put together: "4, 8, 2, 1" -> "4 8 2 1"."""
    return re.sub(r"(?<=\d)[,.\s]+(?=\d)", " ", (text or "").strip())


def _key(kind: str, user_id: str) -> str:
    return f"wa:code:{kind}:{user_id}"


def ask(user_id: str, ref: int, what: str, site: str, scope: str) -> None:
    """Wait for this person's code for field [ref] (replaces an earlier prompt)."""
    _set(_key("ask", user_id), json.dumps({"ref": int(ref), "what": what[:120], "site": site, "scope": scope}),
         PROMPT_SECONDS)
    length = re.search(r"\b(\d{1,2})[ -]?digit", what)
    _set(_key("recent", user_id), length.group(1) if length else "?", RECENT_SECONDS)


def take(user_id: str) -> dict | None:
    """The prompt waiting for this person's code, removed: None if there's none or it expired."""
    raw = _pop(_key("ask", user_id))
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def cancel(user_id: str) -> None:
    _pop(_key("ask", user_id))


def waiting(user_id: str) -> bool:
    return _exists(_key("ask", user_id))


def used(user_id: str) -> None:
    """The code went in: numbers sent from now on are ordinary messages again."""
    _pop(_key("recent", user_id))


def late(user_id: str, text: str) -> bool:
    """Whether a code in `text` is probably a late answer to a prompt that is gone: it says it's a code, or is as
    long as the one asked for (if that isn't known, 6 or 8 characters: "5000" is a price)."""
    asked = shortstore.get(_key("recent", user_id))
    code = code_in(text)
    if not asked or code is None:
        return False
    if _SAID.search(text) or _SAID_AFTER.search(text):
        return True
    return len(code) == int(asked) if asked.isdigit() else len(code) in (6, 8)
