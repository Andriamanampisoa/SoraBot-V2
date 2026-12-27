import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from models import grok_proposals
from models.grok_proposals import GrokProposalStore
from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError


# ------------------------------ Proposals ------------------------------ #

def make_store(ttl=600):
    store = GrokProposalStore(ttl_seconds=ttl)
    proposal = store.create(author_id=1, channel_id=2, agent_ref="eng", agent_id="aaaa1111", prompt="do it")
    return store, proposal


def test_only_author_can_consume_and_only_once():
    store, proposal = make_store()
    assert store.consume(proposal.proposal_id, user_id=999) is None
    assert store.get(proposal.proposal_id) is not None  # still pending for the author
    consumed = store.consume(proposal.proposal_id, user_id=1)
    assert consumed == proposal and consumed.prompt == "do it"
    assert store.consume(proposal.proposal_id, user_id=1) is None


def test_expired_proposal_cannot_be_consumed(monkeypatch):
    store, proposal = make_store(ttl=10)
    now = grok_proposals.time.monotonic()
    monkeypatch.setattr(grok_proposals.time, "monotonic", lambda: now + 11)
    assert store.consume(proposal.proposal_id, user_id=1) is None
    assert len(store) == 0


# ------------------------------- Gateway ------------------------------- #

def test_invalid_scheme_is_not_configured():
    client = GrokBotGatewayClient(base_url="file:///etc/passwd", token="x")
    assert not client.is_configured()
    with pytest.raises(GrokBotGatewayError):
        client.command("listAgents")


def test_prompt_length_is_bounded():
    client = GrokBotGatewayClient(base_url="http://127.0.0.1:1", token="x")
    with pytest.raises(GrokBotGatewayError, match="too long"):
        client.send_prompt(agent_id="a", prompt="x" * 5000)


def test_redirects_are_refused_and_token_not_forwarded():
    received = {"target_auth": None}

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            received["target_auth"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"[]")

        def log_message(self, *args):
            pass

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/steal")
            self.end_headers()

        def log_message(self, *args):
            pass

    redirector = HTTPServer(("127.0.0.1", 0), Redirector)
    for srv in (target, redirector):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        client = GrokBotGatewayClient(base_url=f"http://127.0.0.1:{redirector.server_port}", token="secret")
        with pytest.raises(GrokBotGatewayError, match="redirect"):
            client.list_agents()
        assert received["target_auth"] is None
    finally:
        target.shutdown()
        redirector.shutdown()


def test_unreachable_gateway_message_is_generic():
    client = GrokBotGatewayClient(base_url="http://127.0.0.1:9", token="secret", timeout=2)
    with pytest.raises(GrokBotGatewayError) as info:
        client.list_agents()
    assert "secret" not in str(info.value)


class FakeGateway(GrokBotGatewayClient):
    """Simulates an agent whose transcript does not change after the prompt."""

    def __init__(self, *, new_reply=None, running_polls=0):
        super().__init__(base_url="http://127.0.0.1:1", token="x")
        self.sent = False
        self.new_reply = new_reply
        self.running_polls = running_polls

    def command(self, name, body=None):
        if name == "sendPrompt":
            self.sent = True
            return {"accepted": True}
        if name == "listAgents":
            running = self.sent and self.running_polls > 0
            if running:
                self.running_polls -= 1
            return [{"id": "agent-1", "isRunning": running}]
        if name == "getAgentTranscriptTail":
            if self.sent and self.new_reply and self.running_polls == 0:
                return {"reply": self.new_reply}
            return {"reply": "old answer"}
        raise AssertionError(name)


def test_wait_never_returns_stale_reply():
    gateway = FakeGateway()
    result = gateway.send_prompt(agent_id="agent-1", prompt="hi", wait=True, wait_timeout=2, poll_interval=0)
    assert result["reply"] is None


def test_wait_returns_new_reply_after_agent_ran():
    gateway = FakeGateway(new_reply="fresh answer", running_polls=2)
    result = gateway.send_prompt(agent_id="agent-1", prompt="hi", wait=True, wait_timeout=2, poll_interval=0)
    assert result["idle"] is True
    assert result["reply"] == "fresh answer"
