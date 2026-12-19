"""A request-scoped checkpoint. Only WorkflowView is public."""
import re
from dataclasses import dataclass, field
from uuid import uuid4

from ..agents.report import Draft
from ..api.schemas import ChatRequest, ChatResult, Task, WorkflowView


@dataclass
class Flow:
    request: ChatRequest
    result: ChatResult
    previous: ChatResult | None
    view: WorkflowView = field(default_factory=WorkflowView)
    draft: Draft | None = None
    account_email: str | None = None
    editing: dict | None = None
    issue: str = ""
    cancelled: bool = False
    template: str = ""
    candidates: list[str] = field(default_factory=list)
    policy_text: str = ""
    search_text: str = ""
    material: str = ""

    def __post_init__(self):
        self.result.workflow = self.view

    @property
    def command(self):
        first, *other = self.request.text.splitlines()
        # Explicit continuations are part of the task, e.g. "그리고 팀장에게 메일로 보내줘".
        # Leave field values, quoted mail and free-form source text out of the planner.
        commands = [first.strip()]
        for line in other:
            if not re.match(r"^(?:그리고|이어서|그다음|그 다음|마지막으로|완성되면)\s+", line.strip()):
                break
            commands.append(line.strip())
        return " ".join(commands)

    def pause(self, task: Task, kind: str, question: str, **data):
        task.status = "waiting_approval" if kind in ("approve", "google") else "waiting_input"
        self.view.pending = {"id": uuid4(), "kind": kind, "task": task.id, **data}
        self.result.answer = question
        self.result.status = task.status
