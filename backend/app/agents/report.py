import re
import unicodedata
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError

from ..storage import artifacts
from .html_template import html_document

if TYPE_CHECKING:
    from ..api.schemas import ReportField

NOT_READY = "아직 관련 보고서가 준비되지 않았습니다"
MAX_SIZE = 10 * 1024 * 1024
MARKER = re.compile(r"\{\{\s*([^{}\r\n]{1,80}?)\s*\}\}")
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def check_archive(content: bytes) -> None:
    with ZipFile(BytesIO(content)) as archive:
        files = archive.infolist()
        if len(files) > 1000 or sum(f.file_size for f in files) > 50 * 1024 * 1024:
            raise ValueError("압축 해제 후 서식 크기가 너무 큽니다.")
        if "word/document.xml" not in archive.namelist():
            raise ValueError("Word 문서 본문이 없습니다.")
        for item in files:
            path = item.filename.lower()
            if item.flag_bits & 1 or path.endswith(".bin") or path.startswith("word/embeddings/"):
                raise ValueError("암호화, 매크로 또는 삽입 개체가 있는 서식은 지원하지 않습니다.")
            if path.endswith((".xml", ".rels")):
                data = archive.read(item).replace(b"\x00", b"").lower()
                if b"<!doctype" in data or b"<!entity" in data or b"macroenabled" in data:
                    raise ValueError("지원하지 않는 Word 문서 형식입니다.")
                if path.endswith(".rels") and re.search(rb'targetmode\s*=\s*["\']external', data):
                    raise ValueError("외부 연결을 제거한 서식을 올려 주세요.")


def paragraphs(doc):
    for part in doc.part.package.parts:
        if str(part.partname) == "/word/document.xml" or re.fullmatch(r"/word/(header|footer)\d+\.xml", str(part.partname)):
            for element in part.element.iter(qn("w:p")):
                yield Paragraph(element, part)


def marked_fields(doc, values: dict[str, str] | None = None) -> list[str]:
    """서로 다른 글꼴이나 굵기로 나뉜 표시도 단락 단위로 찾아 해당 범위만 교체한다."""
    fields = {}
    for paragraph in paragraphs(doc):
        runs = paragraph.runs
        text = "".join(run.text for run in runs)
        matches = list(MARKER.finditer(text))
        plain = MARKER.sub("", text)
        if "{{" in plain or "}}" in plain:
            raise ValueError("중괄호를 닫고 항목명을 80자 이내로 작성해 주세요.")
        for match in matches:
            name = match[1].strip()
            if not name or name in ("__proto__", "constructor", "prototype"):
                raise ValueError("입력 항목의 이름을 확인해 주세요.")
            fields[name] = None
        if values is None or not matches:
            continue
        # 뒷부분부터 바꾸면 앞쪽 표시 위치는 변하지 않는다.
        for match in reversed(matches):
            offset = 0
            for run in runs:
                end = offset + len(run.text)
                if end > match.start() and offset < match.end():
                    before = run.text[:max(0, match.start() - offset)]
                    after = run.text[max(0, match.end() - offset):]
                    value = values[match[1].strip()] if offset <= match.start() else ""
                    run.text = before + value + after
                offset = end
    return list(fields)


def blank_fields(doc, values: dict[str, str] | None = None) -> list[str]:
    # 명시적 표시가 없는 서식에서만 '항목명 | 빈칸'과 '항목명:'을 인식한다.
    fields = []

    def add(label, paragraph):
        name = label.strip().rstrip(":：").strip()
        if not name or len(name) > 60 or name in ("__proto__", "constructor", "prototype"):
            return
        key = name
        index = 1
        while key in fields:
            index += 1
            key = f"{name} ({index})"
        fields.append(key)
        if values is not None:
            paragraph.add_run((" " if paragraph.text else "") + values[key])

    for paragraph in doc.paragraphs:
        if paragraph.text.strip().endswith((":", "：")):
            add(paragraph.text, paragraph)
    for table in doc.tables:
        for row in table.rows:
            cells = row.cells
            labels = [cell.text.strip() for cell in cells]
            for i in range(1, len(cells)):
                right = cells[i]
                if labels[i - 1] and not labels[i] and not right.tables:
                    add(labels[i - 1], right.paragraphs[0])
    return fields


def document(content: bytes, extension: str):
    if extension in (".html", ".htm"):
        return html_document(content)
    if extension == ".txt":
        text = content.decode("utf-8-sig")
        if text.count("\n") + text.count("\r") > 20000:
            raise ValueError("텍스트 서식의 줄 수가 너무 많습니다.")
        doc = Document()
        for line in text.splitlines():
            if INVALID_TEXT.search(line):
                raise ValueError("UTF-8 텍스트 서식을 확인해 주세요.")
            doc.add_paragraph(line)
        return doc
    return Document(BytesIO(content))


def upload(session: str, filename: str, content: bytes) -> None:
    path = Path(unicodedata.normalize("NFC", filename.replace("\\", "/")))
    name, extension = path.stem.strip(), path.suffix.lower()
    if extension not in (".docx", ".txt", ".html", ".htm"):
        raise ValueError("DOCX 또는 UTF-8 TXT·HTML 파일만 등록할 수 있습니다.")
    if not name or len(name) > 120 or INVALID_TEXT.search(name):
        raise ValueError("파일 이름을 확인해 주세요.")
    if not content or len(content) > MAX_SIZE:
        raise ValueError("비어 있지 않은 10MB 이하 파일을 올려 주세요.")
    try:
        if extension == ".docx":
            check_archive(content)
        doc = document(content, extension)
        fields = marked_fields(doc) or blank_fields(doc)
    except (BadZipFile, KeyError, XMLSyntaxError, UnicodeError, RuntimeError, TypeError, AttributeError, IndexError):
        raise ValueError("파일 내용을 읽을 수 없습니다. 손상 여부와 형식을 확인해 주세요.") from None
    if not fields:
        raise ValueError("입력란이 없습니다. 작성할 위치에 {{항목명}}을 넣어 주세요.")
    if len(fields) > 100:
        raise ValueError("입력 항목이 100개를 초과합니다.")
    # 원본은 그대로 보관하고 생성 시마다 새 사본을 읽는다.
    artifacts.register(session, path.name, fields, content)


def report_request(text: str) -> bool:
    first = text.splitlines()[0]
    return bool(re.search(
        r"(보고서|보고문|신청서|정산서|리포트|report).*(작성|만들어|써|생성|출력|부탁|초안)"
        r"\s*(해|해\s*줘|해\s*주세요|줘|주세요|줄래|해줄래|해줘요|해주라|부탁해)?[.!?]*$"
        r"|\b(write|create|draft)\b.*\breport\b", first.strip(), re.I,
    ))


def normalized(name: str) -> str:
    name = re.sub(r"^[A-Za-z]+-[A-Za-z]+-\d+[_ -]+", "", name)
    name = re.sub(r"[\s_-]", "", unicodedata.normalize("NFC", name).casefold())
    return re.sub(r"(템플릿|서식|양식)$", "", name)


# Match the business transaction independently of the uploaded form's code and suffix.
# Each pattern selects a family of existing forms, never a file outside this session.
FORM_TOPICS = (
    (r"연차(?:휴가)?(?:사용)?|반반?차", r"연차(?:휴가)?(?:사용)?(?:신청서|보고서)|휴가신청서"),
    (r"^(?:휴가|(?:내일|오늘|모레)휴가)(?:를|사용|신청|서류|보고서)", r"(?:연차|경조|경조사)?휴가신청서"),
    (r"경조(?:사)?휴가|경조사(?:특별)?휴가", r"경조(?:사)?휴가신청서"),
    (r"경조(?:사)?금|축의금|부의금|조의금", r"경조(?:사)?금(?:지급)?신청서"),
    (r"교육비|수강료|학원비", r"(?:교육비|수강료)(?:지원)?신청서"),
    (r"출장비|여비정산|출장.*(?:경비|정산|비용|청구)", r"(?:출장비?|여비)정산(?:서|보고서)"),
    (r"출장(?!비|.*(?:경비|정산|비용|청구))", r"(?:국내|해외)?출장신청서"),
    (r"재택|유연근무|원격근무|시차출퇴근", r"(?:유연재택|재택|유연|원격)근무신청서"),
    (r"야근|연장근무|초과근무|시간외|휴일근무", r"(?:시간외|초과|연장|야간)근무신청서"),
    (r"휴직", r"(?:육아)?휴직신청서"),
    (r"보안사고|정보유출|개인정보유출", r"보안사고(?:신고서|보고서)"),
    (r"주간업무|주간보고|이번주업무", r"주간(?:업무)?보고서"),
)


def related_forms(text: str, items: list[dict]) -> list[str]:
    phrase = normalized(text)
    if re.search(r"통계|현황|집계|소진율|사용률|추이|분석|대장|미사용수당", phrase):
        return []
    names = []
    for topic, target in FORM_TOPICS:
        if not re.search(topic, phrase):
            continue
        for item in items:
            name = item["name"]
            if re.fullmatch(target, normalized(Path(name).stem)) and name not in names:
                names.append(name)
    return names


@dataclass
class Draft:
    template: dict
    values: dict[str, str]
    lines: list[str] = field(default_factory=list)
    fields: list["ReportField"] = field(default_factory=list)
    blocks: list[dict] = field(default_factory=list)
    form_code: str = ""
    reference: str = ""
    ai_values: dict[str, str] = field(default_factory=dict)
    ai_notice: str = ""
    source_key: str = ""

    @property
    def missing(self):
        return [key for key in self.template["fields"] if not self.values.get(key)]


def select_template(session: str, text: str) -> Draft | None:
    first, *lines = text.splitlines()
    title = re.sub(r"(?:을|를)?\s*(?:초안(?:을)?\s*)?(?:작성|만들어|생성|써|출력|초안)(?:해)?\s*(?:줘|주세요|줄래|부탁해)?[.!?]*$", "", first.strip())
    items = artifacts.templates(session)
    exact = [t for t in items if t["name"] == first.strip()]
    title = title.strip()
    if re.search(r"\.(docx|txt|html?)$", title, re.I):
        exact = exact or [t for t in items if t["name"].casefold() == title.casefold()]
    else:
        exact = exact or [t for t in items if Path(t["name"]).stem == title]
    matches = exact or [t for t in items if normalized(Path(t["name"]).stem) == normalized(title)]
    if not matches and not re.search(r"\.(docx|txt|html?)$", title, re.I):
        candidates = related_forms(title, items)
        matches = [t for t in items if t["name"] in candidates]
    if len(matches) != 1:
        return None
    draft = Draft(matches[0], {}, lines)
    for line in lines:
        match = re.fullmatch(r"([^:：]+)[:：](.*)", line)
        if match and match[1].strip() in draft.template["fields"]:
            draft.values[match[1].strip()] = match[2].strip()
    return draft


def create_report(session: str, request_id: UUID, draft: Draft) -> dict | None:
    original = artifacts.original_file(session, draft.template["id"])
    if not original:
        return None
    if any(INVALID_TEXT.search(value) for value in draft.values.values()):
        raise ValueError("입력 항목을 확인해 주세요.")
    doc = document(original, Path(draft.template["name"]).suffix.lower())
    values = {key: draft.values.get(key, "") for key in draft.template["fields"]}
    fields = marked_fields(doc, values) or blank_fields(doc, values)
    if fields != draft.template["fields"]:
        raise ValueError("등록된 서식의 항목과 일치하지 않습니다.")
    buffer = BytesIO()
    doc.save(buffer)
    return artifacts.save_report(session, request_id, draft.template, buffer.getvalue())
