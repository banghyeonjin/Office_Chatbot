"""Drive the existing Gmail agent. An approval always targets a server-held preview."""
import asyncio

from ..adapters import gmail_auth, openai
from ..agents import gmail, mail_writer
from ..api.schemas import Task, WorkflowReply
from . import context, router
from .state import Flow


def editor(flow: Flow, task: Task, message="메일 내용을 확인해 주세요."):
    flow.pause(task, "mail", message, draft_only=task.id == "draft")


async def write_letter(flow: Flow, task: Task, revision: WorkflowReply | None):
    view = flow.view
    current = ({"subject": revision.subject, "body": revision.body} if revision else None)
    to = revision.to if revision else context.recipient(flow)
    try:
        text = await mail_writer.compose(
            flow.request.text, attached=bool(flow.result.report_result),
            policy=flow.result.rag_result.answer if flow.result.rag_result and not flow.result.report_result else "",
            current=current, instruction=revision.instruction if revision else "",
            search_count=len(view.search["mail_result"]["items"]) if view.search else None,
        )
    except openai.ProviderError as exc:
        view.letter = {"to": to, **(current or {"subject": "", "body": ""})}
        editor(flow, task, f"AI 초안을 작성하지 못했습니다. {exc} 다시 요청하거나 직접 입력해 주세요.")
        return
    view.letter = {"to": to, **text}
    editor(flow, task, "AI 초안을 확인해 주세요. 발송되지 않습니다." if task.id == "draft"
           else "받는 사람과 AI가 작성한 내용을 확인해 주세요. 발송 전 승인이 필요합니다.")


async def run(session: str, flow: Flow, task: Task, reply: WorkflowReply | None, pending: dict):
    view = flow.view
    action = reply.action if reply else ""
    if task.id in ("draft", "send") and action in ("", "revise"):
        await write_letter(flow, task, reply)
        return
    if action in ("preview", "save"):
        gmail.validate(reply.example_only, reply.to, reply.subject, reply.body)
        view.letter = {"to": reply.to, "subject": reply.subject, "body": reply.body}
        if action == "save":
            return
    account = await gmail_auth.account_for(session)
    if task.id == "send" and action == "continue" and account and account.send:
        editor(flow, task, "연결을 확인했습니다. 받는 사람과 내용을 확인한 뒤 미리보기를 눌러 주세요.")
        return
    if not account or (task.id == "send" and not account.send):
        if action in ("approve", "allow", "deny", "edit", "cancel"):
            flow.issue = "Google 연결이 만료됐습니다. Gmail에서 발송 기록을 확인해 주세요."
            return
        flow.pause(task, "connect", "Gmail 탭에서 Google 계정과 권한을 확인한 뒤 자동 탭으로 돌아오세요.")
        return
    if flow.account_email and account.email != flow.account_email:
        flow.issue = "작업 중 Google 계정이 변경되어 중단했습니다."
        return
    flow.account_email = account.email
    if action in ("allow", "deny"):
        data = await gmail.confirm(session, account, gmail.Confirmation(
            id=pending["prompt"]["id"], choice="ALLOW_ONCE" if action == "allow" else "DENY_ONCE"))
    elif task.id == "search":
        query = flow.search_text or router.search_query(flow.command)
        data = await gmail.search(account, gmail.Search(example_only=True, topic=query))
    elif action == "preview":
        compose = gmail.Compose(**view.letter, example_only=True, attachment=context.attachment(flow),
                                previous=flow.editing)
        view.letter = await asyncio.to_thread(gmail.compose, session, compose, account, preview=True)
        flow.pause(task, "approve", "받는 사람, 제목, 본문과 첨부파일을 확인한 후 발송을 승인하세요.")
        return
    else:
        ref = {key: view.letter[key] for key in ("id", "version")}
        data = await gmail.decide(session, account, gmail.Decision(**ref, action=action, example_only=reply.example_only))
        if action == "edit":
            flow.editing = ref
            view.letter = {k: view.letter[k] for k in ("to", "subject", "body")}
            editor(flow, task)
            return
    if "prompt" in data:
        flow.pause(task, "google", "Google이 추가 확인을 요청했습니다.", prompt=data["prompt"])
    elif data.get("denied") or data.get("state") == "cancelled":
        flow.cancelled = True
    elif task.id == "search":
        view.search = data
        if not data["mail_result"]["items"] and len(view.tasks) > 1:
            flow.issue = "조건에 맞는 메일이 없어 후속 작업을 중단했습니다."
    else:
        view.outcome = data
        if data.get("state") != "accepted" or not data.get("receipt"):
            flow.issue = data.get("reason") or "발송 접수를 확인할 수 없습니다. 보낸편지함을 먼저 확인하세요."
