"""LangGraph sequential dispatcher. Resume only the task claimed by the API."""
import asyncio
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .. import config
from ..adapters import gmail_mcp, openai
from ..agents import expense, rag, report, report_preview, report_writer
from ..api.schemas import ChatRequest, ReportResult, ReportValues, Task, WorkflowReply
from ..storage import actions, artifacts
from . import context, integration, mail, router
from .state import Flow


@dataclass
class Run:
    session: str
    flow: Flow
    reply: WorkflowReply | ReportValues | None = None
    pending: dict | None = None


class Cursor(TypedDict):
    node: str


async def route(state: Cursor, runtime: Runtime[Run]):
    run = runtime.context
    flow = run.flow
    if not flow.view.tasks:
        templates = await asyncio.to_thread(artifacts.templates, run.session)
        await router.plan(flow, templates)
    if flow.view.pending:
        return {"node": END}
    task = router.next_task(flow)
    if flow.cancelled or flow.issue or not task:
        return {"node": "integration"}
    task.inputs = {item.id: item.evidence for item in flow.view.tasks if item.id in task.depends_on}
    task.status = "processing"
    return {"node": task.id}


async def document(run: Run, task: Task):
    flow, reply = run.flow, run.reply
    result = flow.result
    if task.id == "reuse":
        old = flow.previous
        if old and old.report_result and (not flow.template or flow.template == old.report_result.template_name):
            flow.view.report_request_id = (old.workflow and old.workflow.report_request_id) or old.request_id
            result.report_result = old.report_result
        if not await asyncio.to_thread(context.verify_file, run.session, flow):
            result.report_result = None
            flow.issue = "이전 보고서를 찾을 수 없거나 만료됐습니다. 먼저 보고서를 완성해 주세요."
        return
    if not flow.template:
        choices = flow.candidates
        if reply and reply.action == "select" and reply.template in choices:
            flow.template = reply.template
        elif choices:
            flow.pause(task, "template", "사용할 등록 서식을 선택해 주세요.", choices=choices)
            return
        else:
            flow.issue = report.NOT_READY
            return
    if not flow.draft:
        flow.draft = await asyncio.to_thread(context.prepare_report, run.session, flow)
        if flow.draft and flow.request.ai_draft:
            # 검색한 메일과 규정 원문은 로컬에서 채운 근거로 보존한다.
            if flow.view.search or flow.result.rag_result:
                flow.draft.source_key = ""
            await report_writer.suggest(flow.draft, flow.request.text, flow.material)
        flow.material = ""
    if not flow.draft:
        flow.issue = report.NOT_READY
        return
    final = isinstance(reply, ReportValues) and reply.action == "finalize"
    view = report_preview.preview(flow.draft, reply.values if final else {})
    values = {**view.suggestions, **view.values}
    result.missing_fields = [key for key in view.required if not values.get(key)]
    if not final or result.missing_fields or not view.has_content():
        result.report_preview = view
        flow.pause(task, "report", "미리보기에서 필수 항목과 자동 작성된 내용을 확인해 주세요.")
        return
    flow.draft.values = values
    output = await asyncio.to_thread(report.create_report, run.session, result.request_id, flow.draft)
    result.report_preview = None
    flow.draft = None
    if output:
        result.report_result = ReportResult(**output)
        flow.view.report_request_id = result.request_id
    else:
        flow.issue = report.NOT_READY


async def converse(flow: Flow, task: Task):
    if not config.OPENAI_MODEL or not config.OPENAI_API_KEY:
        raise openai.ProviderError("OpenAI 키와 모델 설정을 확인하세요.")
    if task.id == "form":
        previous = flow.result.rag_result
        refs = {c.form_ref for c in previous.citations if c.form_ref}
        if len(refs) != 1:
            flow.issue = "근거에서 지정 양식 번호를 하나로 확인할 수 없습니다."
            return
        async with asyncio.timeout(80):
            form = await rag.answer_question("지정한 신청 양식을 찾아줘", previous.as_of, previous)
        if (form.status != "supported" or form.as_of != previous.as_of or not form.citations
                or any(c.form_ref not in refs for c in form.citations)):
            flow.issue = "규정이 지정한 양식과 일치하는 근거를 찾지 못했습니다."
            return
        flow.view.form_result = form
    elif task.id == "rag":
        query = ChatRequest(text=router.policy_query(flow), mode="rag", example_only=True,
                            as_of=flow.request.as_of.isoformat() if flow.request.as_of else None)
        previous = flow.previous.rag_result if flow.previous else None
        async with asyncio.timeout(80):
            result = await rag.answer_question(query.text, query.as_of, previous)
        flow.result.rag_result = result
        if result.status != "supported" or not result.citations:
            flow.issue = result.answer if result.status != "supported" else "인용 근거가 없어 작업을 중단했습니다."
    else:
        messages = []
        previous = flow.previous
        if previous and previous.workflow and [t.id for t in previous.workflow.tasks] == ["chat"]:
            messages.append({"role": "assistant", "content": previous.answer})
        messages.append({"role": "user", "content": flow.request.text})
        flow.result.answer = await openai.generate_answer(messages)


async def execute(state: Cursor, runtime: Runtime[Run]):
    run = runtime.context
    flow = run.flow
    task = next(t for t in flow.view.tasks if t.id == state["node"])
    try:
        if run.reply and run.reply.action == "cancel" and run.pending["kind"] != "approve":
            flow.cancelled = True
        elif task.agent == "expense":
            flow.view.expense = expense.assist(flow.request.text)
            if flow.view.expense["plan"]:
                task.label = "사업계획 확인"
        elif task.agent == "gmail":
            await mail.run(run.session, flow, task, run.reply, run.pending)
        elif task.agent == "report":
            await document(run, task)
        else:
            await converse(flow, task)
        if not flow.view.pending and not flow.cancelled and not flow.issue:
            task.evidence = await asyncio.to_thread(integration.evidence, run.session, flow, task)
            if not task.evidence:
                flow.issue = "결과를 검증하지 못했습니다. 파일이나 발송 기록을 확인해 주세요."
    except openai.ProviderError as exc:
        flow.issue = str(exc)
    except gmail_mcp.GmailError as exc:
        if exc.code in ("address", "subject", "length", "blocked") and task.id in ("send", "draft"):
            mail.editor(flow, task, "주소 한 개와 제목, 본문을 확인하고 비밀정보와 제어 문자를 제거해 주세요.")
        else:
            flow.issue = exc.guidance() if exc.code in gmail_mcp.GUIDANCE else "Gmail 연결과 검색 조건, 승인 만료 여부를 확인하세요."
    except actions.Conflict:
        flow.issue = "이미 처리된 메일이거나 버전이 다릅니다. 발송 기록을 확인해 주세요."
    except TimeoutError:
        flow.issue = "처리 시간이 초과됐습니다. 발송 요청이 있었다면 보낸편지함을 먼저 확인하세요."
    except ValueError:
        flow.issue = "입력값의 형식, 길이와 날짜를 확인해 주세요."
    finally:
        run.reply = run.pending = None
    if not flow.view.pending:
        task.status = "cancelled" if flow.cancelled else "failed" if flow.issue else "completed"
    return {"node": "router"}


async def review(state: Cursor, runtime: Runtime[Run]):
    run = runtime.context
    flow = run.flow
    for task in flow.view.tasks:
        if task.status == "completed" and task.evidence != await asyncio.to_thread(
                integration.evidence, run.session, flow, task):
            task.status = "failed"
            flow.issue = "앞서 확인한 결과가 변경됐습니다. 파일 또는 Gmail 기록을 확인해 주세요."
    integration.finish(flow)
    return {"node": END}


def build():
    graph = StateGraph(Cursor, context_schema=Run)
    graph.add_node("router", route)
    graph.add_edge(START, "router")
    for name in router.ACTIONS:
        graph.add_node(name, execute)
        graph.add_edge(name, "router")
    graph.add_node("integration", review)
    graph.add_edge("integration", END)
    graph.add_conditional_edges("router", lambda state: state["node"], [*router.ACTIONS, "integration", END])
    return graph.compile()


workflow = build()


async def run_graph(run: Run):
    flow = run.flow
    try:
        await workflow.ainvoke({"node": "router"}, context=run)
    except Exception:
        # Do not expose provider payloads or automatically replay a possible send.
        flow.issue = "작업이 중단됐습니다. 발송을 승인했다면 재시도 전에 Gmail 발송 기록을 확인하세요."
        for task in flow.view.tasks:
            if task.status == "processing":
                task.status = "failed"
        flow.view.pending = None
        integration.finish(flow)
