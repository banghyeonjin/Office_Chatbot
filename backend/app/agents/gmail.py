"""5단계 단일 Gmail 업무. 검색과 작성은 승인·발송 경로를 호출하지 않는다."""

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .. import config
from ..adapters import gmail_mcp
from ..adapters.gmail_auth import Account, expire_access
from ..adapters.gmail_mcp import GmailError
from ..storage import actions, artifacts

KST = timezone(timedelta(hours=9))
MAX_SIZE = 10 * 1024 * 1024
ADDRESS = re.compile(r"[A-Za-z0-9_+%'-]+(?:\.[A-Za-z0-9_+%'-]+)*@[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?"
                     r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)+")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


class MailModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class Search(MailModel):
    example_only: StrictBool
    sender: str = Field(default="", max_length=250)
    topic: str = Field(default="", max_length=300)
    start: date | None = None
    end: date | None = None


class Ref(MailModel):
    id: UUID
    version: int = Field(ge=1, strict=True)


class Attachment(MailModel):
    request_id: UUID
    file_id: UUID
    version: Literal[1]


class Compose(MailModel):
    example_only: StrictBool
    to: str = Field(default="", max_length=254)
    subject: str = Field(default="", max_length=180)
    body: str = Field(min_length=1, max_length=20000)
    attachment: Attachment | None = None
    previous: Ref | None = None


class Decision(Ref):
    action: Literal["approve", "cancel", "edit", "check"]
    example_only: StrictBool = False


@dataclass(frozen=True)
class Preview:
    connection: str
    draft: Compose
    digest: str
    expires: float


waiting: dict[str, Preview] = {}


def cleanup():
    for key, item in list(waiting.items()):
        if item.expires <= monotonic():
            waiting.pop(key, None)


def validate(example_only, *parts):
    if not example_only:
        raise GmailError("example")
    for text in parts:
        if CONTROL.search(text) or any(secret and secret in text for secret in (
                config.OPENAI_API_KEY, config.GMAIL_CLIENT_SECRET)):
            raise GmailError("blocked")


async def search(account: Account, body: Search):
    validate(body.example_only, body.sender, body.topic)
    start, end = body.start, body.end
    sender, topic = body.sender, body.topic
    # 직접 지정한 검색 조건을 우선한다. 기간 경계는 한국 시간 자정 기준이다.
    period = re.match(r"^(지난주|이번주|이번 주|지난 주|어제|오늘)\s*", topic)
    if period and not start and not end:
        today = datetime.now(KST).date()
        word = period[1].replace(" ", "")
        if word in ("어제", "오늘"):
            start = end = today - timedelta(days=int(word == "어제"))
        else:
            start = today - timedelta(days=today.weekday() + (7 if word == "지난주" else 0))
            end = start + timedelta(days=6)
        topic = topic[period.end():]
    author = re.match(r"^(\S+?)(?:이|가|님이|에서)\s*보낸\s+", topic)
    if author and not sender:
        sender, topic = author[1], topic[author.end():]
    topic = re.sub(r"\s*(?:메일(?:을)?\s*)?(?:찾아|검색해|보여)\s*(?:줘|주세요)?[.!?]*$", "", topic).strip()
    if (start and end and start > end) or end == date.max:
        raise GmailError("period")
    if not any((start, end, sender, topic)):
        raise GmailError("conditions")
    terms = []
    for prefix, value in [("from:", sender), ("", topic)]:
        if value:
            if re.search(r'["\\\r\n]', value):
                raise GmailError("conditions")
            terms.append(f'{prefix}"{value}"')
    if start:
        terms.append("after:" + str(int(datetime.combine(start, datetime.min.time(), KST).timestamp()) - 1))
    if end:
        day = end + timedelta(days=1)
        terms.append("before:" + str(int(datetime.combine(day, datetime.min.time(), KST).timestamp())))
    args = {"query": "in:inbox " + " ".join(terms), "pageSize": 20, "view": "THREAD_VIEW_MINIMAL"}
    conditions = {"sender": sender, "topic": topic, "start": start, "end": end}
    return await execute(account, Operation("search", args, conditions=conditions))


def attachment(session: str, ref: Attachment | None):
    if not ref:
        return None, None
    row = artifacts.download(session, ref.request_id, ref.file_id)
    if not row or ref.version != 1:
        raise GmailError("file")
    content = row["content"]
    name = "[예시] " + Path(row["name"]).stem + ".docx"
    if len(content) > MAX_SIZE or CONTROL.search(name) or "\r" in name or "\n" in name:
        raise GmailError("file")
    return {"name": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            **ref.model_dump(mode="json")}, content


def fingerprint(account, draft, file):
    data = [account.email, account.connection, draft.model_dump(mode="json"), file]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def compose(session: str, body: Compose, account: Account | None, *, preview: bool):
    validate(body.example_only, body.to, body.subject, body.body)
    if any(c in body.to + body.subject for c in "\r\n"):
        raise GmailError("blocked")
    file, _ = attachment(session, body.attachment)
    if not preview:
        subject = body.subject or (file["name"][:-5] + " 전달" if file else body.body.splitlines()[0][:60])
        text = body.body if body.body.startswith("안녕하세요") else f"안녕하세요.\n\n{body.body}\n\n감사합니다."
        if len(text) > 20000:
            raise GmailError("length")
        return {"subject": subject, "body": text}
    if not account or not account.send:
        raise GmailError("permission")
    if not ADDRESS.fullmatch(body.to):
        raise GmailError("address")
    if not body.subject:
        raise GmailError("subject")
    cleanup()
    digest = fingerprint(account, body, file)
    lookup = lookup_hash(body.to, body.subject)
    action, version = actions.preview(*actions.identity(session, account.email), digest, lookup, body.previous)
    waiting[action] = Preview(account.connection, body, digest, monotonic() + 900)
    return {"id": action, "version": version, "sender": account.email, "to": body.to,
            "subject": body.subject, "body": body.body, "attachment": file}


class Confirmation(MailModel):
    id: UUID
    choice: Literal["ALLOW_ONCE", "DENY_ONCE"]


@dataclass
class Operation:
    kind: str
    arguments: dict
    conditions: dict | None = None
    row: dict | None = None
    draft: Compose | None = None
    pages: int = 1


@dataclass
class Challenge:
    connection: str
    operation: Operation
    state: str
    expires: float


challenges: dict[str, Challenge] = {}


def discard(connection=None):
    for key, challenge in list(challenges.items()):
        if challenge.connection == connection or challenge.expires <= monotonic():
            challenges.pop(key, None)
            if challenge.operation.kind == "send":
                actions.transition(challenge.operation.row, "cancelled")
    if connection:
        for key, item in list(waiting.items()):
            if item.connection == connection:
                waiting.pop(key, None)


def lookup_hash(address, subject):
    return hashlib.sha256((address.casefold() + "\n" + subject).encode()).hexdigest()


def messages(data):
    for thread in data.get("threads", []):
        for message in thread.get("messages", []):
            yield thread, message


def search_result(data, conditions):
    items = []
    partial = bool(data.get("nextPageToken"))
    for thread, message in messages(data):
        if "INBOX" not in message.get("labelIds", []):
            continue
        address = parseaddr(message.get("sender", ""))[1]
        names = {item["emailAddress"]: item["displayName"] for item in message.get("addressDisplayNames", [])}
        sender = f"{names[address]} <{address}>" if address in names else message.get("sender", "")
        if conditions["sender"].casefold() not in sender.casefold():
            continue
        # 검색은 대화 단위다. 같은 대화의 다른 답장을 검색어에 맞은 메일로 오인하지 않는다.
        if conditions["topic"] and thread.get("messageCount", len(thread.get("messages", []))) > 1:
            visible = message.get("subject", "") + " " + message.get("snippet", "")
            if conditions["topic"].casefold() not in visible.casefold():
                partial = True
                continue
        stamp = int(message.get("internalDate") or datetime.fromisoformat(message["date"]).timestamp() * 1000)
        day = datetime.fromtimestamp(stamp / 1000, KST).date()
        if (conditions["start"] and day < conditions["start"]) or (conditions["end"] and day > conditions["end"]):
            continue
        items.append({"id": message["id"], "thread_id": thread["id"], "sender": sender,
                      "address": address, "subject": message.get("subject") or "(제목 없음)", "received_ms": stamp})
    items.sort(key=lambda item: item["received_ms"], reverse=True)
    partial |= any(t.get("messageCount", 0) > len(t.get("messages", [])) for t in data.get("threads", []))
    return {"mail_result": {"items": items[:20], "more": partial or len(items) > 20,
                            "omitted": data.get("omittedContent", {}).get("omittedReasonCounts", [])},
            "conditions": conditions}


def send_arguments(session, account, row, draft):
    file, content = attachment(session, draft.attachment)
    if fingerprint(account, draft, file) != row["digest"]:
        raise GmailError("file")
    args = {"to": [draft.to], "subject": draft.subject, "body": draft.body, "includeSignature": False}
    if file:
        args["attachments"] = [{"filename": file["name"], "content": base64.b64encode(content).decode(),
                                "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}]
    return args


async def send_expense_pdf(account, notice, filename, content, challenge=None):
    """Only the committed expense dispatcher supplies these immutable fields."""
    validate(True, notice["to"], notice["subject"], notice["body"], filename)
    if not account.send or notice["sender"] != account.email or not ADDRESS.fullmatch(notice["to"]):
        raise GmailError("permission")
    args = {"to": [notice["to"]], "subject": notice["subject"], "body": notice["body"],
            "includeSignature": False, "attachments": [{"filename": filename, "mimeType": "application/pdf",
            "content": base64.b64encode(content).decode()}]}
    return await gmail_mcp.call(account.token, "send_message", args, state=challenge,
                                choice="ALLOW_ONCE" if challenge else None)


def status(row, reason=None):
    return {"id": row["id"], "version": row["version"], "state": row["state"],
            "receipt": row["receipt"], "reason": reason}


def sent_candidates(data, row):
    # 공식 send_message는 지정 Message-ID를 받지 않는다. 유사 메일은 접수 증거로 확정하지 않는다.
    matches = []
    for _, message in messages(data):
        if "SENT" not in message.get("labelIds", []):
            continue
        if any(lookup_hash(address, message.get("subject", "")) == row["lookup_digest"]
               for address in message.get("toRecipients", [])):
            matches.append(message["id"])
    note = "같은 수신자와 제목의 접수 후보 ID · " + ", ".join(matches[:3]) if matches else "일치하는 접수 후보가 없습니다."
    return status(row, note + " Gmail 보낸편지함에서 실제 발송 여부를 확인하세요.")


async def execute(account, op, state=None, choice=None):
    tool = "send_message" if op.kind == "send" else "search_threads"
    try:
        data = await gmail_mcp.call(account.token, tool, op.arguments, state=state, choice=choice)
    except gmail_mcp.Approval as prompt:
        if state:
            if op.kind == "send":
                return status(actions.transition(op.row, "cancelled"), "추가 승인이 반복되어 중단했습니다.")
            raise GmailError("policy") from None
        if op.kind == "send":
            op.row = actions.transition(op.row, "confirming")
            op.arguments = {}  # 승인 시 동일한 Word 파일을 다시 읽고 원래 해시와 대조한다.
        key = str(uuid4())
        challenges[key] = Challenge(account.connection, op, prompt.state, monotonic() + 600)
        return {"prompt": {"id": key, "tool": tool, **prompt.prompt}}
    except GmailError as exc:
        if exc.code == "auth":
            expire_access(account)
        if choice == "DENY_ONCE":
            return {"denied": True}
        if op.kind == "check":
            return status(op.row, "접수 기록 조회에 실패했습니다. Gmail 보낸편지함을 확인하세요.")
        if op.kind != "send":
            raise
        reason = exc.guidance()
        terminal = "unknown" if exc.code == "unknown" else "cancelled" if exc.code == "denied" else "failed"
        return status(actions.transition(op.row, terminal, reason=reason), reason)
    if choice == "DENY_ONCE":
        return {"denied": True}
    if op.kind == "search":
        try:
            found = search_result(data, op.conditions)
        except (AttributeError, KeyError, TypeError, ValueError, OSError, OverflowError):
            raise GmailError("unknown") from None
        if not found["mail_result"]["items"] and data.get("nextPageToken") and op.pages < 3:
            op.pages += 1
            op.arguments["pageToken"] = data["nextPageToken"]
            page = await execute(account, op)
            if "mail_result" in page:
                page["mail_result"]["omitted"] += found["mail_result"]["omitted"]
            return page
        return found
    if op.kind == "check":
        return sent_candidates(data, op.row)
    if isinstance(data.get("id"), str) and data["id"]:
        return status(actions.transition(op.row, "accepted", data["id"]))
    reason = "Google 응답에 접수 ID가 없습니다. 재발송하지 말고 접수 기록을 조회하세요."
    return status(actions.transition(op.row, "unknown", reason=reason), reason)


async def confirm(session, account, body: Confirmation):
    key = str(body.id)
    challenge = challenges.get(key)
    if not challenge or challenge.connection != account.connection or challenge.expires <= monotonic():
        raise GmailError("challenge")
    op = challenge.operation
    if op.kind == "send":
        if body.choice == "DENY_ONCE":
            challenges.pop(key)
            # 사용자가 거절한 메일이나 첨부를 다시 전송하지 않고 대기 중인 작업을 종료한다.
            return status(actions.transition(op.row, "cancelled"))
        op.arguments = send_arguments(session, account, op.row, op.draft)
        op.row = actions.transition(op.row, "resuming")
    challenges.pop(key)
    return await execute(account, op, challenge.state, body.choice)


async def decide(session: str, account: Account, decision: Decision):
    key = str(decision.id)
    row = actions.get(*actions.identity(session, account.email), key)
    if row["version"] != decision.version:
        raise actions.Conflict
    if decision.action == "check":
        if row["state"] in ("sending", "resuming") and row["worker"] != actions.WORKER:
            row = actions.transition(row, "unknown")
        if row["state"] == "unknown":
            return await execute(account, Operation("check", {"query": "in:sent", "pageSize": 20}, row=row))
        return status(row)
    if row["state"] != "preview":
        raise actions.Conflict
    if decision.action in ("edit", "cancel"):
        state = "editing" if decision.action == "edit" else "cancelled"
        changed = actions.transition(row, state)
        waiting.pop(key, None)
        return status(changed)

    validate(decision.example_only)
    item = waiting.get(key)
    if not item or item.expires <= monotonic() or item.connection != account.connection or not account.send:
        raise GmailError("expired")
    args = send_arguments(session, account, row, item.draft)
    row = actions.transition(row, "sending")
    waiting.pop(key, None)
    return await execute(account, Operation("send", args, row=row, draft=item.draft))
