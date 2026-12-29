"""`scout <Instagram reel link> <product or caption>` on WhatsApp (owner, 2026-12-29).

The "shorts" scouts (app/scout.py) find products in YouTube Shorts and ask the team for the matching Instagram reel. This
is the quick way to answer: the reel is added to the find it names, or, when it is none of them, its product is looked up
and judged like the scout's own. Instagram itself is never opened: the words come from the person.

The word "scout" is the person's own go-ahead to pass this message to the department (nothing else in the chat is), and
only members who may change the scout can."""
from __future__ import annotations

import logging
import re
import threading

from app import scout as scouts
from app.acl.models import Action, Subject
from app.db.session import Scout, SessionLocal, User
from app.observability import where

logger = logging.getLogger(__name__)
_WORD = re.compile(r"^\s*/?scout\b[\s:,-]*", re.I)
ASK_NAME = "Got the reel. Which product is it? Send it again with the name or the caption:\nscout {link} <product or caption>"
WAITING = "\n\nThese finds have no reel yet: {names}."
_one_at_a_time = threading.Lock()  # a lookup takes about a minute; several reels in a row wait their turn


def parse(text: str) -> tuple[str, str] | None:
    """(reel link, the other words) of a `scout ...` message, or None for any other message."""
    start = _WORD.match(text or "")
    if start is None:
        return None
    rest = text[start.end():]
    link = scouts.reel_link(rest)
    return (link, " ".join(re.sub(r"\S*instagram\.com/\S*", " ", rest).split())) if link else None


def _mine(session, subject: Subject) -> Scout | None:
    rows = session.query(Scout).order_by(Scout.created_at).all()
    return next((r for r in rows if scouts.clean_settings(r.settings)["method"] == "shorts"
                 and scouts.allowed(session, subject, r.department, Action.WRITE)), None)


def handle(user_id: str, link: str, words: str, say, tools=None) -> bool:
    """Deal with a `scout` message, answering through say(text). False if this person has no such scout: the message is
    then an ordinary one."""
    from app.request_manager import guards

    with SessionLocal() as session:
        user = session.get(User, user_id)
        scout = _mine(session, Subject(id=user.id, roles=tuple(user.roles or ())))
        if scout is None:
            return False
        if not words:
            names = [f.name for f in scouts.without_reel(session, scout.id)[:5]]
            say(ASK_NAME.format(link=link) + (WAITING.format(names=", ".join(names)) if names else ""))
            return True
        found = scouts.find_named(session, scout.id, words)
        if found is not None:
            found.reel_url, found.reviewed_by = link, user_id
            session.commit()
            say(f"Added the reel to *{found.name}* in {scout.name}.")
            return True
        flagged, _why = guards.is_nsfw(words)
        if flagged:
            guards.report_nsfw(session, user_id, words)
            say("This message was blocked and reported to HR and the admin.")
            return True
        say(f"It isn't one of {scout.name}'s finds yet, so I'm looking for the product. This takes a minute.")
        try:
            with _one_at_a_time:
                say(scouts.from_reel(session, scout, link, words, tools or scouts.live_tools(scout)))
        except Exception as e:  # noqa: BLE001 - where it failed only
            logger.error("scout reel failed: %s", where(e))
            say("I couldn't look that up. Try again in a moment.")
    return True
