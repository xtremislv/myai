from __future__ import annotations

import base64
import os

# Stable test secrets. Set before any app import, because settings are read at import time.
os.environ.setdefault("JWT_SECRET", "test-only-secret-" + "x" * 32)
os.environ.setdefault("VAULT_MASTER_KEY", base64.b64encode(b"t" * 32).decode())
# Never let the server's .env reach the model or the live usage log from a test: environment variables win over
# .env, so on the Claude server (LLM_PROVIDER=anthropic, a real key) tests still use the mocked OpenAI-shaped client.
os.environ["LLM_PROVIDER"] = "vllm"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["LLM_USAGE_LOG"] = ""
# The service credentials in the server's .env (YouTube, WhatsApp, Google/Microsoft sign-in) never reach a test.
for _name in ("YOUTUBE_API_KEY", "GADGET_RATING_API_KEY", "WHATSAPP_TOKEN", "WHATSAPP_PHONE_ID", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN",
              "WHATSAPP_DISPLAY_NUMBER", "WHATSAPP_TEMPLATE", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET",
              "GOOGLE_OAUTH_REDIRECT_URI", "MICROSOFT_OAUTH_CLIENT_ID"):
    os.environ[_name] = ""

import pytest  # noqa: E402

from app import config  # noqa: E402
from app.acl.models import Subject  # noqa: E402
from app.api import deps  # noqa: E402
from app.request_manager import concurrency, guards  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_settings(monkeypatch, tmp_path):
    """Some fixtures override secrets and leave the settings cache stale. Work files go to the test's own folder, never
    the server's (which CI can't even create)."""
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    config.get_settings.cache_clear()


@pytest.fixture(autouse=True)
def local_attempt_counts(monkeypatch):
    """No Redis in tests, and a fresh count of wrong passwords for each test."""
    from app.auth import attempts

    store = attempts.FailoverCounts(attempts.InMemoryCounts(), attempts.InMemoryCounts())
    monkeypatch.setattr(attempts, "counts", lambda: store)
    return store


@pytest.fixture(autouse=True)
def local_concurrency_limits(monkeypatch):
    """No Redis in tests."""
    limiter = concurrency.ConcurrencyLimiter(concurrency.InMemorySlots())
    monkeypatch.setattr(concurrency, "default_concurrency", lambda: limiter)


@pytest.fixture(autouse=True)
def no_shared_redis(monkeypatch):
    """Prompts, spend and waiting messages stay in the test: on the server, Redis is the live one."""
    from app import shortstore
    from app.llm import model_manager

    monkeypatch.setattr(model_manager, "ledger", model_manager.Ledger(redis_client=False))
    monkeypatch.setattr(shortstore, "_redis", lambda: None)
    shortstore._memory.clear()


_real_subject_from_claims = deps.subject_from_claims


@pytest.fixture(autouse=True)
def tokens_without_a_user_row(monkeypatch):
    """Most tests issue tokens directly instead of creating accounts, so a token with no
    user row falls back to its own roles. test_live_roles.py tests the real behaviour."""

    def _lookup(session, claims):
        from app.db.session import User

        if session.get(User, claims["sub"]) is None:
            return Subject(id=claims["sub"], roles=tuple(claims.get("roles", [])))
        return _real_subject_from_claims(session, claims)  # real accounts get the real checks

    monkeypatch.setattr(deps, "subject_from_claims", _lookup)


@pytest.fixture(autouse=True)
def tool_sorting_unavailable(monkeypatch):
    """Tests script the LLM's replies: the tool-group sorter must not consume them. Unsorted means
    the agent sees every tool, as before. tests/test_toolsel.py tests the sorter itself."""
    from app.orchestrator import toolsel

    monkeypatch.setattr(toolsel, "classify", lambda message, recent, available=None: None)


@pytest.fixture(autouse=True)
def nsfw_model_unavailable(monkeypatch):
    """Tests script the LLM's replies, so the classifiers must not consume them. Guards
    use their keyword fallback unless a test sets a verdict."""
    monkeypatch.setattr(guards, "model_verdict", lambda message: None)
    monkeypatch.setattr(guards, "forward_verdict", lambda message: None)
    monkeypatch.setattr(guards, "triage_verdict", lambda message, departments, recent, others=None: None)


@pytest.fixture(autouse=True)
def job_markers_in_a_temp_folder(monkeypatch, tmp_path):
    """Background jobs note themselves on disk (app/jobs.py): never in the server's work folder."""
    from app import jobs

    monkeypatch.setattr(jobs, "_markers", lambda: tmp_path / "job-markers")


@pytest.fixture(autouse=True)
def no_runs_left_from_other_tests():
    """Chat runs are registered per chat (app/inflight.py): a run another test left behind would
    make this test's chat look busy."""
    from app import inflight

    inflight._runs.clear()
    inflight._outcomes.clear()
