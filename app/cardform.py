"""Paying by card without the model seeing the card (owner, 2026-12-23).

The agent finds the payment form's fields and calls tools.ask_person_for_card with their refs. That makes a prompt
here (who, which browser, which fields, which site; never a card) behind a random token for PROMPT_SECONDS:
  * in the app, the chat shows a card form at once (the browser handover carries the token);
  * on WhatsApp, the bot sends a link to the same form (/ui/#card=<token>): the person signs in to TW-ai, so the
    card never travels through WhatsApp (Meta's policy also forbids asking for card numbers in a chat).
In the form the person picks one of their saved cards or types a new one (and may save it: their own vault,
wallet.py, encrypted with their key), and types the CVV, which is never stored. The server types everything into
the page (Browser.fill_card: fields marked secret, so page snapshots show only "(filled)") and the agent is told
only that the card was entered. Saved cards are typed only where wallet.allowed_on allows (a known shop or payment
gateway, or the card's own sites); a card the person types now goes on the site the form named.
"""
from __future__ import annotations

import json
import re
import secrets

from sqlalchemy.orm import Session

from app import shortstore, wallet

PROMPT_SECONDS = 600
FIELDS = ("number", "name", "expiry", "expiry_month", "expiry_year", "expiry_year4", "cvv")


class CardError(ValueError):
    """Safe to show the person (never holds a card value)."""


def parse_fields(text: str) -> dict[str, int]:
    """ "number=1001, name=1002, expiry=1003, cvv=1004" -> {"number": 1001, ...}."""
    out: dict[str, int] = {}
    for name, ref in re.findall(r"([a-z_0-9]+)\s*[=:]\s*\[?(\d+)\]?", str(text or "").lower()):
        name = {"card": "number", "card_number": "number", "holder": "name", "cvc": "cvv", "month": "expiry_month",
                "year": "expiry_year"}.get(name, name)
        if name not in FIELDS:
            raise CardError(f"unknown field '{name}': use {', '.join(FIELDS)}")
        out[name] = int(ref)
    if "number" not in out:
        raise CardError("give at least the card number field, e.g. 'number=12, expiry=13, cvv=14'")
    return out


def _key(token: str) -> str:
    return f"card:ask:{token}"


def ask(user_id: str, scope: str, fields: dict[str, int], site: str, channel: str, *, company: bool = False,
        task: str = "") -> str:
    """A new prompt; returns its token. company: a work purchase by Accounts, paid with the company's cards
    (companycards.py) instead of the person's own. task: the inbox task to carry on once it's entered."""
    token = secrets.token_urlsafe(24)
    shortstore.put(_key(token), json.dumps({"user": user_id, "scope": scope, "fields": fields, "site": site,
                                            "channel": channel, "company": company, "task": task}), PROMPT_SECONDS)
    return token


def peek(token: str, user_id: str) -> dict | None:
    raw = shortstore.get(_key(token)) if token else None
    prompt = json.loads(raw) if raw else None
    return prompt if prompt and prompt["user"] == user_id else None


def _take(token: str, user_id: str) -> dict | None:
    raw = shortstore.pop(_key(token))
    prompt = json.loads(raw) if raw else None
    if prompt and prompt["user"] != user_id:  # someone else's link: put it back untouched
        shortstore.put(_key(token), raw, PROMPT_SECONDS)
        return None
    return prompt


def _store(session: Session, key: bytes, user_id: str, prompt: dict) -> tuple[bytes, str]:
    """(key, owner) of the cards this prompt may use: the company's for Accounts' work, else the person's own."""
    if prompt.get("company"):
        from app import companycards

        return companycards.key(session), companycards.OWNER
    return key, user_id


def saved_cards(session: Session, key: bytes, user_id: str, prompt: dict) -> list[dict]:
    store_key, owner = _store(session, key, user_id, prompt)
    return wallet.listing(session, store_key, owner, "card")


def enter(session: Session, key: bytes, user_id: str, token: str, *, item_id: str = "", card: dict | None = None,
          cvv: str = "", save: bool = False) -> dict:
    """Type the card into the prompt's page. Returns the prompt (for the caller to tell the agent) plus "saved"."""
    # Taken now, so the form sent twice can't type the card, or carry the order on, twice; put back if this try fails.
    prompt = _take(token, user_id)
    if prompt is None:
        raise CardError("this card form has expired: ask the assistant to carry on and it will ask again")
    try:
        return _enter(session, key, user_id, prompt, item_id=item_id, card=card, cvv=cvv, save=save)
    except CardError:
        shortstore.put(_key(token), json.dumps(prompt), PROMPT_SECONDS)
        raise


def _enter(session: Session, key: bytes, user_id: str, prompt: dict, *, item_id: str, card: dict | None, cvv: str,
           save: bool) -> dict:
    from app.browsing import logins
    from app.browsing.browser import SECRET_NOT_ENTERED, BrowserError, browser

    fields = {k: int(v) for k, v in prompt["fields"].items()}
    store_key, owner = _store(session, key, user_id, prompt)
    cvv = re.sub(r"\s", "", cvv or "")
    if "cvv" in fields and not re.fullmatch(r"\d{3,4}", cvv):
        raise CardError("the CVV is the 3 or 4 digits on the back of the card")
    new = None
    if item_id:
        try:
            kind, data = wallet.get(session, store_key, owner, item_id)
        except wallet.WalletError as e:
            raise CardError(str(e)) from None
        if kind != "card":
            raise CardError("that saved detail isn't a card")

        def page_ok(url: str) -> str | None:
            return wallet.allowed_on("card", data, url)
    else:
        try:
            data = wallet._clean("card", {**(card or {}), "label": (card or {}).get("label") or ""})
        except wallet.WalletError as e:
            raise CardError(str(e)) from None
        new = data

        def page_ok(url: str) -> str | None:
            if wallet.site_of(url) != prompt["site"]:
                return f"the page moved away from {prompt['site']}"
            return wallet.insecure(url)
    values = {name: (cvv if name == "cvv" else wallet.field_value("card", data, name)) for name in fields}
    if "name" in fields and not values["name"]:
        raise CardError("the name on the card is needed")
    b = browser()
    session_key = logins.session_key(user_id, prompt["scope"])
    if not b.has(session_key):
        raise CardError("the assistant's browser has closed: ask it to open the page again")
    try:
        done = b.call(b.fill_card, session_key, fields, values, page_ok)
    except BrowserError as e:
        raise CardError(str(e).removeprefix("not filled: ")) from None
    if done == SECRET_NOT_ENTERED:
        raise CardError("the page had to be reopened, so nothing was typed: ask the assistant to carry on")
    saved = False
    if new is not None and save:
        if not new.get("label"):
            new["label"] = f"Card •••• {new['number'][-4:]}"
        wallet.add(session, store_key, owner, "card", new)
        saved = True
    return {**prompt, "saved": saved}


ENTERED = ("[{who} entered {whose} card through the secure card form{saved}: it was typed into the payment "
           "fields on {site}. You don't see it. Read the page and carry on; the final Pay button still needs "
           "browser_commit ({confirm}).]")


def entered_note(prompt: dict) -> str:
    company = prompt.get("company")
    return ENTERED.format(
        site=prompt["site"], who="Accounts" if company else "The person", whose="the company's" if company else "their",
        saved=(" and saved it to the company's cards" if company else " and saved it to their saved details")
        if prompt["saved"] else "",
        confirm="an Accounts member approves it" if company else "the person confirms it")
