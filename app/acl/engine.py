"""Policy Decision Point (PDP).

Rules:
  * deny-by-default
  * explicit DENY overrides any ALLOW, except that an owner ($self) allow on the subject's own
    data beats a role's deny
  * a policy matches when subject ∈ principals, action matches (exact or '*'),
    and resource matches (exact or glob prefix 'type:prefix*')
Every decision is audit-logged and traced.
"""
from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.acl.models import Action, Decision, Effect, Resource, Subject
from app.db.session import ACLPolicy, AuditLog
from app.observability import acl_decisions_total, tracer


def _action_matches(policy_action: str, requested: Action) -> bool:
    return policy_action in (requested.value, Action.WILDCARD.value)


def _resource_matches(policy_resource: str, urn: str) -> bool:
    # Exact, or "*" for any text (e.g. "object:reports/*"). Nothing else is special: "?" and "[...]" would let a
    # policy's text say one thing and match another (audit 2026-12-29).
    if "*" not in policy_resource:
        return policy_resource == urn
    return re.fullmatch(".*".join(map(re.escape, policy_resource.split("*"))), urn, re.DOTALL) is not None


class ACLEngine:
    def __init__(self, session: Session) -> None:
        self._session = session

    def check(self, subject: Subject, action: Action, resource: Resource) -> Decision:
        urn = resource.urn()
        with tracer.start_as_current_span("acl.check") as span:
            span.set_attribute("acl.subject", subject.id)
            span.set_attribute("acl.action", action.value)
            span.set_attribute("acl.resource", urn)

            # "$self" policies express owner-based access: their resource pattern
            # contains "{owner}", substituted with the requesting subject's id.
            principals = [*subject.principals, "$self"]
            rows = (
                self._session.query(ACLPolicy)
                .filter(ACLPolicy.subject.in_(principals))
                .all()
            )

            def _pattern(r: ACLPolicy) -> str:
                return r.resource.replace("{owner}", subject.id) if r.subject == "$self" else r.resource

            matched = [
                r for r in rows if _action_matches(r.action, action) and _resource_matches(_pattern(r), urn)
            ]
            denied = [r for r in matched if r.effect == Effect.DENY.value]
            allowed = [r for r in matched if r.effect == Effect.ALLOW.value]
            # A person's own data ($self allow, e.g. mail:personal/<their id>/...) stays theirs
            # even when a role denies that kind of data: the admin's deny on personal mail keeps
            # the admin out of everyone else's mail, not their own. A $self deny still wins.
            if denied and any(r.subject == "$self" for r in allowed) and not any(
                r.subject == "$self" for r in denied
            ):
                denied = []

            if denied:
                decision = Decision(False, f"explicit deny by policy {denied[0].id}")
            elif allowed:
                decision = Decision(True, f"allowed by policy {allowed[0].id}")
            else:
                decision = Decision(False, "no matching allow (deny by default)")

            span.set_attribute("acl.allowed", decision.allowed)
            acl_decisions_total.labels(
                decision="allow" if decision.allowed else "deny", action=action.value
            ).inc()

        self._session.add(
            AuditLog(
                subject=subject.id,
                action=action.value,
                resource=urn,
                decision="allow" if decision.allowed else "deny",
                detail={"reason": decision.reason},
            )
        )
        self._session.commit()
        return decision

    def enforce(self, subject: Subject, action: Action, resource: Resource) -> None:
        """Raise PermissionError if not allowed (used by the PEP)."""
        decision = self.check(subject, action, resource)
        if not decision.allowed:
            raise PermissionError(decision.reason)
