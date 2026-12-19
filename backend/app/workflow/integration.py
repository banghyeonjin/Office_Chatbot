"""Check output evidence before dispatching dependent work and before closing a turn."""
from ..api.schemas import Task
from ..storage import actions
from .context import attachment, verify_file
from .state import Flow


def evidence(session: str, flow: Flow, task: Task):
    result, view = flow.result, flow.view
    if task.id == "expense" and view.expense:
        return "사업계획" if view.expense["plan"] else "지출결의 초안"
    if task.id == "chat" and result.answer:
        return "answer"
    if task.id in ("rag", "form"):
        rag = result.rag_result if task.id == "rag" else view.form_result
        if rag and rag.status == "supported" and rag.answer and rag.citations:
            return ", ".join(c.id for c in rag.citations)
    if task.id == "search" and view.search:
        count = len(view.search["mail_result"]["items"])
        if count or len(view.tasks) == 1:
            return f"{count}건"
    if task.id in ("report", "reuse") and verify_file(session, flow):
        file = result.report_result
        return f"{file.file_id} v{file.version}"
    if task.id == "draft" and view.letter and view.letter.get("body"):
        return "letter"
    if task.id == "send" and view.letter and view.outcome:
        preview, receipt = view.letter, view.outcome
        row = actions.get(*actions.identity(session, flow.account_email), preview["id"])
        ref = attachment(flow)
        file = preview["attachment"]
        if (row["state"] == receipt["state"] == "accepted" and row["receipt"] == receipt["receipt"]
                and row["id"] == receipt["id"] and row["version"] == receipt["version"] == preview["version"]
                and ((not ref and not file) or (ref and file and all(
                    file.get(k) == v for k, v in ref.model_dump(mode="json").items())))):
            return row["receipt"]
    return None


def finish(flow: Flow):
    result, view = flow.result, flow.view
    lines, done, missing = [], [], []
    for task in view.tasks:
        if task.status == "completed" and task.evidence:
            done.append(task.id)
            if task.id == "expense":
                info = view.expense
                lines.append("계정별 사업계획을 확인해 주세요." if info["plan"] else
                             "지출결의서 초안을 작성했습니다. 아래에서 내용을 확인하고 증빙을 첨부해 주세요. 아직 상신하지 않았습니다.")
            if task.id == "chat":
                lines.append(result.answer)
            if task.id == "rag":
                lines.append(result.rag_result.answer)
            if task.id == "form":
                lines.append(view.form_result.answer)
            if task.id == "search":
                lines.append(f"받은메일 검색 결과는 {task.evidence}입니다.")
            if task.id in ("report", "reuse"):
                lines.append(f"{result.report_result.template_name} 서식의 Word 파일을 확인했습니다.")
            if task.id == "draft":
                lines.append("메일 초안을 작성했습니다. 발송하지 않았습니다.")
            if task.id == "send":
                lines.append(f"Gmail이 발송을 접수했습니다. 접수 ID · {task.evidence}")
        else:
            missing.append(task.id)
            if task.status == "queued":
                task.status = "blocked"
    if flow.cancelled:
        result.status = "cancelled"
        lines.append("남은 작업을 취소했습니다.")
    elif missing or flow.issue or not done:
        result.status = "partial" if done else "failed"
        lines.append(flow.issue or "필요한 결과를 확인하지 못해 작업을 중단했습니다.")
    else:
        result.status = "completed"
    view.review = {"completed": done, "missing": missing, "reason": flow.issue or None}
    result.answer = "\n\n".join(lines)
    result.report_preview = None
    result.missing_fields = []
    flow.draft = None
    flow.material = ""
    flow.previous = None
