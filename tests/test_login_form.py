"""Signing in to websites (owner, 2026-12-29): the secure login form in the app and from WhatsApp, saved to the person's
own details or the department's logins. The model never sees a username or password."""
from __future__ import annotations

import pytest

from app import deptlogins, loginform, wallet
from app.acl.models import Subject
from app.browsing.browser import SECRET_FILLED, BrowserError
from app.db.session import WalletItem
from app.main import app
from app.orchestrator import tools
from tests.test_payments import KEY, client, db  # noqa: F401 - fixtures

LOGIN = {"username": "ravi@example.com", "password": "hunter2-Xy"}
BOTH = "username=12, password=13"


class FakeBrowser:
    def __init__(self):
        self.url, self.typed = "https://www.amazon.in/ap/signin", []
        self.open = {"alice:private", "alice:whatsapp", "alice:researcher", "alice:account"}

    def has(self, key):
        return key in self.open

    def call(self, fn, *args):
        return fn(*args)

    def url_of(self, key):
        return self.url

    def fill_card(self, key, fields, values, page_ok, login=False):
        assert login
        if why := page_ok(self.url):
            raise BrowserError(f"not filled: {why}")
        self.typed.append((key, fields, values))
        return SECRET_FILLED


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    from app.browsing import browser as browser_mod

    b = FakeBrowser()
    monkeypatch.setattr(browser_mod, "browser", lambda: b)
    monkeypatch.setattr(tools, "_enforce", lambda *a: None)
    loginform._held.clear()
    loginform._auto.clear()
    return b


@pytest.fixture
def bot(monkeypatch):
    """The WhatsApp channel; .sent = links, .carried = notes back to the agent."""
    from app.orchestrator.context import channel
    from app.whatsapp import bot as real

    real_sent, carried = [], []
    monkeypatch.setattr(real, "send_login_link", lambda user, token, site, dept="": real_sent.append((user, token, site, dept)) or "Sent")
    monkeypatch.setattr(real, "carry_on", lambda user, note, dept="": carried.append((user, note, dept)))
    t = channel.set("whatsapp")
    yield type("Bot", (), {"sent": real_sent, "carried": carried})
    channel.reset(t)


def _state(department: str = ""):
    return {"subject_id": "alice", "subject_roles": ["researcher"], "messages": [],
            "scratchpad": {"department": department} if department else {"mode": "single"}}


def _as(*roles, who="alice"):
    from app.api import deps

    app.dependency_overrides[deps.current_subject] = lambda: Subject(who, roles)


def test_fields_are_read_from_the_agents_refs():
    assert loginform.parse_fields("email=[12], password: 13") == {"username": 12, "password": 13}
    assert loginform.parse_fields("password=4") == {"password": 4}
    for bad, why in (("otp=4", "unknown field"), ("", "give the fields")):
        with pytest.raises(loginform.LoginError, match=why):
            loginform.parse_fields(bad)


def test_on_whatsapp_a_link_saves_to_the_persons_own_vault(db, client, fake, bot):  # noqa: F811
    out = tools.ask_person_for_login(_state(), BOTH)
    assert "sent a link" in out and not fake.typed
    (user, token, site, dept), = bot.sent
    assert (user, site, dept) == ("alice", "amazon.in", "")
    assert client.get(f"/v1/site-login/{token}").json() == {
        "site": "amazon.in", "fields": ["username", "password"], "channel": "whatsapp", "department": "", "saved": []}
    r = client.post(f"/v1/site-login/{token}", json={"login": LOGIN, "save": True})
    assert r.json() == {"site": "amazon.in", "saved": True, "channel": "whatsapp"}
    assert fake.typed == [("alice:whatsapp", {"username": 12, "password": 13}, LOGIN)]
    (who, note, dept), = bot.carried
    assert who == "alice" and dept == "" and "amazon.in" in note and "hunter2" not in note and "ravi" not in note
    with db() as s:
        item, = wallet.listing(s, KEY, "alice", "login")
        assert item["site"] == "amazon.in" and "hunter2" not in " ".join(r.encrypted for r in s.query(WalletItem))
    assert client.post(f"/v1/site-login/{token}", json={"login": LOGIN}).status_code == 409  # used once
    tools.ask_person_for_login(_state(), BOTH)  # next time: still a link (only their key opens it), one tap
    form = client.get(f"/v1/site-login/{bot.sent[-1][1]}").json()
    assert form["saved"] == [{"id": item["id"], "summary": item["summary"]}] and "hunter2" not in str(form)
    client.post(f"/v1/site-login/{bot.sent[-1][1]}", json={"item_id": item["id"]})
    assert fake.typed[-1][2] == LOGIN


def test_work_logins_are_saved_to_the_department_and_typed_without_asking(db, client, fake, bot):  # noqa: F811
    _as("researcher")
    tools.ask_person_for_login(_state("researcher"), BOTH)
    (_, token, _, dept), = bot.sent
    assert dept == "researcher" and client.get(f"/v1/site-login/{token}").json()["department"] == "researcher"
    client.post(f"/v1/site-login/{token}", json={"login": LOGIN, "save": True})
    assert bot.carried[0][2] == "researcher"
    with db() as s:
        assert len(deptlogins.listing(s, "researcher")) == 1 and not wallet.listing(s, KEY, "alice")
        assert not deptlogins.listing(s, "account")
    out = tools.ask_person_for_login(_state("researcher"), BOTH)
    assert "was typed into the page" in out and "hunter2" not in out and len(bot.sent) == 1
    assert fake.typed[-1] == ("alice:researcher", {"username": 12, "password": 13}, LOGIN)
    assert "sent a link" in tools.ask_person_for_login(_state("researcher"), BOTH)  # it didn't work: not again and again
    assert len(fake.typed) == 2


def test_a_two_page_sign_in_asks_once(db, client, fake, bot):  # noqa: F811
    tools.ask_person_for_login(_state(), "username=5")
    client.post(f"/v1/site-login/{bot.sent[0][1]}", json={"login": LOGIN})
    assert fake.typed[-1][2] == {"username": LOGIN["username"]}
    assert "was typed" in tools.ask_person_for_login(_state(), "password=6")
    assert fake.typed[-1][2] == {"password": LOGIN["password"]} and len(bot.sent) == 1
    assert "sent a link" in tools.ask_person_for_login(_state(), "password=6")  # kept for one use only
    client.post(f"/v1/site-login/{bot.sent[-1][1]}", json={"login": LOGIN})
    tools.ask_person_for_login(_state(), "username=5")
    client.post(f"/v1/site-login/{bot.sent[-1][1]}", json={"login": LOGIN})
    fake.url = "https://evil.example/login"
    assert "sent a link" in tools.ask_person_for_login(_state(), "password=6")  # another site gets nothing
    assert "evil" not in str(fake.typed) and len(bot.sent) == 4


def test_department_two_page_sign_in_needs_nobody(db, fake, bot):  # noqa: F811
    with db() as s:
        deptlogins.add(s, "account", {**LOGIN, "site": "amazon.in"})
    assert "was typed" in tools.ask_person_for_login(_state("account"), "username=5")
    assert "was typed" in tools.ask_person_for_login(_state("account"), "password=6")
    assert not bot.sent


def test_the_login_goes_only_to_its_own_secure_site(db, client, fake, bot):  # noqa: F811
    with db() as s:
        deptlogins.add(s, "account", {**LOGIN, "site": "amazon.in"})
    fake.url = "https://amazon.in.evil.example/signin"
    assert "sent a link" in tools.ask_person_for_login(_state("account"), BOTH) and not fake.typed
    fake.url = "http://www.amazon.in/signin"
    assert "isn't secure" in tools.ask_person_for_login(_state(), BOTH)
    fake.url = "https://www.amazon.in/signin"
    tools.ask_person_for_login(_state(), BOTH)
    fake.url = "https://evil.example/"  # it moved while the form was open
    r = client.post(f"/v1/site-login/{bot.sent[-1][1]}", json={"login": LOGIN, "save": True})
    assert r.status_code == 409 and not fake.typed
    with db() as s:
        assert not wallet.listing(s, KEY, "alice")  # not typed, not saved


def test_two_department_logins_for_a_site_are_a_choice(db, client, fake, bot):  # noqa: F811
    with db() as s:
        for who in ("a@x.in", "b@x.in"):
            deptlogins.add(s, "researcher", {"site": "amazon.in", "username": who, "password": "p"})
    assert "sent a link" in tools.ask_person_for_login(_state("researcher"), BOTH)
    _as("researcher")
    assert len(client.get(f"/v1/site-login/{bot.sent[0][1]}").json()["saved"]) == 2


def test_other_people_and_former_members_are_kept_out(db, client, fake, bot):  # noqa: F811
    tools.ask_person_for_login(_state("researcher"), BOTH)
    token = bot.sent[0][1]
    _as("hr")  # left the department since
    assert client.get(f"/v1/site-login/{token}").status_code == 403
    assert client.post(f"/v1/site-login/{token}", json={"login": LOGIN}).status_code == 403
    _as("researcher", who="bob")
    assert client.get(f"/v1/site-login/{token}").status_code == 404
    assert client.post(f"/v1/site-login/{token}", json={"login": LOGIN}).status_code == 409
    _as("researcher")
    assert client.get(f"/v1/site-login/{token}").status_code == 200 and not fake.typed  # their try used nothing up


def test_department_logins_are_for_members_and_never_shown(db, client):  # noqa: F811
    path = "/v1/department-logins/account"
    _as("admin", who="root")
    assert client.get(path).status_code == 403 and client.post(path, json={"site": "x.in", **LOGIN}).status_code == 403
    _as("account")
    r = client.post(path, json={"site": "https://www.indiamart.com/login", **LOGIN})
    assert r.status_code == 201 and "indiamart.com" in r.json()["summary"] and "hunter2" not in r.text
    assert "hunter2" not in client.get(path).text and "ravi@" not in client.get(path).text
    _as("researcher")
    assert client.delete(f"{path}/{r.json()['id']}").status_code == 403
    assert client.delete(f"/v1/department-logins/researcher/{r.json()['id']}").status_code == 404
    _as("account")
    assert client.delete(f"{path}/{r.json()['id']}").status_code == 204 and client.get(path).json() == []


def test_an_inbox_task_asks_the_member_even_with_a_saved_login(db, client, fake, monkeypatch):  # noqa: F811
    from app.orchestrator.context import work_task
    from app.reminders import service
    from app.request_manager import router as rm

    notes, carried = [], []
    monkeypatch.setattr(service, "notify", lambda session, owner, kind, title, body="": notes.append(body))
    monkeypatch.setattr(rm, "carry_on_task", lambda task, who, note: carried.append((task, who)))
    with db() as s:
        item = deptlogins.add(s, "account", {**LOGIN, "site": "amazon.in"})
    t = work_task.set("task-7")
    try:
        assert "WAITING FOR PERSON: login" in tools.ask_person_for_login(_state("account"), BOTH)
    finally:
        work_task.reset(t)
    assert not fake.typed
    _as("account")
    token = notes[0].split("#login=")[1].split()[0]
    assert client.post(f"/v1/site-login/{token}", json={"item_id": item}).json()["channel"] == "task"
    assert carried == [("task-7", "alice")] and fake.typed


def test_the_app_shows_the_form_in_the_chat(db, client, fake):  # noqa: F811
    from app.orchestrator.context import browser_request

    holder: dict = {}
    t = browser_request.set(holder)
    try:
        assert "secure login form for amazon.in" in tools.ask_person_for_login(_state(), BOTH)
    finally:
        browser_request.reset(t)
    assert holder["scope"] == "private" and holder["login"]["site"] == "amazon.in"
    assert client.post(f"/v1/site-login/{holder['login']['token']}", json={"login": LOGIN}).json()["channel"] == "app"


def test_every_chat_that_can_browse_has_the_tool_and_links_are_not_logged():
    from app.observability import _SECRET_PATH
    from app.orchestrator.context import channel

    for name in ("app", "whatsapp"):
        t = channel.set(name)
        try:
            for dept in (None, "account", "researcher", "admin"):
                assert "ask_person_for_login" in tools.tools_for(dept)
            assert "ask_person_for_login" not in tools.tools_for("hr")
        finally:
            channel.reset(t)
    assert "abc" not in _SECRET_PATH.sub(r"\1***", "GET /v1/site-login/abc HTTP/1.1")
