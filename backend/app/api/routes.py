from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException

from .. import config

router = APIRouter(prefix="/api/health", tags=["개발 환경"])
unavailable = {503: {"description": "설정 또는 외부 서비스 응답 확인 필요"}}


def read_service_json(url: str, service: str, headers: dict[str, str] | None = None) -> dict:
    try:
        response = httpx.get(url, headers=headers, timeout=5.0, follow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise HTTPException(503, f"{service} 조회가 거부되거나 실패했습니다 (HTTP {status}).") from None
    except (httpx.RequestError, httpx.InvalidURL, ValueError):
        raise HTTPException(503, f"{service}의 연결 설정과 응답을 확인하세요.") from None
    if not isinstance(data, dict):
        raise HTTPException(503, f"{service} 응답 형식을 확인하세요.")
    return data


@router.get("/storage", summary="ChromaDB 서버 연결 확인", responses=unavailable)
def storage_health() -> dict[str, str]:
    data = read_service_json(f"{config.CHROMA_URL}/api/v2/heartbeat", "ChromaDB")
    if type(data.get("nanosecond heartbeat")) is not int:
        raise HTTPException(503, "ChromaDB heartbeat 값을 확인할 수 없습니다.")
    return {"status": "ok", "database": "chromadb"}


@router.get("/openai", summary="설정된 OpenAI 모델 접근 확인", responses=unavailable)
def openai_health() -> dict[str, str]:
    if not config.OPENAI_API_KEY or not config.OPENAI_MODEL:
        raise HTTPException(503, ".env에 OPENAI_API_KEY와 OPENAI_MODEL을 입력하세요.")
    model = quote(config.OPENAI_MODEL, safe="")
    data = read_service_json(
        f"https://api.openai.com/v1/models/{model}",
        "OpenAI",
        {"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
    )
    if data.get("object") != "model" or data.get("id") != config.OPENAI_MODEL:
        raise HTTPException(503, "설정한 OpenAI 모델 정보를 확인할 수 없습니다.")
    return {"status": "ok", "model": config.OPENAI_MODEL}
