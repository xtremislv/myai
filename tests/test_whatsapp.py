"""The WhatsApp bot (app/whatsapp/): linking, the allowlist, replies and the result page, tools on the
WhatsApp channel, notifications in and outside the 24-hour window, approvals by button, and the webhook.
Meta's API is a MockTransport: nothing leaves the test."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.session import Base, User, WhatsAppLink
from app.request_manager import guards
from app.whatsapp import bot, cloud, links
from app.whatsapp import format as fmt

PHONE = "919812345678"
MEDIA: dict = {"data": b"", "mime": "text/plain"}
BOT = "919900000000"
CFG = {"token": "t", "phone_id": "PID", "app_secret": "shh", "verify_token": "vt", "display_number": BOT,
       "template": "twai_notification"}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    from app.departments.registry import seed_departments

    for key, value in CFG.items():  # the bot's settings, as the server's .env would hold them
        monkeypatch.setenv(f"WHATSAPP_{key.upper()}", value)
    from app import config

    config.get_settings.cache_clear()
    with factory() as s:  # the real permissions, for tools' ACL checks
        seed_departments(s)
        s.commit()
    monkeypatch.setattr(bot, "SessionLocal", factory)
    from app.api import routes_whatsapp

    monkeypatch.setattr(routes_whatsapp, "SessionLocal", factory)
    monkeypatch.setattr("app.orchestrator.tools.SessionLocal", factory)  # ACL checks of tools
    from contextlib import contextmanager

    from langgraph.checkpoint.memory import MemorySaver

    from app.orchestrator import execution

    saver = MemorySaver()
    plain = saver.serde

    @contextmanager
    def _cm(mode, serde=None):  # conversations in memory, not Postgres
        saver.serde = serde or plain
        yield execution.builder(mode).compile(checkpointer=saver)

    monkeypatch.setattr(execution, "_graph_cm", _cm)
    with factory() as s:
        s.add(User(id="u1", username="lovy", password_hash="x", roles=["researcher"]))
        s.add(User(id="adm", username="admin", password_hash="x", roles=["admin"]))
        s.commit()
    return factory


@pytest.fixture
def sent(monkeypatch):
    """What the bot sent to Meta, in order."""
    out: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # media: the id's lookup, then the file itself
            if request.url.host == "files.example":
                return httpx.Response(200, content=MEDIA["data"])
            return httpx.Response(200, json={"url": "https://files.example/m", "mime_type": MEDIA["mime"],
                                              "file_size": len(MEDIA["data"])})
        payload = json.loads(request.content)
        if payload.get("typing_indicator") and MEDIA.get("no_typing"):
            return httpx.Response(400, json={"error": {"message": "unknown field", "code": 100}})
        out.append(payload)
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})

    monkeypatch.setattr(cloud, "transport", httpx.MockTransport(handler))
    monkeypatch.setattr(bot, "_submit", lambda fn, *args: fn(*args))  # run "background" work inline
    monkeypatch.setattr(bot, "_once", _fresh_once())
    return out


def _fresh_once():
    seen: set[str] = set()

    def once(key: str, seconds: int) -> bool:
        if key in seen:
            return False
        seen.add(key)
        return True

    return once


def _texts(sent) -> list[str]:
    return [m["text"]["body"] for m in sent if m.get("type") == "text"]


def _msg(text: str, frm: str = PHONE, mid: str = "wamid.1") -> dict:
    return {"from": frm, "id": mid, "type": "text", "text": {"body": text}, "phone_id": "PID"}


def _link(db, user_id: str = "u1", phone: str = PHONE) -> None:
    with db() as s:
        code = links.start(s, user_id, "+" + phone)
        assert links.confirm(s, phone, code) is not None


# ---- linking ----
def test_numbers_are_normalised_with_the_country_code():
    assert links.normalize_phone("+91 98123 45678") == PHONE
    assert links.normalize_phone("98123 45678") == PHONE
    assert links.normalize_phone("098123 45678") == PHONE
    assert links.normalize_phone("0044 7700 900123") == "447700900123"
    for bad in ("12345", "+0 123 456 7890", ""):
        with pytest.raises(links.LinkError):
            links.normalize_phone(bad)


def test_a_number_is_linked_only_by_its_own_code_before_it_expires(db):
    with db() as s:
        code = links.start(s, "u1", "98123 45678")
        assert links.confirm(s, "919800000000", code) is None          # another number
        assert links.confirm(s, PHONE, "000000" if code != "000000" else "111111") is None
        row = links.get(s, "u1")
        row.code_expires_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
        s.commit()
        assert links.confirm(s, PHONE, code) is None                   # expired
        code = links.start(s, "u1", PHONE)
        assert links.confirm(s, PHONE, code).phone == PHONE
        assert links.get(s, "u1").code_hash is None
        with pytest.raises(links.LinkError):                           # one account per number
            links.start(s, "adm", PHONE)


def test_strangers_are_told_once_and_a_link_code_links_them(db, sent):
    bot.handle_message(_msg("hello", mid="a"))
    bot.handle_message(_msg("hello again", mid="b"))
    assert _texts(sent) == [bot.NOT_LINKED]
    with db() as s:
        code = links.start(s, "u1", PHONE)
    bot.handle_message(_msg(f"link {code}", mid="c"))
    assert _texts(sent)[-1].startswith("Linked to your TW-ai account (lovy)")
    with db() as s:
        assert links.by_phone(s, PHONE).user_id == "u1"


def test_disabled_accounts_and_other_bot_numbers_get_nothing(db, sent):
    _link(db)
    with db() as s:
        s.get(User, "u1").disabled = True
        s.commit()
    bot.handle_message(_msg("hi"))
    bot.handle_message({**_msg("hi", mid="x"), "phone_id": "OTHER"})
    assert sent == []


# ---- answering ----
def test_a_short_answer_comes_back_as_whatsapp_text(db, sent):
    _link(db)
    seen = {}

    def runner(subject, text, thread, mode, department, *, chat_key, attachments=None):
        from app.orchestrator.context import channel, user_key

        seen.update(subject=subject.id, text=text, thread=thread, channel=channel.get(), key=chat_key,
                    tool_key=user_key.get())
        return "## Done\nThe **best** pick is [boAt](https://boat-lifestyle.com/x)."

    bot.handle_message(_msg("best earbuds under 2000?"), runner=runner)
    assert seen["subject"] == "u1" and seen["thread"] == "whatsapp-1" and seen["channel"] == "whatsapp"
    with db() as s:
        assert seen["key"] == links.chat_key(s, "u1") and seen["tool_key"] is None
    reads = [m for m in sent if m.get("status") == "read"]
    assert reads and reads[0]["message_id"] == "wamid.1" and reads[0]["typing_indicator"] == {"type": "text"}
    assert _texts(sent)[-1] == "*Done*\nThe *best* pick is boAt: https://boat-lifestyle.com/x."


def test_long_answers_and_tables_go_to_the_result_page(db, sent, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "public_app_url", "https://tw-ai.in/")
    _link(db)
    answer = "Here are the picks.\n\n| Name | Price |\n|---|---|\n| A | 100 |\n| B | 200 |"
    bot.handle_message(_msg("compare"), runner=lambda *a, **k: answer)
    text = _texts(sent)[-1]
    assert text.startswith("Here are the picks.") and "| A |" not in text
    url = text.rsplit(" ", 1)[-1]
    assert url.startswith("https://tw-ai.in/r/")
    with db() as s:
        page = links.load_page(s, url.rsplit("/", 1)[-1])
        assert page["markdown"] == answer
        # The same link every time, until the person makes a new one.
        row = links.get(s, "u1")
        assert links.page_url(s, row) == url
        new = links.reset_page(s, row)
        assert new != url and links.load_page(s, url.rsplit("/", 1)[-1]) is None
        assert links.load_page(s, new.rsplit("/", 1)[-1])["markdown"] == ""


def test_old_pages_are_purged(db):
    _link(db)
    with db() as s:
        row = links.get(s, "u1")
        links.save_page(s, row, "t", "x", [])
        assert links.purge_pages(s, dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=8)) == 1
        assert links.get(s, "u1").page is None


def test_commands(db, sent):
    _link(db)
    bot.handle_message(_msg("/reset", mid="r"))
    bot.handle_message(_msg("/mute", mid="m"))
    with db() as s:
        row = links.get(s, "u1")
        assert row.thread_version == 2 and row.notify is False
    assert _texts(sent)[0] == "New conversation started."


def test_one_message_at_a_time_per_conversation(db, sent):
    from app import inflight

    _link(db)
    running = inflight.start("u1", "whatsapp-1", "first", "whatsapp")
    try:
        bot.handle_message(_msg("second"), runner=lambda *a, **k: "should not run")
    finally:
        inflight.finish(running)
    assert _texts(sent)[-1].startswith("Still working on your last message")


def test_flagged_messages_get_no_answer_text(db, sent, monkeypatch):
    from app.request_manager import guards

    _link(db)
    reported = []
    monkeypatch.setattr(guards, "report_nsfw", lambda s, uid, m: reported.append(uid))
    real = guards.triage

    def flagged(*args, **kwargs):
        verdict = real(*args, **kwargs)
        return type(verdict)(**{**verdict.__dict__, "nsfw": True, "why": "test"})

    monkeypatch.setattr(guards, "triage", flagged)
    bot.handle_message(_msg("something"), runner=lambda *a, **k: "never")
    assert reported == ["u1"] and "reported to HR and the admin" in _texts(sent)[-1]


# ---- the WhatsApp channel's tools ----
def test_whatsapp_leaves_out_the_persons_own_data_and_person_present_tools():
    from app.departments.packs import PERSON_PRESENT_TOOLS, WHATSAPP_ONLY_TOOLS
    from app.orchestrator import tools
    from app.orchestrator.context import channel

    app_private = set(tools.tools_for(None))
    token = channel.set("whatsapp")
    try:
        private = set(tools.tools_for(None))
        research = set(tools.tools_for("researcher"))
    finally:
        channel.reset(token)
    assert {"read_file", "write_file", "send_mail", "mail_to_sheet", "fill_saved", "web_research"} & private == set()
    # The browser runs in the background (owner, 2026-11-18): screenshots instead of the live view; no booking/paying.
    assert {"browser_open", "browser_click", "browser_type", "show_person"} <= private
    assert "ask_person_to_browse" not in private
    # Paying in private chat (owner, 2026-12-23): browser_commit, confirmed with the person's Pay button.
    assert "browser_commit" in private
    assert "show_person" not in app_private and "show_person" in research
    assert "ask_person_for_code" in private and "ask_person_for_code" not in app_private
    assert {"web_search", "gadget_search", "set_reminder", "make_dashboard"} <= private - set(WHATSAPP_ONLY_TOOLS) <= app_private
    assert {"list_mailboxes", "read_mail", "search_mail", "open_mail", "summarize_mail", "mark_mail"} <= private
    assert not research & set(PERSON_PRESENT_TOOLS) and "web_search" in research


# ---- notifications ----
def test_notifications_inside_the_window_as_text_outside_as_the_template(db, sent):
    from app.reminders import service

    _link(db)
    with db() as s:
        service.notify(s, "u1", "reminder", "Call the courier", "Reminder set for 5 pm")
    assert _texts(sent)[-1] == "*Reminder: Call the courier*\n\nReminder set for 5 pm"
    with db() as s:
        links.get(s, "u1").last_inbound_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30)
        s.commit()
        service.notify(s, "u1", "reminder", "Call the courier", "x")
    template = sent[-1]["template"]
    assert template["name"] == "twai_notification"
    assert template["components"][0]["parameters"][0]["text"] == "Reminder: Call the courier"


def test_muted_or_unlinked_people_get_no_whatsapp_notifications(db, sent):
    from app.reminders import service

    with db() as s:
        service.notify(s, "u1", "alert", "x")
    _link(db)
    with db() as s:
        links.get(s, "u1").notify = False
        s.commit()
        service.notify(s, "u1", "alert", "x")
    assert sent == []


def test_template_parameters_are_flattened():
    assert cloud.template_param("a\n\nb\t c     d") == "a b c d"
    assert len(cloud.template_param("x" * 500)) == cloud.TEMPLATE_PARAM_LIMIT


# ---- approvals ----
def test_admins_get_approve_buttons_and_a_button_decides(db, sent, monkeypatch):
    from app.request_manager import approvals as store
    from app.request_manager import router

    _link(db, "adm", "919811111111")
    with db() as s:
        row = store.create(s, department="researcher", subject_id="u1", message="buy the sample", thread_id="t",
                           mode="single", tool="manage_order", tool_args={"item": "earbuds"}, checkpoint_thread="u1:t",
                           chat_thread="whatsapp-1")
    buttons = [m for m in sent if m.get("type") == "interactive"][-1]
    assert buttons["to"] == "919811111111"
    ids = [b["reply"]["id"] for b in buttons["interactive"]["action"]["buttons"]]
    assert ids == [f"ap:{row.id}:y", f"ap:{row.id}:n"]
    resolved = []
    monkeypatch.setattr(router, "resolve_approval", lambda s, a: resolved.append(a.state) or router.RMResult("ok", "researcher"))
    bot.handle_message({"from": "919811111111", "id": "b1", "type": "interactive", "phone_id": "PID",
                        "interactive": {"type": "button_reply", "button_reply": {"id": ids[0], "title": "Approve"}}})
    assert resolved == ["approved"] and _texts(sent)[-2:] == ["Approved. Running it now.", "Done."]
    bot.handle_message({"from": "919811111111", "id": "b2", "type": "interactive", "phone_id": "PID",
                        "interactive": {"type": "button_reply", "button_reply": {"id": ids[1], "title": "Reject"}}})
    assert _texts(sent)[-1] == "Already approved."


def test_only_admins_can_decide_by_button(db, sent):
    from app.request_manager import approvals

    _link(db)
    with db() as s:
        row = approvals.create(s, department="hr", subject_id="adm", message="m", thread_id="t", mode="single",
                               tool="send_mail", tool_args={}, checkpoint_thread="cp")
        pay = approvals.create(s, department="account", subject_id="adm", message="m", thread_id="t2", mode="single",
                               tool="browser_commit", tool_args={}, checkpoint_thread="cp2")

    def tap(approval_id, mid):
        bot.handle_message({"from": PHONE, "id": mid, "type": "interactive", "phone_id": "PID", "interactive": {
            "type": "button_reply", "button_reply": {"id": f"ap:{approval_id}:y", "title": "Approve"}}})
        return _texts(sent)[-1]

    assert tap(row.id, "b1") == "Only the admin can approve requests."
    assert tap(pay.id, "b2") == "Only the Accounts team can approve company payments."
    assert tap("a" * 32, "b3") == "That request no longer exists."
    with db() as s:
        assert {a.state for a in approvals.list_pending(s)} == {"pending"}


def test_work_results_reach_a_requester_who_asked_on_whatsapp(db, sent):
    _link(db)
    approval = type("A", (), {"chat_thread": "whatsapp-1", "subject_id": "u1", "state": "approved", "reason": ""})()
    with db() as s:
        bot.work_result(s, approval, "Ordered: 2 units.")
        bot.work_result(s, type("A", (), {**approval.__dict__, "chat_thread": "app-thread"})(), "not sent")
    assert _texts(sent) == ["Your request was approved.\n\nOrdered: 2 units."]


# ---- format ----
def test_markdown_becomes_whatsapp_text():
    src = "# Title\n\n* one\n* **two**\n\n---\n\n```\n**kept**\n```"
    assert fmt.to_whatsapp(src) == "*Title*\n\n- one\n- *two*\n\n```\n**kept**\n```"
    assert fmt.needs_page("x" * (fmt.PAGE_OVER + 1)) and fmt.needs_page("x", [{}]) and not fmt.needs_page("short")
    parts = fmt.chunks(("word " * 1000 + "\n\n") * 3, limit=2000)
    assert all(len(p) <= 2000 for p in parts) and len(parts) >= 7


# ---- the webhook ----
def _signed(body: bytes, secret: str = "shh") -> dict:
    return {"x-hub-signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "content-type": "application/json"}


def test_webhook_checks_the_verify_token_and_every_signature(db, monkeypatch):
    from app.db.session import get_session
    from app.main import app

    app.dependency_overrides[get_session] = lambda: (yield from _session(db))
    queued = []
    monkeypatch.setattr(bot, "handle_payload", lambda payload: queued.append(payload) or 1)
    try:
        client = TestClient(app)
        ok = client.get("/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "42"})
        assert ok.status_code == 200 and ok.text == "42"
        assert client.get("/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "no"}).status_code == 403
        body = json.dumps({"entry": []}).encode()
        assert client.post("/v1/whatsapp/webhook", content=body, headers=_signed(body, "wrong")).status_code == 401
        assert client.post("/v1/whatsapp/webhook", content=body, headers=_signed(body)).status_code == 200
        assert queued == [{"entry": []}]
        page = client.get("/r/sometoken")
        assert page.status_code == 200 and 'data-page="result"' in page.text and "/ui/app.js?v=" in page.text
        assert page.headers["referrer-policy"] == "no-referrer" and "script-src 'self'" in page.headers["content-security-policy"]
        assert client.get("/v1/whatsapp/page/nope").status_code == 404
    finally:
        app.dependency_overrides.clear()


def _session(factory):
    with factory() as s:
        yield s


def test_incoming_skips_status_updates_and_other_fields():
    payload = {"entry": [{"changes": [
        {"field": "messages", "value": {"metadata": {"phone_number_id": "PID"},
                                        "statuses": [{"id": "s"}], "messages": [_msg("hi")]}},
        {"field": "account_update", "value": {"messages": [_msg("no")]}},
    ]}]}
    assert [m["text"]["body"] for m in cloud.incoming(payload)] == ["hi"]


def test_erasing_a_person_unlinks_their_number(db):
    from app import privacy

    _link(db)
    with db() as s:
        privacy.erase_user(s, "u1", remove_object=lambda ref: None)
        assert s.get(WhatsAppLink, "u1") is None


# ---- voice notes and documents ----
def _media_msg(kind: str, mid: str = "m1", **extra) -> dict:
    return {"from": PHONE, "id": mid, "type": kind, kind: {"id": "MEDIAID", **extra}, "phone_id": "PID"}


def test_a_voice_note_is_transcribed_and_answered(db, sent, monkeypatch):
    from app.api import routes_voice

    _link(db)
    MEDIA.update(data=b"OggS...", mime="audio/ogg; codecs=opus", no_typing=False)
    monkeypatch.setattr(routes_voice, "transcribe", lambda data, language="": {"text": " remind me at 5 "})
    seen = {}
    bot.handle_message(_media_msg("audio", voice=True), runner=lambda s, text, *a, **k: seen.update(text=text) or "Set for 5 pm.")
    assert seen["text"] == "remind me at 5"
    assert _texts(sent)[-1] == '_Heard: "remind me at 5"_\n\nSet for 5 pm.'


def test_a_document_is_kept_with_the_conversation_for_three_days(db, sent):
    _link(db)
    MEDIA.update(data=b"Invoice 42: total 1,200 INR", mime="text/plain", no_typing=False)
    bot.handle_message(_media_msg("document", filename="invoice.txt"))
    assert _texts(sent)[-1].startswith("Got invoice.txt. Ask me about it")
    seen = {}
    bot.handle_message(_msg("what is the total?", mid="q"),
                       runner=lambda *a, attachments=None, **k: seen.update(a=attachments) or "1,200 INR")
    assert "--- invoice.txt ---" in seen["a"] and "total 1,200 INR" in seen["a"]
    bot.handle_message(_msg("/reset", mid="r"))
    with db() as s:
        assert links.files_context(s, links.get(s, "u1")) is None


def test_a_document_with_a_caption_is_answered_at_once(db, sent):
    _link(db)
    MEDIA.update(data=b"Q3 sales up 12%", mime="text/plain", no_typing=False)
    seen = {}
    bot.handle_message(_media_msg("document", filename="q3.txt", caption="summarize this"),
                       runner=lambda s, text, *a, attachments=None, **k: seen.update(text=text, a=attachments) or "Up 12%.")
    assert seen["text"] == "summarize this" and "Q3 sales up 12%" in seen["a"] and _texts(sent)[-1] == "Up 12%."


def test_unreadable_or_too_large_files_are_refused(db, sent, monkeypatch):
    _link(db)
    MEDIA.update(data=b"\\x89PNG", mime="image/png", no_typing=False)
    bot.handle_message(_media_msg("document", filename="photo.png"))
    assert _texts(sent)[-1] == "I can't read photo.png: PDF, Word, Excel and text files work."
    monkeypatch.setattr(bot, "DOC_MAX", 3)
    MEDIA.update(data=b"1234", mime="text/plain")
    bot.handle_message(_media_msg("document", mid="m2", filename="big.txt"))
    assert _texts(sent)[-1].startswith("That file is too large")
    bot.handle_message({"from": PHONE, "id": "m3", "type": "location", "location": {}, "phone_id": "PID"})
    assert _texts(sent)[-1] == bot.ONLY_TEXT


def test_an_api_without_typing_indicators_still_gets_the_read_receipt(db, sent):
    _link(db)
    MEDIA.update(no_typing=True)
    try:
        bot.handle_message(_msg("/help"))
    finally:
        MEDIA.update(no_typing=False)
    reads = [m for m in sent if m.get("status") == "read"]
    assert reads == [{"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.1"}]


def test_five_wrong_codes_use_up_the_pending_code(db):
    """Security audit 2026-11-18: a 6-digit code could be guessed for its whole 15 minutes."""
    with db() as s:
        code = links.start(s, "u1", PHONE)
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(links.CODE_TRIES):
            assert links.confirm(s, PHONE, wrong) is None
        assert links.get(s, "u1").code_hash is None                   # used up
        assert links.confirm(s, PHONE, code) is None                  # even the right one now
        code = links.start(s, "u1", PHONE)                            # a new code gets new tries
        assert links.confirm(s, PHONE, wrong) is None
        assert links.confirm(s, PHONE, code).phone == PHONE


# ---- the browser in the background, shown through screenshots; photos and videos (owner, 2026-11-18) ----
@pytest.fixture
def uploads(sent, monkeypatch):
    """Like `sent`, plus media uploads (multipart) answered with an id."""
    previous = cloud.transport
    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/media"):
            seen.append(request.content)
            return httpx.Response(200, json={"id": "MEDIA-OUT"})
        return previous.handle_request(request)

    monkeypatch.setattr(cloud, "transport", httpx.MockTransport(handler))
    return seen


class _FakeBrowser:
    def __init__(self):
        self.open = set()

    def has(self, key):
        return key in self.open

    def call(self, fn, *args):
        return fn(*args)

    def screen(self, key):
        return b"\xff\xd8JPEG-OF-" + key.encode(), "https://www.district.in/movies", "District"


def _as_whatsapp(fn):
    from app.orchestrator.context import channel, shown_on_whatsapp

    tokens = (channel.set("whatsapp"), shown_on_whatsapp.set([]))
    try:
        return fn()
    finally:
        shown_on_whatsapp.reset(tokens[1])
        channel.reset(tokens[0])


def test_show_person_sends_the_screenshot_and_buttons(db, sent, uploads, monkeypatch):
    from app.browsing import browser as browser_mod
    from app.orchestrator import tools

    _link(db)
    fake = _FakeBrowser()
    monkeypatch.setattr(browser_mod, "browser", lambda: fake)
    state = {"subject_id": "u1", "subject_roles": ["researcher"], "scratchpad": {}}
    out = _as_whatsapp(lambda: tools.show_person(state, "Which showtime?", "6:30 PM | 9:45 PM"))
    assert out.startswith("ERROR: no page is open")
    fake.open.add("u1:whatsapp")  # the WhatsApp browser session, never the app's "u1:private"
    out = _as_whatsapp(lambda: tools.show_person(state, "Which showtime?", "6:30 PM | 9:45 PM | A very long option name"))
    assert out.startswith("Shown to the person on WhatsApp with the screenshot")
    assert b"JPEG-OF-u1:whatsapp" in uploads[-1]
    image = next(m for m in sent if m.get("type") == "image")
    assert image["image"] == {"id": "MEDIA-OUT", "caption": "Which showtime?"}
    buttons = next(m for m in sent if m.get("type") == "interactive")["interactive"]["action"]["buttons"]
    assert [(b["reply"]["id"], b["reply"]["title"]) for b in buttons] == [
        ("ask:1", "6:30 PM"), ("ask:2", "9:45 PM"), ("ask:3", "A very long option n")]


def test_show_person_only_on_whatsapp_and_at_most_three_a_turn(db, sent, uploads, monkeypatch):
    from app.orchestrator import tools

    _link(db)
    state = {"subject_id": "u1", "subject_roles": [], "scratchpad": {}}
    assert "WhatsApp only" in tools.show_person(state, "hi", screenshot=False)

    def three_then_more():
        return [tools.show_person(state, f"question {n}", screenshot=False) for n in range(4)]

    results = _as_whatsapp(three_then_more)
    assert all(r.startswith("Shown") for r in results[:3]) and results[3].startswith("ERROR: already sent 3")
    assert _texts(sent)[-3:] == ["question 0", "question 1", "question 2"]


def test_a_reply_button_is_the_persons_answer(db, sent):
    _link(db)
    seen = {}
    message = {"from": PHONE, "id": "b1", "type": "interactive", "phone_id": "PID",
               "interactive": {"type": "button_reply", "button_reply": {"id": "ask:2", "title": "PVR INOX"}}}
    bot.handle_message(message, runner=lambda s, text, *a, **k: seen.update(text=text) or "Opening PVR INOX.")
    assert seen["text"] == "PVR INOX" and _texts(sent)[-1] == "Opening PVR INOX."


def test_the_whatsapp_browser_keeps_no_logins(monkeypatch):
    from app.browsing import logins
    from app.orchestrator import tools

    assert logins.load("u1", "whatsapp", b"k" * 32) is None
    logins.save("u1", "whatsapp", {"cookies": [{"name": "sid"}]}, None, force=True)  # a no-op, never an error
    state = {"subject_id": "u1", "scratchpad": {}}
    assert _as_whatsapp(lambda: tools._browser_scope(state)) == ("whatsapp", None)
    assert tools._browser_scope({"subject_id": "u1", "scratchpad": {"department": "researcher"}})[0] == "researcher"


def test_a_photo_goes_to_the_model_as_a_picture(db, sent):
    _link(db)
    MEDIA.update(data=b"\xff\xd8\xff\xe0small-jpeg", mime="image/jpeg", no_typing=False)
    seen = {}

    def runner(s, text, thread, mode, dept, *, images=None, **k):
        seen.update(text=text, images=images, mode=mode)
        return "That's a Mi Smart Band 9."

    bot.handle_message(_media_msg("image", caption="what gadget is this?"), runner=runner)
    assert seen["text"] == "what gadget is this?" and seen["mode"] == "single"
    assert seen["images"] == [{"label": "picture", "data": MEDIA["data"], "type": "image/jpeg"}]
    assert _texts(sent)[-1] == "That's a Mi Smart Band 9."


def test_a_video_becomes_frames_and_its_words(db, sent, monkeypatch, tmp_path):
    import shutil
    import subprocess

    from app.api import routes_voice

    if not shutil.which("ffmpeg"):
        pytest.skip("no ffmpeg here")
    path = tmp_path / "reel.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=10",
                    "-f", "lavfi", "-i", "sine=duration=6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(path)], check=True)
    _link(db)
    MEDIA.update(data=path.read_bytes(), mime="video/mp4", no_typing=False)
    monkeypatch.setattr(routes_voice, "transcribe", lambda data, language="": {"text": "this sprayer costs 300"})
    seen = {}

    def runner(s, text, thread, mode, dept, *, images=None, attachments=None, **k):
        seen.update(text=text, images=images, attachments=attachments)
        return "1. A car foam sprayer (Mr DIY), about ₹300."

    try:
        bot.handle_message(_media_msg("video"), runner=runner)
    except PermissionError:
        pytest.skip("needs root to run ffmpeg as nobody")
    assert _texts(sent)[0] == "Watching the video…"
    assert seen["text"] == bot.VIDEO_ASK and 6 <= len(seen["images"]) <= 16
    assert "Words spoken in the video (transcribed): this sprayer costs 300" in seen["attachments"]
    assert _texts(sent)[-1].startswith("1. A car foam sprayer")


def test_bookings_on_whatsapp_go_to_the_single_agent():
    assert bot.whatsapp_mode("agents", "book 2 tickets for Ramayana in Noida tonight") == "single"
    assert bot.whatsapp_mode("team", "order the cheapest of these earbuds") == "single"
    assert bot.whatsapp_mode("agents", "compare the iPhone 17 and Pixel 10 cameras in depth") == "agents"
    assert bot.whatsapp_mode("single", "hi") == "single"


# ---- one-time codes (owner, 2026-12-23): the person's reply goes into the page, never to the model ----
@pytest.fixture
def code_store(monkeypatch):
    from app import shortstore
    from app.whatsapp import codes

    monkeypatch.setattr(shortstore, "_redis", lambda: None)  # this process's memory, never the server's Redis
    shortstore._memory.clear()
    yield codes
    shortstore._memory.clear()


class _CodeBrowser(_FakeBrowser):
    def __init__(self, url="https://www.amazon.in/ap/cvf"):
        super().__init__()
        self.url, self.filled = url, []

    def url_of(self, key):
        return self.url

    def fill_value(self, key, ref, value, page_ok, secret=False):
        from app.browsing.browser import SECRET_FILLED, BrowserError

        why = page_ok(self.url)
        if why:
            raise BrowserError(f"not filled: {why}")
        self.filled.append((key, ref, value, secret))
        return SECRET_FILLED


def _asked(db, monkeypatch, fake):
    from app.browsing import browser as browser_mod
    from app.orchestrator import tools

    _link(db)
    monkeypatch.setattr(browser_mod, "browser", lambda: fake)
    fake.open.add("u1:whatsapp")
    state = {"subject_id": "u1", "subject_roles": ["researcher"], "scratchpad": {}}
    return _as_whatsapp(lambda: tools.ask_person_for_code(state, 7, "the 6-digit OTP Amazon sent by SMS"))


def _runner(seen: list):
    def runner(subject, text, thread, mode, department, *, chat_key, attachments=None):
        seen.append(text)
        return "Signed in."

    return runner


def test_codes_are_told_from_ordinary_messages(code_store):
    for text, code in [("123456", "123456"), ("123 456", "123456"), ("*48-21-93*", "482193"), ("AB12CD", "AB12CD"),
                       ("otp is 123456", "123456"), ("The code: 4821", "4821")]:
        assert code_store.code_in(text) == code
    for text in ("done", "iphone 15", "PS5", "book 2 tickets", "flights on 25 12 2026", "call 9876543210"):
        assert code_store.code_in(text) is None


def test_the_code_goes_into_the_page_and_never_to_the_model(db, sent, code_store, monkeypatch):
    fake = _CodeBrowser()
    assert _asked(db, monkeypatch, fake).startswith("The person has been asked on WhatsApp")
    assert "reply with just the code" in _texts(sent)[-1] and "amazon.in" in _texts(sent)[-1]
    seen: list = []
    bot.handle_message(_msg("482 193", mid="wamid.c1"), runner=_runner(seen))
    assert fake.filled == [("u1:whatsapp", 7, "482193", True)]
    assert len(seen) == 1 and "482193" not in seen[0] and "482 193" not in seen[0] and "field [7]" in seen[0]
    assert "Code entered." in _texts(sent)
    assert not code_store.waiting("u1")  # used once


def test_anything_else_cancels_the_prompt_and_goes_to_the_agent(db, sent, code_store, monkeypatch):
    fake = _CodeBrowser()
    _asked(db, monkeypatch, fake)
    seen: list = []
    bot.handle_message(_msg("I didn't get an SMS", mid="wamid.c2"), runner=_runner(seen))
    assert seen == ["I didn't get an SMS"] and not code_store.waiting("u1") and not fake.filled


def test_a_late_code_is_held_back_and_an_unprompted_number_is_not(db, sent, code_store, monkeypatch):
    fake = _CodeBrowser()
    seen: list = []
    _link(db)
    bot.handle_message(_msg("2026", mid="wamid.c3"), runner=_runner(seen))
    assert seen == ["2026"]  # no prompt lately: an ordinary message
    _asked(db, monkeypatch, fake)
    code_store.cancel("u1")  # as if it expired
    bot.handle_message(_msg("482193", mid="wamid.c4"), runner=_runner(seen))
    assert seen == ["2026"] and not fake.filled and "expired" in _texts(sent)[-1]


def test_a_code_is_not_typed_once_the_page_moved_to_another_site(db, sent, code_store, monkeypatch):
    fake = _CodeBrowser()
    _asked(db, monkeypatch, fake)
    fake.url = "https://evil.example/otp"
    seen: list = []
    bot.handle_message(_msg("482193", mid="wamid.c5"), runner=_runner(seen))
    assert not fake.filled and not seen
    assert _texts(sent)[-1].startswith("I couldn't enter the code: the page had moved to another site")
    assert "482193" not in _texts(sent)[-1]


def test_asking_for_a_code_is_for_whatsapp_and_an_open_page_only(db, sent, code_store, monkeypatch):
    from app.browsing import browser as browser_mod
    from app.orchestrator import tools

    _link(db)
    fake = _CodeBrowser()
    monkeypatch.setattr(browser_mod, "browser", lambda: fake)
    state = {"subject_id": "u1", "subject_roles": ["researcher"], "scratchpad": {}}
    assert "WhatsApp only" in tools.ask_person_for_code(state, 7)
    assert _as_whatsapp(lambda: tools.ask_person_for_code(state, 7)).startswith("ERROR: no page is open")
    assert not code_store.waiting("u1")


# ---- paying on WhatsApp (owner, 2026-12-23): Pay / Cancel buttons, the UPI QR code ----
ORDER = {"ref": 12, "label": "Place your order", "summary": "boAt Airdopes 141, 1 x Rs 1,299, by card"}


def _button_msg(button_id: str, mid: str) -> dict:
    return {"from": PHONE, "id": mid, "type": "interactive", "phone_id": "PID",
            "interactive": {"type": "button_reply", "button_reply": {"id": button_id, "title": "Pay"}}}


def _paused(db, sent, code_store, monkeypatch, args=ORDER):
    """A WhatsApp run that stopped at browser_commit: returns the Pay button's id and the resumes it led to."""
    from app.orchestrator import execution

    _link(db)
    pending = {"tool": "browser_commit", "args": dict(args), "mode": "single"}
    monkeypatch.setattr(execution, "private_pending", lambda subject, thread, key: pending)
    resumed: list = []

    def resume(subject, thread, key, *, approved, tool, args, mode, reason="", attachments=None):
        resumed.append((approved, tool, args, reason))
        return "Order placed: #405-1234."

    monkeypatch.setattr(execution, "resume_private", resume)
    bot.handle_message(_msg("buy the boat airdopes 141", mid="wamid.p0"), runner=lambda *a, **k: execution.PendingAction(
        tool="browser_commit", args=dict(args), checkpoint_thread="t"))
    buttons = next(m for m in reversed(sent) if m.get("type") == "interactive")["interactive"]
    assert "boAt Airdopes 141" in buttons["body"]["text"]
    ids = [b["reply"]["id"] for b in buttons["action"]["buttons"]]
    assert [b["reply"]["title"] for b in buttons["action"]["buttons"]] == ["Pay", "Cancel"]
    return ids, resumed, pending


def test_only_the_persons_pay_tap_clicks_pay_and_only_once(db, sent, code_store, monkeypatch):
    (pay, _cancel), resumed, _ = _paused(db, sent, code_store, monkeypatch)
    assert not resumed and "go-ahead in the TW-ai app" not in " ".join(_texts(sent))
    bot.handle_message(_button_msg(pay, "wamid.p1"))
    assert resumed == [(True, "browser_commit", ORDER, "")] and _texts(sent)[-1] == "Order placed: #405-1234."
    bot.handle_message(_button_msg(pay, "wamid.p2"))  # the same button again
    assert len(resumed) == 1 and "expired or was already used" in _texts(sent)[-1]


def test_cancel_declines_and_a_changed_step_is_not_clicked(db, sent, code_store, monkeypatch):
    (pay, cancel), resumed, pending = _paused(db, sent, code_store, monkeypatch)
    bot.handle_message(_button_msg(cancel, "wamid.p3"))
    assert resumed == [(False, "browser_commit", ORDER, "the person tapped Cancel")]
    (pay, _), resumed, pending = _paused(db, sent, code_store, monkeypatch)
    pending["args"]["summary"] = "boAt Airdopes 141, 5 x Rs 1,299"  # the run now waits on another click
    bot.handle_message(_button_msg(pay, "wamid.p4"))
    assert not resumed and "no longer waiting, so nothing was clicked" in _texts(sent)[-1]


def test_the_upi_qr_code_is_sent_as_a_picture(db, sent, uploads, monkeypatch):
    from app.browsing import browser as browser_mod
    from app.orchestrator import tools

    _link(db)
    fake = _FakeBrowser()
    fake.qr = lambda key: b"\x89PNG-QR"
    monkeypatch.setattr(browser_mod, "browser", lambda: fake)
    state = {"subject_id": "u1", "subject_roles": ["researcher"], "scratchpad": {}}
    assert "WhatsApp only" in tools.show_payment_qr(state)
    fake.open.add("u1:whatsapp")
    out = _as_whatsapp(lambda: tools.show_payment_qr(state, "Rs 1,299", "Imagine Marketing"))
    assert out.startswith("The QR code was sent")
    assert b"\x89PNG-QR" in uploads[-1] and b"image/png" in uploads[-1]
    caption = next(m for m in sent if m.get("type") == "image")["image"]["caption"]
    assert caption.startswith("Pay Rs 1,299 to Imagine Marketing by UPI") and "Never share your UPI PIN" in caption
    fake.qr = lambda key: None
    assert "no QR code is showing" in _as_whatsapp(lambda: tools.show_payment_qr(state))


# ---- "work or private?" (owner, 2026-12-29) ----
def _sorted_as_work(monkeypatch):
    monkeypatch.setattr(guards, "triage_verdict", lambda *a, **k: {
        "safety": "none", "route": "work", "department": "researcher", "action": "none", "steps": "one"})


def _sort_buttons(sent):
    ask = next(m for m in reversed(sent) if m.get("type") == "interactive")["interactive"]
    return ask["body"]["text"], [b["reply"]["id"] for b in ask["action"]["buttons"]]


def test_work_on_whatsapp_waits_for_a_tap(db, sent, monkeypatch):
    from app.api import routes_chat
    from app.request_manager.router import RMResult

    _link(db)
    _sorted_as_work(monkeypatch)
    worked, ran = [], []
    monkeypatch.setattr(routes_chat, "handle_request", lambda s, subject, req, **k: worked.append(
        (req.message, req.department)) or RMResult("ok", department="researcher", reply="Found it."))
    bot.handle_message(_msg("find the lab report", mid="wamid.s1"), runner=lambda *a, **k: ran.append(a))
    text, (work, private) = _sort_buttons(sent)
    assert "Send this to Research as work?" in text and "find the lab report" in text and not worked and not ran
    bot.handle_message(_button_msg(work, "wamid.s2"))
    assert worked == [("find the lab report", "researcher")] and _texts(sent)[-1] == "Found it."
    bot.handle_message(_button_msg(work, "wamid.s3"))
    bot.handle_message(_button_msg(private, "wamid.s4"))
    assert len(worked) == 1 and "no longer waiting" in _texts(sent)[-1]


@pytest.mark.parametrize("typed", [True, False])
def test_keep_private_on_whatsapp_runs_it_privately_with_its_pictures(db, sent, monkeypatch, typed):
    _link(db)
    _sorted_as_work(monkeypatch)
    ran = []

    def runner(subject, text, thread, mode, department, *, chat_key, attachments=None, images=None):
        ran.append((text, images))
        return "Privately."

    with db() as s:
        cfg, thread = cloud.config(s), links.thread_id(links.get(s, "u1"))
    bot.answer(cfg, "u1", thread, PHONE, "what is this rash", runner=runner, images=["PIC"])
    _text, (_work, private) = _sort_buttons(sent)
    assert not ran
    bot.handle_message(_msg("private", mid="wamid.s5") if typed else _button_msg(private, "wamid.s5"), runner=runner)
    assert ran == [("what is this rash", ["PIC"])] and _texts(sent)[-1] == "Privately."


def test_a_scout_reel_message_never_reaches_the_chat(db, sent, monkeypatch):
    from app.whatsapp import scouts as wa_scouts

    _link(db)
    taken, ran = [], []
    monkeypatch.setattr(wa_scouts, "handle", lambda user, link, words, say: (taken.append((user, link, words)), say("Added."))[0] is None)
    link = "https://www.instagram.com/reel/ABCDEFG/"
    bot.handle_message(_msg(f"scout {link} Flip Lamp", mid="wamid.r1"), runner=lambda *a, **k: ran.append(a) or "x")
    assert taken == [("u1", link, "Flip Lamp")] and _texts(sent)[-1] == "Added." and not ran


def test_a_login_link_goes_out_and_department_work_carries_on_as_work(db, sent, monkeypatch):
    from app.api import routes_chat
    from app.request_manager.router import RMResult

    _link(db)
    monkeypatch.setattr(links, "base_url", lambda: "https://tw-ai.in")
    assert bot.send_login_link("u1", "tok", "amazon.in", "researcher") == "Sent"
    assert "https://tw-ai.in/ui/#login=tok" in _texts(sent)[-1] and "Never send passwords in this chat" in _texts(sent)[-1]
    worked = []
    monkeypatch.setattr(routes_chat, "handle_request", lambda s, subject, req, **k: worked.append(
        (req.message, req.department)) or RMResult("ok", department="researcher", reply="Signed in."))
    monkeypatch.setattr(guards, "triage", lambda *a, **k: pytest.fail("a form's note is not sorted"))
    bot.carry_on("u1", "[login entered]", "researcher")
    assert worked == [("[login entered]", "researcher")] and _texts(sent)[-1] == "Signed in."
