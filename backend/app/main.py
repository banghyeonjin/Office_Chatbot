import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from .api.chat import router as chat_router
from .api.expense import router as expense_router
from .api.gmail import router as gmail_router
from .adapters import gmail_auth
from .agents import gmail
from .api.routes import router as health_router
from .api.reports import router as report_router
from .storage.artifacts import purge_expired
from .storage import gmail_tokens


async def clean_reports():
    while True:
        try:
            await asyncio.to_thread(purge_expired)
            await asyncio.to_thread(gmail_tokens.purge_expired)
            gmail_auth.cleanup()
            gmail.cleanup()
            gmail.discard()
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("만료된 로컬 데이터 정리를 다음 주기에 다시 시도합니다.")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(clean_reports())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

app = FastAPI(title="Office Chatbot", lifespan=lifespan)
app.include_router(health_router)
app.include_router(chat_router)
app.include_router(expense_router)
app.include_router(report_router)
app.include_router(gmail_router)


@app.get("/api/health", tags=["개발 환경"], summary="FastAPI 서버 상태")
def health() -> dict[str, str]:
    return {"status": "ok"}
