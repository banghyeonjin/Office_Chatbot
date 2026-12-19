"""채팅 미리보기와 Word 저장에 같은 서식 및 입력 규칙을 적용한다."""

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from docx.table import Table

from ..api.schemas import ReportField, ReportPreview
from ..storage import artifacts
from .html_template import control_marker, html_root
from .report import Draft, MARKER, blank_fields, document, marked_fields


def describe_html(draft: Draft, source: bytes, fields: dict[str, ReportField]):
    root = html_root(source)
    code = root.xpath("//form/@data-form | //meta[@name='form-code']/@content")
    draft.form_code = code[0] if code else ""
    labels = {el.get("for"): el.text_content().strip() for el in root.xpath("//label[@for]")}
    for node in root.body.xpath(".//input | .//textarea | .//select"):
        if node.xpath("ancestor-or-self::*[@hidden or self::template or self::noscript]"):
            continue
        match = MARKER.fullmatch(control_marker(node))
        if not match or match[1].strip() not in fields:
            continue
        item = fields[match[1].strip()]
        kind = node.get("type", "text").lower() if node.tag == "input" else node.tag
        item.required |= "required" in node.attrib or node.get("aria-required") == "true"
        label = node.get("aria-label") or labels.get(node.get("id"))
        left = node.xpath("ancestor::td[1]/preceding-sibling::*[1][self::th or self::td]")
        if not label and left and not left[0].xpath(".//input | .//textarea | .//select"):
            label = left[0].text_content()
        if not label and kind not in ("checkbox", "radio"):
            parent = node.getparent()
            before = node.getprevious()
            label = (before.tail if before is not None else parent.text) or ""
            if parent.tag == "label":
                label = parent.text_content()
        if label and label.strip() and len(label) <= 80:
            item.label = label.strip().rstrip("：:").strip() or item.key
        hint = node.get("placeholder", "")
        if hint and "{{" not in hint:
            item.hint = hint[:100]
        if kind in ("date", "number", "textarea", "checkbox", "radio", "select"):
            item.kind = kind
        if kind in ("checkbox", "radio"):
            option = node.get("value") or (node.tail or "").strip() or "선택"
            if option not in item.options:
                item.options.append(option)
        if kind == "select":
            item.options = [o.text_content().strip() for o in node.xpath(".//option")
                            if o.get("value") != "" and "disabled" not in o.attrib]


def layout(doc):
    # 변환된 Word의 순서를 따라 텍스트와 셀만 전달한다. 원본 HTML은 브라우저에서 실행하지 않는다.
    for part in doc.iter_inner_content():
        if isinstance(part, Table):
            rows = []
            merged = {}
            for row in part.rows:
                cells = []
                current = set()
                for cell in row.cells:
                    node = cell._tc
                    if node not in merged:
                        merged[node] = {"text": cell.text.strip(), "span": 1, "height": 1}
                        cells.append(merged[node])
                    elif node not in current:
                        merged[node]["height"] += 1
                    elif cells and cells[-1] is merged[node]:
                        merged[node]["span"] += 1
                    else:
                        continue
                    current.add(node)
                rows.append(cells)
            yield {"kind": "table", "rows": rows}
        elif part.text.strip():
            style = part.style.name if part.style else ""
            kind = "title" if style in ("Title", "Heading 1") else "heading" if style.startswith("Heading") else "text"
            yield {"kind": kind, "text": part.text.strip()}


def prepare(session: str, draft: Draft) -> bool:
    source = artifacts.original_file(session, draft.template["id"])
    if not source:
        return False
    ext = Path(draft.template["name"]).suffix.lower()
    doc = document(source, ext)
    fields = {key: ReportField(key=key, label=key, required=key.endswith("*") or key.startswith("*"))
              for key in draft.template["fields"]}
    if ext in (".html", ".htm"):
        describe_html(draft, source, fields)
    if not marked_fields(doc):
        blank_fields(doc, {key: "{{" + key + "}}" for key in fields})
    draft.blocks = list(layout(doc))
    draft.fields = list(fields.values())
    for item in draft.fields:
        if item.label.endswith("*") or item.label.startswith("*"):
            item.required = True
            item.label = item.label.strip("* ").strip() or item.key
        if item.kind == "text" and re.search(r"본문|개요|내용|사유|요약|계획|실적|비고|상세|의견", item.label):
            item.kind = "textarea"
        if item.kind == "text" and item.label in ("작성일", "신청일", "작성일자", "신청일자"):
            item.kind = "date"
    for line in draft.lines:
        match = re.fullmatch(r"([^:：]+)[:：](.*)", line)
        if match:
            candidates = [item for item in draft.fields if item.label == match[1].strip()]
            if len(candidates) == 1:
                draft.values.setdefault(candidates[0].key, match[2].strip())
    return True


def benefit_fields(values: dict, auto: dict, required: set, rules: str):
    """HG-BN-01에 기재된 경조금 기준이 있을 때만 금액과 기한을 제안한다."""
    required.update(("name", "type", "relation", "event_date"))
    event = values.get("type", "")
    relation = values.get("relation", "")
    if relation == "본인":
        auto["target_name"] = values.get("name", "")
    if event and event != "사망":
        auto["wreath"] = "해당 없음"
    if event == "출산":
        required.add("birth_order")
    if "60일 이내" in rules and values.get("event_date"):
        try:
            day = date.fromisoformat(values["event_date"])
            auto["deadline"] = (day + timedelta(days=60)).isoformat()
        except (ValueError, OverflowError):
            pass
    category = values.get("birth_order", "") if event == "출산" else relation
    if event == "회갑·칠순" and relation == "부모":
        match = re.search(r"부모 회갑·칠순\s+(\d{1,5})만", rules)
        if match:
            auto["amount"] = str(int(match[1]) * 10000)
    elif event in ("결혼", "출산", "사망") and category:
        section = re.search(event + r"\s*[:：]\s*([^/.\n]+)", rules)
        if section:
            target = category.replace("배우자의 부모", "배우자 부모")
            for targets, amount in re.findall(r"([^:,]+?)\s+(\d{1,5})만", section[1]):
                if target == targets.strip() or target in targets.strip().split("·"):
                    auto["amount"] = str(int(amount) * 10000)


def preview(draft: Draft, changes: dict[str, str]) -> ReportPreview:
    values = {**draft.values, **changes}
    required = {f.key for f in draft.fields if f.required}
    auto = {}
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    by_label = {f.label: values.get(f.key, "") for f in draft.fields}
    name = next((by_label.get(label) for label in ("성명", "작성자", "신청인", "이름", "작성자 성명", "신청인 성명")
                 if by_label.get(label)), values.get("name", ""))
    facts = [(key, value) for key, value in by_label.items()
             if key.replace(" ", "") in ("주제", "업무내용", "이번주업무", "내용", "실적", "성과", "진행상황",
                                         "계획", "다음주계획", "이슈", "요청사항", "목적", "결과") and value]
    for item in draft.fields:
        if item.label in ("작성일", "신청일", "작성일자", "신청일자") or item.key == "written_at":
            auto[item.key] = today
        elif item.key == "signer" or item.label in ("신청인", "신청인 성명", "작성자 성명"):
            auto[item.key] = name
        elif item.label in ("제목", "보고서 제목", "문서 제목"):
            auto[item.key] = " · ".join(filter(None, [Path(draft.template["name"]).stem, by_label.get("주제")]))
        elif item.label in ("요약", "업무 요약", "보고 요약", "개요"):
            auto[item.key] = "\n".join(f"{key} · {value.splitlines()[0]}" for key, value in facts)[:500]
        elif item.label in ("본문", "보고 내용", "보고내용", "상세 내용", "보고서 내용") and facts:
            auto[item.key] = "\n\n".join(f"{i}. {key}\n{value}" for i, (key, value) in enumerate(facts, 1))[:10000]
    if draft.form_code == "HG-BN-01":
        rules = "\n".join(b.get("text", "") for b in draft.blocks)
        benefit_fields(values, auto, required, rules)
    if draft.form_code.startswith("HG-"):
        auto["doc_no"] = draft.reference
        if values.get("hire_date"):
            try:
                hired = date.fromisoformat(values["hire_date"])
                as_of = date.fromisoformat(values.get("written_at", today))
                if hired <= as_of:
                    months = ((as_of.year - hired.year) * 12 + as_of.month - hired.month
                              - int(as_of.day < hired.day))
                    auto["tenure"] = f"{months // 12}년 {months % 12}개월"
            except ValueError:
                pass
    if draft.form_code == "HG-HR-01" and values.get("start") and values["start"] == values.get("end"):
        days = {"연차(1일)": "1", "반차(4시간)": "0.5", "반반차(2시간)": "0.25"}.get(values.get("unit"))
        if days:
            auto["days"] = days
            auto["this"] = values.get("days", days)
    auto.update(draft.ai_values)
    # 사용자가 직접 비운 자동값도 유지한다.
    keys = draft.template["fields"]
    suggestions = {k: v for k, v in auto.items() if k in keys and k not in values and v}
    return ReportPreview(name=draft.template["name"], fields=draft.fields, blocks=draft.blocks,
                         values=values, suggestions=suggestions, required=[k for k in keys if k in required],
                         ai_fields=[k for k in draft.ai_values if k in suggestions], ai_notice=draft.ai_notice)
