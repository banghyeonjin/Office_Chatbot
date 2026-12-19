import tempfile
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from docx import Document
from fastapi.testclient import TestClient

from app import config
from app.agents import report
from app.api.chat import turns
from app.main import app
from app.storage import artifacts


def word_bytes(doc):
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def sample_form():
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run("담당 ").italic = True
    paragraph.add_run("{{작성").bold = True
    paragraph.add_run("자}} / {{부서}}")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "{{내용}}"
    doc.sections[0].header.paragraphs[0].text = "확인 {{작성자}}"
    return word_bytes(doc)


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(artifacts, "DATABASE", Path(folder) / "test.sqlite3"))
        self.enterContext(patch.multiple(config, OPENAI_API_KEY="", OPENAI_MODEL=""))
        self.generate = self.enterContext(patch("app.api.chat.generate_answer"))
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(turns.clear)

    def upload(self, *items):
        files = [("files", (name, data)) for name, data in items]
        res = self.client.post("/api/report-templates", files=files)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def ask(self, text, mode="report", preview=False):
        res = self.client.post("/api/requests", json={"text": text, "mode": mode, "example_only": True,
                                                     "preview": preview})
        self.assertEqual(res.status_code, 202, res.text)
        reply = self.client.get("/api/requests/" + res.json()["request_id"])
        self.assertEqual(reply.status_code, 200)
        return reply.json()

    def test_preview_even_when_complete_and_scoped_to_session(self):
        self.upload(("업무 보고서.docx", sample_form()))
        pending = self.ask("업무 보고서 작성해줘\n작성자: 가상\n부서: 기획\n내용: 회의", "chat", True)
        self.assertEqual(pending["status"], "waiting_input")
        self.assertEqual(pending["missing_fields"], [])
        path = "/api/requests/" + pending["request_id"] + "/responses"
        self.assertEqual(pending["report_preview"]["blocks"][1]["rows"][0][0]["text"], "{{내용}}")
        with TestClient(app) as other:
            self.assertEqual(other.post(path, json={"action": "preview", "values": {}}).status_code, 404)
        self.assertEqual(self.client.post(path, json={"action": "preview", "values": {"없는칸": "x"}}).status_code, 422)
        data = self.client.post(path, json={"action": "finalize", "values": {"내용": "교육", "부서": ""}}).json()
        doc = Document(BytesIO(self.client.get(data["report_result"]["download_url"]).content))
        self.assertEqual(doc.tables[0].cell(0, 0).text, "교육")
        self.assertEqual(doc.paragraphs[0].text, "담당 가상 / ")
        self.generate.assert_not_awaited()

    def test_required_and_automatic_fields(self):
        self.upload(("주간.txt", "{{주제*}}\n{{제목}}\n{{작성일}}\n{{성과}}\n{{요약}}\n{{본문}}\n{{비고}}".encode()))
        pending = self.ask("주간", preview=True)
        path = "/api/requests/" + pending["request_id"] + "/responses"
        self.assertEqual(pending["missing_fields"], ["주제*"])
        reply = self.client.post(path, json={"action": "finalize", "values": {"주제*": "   "}}).json()
        self.assertEqual(reply["status"], "waiting_input")
        self.assertIsNone(reply["report_result"])
        values = {"주제*": "가상 서비스", "성과": "화면 검증"}
        info = self.client.post(path, json={"action": "preview", "values": values}).json()
        auto = info["report_preview"]["suggestions"]
        self.assertEqual(auto["제목"], "주간 · 가상 서비스")
        self.assertIn("화면 검증", auto["요약"])
        self.assertIn("화면 검증", auto["본문"])
        original = self.client.get("/api/requests/" + pending["request_id"]).json()
        self.assertEqual(original["missing_fields"], ["주제*"])
        values.update({"작성일": "", "요약": "직접 수정"})
        done = self.client.post(path, json={"action": "finalize", "values": values}).json()
        doc = Document(BytesIO(self.client.get(done["report_result"]["download_url"]).content))
        self.assertEqual([p.text for p in doc.paragraphs],
                         ["가상 서비스", auto["제목"], "", "화면 검증", "직접 수정", auto["본문"], ""])

    def test_report_date_is_independent_of_policy_date(self):
        html = """<table><tr><th rowspan="2">출장</th><td>출발일</td>
            <td><input type="date" name="start" required></td></tr>
            <tr><td>복귀일</td><td><input type="date" name="end"></td></tr></table>"""
        self.upload(("출장 신청서.html", html.encode()))
        res = self.client.post("/api/requests", json={
            "text": "출장 신청서 작성해줘\n출발일: 2026-12-13\n복귀일: 2026-12-15",
            "mode": "rag", "as_of": "2026-08-01", "example_only": True, "preview": True,
        })
        self.assertEqual(res.status_code, 202)
        preview = self.client.get("/api/requests/" + res.json()["request_id"]).json()["report_preview"]
        self.assertEqual(preview["values"], {"start": "2026-12-13", "end": "2026-12-15"})
        rows = preview["blocks"][0]["rows"]
        self.assertEqual(rows[0][0]["height"], 2)
        self.assertEqual(rows[1][0]["text"], "복귀일")

    def test_html_required_only_and_choices(self):
        html = """<label>담당자<input name="writer" required></label>
            <p><select name="업무"><option value="">선택</option><option>회의</option></select></p>
            <p><label><input type="checkbox" name="첨부" value="A">A</label>
            <label><input type="checkbox" name="첨부" value="B">B</label></p>
            <p><textarea name="비고"></textarea></p>"""
        self.upload(("기록.html", html.encode()))
        pending = self.ask("기록", preview=True)
        self.assertEqual(pending["missing_fields"], ["writer"])
        fields = pending["report_preview"]["fields"]
        self.assertEqual(fields[0]["label"], "담당자")
        self.assertEqual(fields[1]["options"], ["회의"])
        self.assertEqual(fields[2]["options"], ["A", "B"])
        path = "/api/requests/" + pending["request_id"] + "/responses"
        done = self.client.post(path, json={"action": "finalize", "values": {"writer": "가상", "첨부": "A, B"}}).json()
        doc = Document(BytesIO(self.client.get(done["report_result"]["download_url"]).content))
        self.assertEqual([p.text.strip() for p in doc.paragraphs], ["담당자가상", "", "A, B", ""])

    def test_benefit_form_in_chat(self):
        html = """<form data-form="HG-BN-01"><p><input name="doc_no"><input name="written_at"></p>
            <table><tr><th>성명</th><td><input name="name"></td></tr></table>
            <p><label><input type="radio" name="type" value="결혼">결혼</label>
            <label><input type="radio" name="type" value="출산">출산</label></p>
            <p><input name="relation"><input name="birth_order"><input name="event_date" type="date"></p>
            <p><input name="deadline"><input name="amount" type="number"></p>
            <p><input name="signer"><input name="account"></p>
            <p>제33조 ① 결혼: 본인 100만, 자녀 50만 원 / 출산: 첫째 50만, 둘째 100만 원.</p>
            <p>발생일부터 60일 이내</p></form>"""
        self.upload(("HG-BN-01_경조금신청서.html", html.encode()))
        pending = self.ask("경조금 신청서 작성해줘\n성명: 가상직원", "chat", True)
        self.assertEqual(pending["missing_fields"], ["type", "relation", "event_date"])
        path = "/api/requests/" + pending["request_id"] + "/responses"
        values = {"type": "출산", "relation": "자녀", "event_date": "2026-07-01"}
        data = self.client.post(path, json={"action": "preview", "values": values}).json()
        self.assertEqual(data["missing_fields"], ["birth_order"])
        auto = data["report_preview"]["suggestions"]
        self.assertTrue(auto["doc_no"].startswith("예시-"))
        self.assertEqual(auto["signer"], "가상직원")
        self.assertEqual(auto["deadline"], "2026-08-30")
        self.assertNotIn("account", auto)
        self.assertNotIn("amount", auto)
        values["birth_order"] = "첫째"
        info = self.client.post(path, json={"action": "preview", "values": values}).json()
        self.assertEqual(info["report_preview"]["suggestions"]["amount"], "500000")
        values.update({"amount": "12345", "name": "가상수정"})
        done = self.client.post(path, json={"action": "finalize", "values": values}).json()
        doc = Document(BytesIO(self.client.get(done["report_result"]["download_url"]).content))
        self.assertEqual(doc.paragraphs[1].text.strip(), "출산")
        self.assertIn("12345", doc.paragraphs[3].text)
        self.assertEqual(doc.paragraphs[4].text, "가상수정")
        self.generate.assert_not_awaited()

    def test_missing_template_never_generates(self):
        for mode in ("report", "chat", "rag"):
            result = self.ask("해외영업 보고서 작성해줘", mode)
            self.assertEqual(result["answer"], "아직 관련 보고서가 준비되지 않았습니다")
            self.assertIsNone(result["report_result"])
        self.assertFalse(artifacts.DATABASE.exists())
        self.generate.assert_not_awaited()

    def test_multi_upload_and_four_templates(self):
        names = ["연차 보고서", "주간업무 보고서", "출장비 정산 보고서", "고객 문의 동향 보고서"]
        data = sample_form()
        batch = self.upload(*[(name + ".docx", data) for name in names])
        self.assertEqual(batch["errors"], [])
        self.assertEqual(len(batch["templates"]), 4)
        for name in names:
            with self.subTest(name=name):
                pending = self.ask(name + " 작성해줘\n작성자: 예시직원\n부서: 시연팀")
                self.assertEqual(pending["missing_fields"], ["내용"])
                self.assertEqual(pending["status"], "waiting_input")
                key = pending["request_id"]
                path = f"/api/requests/{key}/responses"
                filled = self.client.post(path, json={"values": {"내용": "첫째 줄\n둘째 줄"}}).json()
                self.assertEqual(filled["request_id"], key)
                self.assertEqual(filled["status"], "completed")
                result = filled["report_result"]
                self.assertEqual(result["template_name"], name + ".docx")
                file = self.client.get(result["download_url"])
                self.assertEqual(file.status_code, 200)
                doc = Document(BytesIO(file.content))
                self.assertEqual(doc.paragraphs[0].text, "담당 예시직원 / 시연팀")
                self.assertTrue(doc.paragraphs[0].runs[0].italic)
                self.assertTrue(doc.paragraphs[0].runs[1].bold)
                self.assertEqual(doc.tables[0].cell(0, 0).text, "첫째 줄\n둘째 줄")
                self.assertEqual(doc.sections[0].header.paragraphs[0].text, "확인 예시직원")
                self.assertEqual(self.client.post(path, json={"values": {"내용": "중복"}}).status_code, 409)
        self.generate.assert_not_awaited()

    def test_no_guess_when_similar_or_ambiguous(self):
        self.upload(("주간업무 보고서.txt", b"{{name}}"), ("주간_업무보고서.txt", b"{{name}}"))
        for name in ["영업 보고서", "주간업무보고서", "보고서", "주간업무 보고서와 연차 보고서"]:
            self.assertEqual(self.ask(name)["answer"], report.NOT_READY)
        self.assertEqual(self.ask("주간_업무보고서.txt")["missing_fields"], ["name"])
        self.generate.assert_not_awaited()

    def test_blank_cells_and_labels(self):
        doc = Document()
        doc.add_paragraph("날짜:")
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "성명"
        items = self.upload(("신청서.docx", word_bytes(doc)))["templates"]
        self.assertEqual(items[0]["fields"], ["날짜", "성명"])
        res = self.ask("신청서\n성명: 가상 직원\n날짜: 2026-12-13")
        file = self.client.get(res["report_result"]["download_url"])
        created = Document(BytesIO(file.content))
        self.assertEqual(created.paragraphs[0].text, "날짜: 2026-12-13")
        self.assertEqual(created.tables[0].cell(0, 1).text, "가상 직원")

    def test_partial_input_and_replay(self):
        self.upload(("업무.txt", "{{부서}} {{내용}} {{부서}}".encode()))
        pending = self.ask("업무")
        path = "/api/requests/" + pending["request_id"] + "/responses"
        def send(values):
            return self.client.post(path, json={"values": values})

        self.assertEqual(send({"가짜": "내용"}).status_code, 422)
        self.assertEqual(send({"부서": "   "}).json()["missing_fields"], ["부서", "내용"])
        self.assertEqual(send({"부서": "예시팀"}).json()["missing_fields"], ["내용"])
        self.assertEqual(send({"부서": "수정"}).status_code, 422)
        reply = send({"내용": "검토"}).json()
        doc = Document(BytesIO(self.client.get(reply["report_result"]["download_url"]).content))
        self.assertEqual(doc.paragraphs[0].text, "예시팀 검토 예시팀")

    def test_invalid_files_do_not_replace_valid_ones(self):
        files = self.upload(("서식.txt", b"{{test}}"), ("문서.docx", b"invalid"),
                            ("빈.txt", b""), ("기타.pdf", b"no"), ("표시없음.txt", b"no labels"))
        self.assertEqual(len(files["errors"]), 4)
        self.assertEqual(len(files["templates"]), 1)
        self.assertEqual(self.upload(("서식.txt", b"{{test}}"))["errors"], [])
        self.assertTrue(self.upload(("서식.txt", b"{{changed}}"))["errors"])
        self.assertEqual(self.ask("서식.txt")["missing_fields"], ["test"])

    def test_invalid_marker_rejected(self):
        result = self.upload(("중괄호.txt", b"{{title}} {{body"))
        self.assertEqual(result["templates"], [])
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(self.ask("중괄호")["answer"], report.NOT_READY)

    def test_html_mixed_upload_and_word_output(self):
        source = """<!doctype html><html lang="ko">
            <head><title>{{제외}}</title><style>p {color: red}</style></head>
            <body><h1>주간 업무</h1><p>작성자 <strong>{{작성자}}</strong></p>
            <table><thead><tr><th colspan="2">계획</th></tr></thead>
            <tbody><tr><td>부서</td><td><input name="부서"></td></tr>
            <tr><td>내용</td><td><textarea name="업무 내용"></textarea></td></tr></tbody></table>
            <p>확인 {{작성자}}<br>마침</p></body></html>"""
        batch = self.upload(("주간 업무.HTML", source.encode()), ("연차.docx", sample_form()), ("기타.txt", b"{{field}}"))
        self.assertEqual(batch["errors"], [])
        self.assertEqual(len(batch["templates"]), 3)
        reply = self.ask("주간 업무.html 작성해줘\n작성자: 예시 직원")
        self.assertEqual(reply["missing_fields"], ["부서", "업무 내용"])
        filled = self.client.post("/api/requests/" + reply["request_id"] + "/responses", json={
            "values": {"부서": "기획팀", "업무 내용": "검토 & 수정\n완료"},
        }).json()
        file = self.client.get(filled["report_result"]["download_url"])
        self.assertEqual(file.status_code, 200)
        self.assertTrue(file.headers["content-disposition"].endswith(".docx"))
        doc = Document(BytesIO(file.content))
        self.assertEqual(doc.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(doc.paragraphs[1].text, "작성자 예시 직원")
        self.assertTrue(doc.paragraphs[1].runs[-1].bold)
        self.assertEqual(doc.paragraphs[-1].text, "확인 예시 직원\n마침")
        self.assertEqual(doc.tables[0].cell(0, 1).text, "계획")
        self.assertEqual(doc.tables[0].cell(1, 1).text, "기획팀")
        self.assertEqual(doc.tables[0].cell(2, 1).text, "검토 & 수정\n완료")
        self.generate.assert_not_awaited()

    def test_htm_blank_cells_and_labels(self):
        source = '<p>날짜:</p><table><tr><th>작성자</th><td>&nbsp;</td></tr></table>'
        self.assertFalse(self.upload(("기록.htm", source.encode()))["errors"])
        reply = self.ask("기록\n작성자: 예시\n날짜: 2026-12-13")
        doc = Document(BytesIO(self.client.get(reply["report_result"]["download_url"]).content))
        self.assertEqual(doc.paragraphs[0].text, "날짜: 2026-12-13")
        self.assertEqual(doc.tables[0].cell(0, 1).text.strip(), "예시")

    def test_html_ignores_scripts_hidden_fields_and_remote_resources(self):
        source = b"""<div><script>alert('{{script}}')</script>
            <iframe src="https://example.invalid/">{{frame}}</iframe>
            <input type="hidden" name="secret"><span hidden>{{hidden}}</span>
            <img src="https://example.invalid/picture"><a href="https://example.invalid/">link</a>
            <input name="person" placeholder="{{name}}"></div>"""
        batch = self.upload(("secure.html", source))
        self.assertEqual(batch["templates"][0]["fields"], ["name"])
        result = self.ask("secure.html\nname: <b>example</b>")
        doc = Document(BytesIO(self.client.get(result["report_result"]["download_url"]).content))
        self.assertIn("<b>example</b>", doc.paragraphs[0].text)
        self.assertNotIn("alert", doc.paragraphs[0].text)
        self.assertFalse(any(r.is_external for r in doc.part.rels.values()))
        self.assertFalse(doc.inline_shapes)

    def test_html_invalid_and_unregistered(self):
        batch = self.upload(("빈.html", b"<script>{{secret}}</script>"),
                            ("다른.htm", b"{{not_html}}"), ("손상.html", b"<p>\xff</p>"),
                            ("오류.html", b'<table><tr><td colspan="999999">{{x}}</td></tr></table>'),
                            ("빈.txt", b"{{item}}"))
        self.assertEqual(len(batch["errors"]), 4)
        self.assertEqual(len(batch["templates"]), 1)
        self.assertEqual(self.ask("빈.html")["answer"], report.NOT_READY)
        self.assertEqual(self.ask("빈.txt")["missing_fields"], ["item"])

    def test_policy_question_remains_a_question(self):
        self.assertFalse(report.report_request("휴가 신청서 작성 기한은 언제야?"))
        self.assertTrue(report.report_request("출장비 정산 보고서를 만들어 줘"))

    def test_upload_limits(self):
        self.assertEqual(self.client.post("/api/report-templates").status_code, 422)
        over = [("files", (f"{i}.txt", b"{{v}}")) for i in range(21)]
        self.assertEqual(self.client.post("/api/report-templates", files=over).status_code, 413)
        with patch.object(report, "MAX_SIZE", 5):
            batch = self.upload(("ok.txt", b"{{v}}"), ("large.txt", b"{{vv}}"))
            self.assertEqual(len(batch["templates"]), 1)
            self.assertEqual(len(batch["errors"]), 1)

    def test_owner_and_expiry(self):
        self.upload(("서식.txt", b"{{value}}"))
        turns.clear()
        res = self.ask("서식.txt\nvalue: example")["report_result"]
        url = res["download_url"]
        self.assertEqual(datetime.fromisoformat(res["expires_at"]) - datetime.fromisoformat(res["created_at"]),
                         timedelta(hours=24))
        with TestClient(app) as other:
            self.assertEqual(other.get("/api/report-templates").json()["templates"], [])
            self.assertEqual(other.get(url).status_code, 404)
        turns.clear()
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url.replace(res["file_id"], str(uuid4()))).status_code, 404)
        with artifacts.database() as db:
            db.execute("UPDATE reports SET expires=0")
        self.assertEqual(self.client.get(url).status_code, 404)
        artifacts.purge_expired()
        with artifacts.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM templates").fetchone()[0], 1)

    def test_storage_failure_has_no_link(self):
        self.upload(("보고서.txt", b"{{item}}"))
        with patch.object(artifacts, "save_report", side_effect=OSError("private")):
            res = self.ask("보고서.txt\nitem: x")
            self.assertEqual(res["status"], "failed")
            self.assertIsNone(res["report_result"])
            self.assertNotIn("private", res["error"])
