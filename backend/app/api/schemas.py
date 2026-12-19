import re
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator, model_validator

from ..agents.report import report_request


class Citation(BaseModel):
    id: str
    document_id: str
    title: str
    article: str
    location: str
    page: int
    effective_date: date
    revision: str
    source_type: Literal["example"]
    quote: str
    form_ref: str | None = None


class RagResult(BaseModel):
    status: Literal["supported", "insufficient", "conflict"]
    as_of: date
    answer: str
    citations: list[Citation] = Field(default_factory=list)


class ChatRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"text": "가상의 팀 워크숍 이름을 두 개 제안해 줘.", "example_only": True},
                {"text": "반차는 몇 시간 단위로 신청할 수 있어?", "example_only": True,
                 "mode": "rag", "as_of": "2026-08-01"},
            ]
        },
    )

    text: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
    example_only: StrictBool = Field(description="예시·가상 자료만 입력했는지 확인")
    previous_request_id: UUID | None = None
    mode: Literal["auto", "chat", "rag", "report"] = "chat"
    preview: StrictBool = False
    ai_draft: StrictBool = False
    as_of: date | None = None

    @field_validator("as_of", mode="before")
    @classmethod
    def check_date_format(cls, value):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
            raise ValueError("기준일은 YYYY-MM-DD 형식으로 입력해 주세요.")
        return value

    @model_validator(mode="after")
    def resolve_date(self):
        if self.mode not in ("rag", "auto"):
            if self.as_of is not None:
                raise ValueError("기준일은 사내규정 모드에서만 사용할 수 있습니다.")
            return self
        # 사내규정 탭에서도 작성 요청에 포함된 발생일·신청일은 규정 검색 기준일과 별개다.
        if self.mode == "auto":
            return self
        if report_request(self.text):
            return self
        dates = re.findall(r"(\d{4})[-./년]\s*(\d{1,2})[-./월]\s*(\d{1,2})(?!\d)", self.text)
        for parts in dates:
            mentioned = date(*map(int, parts))
            if self.as_of and self.as_of != mentioned:
                raise ValueError("질문과 기준일을 하나의 날짜로 맞춰 주세요.")
            self.as_of = mentioned
        self.as_of = self.as_of or date(2026, 8, 1)
        return self


class ReportResult(BaseModel):
    template_id: UUID
    template_name: str
    file_id: UUID
    version: int
    download_url: str
    created_at: datetime
    expires_at: datetime


class ReportValues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pending_id: UUID | None = None
    action: Literal["update", "preview", "finalize"] = "update"
    values: dict[str, Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=10000)]] = Field(
        max_length=100
    )


class ReportField(BaseModel):
    key: str
    label: str
    kind: str = "text"
    options: list[str] = Field(default_factory=list)
    hint: str = ""
    required: bool = False


class ReportPreview(BaseModel):
    name: str
    fields: list[ReportField]
    blocks: list[dict]
    values: dict[str, str]
    suggestions: dict[str, str]
    required: list[str]
    ai_fields: list[str] = Field(default_factory=list)
    ai_notice: str = ""

    def has_content(self) -> bool:
        return bool(self.ai_fields) or any(self.values.values())


class ReportTemplate(BaseModel):
    id: UUID
    name: str
    fields: list[str]


class TemplateList(BaseModel):
    templates: list[ReportTemplate]
    errors: list[str] = Field(default_factory=list)


class WorkflowReply(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    pending_id: UUID
    action: Literal["continue", "preview", "approve", "edit", "cancel", "allow", "deny", "save", "select", "revise"]
    instruction: str = Field(default="", max_length=4000)
    to: str = Field(default="", max_length=254)
    subject: str = Field(default="", max_length=180)
    body: str = Field(default="", max_length=20000)
    template: str = Field(default="", max_length=255)
    example_only: StrictBool = False


class Task(BaseModel):
    id: str
    agent: str
    label: str
    expected: str
    depends_on: list[str]
    inputs: dict[str, str] = Field(default_factory=dict)
    status: str = "queued"
    evidence: str | None = None


class WorkflowView(BaseModel):
    expense: dict | None = None
    tasks: list[Task] = Field(default_factory=list)
    form_result: RagResult | None = None
    pending: dict | None = None
    search: dict | None = None
    letter: dict | None = None
    outcome: dict | None = None
    report_request_id: UUID | None = None
    review: dict | None = None


class ChatResult(BaseModel):
    request_id: UUID = Field(default_factory=uuid4)
    status: Literal["processing", "waiting_input", "waiting_approval", "completed", "partial", "cancelled", "failed"] = "processing"
    workflow: WorkflowView | None = None
    answer: str | None = None
    error: str | None = None
    rag_result: RagResult | None = None
    missing_fields: list[str] = Field(default_factory=list)
    report_result: ReportResult | None = None
    report_preview: ReportPreview | None = None
