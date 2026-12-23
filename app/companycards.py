"""The company's cards for work purchases (owner, 2026-12-23): added and used by Accounts only.

Saved like a person's saved details (wallet.py: validated, masked, typed only on known shops and payment
pages, never the CVV), but owned by the Accounts department (OWNER) and encrypted with a company key kept in the
vault (`system/company-wallet-key`, wrapped by the master key like the notes key), because an Accounts run, or
another Accounts member, must open them without anyone's own chat key. The admin can't list or open them
(system/ names are hidden from the Credentials page, and these routes are for Accounts members only).
Each work payment is still confirmed by Accounts: browser_commit in the account department waits for an
Accounts member's approval (routes_request).
"""
from __future__ import annotations

import base64
import os

from sqlalchemy.orm import Session

from app import wallet
from app.vault.aesgcm_vault import AESGCMVault

DEPARTMENT = "account"
OWNER = "dept:account"
KEY_NAME = "system/company-wallet-key"
KINDS = ("card",)  # UPI at work is paid from the payment page's QR code, by the Accounts member


def key(session: Session) -> bytes:
    vault = AESGCMVault(session)
    raw = vault.get(KEY_NAME)
    if raw is None:
        raw = base64.b64encode(os.urandom(32)).decode()
        vault.put(KEY_NAME, raw)
    return base64.b64decode(raw)


def member(roles) -> bool:
    return DEPARTMENT in (roles or ())


def listing(session: Session, kind: str = "") -> list[dict]:
    return [i for i in wallet.listing(session, key(session), OWNER, kind) if i["kind"] in KINDS]


def add(session: Session, kind: str, data: dict) -> str:
    if kind not in KINDS:
        raise wallet.WalletError("the company store holds cards only")
    return wallet.add(session, key(session), OWNER, kind, data)


def delete(session: Session, item_id: str) -> bool:
    return wallet.delete(session, OWNER, item_id)
