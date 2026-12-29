"""Streaming replies, GPU concurrency limits, and tool arguments in prompts."""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.security import issue_token
from app.db.session import Base, ChatThread, Department, get_session
from app.departments.registry import seed_departments
from app.llm import client as llm
from app.main import app
from app.orchestrator import execution, tools
from app.request_manager import concurrency, guards, quota, router
from app.request_manager.concurrency import ConcurrencyLimiter, InMemorySlots, RedisSlots
from app.request_manager.router import RMRequest, handle_request

KEY = os.urandom(32)
ALICE = {"authorization": f"Bearer {issue_token('alice', 'alice', ['logistics'], chat_key=KEY)}"}
WORDS = ["Hello", " there", ", friend"]


def _chunk(text=None, usage=None):
    choices = [SimpleNamespace(delta=SimpleNamespace(content=text))] if text is not None else []
    return SimpleNamespace(choices=choices, usage=usage)


class FakeModel:
    """Stands in for vLLM below llm.chat, so the real client code runs."""

    def __init__(self):
        self.calls = []
        self.fail = False

    def create(self, **params):
        self.calls.append(params)
        if self.fail:
            raise ConnectionError("vLLM is down: SECRET PROMPT TEXT")
        if params.get("stream"):
            return iter(
                [_chunk(w) for w in WORDS]
                + [_chunk(usage=SimpleNamespace(prompt_tokens=3, completion_tokens=3))]
            )
        message = SimpleNamespace(content="".join(WORDS))
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=message)])


@pytest.fixture
def api(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as s:
        seed_departments(s)

    def _get_session():
        with Session() as s:
            yield s

    saver = MemorySaver()
    plain = saver.serde

    @contextmanager
    def _cm(mode, serde=None):
        saver.serde = serde or plain
        builder = execution.builder(mode)
        yield builder.compile(checkpointer=saver)

    monkeypatch.setattr(execution, "_graph_cm", _cm)
    limiter = quota.InMemoryQuota()
    monkeypatch.setattr(router, "default_quota", lambda: limiter)
    model = FakeModel()
    monkeypatch.setattr(llm, "_client", SimpleNamespace(chat=SimpleNamespace(completions=model)))
    app.dependency_overrides[get_session] = _get_session
    yield SimpleNamespace(client=TestClient(app), Session=Session, model=model)
    app.dependency_overrides.clear()


def _events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in response.text.split("\n\n") if line.startswith("data: ")]
    assert events[0]["type"] == "run" and events[0]["id"], "every stream names its run first"
    return events[1:]


def _stream(api, message="hello", thread="t", **extra):
    return api.client.post(
        "/v1/chat/stream", headers=ALICE, json={"message": message, "thread_id": thread, **extra}
    )


def _work_stream(api, message="hello"):
    """A message sorted as work, then "Send as work": the second request's stream."""
    asked = _events(_stream(api, message))[-1]["confirm"]
    assert asked["tool"] == "sort_message"
    return _stream(api, "", sort_as="work", question=asked["question"])


def _sorted_as(monkeypatch, **verdict):
    monkeypatch.setattr(
        guards, "triage_verdict",
        lambda *a: {"safety": "none", "route": "private", "action": "none", "steps": "one", **verdict},
    )


# ---- streaming ----
def test_private_reply_streams_word_by_word_then_finishes(api):
    events = _events(_stream(api))
    assert [e["text"] for e in events if e["type"] == "delta"] == WORDS
    done = events[-1]
    assert done["type"] == "done"
    assert (done["reply"], done["route"], done["outcome"]) == ("Hello there, friend", "private", "ok")


def test_streamed_reply_is_saved_and_listed(api):
    _events(_stream(api, "REMEMBER ME"))
    history = api.client.get("/v1/chat/threads/t/messages", headers=ALICE).json()
    assert [m["content"] for m in history] == ["REMEMBER ME", "Hello there, friend"]
    assert api.client.get("/v1/chat/threads", headers=ALICE).json()[0]["thread_id"] == "t"


def test_stream_uses_the_same_encryption_as_plain_chat(api):
    _events(_stream(api, "SENSITIVE TITLE"))
    with api.Session() as s:
        [row] = s.query(ChatThread).all()
    assert "SENSITIVE" not in row.encrypted_title


def test_agents_mode_streams_only_the_final_answer(api, monkeypatch):
    _sorted_as(monkeypatch, steps="many")
    events = _events(_stream(api))
    assert events[-1]["mode"] == "agents"
    streamed = [call for call in api.model.calls if call.get("stream")]
    assert len(streamed) == 1 and "answering the person" in streamed[0]["messages"][0]["content"]
    assert [e["text"] for e in events if e["type"] == "delta"] == WORDS


def test_work_arrives_whole_with_its_department(api, monkeypatch):
    _sorted_as(monkeypatch, route="work", department="logistics")
    events = _events(_work_stream(api))
    assert [e["type"] for e in events] == ["step", "done"]
    assert events[0]["text"] == "Passing this to Logistics"
    assert (events[-1]["route"], events[-1]["department"]) == ("work", "logistics")
    assert not any(call.get("stream") for call in api.model.calls), "tool calls must never reach the user"


def test_flagged_message_streams_nothing_and_is_not_kept(api, monkeypatch):
    _sorted_as(monkeypatch, safety="illegal")
    events = _events(_stream(api, "BAD"))
    assert [e["type"] for e in events] == ["done"] and events[0]["outcome"] == "flagged_nsfw"
    assert api.model.calls == []
    assert api.client.get("/v1/chat/threads/t/messages", headers=ALICE).json() == []


def test_failure_gives_a_plain_error_without_details_or_logged_content(api, caplog):
    api.model.fail = True
    with caplog.at_level("DEBUG"):
        events = _events(_stream(api, "MY PRIVATE MESSAGE"))
    assert events[-1]["type"] == "error"
    assert "SECRET" not in events[-1]["detail"]
    assert "MY PRIVATE MESSAGE" not in caplog.text and "SECRET PROMPT TEXT" not in caplog.text


def test_stream_needs_a_chat_key(api):
    token = issue_token("nokey", "nokey", [])
    response = api.client.post(
        "/v1/chat/stream", headers={"authorization": f"Bearer {token}"}, json={"message": "x", "thread_id": "t"}
    )
    assert response.status_code == 403


def test_plain_chat_endpoint_still_works_without_streaming(api):
    body = api.client.post("/v1/chat", headers=ALICE, json={"message": "hi", "thread_id": "t"}).json()
    assert body["reply"] == "Hello there, friend"
    assert not any(call.get("stream") for call in api.model.calls)


def test_streaming_records_token_usage(api):
    before = llm.llm_tokens_total.labels(model=llm._settings.llm_model, kind="prompt")._value.get()
    _events(_stream(api))
    after = llm.llm_tokens_total.labels(model=llm._settings.llm_model, kind="prompt")._value.get()
    assert after == before + 3


# ---- private chat limits ----
def test_one_person_cannot_take_every_slot(api, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "private_max_per_user", 0)
    response = api.client.post("/v1/chat", headers=ALICE, json={"message": "hi", "thread_id": "t"})
    assert response.status_code == 429 and "busy" in response.json()["detail"]
    assert _events(_stream(api))[-1]["type"] == "error"
    assert api.model.calls == []


def test_shared_pool_limit_applies_too(api, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "private_max_total", 0)
    assert api.client.post("/v1/chat", headers=ALICE, json={"message": "hi", "thread_id": "t"}).status_code == 429


def test_slots_are_given_back_after_a_reply(api, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "private_max_per_user", 1)
    for _ in range(3):
        assert _events(_stream(api))[-1]["type"] == "done"


# ---- department limits ----
def test_department_over_its_limit_is_turned_away_without_running(api):
    with api.Session() as s:
        s.get(Department, "logistics").max_concurrency = 1
        s.commit()
        limiter = ConcurrencyLimiter(InMemorySlots())
        ran = []

        with limiter.slot("dept:logistics", 1):  # someone else is running
            result = handle_request(
                s, SimpleNamespace(id="lee", roles=("logistics",)), RMRequest("work", "t"),
                quota=quota.InMemoryQuota(), concurrency=limiter, runner=lambda *a: ran.append(1),
            )

        assert result.outcome == "denied_busy" and ran == []


def test_slot_is_free_again_even_if_the_run_fails(api):
    limiter = ConcurrencyLimiter(InMemorySlots())

    def _boom(*a):
        raise RuntimeError("failed with detail")

    with api.Session() as s:
        s.get(Department, "logistics").max_concurrency = 1
        s.commit()
        subject = SimpleNamespace(id="lee", roles=("logistics",))
        for _ in range(2):
            result = handle_request(
                s, subject, RMRequest("work", "t"), quota=quota.InMemoryQuota(), concurrency=limiter, runner=_boom
            )
            assert result.outcome == "error"
            assert "detail" not in result.reason


def test_busy_department_returns_429_on_the_api(api, monkeypatch):
    class Full:
        @contextmanager
        def slot(self, key, limit):
            yield False

    monkeypatch.setattr(concurrency, "default_concurrency", lambda: Full())
    response = api.client.post("/v1/request", headers=ALICE, json={"message": "work", "thread_id": "t"})
    assert response.status_code == 429


def test_busy_department_is_explained_in_the_chat(api, monkeypatch):
    class Full:
        @contextmanager
        def slot(self, key, limit):
            yield False

    monkeypatch.setattr(concurrency, "default_concurrency", lambda: Full())
    _sorted_as(monkeypatch, route="work", department="logistics")
    done = _events(_work_stream(api))[-1]
    assert done["outcome"] == "denied_busy" and "Logistics is busy" in done["reply"]


# ---- the limiter itself ----
class FakeRedis:
    """What RedisSlots' two scripts do, in Python (the scripts themselves run in test_slots_on_a_real_redis)."""

    def __init__(self):
        self.values, self.now = {}, 1000

    def eval(self, script, _keys, name, *args):
        held = self.values.setdefault(name, {})
        for holder in [h for h, until in held.items() if until <= self.now]:
            del held[holder]
        if script is concurrency._ACQUIRE:
            limit, seconds, holder = args
            if len(held) >= limit:
                return 0
        else:
            seconds, holder = args
        held[holder] = self.now + seconds
        return 1

    def zrem(self, name, holder):
        self.values.get(name, {}).pop(holder, None)


@pytest.mark.parametrize("make", [InMemorySlots, lambda: RedisSlots(FakeRedis())])
def test_limit_is_enforced_and_released(make):
    limiter = ConcurrencyLimiter(make())
    with limiter.slot("k", 1) as first:
        assert first
        with limiter.slot("k", 1) as second:
            assert not second
    with limiter.slot("k", 1) as again:
        assert again


def test_refused_slot_does_not_use_up_capacity():
    redis = FakeRedis()
    limiter = ConcurrencyLimiter(RedisSlots(redis))
    with limiter.slot("k", 1):
        for _ in range(5):
            with limiter.slot("k", 1) as free:
                assert not free
    assert not any(redis.values.values())


def test_a_crashed_holder_expires_and_a_long_run_keeps_its_place():
    redis = FakeRedis()
    slots = RedisSlots(redis)
    assert slots.acquire("k", 1, "long run")
    redis.now += concurrency.SLOT_TTL_SECONDS - 1
    slots.renew("k", "long run")
    redis.now += concurrency.SLOT_TTL_SECONDS - 1
    assert not slots.acquire("k", 1, "other")  # still held: it was renewed
    redis.now += 2
    assert slots.acquire("k", 1, "other")      # the holder is gone: not renewed
    slots.release("k", "long run")             # a late release doesn't take the other's place away
    assert not slots.acquire("k", 1, "third")


def test_slots_on_a_real_redis():
    """The Lua scripts, on a throwaway Redis: skipped without REDIS_TEST_URL."""
    import os

    url = os.environ.get("REDIS_TEST_URL")
    if not url:
        pytest.skip("needs REDIS_TEST_URL")
    import redis

    slots = RedisSlots(redis.Redis.from_url(url))
    assert slots.acquire("t", 2, "a") and slots.acquire("t", 2, "b") and not slots.acquire("t", 2, "c")
    slots.renew("t", "a")
    slots.release("t", "b")
    assert slots.acquire("t", 2, "c")
    slots.release("t", "a")
    slots.release("t", "c")


class DownRedis:
    def acquire(self, key, limit, holder):
        raise ConnectionError("redis is down")

    def release(self, key, holder):
        raise AssertionError("must release to the backend that gave the slot")


def test_redis_outage_still_limits():
    limiter = ConcurrencyLimiter(DownRedis(), InMemorySlots())
    with limiter.slot("k", 1) as first:
        assert first
        with limiter.slot("k", 1) as second:
            assert not second


def test_redis_going_down_mid_run_does_not_break_the_request():
    class Dies(RedisSlots):
        def release(self, key, holder):
            raise ConnectionError("redis went down")

    with ConcurrencyLimiter(Dies(FakeRedis())).slot("k", 1) as free:
        assert free


def test_in_memory_limit_holds_under_threads():
    slots = InMemorySlots()
    wins = []
    barrier = threading.Barrier(8)

    def _try():
        barrier.wait()
        if slots.acquire("k", 3, threading.current_thread().name):
            wins.append(1)

    workers = [threading.Thread(target=_try) for _ in range(8)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert len(wins) == 3


# ---- tool arguments ----
def test_signatures_show_arguments_and_which_are_optional():
    signatures = tools.tool_signatures("logistics")
    assert "track_shipment(shipment_id)" in signatures
    assert "inventory_lookup(sku?)" in signatures
    assert "send_notification(to, text)" in signatures


def test_signatures_never_expose_the_internal_state_argument():
    for department in ("account", "hr", "logistics", "researcher", "superuser", "admin"):
        assert not any("state" in s for s in tools.tool_signatures(department))


def test_tools_reach_the_model_as_native_schemas_with_their_arguments():
    """Arguments travel as JSON Schema in the request's tools, not in prompt text."""
    from app.orchestrator.tools import tool_schemas

    pay = {t["function"]["name"]: t["function"] for t in tool_schemas("account")}["initiate_payment"]
    params = pay["parameters"]
    assert params["required"] == ["payee", "amount"]
    assert params["properties"]["amount"]["type"] == "number"
    assert set(params["properties"]) == {"payee", "amount", "currency", "reference"}
    assert pay["description"]


def test_department_tool_schemas_match_the_allow_list():
    from app.orchestrator.tools import tool_schemas, tools_for

    names = [t["function"]["name"] for t in tool_schemas("researcher")]
    assert names == list(tools_for("researcher")) and "read_document" in names
    private = [t["function"]["name"] for t in tool_schemas(None)]  # private chat: no company data
    assert "web_search" in private and "read_document" not in private and "balance_lookup" not in private


def test_steps_reach_the_reader_while_the_work_is_still_running(api, monkeypatch):
    """Each step is sent as it happens, not gathered up until the work is done."""
    import threading

    from app.api import routes_chat
    from app.orchestrator.progress import step

    release = threading.Event()
    seen_before_release = []

    def slow_work(session, subject, req, **kwargs):
        step("Checking inventory for laptop")
        assert release.wait(5), "the reader never saw the first step"
        return router.RMResult("ok", department="logistics", reply="42 laptops")

    monkeypatch.setattr(routes_chat, "handle_request", slow_work)
    _sorted_as(monkeypatch, route="work", department="logistics")
    asked = _events(_stream(api, "stock?"))[-1]["confirm"]
    with api.client.stream("POST", "/v1/chat/stream", headers=ALICE, json={
            "message": "", "thread_id": "t", "sort_as": "work", "question": asked["question"]}) as r:
        lines = r.iter_lines()
        for line in lines:
            if line.startswith("data: ") and "Checking inventory" in line:
                seen_before_release.append(line)
                release.set()
                break
        rest = [json.loads(x[6:]) for x in lines if x.startswith("data: ")]
    assert seen_before_release
    assert rest[-1]["type"] == "done" and rest[-1]["reply"] == "42 laptops"


# ---- leaving the chat must not stop the request (2026-11-05) ----
def test_a_private_reply_finishes_and_is_saved_when_the_reader_leaves_mid_reply(api, monkeypatch):
    """The reader goes away during sorting ("Thinking..."): the reply must still be made and saved,
    and the chat must be listed with the request shown as running meanwhile."""
    import threading
    import time

    from app import inflight
    from app.api import routes_chat

    release = threading.Event()
    real = routes_chat.execution.run

    def slow_reply(*a, **k):
        assert release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(routes_chat.execution, "run", slow_reply)
    _sorted_as(monkeypatch)
    from app.acl.models import Subject

    with api.Session() as session:  # the response is made but never read: the reader has gone
        routes_chat.chat_stream(routes_chat.ChatIn(message="LEFT EARLY", thread_id="gone"),
                                Subject(id="alice", roles=["logistics"]), KEY, session)
    for _ in range(100):
        if api.client.get("/v1/chat/threads/gone/running", headers=ALICE).json():
            break
        time.sleep(0.02)
    running = api.client.get("/v1/chat/threads/gone/running", headers=ALICE).json()
    assert running["message"] == "LEFT EARLY"
    assert "gone" in api.client.get("/v1/chat/running", headers=ALICE).json()
    release.set()
    for _ in range(100):
        history = api.client.get("/v1/chat/threads/gone/messages", headers=ALICE).json()
        if len(history) == 2:
            break
        time.sleep(0.05)
    assert [m["content"] for m in history] == ["LEFT EARLY", "Hello there, friend"]
    assert api.client.get("/v1/chat/threads/gone/running", headers=ALICE).json() is None
    assert any(t["thread_id"] == "gone" for t in api.client.get("/v1/chat/threads", headers=ALICE).json())
    assert inflight.threads("alice") == []


def test_one_request_at_a_time_per_chat_and_runs_report_how_they_ended(api, monkeypatch):
    import threading
    import time

    from app.acl.models import Subject
    from app.api import routes_chat

    release = threading.Event()
    real = routes_chat.execution.run
    monkeypatch.setattr(routes_chat.execution, "run",
                        lambda *a, **k: (a[2] != "one" or release.wait(5)) and real(*a, **k))
    _sorted_as(monkeypatch)
    with api.Session() as session:
        routes_chat.chat_stream(routes_chat.ChatIn(message="first", thread_id="one"),
                                Subject(id="alice", roles=["logistics"]), KEY, session)
    running = None
    for _ in range(100):
        running = api.client.get("/v1/chat/threads/one/running", headers=ALICE).json()
        if running:
            break
        time.sleep(0.02)
    second = _stream(api, "second", thread="one")
    assert second.status_code == 409 and "Still working" in second.json()["detail"]
    assert _stream(api, "elsewhere", thread="two").status_code == 200  # other chats are free
    assert api.client.get(f"/v1/chat/runs/{running['id']}", headers=ALICE).json()["state"] == "running"
    release.set()
    for _ in range(100):
        if api.client.get(f"/v1/chat/runs/{running['id']}", headers=ALICE).json()["state"] == "done":
            break
        time.sleep(0.05)
    assert api.client.get(f"/v1/chat/runs/{running['id']}", headers=ALICE).json()["state"] == "done"
    assert api.client.get("/v1/chat/runs/never-seen", headers=ALICE).json()["state"] == "unknown"
    assert _stream(api, "third", thread="one").status_code == 200


def test_a_failed_run_is_reported_as_failed(api):
    api.model.fail = True
    events = _stream(api, "x", thread="f")
    run_id = json.loads(events.text.split("data: ")[1].split("\n\n")[0])["id"]
    assert api.client.get(f"/v1/chat/runs/{run_id}", headers=ALICE).json()["state"] == "failed"
    bob = {"authorization": f"Bearer {issue_token('bob', 'bob', ['logistics'], chat_key=KEY)}"}
    assert api.client.get(f"/v1/chat/runs/{run_id}", headers=bob).json()["state"] == "unknown"  # not his
