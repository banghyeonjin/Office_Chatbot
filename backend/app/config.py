import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", encoding="utf-8-sig")

CHROMA_URL = os.getenv("CHROMA_URL", "http://127.0.0.1:8001").strip().rstrip("/")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "").strip()
OPENAI_EMBEDDING_MODEL = os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small").strip()
GMAIL_CLIENT_ID = os.getenv("GMAIL_CLIENT_ID", "").strip()
GMAIL_CLIENT_SECRET = os.getenv("GMAIL_CLIENT_SECRET", "").strip()
GMAIL_REDIRECT_URI = "http://127.0.0.1:8000/api/gmail/callback"
EXPENSE_CFO_EMAIL = os.getenv("EXPENSE_CFO_EMAIL", "").strip()
EXPENSE_RULE_VERSION = os.getenv("EXPENSE_RULE_VERSION", "1").strip() or "1"
EXPENSE_NAMES = {role: os.getenv(f"EXPENSE_{key}_NAME", default).strip() for role, key, default in (
    ("팀장", "LEAD", "가상 팀장 B"), ("CFO", "CFO", "가상 임원 C"), ("CEO", "CEO", "가상 임원 D"))}
