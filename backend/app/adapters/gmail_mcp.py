"""Google 공식 Gmail MCP의 stateless Streamable HTTP 클라이언트."""

import asyncio
import json
import secrets

import httpx

ENDPOINT = "https://gmailmcp.googleapis.com/mcp/v1"
PROTOCOL = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "office-chatbot", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
}


GUIDANCE = {
    "refresh": "Google 연결을 갱신하지 못했습니다. 네트워크와 OAuth 설정을 확인한 뒤 연결 새로고침을 눌러 주세요.",
    "token_store": "저장된 Gmail 연결을 처리할 수 없습니다. Windows 계정과 저장 폴더 권한을 확인하세요.",
    "auth": "Google 인증이 거부됐습니다. Gmail에서 연결 새로고침을 눌러 주세요. 반복되면 OAuth 클라이언트의 AI 에이전트 설정을 확인하세요.",
    "agent_client": "Google Auth Platform → Clients에서 현재 OAuth 클라이언트의 ‘Use this client for an AI-powered agent’를 선택한 뒤 다시 연결하세요.",
    "mcp_disabled": "OAuth 클라이언트와 같은 Google Cloud 프로젝트에서 Gmail MCP API(gmailmcp.googleapis.com)를 사용 설정하세요.",
    "gmail_disabled": "OAuth 클라이언트와 같은 Google Cloud 프로젝트에서 Gmail API(gmail.googleapis.com)를 사용 설정하세요.",
    "service_disabled": "OAuth 클라이언트가 속한 Google Cloud 프로젝트에서 Gmail API와 Gmail MCP API를 모두 사용 설정하세요.",
    "scope": "Google에서 이 도구의 OAuth 권한이 부족하다고 응답했습니다. 계정을 다시 연결하고 읽기와 보내기 권한을 모두 확인하세요.",
    "forbidden": "Google이 접근을 거부했습니다. OAuth 클라이언트의 AI 에이전트 설정과 계정의 앱 접근 정책을 확인하세요.",
    "policy_block": "Google의 계정 또는 관리자 정책이 이 작업을 차단했습니다. 계정의 AI 에이전트 접근 설정을 확인하세요.",
    "denied": "Google 추가 승인에서 요청이 거절됐습니다.",
    "invalid_input": "Google이 요청 형식을 거부했습니다. 수신자 주소와 첨부 형식을 확인하세요.",
    "too_large": "Google이 요청 크기를 거부했습니다. 첨부 크기를 줄이고 새 미리보기를 확인하세요.",
    "quota": "Google 사용 한도에 도달했습니다. 한도와 보낸편지함을 확인하세요.",
    "tool": "공식 Gmail MCP에서 요청한 도구를 찾지 못했습니다. MCP 연결 진단에서 도구 목록을 확인하세요.",
    "protocol": "Google에서 MCP 요청 헤더 또는 프로토콜 형식을 거부했습니다. 서버 버전과 요청 규격을 확인하세요.",
    "policy": "Google 추가 승인 양식을 처리할 수 없어 중단했습니다. 자동 승인하지 않습니다.",
    "rejected": "Google이 요청을 거부했습니다. MCP 연결 진단으로 API와 도구 목록을 확인하세요.",
    "unknown": "Google의 처리 결과를 확인하지 못했습니다. 발송 요청이었다면 보낸편지함을 먼저 확인하세요.",
}


class GmailError(Exception):
    def __init__(self, code: str, http_status=None, rpc_code=None):
        self.code = code
        self.http_status = http_status
        self.rpc_code = rpc_code
        super().__init__(code)

    def guidance(self):
        # 사용자 주소·메일 내용이 담길 수 있는 응답 원문을 로그와 브라우저에 전달하지 않는다.
        codes = [self.code]
        if self.http_status:
            codes.append(f"HTTP {self.http_status}")
        if self.rpc_code:
            codes.append(f"RPC {self.rpc_code}")
        return GUIDANCE[self.code] + " (" + " · ".join(codes) + ")"


def rejection(packet: dict, http_status: int) -> GmailError:
    """HTTP, JSON-RPC, Google 도구 오류를 고정된 안내 코드로만 변환한다."""
    result = packet.get("result") or {}
    error = packet.get("error") or result.get("_meta", {}).get("google.com/error") or {}
    number = error.get("code") if isinstance(error, dict) else None
    rpc = number if isinstance(number, int) and -32768 <= number < 0 else None
    status = number if isinstance(number, int) and 400 <= number <= 599 else http_status
    # 일부 Google 응답은 구조화된 사유 없이 content에만 오류를 제공한다.
    info = json.dumps([error, result.get("content", [])], ensure_ascii=False).lower()
    if status >= 500 or status == 408 or rpc in (-32603, -32000):
        code = "unknown"
    elif "service_disabled" in info or "has not been used in project" in info or "accessnotconfigured" in info:
        code = ("mcp_disabled" if "gmailmcp.googleapis.com" in info else
                "gmail_disabled" if "gmail.googleapis.com" in info else "service_disabled")
    elif "access_token_scope_insufficient" in info or "insufficient authentication scopes" in info:
        code = "scope"
    elif "adminpolicyblock" in info or "admin_policy" in info or "administrator has blocked" in info:
        code = "policy_block"
    elif "userdeniedaction" in info or "user declined" in info:
        code = "denied"
    elif "ai-powered agent" in info or "ai agent client" in info:
        code = "agent_client"
    elif status == 401 or "unauthenticated" in info or "invalid_token" in info:
        code = "auth"
    elif status == 429 or "resource_exhausted" in info:
        code = "quota"
    elif status == 403 or "permission_denied" in info:
        code = "forbidden"
    elif status == 413:
        code = "too_large"
    elif rpc in (-32020, -32600, -32700) or "protocol version" in info:
        code = "protocol"
    elif rpc == -32021:
        code = "policy"
    elif rpc == -32601 or "unknown tool" in info:
        code = "tool"
    elif rpc == -32602 or "invalid_argument" in info:
        code = "invalid_input"
    elif rpc is not None or "unavailable" in info or "deadline_exceeded" in info:
        code = "unknown"
    else:
        code = "rejected"
    return GmailError(code, http_status, rpc)


class Approval(Exception):
    def __init__(self, result):
        request = result["inputRequests"]["approval_choice"]
        params = request["params"]
        if request["method"] != "elicitation/create" or params["mode"] != "form":
            raise GmailError("policy")
        schema = params["requestedSchema"]["properties"]["approval_choice"]
        labels = dict(zip(schema["enum"], schema["enumNames"]))
        if not {"ALLOW_ONCE", "DENY_ONCE"} <= labels.keys() or not result.get("requestState"):
            raise GmailError("policy")
        self.state = result["requestState"]
        self.prompt = {"message": params["message"], "question": schema.get("title") or "이번 작업을 허용할까요?",
                       "allow": labels["ALLOW_ONCE"], "deny": labels["DENY_ONCE"]}
        super().__init__("approval")


async def read_response(response: httpx.Response, request_id: int):
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        lines = []
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                lines.append(line[5:].lstrip())
            elif not line and lines:
                packet = json.loads("\n".join(lines))
                if packet.get("id") == request_id:
                    return packet
                lines = []
        if lines:
            return json.loads("\n".join(lines))
        raise GmailError("unknown")
    return json.loads(await response.aread())


def unpack(packet, request_id, http_status, method):
    if http_status >= 400:
        raise rejection(packet, http_status)
    if packet.get("id") != request_id:
        raise GmailError("unknown")
    if "error" in packet:
        raise rejection(packet, http_status)
    result = packet["result"]
    if result.get("isError"):
        raise rejection(packet, http_status)
    if method == "tools/list":
        return result
    if result.get("resultType") == "input_required":
        raise Approval(result)
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for item in result.get("content", []):
        if item.get("type") == "text":
            data = json.loads(item["text"])
            if isinstance(data, dict):
                return data
    raise GmailError("unknown")


async def call(token: str, tool: str, arguments: dict, *, state=None, choice=None):
    if tool not in ("search_threads", "send_message"):
        raise GmailError("policy")
    params = {"name": tool, "arguments": arguments, "_meta": META}
    if state:
        if choice not in ("ALLOW_ONCE", "DENY_ONCE"):
            raise GmailError("policy")
        params["requestState"] = state
        params["inputResponses"] = {"approval_choice": {"action": "accept",
                                                      "content": {"approval_choice": choice}}}
    return await _rpc(token, "tools/call", params)


async def available_tools(token: str):
    names = set()
    params = {"_meta": META}
    for _ in range(4):
        result = await _rpc(token, "tools/list", params)
        if not isinstance(result.get("tools"), list):
            raise GmailError("unknown")
        names.update(item.get("name") for item in result["tools"] if isinstance(item, dict))
        if not result.get("nextCursor"):
            break
        params["cursor"] = result["nextCursor"]
    return {"search": "search_threads" in names, "send": "send_message" in names}


async def _rpc(token, method, params):
    request_id = secrets.randbelow(2**31 - 1) + 1
    body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    headers = {"Authorization": "Bearer " + token, "MCP-Protocol-Version": PROTOCOL,
               "Mcp-Method": method,
               "Accept": "application/json, text/event-stream", "Accept-Language": "ko-KR"}
    if method == "tools/call":
        headers["Mcp-Name"] = params["name"]
    try:
        async with asyncio.timeout(55), httpx.AsyncClient(timeout=45, trust_env=False) as client:
            async with client.stream("POST", ENDPOINT, json=body, headers=headers) as response:
                try:
                    packet = await read_response(response, request_id)
                except (ValueError, GmailError):
                    if response.status_code < 400:
                        raise
                    packet = {}
                return unpack(packet, request_id, response.status_code, method)
    except (TimeoutError, httpx.HTTPError, LookupError, AttributeError, ValueError, TypeError):
        raise GmailError("unknown") from None
