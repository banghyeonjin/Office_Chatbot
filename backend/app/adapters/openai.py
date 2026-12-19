import math

import httpx

from .. import config


class ProviderError(Exception):
    """사용자에게 표시할 수 있는 모델 호출 오류."""


async def embed_examples(texts: list[str]) -> list[list[float]]:
    try:
        async with httpx.AsyncClient(timeout=35) as client:
            response = await client.post(
                "https://api.openai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                json={"model": config.OPENAI_EMBEDDING_MODEL, "input": texts},
            )
        response.raise_for_status()
        items = sorted(response.json()["data"], key=lambda item: item["index"])
        if [item["index"] for item in items] != list(range(len(texts))):
            raise ValueError
        vectors = [item["embedding"] for item in items]
        for vector in vectors:
            if not isinstance(vector, list) or not vector or len(vector) != len(vectors[0]):
                raise ValueError
            if not all(type(x) in (float, int) and math.isfinite(x) for x in vector):
                raise ValueError
        return vectors
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OverflowError):
        raise ProviderError("예시 자료 임베딩에 실패했습니다. 모델 설정과 연결을 확인해 주세요.") from None


async def generate_answer(messages: list[dict[str, str]], *, instructions: str | None = None,
                          text_format: dict | None = None) -> str:
    payload = {
        "model": config.OPENAI_MODEL,
        "store": False,
        "instructions": instructions or (
            "당신은 한국어 업무 대화 도우미입니다. 예시 자료를 바탕으로 간결한 일반 텍스트로 답하세요. "
            "규정 검색은 사내규정 모드를 안내하세요. 메일 검색과 발송은 아직 지원하지 않습니다. "
            "보고서나 신청서 작성 요청에는 내용을 만들지 말고 '아직 관련 보고서가 준비되지 않았습니다'만 출력하세요. "
            "실제 회사 규정을 추측하거나 외부 업무를 처리했다고 주장하지 마세요."
        ),
        "input": messages,
    }
    if text_format:
        payload["text"] = {"format": text_format}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                json=payload,
            )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        errors = {
            400: "입력 길이와 모델의 Responses API 지원 여부를 확인해 주세요.",
            401: "서버의 OpenAI API 키를 확인해 주세요.",
            403: "이 모델에 대한 접근 권한을 확인해 주세요.",
            404: "서버의 모델 이름과 접근 권한을 확인해 주세요.",
            429: "OpenAI 사용 한도나 요청 빈도를 확인해 주세요.",
        }
        raise ProviderError(errors.get(exc.response.status_code, "모델이 요청을 처리하지 못했습니다.")) from None
    except httpx.TimeoutException:
        raise ProviderError("답변 대기 시간이 초과됐습니다.") from None
    except (httpx.RequestError, ValueError):
        raise ProviderError("OpenAI 연결 또는 응답을 확인해 주세요.") from None

    if not isinstance(data, dict) or data.get("status") != "completed":
        raise ProviderError("모델이 답변을 끝까지 생성하지 못했습니다.")

    parts = []
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            text = part.get("text") if part.get("type") == "output_text" else part.get("refusal")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
    if not parts:
        raise ProviderError("모델에서 표시할 답변을 받지 못했습니다.")
    return "\n".join(parts)
