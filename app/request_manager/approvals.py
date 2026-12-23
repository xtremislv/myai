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


def deciders(session: Session, approval: Approval) -> list:
    from app.db.session import User

    role = "account" if for_accounts(approval) else "admin"
    return [u for u in session.query(User).all() if role in (u.roles or []) and not u.disabled]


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
