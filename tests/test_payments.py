"""Paying (owner, 2026-12-23): the secure card form (app/cardform.py) in the app and from WhatsApp, saving the card
(never the CVV), Pay / Cancel buttons on WhatsApp, and the UPI QR code. The model never sees a card."""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import cardform, shortstore, wallet
from app.acl.models import Subject
from app.browsing.browser import SECRET_FILLED, BrowserError
from app.db.session import Base, User, WalletItem, get_session
from app.departments.registry import seed_departments
from app.main import app
from app.orchestrator import tools

KEY = os.urandom(32)
CARD = {"label": "HDFC", "name": "Ravi Kumar", "number": "4111 1111 1111 1111", "expiry": "08/28"}
FIELDS = {"number": 1001, "name": 1002, "expiry_month": 1003, "expiry_year": 1004, "cvv": 1005}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as s:
        seed_departments(s)
        s.add(User(id="alice", username="alice", password_hash="x", roles=["hr"], prefs={}))
        s.commit()
    monkeypatch.setattr(tools, "SessionLocal", Session)
    monkeypatch.setattr(shortstore, "_redis", lambda: None)  # this process's memory, never the server's Redis
    shortstore._memory.clear()
    yield Session
    shortstore._memory.clear()


class FakeBrowser:
    def __init__(self, url="https://www.amazon.in/gp/buy/payselect"):
        self.url, self.cards, self.open = url, [], {"alice:private", "alice:whatsapp"}

    def has(self, key):
        return key in self.open

    def call(self, fn, *args):
        return fn(*args)

    def url_of(self, key):
        return self.url

    def fill_card(self, key, fields, values, page_ok):
        why = page_ok("https://api.razorpay.com/v1/checkout/embedded") and page_ok(self.url)  # in the gateway's frame
        if why:
            raise BrowserError(f"not filled: {why}")
        self.cards.append((key, fields, values))
        return SECRET_FILLED


@pytest.fixture
def fake(monkeypatch):
    from app.browsing import browser as browser_mod

    b = FakeBrowser()
    monkeypatch.setattr(browser_mod, "browser", lambda: b)
    monkeypatch.setattr(tools, "_enforce", lambda *a: None)
    return b


@pytest.fixture
def client(db):
    from app.api import deps

    app.dependency_overrides[deps.current_subject] = lambda: Subject("alice", ("hr",))
    app.dependency_overrides[deps.chat_key] = lambda: KEY

    def session():
        with db() as s:
            yield s

    app.dependency_overrides[get_session] = session
    yield TestClient(app)
    app.dependency_overrides.clear()


def _private():
    return {"subject_id": "alice", "subject_roles": ["hr"], "scratchpad": {"mode": "single"}, "messages": []}


def _asked_in_the_app(fields: str = "number=1001, name=1002, month=1003, year=1004, cvv=1005",
                      site: str = "amazon.in") -> str:
    from app.orchestrator.context import browser_request

    holder: dict = {}
    token = browser_request.set(holder)
    try:
        out = tools.ask_person_for_card(_private(), fields)
    finally:
        browser_request.reset(token)
    assert f"secure card form for {site}" in out and "4111" not in out
    assert holder["scope"] == "private" and holder["card"]["site"] == site
    return holder["card"]["token"]


def test_fields_are_read_from_the_agents_refs():
    assert cardform.parse_fields("number=1001, holder=1002, month=[1003], year: 1004, cvc=1005") == FIELDS
    with pytest.raises(cardform.CardError, match="card number"):
        cardform.parse_fields("cvv=4")
    with pytest.raises(cardform.CardError, match="unknown field"):
        cardform.parse_fields("number=1, pin=2")


def test_a_new_card_goes_into_the_page_and_is_saved_without_the_cvv(db, fake, client):
    token = _asked_in_the_app()
    form = client.get(f"/v1/card/{token}").json()
    assert form == {"site": "amazon.in", "fields": list(FIELDS), "channel": "app", "saved": [], "company": False}
    r = client.post(f"/v1/card/{token}", json={"card": CARD, "cvv": "123", "save": True})
    assert r.status_code == 200 and r.json() == {"site": "amazon.in", "saved": True, "channel": "app"}
    key, fields, values = fake.cards[0]
    assert key == "alice:private" and fields == FIELDS
    assert values == {"number": "4111111111111111", "name": "Ravi Kumar", "expiry_month": "08", "expiry_year": "28",
                      "cvv": "123"}
    with db() as s:
        (kind, data), = [wallet.get(s, KEY, "alice", i["id"]) for i in wallet.listing(s, KEY, "alice")]
        assert kind == "card" and data["number"] == "4111111111111111" and "cvv" not in data
        assert "123" not in " ".join(r.encrypted for r in s.query(WalletItem).all())
    assert client.post(f"/v1/card/{token}", json={"card": CARD, "cvv": "123"}).status_code == 409  # used once


def test_a_saved_card_is_picked_and_needs_a_cvv(db, fake, client):
    with db() as s:
        card_id = wallet.add(s, KEY, "alice", "card", CARD)
    token = _asked_in_the_app()
    assert client.get(f"/v1/card/{token}").json()["saved"] == [{"id": card_id, "summary": "HDFC •••• 1111, expires 08/28 (Ravi Kumar)"}]
    r = client.post(f"/v1/card/{token}", json={"item_id": card_id, "cvv": "12"})
    assert r.status_code == 409 and "CVV" in r.json()["detail"] and not fake.cards
    assert client.post(f"/v1/card/{token}", json={"item_id": card_id, "cvv": "123"}).json()["saved"] is False
    assert fake.cards[0][2]["number"] == "4111111111111111"


def test_a_saved_card_is_not_typed_on_an_unknown_site(db, fake, client, monkeypatch):
    with db() as s:
        card_id = wallet.add(s, KEY, "alice", "card", CARD)
    fake.url = "https://free-gift.example/pay"
    token = _asked_in_the_app(site="free-gift.example")
    monkeypatch.setattr(fake, "fill_card", lambda key, fields, values, page_ok: (
        (_ for _ in ()).throw(BrowserError(f"not filled: {page_ok(fake.url)}")) if page_ok(fake.url) else SECRET_FILLED))
    r = client.post(f"/v1/card/{token}", json={"item_id": card_id, "cvv": "123"})
    assert r.status_code == 409 and "isn't a known shop" in r.json()["detail"]


def test_someone_elses_card_form_is_not_found(db, fake, client):
    token = _asked_in_the_app()
    from app.api import deps

    app.dependency_overrides[deps.current_subject] = lambda: Subject("bob", ("hr",))
    assert client.get(f"/v1/card/{token}").status_code == 404
    assert client.post(f"/v1/card/{token}", json={"card": CARD, "cvv": "123"}).status_code == 409
    assert not fake.cards


def test_work_purchases_never_use_personal_cards(db, fake):
    work = {"subject_id": "alice", "subject_roles": ["hr"], "scratchpad": {"department": "hr"}}
    out = tools.ask_person_for_card(work, "number=1")
    assert "personal cards are never used for work" in out and "Accounts" in out


def test_on_whatsapp_the_card_form_is_a_link_and_the_agent_carries_on(db, fake, client, monkeypatch):
    from app.orchestrator.context import channel
    from app.whatsapp import bot

    sent, carried = [], []
    monkeypatch.setattr(bot, "send_card_link", lambda user, token, site: sent.append((user, token, site)) or "Sent")
    monkeypatch.setattr(bot, "carry_on", lambda user, note, department="": carried.append((user, note)))
    t = channel.set("whatsapp")
    try:
        out = tools.ask_person_for_card(_private(), "number=1001, cvv=1005")
    finally:
        channel.reset(t)
    assert "sent a link to TW-ai's secure card form" in out
    (user, token, site), = sent
    assert user == "alice" and site == "amazon.in"
    assert client.post(f"/v1/card/{token}", json={"card": CARD, "cvv": "123"}).json()["channel"] == "whatsapp"
    assert fake.cards[0][0] == "alice:whatsapp"
    (who, note), = carried
    assert who == "alice" and "secure card form" in note and "4111" not in note and "123" not in note


def test_the_card_link_never_asks_for_numbers_in_the_chat():
    from app.whatsapp import bot

    text = bot.CARD_LINK.format(site="amazon.in", url="https://tw-ai.in/ui/#card=x")
    assert "Never send card numbers in this chat" in text and "https://tw-ai.in/ui/#card=x" in text


def test_whatsapp_private_chats_can_pay_and_the_app_has_no_qr_tool():
    from app.orchestrator.context import channel

    app_private = set(tools.tools_for(None))
    t = channel.set("whatsapp")
    try:
        on_whatsapp = set(tools.tools_for(None))
    finally:
        channel.reset(t)
    assert {"ask_person_for_card", "browser_commit", "show_payment_qr"} <= on_whatsapp
    assert "ask_person_for_card" in app_private and "show_payment_qr" not in app_private


# ---- work: the company's cards, used and approved by Accounts only ----
def _accounts_client(client, roles=("account",), who="acc1"):
    from app.api import deps

    app.dependency_overrides[deps.current_subject] = lambda: Subject(who, roles)
    return client


def test_only_accounts_manages_the_company_cards(db, client):
    from app import companycards

    _accounts_client(client, ("admin",), "root")
    assert client.get("/v1/company-cards").status_code == 403
    assert client.post("/v1/company-cards", json={"kind": "card", "data": CARD}).status_code == 403
    _accounts_client(client)
    r = client.post("/v1/company-cards", json={"kind": "card", "data": {**CARD, "label": "ICICI corporate"}})
    assert r.status_code == 201 and r.json()["summary"].startswith("ICICI corporate •••• 1111")
    assert client.post("/v1/company-cards", json={"kind": "card", "data": {**CARD, "cvv": "123"}}).status_code == 422
    assert [i["summary"][:15] for i in client.get("/v1/company-cards").json()] == ["ICICI corporate"]
    with db() as s:
        assert companycards.listing(s)[0]["kind"] == "card"
        assert wallet.listing(s, KEY, "alice") == []  # nobody's own saved details
        assert "4111" not in " ".join(r.encrypted for r in s.query(WalletItem).all())


def test_accounts_pays_work_orders_with_the_company_card(db, fake, client):
    from app import companycards
    from app.orchestrator.context import browser_request

    with db() as s:
        corp = companycards.add(s, "card", {**CARD, "label": "ICICI corporate"})
    fake.open.add("acc1:account")
    holder: dict = {}
    t = browser_request.set(holder)
    try:
        work = {"subject_id": "acc1", "subject_roles": ["account"], "scratchpad": {"department": "account"}}
        assert "the company's card form for amazon.in" in tools.ask_person_for_card(work, "number=1001, cvv=1005")
    finally:
        browser_request.reset(t)
    token = holder["card"]["token"]
    _accounts_client(client)
    form = client.get(f"/v1/card/{token}").json()
    assert form["company"] is True and [c["id"] for c in form["saved"]] == [corp]
    assert client.post(f"/v1/card/{token}", json={"item_id": corp, "cvv": "321"}).status_code == 200
    assert fake.cards[0][0] == "acc1:account" and fake.cards[0][2]["number"] == "4111111111111111"


def test_an_inbox_task_sends_the_card_form_and_carries_on(db, fake, client, monkeypatch):
    from app import companycards
    from app.orchestrator.context import work_task
    from app.reminders import service
    from app.request_manager import router as rm

    notes, carried = [], []
    monkeypatch.setattr(service, "notify", lambda session, owner, kind, title, body="": notes.append((owner, title, body)))
    monkeypatch.setattr(rm, "carry_on_task", lambda task, who, note: carried.append((task, who, note)))
    with db() as s:
        corp = companycards.add(s, "card", CARD)
    fake.open.add("acc1:account")
    t = work_task.set("task-42")
    try:
        work = {"subject_id": "acc1", "subject_roles": ["account"], "scratchpad": {"department": "account"}}
        out = tools.ask_person_for_card(work, "number=1001, cvv=1005")
    finally:
        work_task.reset(t)
    assert "WAITING FOR PERSON: company card" in out
    (owner, title, body), = notes
    assert owner == "acc1" and "amazon.in" in title and "/ui/#card=" in body
    token = body.split("#card=")[1].split()[0]
    _accounts_client(client)
    assert client.post(f"/v1/card/{token}", json={"item_id": corp, "cvv": "321"}).json()["channel"] == "task"
    (task, who, note), = carried
    assert task == "task-42" and who == "acc1" and "company's card" in note and "321" not in note


def test_company_payments_are_approved_by_accounts_not_the_admin(db, client):
    from app.db.session import Approval
    from app.request_manager import approvals

    pay = Approval(department="account", tool="browser_commit")
    mail = Approval(department="hr", tool="send_mail")
    assert approvals.may_decide(["account"], pay) and not approvals.may_decide(["admin"], pay)
    assert approvals.may_decide(["admin"], mail) and not approvals.may_decide(["account"], mail)
    with db() as s:
        row = approvals.create(s, department="account", subject_id="acc1", message="order", thread_id="t", mode="single",
                               tool="browser_commit", tool_args={"label": "Pay"}, checkpoint_thread="cp")
    _accounts_client(client, ("admin",), "root")
    assert client.get("/v1/approvals").json() == []
    assert client.post(f"/v1/approvals/{row.id}/approve").status_code == 403
    _accounts_client(client, ("hr",), "h1")
    assert client.get("/v1/approvals").status_code == 403
    _accounts_client(client)
    assert [a["id"] for a in client.get("/v1/approvals").json()] == [row.id]
