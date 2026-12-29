"""The secure login form (app/loginform.py), opened from the chat in the app or from the link the WhatsApp bot sends,
and the departments' saved logins (app/deptlogins.py). The person must be signed in as the prompt's owner; the login
goes from here into the page, never to the model, the chat or a log."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import deptlogins, loginform, wallet
from app.acl.models import Subject
from app.api.deps import chat_key, current_subject
from app.db.session import get_session

router = APIRouter(prefix="/v1/site-login", tags=["login"])


class SavedLoginOut(BaseModel):
    id: str
    summary: str


class LoginFormOut(BaseModel):
    site: str
    fields: list[str]
    channel: str
    department: str = ""  # work: this department's logins
    saved: list[SavedLoginOut]


class NewLoginIn(BaseModel):
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=500)
    label: str = Field(default="", max_length=60)


class LoginIn(BaseModel):
    item_id: str = Field(default="", max_length=64)
    login: NewLoginIn | None = None
    save: bool = False


class LoginDoneOut(BaseModel):
    site: str
    saved: bool
    channel: str


def _members_only(subject: Subject, department: str) -> None:
    if not deptlogins.member(subject.roles, department):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "a department's logins are for its members only")


@router.get("/{token}", response_model=LoginFormOut)
def form(token: str, subject: Subject = Depends(current_subject), key: bytes = Depends(chat_key),
         session: Session = Depends(get_session)) -> LoginFormOut:
    prompt = loginform.peek(token, subject.id)
    if prompt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this login form has expired or isn't yours")
    if prompt["department"]:
        _members_only(subject, prompt["department"])
    return LoginFormOut(site=prompt["site"], fields=list(prompt["fields"]), channel=prompt["channel"],
                        department=prompt["department"],
                        saved=[SavedLoginOut(id=i["id"], summary=i["summary"])
                               for i in loginform.saved_logins(session, key, subject.id, prompt)])


@router.post("/{token}", response_model=LoginDoneOut)
def submit(token: str, body: LoginIn, subject: Subject = Depends(current_subject), key: bytes = Depends(chat_key),
           session: Session = Depends(get_session)) -> LoginDoneOut:
    if not body.item_id and body.login is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "pick a saved login or enter one")
    prompt = loginform.peek(token, subject.id)
    if prompt and prompt["department"]:
        _members_only(subject, prompt["department"])
    try:
        done = loginform.enter(session, key, subject.id, token, item_id=body.item_id,
                               login=body.login.model_dump() if body.login and not body.item_id else None, save=body.save)
    except loginform.LoginError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    if done["channel"] == "whatsapp":  # the agent carries on in the WhatsApp chat
        from app.whatsapp import bot

        bot.carry_on(subject.id, loginform.entered_note(done), done["department"])
    elif done["channel"] == "task":  # an inbox task carries on (in the background: it may take minutes)
        from app.request_manager import router as rm

        rm.carry_on_task(done["task"], subject.id, loginform.entered_note(done))
    return LoginDoneOut(site=done["site"], saved=done["saved"], channel=done["channel"])


# ---- a department's saved logins: its members add and delete them; a saved password is never shown ----
department_router = APIRouter(prefix="/v1/department-logins", tags=["login"])


class DepartmentLoginIn(BaseModel):
    site: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)
    label: str = Field(default="", max_length=60)


def _department(department: str, subject: Subject = Depends(current_subject)) -> str:
    _members_only(subject, department)
    return department


@department_router.get("/{department}", response_model=list[SavedLoginOut])
def department_list(department: str = Depends(_department), session: Session = Depends(get_session)) -> list[SavedLoginOut]:
    return [SavedLoginOut(id=i["id"], summary=i["summary"]) for i in deptlogins.listing(session, department)]


@department_router.post("/{department}", response_model=SavedLoginOut, status_code=status.HTTP_201_CREATED)
def department_add(body: DepartmentLoginIn, department: str = Depends(_department),
                   session: Session = Depends(get_session)) -> SavedLoginOut:
    try:
        item_id = deptlogins.add(session, department, body.model_dump())
    except wallet.WalletError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from None
    item = next(i for i in deptlogins.listing(session, department) if i["id"] == item_id)
    return SavedLoginOut(id=item["id"], summary=item["summary"])


@department_router.delete("/{department}/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def department_delete(item_id: str, department: str = Depends(_department), session: Session = Depends(get_session)) -> None:
    if not deptlogins.delete(session, department, item_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
