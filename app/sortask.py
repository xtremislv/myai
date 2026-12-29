"""The question before a chat message leaves the private chat: "Send this to Logistics as work, or keep it private?"
(owner, 2026-12-29, audit finding S6: one wrong sorting by the model stored a personal message as company work).

Until the person answers, nothing is stored as work, logged or audited. The waiting message is kept here, in Redis
for KEEP_SECONDS, encrypted with the key of the conversation it belongs to (the person's chat key; on WhatsApp the
bot's), with where it was sorted. The answer names the question, never a department: the client can't send a message
past the sorting and its safety check. One question per chat; a new message replaces it, and nothing is sent.
"""
from __future__ import annotations

import json
import re
import uuid

from cryptography.exceptions import InvalidTag

from app import shortstore
from app.vault import user_keys

KEEP_SECONDS = 24 * 3600
_TYPED = {
    "work": "work", "send as work": "work", "for work": "work", "its work": "work",
    "private": "private", "keep private": "private", "personal": "private", "its personal": "private",
}


def _name(owner: str, thread: str) -> str:
    return f"chat:sort:{owner}:{thread}"


def typed(text: str) -> str | None:
    """"work" or "private" when the whole message is that answer."""
    return _TYPED.get(re.sub(r"[^a-z ]", "", (text or "").lower()).strip())


def put(owner: str, thread: str, key: bytes, question: dict) -> None:
    name = _name(owner, thread)
    shortstore.put(name, user_keys.encrypt_text(key, json.dumps(question), name), KEEP_SECONDS)


def ask(owner: str, thread: str, key: bytes, *, message: str, department: str | None, action: str | None,
        mode: str) -> dict:
    question = {"id": uuid.uuid4().hex[:16], "message": message, "department": department, "action": action, "mode": mode}
    put(owner, thread, key, question)
    return question


def _open(owner: str, thread: str, key: bytes, raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        return json.loads(user_keys.decrypt_text(key, raw, _name(owner, thread)))
    except (InvalidTag, ValueError):  # from before the person's key changed
        return None


def waiting(owner: str, thread: str, key: bytes) -> dict | None:
    return _open(owner, thread, key, shortstore.get(_name(owner, thread)))


def take(owner: str, thread: str, key: bytes, question_id: str | None = None) -> dict | None:
    """The waiting question, removed, so it is answered once. None if there is none, or another one waits now."""
    if question_id is not None and (waiting(owner, thread, key) or {}).get("id") != question_id:
        return None
    return _open(owner, thread, key, shortstore.pop(_name(owner, thread)))


def drop(owner: str, thread: str) -> None:
    shortstore.pop(_name(owner, thread))
