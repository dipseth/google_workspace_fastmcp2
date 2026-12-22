"""manage_credentials against the real AuthMiddleware."""

from types import SimpleNamespace

import pytest
from fastmcp import FastMCP

from auth.middleware import AuthMiddleware, CredentialStorageMode
from tools import server_tools

ALICE = "alice@example.com"
BOB = "bob@example.com"


@pytest.fixture
def auth(monkeypatch, tmp_path):
    from google.oauth2.credentials import Credentials

    from config.settings import settings

    monkeypatch.setattr(settings, "credentials_dir", str(tmp_path))
    middleware = AuthMiddleware(storage_mode=CredentialStorageMode.MEMORY_ONLY)
    for user in (ALICE, BOB):
        middleware.save_credentials(user, Credentials(token="t", refresh_token="r"))
    monkeypatch.setattr("auth.context.get_auth_middleware", lambda: middleware)
    return middleware


@pytest.fixture
def call():
    server = FastMCP("t")
    server_tools.setup_server_tools(server)

    async def _call(**args):
        out = await server.call_tool("manage_credentials", args)
        return SimpleNamespace(**out.structured_content)

    return _call


async def test_status_reports_memory_and_file_storage(auth, call, tmp_path):
    out = await call(action="status", email=ALICE)
    assert out.success, out.error
    assert out.credentialInfo["inMemory"] and not out.credentialInfo["fileExists"]

    (tmp_path / "alice_at_example_com_credentials.enc").write_text("{}")
    info = (await call(action="status", email=ALICE)).credentialInfo
    assert info["fileExists"] and info["isEncrypted"] and info["fileSize"] == 2


async def test_status_of_an_unknown_user(auth, call):
    out = await call(action="status", email="nobody@example.com")
    assert not out.success and out.error == "Credentials not found"


async def test_a_signed_in_user_manages_only_their_own(auth, call, monkeypatch):
    monkeypatch.setattr("auth.user_state.principal_email", lambda: ALICE)
    monkeypatch.setattr("auth.user_state.principal_id", lambda: "alice")
    monkeypatch.setattr("auth.user_api_keys.get_accessible_emails", lambda e: {e})
    assert (await call(action="status", email=ALICE)).success
    assert (await call(action="status", email=BOB)).error == "Not your account"


async def test_a_token_without_an_email_is_not_the_operator(auth, call, monkeypatch):
    monkeypatch.setattr("auth.user_state.principal_email", lambda: None)
    monkeypatch.setattr("auth.user_state.principal_id", lambda: "sub:github")
    assert (await call(action="status", email=BOB)).error == "Not your account"


async def test_migrate_is_refused_and_changes_nothing(auth, call):
    out = await call(action="migrate", email=ALICE, new_storage_mode="FILE_PLAINTEXT")
    assert not out.success and out.error == "Not supported"
    assert auth.get_storage_mode() is CredentialStorageMode.MEMORY_ONLY
