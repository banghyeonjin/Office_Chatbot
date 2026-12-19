"""Browser-scoped practice books. Balances are derived from one row per voucher version."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException

from .. import config

DB = config.PROJECT_ROOT / "data" / "expense" / "books.sqlite3"
NAMES = "여비교통비 소모품비 통신비 도서교육비 지급수수료 광고선전비 복리후생비 차량유지비 수선비 임차료".split()
ACCOUNTS = {f"EXP-{i:03}": name for i, name in enumerate(NAMES, 1)}
DEFAULT = dict(zip(ACCOUNTS, (str(v * 100_000) for v in [20, 10, 12, 8, 30, 40, 25, 15, 10, 30])))
ROLES = ("담당자", "팀장", "CFO", "CEO")


def now():
    return datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def require(ok, message, status=409):
    if not ok:
        raise HTTPException(status, message)


@contextmanager
def transaction(token, *, create=False):
    require(token, "지출결의 화면을 먼저 열어 주세요.", 403)
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=15, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS books(owner TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS files(
                    owner TEXT, id TEXT, content BLOB NOT NULL, PRIMARY KEY(owner,id))""")
        owner = digest(token)
        row = db.execute("SELECT data FROM books WHERE owner=?", (owner,)).fetchone()
        require(row or create, "실습 세션을 다시 열어 주세요.", 403)
        data = json.loads(row[0]) if row else {"role": "담당자", "plans": {}, "docs": {}, "history": []}
        book = Book(db, owner, data)
        if not row:
            book.apply(2027, DEFAULT, "기본 사업계획")
        yield book
        encoded = json.dumps(data, ensure_ascii=False)
        if not row or encoded != row[0]:
            db.execute("INSERT OR REPLACE INTO books VALUES (?,?)", (owner, encoded))
        db.commit()
    finally:
        db.close()


class Book:
    def __init__(self, db, owner, data):
        self.db, self.owner, self.data = db, owner, data
        self.docs = data["docs"]
        self.role = data["role"]

    def document(self, key, revision=None, state=None):
        d = self.docs.get(key)
        require(d, "문서를 찾을 수 없습니다.", 404)
        require(revision is None or d["revision"] == revision, "문서가 변경되었습니다. 다시 불러와 주세요.")
        require(state is None or d["status"] == state, "이 상태에서는 처리할 수 없습니다.")
        return d

    def apply(self, year, changes, source):
        plan = self.data["plans"].setdefault(str(year), {})
        before = sum(int(r["amount"]) for r in plan.values())
        log = []
        for code, amount in changes.items():
            old = plan.get(code, {})
            if old.get("amount") == amount:
                continue
            version = old.get("version", 0) + 1
            plan[code] = {"version": version, "amount": amount}
            log.append({"code": code, "before": old.get("amount"), **plan[code]})
        if log:
            self.data["history"].append({"year": year, "at": now(), "source": source, "role": self.role,
                                         "changes": log, "before": str(before),
                                         "total": str(sum(int(r["amount"]) for r in plan.values()))})

    def budget(self, year, code, exclude=None):
        plan = self.data["plans"].get(str(year), {}).get(code)
        if not plan:
            return None
        committed = reserved = 0
        for d in self.docs.values():
            f = d["fields"]
            if d["year"] != year or f["code"] != code:
                continue
            if d["status"] == "승인":
                committed += int(f["amount"])
            elif d["status"] == "상신" and d["id"] != exclude:
                reserved += int(f["amount"])
        return {**plan, "committed": str(committed), "reserved": str(reserved),
                "available": str(int(plan["amount"]) - committed - reserved)}

    def store(self, content, name):
        key = uuid4().hex
        self.db.execute("INSERT INTO files VALUES (?,?,?)", (self.owner, key, content))
        return {"id": key, "name": name, "size": len(content), "digest": digest(content)}

    def read(self, ref):
        row = self.db.execute("SELECT content FROM files WHERE owner=? AND id=?", (self.owner, ref["id"])).fetchone()
        require(row and digest(row[0]) == ref["digest"], "파일이 없거나 내용이 다릅니다. 첨부를 다시 확인하세요.")
        return row[0]

    def remove(self, ref):
        self.db.execute("DELETE FROM files WHERE owner=? AND id=?", (self.owner, ref["id"]))

    def edit(self, d):
        require(d["status"] == "작성 중" and self.role == "담당자", "담당자만 초안을 수정할 수 있습니다.", 403)
        if d.get("preview"):
            self.remove(d["preview"]["pdf"])
            d["preview"] = None
        d["revision"] += 1
        d["step"] = 1
