"""The secure card form (app/cardform.py): opened from the chat in the app, or from the link the WhatsApp bot sends.
The person must be signed in as the prompt's owner; the card goes from here into the page, never to the model,
the chat or a log. CVVs are never stored."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import cardform
from app.acl.models import Subject
from app.api.deps import chat_key, current_subject
from app.db.session import get_session

router = APIRouter(prefix="/v1/card", tags=["card"])


class SavedCardOut(BaseModel):
    id: str
    summary: str


class CardFormOut(BaseModel):
    site: str
    fields: list[str]
    channel: str
    saved: list[SavedCardOut]
    company: bool = False  # a work purchase by Accounts: the company's cards


class NewCardIn(BaseModel):
    number: str = Field(default="", max_length=32)
    name: str = Field(default="", max_length=80)
    expiry: str = Field(default="", max_length=8)
    label: str = Field(default="", max_length=60)


class CardIn(BaseModel):
    item_id: str = Field(default="", max_length=64)
    card: NewCardIn | None = None
    cvv: str = Field(default="", max_length=6)
    save: bool = False


class CardDoneOut(BaseModel):
    site: str
    saved: bool
    channel: str


@router.get("/{token}", response_model=CardFormOut)
def form(token: str, subject: Subject = Depends(current_subject), key: bytes = Depends(chat_key),
         session: Session = Depends(get_session)) -> CardFormOut:
    prompt = cardform.peek(token, subject.id)
    if prompt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this card form has expired or isn't yours")
    if prompt.get("company"):
        from app import companycards

        if not companycards.member(subject.roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "company cards are for the Accounts team")
    return CardFormOut(site=prompt["site"], fields=list(prompt["fields"]), channel=prompt["channel"],
                       company=bool(prompt.get("company")),
                       saved=[SavedCardOut(id=c["id"], summary=c["summary"])
                              for c in cardform.saved_cards(session, key, subject.id, prompt)])


@router.post("/{token}", response_model=CardDoneOut)
def submit(token: str, body: CardIn, subject: Subject = Depends(current_subject), key: bytes = Depends(chat_key),
           session: Session = Depends(get_session)) -> CardDoneOut:
    if not body.item_id and body.card is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "pick a saved card or enter one")
    prompt = cardform.peek(token, subject.id)
    if prompt and prompt.get("company"):
        from app import companycards

        if not companycards.member(subject.roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "company cards are for the Accounts team")
    try:
        done = cardform.enter(session, key, subject.id, token, item_id=body.item_id,
                              card=body.card.model_dump() if body.card and not body.item_id else None,
                              cvv=body.cvv, save=body.save)
    except cardform.CardError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    if done["channel"] == "whatsapp":  # the agent carries on in the WhatsApp chat
        from app.whatsapp import bot

        bot.carry_on(subject.id, cardform.entered_note(done), "account" if done.get("company") else "")
    elif done["channel"] == "task":  # an Accounts inbox task carries on (in the background: it may take minutes)
        from app.request_manager import router as rm

        rm.carry_on_task(done["task"], subject.id, cardform.entered_note(done))
    return CardDoneOut(site=done["site"], saved=done["saved"], channel=done["channel"])


# ---- the company's cards (app/companycards.py): Accounts members only ----
company_router = APIRouter(prefix="/v1/company-cards", tags=["card"])


class CompanyItemOut(BaseModel):
    id: str
    kind: str
    summary: str


class CompanyItemIn(BaseModel):
    kind: str = Field(default="card", pattern="^card$")
    data: dict[str, str]


def _accounts(subject: Subject = Depends(current_subject)) -> Subject:
    from app import companycards

    if not companycards.member(subject.roles):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the company's cards are for the Accounts team")
    return subject


@company_router.get("", response_model=list[CompanyItemOut])
def company_list(_s: Subject = Depends(_accounts), session: Session = Depends(get_session)) -> list[CompanyItemOut]:
    from app import companycards

    return [CompanyItemOut(id=i["id"], kind=i["kind"], summary=i["summary"]) for i in companycards.listing(session)]


@company_router.post("", response_model=CompanyItemOut, status_code=status.HTTP_201_CREATED)
def company_add(body: CompanyItemIn, _s: Subject = Depends(_accounts),
                session: Session = Depends(get_session)) -> CompanyItemOut:
    from app import companycards, wallet

    try:
        item_id = companycards.add(session, body.kind, body.data)
    except wallet.WalletError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from None
    item = next(i for i in companycards.listing(session) if i["id"] == item_id)
    return CompanyItemOut(id=item["id"], kind=item["kind"], summary=item["summary"])


@company_router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def company_delete(item_id: str, _s: Subject = Depends(_accounts), session: Session = Depends(get_session)) -> None:
    from app import companycards

    if not companycards.delete(session, item_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
