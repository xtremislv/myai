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
    return CardFormOut(site=prompt["site"], fields=list(prompt["fields"]), channel=prompt["channel"],
                       saved=[SavedCardOut(id=c["id"], summary=c["summary"])
                              for c in cardform.saved_cards(session, key, subject.id)])


@router.post("/{token}", response_model=CardDoneOut)
def submit(token: str, body: CardIn, subject: Subject = Depends(current_subject), key: bytes = Depends(chat_key),
           session: Session = Depends(get_session)) -> CardDoneOut:
    if not body.item_id and body.card is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "pick a saved card or enter one")
    try:
        done = cardform.enter(session, key, subject.id, token, item_id=body.item_id,
                              card=body.card.model_dump() if body.card and not body.item_id else None,
                              cvv=body.cvv, save=body.save)
    except cardform.CardError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    if done["channel"] == "whatsapp":  # the agent carries on in the WhatsApp chat
        from app.whatsapp import bot

        bot.carry_on(subject.id, cardform.entered_note(done))
    return CardDoneOut(site=done["site"], saved=done["saved"], channel=done["channel"])
