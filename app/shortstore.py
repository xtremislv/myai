"""Short-lived values shared by the gateway's workers: Redis, or this process's memory if Redis is down.
For prompts that wait a few minutes for the person (whatsapp/codes.py, cardform.py). Never for secrets."""
from __future__ import annotations

import threading
import time

_memory: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


def _redis():
    from app.llm.model_manager import ledger

    return ledger._r()


def put(key: str, value: str, seconds: int) -> None:
    r = _redis()
    if r is not None:
        try:
            r.set(key, value, ex=seconds)
            return
        except Exception:  # noqa: BLE001 - this process's memory instead
            pass
    with _lock:
        _memory[key] = (time.monotonic() + seconds, value)


def get(key: str) -> str | None:
    r = _redis()
    if r is not None:
        try:
            value = r.get(key)
            return value.decode() if isinstance(value, bytes) else value
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        until, value = _memory.get(key, (0.0, None))
        return value if until > time.monotonic() else None


def pop(key: str) -> str | None:
    """Get and delete in one step: two workers can't both use the same value."""
    r = _redis()
    if r is not None:
        try:
            pipe = r.pipeline()  # MULTI/EXEC
            pipe.get(key)
            pipe.delete(key)
            value = pipe.execute()[0]
            return value.decode() if isinstance(value, bytes) else value
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        until, value = _memory.pop(key, (0.0, None))
        return value if until > time.monotonic() else None


def exists(key: str) -> bool:
    return get(key) is not None
