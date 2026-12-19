"""Isolated expense API checks. No production database, Gmail connection or delivery."""
import base64
import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from app import config
from app.adapters import gmail_auth, gmail_mcp
from app.agents import expense as agent
from app.main import app
from app.storage import artifacts, expense

ROOT = "/api/expense"
HEADERS = {"X-Office-Expense": "1"}
FIELDS = {"applicant": "가상 직원", "department": "실습팀", "date": "2027-03-15", "code": "EXP-001",
          "vendor": "실습 교통사", "purpose": "사업장 방문 교통비", "amount": "1500000", "reason": ""}


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(expense, "DB", tmp / "test.sqlite3"))
        self.enterContext(patch.object(artifacts, "DATABASE", tmp / "reports.sqlite3"))
        self.enterContext(patch.multiple(config, EXPENSE_CFO_EMAIL="cfo@example.org", EXPENSE_RULE_VERSION="1"))
        self.enterContext(patch("httpx.AsyncClient.request", side_effect=AssertionError("no network")))
        self.account = gmail_auth.Account("demo@example.org", "test", monotonic()+600, True, "connection")
        self.auth = self.enterContext(patch.object(gmail_auth, "account_for", return_value=self.account))
        self.mcp = self.enterContext(patch.object(gmail_mcp, "call", return_value={"id": "stub"}))
        self.client = self.enterContext(TestClient(app, headers=HEADERS))
        self.assertEqual(self.work()["total"], "20000000")
        self.owner = self.client.cookies["office_expense"]
        with expense.transaction(self.owner) as b:
            # Keep the original independent approval scenarios at 20M allocated, 18M committed.
            b.apply(2027, {"EXP-001": "20000000"}, "결재 시나리오용 예산")
            seed = agent.new_doc(b, uuid4().hex, 2027, FIELDS | {"amount": "18000000"})
            seed["status"] = "승인"
        buf = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buf, format="PNG")
        self.file = buf.getvalue()

    def work(self):
        return self.client.get(ROOT + "/workspace").json()

    def budget(self):
        return self.work()["rows"]["EXP-001"]

    def role(self, role):
        self.post("/role", {"role": role})

    def post(self, path, payload, status=200):
        r = self.client.post(ROOT+path, json=payload)
        self.assertEqual(r.status_code, status, r.text[:300])
        return r.json()

    def path(self, d):
        return "/documents/"+d["id"]

    def draft(self, amount="1500000", d=None, **extra):
        fields = FIELDS | {"amount": amount, "reason": "일정 추가" if int(amount)>2000000 else ""} | extra
        return self.post("/drafts", {"year":2027,"id":d["id"] if d else uuid4().hex, "step":2,
                                     "revision":d["revision"] if d else 0,"fields":fields})

    def file_upload(self, d, name="가상.png", content=None, status=200):
        r = self.client.post(ROOT+self.path(d)+"/files", params={"revision":d["revision"]},
                             files={"file":(name,self.file if content is None else content)})
        self.assertEqual(r.status_code, status, r.text[:300])
        return r.json() if status == 200 else r.json()["document"]

    def ready(self, amount="1500000", d=None):
        saved = self.file_upload(self.draft(amount, d))
        return self.post(self.path(saved)+"/preview", {"revision":saved["revision"]})

    def submit(self, d, status=200, **extra):
        return self.post(self.path(d)+"/submit", {"revision":d["revision"],"preview":d["preview"]["id"],
                         "confirmed":True,"consent":True} | extra, status)

    def act(self, d, action, status=200, reason=""):
        return self.post(self.path(d)+"/action", {"revision":d["revision"],"action":action,
                         "stage":d["stage"],"reason":reason},status)

    def retry(self,d,status=200,command="retry"):
        return self.post(self.path(d)+"/notice",{"revision":d["revision"],"command":command,"confirmed":True},status)

    def test_general_boundary_and_authority(self):
        for amount in ("1500000","2000000"):
            with self.subTest(amount=amount):
                p=self.ready(amount)
                self.assertEqual(p["preview"]["quote"]["remaining"],str(2000000-int(amount)))
                self.assertIsNone(p["preview"]["mail"])
                url = ROOT+self.path(p)+"/pdf?preview="+p["preview"]["id"]
                pdf = PdfReader(io.BytesIO(self.client.get(url).content))
                text = "".join(page.extract_text() for page in pdf.pages)
                self.assertIn("팀장", text)
                self.assertIn("CFO", text)
                self.assertNotIn("CEO", text)
                self.assertNotIn("서명", text)
                d=self.submit(p)
                self.assertEqual(self.submit(p)["revision"],d["revision"])
                self.assertEqual(self.budget()["reserved"],amount)
                self.assertEqual(self.client.get(ROOT+self.path(d)).json()["latest"]["available"],"2000000")
                self.role("CFO")
                self.act(d,"approve",403)
                self.role("팀장")
                self.act(d,"approve",409)
                d=self.act(d,"review")
                self.assertEqual(d["stage"],"CFO")
                self.role("담당자")
                self.act(d,"cancel")
                self.assertEqual(self.budget()["reserved"],"0")
        self.mcp.assert_not_called()

    def test_single_final_conversion(self):
        p=self.ready()
        with ThreadPoolExecutor(2) as pool:
            a,b=pool.map(self.submit,[p,p])
        self.assertEqual(a,b)
        self.role("팀장")
        d=self.act(a,"review")
        self.role("CFO")
        self.assertEqual(self.act(d,"approve")["status"],"승인")
        self.act(d,"approve",409)
        self.assertEqual(self.budget()["committed"],"19500000")
        self.assertEqual(self.budget()["reserved"],"0")

    def test_excess_pdf_and_receipt(self):
        p=self.ready("2500000")
        self.submit(p,403,consent=False)
        self.submit(p,403,confirmed=False)
        d=self.submit(p)
        self.submit(p)
        self.assertEqual(self.mcp.call_count,1)
        args=self.mcp.call_args.args[2]
        self.assertEqual(args["to"],["cfo@example.org"])
        self.assertIn("본 건 상신 전 예약액: 0원",args["body"])
        self.assertIn("예상 초과액: 500,000원",args["body"])
        self.assertEqual(len(args["attachments"]),1)
        pdf=base64.b64decode(args["attachments"][0]["content"])
        self.assertEqual(pdf,self.client.get(ROOT+self.path(p)+"/pdf?preview="+p["preview"]["id"]).content)
        text="".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
        for value in ("지출결의서","가상.png","일정 추가","-500,000원","담당자","팀장","CFO","CEO","작성 중","대기"):
            self.assertIn(value,text)
        for removed in ("처리 상태", "실제 처리자", "처리 일시", "서명", "결재 중"):
            self.assertNotIn(removed, text)
        self.assertEqual(d["stage"],"팀장")
        self.assertEqual(d["notice"]["state"],"발송 완료")
        self.role("팀장")
        d=self.act(d,"review")
        self.role("CFO")
        self.act(d,"approve",409)
        d=self.act(d,"review")
        self.assertEqual(d["stage"],"CEO")
        self.assertEqual(self.budget()["reserved"],"2500000")
        self.role("CEO")
        self.act(d,"approve")
        self.assertEqual(self.budget()["committed"],"20500000")
        self.assertEqual(self.budget()["reserved"],"0")

    def test_failure_mail_only(self):
        self.mcp.side_effect=gmail_mcp.GmailError("invalid_input")
        d=self.submit(self.ready("2500000"))
        self.assertEqual(d["notice"]["state"],"발송 실패")
        self.role("팀장")
        self.act(d,"review",409)
        self.role("담당자")
        self.mcp.side_effect=None
        done=self.retry(d)
        self.assertEqual(done["notice"]["state"],"발송 완료")
        self.retry(done,409)
        self.retry(d,409)
        self.assertEqual(self.budget()["reserved"],"2500000")
        self.assertEqual(self.mcp.call_count,2)

    def test_unknown(self):
        self.mcp.side_effect=gmail_mcp.GmailError("unknown")
        p=self.ready("2500000")
        d=self.submit(p)
        self.assertEqual(d["notice"]["state"],"결과 불명확")
        self.retry(d,409)
        self.submit(p)
        self.assertEqual(self.mcp.call_count,1)

    def test_google_confirmation_requires_explicit_second_step(self):
        challenge = gmail_mcp.Approval({
            "inputRequests": {"approval_choice": {"method": "elicitation/create", "params": {
                "mode": "form", "message": "실습 확인", "requestedSchema": {"properties": {
                    "approval_choice": {"enum": ["ALLOW_ONCE", "DENY_ONCE"], "enumNames": ["허용", "거절"]}}}}}},
            "requestState": "mock-approval"})
        self.mcp.side_effect = [challenge, {"id": "approved-once"}]
        d = self.submit(self.ready("2500000"))
        self.assertEqual(d["notice"]["state"], "추가 확인")
        self.assertNotIn("mock-approval", str(d))
        self.retry(d, 409)
        result = self.retry(d, command="allow")
        self.assertEqual(result["notice"]["receipt"], "approved-once")
        self.assertEqual(self.mcp.call_args.kwargs["choice"], "ALLOW_ONCE")
        self.retry(d, 409, command="allow")
        self.assertEqual(self.mcp.call_count, 2)

    def test_rollback_on_missing_pdf_and_invalidated_consent(self):
        p = self.ready("2500000")
        replacement = self.post(self.path(p)+"/preview", {"revision": p["revision"]})
        self.submit(p, 409)
        with expense.transaction(self.owner) as book:
            book.remove(replacement["preview"]["pdf"])
        self.submit(replacement, 409)
        self.assertEqual(self.budget()["reserved"], "0")
        self.mcp.assert_not_called()

    def test_size_limits_and_immutable_attachments(self):
        d = self.draft()
        mb = 1024 * 1024
        for amount in (5, 5, 5, 5):
            d = self.file_upload(d, content=self.file.ljust(amount * mb, b"0"))
        d = self.file_upload(d, status=413)
        self.assertEqual(len(d["files"]), 4)
        self.post(self.path(d)+"/preview", {"revision": d["revision"]}, 422)
        def remove(d, f):
            return self.client.delete(ROOT+self.path(d)+"/files/"+f["id"], params={"revision": d["revision"]})
        d = remove(d, d["errors"][0]).json()
        d = remove(d, d["files"][0]).json()
        d = self.file_upload(self.file_upload(d))
        d = self.file_upload(d, status=422)
        self.assertEqual(len(d["files"]), 5)
        d = remove(d, d["errors"][0]).json()
        submitted = self.submit(self.post(self.path(d)+"/preview", {"revision": d["revision"]}))
        self.assertEqual(remove(submitted, submitted["files"][0]).status_code, 409)

    def test_cancel_preserves_receipt_and_release_once(self):
        d = self.submit(self.ready("2500000"))
        cancelled = self.act(d, "cancel")
        self.assertEqual(cancelled["notice"]["state"], "발송 완료")
        self.act(d, "cancel", 409)
        self.assertEqual(self.budget()["reserved"], "0")
        revised = self.act(cancelled, "revise")
        normal = self.submit(self.ready("1500000", revised))
        self.assertIsNone(normal["notice"])
        self.assertEqual(self.mcp.call_count, 1)

    def test_commit_failure_rolls_back_notice_and_budget(self):
        d = self.ready("2500000")
        with patch.object(agent, "event", side_effect=OSError("mock write failure")):
            self.submit(d, 503)
        old = self.client.get(ROOT+self.path(d)).json()
        self.assertEqual(old["status"], "작성 중")
        self.assertIsNone(old["notice"])
        self.assertEqual(self.budget()["reserved"], "0")
        self.mcp.assert_not_called()

    def test_reject_revise(self):
        d=self.submit(self.ready("2500000"))
        self.role("팀장")
        self.act(d,"reject",422)
        rejected=self.act(d,"reject",reason="내용 보완")
        self.act(d,"review",409)
        self.role("담당자")
        child=self.act(rejected,"revise")
        self.assertFalse(child["events"] or child["files"] or child["preview"])
        self.act(rejected,"revise",409)
        d=self.submit(self.ready("2500000",child))
        self.assertEqual(d["version"],2)
        self.assertIn("[재상신]",d["preview"]["mail"]["subject"])
        self.assertEqual(len(d["events"]),1)
        self.assertEqual(self.mcp.call_count,2)

    def test_submission_check_and_draft_attachment(self):
        initial = self.work()["docs"]
        base = {"year": 2027, "code": "EXP-001"}
        for amount, final in (("2000000", "CFO"), ("2500000", "CEO"), ("1500000", "CFO")):
            check = self.post("/submission-check", base | {"amount": amount})
            self.assertEqual(check["final"], final)
            self.assertEqual(check["over"], final == "CEO")
        self.assertEqual(initial, self.work()["docs"])
        self.post("/submission-check", base | {"amount":"0"}, 422)
        d = self.post("/drafts", {"id":uuid4().hex, "revision":0, "year":2027, "fields":{}})
        d = self.file_upload(d)
        self.assertEqual(d["status"], "작성 중")
        self.assertEqual(len(d["files"]), 1)
        fields = FIELDS | {"vendor":"", "amount":"2500000"}
        data = {"id":d["id"], "revision":d["revision"], "year":2027, "step":2, "fields":fields}
        self.post("/drafts", data, 422)
        self.post(self.path(d)+"/preview", {"revision":d["revision"]}, 422)
        self.assertEqual(self.budget()["reserved"], "0")
        fields["reason"] = "일정 변경"
        ready = self.post("/drafts", data)
        preview = self.post(self.path(d)+"/preview", {"revision":ready["revision"]})
        self.assertEqual(preview["preview"]["quote"]["final"], "CEO")
        self.assertEqual(self.budget()["reserved"], "0")
        self.mcp.assert_not_called()

    def test_vendor_optional(self):
        self.assertNotIn("거래처", agent.assist("여비교통비 지출결의서 작성")["missing"])
        for amount in ("1500000", "2500000"):
            fields = FIELDS | {"amount": amount, "reason": "일정 추가" if amount=="2500000" else ""}
            if amount=="1500000":
                del fields["vendor"]
            else:
                fields["vendor"] = "   "
            d = self.post("/drafts", {"id": uuid4().hex, "revision": 0, "year": 2027, "step": 1, "fields": fields})
            d = self.post("/drafts", {"id": d["id"], "revision": d["revision"], "year": 2027,
                                      "step": 2, "fields": fields})
            d = self.file_upload(d)
            p = self.post(self.path(d)+"/preview", {"revision": d["revision"]})
            submitted = self.submit(p)
            self.assertEqual(submitted["status"], "상신")
            self.assertEqual(submitted["fields"]["vendor"], "")
            if amount=="2500000":
                self.assertIn("거래처: —", self.mcp.call_args.args[2]["body"])
            self.act(submitted, "cancel")

    def test_invalid_input(self):
        for f in ({"amount":s} for s in ("-1","0","1.0","1e3","")):
            self.post("/drafts",{"id":uuid4().hex,"revision":0,"year":2027,"step":1,"fields":FIELDS|f},422)
        for f in ({"date":"2028-01-01"},{"purpose":"  "},{"amount":"2500000"},{"code":"EXP-999"}):
            self.post("/drafts",{"id":uuid4().hex,"revision":0,"year":2027,"step":2,"fields":FIELDS|f},422)
        self.post("/drafts",{"id":uuid4().hex,"revision":0,"year":2028,"step":2,
                             "fields":FIELDS|{"date":"2028-02-02"}},422)
        d=self.draft()
        self.post(self.path(d)+"/preview",{"revision":d["revision"]},422)
        self.assertEqual(self.budget()["reserved"],"0")

    def test_file_failures_and_isolation(self):
        d=self.file_upload(self.draft())
        for name,content,status in [("x.exe",self.file,415),("x.jpg",self.file,422),("a.pdf",b"",422),
                                    ("big.png",b"x"*(5*1024**2+1),413)]:
            d=self.file_upload(d,name,content,status)
        self.post(self.path(d)+"/preview",{"revision":d["revision"]},422)
        url=ROOT+self.path(d)+"/files/"+d["files"][0]["id"]
        with TestClient(app,headers=HEADERS) as other:
            other.get(ROOT+"/workspace")
            self.assertEqual(other.get(url).status_code,404)
        self.assertEqual(self.client.get(url).content,self.file)
        d=self.client.delete(url,params={"revision":d["revision"]}).json()
        self.assertFalse(d["files"])

    def test_plan_csv(self):
        # Start a separate book with the live practice defaults and no approval fixtures.
        self.client.cookies.clear()
        initial = self.work()
        self.assertEqual(initial["total"], "20000000")
        self.assertEqual(self.budget()["available"], "2000000")
        sample = (config.PROJECT_ROOT / "docs/expense/plan-2027.csv").read_text(encoding="utf-8-sig")
        plan = self.post("/plans", {"year": 2027, "csv": sample})
        self.assertFalse(plan["errors"])
        self.assertEqual(len(plan["changes"]), 10)
        self.assertEqual(plan["changes"], plan["before"])
        header="예산연도,계정코드,계정명,예산금액\n"
        line="2027,EXP-001,여비교통비,2100000"
        body={"year":2027,"csv":header+line}
        for bad in (line, "2027,EXP-999,예시,1","2027,EXP-002,수선비,2",
                    *["2027,EXP-002,소모품비,"+n for n in ("","-1","0.1","x")]):
            check=self.post("/plans",body|{"csv":body["csv"]+"\n"+bad})
            self.assertTrue(check["errors"])
            self.assertIsNone(check["token"])
        check=self.post("/plans",body)
        self.post("/plans",body|{"token":check["token"]})
        self.post("/plans",body|{"token":check["token"]},409)
        self.assertEqual(self.work()["total"],"20100000")
        self.assertEqual(self.budget()["version"],2)
        self.assertEqual(len(self.work()["history"]),2)

    def test_stale_budget_rule_and_change(self):
        d=self.submit(self.ready())
        self.role("팀장")
        with patch.object(config,"EXPENSE_RULE_VERSION","2"):
            self.act(d,"review",409)
        with expense.transaction(self.owner) as b:
            b.apply(2027, {"EXP-001":"0"},"test")
        self.assertEqual(self.budget()["available"],"-19500000")
        self.act(d,"review",409)
        self.role("담당자")
        self.act(d,"cancel")
        self.draft("1",reason="등록 예산 초과")
        self.assertEqual(self.budget()["available"],"-18000000")

    def test_race_and_consent_change(self):
        a,b=self.ready(),self.ready()
        self.submit(a)
        self.submit(b,409)
        self.assertEqual(self.budget()["reserved"],"1500000")
        p=self.ready("2500000")
        with patch.object(config,"EXPENSE_CFO_EMAIL","other@example.org"):
            self.submit(p,409)
        with patch.object(config,"EXPENSE_CFO_EMAIL","bad"):
            self.post(self.path(p)+"/preview",{"revision":p["revision"]},422)
        self.mcp.assert_not_called()

    def test_chat_expense_draft(self):
        before = self.work()["docs"]
        text = "12월 19일 통신비 300만원 지출 결의서 올려줘"
        result = self.client.post("/api/requests", json={"mode":"auto","example_only":True,"text":text})
        reply = self.client.get("/api/requests/"+result.json()["request_id"]).json()
        self.assertEqual(reply["status"], "completed")
        draft = reply["workflow"]["expense"]
        self.assertEqual(draft["fields"], {"date":"2027-12-19","code":"EXP-003",
                                          "amount":"3000000","purpose":"통신비 지급"})
        self.assertTrue(draft["suggested_purpose"])
        self.assertEqual(draft["missing"], ["신청자","소속"])
        self.assertIn("초안", reply["answer"])
        self.assertEqual(self.work()["docs"], before)
        self.assertEqual(self.work()["rows"]["EXP-003"]["reserved"], "0")
        explicit = agent.assist(text+"\n지출 목적: 고객 상담 전화 요금")
        self.assertEqual(explicit["fields"]["purpose"], "고객 상담 전화 요금")
        self.assertFalse(explicit["suggested_purpose"])
        for invalid in ("2월 30일", "12월 19일 또는 12월 20일", "1.5만원"):
            self.assertNotIn("date", agent.assist(invalid+" 지출결의서")["fields"])
        self.assertEqual(agent.assist("2028년 2월 29일 지출결의")["fields"]["date"],"2028-02-29")
        self.mcp.assert_not_called()

    def test_auto_expense(self):
        self.assertTrue(agent.assist("계정별 예산 조회")["plan"])
        self.assertTrue(agent.assist("사업계획 등록")["plan"])
        self.assertFalse(agent.assist("사업계획예산 기반 지출결의 작성")["plan"])
        result=self.client.post("/api/requests",json={"mode":"auto","example_only":True,
          "text":"2027년 3월 15일 여비교통비 250만원 지출결의서 작성 후 CFO 메일 보내줘\n거래처: 실습 교통사"})
        data=self.client.get("/api/requests/"+result.json()["request_id"]).json()
        self.assertEqual(data["workflow"]["review"]["completed"],["expense"])
        f=data["workflow"]["expense"]["fields"]
        self.assertEqual(f["vendor"], "실습 교통사")
        self.assertEqual((f["code"],f["amount"],f["date"]),("EXP-001","2500000","2027-03-15"))
        self.assertNotIn("reason", f)
        self.mcp.assert_not_called()
