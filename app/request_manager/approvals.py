"""Approval store for critical tool calls.

The gate itself is in the graph: orchestrator.nodes.run_tool pauses on any tool
listed as critical in the department packs. This module persists what is being
decided, so an approver sees the exact tool and arguments.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy.orm import Session

from app.db.session import Approval


def create(
    session: Session,
    *,
    department: str,
    subject_id: str,
    message: str,
    thread_id: str,
    mode: str,
    tool: str,
    tool_args: dict,
    checkpoint_thread: str,
    task_id: str | None = None,
    chat_thread: str | None = None,
) -> Approval:
    row = Approval(
        id=uuid.uuid4().hex,
        department=department,
        subject_id=subject_id,
        message=message,
        thread_id=thread_id,
        mode=mode,
        tool=tool,
        tool_args=tool_args,
        checkpoint_thread=checkpoint_thread,
        task_id=task_id,
        chat_thread=chat_thread,
        state="pending",
    )
    session.add(row)
    session.commit()
    from app import push

    push.wake_admins(session, "approval", id=row.id)  # approvers' phones fetch /v1/approvals
    from app.whatsapp import bot

    bot.approval_requested(session, row)  # Approve / Reject buttons to linked admins
    return row


# Payments with the company's cards (owner, 2026-12-23): Accounts adds the cards and Accounts approves each
# payment, not the admin (CLAUDE.md: a department's financial data is its members' only).
def for_accounts(approval: Approval) -> bool:
    return approval.department == "account" and approval.tool == "browser_commit"


def may_decide(roles, approval: Approval) -> bool:
    roles = set(roles or ())
    return "account" in roles if for_accounts(approval) else "admin" in roles


def _active(session: Session, role: str) -> list:
    from app.db.session import User

    return [u for u in session.query(User).all() if role in (u.roles or []) and not u.disabled]


def needs_someone_else(session: Session, approval: Approval, user_id: str) -> bool:
    """Whether this person may not approve this company payment because they raised it themselves: a second
    Accounts member does (audit 2026-12-29). While Accounts has only one active member there is nobody else, so
    they may. Turning their own payment down is always allowed."""
    return (for_accounts(approval) and approval.subject_id == user_id
            and any(u.id != user_id for u in _active(session, "account")))


def deciders(session: Session, approval: Approval) -> list:
    people = _active(session, "account" if for_accounts(approval) else "admin")
    return [u for u in people if not needs_someone_else(session, approval, u.id)]


# ---- the requester, checked again when the decision comes ----
def requester_roles(session: Session, approval: Approval) -> tuple[str, ...] | None:
    """The requester's roles now, or None if the action may no longer run for them: the account was removed or
    disabled, or left the department, between asking and the decision."""
    from app.db.session import User

    user = session.get(User, approval.subject_id)
    if user is None or user.disabled or approval.department not in (user.roles or []):
        return None
    return tuple(user.roles or ())


# A decided run that hasn't reported back is still working on its conversation. A crash can leave that state
# behind (recover_interrupted clears it at the next start), so it only counts for a while.
RUNNING_FOR = dt.timedelta(hours=2)


def running_for_thread(session: Session, checkpoint_thread: str) -> Approval | None:
    """The decided action still being carried out on this conversation, if any: new work on the same checkpoint
    would be overwritten when it ends."""
    since = dt.datetime.now(dt.timezone.utc) - RUNNING_FOR
    return (
        session.query(Approval)
        .filter(Approval.checkpoint_thread == checkpoint_thread, Approval.state.in_(("approved", "denied")),
                Approval.result.is_(None), Approval.decided_at >= since)
        .first()
    )


def pending_for_thread(session: Session, checkpoint_thread: str) -> Approval | None:
    return (
        session.query(Approval)
        .filter(Approval.checkpoint_thread == checkpoint_thread, Approval.state == "pending")
        .first()
    )


def list_pending(session: Session, department: str | None = None) -> list[Approval]:
    q = session.query(Approval).filter(Approval.state == "pending")
    if department:
        q = q.filter(Approval.department == department)
    return q.order_by(Approval.created_at).all()


def decide(
    session: Session, approval_id: str, *, approve: bool, decided_by: str, reason: str = ""
) -> tuple[Approval | None, bool]:
    """Record a decision. Returns (row, won): `won` is True only for the one caller
    whose decision took effect, so a double approve cannot run a tool twice."""
    won = (
        session.query(Approval)
        .filter(Approval.id == approval_id, Approval.state == "pending")
        .update(
            {
                "state": "approved" if approve else "denied",
                "decided_by": decided_by,
                "decided_at": dt.datetime.now(dt.timezone.utc),
                "reason": reason,
            },
            synchronize_session=False,
        )
        == 1
    )
    session.commit()
    row = session.get(Approval, approval_id)
    if row is not None:
        session.refresh(row)
        if won:
            from app import push

            push.wake(session, row.subject_id, "approval_decided", id=row.id, thread=row.chat_thread or "",
                      state=row.state)
    return row, won
