"""Readiness: can this gateway actually do its job right now?

/healthz says the process is alive. /readyz checks everything it depends on. It reports
each dependency by name only: error details can hold hosts or credentials.
"""
from __future__ import annotations

import logging
import threading
import time

import httpx
from sqlalchemy import text

from app.config import get_settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 2


def _postgres() -> None:
    from app.db.session import engine

    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def _redis() -> None:
    import redis

    redis.Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=TIMEOUT_SECONDS, socket_timeout=TIMEOUT_SECONDS
    ).ping()


def _object_storage() -> None:
    from app.storage.objects import ensure_bucket

    ensure_bucket()


def _model_server() -> None:
    settings = get_settings()
    if settings.llm_provider == "anthropic":
        # Listing models costs nothing and proves the key and the route to the API work.
        from app.llm import anthropic_backend

        anthropic_backend.client().with_options(timeout=max(TIMEOUT_SECONDS, 5), max_retries=0).models.retrieve(
            settings.llm_model)
        return
    response = httpx.get(f"{get_settings().llm_base_url}/models", timeout=TIMEOUT_SECONDS)
    response.raise_for_status()


MODEL_CHECK_SECONDS = 20
_model_lock = threading.Lock()
_model_checked: tuple[float, bool] = (float("-inf"), False)


def _model_server_lately() -> None:
    """/readyz is public: the model API is asked at most every MODEL_CHECK_SECONDS, however often it is opened."""
    global _model_checked
    with _model_lock:
        when, ok = _model_checked
        if time.monotonic() - when >= MODEL_CHECK_SECONDS:
            try:
                _model_server()
                ok = True
            except Exception as e:  # noqa: BLE001
                logger.warning("readiness: model check failed (%s)", type(e).__name__)
                ok = False
            _model_checked = (time.monotonic(), ok)
    if not ok:
        raise RuntimeError("the model API is unavailable")


CHECKS = {
    "postgres": _postgres,
    "redis": _redis,
    "object_storage": _object_storage,
    "model_server": _model_server_lately,
}


def readiness() -> tuple[bool, dict[str, str]]:
    results = {}
    for name, check in CHECKS.items():
        try:
            check()
            results[name] = "ok"
        except Exception as e:  # noqa: BLE001
            logger.warning("readiness: %s unavailable (%s)", name, type(e).__name__)
            results[name] = "unavailable"
    return all(status == "ok" for status in results.values()), results
