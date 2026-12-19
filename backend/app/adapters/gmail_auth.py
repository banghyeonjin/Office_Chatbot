"""일회성 OAuth 요청과 브라우저별 Gmail 권한 갱신."""

import asyncio
import base64
import hashlib
import secrets
import sqlite3
from dataclasses import dataclass, field, replace
from time import monotonic, time
from urllib.parse import urlencode

import httpx

from .. import config
from ..storage import gmail_tokens
from .gmail_mcp import GmailError

READ = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
TOKEN_URL = "https://oauth2.googleapis.com/token"


@dataclass(frozen=True)
class Account:
    email: str
    token: str = field(repr=False)
    expires: float
    send: bool
    connection: str
    persistent: bool = False


@dataclass(frozen=True)
class Login:
    owner: str
    cookie: str
    verifier: str
    expires: float


accounts: dict[str, Account] = {}
pending: dict[str, Login] = {}
_refreshing: dict[str, asyncio.Task] = {}


def cleanup():
    for cache in (accounts, pending):
        for key, item in list(cache.items()):
            if item.expires <= monotonic():
                cache.pop(key, None)


def known(owner: str) -> bool:
    cleanup()
    return (owner in accounts or any(item.owner == owner for item in pending.values())
            or gmail_tokens.known(owner))


def disconnect(owner: str):
    _refreshing.pop(owner, None)
    accounts.pop(owner, None)
    for key, item in list(pending.items()):
        if item.owner == owner:
            pending.pop(key, None)
    try:
        gmail_tokens.remove(owner)
    except (OSError, sqlite3.Error):
        raise GmailError("token_store") from None


def configured():
    return bool(config.GMAIL_CLIENT_ID and config.GMAIL_CLIENT_SECRET)


def expire_access(account: Account):
    """Google이 조기에 거부한 토큰은 다음 요청에서 갱신한다. 발송을 재시도하지 않는다."""
    for owner, current in list(accounts.items()):
        if current is account:
            accounts.pop(owner, None)
            break


def _access(data: dict) -> tuple[str, float]:
    token = data["access_token"]
    expires = monotonic() + int(data["expires_in"]) - 60
    if not isinstance(token, str) or not token or expires <= monotonic():
        raise ValueError("invalid access token response")
    return token, expires


async def _restore(owner: str):
    try:
        grant = gmail_tokens.load(owner)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise GmailError("token_store") from None
    if not grant:
        return None
    if grant.client_id != config.GMAIL_CLIENT_ID:
        disconnect(owner)
        return None
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(TOKEN_URL, data={
                "client_id": config.GMAIL_CLIENT_ID, "client_secret": config.GMAIL_CLIENT_SECRET,
                "grant_type": "refresh_token", "refresh_token": grant.refresh,
            })
        # 갱신 중 연결 해제 또는 재로그인을 했다면 오래된 응답을 버린다.
        if _refreshing.get(owner) is not asyncio.current_task():
            return None
        data = response.json()
        if response.status_code == 400 and data.get("error") == "invalid_grant":
            disconnect(owner)
            return None
        response.raise_for_status()
        token, expires = _access(data)
        scopes = data["scope"].split() if "scope" in data else None
        if grant.deadline <= time() or (scopes is not None and READ not in scopes):
            disconnect(owner)
            return None
        updated = replace(grant, refresh=data.get("refresh_token") or grant.refresh,
                          send=grant.send if scopes is None else SEND in scopes)
        if updated != grant:
            gmail_tokens.save(owner, updated)
        account = Account(grant.email, token, min(expires, monotonic() + grant.deadline - time()),
                          updated.send, grant.connection, True)
        accounts[owner] = account
        return account
    except (TimeoutError, httpx.HTTPError, LookupError, AttributeError, TypeError, ValueError):
        # 일시적 네트워크 오류 때문에 정상적인 갱신 권한을 버리지 않는다.
        raise GmailError("refresh") from None
    except (OSError, sqlite3.Error):
        raise GmailError("token_store") from None


async def account_for(owner: str | None) -> Account | None:
    if not owner:
        return None
    cleanup()
    if owner in accounts:
        return accounts[owner]
    if not configured():
        return None
    task = _refreshing.get(owner)
    if task is None:
        def release(done):
            if _refreshing.get(owner) is done:
                _refreshing.pop(owner, None)
            if not done.cancelled():
                done.exception()  # 대기하던 요청이 끊어진 경우에도 예외를 회수한다.

        task = asyncio.create_task(_restore(owner))
        _refreshing[owner] = task
        task.add_done_callback(release)
    restored = await asyncio.shield(task)
    return restored if accounts.get(owner) is restored else None


def start(owner: str):
    cleanup()
    if not configured():
        raise GmailError("install")
    if owner in accounts:
        raise GmailError("connected")
    disconnect(owner)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    login = Login(owner, secrets.token_urlsafe(32), verifier, monotonic() + 600)
    pending[state] = login
    params = {"client_id": config.GMAIL_CLIENT_ID, "redirect_uri": config.GMAIL_REDIRECT_URI,
              "response_type": "code", "scope": f"openid email {READ} {SEND}", "state": state,
              "access_type": "offline", "prompt": "select_account consent",
              "code_challenge": challenge, "code_challenge_method": "S256"}
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), login.cookie


async def finish(state: str, cookie: str, code: str):
    cleanup()
    login = pending.get(state)
    if not login or not cookie or not secrets.compare_digest(cookie.encode(), login.cookie.encode()) or not code:
        raise GmailError("login")
    # 교환 중 같은 콜백을 다시 사용할 수 없게 하고 연결 취소도 반영한다.
    lock = Login(login.owner, "", "", login.expires)
    pending[state] = lock
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            response = await client.post(TOKEN_URL, data={
                "client_id": config.GMAIL_CLIENT_ID, "client_secret": config.GMAIL_CLIENT_SECRET,
                "redirect_uri": config.GMAIL_REDIRECT_URI, "code": code,
                "grant_type": "authorization_code", "code_verifier": login.verifier,
            })
            data = response.raise_for_status().json()
        scopes = data["scope"].split()
        if READ not in scopes:
            raise GmailError("permission")
        token, expires = _access(data)
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            info = await client.get("https://openidconnect.googleapis.com/v1/userinfo",
                                    headers={"Authorization": "Bearer " + token})
            profile = info.raise_for_status().json()
        if not profile.get("email_verified") or not profile.get("email"):
            raise GmailError("login")
        if pending.get(state) is not lock or login.expires <= monotonic() or expires <= monotonic():
            raise GmailError("login")
        account = Account(profile["email"], token, expires, SEND in scopes, secrets.token_urlsafe(16))
        if data.get("refresh_token"):
            grant = gmail_tokens.Grant(account.email, account.send, account.connection, data["refresh_token"],
                                       config.GMAIL_CLIENT_ID, time() + gmail_tokens.SESSION_SECONDS)
            try:
                gmail_tokens.save(login.owner, grant)
                account = replace(account, persistent=True)
            except (OSError, sqlite3.Error):
                pass  # 저장할 수 없으면 평문으로 대체하지 않고 화면에 단기 연결로 알린다.
        accounts[login.owner] = account
        return account.persistent
    except (httpx.HTTPError, LookupError, AttributeError, TypeError, ValueError):
        raise GmailError("login") from None
    finally:
        pending.pop(state, None)
