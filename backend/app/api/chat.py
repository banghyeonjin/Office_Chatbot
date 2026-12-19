import asyncio
import sqlite3
from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Cookie, Form, Header, HTTPException, Response, UploadFile

from .. import config
from ..adapters import gmail_auth
from ..adapters.openai import ProviderError, generate_answer
from ..agents.rag import answer_question
from ..agents.policy_pdf import approved_bytes
from ..agents import gmail, report, report_preview, report_writer
from ..workflow.graph import Run, run_graph
from ..workflow.context import apply_leave_details, read_material
from ..workflow.state import Flow
from ..storage import actions, artifacts, gmail_tokens
from .schemas import ChatRequest, ChatResult, RagResult, ReportResult, ReportValues, WorkflowReply

router = APIRouter(prefix="/api/requests", tags=["기본 채팅"])
SessionCookie = Annotated[str | None, Cookie(alias="office_session")]


@dataclass
class ChatTurn:
    owner: str
    text: str
    result: ChatResult
    is_report: bool = False
    draft: report.Draft | None = None
    flow: Flow | None = None


# 단일 워커의 이벤트 루프에서 요청을 등록하고 완료 상태를 갱신한다.
turns: dict[UUID, ChatTurn] = {}
MAX_TURNS = 200


async def ensure_session(session: str | None, response: Response, *, persist: bool = False) -> str:
    original = session
    if not session or (not any(t.owner == session for t in turns.values())
                       and not gmail_auth.known(session)
                       and not await asyncio.to_thread(actions.known, session)
                       and not await asyncio.to_thread(artifacts.templates, session)):
        session = token_urlsafe(32)
    if persist or session != original:
        response.set_cookie("office_session", session, httponly=True, samesite="strict", path="/api",
                            max_age=gmail_tokens.SESSION_SECONDS if persist else None)
    return session


def get_turn(request_id: UUID, session: str | None) -> ChatTurn:
    turn = turns.get(request_id)
    if not turn or turn.owner != session:
        raise HTTPException(404, "요청을 찾을 수 없습니다. 새 대화를 시작해 주세요.")
    return turn


async def write_report(turn: ChatTurn, *, show_preview: bool = False, finalize: bool = False,
                       ai_draft: bool = False) -> None:
    result = turn.result
    result.status = "processing"
    result.error = result.answer = None
    result.missing_fields = []
    try:
        if turn.draft is None:
            turn.draft = await asyncio.to_thread(report.select_template, turn.owner, turn.text)
            if turn.draft and not await asyncio.to_thread(report_preview.prepare, turn.owner, turn.draft):
                turn.draft = None
            if turn.draft and turn.draft.form_code == "HG-HR-01":
                apply_leave_details(turn.draft, turn.text.splitlines()[0])
            if turn.draft and ai_draft:
                await report_writer.suggest(turn.draft, turn.text)
        output = None
        if turn.draft:
            turn.draft.reference = "예시-" + result.request_id.hex[:10].upper()
            view = report_preview.preview(turn.draft, {})
            values = {**view.suggestions, **view.values}
            missing = [key for key in view.required if not values.get(key)]
            if show_preview or missing or (not finalize and turn.draft.missing) or not view.has_content():
                result.report_preview = view
                result.missing_fields = missing if show_preview or finalize else turn.draft.missing
                result.answer = "미리보기에서 필요한 항목을 채우고 자동 작성된 내용을 확인해 주세요."
                result.status = "waiting_input"
                return
            turn.draft.values = values
            output = await asyncio.to_thread(report.create_report, turn.owner, result.request_id, turn.draft)
        result.report_preview = None
        if output:
            result.report_result = ReportResult(**output)
            result.answer = "입력하신 내용으로 예시 보고서를 완성했습니다."
        else:
            result.answer = report.NOT_READY
        turn.draft = None
        result.status = "completed"
    except (OSError, sqlite3.Error, ValueError, KeyError):
        result.status = "failed"
        result.error = "보고서를 작성하지 못했습니다. 입력 내용과 서버 저장 상태를 확인해 주세요."


async def answer_turn(
    turn: ChatTurn, body: ChatRequest, messages: list[dict[str, str]], previous_rag: RagResult | None,
) -> None:
    try:
        if body.mode == "rag":
            async with asyncio.timeout(80):
                result = await answer_question(body.text, body.as_of, previous_rag)
            turn.result.rag_result = result
            turn.result.answer = result.answer
        else:
            turn.result.answer = await generate_answer(messages)
        turn.result.status = "completed"
    except TimeoutError:
        turn.result.error = "규정 검색 시간이 초과됐습니다. 연결 상태를 확인해 주세요."
        turn.result.status = "failed"
    except ProviderError as exc:
        turn.result.error = str(exc)
        turn.result.status = "failed"
    finally:
        if turn.result.status == "processing":
            turn.result.error = "답변 생성이 중단됐습니다. 서버 상태를 확인해 주세요."
            turn.result.status = "failed"


@router.post("", status_code=202, summary="예시 메시지 보내기")
async def send_message(
    body: ChatRequest,
    background: BackgroundTasks,
    response: Response,
    session: SessionCookie = None,
) -> ChatResult:
    if not body.example_only:
        raise HTTPException(400, "예시·가상 자료만 전송할 수 있습니다.")
    is_report = body.mode == "report" or report.report_request(body.text)
    if body.mode != "auto" and not is_report and (not config.OPENAI_API_KEY or not config.OPENAI_MODEL
                          or (body.mode == "rag" and not config.OPENAI_EMBEDDING_MODEL)):
        raise HTTPException(503, ".env의 키와 모델 설정을 확인하고 백엔드를 다시 시작해 주세요.")
    if any(secret and secret in body.text for secret in (config.OPENAI_API_KEY, config.GMAIL_CLIENT_SECRET)):
        raise HTTPException(400, "API 키를 지우고 예시 자료만 입력해 주세요.")

    messages = []
    previous_rag = None
    previous = None
    if body.previous_request_id:
        previous = get_turn(body.previous_request_id, session)
        if previous.result.status != "completed":
            raise HTTPException(409, "완료된 답변만 이어서 질문할 수 있습니다.")
        previous_rag = previous.result.rag_result
        if body.mode == "chat" and not previous_rag and not previous.is_report and not previous.flow:
            messages.extend([
                {"role": "user", "content": previous.text},
                {"role": "assistant", "content": previous.result.answer},
            ])
    messages.append({"role": "user", "content": body.text})

    if len(turns) >= MAX_TURNS:
        oldest = next((key for key, t in turns.items() if t.result.status in ("completed", "failed", "partial", "cancelled")), None)
        if oldest is None:
            raise HTTPException(503, "처리 중인 요청이 많습니다. 잠시 후 다시 보내 주세요.")
        del turns[oldest]

    session = await ensure_session(session, response)
    turn = ChatTurn(session, body.text, ChatResult(), is_report=is_report)
    turns[turn.result.request_id] = turn
    if body.mode == "auto":
        turn.flow = Flow(body, turn.result, previous.result if previous else None)
        background.add_task(run_graph, Run(session, turn.flow))
    elif is_report:
        background.add_task(write_report, turn, show_preview=body.preview or body.ai_draft, ai_draft=body.ai_draft)
    else:
        background.add_task(answer_turn, turn, body, messages, previous_rag)
    return turn.result


@router.post("/with-material", status_code=202, summary="보고서 작성 자료 한 개와 함께 자동 업무 요청")
async def submit_material(background: BackgroundTasks, response: Response,
                          files: list[UploadFile], text: Annotated[str, Form()], example_only: Annotated[bool, Form()],
                          ai_draft: Annotated[bool, Form()] = False,
                          session: SessionCookie = None) -> ChatResult:
    if len(files) != 1 or not text.strip() or not example_only:
        raise HTTPException(422, "예시 자료 파일 한 개와 요청 문장을 확인하세요.")
    file = files[0]
    data = await file.read(report.MAX_SIZE + 1)
    if len(data) > report.MAX_SIZE:
        raise HTTPException(413, "작성 자료는 최대 10MB입니다.")
    try:
        material = await asyncio.to_thread(read_material, file.filename or "", data)
        if any(secret and secret in material for secret in (config.OPENAI_API_KEY, config.GMAIL_CLIENT_SECRET)):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "비밀정보가 없는 DOCX 또는 UTF-8 TXT 작성 자료를 확인하세요.") from None
    request = ChatRequest(text=text, mode="auto", example_only=True, ai_draft=ai_draft)
    result = await send_message(request, background, response, session)
    # Starlette starts background tasks only after this response has been sent.
    turns[result.request_id].flow.material = material
    return result


def pending_for(turn: ChatTurn, pending_id: UUID | None, action: str):
    pending = turn.flow.view.pending if turn.flow else None
    options = {
        "report": {"preview", "finalize", "cancel"},
        "template": {"select", "cancel"},
        "connect": {"continue", "cancel"},
        "google": {"allow", "deny"},
        "approve": {"approve", "edit", "cancel"},
        "mail": {"save" if pending and pending.get("draft_only") else "preview", "cancel", "revise"},
    }
    if (not pending or pending["id"] != pending_id or action not in options[pending["kind"]]
            or turn.result.status not in ("waiting_input", "waiting_approval")):
        raise HTTPException(409, "이미 처리했거나 현재 단계에 맞지 않는 응답입니다. 요청 상태를 확인하세요.")
    return pending


async def resume(turn: ChatTurn, body: WorkflowReply | ReportValues, pending: dict):
    # Claim once on the event loop before yielding, including before any external call.
    flow = turn.flow
    task = next(t for t in flow.view.tasks if t.id == pending["task"])
    task.status = "queued"
    flow.view.pending = None
    turn.result.status = "processing"
    turn.result.answer = None
    await run_graph(Run(turn.owner, flow, body, pending))
    return turn.result


@router.post("/{request_id}/workflow", summary="자동 업무의 입력, 승인 또는 취소")
async def respond_workflow(request_id: UUID, body: WorkflowReply, response: Response,
                           session: SessionCookie = None, x_office_gmail: str | None = Header(None)) -> ChatResult:
    response.headers["Cache-Control"] = "no-store"
    if x_office_gmail != "1":
        raise HTTPException(403, "채팅에서 직접 확인해 주세요.")
    turn = get_turn(request_id, session)
    pending = pending_for(turn, body.pending_id, body.action)
    if pending["kind"] == "report" and body.action != "cancel":
        raise HTTPException(409, "보고서 미리보기에서 작성해 주세요.")
    if body.action in ("approve", "allow", "preview", "save", "revise") and not body.example_only:
        raise HTTPException(400, "예시 자료와 시험용 수신 주소를 확인해 주세요.")
    if body.instruction and body.action != "revise":
        raise HTTPException(422, "메일 초안에서 수정 요청을 입력해 주세요.")
    if body.action == "revise":
        fields = (body.subject, body.body, body.instruction, body.to)
        if any(gmail.CONTROL.search(value) or any(secret and secret in value for secret in
               (config.OPENAI_API_KEY, config.GMAIL_CLIENT_SECRET)) for value in fields):
            raise HTTPException(400, "비밀정보와 제어 문자를 제거해 주세요.")
    elif body.action in ("preview", "save"):
        if (not body.body or not body.subject or (body.action == "preview" and not gmail.ADDRESS.fullmatch(body.to))
                or any(c in body.to + body.subject for c in "\r\n")):
            raise HTTPException(422, "받는 사람의 주소 한 개와 제목, 본문을 확인하세요.")
    elif body.to or body.subject or body.body:
        raise HTTPException(422, "메일 수정 후 새로 승인해 주세요.")
    if body.action == "select" and body.template not in pending["choices"]:
        raise HTTPException(422, "등록한 서식을 선택해 주세요.")
    return await resume(turn, body, pending)


@router.post("/{request_id}/responses", summary="보고서 미리보기 갱신 및 Word 작성")
async def supply_values(request_id: UUID, body: ReportValues, session: SessionCookie = None) -> ChatResult:
    turn = get_turn(request_id, session)
    draft = turn.flow.draft if turn.flow else turn.draft
    if turn.result.status != "waiting_input" or not draft:
        raise HTTPException(409, "현재 추가 입력을 기다리는 요청이 아닙니다.")
    if turn.flow:
        pending = pending_for(turn, body.pending_id, body.action)
    allowed = draft.missing if body.action == "update" else draft.template["fields"]
    if not body.values.keys() <= set(allowed):
        raise HTTPException(422, "등록된 서식 항목만 입력해 주세요.")
    if any(report.INVALID_TEXT.search(value) or (config.OPENAI_API_KEY and config.OPENAI_API_KEY in value)
           for value in body.values.values()):
        raise HTTPException(400, "입력값에서 비밀정보나 특수 제어 문자를 제거해 주세요.")
    if body.action == "preview":
        view = report_preview.preview(draft, body.values)
        values = {**view.suggestions, **view.values}
        return turn.result.model_copy(update={
            "report_preview": view,
            "missing_fields": [key for key in view.required if not values.get(key)],
        })
    if turn.flow:
        return await resume(turn, body, pending)
    turn.draft.values.update(body.values)
    await write_report(turn, finalize=body.action == "finalize")
    return turn.result


@router.get("/{request_id}", summary="요청 ID로 답변과 처리 상태 확인")
async def read_message(request_id: UUID, response: Response, session: SessionCookie = None) -> ChatResult:
    response.headers["Cache-Control"] = "no-store"
    return get_turn(request_id, session).result


@router.get("/{request_id}/policy", summary="규정 답변의 원본 PDF 열기")
async def read_policy(request_id: UUID, session: SessionCookie = None) -> Response:
    result = get_turn(request_id, session).result.rag_result
    if not result or result.status != "supported":
        raise HTTPException(404, "인용한 규정집이 없습니다.")
    try:
        return Response(approved_bytes(), media_type="application/pdf", headers={"Cache-Control": "no-store"})
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from None
