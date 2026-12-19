"""Resolve authorized references, keeping Gmail metadata out of model prompts."""
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zipfile import BadZipFile

from lxml.etree import XMLSyntaxError

from ..agents import gmail, report, report_preview
from ..storage import artifacts
from .state import Flow


def read_material(name: str, data: bytes):
    extension = Path(name).suffix.lower()
    try:
        if extension == ".docx":
            report.check_archive(data)
            doc = report.document(data, extension)
            text = "\n".join(p.text for p in report.paragraphs(doc))
        elif extension == ".txt":
            text = data.decode("utf-8-sig")
        else:
            raise ValueError
    except (BadZipFile, KeyError, XMLSyntaxError, UnicodeError, RuntimeError, TypeError, AttributeError, IndexError):
        raise ValueError from None
    if not text.strip() or report.INVALID_TEXT.search(text):
        raise ValueError
    return text.strip()


def attachment(flow: Flow):
    file = flow.result.report_result
    if file:
        return gmail.Attachment(request_id=flow.view.report_request_id, file_id=file.file_id, version=file.version)


def source_text(flow: Flow):
    parts = []
    if rag := flow.result.rag_result:
        parts.append(rag.answer + "\n근거 · " + ", ".join(f"{c.article} ({c.page}쪽)" for c in rag.citations))
    if search := flow.view.search:
        found = search["mail_result"]
        items = found["items"]
        period = " ~ ".join(str(search["conditions"][k]) for k in ("start", "end") if search["conditions"].get(k))
        heading = f"받은메일 {len(items)}건" + (f" · {period}" if period else "")
        if found["more"] or found["omitted"]:
            heading += " (일부 결과)"
        parts.append(heading + "\n" + "\n".join("- " + item["subject"][:180] for item in items))
    return "\n\n".join(parts)[:10000]


def apply_leave_details(draft: report.Draft, text: str):
    """Use only explicit leave units and unambiguous calendar dates, keeping edits."""
    fields = {item.key: item for item in draft.fields}
    units = set(re.findall(r"반반차|반차|연차", text))
    if "연차" in units and len(units) > 1:
        units.remove("연차")
    if "unit" in fields and len(units) == 1:
        unit = units.pop()
        options = [option for option in fields["unit"].options if option.startswith(unit)]
        if len(options) == 1:
            draft.values.setdefault("unit", options[0])
    dates = re.findall(r"\d{4}[-./년]\s*\d{1,2}[-./월]\s*\d{1,2}일?|오늘|내일|모레", text)
    if not dates or len(dates) > 2:
        return
    today = datetime.now(gmail.KST).date()
    relative = {"오늘": 0, "내일": 1, "모레": 2}
    try:
        parsed = [today + timedelta(days=relative[d]) if d in relative else
                  date(*map(int, re.findall(r"\d+", d))) for d in dates]
    except ValueError:
        return
    if len(parsed) == 2 and (parsed[0] > parsed[1] or not re.search(r"부터|까지|[~∼]", text)):
        return
    for key, day in (("start", parsed[0]), ("end", parsed[-1])):
        if key in fields:
            draft.values.setdefault(key, day.isoformat())


def prepare_report(session: str, flow: Flow):
    _, *lines = flow.request.text.splitlines()
    # Treat the file as data, never as a routing instruction or recipient.
    draft = report.select_template(session, "\n".join([flow.template, *lines]))
    if not draft or not report_preview.prepare(session, draft):
        return None
    draft.reference = "예시-" + flow.result.request_id.hex[:10].upper()
    if draft.form_code == "HG-HR-01":
        apply_leave_details(draft, flow.command)
    source = "\n\n".join(filter(None, [source_text(flow), flow.material]))
    if flow.material:
        by_label = {field.label: field.key for field in draft.fields}
        for line in flow.material.splitlines():
            matched = re.fullmatch(r"([^:：]+)[:：](.*)", line)
            if matched and (key := by_label.get(matched[1].strip())):
                draft.values.setdefault(key, matched[2].strip())
    if source:
        # Fill the most specific matching section once. Keep other fields available for editing.
        body_keys = ("본문", "상세내용", "보고서내용", "보고내용", "주요내용", "업무내용", "내용", "조사결과",
                     "조회결과", "분석내용", "동향", "개요", "요약", "body", "content", "summary")
        targets = {}
        for field in draft.fields:
            key = report.normalized(field.label)
            if field.kind not in ("text", "textarea") or field.key in draft.values:
                continue
            if key in body_keys:
                targets.setdefault(key, field.key)
            elif key in ("근거", "적용규정", "규정근거", "관련규정") and flow.result.rag_result:
                draft.values[field.key] = flow.result.rag_result.answer
        if targets:
            target = targets[min(targets, key=body_keys.index)]
            draft.source_key = target
            draft.values[target] = source if len(source) <= 10000 else source[:9970] + "\n… (일부 생략, 원문 확인 필요)"
    return draft


def recipient(flow: Flow):
    text = flow.command
    if flow.view.search and re.search(r"(최근|최신|마지막).*발신자", text):
        found = flow.view.search["mail_result"]
        items = found["items"]
        if (items and not found["more"] and not found["omitted"] and
                (len(items) == 1 or items[0]["received_ms"] > items[1]["received_ms"])):
            return items[0]["address"]
        return ""
    addresses = gmail.ADDRESS.findall(text)
    if len(addresses) == 1 and not re.search(r"보낸|발신|제외|말고|아닌", text):
        return addresses[0]
    return ""


def verify_file(session: str, flow: Flow):
    ref = attachment(flow)
    if ref:
        row = artifacts.download(session, ref.request_id, ref.file_id)
        return bool(row and row["content"] and row["name"] == flow.result.report_result.template_name)
    return False
