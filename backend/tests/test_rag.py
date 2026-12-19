import hashlib
import json
import math
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app import config
from app.adapters import chroma, openai
from app.agents import policy_pdf, rag
from app.api.chat import turns
from app.main import app

QUESTION = "반차는 최소 몇 시간 단위로 신청할 수 있어?"
BODY = {"text": QUESTION, "mode": "rag", "example_only": True, "as_of": "2026-08-01"}


def generated(key, text):
    return json.dumps({"status": "supported", "answer": text, "ids": [key]})


def fake_vectors(texts):
    # 고정된 테스트 어휘만 사용하여 외부 호출 없이 Chroma의 거리 검색과 필터를 검증한다.
    terms = ["반차", "재택근무", "배우자 출산", "별지 제1호", "복지포인트", "생성형"]
    # 비슷한 주제가 없는 문서들도 서로 다른 벡터가 되도록 작은 고정 차이를 둔다.
    result = []
    for text in texts:
        fingerprint = [n / 512 - 0.25 for n in hashlib.sha256(text.encode()).digest()]
        vector = [float(term in text) for term in terms] + fingerprint
        result.append([v / math.hypot(*vector) for v in vector])
    return result


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(config, OPENAI_API_KEY="test-only", OPENAI_MODEL="mock", OPENAI_EMBEDDING_MODEL="mock"))
        self.embed = self.enterContext(patch.object(chroma, "embed_examples", side_effect=fake_vectors))
        self.generate = self.enterContext(patch.object(openai, "generate_answer", return_value=generated("a23-1", "반차 4시간")))
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(turns.clear)

    def ask(self, **kwargs):
        response = self.client.post("/api/requests", json={**BODY, **kwargs})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["status"], "processing")
        reply = self.client.get("/api/requests/" + response.json()["request_id"])
        self.assertEqual(reply.status_code, 200)
        return reply.json()

    def result(self, **kwargs):
        reply = self.ask(**kwargs)
        self.assertEqual(reply["status"], "completed", reply["error"])
        self.assertEqual(reply["answer"], reply["rag_result"]["answer"])
        return reply["rag_result"]


class PolicyApiTests(ApiCase):
    def test_invalid_request(self):
        for change in [{"text": "   "}, {"text": 7}, {"as_of": "2026-02-29"}, {"as_of": 0},
                       {"text": "2026년 6월 1일 반차 신청 단위"}, {"access": "admin"}, {"mode": "unknown"}]:
            with self.subTest(change=change):
                self.assertEqual(self.client.post("/api/requests", json={**BODY, **change}).status_code, 422)
        self.assertEqual(self.client.post("/api/requests", json={"example_only": True}).status_code, 422)

    def test_blocked_input_does_not_call_providers(self):
        with patch.object(chroma, "search") as search:
            res = self.client.post("/api/requests", json={**BODY, "example_only": False})
            self.assertEqual(res.status_code, 400)
            self.assertEqual(self.result(text="실제 회사 규정상 반차는?")["status"], "insufficient")
            search.assert_not_called()

    def test_session_and_chat_isolation(self):
        with patch.object(chroma, "search", return_value=["a23-1"]):
            first = self.ask()
        key = first["request_id"]
        url = "/api/requests/" + key + "/policy"
        self.assertEqual(self.client.get(url).content, policy_pdf.approved_bytes())
        with TestClient(app) as other:
            self.assertEqual(other.get(url).status_code, 404)
            self.assertEqual(other.get("/api/requests/" + key).status_code, 404)
            self.assertEqual(other.post("/api/requests", json={**BODY, "previous_request_id": key}).status_code, 404)
        with patch.multiple(config, OPENAI_API_KEY="test-only", OPENAI_MODEL="mock"), \
             patch("app.api.chat.generate_answer", return_value="일반 답변") as generate:
            response = self.client.post("/api/requests", json={
                "text": "안녕", "example_only": True, "previous_request_id": key,
            })
            general = self.client.get("/api/requests/" + response.json()["request_id"]).json()
            self.assertEqual(general["answer"], "일반 답변")
            self.assertIsNone(general["rag_result"])
            generate.assert_awaited_once_with([{"role": "user", "content": "안녕"}])

    def test_wrong_revision_and_empty_results(self):
        for ids in [[], ["a19-history", "t4-2-old", "untrusted"]]:
            with patch.object(chroma, "search", return_value=ids):
                result = self.result()
                self.assertEqual(result["status"], "insufficient")
                self.assertEqual(result["citations"], [])
                self.assertIn("문의", result["answer"])

    def test_conflict(self):
        rows = rag.read_examples().copy()
        rows.append({**rows[1], "id": "other", "quote": "반차는 8시간입니다."})
        with patch.object(rag, "read_examples", return_value=rows), \
             patch.object(chroma, "search", return_value=["other", rows[1]["id"]]):
            result = self.result()
            self.assertEqual(result["status"], "conflict")
            self.assertEqual(result["citations"], [])
            self.assertNotIn("시간", result["answer"])

    def test_access_guard(self):
        rows = [{"access": "restricted", "source_type": "example"}, {"access": "demo", "source_type": "official"}]
        with patch.object(rag, "read_examples", return_value=rows):
            self.assertEqual(self.result()["status"], "insufficient")
        self.embed.assert_not_called()

    def test_unknown_pdf_rejected_before_embedding(self):
        with patch.object(policy_pdf, "SOURCE") as source:
            source.read_bytes.return_value = b"different"
            self.assertEqual(self.ask()["status"], "failed")
        self.embed.assert_not_called()

    def test_invalid_embedding(self):
        self.embed.side_effect = openai.ProviderError("임베딩 오류")
        self.assertEqual(self.ask()["status"], "failed")
        self.generate.assert_not_called()

    def test_chroma_failure(self):
        with patch.object(httpx.AsyncClient, "post", side_effect=httpx.ConnectError("internal")):
            reply = self.ask()
            self.assertEqual(reply["status"], "failed")
            self.assertIn("ChromaDB", reply["error"])
            self.assertNotIn("internal", reply["error"])
            self.assertIsNone(reply["rag_result"])

    def test_incorrect_model_answer(self):
        with patch.object(chroma, "search", return_value=["a23-1"]):
            for reply in [generated("a23-1", "반차는 8시간입니다."), generated("a19-1", "4시간"), "invalid"]:
                self.generate.return_value = reply
                result = self.result()
                self.assertEqual(result["status"], "insufficient")
                self.assertNotIn("8시간", result["answer"])

    def test_pdf_structure(self):
        rows = rag.read_examples()
        self.assertEqual(len(rows), 216)
        self.assertEqual(len({r["id"] for r in rows}), 216)
        self.assertTrue(all(any(r["id"] == f"a{i}-1" for r in rows) for i in range(1, 59)))
        self.assertEqual(next(r["location"] for r in rows if r["id"] == "t6-2"), "18~19쪽")
        self.assertEqual(next(r["page"] for r in rows if r["id"] == "form-2"), 28)


class ChromaIntegrationTests(ApiCase):
    """기존 DB와 별개의 임시 디렉터리와 임의 포트에서 실제 CLI를 실행한다."""

    @classmethod
    def setUpClass(cls):
        exe = config.PROJECT_ROOT / ".tools/chroma/chroma.exe"
        if not exe.is_file() and not shutil.which("chroma"):
            raise unittest.SkipTest("Chroma CLI 설치 필요")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}"
        server = subprocess.Popen(
            [str(exe) if exe.is_file() else "chroma", "run", "--host", "127.0.0.1",
             "--port", str(port), "--path", tmp.name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        cls.addClassCleanup(server.wait, timeout=10)
        cls.addClassCleanup(server.terminate)
        with httpx.Client(timeout=0.5, trust_env=False) as client:
            for _ in range(30):
                try:
                    if client.get(cls.url + "/api/v2/heartbeat").is_success:
                        return
                except httpx.HTTPError:
                    time.sleep(0.15)
        raise RuntimeError("테스트용 ChromaDB 시작 실패")

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(config, "CHROMA_URL", self.url))

    def test_revision_boundaries(self):
        for day, query, key, answer, page in [
            ("2026-06-30", "재택근무", "a19-history", "주 1일", 2),
            ("2026-07-01", "재택근무", "a19-1", "주 2일", 10),
            ("2026-06-30", "배우자 출산휴가", "a26-history", "10일", 2),
            ("2026-07-01", "배우자 출산휴가", "a26-3", "20일", 13),
        ]:
            with self.subTest(day=day, query=query):
                self.generate.return_value = generated(key, answer)
                result = self.result(text=query, as_of=day)
                self.assertEqual(result["status"], "supported")
                citation, = result["citations"]
                self.assertEqual(citation["page"], page)
                self.assertEqual(citation["effective_date"], "2026-01-01" if page == 2 else "2026-07-01")
                self.assertIn(answer, citation["quote"])
                self.assertIn(answer, result["answer"])

    def test_leave_units_and_dates(self):
        result = self.result(as_of=None)
        self.assertEqual(result["as_of"], "2026-08-01")
        citation, = result["citations"]
        self.assertEqual(citation["article"], "제23조(연차휴가의 사용) 제1항")
        self.assertEqual(citation["page"], 12)
        self.assertEqual(citation["source_type"], "example")
        self.assertIn("반차(4시간), 반반차(2시간)", citation["quote"])
        early = self.result(text="2026년 6월 1일 기준 " + QUESTION, as_of=None)
        self.assertEqual(early["as_of"], "2026-06-01")
        self.assertEqual(early["citations"], result["citations"])

    def test_no_evidence(self):
        self.generate.return_value = '{"status":"insufficient"}'
        for change in [{"as_of": "2025-12-31"}, {"text": "우주선 대여비 한도는?"}]:
            result = self.result(**change)
            self.assertEqual(result["status"], "insufficient")
            self.assertEqual(result["citations"], [])

    def test_referenced_form(self):
        first = self.ask()
        self.generate.return_value = generated("form-1", "휴가 신청서")
        result = self.result(text="그 양식 찾아줘", previous_request_id=first["request_id"])
        self.assertEqual(result["citations"][0]["page"], 27)
        self.assertEqual(self.result(text="별지 제9호 찾아줘")["status"], "insufficient")

    def test_index_reuse(self):
        with patch.object(config, "OPENAI_EMBEDDING_MODEL", "cache-test"):
            self.assertIn("4시간", self.result()["answer"])
            self.assertIn("4시간", self.result()["answer"])
            self.assertEqual([len(call.args[0]) for call in self.embed.await_args_list], [1, 216, 1])
