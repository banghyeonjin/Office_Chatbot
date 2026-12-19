"""한결테크 제4차 규정집 전용 파서. 다른 판본은 시행 이력을 검토한 뒤 추가한다."""

import hashlib
import re
from functools import lru_cache
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .. import config
from ..adapters.openai import ProviderError

SOURCE = config.PROJECT_ROOT / "data/policies/한결테크_사내규정집.pdf"
APPROVED_SHA256 = "65c09d68b5371f30e19d17d883a528a78ca1306581c61e16a9c51c37ab74706c"
TITLE = "한결테크 사내 규정집"
START = "2026-01-01"
CHANGE = "2026-07-01"


def approved_bytes() -> bytes:
    try:
        content = SOURCE.read_bytes()
    except OSError:
        raise ProviderError("data/policies 폴더의 한결테크 규정집 PDF를 확인해 주세요.") from None
    if hashlib.sha256(content).hexdigest() != APPROVED_SHA256:
        raise ProviderError("등록된 예시 규정집과 다른 파일입니다. 자료 권한과 개정 이력을 확인해 주세요.")
    return content


def read_examples() -> list[dict]:
    try:
        return parse_pdf(approved_bytes())
    except (PdfReadError, ValueError, IndexError, KeyError):
        raise ProviderError("한결테크 규정집의 본문과 시행 이력을 읽지 못했습니다.") from None


def record(key: str, article: str, page: int, quote: str, effective: str = START) -> dict:
    return {
        "id": key, "document_id": "hangyeol-tech-202607", "title": TITLE,
        "article": article, "page": page, "location": f"{page}쪽", "quote": quote,
        "effective_date": effective, "revision": "제4차 개정본",
        "source_type": "example", "access": "demo",
    }


@lru_cache(maxsize=1)
def parse_pdf(content: bytes) -> list[dict]:
    pages = [page.extract_text().split("주식회사 한결테크 사내 규정집 사내한정")[0].strip()
             for page in PdfReader(BytesIO(content)).pages]
    if len(pages) != 28 or "가상의 예시 문서" not in pages[0]:
        raise ValueError
    rows = []
    article = ""
    section = ""
    number = 0
    for page, text in enumerate(pages[3:26], 4):
        for line in text.splitlines():
            line = line.strip()
            if not line or re.match(r"^제\d+[편장] ", line) or line == "부칙":
                continue
            heading = re.match(r"^제(\d+)조\(", line)
            if heading:
                number = int(heading[1])
                section = ("s" if page == 26 else "a") + str(number)
                article = ("부칙 " if page == 26 else "") + line
                continue
            table = re.match(r"^표 (\d+-\d+) ", line)
            if "①" <= line[0] <= "⑳" or table:
                if table:
                    key, label, quote = "t" + table[1], "표 " + table[1], line
                else:
                    part = ord(line[0]) - ord("①") + 1
                    key, label, quote = f"{section}-{part}", f"제{part}항", line[1:].strip()
                # 부칙 제2조와 제24조 표 4-2의 배우자 출산 일수를 함께 반영한다.
                amended = section in ("a19", "a50", "s2") or key in ("a26-3", "t4-2")
                row = record(key, f"{article} {label}", page, quote, CHANGE if amended else START)
                if section in ("a23", "a52"):
                    row["form_ref"] = "별지 제1호" if number == 23 else "별지 제2호"
                rows.append(row)
            else:
                row = rows[-1]
                separate = row["id"].startswith("t") or re.match(r"^\d+\. ", line)
                joiner = "" if re.match(r"^(다\.|상 |지 |여야 |한다\.|를 |하고 |는 |의 |에 |을 |만 |가 |일 |할 )", line) else " "
                row["quote"] += ("\n" if separate else joiner) + line
                if row["page"] != page:
                    row["location"] = f"{row['page']}~{page}쪽"

    # 표 4-2의 나머지 행은 7월 전에도 유효하다. 구판의 미확인 조건은 복원하지 않는다.
    table = next(r for r in rows if r["id"] == "t4-2")
    unchanged = "\n".join(line for line in table["quote"].splitlines() if not line.startswith("출산 "))
    rows.append({**table, "id": "t4-2-old", "quote": unchanged, "effective_date": START,
                 "expires_before": CHANGE, "revision": "제4차 개정본 · 출산 행 제외"})
    history = pages[1].replace("\n", "")
    for key, pattern in [("a19", r"재택근무 주 (\d+일) → 주 \d+일 확대"),
                         ("a26", r"배우자 출산휴가 (\d+일) → \d+일 확대")]:
        match = re.search(pattern, history)
        if not match:
            raise ValueError
        old = record(key + "-history", "개정 이력 · 제4차", 2, match[0])
        old.update(expires_before=CHANGE, revision="개정 이력에서 확인한 종전 기준",
                   prior_value=match[0].split(" →")[0])
        rows.append(old)
    for page, text in enumerate(pages[26:], 27):
        title, quote = text.removeprefix("별지 서식\n").split("\n", 1)
        row = record(f"form-{page - 26}", title, page, quote)
        row["form_ref"] = f"별지 제{page - 26}호"
        rows.append(row)
    if len({r["id"] for r in rows}) != len(rows) or not all(r["quote"] for r in rows):
        raise ValueError
    return rows
