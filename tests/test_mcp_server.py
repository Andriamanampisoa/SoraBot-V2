import asyncio
import json

import pytest
from starlette.testclient import TestClient

from models import mcp_server
from models.mcp_server import (
    SoraBotMCPServer,
    ToolInputError,
    bounded_int,
    optional_bool,
    require_snowflake,
    tokens_match,
)

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class DummyBot:
    guilds = []

    def is_ready(self):
        return True

    def get_guild(self, guild_id):
        return None


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    monkeypatch.delenv("MCP_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://bots.example.com")
    monkeypatch.delenv("MCP_ALLOWED_GUILD_IDS", raising=False)
    monkeypatch.delenv("MCP_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("MCP_GITHUB_REPOS", raising=False)
    srv = SoraBotMCPServer(DummyBot())
    srv.registry.path = tmp_path / "grok_agents.json"
    return srv


@pytest.fixture
def client(server):
    return TestClient(server.build_app())


def rpc(method, params=None, msg_id=1):
    payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def call_tool(client, name, arguments):
    response = client.post("/mcp", json=rpc("tools/call", {"name": name, "arguments": arguments}), headers=AUTH)
    assert response.status_code == 200
    return response.json()["result"]["content"][0]["text"]


def test_tokens_match_handles_non_ascii_and_length():
    assert tokens_match("Bearer abc", "Bearer abc")
    assert not tokens_match("Bearer é", "Bearer abc")
    assert not tokens_match("", "Bearer abc")


def test_missing_or_wrong_token_is_rejected(client):
    assert client.post("/mcp", json=rpc("ping")).status_code == 401
    assert client.post("/mcp", json=rpc("ping"), headers={"Authorization": "Bearer nope"}).status_code == 401


def test_non_ascii_authorization_header_returns_401_not_500(client):
    response = client.post(
        "/mcp",
        content=json.dumps(rpc("ping")),
        headers={"Authorization": "Bearer caf\xe9".encode("latin-1"), "Content-Type": "application/json"},
    )
    assert response.status_code == 401


def test_repeated_auth_failures_are_rate_limited(client):
    statuses = [client.post("/mcp", json=rpc("ping"), headers={"Authorization": "Bearer bad"}).status_code for _ in range(12)]
    assert statuses[:10] == [401] * 10
    assert statuses[-1] == 429
    # Even a valid token is refused while the lockout lasts.
    assert client.post("/mcp", json=rpc("ping"), headers=AUTH).status_code == 429


def test_initialize_and_tools_list(client):
    response = client.post("/mcp", json=rpc("initialize"), headers=AUTH)
    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "sorabot"
    tools = client.post("/mcp", json=rpc("tools/list"), headers=AUTH).json()["result"]["tools"]
    delegate = next(tool for tool in tools if tool["name"] == "github_list_open_prs")
    assert "discord_user_id" not in delegate["inputSchema"]["properties"]


def test_get_mcp_returns_405(client):
    response = client.get("/mcp", headers=AUTH)
    assert response.status_code == 405
    assert "POST" in response.headers["allow"]


def test_foreign_origin_is_refused_but_configured_origin_is_accepted(client):
    assert client.post("/mcp", json=rpc("ping"), headers={**AUTH, "Origin": "https://evil.example"}).status_code == 403
    assert client.post("/mcp", json=rpc("ping"), headers={**AUTH, "Origin": "https://bots.example.com"}).status_code == 200


def test_oversized_body_and_batch_are_refused(client):
    big = json.dumps(rpc("ping", {"pad": "x" * (70 * 1024)}))
    response = client.post("/mcp", content=big, headers={**AUTH, "Content-Type": "application/json"})
    assert response.status_code == 413
    batch = [rpc("ping", msg_id=i) for i in range(11)]
    assert client.post("/mcp", json=batch, headers=AUTH).status_code == 400
    ok = client.post("/mcp", json=[rpc("ping", msg_id=i) for i in range(3)], headers=AUTH)
    assert ok.status_code == 200 and len(ok.json()) == 3


def test_internal_errors_are_not_leaked(client, server, monkeypatch):
    def boom():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(server, "_tool_definitions", boom)
    body = client.post("/mcp", json=rpc("tools/list"), headers=AUTH).json()
    assert body["error"]["message"] == "Internal error"
    assert "secret" not in json.dumps(body)


def test_short_token_disables_server(monkeypatch):
    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.setenv("MCP_AUTH_TOKEN", "short")
    srv = SoraBotMCPServer(DummyBot())
    assert not srv.is_enabled()
    assert "32" in srv.disabled_reason()


def test_invalid_port_disables_server(monkeypatch):
    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    monkeypatch.setenv("MCP_PORT", "not-a-port")
    assert "MCP_PORT" in SoraBotMCPServer(DummyBot()).disabled_reason()


def test_port_not_parsed_when_disabled(monkeypatch):
    monkeypatch.delenv("MCP_ENABLED", raising=False)
    monkeypatch.setenv("MCP_PORT", "not-a-port")
    SoraBotMCPServer(DummyBot())  # must not raise


def test_strict_argument_validation():
    with pytest.raises(ToolInputError):
        optional_bool({"wait": "false"}, "wait")
    assert optional_bool({}, "wait") is False
    with pytest.raises(ToolInputError):
        bounded_int({"limit": 500}, "limit", default=20, minimum=1, maximum=50)
    with pytest.raises(ToolInputError):
        bounded_int({"limit": True}, "limit", default=20, minimum=1, maximum=50)
    with pytest.raises(ToolInputError):
        require_snowflake({"guild_id": "../1"}, "guild_id")
    assert require_snowflake({"guild_id": "123456789012345678"}, "guild_id") == 123456789012345678


def test_wait_string_is_rejected_by_delegate_tool(client):
    text = call_tool(client, "delegate_to_grok_agent", {"agent": "eng", "prompt": "hi", "wait": "false"})
    assert text.startswith("Error:") and "boolean" in text


def test_delegation_refuses_unregistered_agent(client, server, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("gateway must not be called")

    monkeypatch.setattr(mcp_server.GrokBotGatewayClient, "send_prompt", fail)
    text = call_tool(client, "delegate_to_grok_agent", {"agent": "0123456789abcdef0123", "prompt": "hi"})
    assert text.startswith("Error:") and "not a registered" in text


def test_github_tools_disabled_without_config(client):
    text = call_tool(client, "github_list_open_prs", {"owner": "octo", "repo": "demo"})
    assert text.startswith("Error:") and "disabled" in text


def test_discord_tools_require_guild_allowlist(client):
    assert call_tool(client, "list_guilds", {}).startswith("Error:")
    text = call_tool(client, "list_voice_channels", {"guild_id": "123456789012345678"})
    assert "not allowed" in text


def test_blocking_tools_run_in_worker_thread(server):
    import threading

    seen = {}

    def handler(arguments):
        seen["thread"] = threading.current_thread() is not threading.main_thread()
        return "done"

    result = asyncio.run(server._run_blocking(handler, {}))
    assert result == "done" and seen["thread"]
