import asyncio
import sqlite3
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, UploadFile

from ..agents import report
from ..storage import artifacts
from .chat import SessionCookie, ensure_session
from .schemas import TemplateList

router = APIRouter(prefix="/api", tags=["보고서 작성"])
WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/report-templates", summary="내 보고서 서식 목록")
def list_templates(response: Response, session: SessionCookie = None) -> TemplateList:
    response.headers["Cache-Control"] = "no-store"
    return TemplateList(templates=artifacts.templates(session))


@router.post("/report-templates", summary="여러 보고서 서식 등록")
async def upload_templates(files: list[UploadFile], response: Response, session: SessionCookie = None) -> TemplateList:
    if len(files) > 20:
        raise HTTPException(413, "한 번에 20개까지 등록할 수 있습니다.")
    session = await ensure_session(session, response, persist=True)
    errors = []
    for file in files:
        try:
            content = await file.read(report.MAX_SIZE + 1)
            await asyncio.to_thread(report.upload, session, file.filename or "", content)
        except ValueError as exc:
            errors.append(f"{file.filename} · {exc}")
        except (OSError, sqlite3.Error):
            errors.append(f"{file.filename} · 서식을 저장할 수 없습니다.")
        finally:
            await file.close()
    return TemplateList(templates=await asyncio.to_thread(artifacts.templates, session), errors=errors)


@router.get("/requests/{request_id}/artifacts/{file_id}", summary="보고서 Word 파일 다운로드")
def download_report(request_id: UUID, file_id: UUID, session: SessionCookie = None) -> Response:
    row = artifacts.download(session, request_id, file_id) if session else None
    if not row:
        raise HTTPException(404, "파일이 없거나 다운로드 기간이 만료됐습니다.")
    name = quote("[예시] " + row["name"].rsplit(".", 1)[0] + ".docx", safe="")
    return Response(row["content"], media_type=WORD_TYPE, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })
