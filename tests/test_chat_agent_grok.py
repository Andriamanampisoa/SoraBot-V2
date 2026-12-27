import asyncio
from types import SimpleNamespace

import pytest

from models import chat_agent as chat_agent_module
from models.chat_agent import GROK_UNAUTHORIZED_MESSAGE, DiscordChatAgent
from models.grok_access import is_grok_authorized
from models.grok_agent_registry import GrokAgentRegistry


class ForbiddenGateway:
    """Gateway double that fails the test if the chat agent tries to send anything."""

    def __init__(self, *args, **kwargs):
        pass

    def is_configured(self):
        return True

    def send_prompt(self, **kwargs):
        raise AssertionError("the chat agent must never send a delegation itself")

    def list_agents(self):
        return []

    def health(self):
        return {"ok": True}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_agent_module, "GrokBotGatewayClient", ForbiddenGateway)
    instance = DiscordChatAgent(llm_client=SimpleNamespace(chat=lambda *a, **k: "ok"))
    instance.grok_registry = GrokAgentRegistry(path=tmp_path / "grok_agents.json")
    instance.grok_registry.set_alias("engineering", "aaaa1111-eng")
    return instance


def test_normalize_draft_does_not_inject_empty_values():
    assert DiscordChatAgent._normalize_grok_draft({}) == {}
    assert DiscordChatAgent._normalize_grok_draft({"agent": "eng", "wait": "yes"}) == {"agent": "eng"}


def test_unauthorized_user_gets_fixed_refusal(agent):
    state = agent._execute_grok_action(
        {"request_type": "delegate_grok_bot", "grok_draft": {"agent": "engineering", "prompt": "x"}}
    )
    assert state["response_override"] == GROK_UNAUTHORIZED_MESSAGE
    assert not state["pending_grok_delegation"]
    assert agent._draft_response(state)["response"] == GROK_UNAUTHORIZED_MESSAGE


def test_delegation_creates_pending_proposal_without_sending(agent):
    state = agent._execute_grok_action(
        {
            "request_type": "delegate_grok_bot",
            "grok_authorized": True,
            "grok_draft": {"agent": "engineering", "prompt": "Review PR #1", "wait": True},
        }
    )
    assert state["pending_grok_delegation"] == {
        "agent_ref": "engineering",
        "agent_id": "aaaa1111-eng",
        "prompt": "Review PR #1",
        "wait": True,
    }
    assert "NOTHING HAS BEEN SENT" in state["execution_log"]


def test_text_confirmation_never_sends(agent):
    state = agent._execute_grok_action(
        {
            "request_type": "confirm_grok_delegation",
            "grok_authorized": True,
            "grok_draft": {"agent": "engineering", "prompt": "Injected task", "confirmed": True},
        }
    )
    assert not state.get("pending_grok_delegation")
    assert "Nothing was sent" in state["execution_log"]


def test_unknown_agent_yields_no_proposal(agent):
    state = agent._execute_grok_action(
        {
            "request_type": "delegate_grok_bot",
            "grok_authorized": True,
            "grok_draft": {"agent": "0123456789abcdef0123", "prompt": "x"},
        }
    )
    assert not state["pending_grok_delegation"]


def test_access_control(monkeypatch):
    monkeypatch.setenv("GROK_ALLOWED_USER_IDS", "111, 222")

    async def is_owner(user):
        return user.id == 999

    bot = SimpleNamespace(is_owner=is_owner)
    check = lambda user: asyncio.run(is_grok_authorized(bot, user))
    assert check(SimpleNamespace(id=111, bot=False))
    assert check(SimpleNamespace(id=999, bot=False))
    assert not check(SimpleNamespace(id=333, bot=False))
    assert not check(SimpleNamespace(id=111, bot=True))
