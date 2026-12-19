"""지출결의 전용 경로. 금액·전결·예약·첨부와 발송의 최종 판단은 서버에서 한다."""
import asyncio
import re
import sqlite3
from secrets import token_urlsafe
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Cookie, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from .. import config
from ..adapters import gmail_auth, gmail_mcp
from ..agents import expense as agent, expense_form as form, gmail
from ..storage.expense import ACCOUNTS, DEFAULT, digest, now, require, transaction
from ..workflow import expense_notice
from .chat import SessionCookie

Owner = Annotated[str | None, Cookie(alias="office_expense")]
Year = Annotated[int, Field(ge=1000, le=9999)]
Key = Annotated[str, StringConstraints(pattern="^[a-f0-9]{32}$")]


class Route(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            if (request.method != "GET" or request.url.path.endswith("/workspace")) and request.headers.get("x-office-expense") != "1":
                return JSONResponse({"detail": "지출결의 화면을 이용하세요."}, 403)
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse({"detail": "입력 형식과 필수값, 문서 버전을 확인해 주세요."}, 422)
            except (OSError, sqlite3.Error):
                response = JSONResponse({"detail": "저장 상태를 확인하지 못했습니다. 재요청 전에 문서함을 확인하세요."}, 503)
            except gmail_mcp.GmailError:
                response = JSONResponse({"detail": "Gmail 연결을 확인해 주세요."}, 503)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        return handler


router = APIRouter(prefix="/api/expense", route_class=Route, tags=["지출결의"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True, str_max_length=4000)


class Plan(Input):
    year: Year
    rows: list[dict[str, str]] = Field(default_factory=list, max_length=1000)
    csv: str = Field(default="", max_length=200000)
    token: str = ""


class Role(Input):
    role: Literal["담당자", "팀장", "CFO", "CEO"]


class Wording(Input):
    text: str = Field(min_length=1)


@router.post("/polish")
def polish(body: Wording):
    return agent.polish(body.text)


class Fields(Input):
    applicant: str = Field(default="", max_length=80)
    department: str = Field(default="", max_length=100)
    date: str = ""
    code: str = ""
    vendor: str = Field(default="", max_length=150)
    purpose: str = ""
    amount: str = ""
    reason: str = ""


class Version(Input):
    revision: int = Field(ge=0)


class Draft(Version):
    id: Key
    year: Year
    fields: Fields
    step: int = Field(default=0, ge=0, le=2)


class BudgetCheck(Input):
    year: Year
    code: str
    amount: str


class Submit(Version):
    preview: Key
    confirmed: StrictBool
    consent: StrictBool = False


class Decision(Version):
    action: Literal["review", "approve", "reject", "cancel", "revise"]
    stage: str
    reason: str = ""


class Notice(Version):
    command: Literal["send", "retry", "allow", "deny"]
    confirmed: StrictBool


@router.get("/workspace")
def workspace(response: Response, owner: Owner = None, year: Year = 2027):
    if not owner:
        owner = token_urlsafe(32)
    response.set_cookie("office_expense", owner, max_age=365*86400, path="/api/expense",
                        httponly=True, samesite="strict")
    with transaction(owner, create=True) as book:
        rows = {k: book.budget(year, k) for k in ACCOUNTS}
        docs = []
        for d in reversed(list(book.docs.values())):
            expense_notice.recover(d)
            docs.append({k: d[k] for k in ("id", "number", "version", "revision", "year", "status", "stage", "created")}
                        | {"amount": d["fields"]["amount"], "code": d["fields"]["code"],
                           "mail": d["notice"]["state"] if d["notice"] else ""})
        return {"accounts": ACCOUNTS, "defaults": DEFAULT, "rows": rows, "year": year, "role": book.role,
                "total": str(sum(int(r["amount"]) for r in rows.values() if r)), "docs": docs,
                "rule": config.EXPENSE_RULE_VERSION, "names": config.EXPENSE_NAMES,
                "history": [h for h in reversed(book.data["history"]) if h["year"] == year]}


@router.post("/role")
def role(body: Role, owner: Owner = None):
    with transaction(owner) as book:
        book.data["role"] = body.role
    return body


@router.post("/plans")
def plans(body: Plan, owner: Owner = None):
    with transaction(owner) as book:
        require(book.role == "담당자", "담당자 역할에서 예산을 등록하세요.", 403)
        check = agent.parse_plan(book, body.year, body.csv, body.rows)
        if body.token:
            require(not check["errors"] and check["token"] == body.token, "계획이 달라졌습니다. 다시 검증하세요.")
            book.apply(body.year, check["changes"], "CSV" if body.csv else "직접 입력")
        return check


@router.get("/documents/{key}")
def document(key: Key, owner: Owner = None):
    with transaction(owner) as book:
        d = book.document(key)
        expense_notice.recover(d)
        blocked = ""
        if d["status"] == "상신":
            try:
                agent.check_route(book, d)
            except HTTPException as exc:
                blocked = exc.detail
        return {**d, "blocked": blocked, "latest": agent.quote(book, d) if d["status"] == "상신" else None}


@router.post("/submission-check")
def submission_check(body: BudgetCheck, owner: Owner = None):
    """Read-only routing for the first 상신 click. No document or reservation yet."""
    with transaction(owner) as book:
        require(book.role == "담당자", "담당자만 상신할 수 있습니다.", 403)
        require(body.code in ACCOUNTS and re.fullmatch("[0-9]{1,30}", body.amount)
                and int(body.amount) > 0, "비용 계정과 신청금액을 확인하세요.", 422)
        result = agent.assess(book, body.year, body.code, body.amount)
        require(result, "해당 연도 계정의 예산을 먼저 등록해 주세요.", 422)
        return result


@router.post("/drafts")
def save(body: Draft, owner: Owner = None):
    with transaction(owner) as book:
        fields = body.fields.model_dump()
        if body.id in book.docs:
            d = book.document(body.id, body.revision, "작성 중")
            require(d["year"] == body.year, "원래 사업계획 연도를 확인하세요.")
        else:
            require(body.revision == 0, "문서를 찾을 수 없습니다.", 404)
            d = agent.new_doc(book, body.id, body.year, fields)
        book.edit(d)
        d["fields"] = fields
        if body.step:
            agent.validate(book, d, body.step)
            d["step"] = body.step + 1
        return d


@router.post("/documents/{key}/files")
def attach(key: Key, revision: int, file: UploadFile, owner: Owner = None):
    content = file.file.read(5 * form.MIB + 1)
    name = file.filename or ""
    with transaction(owner) as book:
        d = book.document(key, revision, "작성 중")
        # Evidence can be attached while drafting. Only final review requires a complete form.
        previous_step = d["step"]
        book.edit(d)
        d["step"] = previous_step
        try:
            form.evidence(name, content)
            require(len(d["files"]) < 5, "증빙은 최대 5개입니다.", 422)
            require(sum(r["size"] for r in d["files"]) + len(content) <= 20*form.MIB,
                    "증빙 합계는 20 MiB 이하입니다.", 413)
        except HTTPException as exc:
            d["errors"].append({"id": uuid4().hex, "name": name[:200], "message": str(exc.detail)})
            return JSONResponse({"detail": exc.detail, "document": d}, exc.status_code)
        d["files"].append(book.store(content, name))
        return d


@router.delete("/documents/{key}/files/{file_id}")
def remove(key: Key, file_id: Key, revision: int, owner: Owner = None):
    with transaction(owner) as book:
        d = book.document(key, revision, "작성 중")
        old_step = d["step"]
        book.edit(d)
        d["step"] = old_step
        for group in ("errors", "files"):
            for ref in d[group]:
                if ref["id"] == file_id:
                    if group == "files":
                        book.remove(ref)
                    d[group].remove(ref)
                    return d
        raise HTTPException(404, "이 문서의 파일이 아닙니다.")


def download(book, ref, pdf=False):
    return Response(book.read(ref), media_type="application/pdf" if pdf else "application/octet-stream",
                    headers={"Content-Disposition": ("inline" if pdf else "attachment") +
                             "; filename*=UTF-8''" + quote(ref["name"])})


@router.get("/documents/{key}/files/{file_id}")
def original(key: Key, file_id: Key, owner: Owner = None):
    with transaction(owner) as book:
        d = book.document(key)
        for ref in d["files"]:
            if ref["id"] == file_id:
                return download(book, ref)
        raise HTTPException(404, "이 문서의 파일이 아닙니다.")


@router.get("/documents/{key}/pdf")
def pdf(key: Key, preview: Key, owner: Owner = None):
    with transaction(owner) as book:
        p = book.document(key)["preview"]
        require(p and p["id"] == preview, "검토본이 변경되었습니다.")
        return download(book, p["pdf"], True)


def snapshot(d, q):
    return digest([d["id"], d["version"], d["fields"], d["files"], q])


def prepare(owner, key, revision, sender):
    with transaction(owner) as book:
        d = book.document(key, revision, "작성 중")
        require(d["step"] == 3, "상신을 눌러 작성 내용을 확인하세요.")
        q = agent.validate(book, d, 3)
        book.edit(d)
        d["step"] = 3
        for ref in d["files"]:
            book.read(ref)
        name = f'{d["number"]}_v{d["version"]}.pdf'
        mail = None
        if q["over"]:
            address = config.EXPENSE_CFO_EMAIL
            require(len(address) <= 254 and gmail.ADDRESS.fullmatch(address), "CFO 수신 주소를 설정해 주세요.", 422)
            mail = {**form.letter(d, q, name), "to": address, "sender": sender}
            gmail.validate(True, *mail.values())
        try:
            content = form.render(d, q)
        except Exception:
            raise HTTPException(503, "PDF를 만들지 못했습니다. 한글 글꼴과 양식 내용을 확인하세요.") from None
        d["preview"] = {"id": uuid4().hex, "quote": q, "pdf": book.store(content, name), "mail": mail,
                        "snapshot": snapshot(d, q), "at": now()}
        return d


@router.post("/documents/{key}/preview")
async def preview(key: Key, body: Version, owner: Owner = None, session: SessionCookie = None):
    with transaction(owner) as book:
        d = book.document(key, body.revision, "작성 중")
        q = agent.validate(book, d, 3)
    account = await gmail_auth.account_for(session) if q["over"] else None
    return await asyncio.to_thread(prepare, owner, key, body.revision, account.email if account and account.send else "")


@router.post("/documents/{key}/submit")
async def submit(key: Key, body: Submit, owner: Owner = None, session: SessionCookie = None):
    require(body.confirmed, "최종 내용을 확인해 주세요.", 403)
    with transaction(owner) as book:
        d = book.document(key)
        if d.get("submitted") == body.preview:
            return d
        require(d["preview"] and d["preview"]["id"] == body.preview, "현재 검토본을 다시 확인하세요.")
        over = d["preview"]["quote"]["over"]
    account = await gmail_auth.account_for(session) if over else None
    with transaction(owner) as book:
        d = book.document(key)
        if d.get("submitted") == body.preview:
            return d
        d = book.document(key, body.revision, "작성 중")
        require(book.role == "담당자", "담당자만 상신할 수 있습니다.", 403)
        p = d["preview"]
        q = agent.quote(book, d)
        require(p and p["id"] == body.preview and p["snapshot"] == snapshot(d, q),
                "예산 또는 검토 내용이 변경됐습니다. 다시 확인해 주세요.")
        agent.validate(book, d, 3)
        for ref in [p["pdf"], *d["files"]]:
            book.read(ref)
        if q["over"]:
            require(body.consent, "CFO 안내 메일 발송에 동의해 주세요.", 403)
            require(account and account.send and p["mail"]["sender"] == account.email,
                    "Gmail 연결을 확인한 뒤 다시 미리보기를 진행하세요.", 403)
            require(p["mail"]["to"] == config.EXPENSE_CFO_EMAIL and gmail.ADDRESS.fullmatch(config.EXPENSE_CFO_EMAIL),
                    "CFO 수신 설정이 변경되었습니다. 다시 확인하세요.")
            d["consent"] = p["id"]
            d["notice"] = {"id": p["id"], "state": "발송 대기", "attempts": [], "message": ""}
        agent.event(book, d, "상신")
        d.update(status="상신", stage="팀장", submitted=p["id"], confirmed_at=now())
    if over:
        return await expense_notice.deliver(owner, key, d["revision"], "send", account)
    return d


@router.post("/documents/{key}/action")
def action(key: Key, body: Decision, owner: Owner = None):
    with transaction(owner) as book:
        d = book.document(key, body.revision)
        return agent.decide(book, d, body.action, body.stage, body.reason)


@router.post("/documents/{key}/notice")
async def notice(key: Key, body: Notice, owner: Owner = None, session: SessionCookie = None):
    require(body.confirmed, "발송 내용을 확인해 주세요.", 403)
    account = await gmail_auth.account_for(session) if body.command != "deny" else None
    return await expense_notice.deliver(owner, key, body.revision, body.command, account)
