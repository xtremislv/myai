"""One message at a time per WhatsApp conversation: the ones sent meanwhile wait here and run in order (owner, 2026-12-29).

A lane is one conversation (person, thread). `claim` starts work on it or puts the message in line; `release`, once the
answer is out, hands over the next one. When the answer ended in a question to the person (Pay, work or private, a code,
a screenshot with choices), the line holds: a message written before the question must not count as its answer, or cancel
a payment. Messages that came after the question go first; any other new message sets the line going again.

In this process's memory only, like app/inflight.py: message text is never written to Redis. After a restart
bot.report_interrupted tells the people whose messages were lost.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app import inflight

MAX_WAITING = 10


@dataclass
class Item:
    work: dict[str, Any]  # what bot.answer needs to run it
    arrived: float = field(default_factory=time.monotonic)


@dataclass
class _Lane:
    token: str = ""  # who is working on it; "" when nobody is
    since: float = 0.0
    asked: float | None = None  # when this turn asked the person something
    items: list[Item] = field(default_factory=list)


_lanes: dict[tuple[str, str], _Lane] = {}
_lock = threading.Lock()


def _take(lane: _Lane) -> str:
    lane.token, lane.since, lane.asked = uuid.uuid4().hex, time.monotonic(), None
    return lane.token


def _busy(key: tuple[str, str], lane: _Lane) -> bool:
    if not lane.token:
        return False
    # A run that hangs is given up when inflight forgets it, as in the app.
    return time.monotonic() - lane.since <= inflight.FORGET_AFTER or inflight.get(*key) is not None


def claim(owner: str, thread: str, item: Item | None = None) -> tuple[str, int]:
    """(token, 0) to go ahead; ("", place in line) if `item` now waits; ("", 0) if busy and it doesn't wait (no item
    given, or MAX_WAITING are waiting already)."""
    key = (owner, thread)
    with _lock:
        lane = _lanes.setdefault(key, _Lane())
        if not _busy(key, lane):
            return _take(lane), 0
        if item is None or len(lane.items) >= MAX_WAITING:
            return "", 0
        lane.items.append(item)
        return "", len(lane.items)


def asked(owner: str) -> None:
    """The person was just asked something by a run of theirs."""
    with _lock:
        for (who, _thread), lane in _lanes.items():
            if who == owner and lane.token:
                lane.asked = time.monotonic()


def release(owner: str, thread: str, token: str) -> tuple[str, Item | None, list[Item]]:
    """Done with this turn: (token, next message, []) to run now, or ("", None, the messages held by a question)."""
    with _lock:
        lane = _lanes.get((owner, thread))
        if lane is None or lane.token != token:  # given up as hung: someone else has the lane
            return "", None, []
        since = lane.asked
        following = next((i for i in lane.items if since is None or i.arrived > since), None)
        if following is not None:
            lane.items.remove(following)
            return _take(lane), following, []
        lane.token = ""
        if not lane.items:
            del _lanes[(owner, thread)]
        return "", None, list(lane.items)


def drop(owner: str, thread: str) -> list[Item]:
    """Forget the waiting messages (a new conversation, or the number was unlinked). What runs now goes on."""
    with _lock:
        lane = _lanes.get((owner, thread))
        if lane is None:
            return []
        items, lane.items = lane.items, []
        if not lane.token:
            del _lanes[(owner, thread)]
        return items
