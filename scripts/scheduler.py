"""Background jobs: deliver due reminders, send morning mail digests, and clean up.

    python -m scripts.scheduler          # run forever (start_native.sh starts it)
    python -m scripts.scheduler --once   # one pass of every job, then exit

Every TICK seconds: reminders that came due become notifications (and emails if asked).
Every DIGEST_EVERY seconds: digests for people whose digest hour has come, and a welcome email to
every address someone has newly added or linked.
Every hour: emptied trash, old undo copies and old read notifications are removed.
Every TICK: scouts that are due (app/scout.py) start a round in their own thread.
"""
from __future__ import annotations

import argparse
import logging
import time

from app import scout
from app.db.session import SessionLocal
from app.reminders import delivery, digest, service
from app.storage import deptfiles, userfiles
from app.whatsapp import links as whatsapp_links

TICK = 30
DIGEST_EVERY = 300
HOUSEKEEPING_EVERY = 3600

logger = logging.getLogger("scheduler")


def _job(name: str, fn) -> None:
    try:
        with SessionLocal() as session:
            n = fn(session)
        if n:
            logger.info("%s: %s", name, n)
    except Exception:  # noqa: BLE001 - keep the loop alive; the next tick retries
        logger.exception("%s failed", name)


def reminders(session) -> int:
    return service.deliver_due(session)


def digests(session) -> int:
    return digest.run_due(session)


def welcomes(session) -> int:
    return delivery.welcome_new_addresses(session)


def housekeeping(session) -> int:
    return (
        userfiles.purge_trash(session)
        + service.prune_notifications(session)
        + deptfiles.purge_versions()
        + whatsapp_links.purge_pages(session)
    )


def budget(session) -> int:
    """Model budget alerts (app/llm/model_manager.py): projected over, 80%, 100%, once a month each."""
    from app.config import get_settings
    from app.llm import model_manager

    if get_settings().llm_provider != "anthropic":
        return 0
    return model_manager.check_budget(session)


def credit(session) -> int:
    """Prepaid API credit alerts (app/llm/credit.py): each LLM_CREDIT_ALERTS level once per top-up, and
    at once when the API refuses calls for lack of credit."""
    from app.config import get_settings
    from app.llm import credit as llm_credit

    if get_settings().llm_provider != "anthropic":
        return 0
    return llm_credit.check(session)


def scouts(session) -> int:
    return scout.start_due(SessionLocal, scout.live_tools)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs every request URL at INFO, and the YouTube API carries its key in the URL: keep them out.
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)

    if args.once:
        for name, fn in (("reminders", reminders), ("digests", digests), ("welcomes", welcomes),
                         ("housekeeping", housekeeping)):
            _job(name, fn)
        return

    last_digest = last_housekeeping = 0.0
    while True:
        started = time.monotonic()
        _job("reminders", reminders)
        _job("scouts", scouts)
        _job("credit", credit)  # one Redis read: every tick, so "credit used up" goes out at once
        if started - last_digest >= DIGEST_EVERY:
            _job("budget", budget)
            _job("digests", digests)
            _job("welcomes", welcomes)
            last_digest = started
        if started - last_housekeeping >= HOUSEKEEPING_EVERY:
            _job("housekeeping", housekeeping)
            last_housekeeping = started
        time.sleep(max(1.0, TICK - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
