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
import threading
import time

PROMPT_SECONDS = 300
RECENT_SECONDS = 1800

# The whole message is the code: "123456", "123 456", "12-34-56", "AB12CD".
_WHOLE = re.compile(r"^[\s*_`\"'.]*([A-Za-z0-9](?:[ -]?[A-Za-z0-9]){3,9})[\s*_`\"'.]*$")
# Or it says it's the code: "otp is 123456", "the code: 4821", "verification code 123-456".
_SAID = re.compile(r"\b(?:otp|code|pin|passcode)\b\D{0,20}?(\d(?:[ -]?\d){3,9})(?!\d)", re.I)

_memory: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


def code_in(text: str) -> str | None:
    """The one-time code in a message, spaces and dashes taken out, or None if it isn't one."""
    text = text or ""
    match = _WHOLE.match(text) or _SAID.search(text)
    if not match:
        return None
    code = re.sub(r"[ -]", "", match.group(1))
    digits = sum(c.isdigit() for c in code)
    # Four digits or more, or a capitals-and-digits code ("AB12CD"); not "iphone 15" or "PS5".
    return code if digits >= 4 or (digits and code.isupper() and len(code) >= 6) else None


def _key(kind: str, user_id: str) -> str:
    return f"wa:code:{kind}:{user_id}"


def _redis():
    from app.llm.model_manager import ledger

    return ledger._r()


def _set(key: str, value: str, seconds: int) -> None:
    r = _redis()
    if r is not None:
        try:
            r.set(key, value, ex=seconds)
            return
        except Exception:  # noqa: BLE001 - this process's memory instead
            pass
    with _lock:
        _memory[key] = (time.monotonic() + seconds, value)


def _pop(key: str) -> str | None:
    """Get and delete in one step: two workers can't both use the same prompt."""
    r = _redis()
    if r is not None:
        try:
            pipe = r.pipeline()  # MULTI/EXEC
            pipe.get(key)
            pipe.delete(key)
            value = pipe.execute()[0]
            return value.decode() if isinstance(value, bytes) else value
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        until, value = _memory.pop(key, (0.0, None))
        return value if until > time.monotonic() else None


def _exists(key: str) -> bool:
    r = _redis()
    if r is not None:
        try:
            return bool(r.exists(key))
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        until, _ = _memory.get(key, (0.0, None))
        return until > time.monotonic()


def ask(user_id: str, ref: int, what: str, site: str, scope: str) -> None:
    """Wait for this person's code for field [ref] (replaces an earlier prompt)."""
    _set(_key("ask", user_id), json.dumps({"ref": int(ref), "what": what[:120], "site": site, "scope": scope}),
         PROMPT_SECONDS)
    _set(_key("recent", user_id), "1", RECENT_SECONDS)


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


def asked_lately(user_id: str) -> bool:
    return _exists(_key("recent", user_id))
