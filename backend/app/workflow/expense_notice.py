"""Route only a committed expense notice to Gmail. Never replay an ambiguous send."""
from datetime import datetime
from time import monotonic
from uuid import uuid4

from .. import config
from ..adapters import gmail_auth, gmail_mcp
from ..agents import gmail, expense
from ..storage.expense import now, require, transaction

# Google continuation secrets live only for the duration of one prompt.
prompts = {}


def recover(d):
    n = d.get("notice")
    if not n:
        return
    if n["state"] == "발송 중" and (datetime.fromisoformat(now()) - datetime.fromisoformat(n["started"])).total_seconds() > 100:
        n.update(state="결과 불명확", message="응답이 지연되었습니다. 보낸편지함을 확인하세요.")
    if n["state"] == "추가 확인" and prompts.get(n["id"], (0,))[0] <= monotonic():
        prompts.pop(n["id"], None)
        n.update(state="발송 실패", message="Google 추가 확인이 만료되었습니다.", prompt=None)


def joined(book, d):
    n = d.get("notice")
    if n:
        require(n["id"] == d["preview"]["id"], "발송 요청 버전이 일치하지 않습니다.")
        if n["state"] == "발송 완료":
            require(n.get("receipt"), "접수 근거가 없습니다.")
    return d


async def deliver(token, key, revision, command, account):
    with transaction(token) as book:
        d = book.document(key, revision, "상신")
        n, p = d["notice"], d["preview"]
        require(n and n["id"] == p["id"] and d["consent"] == p["id"], "동의한 안내 요청이 없습니다.")
        require(book.role == "담당자", "담당자로 전환하세요.", 403)
        recover(d)
        expected = {"send": "발송 대기", "retry": "발송 실패", "allow": "추가 확인", "deny": "추가 확인"}
        require(n["state"] == expected[command], "발송 상태가 달라졌습니다. 목록을 다시 확인하세요.")
        if command == "deny":
            prompts.pop(n["id"], None)
            n.update(state="발송 실패", prompt=None, message="추가 승인을 거절해 발송하지 않았습니다.")
            d["revision"] += 1
            return d
        expense.check_route(book, d)
        mail = p["mail"]
        require(account and account.send and mail["sender"] == account.email
                and mail["to"] == config.EXPENSE_CFO_EMAIL, "발신 계정 또는 CFO 설정이 다릅니다. 연결과 상신 내용을 확인하세요.")
        content = book.read(p["pdf"])
        challenge = None
        if command == "allow":
            _, connection, challenge = prompts[n["id"]]
            require(connection == account.connection, "Google 연결이 변경되었습니다.")
            prompts.pop(n["id"])
        run = uuid4().hex
        n.update(state="발송 중", started=now(), run=run, prompt=None, message="")
        n["attempts"].append({"id": run, "at": now(), "command": command})
        d["revision"] += 1

    result = {"state": "결과 불명확", "message": "접수 여부를 확인할 수 없습니다. 자동 재발송하지 않습니다. Gmail 보낸편지함을 확인하세요."}
    try:
        data = await gmail.send_expense_pdf(account, mail, p["pdf"]["name"], content, challenge)
        if isinstance(data.get("id"), str) and data["id"]:
            result = {"state": "발송 완료", "receipt": data["id"], "message": "Gmail 접수 확인"}
    except gmail_mcp.Approval as exc:
        if not challenge:
            prompts[n["id"]] = (monotonic() + 600, account.connection, exc.state)
            result = {"state": "추가 확인", "prompt": exc.prompt, "message": "Google 추가 확인이 필요합니다."}
        else:
            result = {"state": "발송 실패", "message": "Google 추가 확인이 반복되어 중단했습니다."}
    except gmail_mcp.GmailError as exc:
        if exc.code == "auth":
            gmail_auth.expire_access(account)
        if exc.code not in ("unknown", "policy"):
            result = {"state": "발송 실패", "message": gmail_mcp.GUIDANCE.get(exc.code, "권한과 첨부를 확인하세요.")}
    except (TimeoutError, OSError, ValueError, TypeError, AttributeError):
        pass
    with transaction(token) as book:
        d = book.document(key)
        n = d["notice"]
        require(n["run"] == run, "시도 번호가 일치하지 않습니다.")
        if d["status"] != "상신" and result["state"] == "추가 확인":
            prompts.pop(n["id"], None)
            result = {"state": "미발송 종료"}
        n.update(result)
        n["attempts"][-1]["result"] = n["state"]
        d["revision"] += 1
        return joined(book, d)
