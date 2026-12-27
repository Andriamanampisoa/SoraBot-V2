##
## SORABOT, 2026
## grokbot_gateway.py
## File description:
## Minimal HTTP client for the unofficial Grok Bot local gateway (Tailscale / LAN).
##

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Optional


class GrokBotGatewayError(RuntimeError):
    """Raised when the Grok Bot gateway is unreachable or rejects a request."""


class GrokBotGatewayClient:
    """
    Client for POST /api/<command> against a running Grok Bot host gateway.

    The gateway is undocumented and must stay off the public internet.
    Reach it via Tailscale, VPN, or an SSH tunnel only.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
    ):
        raw_url = (
            base_url
            or os.getenv("GROKBOT_GATEWAY_URL")
            or os.getenv("SAND_GATEWAY_URL")
            or ""
        ).strip().rstrip("/")
        self.base_url = raw_url
        self.token = (
            token
            or os.getenv("GROKBOT_GATEWAY_TOKEN")
            or os.getenv("SAND_GATEWAY_TOKEN")
            or ""
        ).strip()
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.base_url and self.token)

    def health(self) -> dict[str, Any]:
        """Unauthenticated GET /health."""
        if not self.base_url:
            raise GrokBotGatewayError("GROKBOT_GATEWAY_URL is not set.")
        return self._request_json("GET", "/health", auth=False)

    def command(self, name: str, body: dict[str, Any] | None = None) -> Any:
        """Authenticated POST /api/<name>."""
        if not self.is_configured():
            raise GrokBotGatewayError(
                "Grok Bot gateway is not configured. "
                "Set GROKBOT_GATEWAY_URL and GROKBOT_GATEWAY_TOKEN (Tailscale only)."
            )
        return self._request_json("POST", f"/api/{name}", body=body if body is not None else {})

    def list_agents(self) -> list[dict[str, Any]]:
        result = self.command("listAgents", {})
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        if isinstance(result, dict):
            for key in ("agents", "items", "data"):
                value = result.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        return []

    def send_prompt(
        self,
        *,
        agent_id: str,
        prompt: str,
        wait: bool = False,
        wait_timeout: float = 120.0,
        poll_interval: float = 2.0,
    ) -> dict[str, Any]:
        """
        Send a prompt to an agent. Host returns ``{accepted: true}``.

        When ``wait`` is True, poll ``listAgents`` until the agent is idle
        and attach a best-effort ``reply`` from transcript tail when available.
        """
        agent_id = (agent_id or "").strip()
        prompt = (prompt or "").strip()
        if not agent_id:
            raise GrokBotGatewayError("agent_id is required.")
        if not prompt:
            raise GrokBotGatewayError("prompt is required.")

        acceptance = self.command(
            "sendPrompt",
            {"agentId": agent_id, "prompt": prompt},
        )
        if not isinstance(acceptance, dict):
            acceptance = {"accepted": True, "raw": acceptance}

        if not wait:
            return {
                "accepted": bool(acceptance.get("accepted", True)),
                "agent_id": agent_id,
                "result": acceptance,
            }

        idle = self.wait_until_idle(
            agent_id,
            timeout=wait_timeout,
            poll_interval=poll_interval,
        )
        reply = self._best_effort_reply(agent_id)
        return {
            "accepted": bool(acceptance.get("accepted", True)),
            "agent_id": agent_id,
            "idle": idle,
            "reply": reply,
            "result": acceptance,
        }

    def wait_until_idle(
        self,
        agent_id: str,
        *,
        timeout: float = 120.0,
        poll_interval: float = 2.0,
    ) -> bool:
        deadline = time.monotonic() + max(timeout, 1.0)
        while time.monotonic() < deadline:
            agent = self._find_agent(agent_id)
            if agent is None:
                time.sleep(poll_interval)
                continue
            if not self._agent_is_running(agent):
                return True
            time.sleep(poll_interval)
        return False

    def _find_agent(self, agent_id: str) -> Optional[dict[str, Any]]:
        needle = agent_id.strip().lower()
        for agent in self.list_agents():
            for key in ("id", "agentId", "uuid"):
                value = str(agent.get(key) or "").strip().lower()
                if value and value == needle:
                    return agent
            name = str(agent.get("name") or "").strip().lower()
            if name and name == needle:
                return agent
        return None

    @staticmethod
    def _agent_is_running(agent: dict[str, Any]) -> bool:
        if "isRunning" in agent:
            return bool(agent.get("isRunning"))
        status = str(agent.get("status") or agent.get("state") or "").strip().lower()
        if status in {"running", "busy", "thinking", "working", "active"}:
            return True
        if status in {"idle", "ready", "stopped", "complete", "completed"}:
            return False
        return bool(agent.get("running"))

    def _best_effort_reply(self, agent_id: str) -> Optional[str]:
        try:
            tail = self.command("getAgentTranscriptTail", {"id": agent_id})
        except GrokBotGatewayError:
            return None

        if isinstance(tail, dict):
            for key in ("reply", "text", "content", "message"):
                value = tail.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            entries = tail.get("entries") or tail.get("messages") or tail.get("items")
            if isinstance(entries, list) and entries:
                last = entries[-1]
                if isinstance(last, dict):
                    for key in ("content", "text", "message", "body"):
                        value = last.get(key)
                        if isinstance(value, str) and value.strip():
                            return value.strip()
                elif isinstance(last, str) and last.strip():
                    return last.strip()
        elif isinstance(tail, str) and tail.strip():
            return tail.strip()
        return None

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> Any:
        url = f"{self.base_url}{path}"
        data = None
        headers = {
            "Accept": "application/json",
            "User-Agent": "SoraBot-GrokBridge/1.0",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.token:
                raise GrokBotGatewayError("GROKBOT_GATEWAY_TOKEN is not set.")
            headers["Authorization"] = f"Bearer {self.token}"

        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            raise GrokBotGatewayError(f"Gateway HTTP {exc.code} on {path}: {detail[:400]}") from exc
        except urllib.error.URLError as exc:
            raise GrokBotGatewayError(f"Gateway unreachable at {self.base_url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise GrokBotGatewayError(f"Gateway timeout talking to {self.base_url}") from exc

        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw}
