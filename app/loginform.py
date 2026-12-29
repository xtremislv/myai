"""Signing in to a website without the model seeing the password (owner, 2026-12-29): cardform.py's sibling.

The agent finds the sign-in fields and calls tools.ask_person_for_login with their refs. A prompt is kept here (who,
which browser, which fields, which site; never a login) behind a random token for PROMPT_SECONDS:
  * in the app, the chat shows the login form at once;
  * on WhatsApp, the bot sends a link to it (/ui/#login=<token>): the person signs in to TW-ai, which also opens their
    own vault, so the password never travels through WhatsApp.
The person picks a saved login of that site or types one, and may save it: personal to their saved details (wallet.py,
their key), work to the department's logins (deptlogins.py). The server types it, on that site and https only, into
fields marked secret; the agent is told only that it was entered.

A department's login is typed without asking when exactly one is saved for the site (`fill_department`), once in
AUTO_AGAIN seconds: asked for again, it probably didn't work, and trying it on and on could lock the account, so the
person gets the form. Sites that ask for the password on a second page: the login chosen for the first is kept in this
process's memory for HOLD_SECONDS, for the same person, browser and site, and used once (`fill_held`).
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time

from sqlalchemy.orm import Session

from app import shortstore, wallet

PROMPT_SECONDS = 600
HOLD_SECONDS = 300
AUTO_AGAIN = 900
FIELDS = ("username", "password")
_NAMES = {"user": "username", "email": "username", "login": "username", "phone": "username", "mobile": "username",
          "pass": "password", "pwd": "password"}

_lock = threading.Lock()
_held: dict[tuple[str, str], tuple[float, dict]] = {}     # (person, scope) -> (until, login)
_auto: dict[tuple[str, str, str], tuple[float, set]] = {}  # (person, department, site) -> (when, fields typed)


class LoginError(ValueError):
    """Safe to show the person (never holds a username or password)."""


def parse_fields(text: str) -> dict[str, int]:
    """ "username=12, password=13" -> {"username": 12, "password": 13}."""
    out: dict[str, int] = {}
    for name, ref in re.findall(r"([a-z_]+)\s*[=:]\s*\[?(\d+)\]?", str(text or "").lower()):
        name = _NAMES.get(name, name)
        if name not in FIELDS:
            raise LoginError(f"unknown field '{name}': use username and password (a one-time code has its own tool)")
        out[name] = int(ref)
    if not out:
        raise LoginError("give the fields' refs, e.g. 'username=12, password=13' (or just the one on this page)")
    return out


def _key(token: str) -> str:
    return f"login:ask:{token}"


def ask(user_id: str, scope: str, fields: dict[str, int], site: str, channel: str, *, department: str = "",
        task: str = "") -> str:
    """A new prompt; returns its token. department: work, with that department's logins instead of the person's own.
    task: the inbox task to carry on once it's entered."""
    token = secrets.token_urlsafe(24)
    shortstore.put(_key(token), json.dumps({"user": user_id, "scope": scope, "fields": fields, "site": site,
                                            "channel": channel, "department": department, "task": task}), PROMPT_SECONDS)
    return token


def peek(token: str, user_id: str) -> dict | None:
    raw = shortstore.get(_key(token)) if token else None
    prompt = json.loads(raw) if raw else None
    return prompt if prompt and prompt["user"] == user_id else None


def saved_logins(session: Session, key: bytes, user_id: str, prompt: dict) -> list[dict]:
    """The saved logins of the prompt's site."""
    store_key, owner = _store(session, key, user_id, prompt)
    return [i for i in wallet.listing(session, store_key, owner, "login") if i["site"] == prompt["site"]]


def _store(session: Session, key: bytes, user_id: str, prompt: dict) -> tuple[bytes, str]:
    if prompt["department"]:
        from app import deptlogins

        return deptlogins.key(session, prompt["department"]), deptlogins.owner(prompt["department"])
    return key, user_id


def enter(session: Session, key: bytes, user_id: str, token: str, *, item_id: str = "", login: dict | None = None,
          save: bool = False) -> dict:
    """Type the login into the prompt's page. Returns the prompt (for the caller to tell the agent) plus "saved"."""
    prompt = peek(token, user_id)  # someone else's link stays as it is
    # Taken now, so the form sent twice can't type it, or carry the agent on, twice; put back if this try fails.
    if prompt is None or shortstore.pop(_key(token)) is None:
        raise LoginError("this login form has expired: ask the assistant to carry on and it will ask again")
    try:
        return _enter(session, key, user_id, prompt, item_id=item_id, login=login, save=save)
    except LoginError:
        shortstore.put(_key(token), json.dumps(prompt), PROMPT_SECONDS)
        raise


def _enter(session: Session, key: bytes, user_id: str, prompt: dict, *, item_id: str, login: dict | None,
           save: bool) -> dict:
    store_key, owner = _store(session, key, user_id, prompt)
    new = None
    if item_id:
        try:
            kind, data = wallet.get(session, store_key, owner, item_id)
        except wallet.WalletError as e:
            raise LoginError(str(e)) from None
        if kind != "login":
            raise LoginError("that saved detail isn't a login")
    else:
        given = login or {}
        data = {"site": prompt["site"], "username": str(given.get("username") or "").strip(),
                "password": str(given.get("password") or ""), "label": str(given.get("label") or "").strip()}
        if save:
            if not data["username"] or not data["password"]:
                raise LoginError("to save the login, fill in both the username and the password")
            new = data
    _type(user_id, prompt["scope"], prompt["fields"], data)
    if new is not None:
        try:
            wallet.add(session, store_key, owner, "login", new)
        except wallet.WalletError as e:
            raise LoginError(str(e)) from None
    if "password" not in prompt["fields"] and data.get("password"):
        with _lock:
            _held[(user_id, prompt["scope"])] = (time.monotonic() + HOLD_SECONDS, dict(data))
    return {**prompt, "saved": new is not None}


def _type(user_id: str, scope: str, fields: dict, data: dict) -> None:
    from app.browsing import logins
    from app.browsing.browser import SECRET_NOT_ENTERED, BrowserError, browser

    fields = {k: int(v) for k, v in fields.items()}
    values = {name: data.get(name) or "" for name in fields}
    for name, value in values.items():
        if not value:
            raise LoginError(f"the {name} is needed")
    b = browser()
    session_key = logins.session_key(user_id, scope)
    if not b.has(session_key):
        raise LoginError("the assistant's browser has closed: ask it to open the page again")
    try:
        done = b.call(b.fill_card, session_key, fields, values, lambda url: wallet.allowed_on("login", data, url),
                      True)
    except BrowserError as e:
        raise LoginError(str(e).removeprefix("not filled: ")) from None
    if done == SECRET_NOT_ENTERED:
        raise LoginError("the page had to be reopened, so nothing was typed: ask the assistant to carry on")


def fill_held(user_id: str, scope: str, fields: dict[str, int], site: str) -> bool:
    """The second page of a sign-in: type the login chosen for the first. False if there is none for this site."""
    with _lock:
        now = time.monotonic()
        for k in [k for k, (until, _) in _held.items() if until < now]:
            del _held[k]
        found = _held.pop((user_id, scope), None)
    if found is None or found[1]["site"] != site or "password" not in fields:
        return False
    _type(user_id, scope, fields, found[1])
    return True


def fill_department(session: Session, user_id: str, department: str, fields: dict[str, int], site: str) -> bool:
    """Type the department's only login for this site. False when the person has to choose or enter one."""
    from app import deptlogins

    items = deptlogins.listing(session, department, site)
    if len(items) != 1:
        return False
    name, now = (user_id, department, site), time.monotonic()
    with _lock:
        when, typed = _auto.get(name, (0.0, set()))
        if name not in _auto or now - when > AUTO_AGAIN:
            when, typed = now, set()
        if typed & set(fields):
            return False
        _auto[name] = (when, typed | set(fields))
    _kind, data = wallet.get(session, deptlogins.key(session, department), deptlogins.owner(department), items[0]["id"])
    _type(user_id, department, fields, data)
    return True


ENTERED = ("[The person entered {whose} login through the secure login form{saved}: {what} typed into the page on "
           "{site}. You don't see it. Read the page and carry on: press its Sign in or Continue button. If the site "
           "then asks for the password on the next page, call ask_person_for_login again with that field.]")


def entered_note(prompt: dict) -> str:
    dept = prompt["department"]
    return ENTERED.format(
        site=prompt["site"], whose=f"the {dept} department's" if dept else "their",
        what=" and ".join(prompt["fields"]) + (" were" if len(prompt["fields"]) > 1 else " was"),
        saved=(" and saved it to the department's logins" if dept else " and saved it to their saved details")
        if prompt["saved"] else "")
