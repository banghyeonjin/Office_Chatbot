"""5단계 Gmail 전용 API. 다른 모델의 대화 기록에 메일을 섞지 않는다."""

import sqlite3

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute

from ..adapters import gmail_auth, gmail_mcp
from ..adapters.gmail_mcp import GmailError
from ..agents import gmail
from ..storage import actions
from .chat import SessionCookie, ensure_session

MESSAGES = {
    "install": ".env의 Gmail OAuth 설정을 확인하세요.",
    "connected": "다른 계정을 사용하려면 현재 계정의 연결을 먼저 해제하세요.",
    "login": "연결 시간이 지났거나 Google 인증에 실패했습니다. Gmail을 다시 연결하세요.",
    "permission": "Gmail 접근 권한을 확인하세요. 연결을 해제한 뒤 필요한 권한을 허용해 주세요.",
    "example": "예시·가상 자료만 사용하는지 확인해 주세요.",
    "blocked": "비밀정보와 사용할 수 없는 제어 문자를 제거하세요.",
    "address": "이름이나 직책만으로 발송할 수 없습니다. 수신 이메일 주소 한 개를 입력하세요.",
    "subject": "발송할 메일 제목을 입력하세요.",
    "length": "메일 본문은 20,000자 이내로 작성해 주세요.",
    "period": "시작일과 종료일을 확인하세요.",
    "conditions": "검색어, 발신자, 기간 중 하나를 입력하세요. 따옴표나 역슬래시는 제외해 주세요.",
    "file": "첨부할 보고서가 만료되었거나 일치하지 않거나 10MB를 초과합니다. 파일을 다시 선택하세요.",
    "expired": "미리보기 시간이 지났거나 연결이 변경됐습니다. 수정 후 다시 확인하세요.",
    "challenge": "추가 확인이 만료되었거나 이미 처리됐습니다. 발송 기록을 먼저 확인하세요.",
    "policy": "Google의 승인 조건을 처리할 수 없어 작업을 중단했습니다.",
    "rejected": "Gmail MCP에서 작업을 거절했습니다. API 사용 설정과 권한을 확인하세요.",
}


class GmailRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                if request.method == "POST" and request.headers.get("x-office-gmail") != "1":
                    response = JSONResponse({"detail": "채팅의 Gmail 화면을 이용하세요."}, 403)
                else:
                    response = await original(request)
            except RequestValidationError:
                response = JSONResponse({"detail": "메일 입력란의 길이, 필수 항목과 날짜를 확인하세요."}, 422)
            except actions.Conflict:
                response = JSONResponse({"detail": "이미 처리됐거나 유효하지 않은 버전입니다. 발송 기록을 확인하세요."}, 409)
            except GmailError as exc:
                code = 401 if exc.code == "login" else 403 if exc.code == "permission" else 422
                if exc.code in gmail_mcp.GUIDANCE or exc.code == "install":
                    code = 503
                if exc.code == "challenge":
                    code = 410
                message = (exc.guidance() if exc.code in gmail_mcp.GUIDANCE
                           else MESSAGES.get(exc.code, "Gmail 조회에 실패했습니다. 연결과 권한을 확인하세요."))
                response = JSONResponse({"detail": message}, code)
            except (sqlite3.Error, OSError):
                response = JSONResponse({"detail": "기록을 확인하지 못했습니다. 재발송 전에 보낸편지함을 확인하세요."}, 503)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
        return handler


router = APIRouter(prefix="/api/gmail", route_class=GmailRoute, tags=["Gmail MCP"])


async def account_for(session):
    account = await gmail_auth.account_for(session)
    if not account:
        raise GmailError("login")
    return account


@router.get("/status")
async def connection(session: SessionCookie = None):
    account = await gmail_auth.account_for(session)
    return {"configured": gmail_auth.configured(),
            "email": account.email if account else None, "can_send": bool(account and account.send),
            "persistent": bool(account and account.persistent)}


@router.post("/connect")
async def connect(response: Response, session: SessionCookie = None):
    owner = await ensure_session(session, response, persist=True)
    if await gmail_auth.account_for(owner):
        raise GmailError("connected")
    url, cookie = gmail_auth.start(owner)
    response.set_cookie("office_google_login", cookie, path="/api/gmail/callback",
                        httponly=True, samesite="lax", max_age=600)
    return {"url": url}


@router.post("/diagnose", summary="메일 조회·발송 없이 공식 MCP 도구 목록과 OAuth 권한 확인")
async def diagnose(session: SessionCookie = None):
    account = await account_for(session)
    try:
        tools = await gmail_mcp.available_tools(account.token)
    except GmailError as exc:
        if exc.code == "auth":
            gmail_auth.expire_access(account)
        raise
    if (await account_for(session)).connection != account.connection:
        raise GmailError("login")
    return {"tools": tools, "send_scope": account.send}


@router.get("/callback", include_in_schema=False)
async def callback(request: Request):
    params = request.query_params
    # 응답이 시작될 때 Uvicorn의 접근 로그에 인증 코드를 남기지 않는다.
    request.scope["query_string"] = b""
    try:
        saved = await gmail_auth.finish(params.get("state", ""), request.cookies.get("office_google_login", ""),
                                        params.get("code", ""))
        message = ("Gmail 연결을 저장했습니다." if saved else "Gmail에 연결했지만 자동 갱신 권한을 저장하지 못했습니다.")
        message += " 이 창을 닫고 채팅으로 돌아가세요."
    except GmailError as exc:
        message = MESSAGES.get(exc.code, "Gmail 연결에 실패했습니다. Google OAuth 설정을 확인하세요.")
    page = HTMLResponse('<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><title>Gmail 연결</title>'
                        '<main><h2>Office Chatbot</h2><p>' + message + '</p></main></html>')
    page.delete_cookie("office_google_login", path="/api/gmail/callback")
    page.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return page


@router.post("/disconnect")
async def disconnect(session: SessionCookie = None):
    if session:
        account = gmail_auth.accounts.get(session)
        gmail_auth.disconnect(session)
        if account:
            gmail.discard(account.connection)
    return {"disconnected": True}


@router.post("/search")
async def search(body: gmail.Search, session: SessionCookie = None):
    account = await account_for(session)
    result = await gmail.search(account, body)
    if (await account_for(session)).connection != account.connection:
        raise GmailError("login")
    return result


@router.post("/draft")
async def draft(body: gmail.Compose, session: SessionCookie = None):
    return gmail.compose(session or "", body, None, preview=False)


@router.post("/preview")
async def preview(body: gmail.Compose, session: SessionCookie = None):
    return gmail.compose(session, body, await account_for(session), preview=True)


@router.post("/decision")
async def decision(body: gmail.Decision, session: SessionCookie = None):
    return await gmail.decide(session, await account_for(session), body)


@router.post("/confirm")
async def confirm(body: gmail.Confirmation, session: SessionCookie = None):
    return await gmail.confirm(session, await account_for(session), body)


@router.get("/history")
async def history(session: SessionCookie = None):
    account = await account_for(session)
    return {"items": actions.history(*actions.identity(session, account.email))}
