"""Windows 사용자와 브라우저 세션에 귀속된 Gmail 갱신 권한."""
import ctypes
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from time import time

from ..config import PROJECT_ROOT
from .artifacts import owner_key

DATABASE = PROJECT_ROOT / "data/gmail/tokens.sqlite3"
SESSION_SECONDS = 30 * 86400


@dataclass(frozen=True)
class Grant:
    email: str
    send: bool
    connection: str
    refresh: str = field(repr=False)
    client_id: str = field(repr=False)
    deadline: float


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    @classmethod
    def wrap(cls, value: bytes):
        return cls(len(value), ctypes.cast(ctypes.create_string_buffer(value), ctypes.c_void_p))


def _protect(owner: str, value: bytes, *, decrypt=False) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI unavailable")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    source, entropy, output = Blob.wrap(value), Blob.wrap(owner.encode()), Blob()
    # CRYPTPROTECT_UI_FORBIDDEN, 현재 Windows 사용자 범위. 쿠키 원문은 DB에 저장하지 않는다.
    if not transform(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


@contextmanager
def _database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS grants (owner TEXT PRIMARY KEY, deadline REAL, sealed BLOB)")
        yield db


def known(owner: str) -> bool:
    if not DATABASE.exists():
        return False
    with _database() as db:
        return db.execute("SELECT 1 FROM grants WHERE owner=? AND deadline>?",
                          (owner_key(owner), time())).fetchone() is not None


def save(owner: str, grant: Grant):
    sealed = _protect(owner, json.dumps(asdict(grant)).encode())
    with _database() as db:
        db.execute("INSERT OR REPLACE INTO grants VALUES (?,?,?)", (owner_key(owner), grant.deadline, sealed))


def load(owner: str) -> Grant | None:
    if not DATABASE.exists():
        return None
    with _database() as db:
        row = db.execute("SELECT sealed FROM grants WHERE owner=? AND deadline>?",
                         (owner_key(owner), time())).fetchone()
    if not row:
        return None
    grant = Grant(**json.loads(_protect(owner, row[0], decrypt=True)))
    return grant if grant.deadline > time() else None


def remove(owner: str):
    if DATABASE.exists():
        with _database() as db:
            db.execute("DELETE FROM grants WHERE owner=?", (owner_key(owner),))


def purge_expired():
    if DATABASE.exists():
        with _database() as db:
            db.execute("DELETE FROM grants WHERE deadline<=?", (time(),))
