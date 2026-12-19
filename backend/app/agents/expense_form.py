"""Immutable review PDF, evidence checks and fixed CFO notice."""
import io
import re
from pathlib import Path
from threading import Lock
from xml.sax.saxutils import escape

from PIL import Image
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..storage.expense import ACCOUNTS, ROLES, require

MIB = 1024 * 1024
PDF_LOCK = Lock()
LETTER = """CFO님, 안녕하세요.

아래 지출결의 건이 사업계획의 가용예산을 초과하여 상신되어
관련 내용을 공유드립니다.

■ 품의 기본정보
- 문서번호 / 버전: {문서번호} / {문서버전}
- 신청자 / 소속: {신청자} / {소속}
- 지출 예정일: {지출예정일}
- 비용 계정: {계정코드} / {계정명}
- 거래처: {거래처}
- 지출 목적: {지출목적}

■ 예산 현황
- 예산연도: {예산연도}
- 배정예산: {배정예산}원
- 승인 확정액: {승인확정액}원
- 본 건 상신 전 예약액: {기존예약액}원
- 본 건 상신 전 가용예산: {상신전가용예산}원
- 신청금액: {신청금액}원
- 신청 후 예상 잔여예산: {예상잔여예산}원
- 신청 후 예상 초과액: {예상초과액}원

■ 예산초과 사유
{사용자가 입력하고 확인한 초과사유}

■ 결재 진행
- 결재선: 담당자 → 팀장 → CFO → CEO
- 현재 단계: {현재결재단계}
- 최종 전결권자: CEO

본 메일은 예산초과 품의의 상신 안내입니다.
팀장 검토 완료 후 정해진 순서에 따라 CFO 검토를 진행하며,
최종 승인은 CEO가 처리합니다.

■ 첨부 및 증빙
- 첨부: {지출결의서PDF파일명}
- 등록 증빙: {증빙파일명목록}

상세 내용은 첨부된 지출결의서를 확인해 주시기 바랍니다.

감사합니다.
{신청자} / {소속}"""


def evidence(name, data):
    require(name and not re.search(r'[\x00-\x1f\x7f/\\]', name) and len(name) <= 200,
            "파일 이름을 확인하세요.", 422)
    suffix = Path(name).suffix.lower()
    allowed = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".pdf": "PDF"}
    require(suffix in allowed, "PDF, JPG, JPEG, PNG만 첨부할 수 있습니다.", 415)
    require(data, "빈 파일입니다.", 422)
    require(len(data) <= 5*MIB, "파일당 5 MiB 이하만 허용됩니다.", 413)
    try:
        if suffix == ".pdf":
            valid = data.startswith(b"%PDF-") and len(PdfReader(io.BytesIO(data), strict=True).pages) > 0
        else:
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as img:
                valid = img.format == allowed[suffix] and img.width * img.height <= 40_000_000
                img.verify()
            if valid:
                with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as img:
                    img.load()
    except Exception:
        valid = False
    require(valid, "파일을 읽을 수 없거나 실제 형식이 다릅니다.", 422)


def letter(d, q, filename):
    f = d["fields"]
    name = ACCOUNTS[f["code"]]
    subject = "[예산초과 품의 상신 안내] " + ("[재상신] " if d["version"] > 1 else "")
    subject += f'{d["number"]} / {name} / {f["applicant"]}'
    body = LETTER.format(문서번호=d["number"], 문서버전=d["version"], 신청자=f["applicant"],
                         소속=f["department"], 지출예정일=f["date"], 계정코드=f["code"], 계정명=name,
                         거래처=f["vendor"] or "—", 지출목적=f["purpose"], 예산연도=d["year"],
                         배정예산=won(q["amount"]), 승인확정액=won(q["committed"]),
                         기존예약액=won(q["reserved"]), 상신전가용예산=won(q["available"]),
                         신청금액=won(f["amount"]), 예상잔여예산=won(q["remaining"]), 예상초과액=won(q["excess"]),
                         **{"사용자가 입력하고 확인한 초과사유": f["reason"]},
                         현재결재단계="팀장 대기", 지출결의서PDF파일명=filename,
                         증빙파일명목록=", ".join(file["name"] for file in d["files"]))
    return {"subject": subject, "body": body}


def won(n):
    return format(int(n), ",")


def render(d, q):
    with PDF_LOCK:
        if "ExpenseKR" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("ExpenseKR", "C:/Windows/Fonts/malgun.ttf"))
        return _render(d, q)


def _render(d, q):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=42,
                            bottomMargin=46, title="지출결의서", author="Office Chatbot")
    f = d["fields"]
    navy, accent = "#192648", "#434DB5"
    kind = "예산초과" if q["over"] else "일반"
    ident = f'{d["number"]}  /  문서 버전 {d["version"]}'
    content = []

    def para(text, size=10, color=navy):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), ParagraphStyle(
            "kr", fontName="ExpenseKR", fontSize=size, leading=size*1.5, textColor=colors.HexColor(color),
            wordWrap="CJK", splitLongWords=1))

    def section(text):
        content.extend([Spacer(1, 13), para(text, 12, accent), Spacer(1, 6)])

    def grid(rows, widths, approval=False):
        table = Table([[para(v, 9) for v in row] for row in rows], colWidths=widths, splitInRow=1)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), .45, colors.HexColor("#C8D2E7")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F0F3FC")),
            ("BACKGROUND", (0, 0), (-1 if approval else 0, 0), colors.HexColor("#E6EBFC")),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        content.append(table)

    content.extend([para(f'지출결의서    /    {kind} · {q["final"]} 전결', 19),
                    para(f'{ident}    ·    작성일 {d["created"]}    ·    작성 중 / 상신 전', 10),
                    para(f'실습 전결규정 {q["rule"]}    ·    CFO 안내 메일 {"미요청" if q["over"] else "대상 아님"}', 9)])
    section("01   결재선")
    # The immutable PDF captures the draft at final review, before any action.
    route = ROLES if q["over"] else ROLES[:3]
    cells = [f'{role}   ·   {q["names"][role]}\n{"작성 중" if role == "담당자" else "대기"}'
             for role in route]
    grid([cells], [510 / len(route)] * len(route), approval=True)
    section("02   기본정보")
    grid([["신청자 / 소속", f["applicant"]+" / "+f["department"]],
          ["지출 예정일", f["date"]], ["비용 계정", f["code"]+" / "+ACCOUNTS[f["code"]]],
          ["거래처", f["vendor"] or "—"], ["신청금액 (부가세 포함)", won(f["amount"])+"원"]], [126,384])
    content.extend([Spacer(1, 6), para("지출 목적  ·  "+f["purpose"])])
    section(f'03   예산 현황     {d["year"]}년  /  예산 버전 {q["version"]}')
    grid([[label, won(q[key])+"원"] for label, key in (
        ("배정예산", "amount"), ("승인 확정액", "committed"), ("상신 중 예약액", "reserved"),
        ("현재 가용예산", "available"), ("신청 후 예상 잔여예산", "remaining"), ("신청 후 예상 초과액", "excess"))],
        [170,340])
    if q["over"]:
        content.extend([Spacer(1, 6), para("예산초과 사유  ·  "+f["reason"], 10, "#A13917")])
    section("04   증빙 목록   /   원본 별도 보관")
    for file in d["files"]:
        content.append(para(f'{file["name"]}    ({file["size"]:,} bytes)', 9))

    def footer(canvas, doc):
        canvas.setFont("ExpenseKR", 8)
        canvas.drawString(42, 25, f"1인 실습 · 상신용 최종 확인 시점    /    {ident}")
        canvas.drawRightString(553, 25, f"{doc.page} 쪽")

    doc.build(content, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
