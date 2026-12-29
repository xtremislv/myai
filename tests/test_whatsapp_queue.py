"""Messages sent while the WhatsApp bot is answering another one wait in line (app/whatsapp/lanes.py)."""
from __future__ import annotations

import threading

import pytest

from app import inflight
from app.whatsapp import bot, lanes, links
from tests.test_whatsapp import (  # noqa: F401 - fixtures
    ORDER,
    PHONE,
    _button_msg,
    _link,
    _msg,
    _sort_buttons,
    _texts,
    code_store,
    db,
    sent,
)


@pytest.fixture(autouse=True)
def _no_lanes():
    lanes._lanes.clear()
    yield
    lanes._lanes.clear()


def _during(*messages, then="First answer.", ran=None):
    """A runner for the first message, during which `messages` come in; the later ones answer "re: <text>"."""
    ran = [] if ran is None else ran

    def later(subject, text, *a, **k):
        ran.append(text)
        return f"re: {text}"

    def first(subject, text, *a, **k):
        ran.append(text)
        for m in messages:
            m() if callable(m) else bot.handle_message(m, runner=later)
        return then() if callable(then) else then

    return first, later, ran


def test_messages_sent_meanwhile_are_answered_in_order(db, sent):  # noqa: F811
    _link(db)
    first, _, ran = _during(_msg("two", mid="2"), _msg("three", mid="3"))
    assert bot.handle_message(_msg("one", mid="1"), runner=first) is False
    assert ran == ["one", "two", "three"]
    assert _texts(sent) == [bot.IN_LINE, bot.IN_LINE_AT.format(place=2), "First answer.", "re: two", "re: three"]
    assert not lanes._lanes


def test_a_failed_answer_does_not_stop_the_line(db, sent):  # noqa: F811
    _link(db)

    def boom():
        raise RuntimeError("x")

    first, _, ran = _during(_msg("two", mid="2"), then=boom)
    bot.handle_message(_msg("one", mid="1"), runner=first)
    assert ran == ["one", "two"] and _texts(sent)[-2:] == [bot.FAILED, "re: two"]


def test_the_line_has_an_end(db, sent):  # noqa: F811
    _link(db)
    first, _, ran = _during(*[_msg(f"m{n}", mid=str(n)) for n in range(lanes.MAX_WAITING + 1)])
    bot.handle_message(_msg("one", mid="first"), runner=first)
    assert len(ran) == 1 + lanes.MAX_WAITING
    assert bot.LINE_FULL.format(n=lanes.MAX_WAITING) in _texts(sent)


def test_reset_drops_the_line(db, sent):  # noqa: F811
    _link(db)
    first, _, ran = _during(_msg("two", mid="2"), _msg("/reset", mid="r"))
    bot.handle_message(_msg("one", mid="1"), runner=first)
    assert ran == ["one"] and "New conversation started. Dropped from the line: 1." in _texts(sent)


def test_nothing_runs_for_a_number_unlinked_meanwhile(db, sent):  # noqa: F811
    _link(db)

    def unlink():
        with db() as s:
            links.unlink(s, "u1")

    first, _, ran = _during(_msg("two", mid="2"), _msg("three", mid="3"), unlink)
    bot.handle_message(_msg("one", mid="1"), runner=first)
    assert ran == ["one"] and not lanes._lanes


def test_a_waiting_message_never_cancels_a_payment(db, sent, code_store, monkeypatch):  # noqa: F811
    from app.orchestrator import execution

    _link(db)
    resumed = []
    monkeypatch.setattr(execution, "private_pending", lambda *a: {
        "tool": "browser_commit", "args": dict(ORDER), "mode": "single"})
    monkeypatch.setattr(execution, "resume_private", lambda *a, approved, **k: resumed.append(approved) or "Order placed.")
    first, _, ran = _during(_msg("and the weather?", mid="2"), then=lambda: execution.PendingAction(
        tool="browser_commit", args=dict(ORDER), checkpoint_thread="t"))
    bot.handle_message(_msg("buy it", mid="1"), runner=first)
    assert ran == ["buy it"] and "- and the weather?" in _texts(sent)[-1]  # on hold
    bot.handle_message(_button_msg("pay:" + "0" * 16 + ":y", "old"))  # an old button changes nothing
    assert ran == ["buy it"] and not resumed
    ask = next(m for m in reversed(sent) if m.get("type") == "interactive")["interactive"]
    bot.handle_message(_button_msg(ask["action"]["buttons"][0]["reply"]["id"], "tap"))
    assert resumed == [True] and ran == ["buy it", "and the weather?"]
    assert _texts(sent)[-2:] == ["Order placed.", "re: and the weather?"]


def test_the_work_question_is_answered_before_the_line_goes_on(db, sent, monkeypatch):  # noqa: F811
    from app.request_manager import guards

    _link(db)
    private = guards.triage_verdict
    _, later, ran = _during()

    def verdict(*a, **k):  # the second message arrives while the first is being sorted
        monkeypatch.setattr(guards, "triage_verdict", private)
        bot.handle_message(_msg("two", mid="2"), runner=later)
        return {"safety": "none", "route": "work", "department": "researcher", "action": "none", "steps": "one"}

    monkeypatch.setattr(guards, "triage_verdict", verdict)
    bot.handle_message(_msg("lab report", mid="1"), runner=later)
    assert not ran
    _text, (_work, keep) = _sort_buttons(sent)
    bot.handle_message(_button_msg(keep, "tap"), runner=later)
    assert ran == ["lab report", "two"]


def test_the_answer_to_a_question_goes_before_older_messages(db, sent):  # noqa: F811
    _link(db)
    first, _, ran = _during(_msg("older", mid="2"), lambda: bot.show("u1", "Which seat?", None, ["A1", "B2"]),
                            _msg("A1", mid="3"))
    bot.handle_message(_msg("book", mid="1"), runner=first)
    assert ran == ["book", "A1", "older"]


def test_a_waiting_message_stays_noted_for_a_restart(db, sent, monkeypatch):  # noqa: F811
    _link(db)
    noted: set = set()
    monkeypatch.setattr(bot, "_waiting", lambda m, on: noted.add(m["id"]) if on else noted.discard(m["id"]))
    seen = []

    def run(subject, text, *a, **k):
        if text == "one":
            bot._waiting(_msg("two", mid="2"), True)
            bot._received(_msg("two", mid="2"))
        seen.append((text, sorted(noted)))
        return "ok"

    monkeypatch.setattr("app.orchestrator.execution.run", run)
    bot._waiting(_msg("one", mid="1"), True)
    bot._received(_msg("one", mid="1"))
    assert [t for t, _ in seen] == ["one", "two"] and all("2" in ids for _, ids in seen) and not noted


def test_a_hung_run_gives_up_the_lane(monkeypatch):
    old, _ = lanes.claim("h", "t")
    assert lanes.claim("h", "t") == ("", 0)
    lanes._lanes[("h", "t")].since -= inflight.FORGET_AFTER + 5
    new, _ = lanes.claim("h", "t")
    assert new and lanes.release("h", "t", old) == ("", None, [])
    assert lanes.claim("h", "t") == ("", 0)  # still the new one's


def test_no_message_is_lost_or_run_together_with_another():
    ran, active, overlaps = [], [], []
    guard = threading.Lock()

    def work(token, n):
        while True:
            with guard:
                active.append(n)
                if len(active) > 1:
                    overlaps.append(n)
            ran.append(n)
            with guard:
                active.remove(n)
            token, item, _held = lanes.release("r", "t", token)
            if item is None:
                return
            n = item.work["n"]

    def send(n):
        while True:
            token, place = lanes.claim("r", "t", lanes.Item({"n": n}))
            if token:
                return work(token, n)
            if place:
                return None

    threads = [threading.Thread(target=send, args=(n,)) for n in range(400)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(ran) == list(range(400)) and not overlaps and not lanes._lanes
