##
## SORABOT, 2026
## grokbot_gateway.py
## File description:
## Minimal HTTP client for the unofficial Grok Bot local gateway (Tailscale / LAN).
##

from __future__ import annotations

import http.client
import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger("sorabot.grok")

# Upper bound for a prompt sent to an agent (characters).
MAX_PROMPT_LENGTH = 4000
# Time allowed for the agent to start working after a prompt is accepted.
START_GRACE_SECONDS = 10.0


class GrokBotGatewayError(RuntimeError):
    """
    Raised when the Grok Bot gateway is unreachable or rejects a request.

    The message is safe to show in Discord; details are logged server-side.
    """


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the Authorization header is never forwarded elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler)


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
        parsed = urlparse(raw_url) if raw_url else None
        self.url_error: str | None = None
        if parsed is not None and (parsed.scheme not in {"http", "https"} or not parsed.netloc):
            self.url_error = "GROKBOT_GATEWAY_URL must be an http:// or https:// URL."
            raw_url = ""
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
            raise GrokBotGatewayError(self.url_error or "GROKBOT_GATEWAY_URL is not set.")
        result = self._request_json("GET", "/health", auth=False)
        return result if isinstance(result, dict) else {"raw": result}

    def command(self, name: str, body: dict[str, Any] | None = None) -> Any:
        """Authenticated POST /api/<name>."""
        if not self.is_configured():
            raise GrokBotGatewayError(
                self.url_error
                or "Grok Bot gateway is not configured. "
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

    def agent_exists(self, agent_id: str) -> bool:
        """Return True when ``agent_id`` is present in the live roster."""
        needle = (agent_id or "").strip().lower()
        if not needle:
            return False
        for agent in self.list_agents():
            for key in ("id", "agentId", "uuid"):
                if str(agent.get(key) or "").strip().lower() == needle:
                    return True
        return False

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

        When ``wait`` is True, wait for the agent to start then go idle, and
        attach a best-effort ``reply`` only if the transcript tail changed
        after the prompt was sent (never a stale previous answer).
        """
        agent_id = (agent_id or "").strip()
        prompt = (prompt or "").strip()
        if not agent_id:
            raise GrokBotGatewayError("agent_id is required.")
        if not prompt:
            raise GrokBotGatewayError("prompt is required.")
        if len(prompt) > MAX_PROMPT_LENGTH:
            raise GrokBotGatewayError(f"prompt is too long (max {MAX_PROMPT_LENGTH} characters).")

        before = self._best_effort_reply(agent_id) if wait else None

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
        if reply is not None and reply == before:
            reply = None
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
        start_grace: float = START_GRACE_SECONDS,
    ) -> bool:
        """
        Return True once the agent has been seen running and is idle again.

        If the agent is never seen running within ``start_grace`` seconds, it
        is treated as already done (fast task); the caller compares transcript
        snapshots so a stale reply is never returned.
        """
        start = time.monotonic()
        deadline = start + max(timeout, 1.0)
        seen_running = False
        while time.monotonic() < deadline:
            agent = self._find_agent(agent_id)
            if agent is not None:
                running = self._agent_is_running(agent)
                if running:
                    seen_running = True
                elif seen_running or time.monotonic() - start >= start_grace:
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

        try:
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            with _OPENER.open(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:400] if exc.fp else ""
            except Exception:
                pass
            logger.warning("Grok gateway HTTP %s on %s: %s", exc.code, path, detail)
            if 300 <= exc.code < 400:
                raise GrokBotGatewayError(
                    f"Gateway returned a redirect on {path}; redirects are refused."
                ) from exc
            raise GrokBotGatewayError(f"Gateway HTTP {exc.code} on {path}.") from exc
        except urllib.error.URLError as exc:
            logger.warning("Grok gateway unreachable (%s): %s", path, exc.reason)
            raise GrokBotGatewayError("Gateway unreachable.") from exc
        except TimeoutError as exc:
            logger.warning("Grok gateway timeout on %s", path)
            raise GrokBotGatewayError("Gateway timeout.") from exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            logger.warning("Grok gateway error on %s: %r", path, exc)
            raise GrokBotGatewayError("Gateway communication error.") from exc

        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw}
