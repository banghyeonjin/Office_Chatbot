"""메일 본문과 인증정보는 저장하지 않고 버전, 결정, 발송 시도와 접수 ID만 기록한다."""

import sqlite3
from contextlib import closing, contextmanager
from time import time
from uuid import uuid4

from ..config import PROJECT_ROOT
from .artifacts import owner_key

DATABASE = PROJECT_ROOT / "data/gmail/actions.sqlite3"
WORKER = uuid4().hex


class Conflict(Exception):
    pass


@contextmanager
def database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS mail (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, account TEXT NOT NULL,
            version INTEGER NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
            lookup_digest TEXT NOT NULL, receipt TEXT, updated REAL NOT NULL, worker TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS decisions (
            id TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL, at REAL NOT NULL,
            PRIMARY KEY(id,version,state))""")
        db.execute("""CREATE TABLE IF NOT EXISTS mail_diagnostics (
            id TEXT PRIMARY KEY, reason TEXT NOT NULL)""")
        yield db


def known(session):
    if not DATABASE.exists():
        return False
    with database() as db:
        return db.execute("SELECT 1 FROM mail WHERE owner=? LIMIT 1", (owner_key(session),)).fetchone() is not None


def identity(session, email):
    return owner_key(session), owner_key(email.casefold())


def record(db, action, version, state):
    db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (action, version, state, time()))


def preview(owner, account, digest, lookup, previous=None):
    action = str(previous.id) if previous else str(uuid4())
    version = previous.version + 1 if previous else 1
    with database() as db:
        if previous:
            changed = db.execute("""UPDATE mail SET version=?,digest=?,state='preview',updated=?,lookup_digest=?
                WHERE id=? AND owner=? AND account=? AND version=? AND state='editing' AND worker=?""",
                (version, digest, time(), lookup, action, owner, account, previous.version, WORKER))
            if changed.rowcount != 1:
                raise Conflict
        else:
            db.execute("INSERT INTO mail VALUES (?,?,?,?,?,'preview',?,NULL,?,?)",
                       (action, owner, account, version, digest, lookup, time(), WORKER))
        record(db, action, version, "preview")
    return action, version


def get(owner, account, action):
    with database() as db:
        row = db.execute("SELECT * FROM mail WHERE id=? AND owner=? AND account=?",
                         (action, owner, account)).fetchone()
        if not row:
            raise Conflict
        return dict(row)


def transition(row, state, receipt=None, *, reason=None):
    # 한 요청만 preview → sending을 선점한다. 이 트랜잭션 종료 뒤에만 MCP를 호출한다.
    with database() as db:
        updated = db.execute("""UPDATE mail SET state=?,receipt=?,updated=?
            WHERE id=? AND owner=? AND account=? AND version=? AND state=? AND digest=?""",
            (state, receipt, time(), row["id"], row["owner"], row["account"], row["version"],
             row["state"], row["digest"]))
        if updated.rowcount != 1:
            raise Conflict
        record(db, row["id"], row["version"], state)
        if reason:
            db.execute("INSERT INTO mail_diagnostics VALUES (?,?)", (row["id"], reason))
    return {**row, "state": state, "receipt": receipt}


def history(owner, account):
    with database() as db:
        rows = db.execute("""SELECT id,version,state,receipt,updated,worker,reason
            FROM mail LEFT JOIN mail_diagnostics USING(id)
            WHERE owner=? AND account=? AND state IN ('sending','resuming','accepted','unknown','failed','cancelled')
            ORDER BY updated DESC LIMIT 20""", (owner, account)).fetchall()
        return [{"id": r["id"], "version": r["version"], "updated": r["updated"], "receipt": r["receipt"],
                 "reason": r["reason"],
                 "state": "unknown" if r["state"] in ("sending", "resuming") and r["worker"] != WORKER else r["state"]}
                for r in rows]
