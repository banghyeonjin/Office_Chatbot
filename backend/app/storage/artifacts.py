"""브라우저별 원본 서식과 24시간 동안 보관하는 DOCX 결과."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from ..config import PROJECT_ROOT

DATABASE = PROJECT_ROOT / "data/reports/reports.sqlite3"


def owner_key(session: str) -> str:
    return hashlib.sha256(session.encode()).hexdigest()


@contextmanager
def database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS templates (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, fields TEXT NOT NULL,
            original BLOB NOT NULL, UNIQUE(owner, name))""")
        db.execute("""CREATE TABLE IF NOT EXISTS reports (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL, expires REAL NOT NULL, content BLOB NOT NULL)""")
        yield db


def templates(session: str | None) -> list[dict]:
    if not session or not DATABASE.exists():
        return []
    with database() as db:
        rows = db.execute("SELECT id,name,fields FROM templates WHERE owner=? ORDER BY name", (owner_key(session),))
        return [dict(row) | {"fields": json.loads(row["fields"])} for row in rows]


def register(session: str, name: str, fields: list[str], original: bytes) -> None:
    owner = owner_key(session)
    with database() as db:
        db.execute("INSERT OR IGNORE INTO templates VALUES (?,?,?,?,?)",
                   (str(uuid4()), owner, name, json.dumps(fields), original))
        existing = db.execute("SELECT original FROM templates WHERE owner=? AND name=?", (owner, name)).fetchone()
        if existing["original"] != original:
            raise ValueError("같은 이름의 다른 서식이 있습니다. 파일 이름을 바꿔 주세요.")


def original_file(session: str, template_id: str) -> bytes | None:
    with database() as db:
        row = db.execute("SELECT original FROM templates WHERE owner=? AND id=?",
                         (owner_key(session), template_id)).fetchone()
        return row["original"] if row else None


def save_report(session: str, request_id: UUID, template: dict, content: bytes) -> dict:
    file_id = uuid4()
    created = datetime.now(timezone.utc)
    expires = created + timedelta(hours=24)
    with database() as db:
        db.execute("INSERT INTO reports VALUES (?,?,?,?,?,?)",
                   (str(file_id), owner_key(session), str(request_id), template["name"], expires.timestamp(), content))
    return {
        "file_id": file_id, "version": 1, "template_id": template["id"], "template_name": template["name"],
        "created_at": created, "expires_at": expires,
        "download_url": f"/api/requests/{request_id}/artifacts/{file_id}",
    }


def download(session: str, request_id: UUID, file_id: UUID):
    with database() as db:
        return db.execute(
            "SELECT name,content FROM reports WHERE owner=? AND request_id=? AND id=? AND expires>?",
            (owner_key(session), str(request_id), str(file_id), datetime.now(timezone.utc).timestamp()),
        ).fetchone()


def purge_expired() -> None:
    if DATABASE.exists():
        with database() as db:
            db.execute("DELETE FROM reports WHERE expires<=?", (datetime.now(timezone.utc).timestamp(),))
