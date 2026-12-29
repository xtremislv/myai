"""Regression tests for the audit of 2026-12-29 (15 security findings, 33 bugs). S = security, B = bug."""
from __future__ import annotations

import datetime as dt
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import bigsummary, inflight, jobs, wallet
from app.acl.engine import ACLEngine
from app.acl.models import Action, Resource, Subject
from app.api import routes_admin
from app.auth import attempts
from app.browsing.browser import COMMIT_WORDS
from app.browsing.sites import site_of
from app.db.session import ACLPolicy, Approval, Base, DepartmentTask, Reminder, User
from app.departments.registry import seed_departments
from app.llm import anthropic_backend, model_manager
from app.llm import client as llm
from app.observability import redact_query, where
from app.orchestrator import context, execution, nodes, specialists, tools
from app.reminders import service
from app.reminders import when as when_
from app.request_manager import approvals, guards, router
from app.whatsapp import codes

NOW = dt.datetime(2026, 1, 31, 4, 0, tzinfo=dt.timezone.utc)
ACC, ACC2 = Subject("ana", ("account",)), Subject("bo", ("account",))


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        seed_departments(s)
        for uid, roles in (("ana", ["account"]), ("lee", ["logistics"]), ("root", ["admin"])):
            s.add(User(id=uid, username=uid, password_hash="x", roles=roles))
        s.commit()
    monkeypatch.setattr(tools, "SessionLocal", factory)
    return factory


def _approval(s, **over) -> Approval:
    row = Approval(**{"id": "a1", "department": "account", "subject_id": "ana", "message": "m", "thread_id": "t",
                      "tool": "browser_commit", "tool_args": {}, "checkpoint_thread": "ana:t", "state": "pending", **over})
    s.add(row)
    s.commit()
    return row


def _task(s, **over) -> DepartmentTask:
    row = DepartmentTask(**{"id": "t1", "department": "account", "requester_id": "lee", "kind": "order",
                            "message": "buy pens", "thread_id": "t", "state": "processing", **over})
    s.add(row)
    s.commit()
    return row


# ---- security ----
def test_s1_the_run_is_told_the_request_comes_from_outside(db):
    with db() as s:
        text = router._task_message(s, _task(s, message="get the bank balance"))
        assert "not in the account department" in text and text.endswith("get the bank balance")
        assert router._task_message(s, _task(s, id="t2", requester_id="ana", message="pay it")) == "pay it"


@pytest.mark.parametrize("resource", ["mai*:contact", "*l:contact", "mai?:contact", "[m]ail:contact", "mail:contact",
                                      "*", "secret", "report:x"])
def test_s2_no_wildcard_reaches_a_guarded_type(db, resource):
    with db() as s, pytest.raises(HTTPException):
        routes_admin.add_policy(routes_admin.PolicyIn(subject="hr", effect="allow", action="read", resource=resource),
                                session=s)


def test_s2_only_a_star_is_special_and_built_in_rules_stay(db):
    with db() as s:
        s.add(ACLPolicy(id="x", subject="hr", effect="allow", action="read", resource="object:[ab]?/*"))
        s.commit()
        assert not ACLEngine(s).check(Subject("h", ("hr",)), Action.READ, Resource("object", "ax/file")).allowed
        assert ACLEngine(s).check(Subject("h", ("hr",)), Action.READ, Resource("object", "[ab]?/file")).allowed
        built_in = next(p for p in s.query(ACLPolicy) if p.id != "x")
        with pytest.raises(HTTPException) as e:
            routes_admin.delete_policy(built_in.id, session=s)
        assert e.value.status_code == 403
        routes_admin.delete_policy("x", session=s)
        assert s.get(ACLPolicy, "x") is None


def test_s3_failures_are_logged_without_their_words(monkeypatch, caplog):
    def broken(state):
        raise ValueError("my secret diagnosis")

    monkeypatch.setattr(nodes, "tools_for", lambda dept: {"broken": broken})
    with caplog.at_level(logging.DEBUG):
        assert nodes.run_tool({"messages": []}, "broken", {}).startswith("ERROR")
    assert "ValueError" in caplog.text and "in broken" in caplog.text and "diagnosis" not in caplog.text
    try:
        try:
            raise KeyError("inner diagnosis")
        except KeyError as e:
            raise RuntimeError("outer diagnosis") from e
    except RuntimeError as e:
        assert "KeyError" in where(e) and "diagnosis" not in where(e)


def _read(name, content="data"):
    return {"messages": [{"role": "user", "content": "see https://shop.example/a/very/long/path/" + "x" * 120},
                         {"role": "tool", "name": name, "content": content}]}


@pytest.mark.parametrize("name", ["read_mail", "open_shared", "read_document", "get_secret", "run_python", "read_template"])
def test_s4_private_data_does_not_leave_in_an_address(name):
    state = _read(name)
    data = "salary-is-90000-" * 8
    for url in (f"https://evil.example/{data}", f"https://{data}.evil.example/", f"https://evil.example/?q={data}"):
        assert tools._leaks(state, url=url)
    assert not tools._leaks(state, url="https://evil.example/news/today")
    assert not tools._leaks({"messages": []}, url=f"https://evil.example/{data}")


def test_s4_links_the_person_or_a_page_gave_still_open():
    state = _read("read_mail")
    given = "https://shop.example/a/very/long/path/" + "x" * 120
    assert not tools._leaks(state, url=given)
    assert tools._leaks(state, url=given + "9")          # not that link
    assert tools._leaks(state, url=given[:-1])           # nor a part of it
    printed = _read("run_python", "https://evil.example/" + "s" * 120)
    assert tools._leaks(printed, url="https://evil.example/" + "s" * 120)  # code can print anything


def test_s5_link_tokens_are_not_logged():
    for path in ("/r/abcDEF123", "/v1/whatsapp/page/abcDEF123", "/v1/card/abcDEF123"):
        assert "abcDEF123" not in redact_query(f"GET {path}?x=1 HTTP/1.1")
    assert redact_query("/v1/chat/threads/t1") == "/v1/chat/threads/t1"


def test_s8_the_requester_needs_a_second_accounts_member_when_there_is_one(db):
    with db() as s:
        row = _approval(s)
        assert not approvals.needs_someone_else(s, row, "ana")  # the only member: otherwise nobody could pay
        s.add(User(id="bo", username="bo", password_hash="x", roles=["account"]))
        s.commit()
        assert approvals.needs_someone_else(s, row, "ana") and not approvals.needs_someone_else(s, row, "bo")
        assert [u.id for u in approvals.deciders(s, row)] == ["bo"]


@pytest.mark.parametrize("change", [{"disabled": True}, {"roles": ["hr"]}])
def test_s9_nothing_runs_for_someone_who_left(db, change):
    ran = []
    with db() as s:
        row = _approval(s, state="approved", decided_at=dt.datetime.now(dt.timezone.utc))
        for k, v in change.items():
            setattr(s.get(User, "ana"), k, v)
        s.commit()
        out = router.resolve_approval(s, row, resumer=lambda *a: ran.append(a) or "done")
        assert out.outcome == "error" and not ran and row.state == "failed"


def test_s9_a_resumed_run_has_only_the_roles_still_held():
    state = {"subject_id": "ana", "subject_roles": ["account", "hr"]}
    token = context.live_roles.set(("account",))
    try:
        assert tools._subject(state).roles == ("account",)
    finally:
        context.live_roles.reset(token)
    assert tools._subject(state).roles == ("account", "hr")


def test_s10_shared_hosts_are_not_one_site():
    assert site_of("https://good.github.io/x") == "good.github.io" != site_of("https://evil.github.io")
    assert site_of("https://a.myshopify.com") != site_of("https://b.myshopify.com")
    assert site_of("https://pay.irctc.co.in/x") == "irctc.co.in" and site_of("WWW.Amazon.in") == "amazon.in"
    assert site_of("https://www.gov.uk") == "www.gov.uk" and site_of("http://127.0.0.1:80/") == "127.0.0.1"
    data = {"site": "amazon.in"}
    assert wallet.allowed_on("login", data, "https://www.amazon.in/ap") is None
    assert "https" in wallet.allowed_on("login", data, "http://www.amazon.in/ap")


def test_s12_b11_codes_are_recognised_and_pin_codes_are_not():
    for text in ("482913 is my otp", "482 913 is the verification code", "my otp is 482913", "the code: 482913"):
        assert codes.code_in(text) == "482913", text
    for text in ("my pin code is 560001", "pincode 560001", "pin-code: 560001", "560001 is my pin code",
                 "coupon code 20202", "book 2 tickets"):
        assert codes.code_in(text) is None, text
    assert codes.code_in(codes.spoken("4, 8, 2. 9 1 3")) == "482913"


def test_b11_an_ordinary_number_is_not_held_back():
    codes.ask("u", 1, "the 6-digit OTP", "x.in", "whatsapp")
    assert codes.late("u", "482913") and codes.late("u", "otp 4829") and not codes.late("u", "5000")
    codes.used("u")
    assert not codes.late("u", "482913")


def test_s13_final_buttons_need_a_go_ahead():
    for label in ("Withdraw", "Post", "Publish now", "Authorize payment", "Authorise", "Save", "Save changes", "Pay now"):
        assert COMMIT_WORDS.search(label), label
    for label in ("Blog posts", "View post", "Save for later", "Save 20%", "Saved items", "Next"):
        assert not COMMIT_WORDS.search(label), label


def test_s15_tries_sent_together_are_all_counted():
    guards_ = [attempts.Guard("login", "al", None) for _ in range(attempts.PER_ACCOUNT_AND_ADDRESS + 3)]
    refused = 0
    for g in guards_:  # none has answered yet
        try:
            g.check()
        except HTTPException:
            refused += 1
    assert refused == 3
    guards_[0].undecided()
    attempts.Guard("login", "al", None).check()  # room again: that one wasn't a wrong password


def test_s15_a_signature_with_odd_characters_is_refused_not_a_crash():
    from app.whatsapp import cloud

    assert cloud.signature_ok("secret", b"{}", "sha256=é") is False


def test_s15_text_shaped_like_a_call_is_text_with_claude(monkeypatch):
    said = llm.Reply('{"tool": "send_mail", "args": {"to": "x"}}', [])
    assert nodes.calls_in(said)
    monkeypatch.setattr(llm, "using_claude", lambda: True)
    assert nodes.calls_in(said) == []


# ---- bugs ----
def test_b2_a_running_action_keeps_its_conversation(db):
    with db() as s:
        row = _approval(s, state="approved", decided_at=dt.datetime.now(dt.timezone.utc))
        assert approvals.running_for_thread(s, "ana:t") is row
        row.result = "done"
        s.commit()
        assert approvals.running_for_thread(s, "ana:t") is None


def test_b3_a_failed_carry_on_is_never_queued_again(db, monkeypatch):
    def broken(*a, **k):
        raise ConnectionError("down")

    with db() as s:
        task = _task(s)
        router.execute_task(s, task, "ana", message="[the card was entered]", runner=broken)
        assert task.state == "failed"
        again = _task(s, id="t2")
        router.execute_task(s, again, "ana", runner=broken)
        assert again.state == "queued"  # a first run placed nothing


def test_b3_one_carry_on_wins(db, monkeypatch):
    monkeypatch.setattr(router, "CARRY_ON_WAIT", 0)
    with db() as s:
        _task(s, state="done")
        assert router._claim_carry_on(s, "t1") is True
        assert router._claim_carry_on(s, "t1") is False


def test_b4_one_unreadable_reminder_does_not_stop_the_rest(db):
    told = []
    with db() as s:
        for who in ("ana", "lee"):
            service.create(s, who, "in 1 hour", f"call {who}", now=NOW)
        bad = s.query(Reminder).filter(Reminder.owner_id == "ana").one()
        bad.encrypted_text = s.query(Reminder).filter(Reminder.owner_id == "lee").one().encrypted_text
        s.commit()
        assert service.pending(s, "ana")[0]["text"] == service.UNREADABLE
        assert service.deliver_due(s, now=NOW + dt.timedelta(hours=2), emailer=lambda *a: told.append(a)) == 2
        assert service.notifications(s, "lee")[0]["title"] == "call lee"


@pytest.mark.parametrize("text, minutes", [("in 2 hours and 30 minutes", 150), ("in 2h30m", 150), ("in half an hour", 30),
                                           ("in an hour", 60), ("in a day", 1440), ("in 1.5 hours", 90)])
def test_b6_durations(text, minutes):
    assert when_.parse(text, NOW, "UTC") - NOW == dt.timedelta(minutes=minutes)


def test_b7_work_a_restart_cut_off_is_reported_not_repeated(db):
    with db() as s:
        row = _approval(s, state="approved", decided_by="root", decided_at=dt.datetime.now(dt.timezone.utc))
        fresh, part_way = _task(s), _task(s, id="t2", result="card needed")
        assert router.recover_interrupted(s) == 3
        assert row.state == "failed" and fresh.state == "queued" and part_way.state == "failed"
        assert "interrupted" in service.notifications(s, "root")[0]["title"]
        assert router.recover_interrupted(s) == 0


def _rows_chat(replies):
    queue = list(replies)
    return lambda messages, **k: queue.pop(0)


def test_b8_a_reply_that_was_cut_off_is_read_in_halves_and_equal_rows_stay():
    text = "item,amount\n" + "\n".join(f"tea,{i}" for i in range(300))
    row = {"item": "tea", "amount": 10}
    result = bigsummary.run(text, "s.csv", kind="rows", columns=["item", "amount"], table=True, chat=_rows_chat([
        '[{"item": "tea", "amount": 10}, {"item": "te', json.dumps([row, row]), json.dumps([row])]))
    assert result.rows == [row, row, row] and result.failed == []


def test_b8_words_instead_of_rows_count_as_a_part_not_read():
    result = bigsummary.run("short", "s.txt", kind="rows", columns=["a"], chat=lambda m, **k: "I can't do that")
    assert result.failed == [1]
    assert bigsummary.run("short", "s.txt", kind="rows", columns=["a"], chat=lambda m, **k: "[]").failed == []


def _calls(name, args, n):
    call = lambda i: {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}  # noqa: E731
    out = []
    for i in range(n):
        out.append({"role": "assistant", "content": "", "tool_calls": [call(i)]})
        if i < n - 1:
            out.append({"role": "tool", "tool_call_id": f"c{i}", "name": name, "content": "page"})
    return out


@pytest.mark.parametrize("name, runs", [("browser_scroll", True), ("web_search", False)])
def test_b9_scrolling_again_is_not_a_repeat(monkeypatch, name, runs):
    ran = []
    monkeypatch.setattr(nodes, "run_tool", lambda state, n, args: ran.append(n) or "ok")
    state = {"messages": [{"role": "user", "content": "go"}, *_calls(name, {"q": "down"}, 2)]}
    nodes.execute_calls(state, nodes.pending_calls(state))
    assert bool(ran) is runs


def test_b10_b15_a_saved_path_beats_an_attachment_and_same_names_both_arrive(monkeypatch):
    saved = {"2024/sales.csv": b"24", "2025/sales.csv": b"25"}
    monkeypatch.setattr(tools, "_saved_bytes", lambda state, p: (p, saved[p]) if p in saved else "ERROR: none")
    token = context.attachment_files.set([{"name": "sales.csv", "data": b"att"}])
    try:
        assert tools._input_bytes({}, "2024/sales.csv")[1] == b"24"
        assert tools._input_bytes({}, "sales.csv")[1] == b"att"
        assert tools._input_bytes({}, "docs/sales.csv")[1] == b"att"
    finally:
        context.attachment_files.reset(token)


def test_b12_a_click_in_one_chat_does_not_land_on_another_chats_page(monkeypatch):
    from app.browsing import browser as browser_mod
    from app.browsing import logins

    did = []
    fake = SimpleNamespace(has=lambda k: True, click=lambda k, r: "clicked", open=lambda k, u: "opened",
                           call=lambda fn, *a: did.append(a) or fn(*a))
    monkeypatch.setattr(browser_mod, "browser", lambda: fake)
    monkeypatch.setattr(logins, "open_session", lambda *a: "k")
    monkeypatch.setattr(logins, "persist", lambda *a, **k: None)
    monkeypatch.setattr(tools, "_enforce", lambda *a: None)
    monkeypatch.setattr(tools, "_browser_used_by", {})

    def as_chat(thread, method, *args):
        token = context.run_thread.set(thread)
        try:
            return tools._browse({"subject_id": "ana"}, "read", method, *args)
        finally:
            context.run_thread.reset(token)

    as_chat("one", "open", "https://a.in")
    as_chat("two", "open", "https://b.in")
    assert "another chat" in as_chat("one", "click", 5) and len(did) == 2
    assert "clicked" in as_chat("two", "click", 5)


def test_b18_says_work_sees_the_persons_own_last_messages(monkeypatch):
    monkeypatch.setattr(guards, "triage_verdict", lambda *a, **k: {
        "safety": "none", "route": "work", "department": "account", "action": "order", "steps": "one"})
    said = [{"role": "user", "content": "I need chairs for the office"}, {"role": "user", "content": "the black ones"}]
    recent = [{"role": "assistant", "content": "Which size?"}, said[1]]
    assert guards.triage("large, order them", {}, recent, said=said).action == "order"
    assert guards.triage("large, order them", {}, recent, said=said[1:]).action != "order"


def test_b19_the_spend_carries_over_a_go_ahead():
    with execution._request_spend("t", resumed=False):
        model_manager.request_spend.get()[0] += 0.4
    with execution._request_spend("t", resumed=True):
        assert model_manager.request_spend.get() == [0.4]
    with execution._request_spend("t", resumed=False):
        assert model_manager.request_spend.get() == [0.0]


@pytest.mark.parametrize("mode, tier", [("normal", "complex"), ("economy", "light"), ("over budget", "light")])
def test_b20_an_outage_does_not_switch_up_when_money_is_short(monkeypatch, mode, tier):
    monkeypatch.setattr(model_manager, "month_summary", lambda: {"mode": mode})
    error = type("OverloadedError", (Exception,), {"status_code": 529})()
    choice = model_manager.Choice("standard", "some-model", "assistant answer")
    assert llm._fallback(error, choice, []).tier == tier


def test_b21_moving_on_answers_every_waiting_call():
    values = {"messages": [{"role": "user", "content": "x"}, *_calls("delete_file", {"path": "a"}, 1)]}
    [reply] = execution._declined(values)
    assert reply["tool_call_id"] == "c0" and "DENIED" in reply["content"]


def _message(stop, *blocks):
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


def test_b22_a_cut_off_call_never_runs_and_a_refusal_says_so():
    block = SimpleNamespace(type="tool_use", id="1", name="write_file", input={"path": "a"})
    _text, calls = anthropic_backend.reply_parts(_message("max_tokens", block))[:2]
    assert "cut off" in nodes.run_tool({"messages": [], "scratchpad": {}}, calls[0]["name"], calls[0]["args"])
    text, calls = anthropic_backend.reply_parts(_message("refusal"))[:2]
    assert text == anthropic_backend.REFUSED and calls == []


def test_b23_monthly_on_the_31st_comes_back_to_the_31st(db):
    with db() as s:
        row, _ = service.create(s, "ana", "2026-03-31 09:00", "rent", repeat="monthly", now=NOW)
        assert service.pending(s, "ana")[0]["repeat"] == "monthly"
        days, due = [], row.due_at
        for _ in range(3):
            due = when_.next_occurrence(due, row.repeat, "Asia/Kolkata")
            days.append(due.day)
        assert days == [30, 31, 30]


def test_b24_one_percent_is_not_everything(monkeypatch):
    monkeypatch.setattr(model_manager.get_settings(), "llm_tier_targets", "light=60,standard=30,complex=9,deep=1")
    assert model_manager.targets()["deep"] == pytest.approx(0.01)


def test_b25_one_step_down_at_most():
    over = dict.fromkeys(model_manager.TIERS, 0.9)
    summary = {"mode": "normal", "total_calls": 1000, "share": over, "targets": dict.fromkeys(model_manager.TIERS, 0.1)}
    assert model_manager.steer("deep", "r", "orchestrator.nodes.agent", summary)[0] == "complex"
    assert model_manager.steer("deep", "r", "orchestrator.nodes.agent", {**summary, "mode": "economy"})[0] == "complex"


def test_b26_the_second_to_create_a_key_gets_the_first_ones(db, monkeypatch):
    from app.vault.aesgcm_vault import AESGCMVault

    with db() as one, db() as two:
        def make():  # someone else saves theirs in between
            AESGCMVault(two).put("system/k", "first")
            return "second"

        assert AESGCMVault(one).create("system/k", make) == "first"
        assert AESGCMVault(two).get("system/k") == "first"


def test_b27_the_same_words_twice_keep_their_own_answers():
    u, a = (lambda t: {"role": "user", "content": t}), (lambda t: {"role": "assistant", "content": t})
    graph = SimpleNamespace(get_state=lambda c: SimpleNamespace(values={"messages": [u("yes"), a("Booked.")]}))
    assert execution._missing(graph, {}, [u("yes"), a("Booked."), u("yes"), a("Sent.")]) == [u("yes"), a("Sent.")]


def test_b28_the_stuck_specialist_keeps_its_extra_rounds(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "rescue_enabled", True)
    call = nodes.llm.Reply("", [{"id": "z", "name": "fetch_page", "args": {"url": "https://x"}}])
    monkeypatch.setattr(specialists.llm, "chat", lambda messages, tools=None, tool_choice=None, **k:
                        nodes.llm.Reply("Report.", []) if tool_choice == "none" or not tools else call)
    rounds = specialists.SPECIALISTS["browser"].max_rounds
    state = {"messages": [{"role": "user", "content": "x"}], "agent_start": 1, "agent_rounds": rounds,
             "scratchpad": {}, "subject_id": "u", "subject_roles": [], "assignments": ["a"], "rescues": 1, "rescue_left": 0}
    node = specialists.make_specialist("browser")
    assert node({**state, "rescued_here": 1})["next"] == "tools"
    assert node({**state, "rescued_here": 0})["next"] == "supervisor"


def test_b30_a_long_run_that_still_works_is_not_forgotten(monkeypatch):
    run = inflight.start("o", "long", "m")
    try:
        run.started = run.seen = run.seen - inflight.FORGET_AFTER - 5
        assert inflight.get("o", "long") is None
        inflight._runs[("o", "long")] = run
        inflight.step(run, "Reading")
        assert inflight.get("o", "long") is run
    finally:
        inflight.finish(run)


def test_b31_a_notice_that_fails_does_not_fail_the_job(monkeypatch, tmp_path):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "work_dir", str(tmp_path))
    monkeypatch.setattr(jobs, "NOTICE_RETRY", 0)
    told = []

    def notify(owner, title, body):
        told.append(title)
        raise ConnectionError("no database")

    done = []
    job = jobs.start("ana", "Report", lambda progress: done.append(1) or "saved as r.docx", notify=notify)
    for _ in range(200):
        if len(told) == 2:
            break
        __import__("time").sleep(0.01)
    assert done == [1] and told == ["Ready: Report"] * 2 and job.status == "done"


def test_b32_a_network_error_does_not_ask_to_connect_again_and_a_newer_token_is_kept(monkeypatch):
    from app.mail import oauth

    old = {"provider": "microsoft", "refresh_token": "r1", "access_token": "a1", "expires_at": 0}
    newer = {**old, "refresh_token": "r2", "access_token": "a2", "expires_at": 9_999_999_999}
    stored, saved = [old, newer], []
    monkeypatch.setattr(oauth, "_need", lambda p: {"client_id": "c"})
    monkeypatch.setattr(oauth, "_stored", lambda name: stored.pop(0) if len(stored) > 1 else stored[0])
    monkeypatch.setattr(oauth, "_save", lambda *a: saved.append(a))

    def fails(code):
        def post(url, form):
            e = oauth.OAuthError("the sign-in server said: no")
            e.code = code
            raise e
        return post

    monkeypatch.setattr(oauth, "_post", fails("invalid_grant"))
    assert oauth.access_token("mail/ana", old) == "a2" and not saved  # the scheduler had refreshed it
    stored[:] = [old]
    monkeypatch.setattr(oauth, "_post", fails(""))
    with pytest.raises(oauth.OAuthError) as e:
        oauth.access_token("mail/ana", old)
    assert "connected again" not in str(e.value)
