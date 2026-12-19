"""Auto routing end to end with session templates, simulated models and no external calls."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config
from app.adapters import openai
from app.agents import gmail, report
from app.api.chat import turns
from app.main import app
from app.storage import actions, artifacts

LEAVE = "HG-HR-01_연차휴가신청서.html"
LEAVE_FORM = """<form data-form="HG-HR-01">
<input type="radio" name="unit" value="연차(1일)"><input type="radio" name="unit" value="반차(4시간)">
<input type="radio" name="unit" value="반반차(2시간)">
<input type="date" name="start"><input type="date" name="end">
<label>성명<input name="name" required></label></form>""".encode()
OTHER = {"HG-HR-02_경조휴가신청서.html": "경조휴가", "HG-HR-03_유연재택근무신청서.html": "재택근무",
         "HG-EX-01_출장신청서.html": "출장", "HG-EX-02_출장비정산서.html": "출장비 정산",
         "HG-BN-01_경조금신청서.html": "경조금", "HG-BN-02_교육비지원신청서.html": "교육비 지원",
         "HG-HR-04_시간외근무신청서.html": "야근", "HG-HR-05_휴직신청서.html": "육아휴직",
         "HG-SC-01_보안사고신고서.html": "보안사고 신고"}


def proposal(**changes):
    return json.dumps(dict(policy=False, linked_form=False, inbox=False, document="none",
                           letter="none", candidates=[], policy_phrase="", inbox_phrase="") | changes)


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(artifacts, "DATABASE", folder / "test.sqlite3"))
        self.enterContext(patch.object(actions, "DATABASE", folder / "actions.sqlite3"))
        self.enterContext(patch.multiple(config, OPENAI_API_KEY="offline", OPENAI_MODEL="offline"))
        self.enterContext(patch("httpx.AsyncClient.request", side_effect=AssertionError("network disabled")))
        self.model = self.enterContext(patch("app.adapters.openai.generate_answer", return_value=proposal()))
        self.mcp = self.enterContext(patch("app.adapters.gmail_mcp.call"))
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(turns.clear)
        files = [(LEAVE, LEAVE_FORM)] + [(name, b'<form><input name="name"></form>') for name in OTHER]
        res = self.client.post("/api/report-templates", files=[("files", f) for f in files])
        self.assertFalse(res.json()["errors"])
        self.names = [item["name"] for item in res.json()["templates"]]

    def ask(self, text, mode="auto", client=None):
        api = client or self.client
        response = api.post("/api/requests", json=dict(text=text, mode=mode, example_only=True, preview=True))
        self.assertEqual(response.status_code, 202)
        return api.get("/api/requests/" + response.json()["request_id"]).json()

    def test_screenshot_variants_and_manual_mode(self):
        for text in ("연차 사용 보고서 작성", "연차사용보고서 작성", "연차휴가사용신청서 작성해줘", "연차 신청해줘"):
            for mode in ("auto", "report"):
                with self.subTest(text=text, mode=mode):
                    result = self.ask(text, mode)
                    self.assertEqual(result["report_preview"]["name"], LEAVE)
                    self.assertEqual(result["status"], "waiting_input")
        self.model.assert_not_called()

    def test_nine_other_forms(self):
        for name, subject in OTHER.items():
            with self.subTest(name=name):
                result = self.ask(subject + " 신청해줘")
                self.assertEqual(result["report_preview"]["name"], name)

    def test_explicit_days_and_unit(self):
        view = self.ask("내일 반차 신청해줘")["report_preview"]
        tomorrow = (datetime.now(gmail.KST).date() + timedelta(days=1)).isoformat()
        self.assertEqual(view["values"], {"unit": "반차(4시간)", "start": tomorrow, "end": tomorrow})
        view = self.ask("2026-12-16부터 2026-12-18까지 연차 신청해줘")["report_preview"]
        self.assertEqual(view["values"]["end"], "2026-12-18")

    def test_ask_only_when_ambiguous(self):
        result = self.ask("휴가 신청해줘")
        choices = result["workflow"]["pending"]["choices"]
        self.assertCountEqual(choices, [LEAVE, "HG-HR-02_경조휴가신청서.html"])

    def test_question_is_not_application(self):
        with patch("app.agents.rag.answer_question", side_effect=openai.ProviderError("test")) as rag:
            for text in ("연차 쓸 수 있어?", "재택근무 규정", "연차휴가신청서 작성 기한은 언제야?"):
                self.assertEqual([t["id"] for t in self.ask(text)["workflow"]["tasks"]], ["rag"])
            self.assertEqual(rag.await_count, 3)

    def test_llm_selects_an_authorized_form_from_indirect_request(self):
        self.model.return_value = proposal(document="create", candidates=[self.names.index(LEAVE) + 1])
        result = self.ask("내일 하루 쉬고 싶은데 필요한 서류 좀 챙겨줘\n성명: 가상직원")
        self.assertEqual(result["report_preview"]["name"], LEAVE)
        self.assertEqual(result["report_preview"]["values"]["name"], "가상직원")
        self.assertNotIn("가상직원", str(self.model.await_args))
        self.assertEqual(self.model.await_args.kwargs["text_format"]["name"], "office_plan")

    def test_model_cannot_add_send_or_search(self):
        self.model.return_value = proposal(document="create", candidates=[self.names.index(LEAVE) + 1],
                                           inbox=True, letter="send")
        result = self.ask("내일 하루 쉬려는데 서류 좀 챙겨줘")
        self.assertEqual([task["id"] for task in result["workflow"]["tasks"]], ["report"])
        self.mcp.assert_not_called()

    def test_distinguish_fresh_document_from_reuse_and_resume(self):
        self.model.side_effect = [openai.ProviderError("offline"), json.dumps({"subject": "확인", "body": "검토 부탁드립니다."})]
        result = self.ask("연차 신청서를 작성한 뒤 팀장에게 메일로 보내줘")
        self.assertEqual([t["id"] for t in result["workflow"]["tasks"]], ["report", "send"])
        self.assertEqual(result["report_preview"]["name"], LEAVE)
        final = self.client.post("/api/requests/" + result["request_id"] + "/responses", json={
            "action": "finalize", "pending_id": result["workflow"]["pending"]["id"], "values": {"name": "가상직원"}}).json()
        self.assertEqual(final["workflow"]["pending"]["kind"], "mail")
        self.assertEqual(final["workflow"]["letter"]["to"], "")
        self.assertIn(final["report_result"]["file_id"], final["workflow"]["tasks"][1]["inputs"]["report"])
        self.mcp.assert_not_called()

    def test_wrong_form_or_session_never_creates(self):
        self.model.return_value = proposal(document="create", candidates=[self.names.index(LEAVE) + 1])
        self.assertEqual(self.ask("연차 사용 현황 보고서 작성해줘")["answer"], report.NOT_READY)
        other = self.enterContext(TestClient(app))
        result = self.ask("연차 사용 보고서 작성", client=other)
        self.assertEqual(result["answer"], report.NOT_READY)
        self.assertIsNone(result["report_preview"])

    def test_multiline_request_but_not_field_value(self):
        one = self.ask("연차 신청해줘\n그리고 팀장에게 메일로 보내줘")
        self.assertEqual([t["id"] for t in one["workflow"]["tasks"]], ["report", "send"])
        two = self.ask("연차 신청해줘\n사유: 팀장에게 메일로 보내줘")
        self.assertEqual([t["id"] for t in two["workflow"]["tasks"]], ["report"])
        self.mcp.assert_not_called()
