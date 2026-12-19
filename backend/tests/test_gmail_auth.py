"""Google OAuth와 MCP만 모의 처리하고 브라우저 쿠키, SQLite, Windows DPAPI는 실제 사용한다."""
import asyncio
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from app import config
from app.adapters import gmail_auth as auth, gmail_mcp
from app.agents import gmail
from app.api.chat import turns
from app.main import app
from app.storage import actions, artifacts, gmail_tokens

ROOT = "/api/gmail/"
HEADERS = {"X-Office-Gmail": "1"}
EMAIL = "robot@example.org"
REFRESH = "simulated-renewal-grant"


def response(data, status=200):
    return httpx.Response(status, json=data, request=httpx.Request("POST", auth.TOKEN_URL))


class GmailFixture(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for storage, name in [(gmail_tokens, "tokens"), (actions, "mail"), (artifacts, "files")]:
            self.enterContext(patch.object(storage, "DATABASE", folder / (name + ".sqlite3")))
        self.enterContext(patch.multiple(config, GMAIL_CLIENT_ID="demo", GMAIL_CLIENT_SECRET="demo-secret",
                                         OPENAI_API_KEY="", OPENAI_MODEL=""))
        self.http = self.enterContext(patch("httpx.AsyncClient.request", side_effect=AssertionError("offline")))
        self.post = self.enterContext(patch("httpx.AsyncClient.post"))
        self.enterContext(patch("httpx.AsyncClient.get", return_value=response(
            {"email_verified": True, "email": EMAIL})))
        self.tools = self.enterContext(patch.object(gmail_mcp, "available_tools",
                                                   return_value={"search": True, "send": True}))
        self.mcp = self.enterContext(patch.object(gmail_mcp, "call", return_value={"threads": []}))
        for cache in (auth.accounts, auth.pending, auth._refreshing, gmail.waiting, gmail.challenges, turns):
            self.addCleanup(cache.clear)
        self.client = self.enterContext(TestClient(app))

    def login(self, *, refresh=REFRESH):
        result = self.client.post(ROOT + "connect", headers=HEADERS)
        self.assertEqual(result.status_code, 200)
        params = parse_qs(urlsplit(result.json()["url"]).query)
        self.assertEqual(params["access_type"], ["offline"])
        self.assertIn("consent", params["prompt"][0])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.owner = self.client.cookies["office_session"]
        self.post.return_value = response(dict(access_token="simulated-access", expires_in=3600,
                                               scope=f"{auth.READ} {auth.SEND}", refresh_token=refresh))
        callback = self.client.get(ROOT + "callback", params={"state": params["state"][0], "code": "simulation"})
        self.assertEqual(callback.status_code, 200)
        self.assertIn(self.owner, auth.accounts)
        self.post.reset_mock()
        self.post.return_value = response({"access_token": "renewed", "expires_in": 3600})

    def status(self):
        return self.client.get(ROOT + "status")


class GmailAuthTests(GmailFixture):
    def test_temporary_when_no_refresh_token(self):
        self.login(refresh=None)
        self.assertFalse(self.status().json()["persistent"])
        self.assertFalse(gmail_tokens.known(self.owner))
        auth.accounts.clear()
        self.assertIsNone(self.status().json()["email"])

    def test_no_plaintext_fallback(self):
        with patch.object(gmail_tokens, "_protect", side_effect=OSError):
            self.login()
        self.assertFalse(self.status().json()["persistent"])
        self.assertFalse(gmail_tokens.DATABASE.exists())


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class WindowsGrantTests(GmailFixture):
    def test_restore_isolation_and_disconnect(self):
        self.login()
        raw = gmail_tokens.DATABASE.read_bytes()
        for value in (self.owner, REFRESH, EMAIL, "simulated-access", "demo-secret"):
            self.assertNotIn(value.encode(), raw)
        auth.accounts.clear()
        other = self.enterContext(TestClient(app))
        self.assertIsNone(other.get(ROOT + "status").json()["email"])
        self.assertEqual(other.post(ROOT + "diagnose", headers=HEADERS).status_code, 401)
        self.post.assert_not_awaited()
        status = self.status()
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()["persistent"])
        self.assertEqual(status.json()["email"], EMAIL)
        self.assertNotIn(REFRESH, status.text)
        self.assertNotIn("renewed", status.text)
        self.assertEqual(self.post.await_args.kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(self.post.await_args.kwargs["data"]["refresh_token"], REFRESH)
        self.assertEqual(self.client.post(ROOT + "diagnose", headers=HEADERS).status_code, 200)
        self.tools.assert_awaited_once_with("renewed")
        self.post.assert_awaited_once()
        self.assertEqual(self.client.post(ROOT + "disconnect", headers=HEADERS).status_code, 200)
        self.assertFalse(gmail_tokens.known(self.owner))
        self.assertIsNone(self.status().json()["email"])

    def test_expiry_preserves_approval_and_sends_once(self):
        self.login()
        preview = self.client.post(ROOT + "preview", headers=HEADERS, json=dict(
            to="demo@example.org", subject="test", body="example", example_only=True)).json()
        auth.accounts[self.owner] = replace(auth.accounts[self.owner], expires=0)
        self.mcp.assert_not_awaited()
        self.mcp.return_value = {"id": "simulated-receipt"}
        body = dict(id=preview["id"], version=preview["version"], action="approve", example_only=True)
        result = self.client.post(ROOT + "decision", headers=HEADERS, json=body)
        self.assertEqual(result.json()["state"], "accepted")
        self.assertEqual(self.client.post(ROOT + "decision", headers=HEADERS, json=body).status_code, 409)
        self.mcp.assert_awaited_once()
        self.assertEqual(self.mcp.await_args.args[:2], ("renewed", "send_message"))
        self.tools.assert_not_awaited()

    def test_auto_after_restart_without_diagnose(self):
        self.login()
        auth.accounts.clear()
        res = self.client.post("/api/requests", json=dict(
            mode="auto", text="지난주 김대리가 보낸 회의 일정 메일을 찾아줘", example_only=True))
        self.assertEqual(res.status_code, 202)
        self.assertEqual(self.client.cookies["office_session"], self.owner)
        result = self.client.get("/api/requests/" + res.json()["request_id"]).json()
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.mcp.assert_awaited_once()
        self.assertEqual(self.mcp.await_args.args[:2], ("renewed", "search_threads"))
        self.tools.assert_not_awaited()

    def test_network_outage_then_revoked(self):
        self.login()
        auth.accounts.clear()
        self.post.side_effect = [httpx.ConnectError("offline"), response({"error": "invalid_grant"}, 400)]
        self.assertEqual(self.status().status_code, 503)
        self.assertTrue(gmail_tokens.known(self.owner))
        self.assertIsNone(self.status().json()["email"])
        self.assertFalse(gmail_tokens.known(self.owner))
        self.assertEqual(self.client.post(ROOT + "search", headers=HEADERS,
                                         json=dict(topic="sample", example_only=True)).status_code, 401)
        self.mcp.assert_not_awaited()

    def test_rotation_and_scope_reduction(self):
        self.login()
        auth.accounts.clear()
        self.post.return_value = response(dict(access_token="new", refresh_token="rotated",
                                                scope=auth.READ, expires_in=3600))
        self.assertFalse(self.status().json()["can_send"])
        auth.accounts.clear()
        self.post.return_value = response(dict(access_token="next", expires_in=3600))
        self.assertFalse(self.status().json()["can_send"])
        self.assertEqual(self.post.await_args.kwargs["data"]["refresh_token"], "rotated")

    def test_early_auth_rejection_refreshes_on_next_request_only(self):
        self.login()
        self.mcp.side_effect = gmail_mcp.GmailError("auth", 401)
        result = self.client.post(ROOT + "search", headers=HEADERS, json=dict(topic="test", example_only=True))
        self.assertEqual(result.status_code, 503)
        self.post.assert_not_awaited()
        self.assertEqual(self.status().json()["email"], EMAIL)
        self.post.assert_awaited_once()
        self.mcp.assert_awaited_once()

    def test_foreign_cookie_cannot_decrypt_grant(self):
        self.login()
        import sqlite3
        from contextlib import closing
        from app.storage.artifacts import owner_key

        with closing(sqlite3.connect(gmail_tokens.DATABASE)) as db, db:
            db.execute("UPDATE grants SET owner=?", (owner_key("unrelated-session"),))
        with self.assertRaises(OSError):
            gmail_tokens.load("unrelated-session")
        self.post.assert_not_awaited()

    def test_retention_limit(self):
        self.login()
        auth.accounts.clear()
        grant = gmail_tokens.load(self.owner)
        with patch.object(gmail_tokens, "time", return_value=grant.deadline + 1):
            self.assertIsNone(self.status().json()["email"])
            gmail_tokens.purge_expired()
        self.assertFalse(gmail_tokens.known(self.owner))
        self.post.assert_not_awaited()

    def test_parallel_refresh_and_disconnect(self):
        self.login()
        auth.accounts.clear()

        async def simulate():
            started, release = asyncio.Event(), asyncio.Event()

            async def slow(*args, **kwargs):
                started.set()
                await release.wait()
                return response(dict(access_token="late", expires_in=3600, refresh_token="rotated"))

            self.post.side_effect = slow
            requests = asyncio.gather(auth.account_for(self.owner), auth.account_for(self.owner))
            await asyncio.wait_for(started.wait(), 3)
            auth.disconnect(self.owner)
            release.set()
            self.assertEqual(await requests, [None, None])

        asyncio.run(simulate())
        self.post.assert_awaited_once()
        self.assertFalse(gmail_tokens.known(self.owner))
        self.assertNotIn(self.owner, auth.accounts)
