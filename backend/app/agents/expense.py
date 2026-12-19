"""Expense input assistance and deterministic policy. No generative financial decisions."""
import csv
import io
import re
from datetime import date
from uuid import uuid4

from .. import config
from ..storage.expense import ACCOUNTS, ROLES, digest, now, require

FIELDS = {"applicant": "신청자", "department": "소속", "date": "지출 예정일", "code": "비용 계정",
          "vendor": "거래처", "purpose": "지출 목적", "amount": "신청금액", "reason": "예산초과 사유"}
BASIC_REQUIRED = {k: label for k, label in FIELDS.items() if k not in ("vendor", "reason")}
HEADERS = ["예산연도", "계정코드", "계정명", "예산금액"]
CHANGE = "결재 기준이 변경되었습니다. 담당자가 상신 취소 후 수정해 다시 상신해 주세요."


def polish(text):
    # Restrict changes to punctuation, spacing and formal endings. Never invent causes.
    value = re.sub(r"[ \t]+", " ", text.strip())
    value = re.sub("했음[.]?$", "했습니다.", value)
    value = re.sub("되었음[.]?$", "되었습니다.", value)
    value = re.sub("됨[.]?$", "됩니다.", value)
    value = re.sub("필요함[.]?$", "필요합니다.", value)
    return {"text": value if value.endswith((".", "!", "?")) else value + "."}


def assist(text):
    fields = {}
    for key, label in FIELDS.items():
        pattern = label.replace(" ", r"\s*")
        match = re.search(rf"(?m)^\s*{pattern}[ \t]*[:：=][ \t]*(.+)$", text)
        if match:
            fields[key] = match[1].strip()
    codes = [code for code, name in ACCOUNTS.items() if name in text or code in text]
    if len(codes) == 1:
        fields["code"] = codes[0]
    dates = re.findall(r"(?<!\d)(?:(\d{4})\s*[-./년]\s*)?(\d{1,2})\s*(월|[-./])\s*(\d{1,2})(?!\d)", text)
    dates = [(y, m, day) for y, m, sep, day in dates if y or sep == "월"]
    fields.pop("date", None)
    if len(dates) == 1:
        y, m, day = dates[0]
        years = set(re.findall(r"(?<!\d)(\d{4})\s*년", text))
        if y or len(years) <= 1:
            try:
                fields["date"] = date(int(y or next(iter(years), "2027")), int(m), int(day)).isoformat()
            except ValueError:
                pass  # Leave impossible dates for the user to correct.
    value = fields.get("amount", text.splitlines()[0])
    amounts = re.findall(r"(?<![\d.,+-])([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\s*(만?)\s*원", value)
    if len(amounts) == 1:
        digits, unit = amounts[0]
        fields["amount"] = digits.replace(",", "") + ("0000" if unit else "")
    plan = bool(re.search(r"사업\s*계획|계정별\s*예산|예산\s*(?:조회|등록|수정)", text)) and not re.search(r"지출\s*결의|예산\s*초과\s*품의", text)
    suggested = not plan and len(codes) == 1 and not fields.get("purpose")
    if suggested:
        fields["purpose"] = ACCOUNTS[codes[0]] + " 지급"
    missing = [label for key, label in BASIC_REQUIRED.items() if not fields.get(key)]
    return {"fields": fields, "plan": plan, "missing": missing, "suggested_purpose": suggested}


def parse_plan(book, year, raw, rows):
    require(bool(raw) != bool(rows), "CSV 또는 직접 입력값을 확인하세요.", 422)
    errors, changes, seen = [], {}, {}
    if raw:
        try:
            reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")), strict=True)
            headers = reader.fieldnames or []
            require(all(headers.count(key) == 1 for key in HEADERS), "필수 열을 확인하세요. " + ", ".join(HEADERS), 422)
            rows = list(reader)
        except csv.Error:
            require(False, "CSV 형식을 확인하세요.", 422)
    require(rows, "등록할 계정이 없습니다.", 422)
    for i, row in enumerate(rows, 2 if raw else 1):
        y, code, name, amount = [(row.get(key) or "").strip() for key in HEADERS]
        issues = [key + " 누락" for key in HEADERS if not (row.get(key) or "").strip()]
        if None in row or y != str(year):
            issues.append("열 수 또는 예산연도 불일치")
        if (y, code) in seen:
            issues.append(f"{seen[y, code]}행과 연도·계정코드 중복")
        seen[y, code] = i
        if code not in ACCOUNTS:
            issues.append("미등록 계정코드")
        elif name != ACCOUNTS[code]:
            issues.append("계정명 불일치 · " + ACCOUNTS[code])
        if not re.fullmatch("[0-9]{1,30}", amount):
            issues.append("예산금액은 0 이상의 정수로 입력하세요.")
        if issues:
            errors.append(f"{i}행 · " + ", ".join(issues))
        else:
            changes[code] = str(int(amount))
    plan = book.data["plans"].get(str(year), {})
    before = {k: r["amount"] for k, r in plan.items()}
    return {"errors": errors, "changes": changes, "before": before,
            "total": str(sum(map(int, (before | changes).values()))),
            "token": digest([book.owner, year, plan, changes, bool(raw)]) if not errors else None}


def new_doc(book, key, year, fields, parent=None):
    require(book.role == "담당자", "담당자로 전환하세요.", 403)
    require(key not in book.docs, "이미 저장한 문서입니다. 목록에서 확인해 주세요.")
    d = {"id": key, "number": parent["number"] if parent else f"EXP-{year}-{len(book.docs)+1:05d}",
         "version": parent["version"]+1 if parent else 1, "revision": 0, "year": year,
         "created": now()[:10], "fields": fields, "files": [], "errors": [], "step": 1,
         "status": "작성 중", "stage": "", "events": [], "preview": None, "notice": None}
    book.docs[key] = d
    return d


def quote(book, d):
    f = d["fields"]
    result = assess(book, d["year"], f["code"], f["amount"], d["id"])
    if result:
        result["names"] = {"담당자": f["applicant"], **config.EXPENSE_NAMES}
    return result


def assess(book, year, code, amount, exclude=None):
    budget = book.budget(year, code, exclude)
    if not budget or not re.fullmatch("[0-9]{1,30}", amount) or int(amount) <= 0:
        return None
    remaining = int(budget["available"]) - int(amount)
    return {**budget, "remaining": str(remaining), "excess": str(max(0, -remaining)), "over": remaining < 0,
            "final": "CEO" if remaining < 0 else "CFO", "rule": config.EXPENSE_RULE_VERSION}


def validate(book, d, step):
    f = d["fields"]
    errors = {k: label + " 항목을 입력해 주세요." for k, label in BASIC_REQUIRED.items() if not f[k]}
    if f["code"] not in ACCOUNTS:
        errors["code"] = "유효한 비용 계정을 선택하세요."
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", f["date"]) or date.fromisoformat(f["date"]).year != d["year"]:
            raise ValueError
    except ValueError:
        errors["date"] = f'{d["year"]}년의 지출 예정일을 선택하세요.'
    if not re.fullmatch("[0-9]{1,30}", f["amount"]) or int(f["amount"]) <= 0:
        errors["amount"] = "신청금액은 1원 이상의 정수로 입력하세요."
    if any("\n" in f[k] or "\r" in f[k] for k in ("applicant", "department", "vendor")):
        errors["applicant"] = "신청자·소속·거래처는 한 줄로 입력하세요."
    q = quote(book, d)
    if step >= 2:
        if not q and "amount" not in errors:
            errors["code"] = "해당 연도 계정의 예산을 먼저 등록해 주세요."
        if q and q["over"] and not f["reason"]:
            errors["reason"] = "예산초과 사유를 입력해 주세요."
    if step >= 3:
        if not d["files"]:
            errors["files"] = "증빙을 1개 이상 첨부해 주세요."
        if d["errors"]:
            errors["files"] = "실패한 파일을 제거하고 다시 첨부해 주세요."
    require(not errors, errors, 422)
    return q


def check_route(book, d):
    latest = quote(book, d)
    original = d["preview"]["quote"]
    require(latest and all(latest[k] == original[k] for k in ("version", "rule", "over", "final", "names")), CHANGE)
    return latest


def event(book, d, action, reason="", latest=None):
    names = d["preview"]["quote"]["names"]
    d["events"].append({"role": book.role, "actor": names[book.role], "at": now(), "action": action,
                        "reason": reason, "checked": latest})
    d["revision"] += 1


def decide(book, d, action, stage, reason):
    if action == "revise":
        require(d["status"] in ("반려", "취소") and not d.get("next"), "새 버전을 만들 수 없습니다.")
        child = new_doc(book, uuid4().hex, d["year"], d["fields"].copy(), d)
        d["next"] = child["id"]
        d["revision"] += 1
        return child
    require(d["status"] == "상신" and stage == d["stage"], "현재 결재 단계와 다릅니다.")
    if action == "cancel":
        require(book.role == "담당자", "담당자만 취소할 수 있습니다.", 403)
        event(book, d, "상신 취소")
        d.update(status="취소", stage="")
        if d["notice"] and d["notice"]["state"] in ("발송 대기", "추가 확인"):
            d["notice"].update(state="미발송 종료", prompt=None)
        return d
    require(stage == book.role and stage in ROLES[1:], "현재 결재 역할만 처리할 수 있습니다.", 403)
    require([e["role"] for e in d["events"]] == list(ROLES[:ROLES.index(stage)]), "이전 결재가 완료되지 않았습니다.")
    q = check_route(book, d)
    if q["over"]:
        require(d["notice"]["state"] == "발송 완료" and d["notice"].get("receipt"), "CFO 안내 메일 발송 완료 전입니다.")
    if action == "reject":
        require(reason, "반려 사유를 입력해 주세요.", 422)
        event(book, d, "반려", reason, q)
        d.update(status="반려", stage="")
    elif stage == q["final"]:
        require(action == "approve", "최종 승인 동작을 선택해 주세요.")
        event(book, d, "최종 승인", latest=q)
        d.update(status="승인", stage="")
    else:
        require(action == "review", "검토만 가능한 단계입니다.")
        event(book, d, "검토 통과", latest=q)
        d["stage"] = ROLES[ROLES.index(stage) + 1]
    return d
