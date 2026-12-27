##
## SORABOT, 2026
## mcp_server.py
## File description:
## Remote MCP HTTP server so Grok Bot can call SoraBot tools over HTTPS.
##

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from models.discord_event_tools import is_event_ready, normalize_event_payload
from models.grok_agent_registry import GrokAgentRegistry
from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError


PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "sorabot", "version": "1.0.0"}


class BearerAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, token: str):
        super().__init__(app)
        self.token = token
        self._hits: dict[str, list[float]] = {}

    def _rate_limited(self, key: str, *, limit: int = 60, window: float = 60.0) -> bool:
        now = time.monotonic()
        bucket = [stamp for stamp in self._hits.get(key, []) if now - stamp < window]
        if len(bucket) >= limit:
            self._hits[key] = bucket
            return True
        bucket.append(now)
        self._hits[key] = bucket
        return False

    async def dispatch(self, request: Request, call_next):
        if request.url.path in {"/health", "/"}:
            return await call_next(request)

        if self._rate_limited(request.client.host if request.client else "unknown"):
            return JSONResponse({"error": "rate_limited"}, status_code=429)

        auth = request.headers.get("authorization", "")
        expected = f"Bearer {self.token}"
        if (
            not self.token
            or len(auth) != len(expected)
            or not secrets.compare_digest(auth, expected)
        ):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


class SoraBotMCPServer:
    """
    Minimal MCP JSON-RPC endpoint (initialize / tools/list / tools/call)
    compatible with remote connectors that speak Streamable HTTP style POST.
    """

    def __init__(self, bot):
        self.bot = bot
        self.registry = GrokAgentRegistry()
        self.host = os.getenv("MCP_HOST", "127.0.0.1")
        self.port = int(os.getenv("MCP_PORT", "8765"))
        self.token = (os.getenv("MCP_AUTH_TOKEN") or "").strip()
        self._uvicorn = None

    def is_enabled(self) -> bool:
        flag = (os.getenv("MCP_ENABLED") or "").strip().lower()
        return flag in {"1", "true", "yes", "on"} and bool(self.token)

    def build_app(self) -> Starlette:
        middleware = [Middleware(BearerAuthMiddleware, token=self.token)]
        return Starlette(
            routes=[
                Route("/", self._handle_root, methods=["GET"]),
                Route("/health", self._handle_health, methods=["GET"]),
                Route("/mcp", self._handle_mcp, methods=["GET", "POST", "DELETE"]),
                Route("/mcp/", self._handle_mcp, methods=["GET", "POST", "DELETE"]),
            ],
            middleware=middleware,
        )

    async def start(self) -> None:
        if not self.is_enabled():
            print("MCP server disabled (set MCP_ENABLED=true and MCP_AUTH_TOKEN).")
            return

        import uvicorn

        config = uvicorn.Config(
            self.build_app(),
            host=self.host,
            port=self.port,
            log_level="info",
            access_log=False,
        )
        self._uvicorn = uvicorn.Server(config)
        asyncio.create_task(self._uvicorn.serve())
        print(f"MCP server listening on http://{self.host}:{self.port}/mcp")

    async def stop(self) -> None:
        if self._uvicorn is not None:
            self._uvicorn.should_exit = True

    async def _handle_root(self, request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "name": "SoraBot MCP",
                "mcp": "/mcp",
                "health": "/health",
            }
        )

    async def _handle_health(self, request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "bot_ready": self.bot.is_ready()})

    async def _handle_mcp(self, request: Request) -> Response:
        if request.method == "GET":
            return JSONResponse(
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "serverInfo": SERVER_INFO,
                    "capabilities": {"tools": {}},
                }
            )

        if request.method == "DELETE":
            return Response(status_code=204)

        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status_code=400,
            )

        if isinstance(payload, list):
            responses = [await self._dispatch_rpc(item) for item in payload]
            # Drop notification acknowledgements (None).
            responses = [item for item in responses if item is not None]
            return JSONResponse(responses)

        result = await self._dispatch_rpc(payload)
        if result is None:
            return Response(status_code=202)
        return JSONResponse(result)

    async def _dispatch_rpc(self, message: Any) -> Optional[dict[str, Any]]:
        if not isinstance(message, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        # Notifications have no id.
        is_notification = "id" not in message

        try:
            if method == "initialize":
                result = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                }
            elif method in {"notifications/initialized", "initialized"}:
                return None
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self._tool_definitions()}
            elif method == "tools/call":
                name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    arguments = {}
                text = await self._call_tool(name, arguments)
                result = {
                    "content": [{"type": "text", "text": text}],
                    "isError": text.startswith("Error:"),
                }
            else:
                if is_notification:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
        except Exception as exc:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(exc)[:500]},
            }

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "list_guilds",
                "description": "List Discord guilds the SoraBot is currently in.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "list_voice_channels",
                "description": "List voice and stage channels for a guild.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "guild_id": {"type": "string", "description": "Discord guild snowflake"},
                    },
                    "required": ["guild_id"],
                },
            },
            {
                "name": "create_scheduled_event",
                "description": (
                    "Create a Discord scheduled event. "
                    "Provide ISO-8601 start_time (Europe/Paris offset preferred)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "guild_id": {"type": "string"},
                        "name": {"type": "string"},
                        "start_time": {"type": "string"},
                        "end_time": {"type": "string"},
                        "entity_type": {
                            "type": "string",
                            "enum": ["external", "voice", "stage"],
                        },
                        "location": {"type": "string"},
                        "channel_id": {"type": "string"},
                        "description": {"type": "string"},
                    },
                    "required": ["guild_id", "name", "start_time", "entity_type"],
                },
            },
            {
                "name": "send_forum_message",
                "description": "Post a message in an existing bot-chat forum thread.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "thread_id": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["thread_id", "content"],
                },
            },
            {
                "name": "github_list_open_prs",
                "description": "List open pull requests for a GitHub repository.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "discord_user_id": {
                            "type": "string",
                            "description": "Optional Discord user id to use a linked GitHub token",
                        },
                        "limit": {"type": "integer"},
                    },
                    "required": ["owner", "repo"],
                },
            },
            {
                "name": "github_create_branch",
                "description": "Create a GitHub branch from the default branch.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "branch": {"type": "string"},
                        "discord_user_id": {"type": "string"},
                    },
                    "required": ["owner", "repo", "branch"],
                },
            },
            {
                "name": "list_grok_agents",
                "description": "List registered Grok Bot agent aliases and live roster when reachable.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "delegate_to_grok_agent",
                "description": (
                    "Send a task prompt to a Grok Bot agent via the Tailscale gateway. "
                    "Use an alias from list_grok_agents or a raw agent UUID."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "agent": {"type": "string", "description": "Alias or agent UUID"},
                        "prompt": {"type": "string"},
                        "wait": {"type": "boolean", "default": False},
                    },
                    "required": ["agent", "prompt"],
                },
            },
        ]

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "list_guilds": self._tool_list_guilds,
            "list_voice_channels": self._tool_list_voice_channels,
            "create_scheduled_event": self._tool_create_scheduled_event,
            "send_forum_message": self._tool_send_forum_message,
            "github_list_open_prs": self._tool_github_list_open_prs,
            "github_create_branch": self._tool_github_create_branch,
            "list_grok_agents": self._tool_list_grok_agents,
            "delegate_to_grok_agent": self._tool_delegate_to_grok_agent,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"Error: unknown tool `{name}`"
        result = handler(arguments)
        if asyncio.iscoroutine(result):
            result = await result
        return str(result)

    async def _tool_list_guilds(self, arguments: dict[str, Any]) -> str:
        if not self.bot.is_ready():
            return "Error: Discord bot is not ready yet."
        lines = []
        for guild in self.bot.guilds:
            lines.append(f"- {guild.name} (`{guild.id}`)")
        return "\n".join(lines) if lines else "No guilds."

    async def _tool_list_voice_channels(self, arguments: dict[str, Any]) -> str:
        guild = self._get_guild(arguments.get("guild_id"))
        if guild is None:
            return "Error: guild not found."
        lines = ["Voice channels:"]
        for channel in guild.voice_channels:
            lines.append(f"- #{channel.name} (`{channel.id}`)")
        lines.append("Stage channels:")
        for channel in guild.stage_channels:
            lines.append(f"- #{channel.name} (`{channel.id}`)")
        return "\n".join(lines)

    async def _tool_create_scheduled_event(self, arguments: dict[str, Any]) -> str:
        guild = self._get_guild(arguments.get("guild_id"))
        if guild is None:
            return "Error: guild not found."

        payload = normalize_event_payload(
            {
                "name": arguments.get("name"),
                "description": arguments.get("description"),
                "start_time": arguments.get("start_time"),
                "end_time": arguments.get("end_time"),
                "entity_type": arguments.get("entity_type") or "external",
                "location": arguments.get("location"),
                "channel_id": arguments.get("channel_id"),
            }
        )
        if not is_event_ready(payload):
            return f"Error: incomplete event payload: {payload}"

        try:
            event = await self.bot._create_scheduled_event(
                guild,
                payload,
                reason="Created via SoraBot MCP (Grok Bot)",
            )
        except Exception as exc:
            return f"Error: could not create event: {exc}"

        url = getattr(event, "url", None) or f"https://discord.com/events/{guild.id}/{event.id}"
        return f"Event created: {event.name}\n{url}"

    async def _tool_send_forum_message(self, arguments: dict[str, Any]) -> str:
        thread_id = arguments.get("thread_id")
        content = (arguments.get("content") or "").strip()
        if not content:
            return "Error: content is required."
        try:
            channel_id = int(thread_id)
        except (TypeError, ValueError):
            return "Error: invalid thread_id."

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception as exc:
                return f"Error: channel not found: {exc}"

        try:
            message = await channel.send(content[:2000])
        except Exception as exc:
            return f"Error: could not send message: {exc}"
        return f"Message sent in `{channel_id}` (message id `{message.id}`)."

    def _tool_github_list_open_prs(self, arguments: dict[str, Any]) -> str:
        from models.github_tools import GitHubTools

        owner = str(arguments.get("owner") or "").strip()
        repo = str(arguments.get("repo") or "").strip()
        user_id = str(arguments.get("discord_user_id") or "").strip() or None
        limit = int(arguments.get("limit") or 20)
        try:
            tools = GitHubTools(owner, repo, user_id=user_id)
            result = tools.list_open_pull_requests(limit=limit)
        except Exception as exc:
            return f"Error: {exc}"
        return json.dumps(result, ensure_ascii=False, indent=2)[:4000]

    def _tool_github_create_branch(self, arguments: dict[str, Any]) -> str:
        from models.github_tools import GitHubTools

        owner = str(arguments.get("owner") or "").strip()
        repo = str(arguments.get("repo") or "").strip()
        branch = str(arguments.get("branch") or "").strip()
        user_id = str(arguments.get("discord_user_id") or "").strip() or None
        try:
            tools = GitHubTools(owner, repo, user_id=user_id)
            result = tools.create_branch(branch)
        except Exception as exc:
            return f"Error: {exc}"
        return json.dumps(result, ensure_ascii=False, indent=2)[:4000]

    def _tool_list_grok_agents(self, arguments: dict[str, Any]) -> str:
        lines = [self.registry.format_list()]
        client = GrokBotGatewayClient()
        if not client.is_configured():
            lines.append("\nGateway not configured on SoraBot.")
            return "\n".join(lines)
        try:
            live = client.list_agents()
            lines.append("\nLive gateway roster:")
            for agent in live[:30]:
                agent_id = agent.get("id") or agent.get("agentId") or "?"
                name = agent.get("name") or "(unnamed)"
                lines.append(f"- {name} (`{agent_id}`)")
        except GrokBotGatewayError as exc:
            lines.append(f"\nGateway error: {exc}")
        return "\n".join(lines)

    def _tool_delegate_to_grok_agent(self, arguments: dict[str, Any]) -> str:
        agent_ref = str(arguments.get("agent") or "").strip()
        prompt = str(arguments.get("prompt") or "").strip()
        wait = bool(arguments.get("wait"))
        if not agent_ref or not prompt:
            return "Error: agent and prompt are required."

        client = GrokBotGatewayClient()
        agent_id = self.registry.resolve(agent_ref, gateway=client)
        if not agent_id:
            return f"Error: could not resolve Grok agent `{agent_ref}`."

        try:
            result = client.send_prompt(agent_id=agent_id, prompt=prompt, wait=wait)
        except GrokBotGatewayError as exc:
            return f"Error: {exc}"

        reply = result.get("reply")
        status = "accepted" if result.get("accepted") else "uncertain"
        lines = [
            f"Delegated to `{agent_id}` ({status}).",
        ]
        if wait:
            lines.append(f"Idle: {result.get('idle')}")
            if reply:
                lines.append(f"Reply:\n{reply[:1500]}")
        return "\n".join(lines)

    def _get_guild(self, guild_id: Any):
        try:
            gid = int(guild_id)
        except (TypeError, ValueError):
            return None
        return self.bot.get_guild(gid)


def public_mcp_base_url() -> str | None:
    """Optional advertised public URL for docs/logging."""
    raw = (os.getenv("MCP_PUBLIC_URL") or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return raw.rstrip("/")
