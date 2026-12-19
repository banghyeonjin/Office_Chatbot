"""HTML 서식의 본문과 입력란을 편집 가능한 Word 요소로 변환한다."""

import re

from docx import Document
from lxml import etree, html

BLOCKS = set("address article aside blockquote div dl dt dd fieldset footer form header li main ol p pre section ul".split())
SKIP = set("head script style template noscript iframe object embed svg canvas button audio video".split())
HEADINGS = {f"h{i}": f"Heading {i}" for i in range(1, 7)}


def control_marker(node) -> str:
    if node.tag == "input" and node.get("type", "text").lower() in {
        "hidden", "submit", "reset", "button", "file", "image", "password",
    }:
        return ""
    for value in (node.get("value"), node.text, node.get("placeholder")):
        if value and re.fullmatch(r"\{\{[^{}\r\n]+\}\}", value.strip()):
            return value.strip()
    label = (node.get("aria-label") or node.get("name") or node.get("placeholder") or node.get("id") or "").strip()
    if not label:
        return ""
    if not re.fullmatch(r"[^{}\r\n]{1,80}", label):
        raise ValueError("HTML 입력란 이름을 확인해 주세요.")
    return "{{" + label + "}}"


def render_table(node, doc):
    rows = node.xpath("./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr")
    if not rows:
        return
    # 먼저 셀이 차지하는 좌표를 계산해야 행 병합 아래의 열이 밀리지 않는다.
    cells = []
    taken = set()
    width = 0
    for y, row in enumerate(rows):
        x = 0
        for cell in row.xpath("./th | ./td"):
            while (y, x) in taken:
                x += 1
            col, span = cell.get("colspan", "1"), cell.get("rowspan", "1")
            if not (re.fullmatch(r"\d{1,2}", col) and re.fullmatch(r"\d{1,4}", span)):
                raise ValueError("HTML 표의 병합 범위를 확인해 주세요.")
            w, h = int(col), int(span)
            if not w or not h or x + w > 63 or y + h > len(rows) or (x + w) * len(rows) > 2000:
                raise ValueError("HTML 표의 크기 또는 병합 범위를 확인해 주세요.")
            for yy in range(y, y + h):
                for xx in range(x, x + w):
                    if (yy, xx) in taken:
                        raise ValueError("HTML 표의 병합 범위가 겹칩니다.")
                    taken.add((yy, xx))
            cells.append((y, x, h, w, cell))
            x += w
            width = max(width, x)
    if not width:
        return
    table = doc.add_table(rows=len(rows), cols=width, style="Table Grid")
    grid = [row.cells for row in table.rows]
    for y, x, h, w, cell in cells:
        dest = grid[y][x]
        if w > 1 or h > 1:
            dest = dest.merge(grid[y + h - 1][x + w - 1])
        render_body(cell, dest, in_cell=True)


def render_body(root, target, *, in_cell=False):
    paragraph = None
    first = in_cell

    def write(text, style, bold, italic):
        nonlocal paragraph, first
        if not text:
            return
        text = re.sub(r"[ \t\r\n\f]+", " ", text)
        if paragraph is None:
            if not text.strip():
                return
            paragraph = target.paragraphs[0] if first else target.add_paragraph()
            first = False
            if style:
                paragraph.style = style
            text = text.lstrip()
        run = paragraph.add_run(text)
        if bold:
            run.bold = True
        if italic:
            run.italic = True

    def visit(node, style=None, bold=False, italic=False):
        nonlocal paragraph
        tag = node.tag
        if not isinstance(tag, str) or tag in SKIP or "hidden" in node.attrib:
            return
        if tag == "table":
            if in_cell:
                raise ValueError("중첩된 HTML 표는 단일 표로 나누어 주세요.")
            paragraph = None
            render_table(node, target)
            return
        if tag in ("input", "textarea", "select"):
            write(control_marker(node), style, bold, italic)
            return
        if tag == "br":
            if paragraph is not None:
                paragraph.add_run().add_break()
            return
        block = tag in BLOCKS or tag in HEADINGS
        if block:
            paragraph = None
        if tag == "li":
            style = "List Number" if node.getparent().tag == "ol" else "List Bullet"
        style = HEADINGS.get(tag, style)
        bold = bold or tag in ("b", "strong", "th")
        italic = italic or tag in ("em", "i")
        write(node.text, style, bold, italic)
        for child in node:
            visit(child, style, bold, italic)
            write(child.tail, style, bold, italic)
        if block:
            paragraph = None

    visit(root)


def html_root(content: bytes):
    text = content.decode("utf-8-sig")
    if not re.search(r"<[a-zA-Z][^>]*>", text) or "\x00" in text:
        raise ValueError("UTF-8 HTML 문서를 확인해 주세요.")
    try:
        parser = html.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True)
        root = html.document_fromstring(text.encode("utf-8"), parser=parser)
    except etree.ParserError:
        raise ValueError("HTML 문서를 읽을 수 없습니다.") from None
    if root.body is None or len(root.xpath("//*")) > 10000:
        raise ValueError("HTML 본문이 없거나 요소가 너무 많습니다.")
    return root


def html_document(content: bytes):
    root = html_root(content)
    # 같은 이름의 선택지는 하나의 값으로 출력한다. HTML의 선택지 문구가 반복되지 않게 한다.
    seen = set()
    for node in root.body.xpath(".//input"):
        if node.get("type", "").lower() not in ("radio", "checkbox") or node.xpath(
            "ancestor-or-self::*[@hidden or self::template or self::noscript]"
        ):
            continue
        marker = control_marker(node)
        if not marker:
            continue
        parent = node.getparent()
        target = parent if parent.tag == "label" and len(parent.xpath(".//input")) == 1 else node
        if target is node and node.tail and node.tail.strip() == node.get("value"):
            node.tail = ""
        if marker in seen:
            target.drop_tree()
        else:
            seen.add(marker)
            replacement = html.Element("span")
            replacement.text = marker
            replacement.tail = target.tail
            target.getparent().replace(target, replacement)
    doc = Document()
    render_body(root.body, doc)
    return doc
