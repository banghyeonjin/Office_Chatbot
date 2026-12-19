"""AI 제안, 로컬 계산, 직접 입력과 최종 Word 파일을 같은 요청에서 검증한다."""
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient

from app import config
from app.adapters import openai
from app.api.chat import turns
from app.main import app
from app.storage import artifacts, actions, gmail_tokens


def proposals(*pairs):
    return json.dumps({"items": [{"index": i, "text": text} for i, text in pairs]})


class ReportWriterTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module in (artifacts, actions, gmail_tokens):
            self.enterContext(patch.object(module, "DATABASE", folder / (module.__name__ + ".sqlite3")))
        self.enterContext(patch.multiple(config, OPENAI_API_KEY="offline-key", OPENAI_MODEL="offline"))
        self.enterContext(patch("httpx.AsyncClient.request", side_effect=AssertionError("offline")))
        self.model = self.enterContext(patch.object(openai, "generate_answer"))
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(turns.clear)

    def upload(self, name, text):
        res = self.client.post("/api/report-templates", files={"files": (name, text.encode())})
        self.assertFalse(res.json()["errors"])

    def ask(self, text, mode="report", ai=True, material=None):
        params = dict(text=text, mode=mode, preview=True, example_only=True, ai_draft=ai)
        if material:
            res = self.client.post("/api/requests/with-material", data=params,
                                   files={"files": ("example.txt", material.encode())})
        else:
            res = self.client.post("/api/requests", json=params)
        self.assertEqual(res.status_code, 202)
        self.path = "/api/requests/" + res.json()["request_id"]
        result = self.client.get(self.path).json()
        self.assertEqual(result["status"], "waiting_input", result.get("answer"))
        return result["report_preview"]

    def test_only_narrative_fields_and_review(self):
        self.upload("주간보고서.txt", "{{작성자*}}\n{{제목}}\n{{요약}}\n{{본문}}\n{{금액}}\n{{결재자}}\n{{계좌번호}}")
        self.model.return_value = proposals((1, "교육 현황"), (2, "실습 완료"), (3, "가상 교육 실습을 마쳤습니다."),
                                           (4, "잘못된 값"), (0, "오류"))
        view = self.ask("주간보고서 초안 써줘\n작성자: 가상직원\n사번: EX999\n주제: 가상 교육 실습 완료")
        self.assertEqual(view["ai_fields"], ["제목", "요약", "본문"])
        self.assertEqual(view["values"], {"작성자*": "가상직원"})
        self.assertNotIn("금액", view["suggestions"])
        prompt = self.model.await_args.args[0][0]["content"]
        for private in ("가상직원", "EX999", "계좌번호", "결재자"):
            self.assertNotIn(private, prompt)
        self.assertIn("가상 교육 실습 완료", prompt)
        self.assertEqual(self.model.await_args.kwargs["text_format"]["name"], "report_draft")
        edit = {"요약": "", "본문": "직접 작성한 결과입니다."}
        for action in ("preview", "finalize"):
            result = self.client.post(self.path + "/responses", json={"action": action, "values": edit}).json()
            if action == "preview":
                self.assertEqual(result["report_preview"]["ai_fields"], ["제목"])
        file = self.client.get(result["report_result"]["download_url"])
        doc = Document(BytesIO(file.content))
        self.assertEqual([p.text for p in doc.paragraphs], ["가상직원", "교육 현황", "", edit["본문"], "", "", ""])
        self.model.assert_awaited_once()

    def test_leave_in_both_modes(self):
        self.upload("HG-HR-01_연차휴가신청서.html", """<form data-form="HG-HR-01">
            <label>성명<input name="name" required></label><input name="hire_date" type="date">
            <input name="written_at" type="date"><input name="tenure">
            <input name="unit" type="radio" value="반차(4시간)">
            <input name="start" type="date"><input name="end" type="date">
            <input name="days" type="number"><input name="this" type="number">
            <label>사유<textarea name="reason"></textarea></label>
            <label>인계 내용<textarea name="handover"></textarea></label>
            <input name="signer"><input name="remain" type="number"></form>""")
        self.model.return_value = proposals((1, "반차를 신청합니다."), (2, "진행 내역을 공유하겠습니다."))
        for mode in ("auto", "report"):
            view = self.ask("내일 반차 신청해줘\n성명: 가상직원\nhire_date: 2021-11-20\nwritten_at: 2026-12-19", mode)
            self.assertEqual(view["ai_fields"], ["reason", "handover"])
            self.assertEqual(view["suggestions"]["tenure"], "5년 0개월")
            self.assertEqual(view["suggestions"]["days"], "0.5")
            self.assertEqual(view["suggestions"]["this"], "0.5")
            self.assertEqual(view["suggestions"]["signer"], "가상직원")
            self.assertNotIn("remain", view["suggestions"])
        self.assertEqual(self.model.await_count, 2)

    def test_material_and_auto_finalize(self):
        self.upload("주간업무보고서.txt", "{{부서}}\n{{본문}}")
        self.model.return_value = proposals((1, "검수 일정을 정리했습니다."))
        view = self.ask("주간업무보고서 작성해줘", material="부서: 가상기획팀\n검수 일정 정리")
        self.assertNotIn("가상기획팀", self.model.await_args.args[0][0]["content"])
        self.assertIn("검수 일정 정리", self.model.await_args.args[0][0]["content"])
        self.assertEqual(view["values"], {"부서": "가상기획팀"})
        self.assertEqual(view["suggestions"]["본문"], "검수 일정을 정리했습니다.")
        pending = self.client.get(self.path).json()["workflow"]["pending"]
        result = self.client.post(self.path + "/responses", json=dict(
            values={"부서": "새 부서"}, action="finalize", pending_id=pending["id"])).json()
        self.assertEqual(result["status"], "completed")
        doc = Document(BytesIO(self.client.get(result["report_result"]["download_url"]).content))
        self.assertEqual([p.text for p in doc.paragraphs], ["새 부서", "검수 일정을 정리했습니다."])
        self.model.assert_awaited_once()

    def test_explicit_fields_and_opt_out(self):
        self.upload("경비.txt", "{{사유}}\n{{성명}}\n{{금액}}\n{{서명}}")
        view = self.ask("경비\n사유: 직접 입력")
        self.assertEqual(view["values"]["사유"], "직접 입력")
        self.ask("경비", ai=False)
        self.model.assert_not_awaited()

    def test_form_labels_and_personal_lines(self):
        labels = ["직무 연관성", "수행 업무", "경위(시간순)", "추가 조치·재발 방지", "다음 주 업무 계획"]
        self.upload("활동보고서.txt", "\n".join("{{" + label + "}}" for label in [*labels, "승인자", "입금 계좌"]))
        self.model.return_value = proposals(*[(i, "가상 자료 정리") for i in range(1, 8)])
        view = self.ask("활동보고서\n사원 번호: A123\n부서명: 가상개발팀\n계좌번호: B123\n가상 자료 정리")
        self.assertEqual(view["ai_fields"], labels)
        prompt = self.model.await_args.args[0][0]["content"]
        for private in ("A123", "B123", "가상개발팀", "승인자", "입금 계좌"):
            self.assertNotIn(private, prompt)

    def test_date_only_is_incomplete_but_ai_text_can_be_confirmed(self):
        self.upload("검토보고서.txt", "{{작성일}}\n{{본문}}")
        self.model.return_value = proposals((1, "검토 완료"))
        for ai in (False, True):
            view = self.ask("검토보고서\n검토 완료", ai=ai)
            self.assertTrue(view["suggestions"]["작성일"])
            result = self.client.post(self.path + "/responses", json={"action": "finalize", "values": {}}).json()
            self.assertEqual(result["status"], "completed" if ai else "waiting_input")
        self.model.assert_awaited_once()

    def test_invalid_response_or_network_keeps_local_content(self):
        self.upload("주간업무보고서.txt", "{{본문}}")
        self.model.side_effect = ["invalid", openai.ProviderError("offline"), TimeoutError(),
                                  proposals((1, "x\0"), (2, "invalid"))]
        for _ in range(4):
            view = self.ask("주간업무보고서 작성해줘", material="가상 자료")
            self.assertEqual(view["values"]["본문"], "가상 자료")
            self.assertTrue(view["ai_notice"])
            self.assertFalse(view["ai_fields"])
