import hashlib
import json
from datetime import date
from uuid import UUID

import httpx

from .. import config
from .openai import ProviderError, embed_examples


async def search(question: str, as_of: date, clauses: list[dict], form_ref: str | None = None) -> list[str]:
    """허용된 예시 원문만 색인하고 시행 중인 후보 ID를 유사도순으로 반환한다."""
    if not clauses:
        return []
    if any(c["source_type"] != "example" or c["access"] != "demo" for c in clauses):
        raise ProviderError("예시 자료의 사용 권한을 확인해 주세요.")

    base = f"{config.CHROMA_URL}/api/v2/tenants/default_tenant/databases/default_database/collections"
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            query = (await embed_examples([question]))[0]
            # 자료나 벡터 사양이 바뀌면 이전 색인을 덮어쓰지 않는다.
            spec = ["policy-v2", config.OPENAI_EMBEDDING_MODEL, len(query), clauses]
            digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            collection = await client.post(base, json={
                "name": f"office-demo-{digest[:24]}", "get_or_create": True,
            })
            collection.raise_for_status()
            url = f"{base}/{UUID(collection.json()['id'])}"
            count = await client.get(f"{url}/count")
            count.raise_for_status()
            if count.json() != len(clauses):
                documents = [f"{c['article']} {c['quote']}" for c in clauses]
                embeddings = await embed_examples(documents)
                if any(len(row) != len(query) for row in embeddings):
                    raise ProviderError("규정 색인과 질문의 벡터 차원이 다릅니다.")
                metadata = [{
                    **{k: v for k, v in c.items() if k not in ("id", "quote")},
                    "start": date.fromisoformat(c["effective_date"]).toordinal(),
                    "end": date.fromisoformat(c.get("expires_before", "9999-12-31")).toordinal(),
                } for c in clauses]
                saved = await client.post(f"{url}/upsert", json={
                    "ids": [c["id"] for c in clauses], "documents": documents,
                    "metadatas": metadata, "embeddings": embeddings,
                })
                saved.raise_for_status()

            filters = [
                {"access": "demo"}, {"source_type": "example"},
                {"start": {"$lte": as_of.toordinal()}}, {"end": {"$gt": as_of.toordinal()}},
            ]
            if form_ref:
                filters.append({"form_ref": form_ref})
            response = await client.post(f"{url}/query", json={
                "query_embeddings": [query], "n_results": min(12, len(clauses)),
                "where": {"$and": filters},
                "include": ["distances"],
            })
            response.raise_for_status()
            ids = response.json()["ids"][0]
            if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids):
                raise ValueError
            return ids
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise ProviderError("규정 색인에 접근할 권한이 없습니다.") from None
        raise ProviderError("ChromaDB 규정 색인 생성 또는 조회에 실패했습니다.") from None
    except (httpx.RequestError, httpx.InvalidURL):
        raise ProviderError("ChromaDB에 연결할 수 없습니다. 서버 실행 상태와 주소를 확인해 주세요.") from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise ProviderError("규정 색인의 데이터 형식을 확인할 수 없습니다.") from None
