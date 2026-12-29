"""A department's website logins, for its work (owner, 2026-12-29): the department's vault.

Saved like a person's saved details (wallet.py: validated, masked, typed only on the login's own https site), but owned
by the department and encrypted with a key of its own kept in the vault (`system/dept-logins-key/<department>`, wrapped
by the master key like the notes key), because any member's work run must open them without a person's chat key. Members
only: being admin doesn't open another department's logins, and nobody is shown a saved password, only the mask.
"""
from __future__ import annotations

import base64
import os

from sqlalchemy.orm import Session

from app import wallet
from app.vault.aesgcm_vault import AESGCMVault


def key(session: Session, department: str) -> bytes:
    return base64.b64decode(AESGCMVault(session).create(
        f"system/dept-logins-key/{department}", lambda: base64.b64encode(os.urandom(32)).decode()))


def owner(department: str) -> str:
    return f"dept-logins:{department}"


def member(roles, department: str) -> bool:
    return bool(department) and department in (roles or ())


def listing(session: Session, department: str, site: str = "") -> list[dict]:
    found = wallet.listing(session, key(session, department), owner(department), "login")
    return [i for i in found if not site or i["site"] == site]


def add(session: Session, department: str, data: dict) -> str:
    return wallet.add(session, key(session, department), owner(department), "login", data)


def delete(session: Session, department: str, item_id: str) -> bool:
    return wallet.delete(session, owner(department), item_id)
