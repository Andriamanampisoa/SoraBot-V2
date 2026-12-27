##
## SORABOT, 2026
## mcp_server.py
## File description:
## Remote MCP HTTP server so Grok Bot can call SoraBot tools over HTTPS.
##

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlparse

import discord
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from models.discord_event_tools import (
    describe_missing_fields,
    missing_event_fields,
    normalize_event_payload,
)
from models.grok_agent_registry import GrokAgentRegistry, GrokRegistryError
from models.grokbot_gateway import MAX_PROMPT_LENGTH, GrokBotGatewayClient, GrokBotGatewayError
from models.mcp_github import McpGitHubClient, McpGitHubError

logger = logging.getLogger("sorabot.mcp")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "sorabot", "version": "1.1.0"}

MIN_AUTH_TOKEN_LENGTH = 32
MAX_BODY_BYTES = 64 * 1024
MAX_BATCH_SIZE = 10
MAX_CONCURRENT_BLOCKING_CALLS = 4
TRUSTED_PROXY_HOSTS = {"127.0.0.1", "::1"}
DISCORD_MESSAGE_LIMIT = 2000


class ToolInputError(ValueError):
    """Invalid tool arguments; the message is returned to the MCP client."""


# --------------------------------------------------------------------------- #
# Configuration helpers
# --------------------------------------------------------------------------- #

def _env_flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_id_list(raw: str | None) -> set[int]:
    result: set[int] = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


def allowed_guild_ids() -> set[int]:
    """Guilds the MCP Discord tools may act on (``MCP_ALLOWED_GUILD_IDS``)."""
    return _parse_id_list(os.getenv("MCP_ALLOWED_GUILD_IDS"))


def _origin_of(url: str) -> str | None:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".lower()


def allowed_origins() -> set[str]:
    """
    Origins accepted when a client sends an ``Origin`` header:
    ``MCP_ALLOWED_ORIGINS`` (comma-separated), otherwise the origin of ``MCP_PUBLIC_URL``.
    """
    configured = {
        origin
        for origin in (_origin_of(item) for item in (os.getenv("MCP_ALLOWED_ORIGINS") or "").split(","))
        if origin
    }
    if configured:
        return configured
    public = _origin_of(os.getenv("MCP_PUBLIC_URL") or "")
    return {public} if public else set()


def public_mcp_base_url() -> str | None:
    """Optional advertised public URL for docs/logging."""
    raw = (os.getenv("MCP_PUBLIC_URL") or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return raw.rstrip("/")


def tokens_match(provided: str, expected: str) -> bool:
    """Constant-time comparison on SHA-256 digests (no length leak, no TypeError on non-ASCII)."""
    left = hashlib.sha256(provided.encode("utf-8", errors="surrogateescape")).digest()
    right = hashlib.sha256(expected.encode("utf-8", errors="surrogateescape")).digest()
    return hmac.compare_digest(left, right)


# --------------------------------------------------------------------------- #
# Argument validation
# --------------------------------------------------------------------------- #

def require_str(arguments: dict[str, Any], name: str, *, max_length: int, required: bool = True) -> str | None:
    value = arguments.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ToolInputError(f"`{name}` is required.")
        return None
    if not isinstance(value, str):
        raise ToolInputError(f"`{name}` must be a string.")
    value = value.strip()
    if len(value) > max_length:
        raise ToolInputError(f"`{name}` is too long (max {max_length} characters).")
    return value


def require_snowflake(arguments: dict[str, Any], name: str, *, required: bool = True) -> int | None:
    value = arguments.get(name)
    if value is None or value == "":
        if required:
            raise ToolInputError(f"`{name}` is required.")
        return None
    if isinstance(value, bool):
        raise ToolInputError(f"`{name}` must be a Discord ID.")
    text = str(value).strip()
    if not text.isdigit() or not 15 <= len(text) <= 21:
        raise ToolInputError(f"`{name}` must be a Discord ID.")
    return int(text)


def optional_bool(arguments: dict[str, Any], name: str, *, default: bool = False) -> bool:
    value = arguments.get(name, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ToolInputError(f"`{name}` must be a boolean (true or false).")
    return value


def bounded_int(arguments: dict[str, Any], name: str, *, default: int, minimum: int, maximum: int) -> int:
    value = arguments.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolInputError(f"`{name}` must be an integer.")
    if not minimum <= value <= maximum:
        raise ToolInputError(f"`{name}` must be between {minimum} and {maximum}.")
    return value


# --------------------------------------------------------------------------- #
# HTTP middleware
# --------------------------------------------------------------------------- #

class SlidingWindowLimiter:
    """Per-key sliding window counter with bounded memory."""

    def __init__(self, *, limit: int, window: float, max_keys: int = 10_000):
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._hits: dict[str, list[float]] = {}
        self._last_purge = time.monotonic()

    def _purge(self, now: float) -> None:
        if now - self._last_purge < self.window and len(self._hits) < self.max_keys:
            return
        self._last_purge = now
        for key in [k for k, stamps in self._hits.items() if not stamps or now - stamps[-1] >= self.window]:
            del self._hits[key]
        while len(self._hits) >= self.max_keys:
            self._hits.pop(next(iter(self._hits)))

    def blocked(self, key: str) -> bool:
        """Return True when ``key`` already reached the limit (does not record a hit)."""
        now = time.monotonic()
        stamps = [stamp for stamp in self._hits.get(key, []) if now - stamp < self.window]
        if stamps:
            self._hits[key] = stamps
        else:
            self._hits.pop(key, None)
        return len(stamps) >= self.limit

    def hit(self, key: str) -> bool:
        """Record a hit; return True when the limit is exceeded."""
        now = time.monotonic()
        self._purge(now)
        if self.blocked(key):
            return True
        self._hits.setdefault(key, []).append(now)
        return False


def client_ip(request: Request) -> str:
    host = request.client.host if request.client else "unknown"
    if host in TRUSTED_PROXY_HOSTS:
        forwarded = (request.headers.get("x-real-ip") or "").strip()
        if forwarded:
            return forwarded[:64]
    return host


class BearerAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, token: str, origins: set[str] | None = None):
        super().__init__(app)
        self.expected = f"Bearer {token}"
        self.token_set = bool(token)
        self.origins = origins or set()
        self.requests = SlidingWindowLimiter(limit=60, window=60.0)
        self.auth_failures = SlidingWindowLimiter(limit=10, window=300.0)

    async def dispatch(self, request: Request, call_next):
        if request.url.path in {"/health", "/"}:
            return await call_next(request)

        ip = client_ip(request)
        if self.auth_failures.blocked(ip) or self.requests.hit(ip):
            return JSONResponse({"error": "rate_limited"}, status_code=429)

        origin = request.headers.get("origin")
        if origin is not None and origin.strip().lower().rstrip("/") not in self.origins:
            return JSONResponse({"error": "forbidden_origin"}, status_code=403)

        auth = request.headers.get("authorization", "")
        if not self.token_set or not tokens_match(auth, self.expected):
            self.auth_failures.hit(ip)
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        length = request.headers.get("content-length")
        if length is not None:
            try:
                if int(length) > MAX_BODY_BYTES:
                    return JSONResponse({"error": "payload_too_large"}, status_code=413)
            except ValueError:
                return JSONResponse({"error": "bad_request"}, status_code=400)
        return await call_next(request)


# --------------------------------------------------------------------------- #
# Embedded uvicorn
# --------------------------------------------------------------------------- #

def _embedded_server_class():
    import uvicorn

    class EmbeddedUvicornServer(uvicorn.Server):
        """uvicorn server that leaves SIGINT/SIGTERM handling to the Discord bot."""

        @contextlib.contextmanager
        def capture_signals(self):
            yield

        def install_signal_handlers(self) -> None:  # older uvicorn versions
            return None

    return EmbeddedUvicornServer


# --------------------------------------------------------------------------- #
# MCP server
# --------------------------------------------------------------------------- #

class SoraBotMCPServer:
    """
    Minimal MCP JSON-RPC endpoint (initialize / tools/list / tools/call)
    compatible with remote connectors that speak Streamable HTTP style POST.
    """

    def __init__(self, bot):
        self.bot = bot
        self.registry = GrokAgentRegistry()
        self.host = (os.getenv("MCP_HOST") or "127.0.0.1").strip()
        self.token = (os.getenv("MCP_AUTH_TOKEN") or "").strip()
        self.port: int | None = None
        self._server = None
        self._task: asyncio.Task | None = None
        self._semaphore: asyncio.Semaphore | None = None

    def disabled_reason(self) -> str | None:
        if not _env_flag("MCP_ENABLED"):
            return "MCP server disabled (set MCP_ENABLED=true and MCP_AUTH_TOKEN)."
        if len(self.token) < MIN_AUTH_TOKEN_LENGTH:
            return f"MCP server disabled: MCP_AUTH_TOKEN must be at least {MIN_AUTH_TOKEN_LENGTH} characters."
        try:
            port = int((os.getenv("MCP_PORT") or "8765").strip())
        except ValueError:
            return "MCP server disabled: MCP_PORT must be an integer."
        if not 1 <= port <= 65535:
            return "MCP server disabled: MCP_PORT must be between 1 and 65535."
        self.port = port
        return None

    def is_enabled(self) -> bool:
        return self.disabled_reason() is None

    def build_app(self) -> Starlette:
        middleware = [Middleware(BearerAuthMiddleware, token=self.token, origins=allowed_origins())]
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
        reason = self.disabled_reason()
        if reason:
            print(reason)
            return

        import uvicorn

        config = uvicorn.Config(
            self.build_app(),
            host=self.host,
            port=self.port,
            log_level="info",
            access_log=False,
        )
        self._server = _embedded_server_class()(config)
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_BLOCKING_CALLS)
        self._task = asyncio.create_task(self._server.serve(), name="sorabot-mcp")

        deadline = time.monotonic() + 10.0
        while not self._server.started and not self._task.done() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)

        if self._task.done():
            exc = self._task.exception() if not self._task.cancelled() else None
            logger.error("MCP server failed to start: %r", exc)
            print("MCP server failed to start (see logs).")
            self._task = None
            self._server = None
            return
        if not self._server.started:
            print("MCP server is still starting (no listen confirmation after 10s).")
            return
        print(f"MCP server listening on http://{self.host}:{self.port}/mcp")

    async def stop(self) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=5.0)
        except asyncio.TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        except Exception as exc:
            logger.warning("MCP server stopped with an error: %r", exc)
        finally:
            self._task = None
            self._server = None

    async def _handle_root(self, request: Request) -> JSONResponse:
        return JSONResponse({"name": "SoraBot MCP", "mcp": "/mcp", "health": "/health"})

    async def _handle_health(self, request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "bot_ready": self.bot.is_ready()})

    async def _handle_mcp(self, request: Request) -> Response:
        if request.method == "GET":
            # No server-initiated SSE stream is offered.
            return Response(status_code=405, headers={"Allow": "POST, DELETE"})

        if request.method == "DELETE":
            return Response(status_code=204)

        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return JSONResponse({"error": "payload_too_large"}, status_code=413)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status_code=400,
            )

        if isinstance(payload, list):
            if not payload or len(payload) > MAX_BATCH_SIZE:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": f"Invalid Request: batches must contain 1 to {MAX_BATCH_SIZE} items",
                        },
                    },
                    status_code=400,
                )
            responses = [await self._dispatch_rpc(item) for item in payload]
            responses = [item for item in responses if item is not None]
            if not responses:
                return Response(status_code=202)
            return JSONResponse(responses)

        result = await self._dispatch_rpc(payload)
        if result is None:
            return Response(status_code=202)
        return JSONResponse(result)

    async def _dispatch_rpc(self, message: Any) -> Optional[dict[str, Any]]:
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        is_notification = "id" not in message

        try:
            if not isinstance(params, dict):
                raise ToolInputError("params must be an object")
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
                name = params.get("name")
                arguments = params.get("arguments")
                if arguments is None:
                    arguments = {}
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise ToolInputError("tools/call requires a string `name` and an object `arguments`")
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
                    "error": {"code": -32601, "message": "Method not found"},
                }
        except ToolInputError as exc:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": f"Invalid params: {exc}"}}
        except Exception:
            logger.exception("MCP request failed (method=%s)", method)
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": "Internal error"}}

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "list_guilds",
                "description": "List the allowed Discord guilds the SoraBot is in.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "list_voice_channels",
                "description": "List voice and stage channels for an allowed guild.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"guild_id": {"type": "string", "description": "Discord guild snowflake"}},
                    "required": ["guild_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "create_scheduled_event",
                "description": (
                    "Create a Discord scheduled event in an allowed guild. "
                    "Provide ISO-8601 start_time (Europe/Paris offset preferred)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "guild_id": {"type": "string"},
                        "name": {"type": "string", "maxLength": 100},
                        "start_time": {"type": "string"},
                        "end_time": {"type": "string"},
                        "entity_type": {"type": "string", "enum": ["external", "voice", "stage"]},
                        "location": {"type": "string", "maxLength": 100},
                        "channel_id": {"type": "string"},
                        "description": {"type": "string", "maxLength": 1000},
                    },
                    "required": ["guild_id", "name", "start_time", "entity_type"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "send_forum_message",
                "description": "Post a message in an existing thread of the configured bot-chat forum.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "thread_id": {"type": "string"},
                        "content": {"type": "string", "maxLength": DISCORD_MESSAGE_LIMIT},
                    },
                    "required": ["thread_id", "content"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "github_list_open_prs",
                "description": "List open pull requests for an allowlisted GitHub repository.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    },
                    "required": ["owner", "repo"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "github_create_branch",
                "description": "Create a branch from the default branch of an allowlisted GitHub repository.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "branch": {"type": "string", "maxLength": 100},
                    },
                    "required": ["owner", "repo", "branch"],
                    "additionalProperties": False,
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
                    "Send a task prompt to a registered Grok Bot agent via the Tailscale gateway. "
                    "Use an alias from list_grok_agents."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "agent": {"type": "string", "description": "Registered alias or agent id"},
                        "prompt": {"type": "string", "maxLength": MAX_PROMPT_LENGTH},
                        "wait": {"type": "boolean", "default": False},
                    },
                    "required": ["agent", "prompt"],
                    "additionalProperties": False,
                },
            },
        ]

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        async_handlers: dict[str, Callable[[dict[str, Any]], Awaitable[str]]] = {
            "list_guilds": self._tool_list_guilds,
            "list_voice_channels": self._tool_list_voice_channels,
            "create_scheduled_event": self._tool_create_scheduled_event,
            "send_forum_message": self._tool_send_forum_message,
        }
        blocking_handlers: dict[str, Callable[[dict[str, Any]], str]] = {
            "github_list_open_prs": self._tool_github_list_open_prs,
            "github_create_branch": self._tool_github_create_branch,
            "list_grok_agents": self._tool_list_grok_agents,
            "delegate_to_grok_agent": self._tool_delegate_to_grok_agent,
        }
        try:
            if name in async_handlers:
                return str(await async_handlers[name](arguments))
            if name in blocking_handlers:
                return str(await self._run_blocking(blocking_handlers[name], arguments))
        except ToolInputError as exc:
            return f"Error: {exc}"
        return "Error: unknown tool."

    async def _run_blocking(self, func: Callable[[dict[str, Any]], str], arguments: dict[str, Any]) -> str:
        """Run network/file I/O in a worker thread so Discord and MCP stay responsive."""
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_BLOCKING_CALLS)
        async with self._semaphore:
            return await asyncio.to_thread(func, arguments)

    # ----------------------------- Discord tools ----------------------------- #

    def _get_allowed_guild(self, arguments: dict[str, Any]):
        guild_id = require_snowflake(arguments, "guild_id")
        if guild_id not in allowed_guild_ids():
            raise ToolInputError("guild not allowed (see MCP_ALLOWED_GUILD_IDS).")
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            raise ToolInputError("guild not found.")
        return guild

    async def _tool_list_guilds(self, arguments: dict[str, Any]) -> str:
        if not self.bot.is_ready():
            return "Error: Discord bot is not ready yet."
        allowed = allowed_guild_ids()
        if not allowed:
            return "Error: Discord tools are disabled (set MCP_ALLOWED_GUILD_IDS)."
        lines = [f"- {guild.name} (`{guild.id}`)" for guild in self.bot.guilds if guild.id in allowed]
        return "\n".join(lines) if lines else "No allowed guilds."

    async def _tool_list_voice_channels(self, arguments: dict[str, Any]) -> str:
        guild = self._get_allowed_guild(arguments)
        lines = ["Voice channels:"]
        lines.extend(f"- #{channel.name} (`{channel.id}`)" for channel in guild.voice_channels)
        lines.append("Stage channels:")
        lines.extend(f"- #{channel.name} (`{channel.id}`)" for channel in guild.stage_channels)
        return "\n".join(lines)

    async def _tool_create_scheduled_event(self, arguments: dict[str, Any]) -> str:
        guild = self._get_allowed_guild(arguments)
        entity_type = require_str(arguments, "entity_type", max_length=10)
        if entity_type not in {"external", "voice", "stage"}:
            raise ToolInputError("`entity_type` must be external, voice or stage.")
        channel_id = require_snowflake(arguments, "channel_id", required=False)

        payload = normalize_event_payload(
            {
                "name": require_str(arguments, "name", max_length=100),
                "description": require_str(arguments, "description", max_length=1000, required=False),
                "start_time": require_str(arguments, "start_time", max_length=40),
                "end_time": require_str(arguments, "end_time", max_length=40, required=False),
                "entity_type": entity_type,
                "location": require_str(arguments, "location", max_length=100, required=False),
                "channel_id": channel_id,
            }
        )
        missing = missing_event_fields(payload)
        if missing:
            return f"Error: incomplete event payload, missing: {describe_missing_fields(missing)}."

        try:
            event = await self.bot._create_scheduled_event(
                guild,
                payload,
                reason="Created via SoraBot MCP (Grok Bot)",
            )
        except (ValueError, PermissionError) as exc:
            return f"Error: could not create event: {exc}"
        except discord.HTTPException as exc:
            logger.warning("MCP event creation failed: %r", exc)
            return "Error: Discord refused the event creation."

        url = getattr(event, "url", None) or f"https://discord.com/events/{guild.id}/{event.id}"
        return f"Event created: {event.name}\n{url}"

    async def _tool_send_forum_message(self, arguments: dict[str, Any]) -> str:
        thread_id = require_snowflake(arguments, "thread_id")
        content = require_str(arguments, "content", max_length=DISCORD_MESSAGE_LIMIT)

        channel = self.bot.get_channel(thread_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(thread_id)
            except discord.HTTPException:
                return "Error: thread not found."

        if not isinstance(channel, discord.Thread) or channel.guild is None:
            return "Error: target must be a thread of the bot-chat forum."
        if channel.guild.id not in allowed_guild_ids():
            return "Error: guild not allowed (see MCP_ALLOWED_GUILD_IDS)."
        forum_id = self.bot._get_guild_setting_int(channel.guild.id, "bot_chat_channel_id", "BOT_CHAT_CHANNEL_ID")
        if not forum_id or channel.parent_id != forum_id:
            return "Error: target must be a thread of the configured bot-chat forum."

        try:
            message = await channel.send(content, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("MCP forum message failed: %r", exc)
            return "Error: Discord refused the message."
        return f"Message sent in `{thread_id}` (message id `{message.id}`)."

    # --------------------------- Blocking tools ---------------------------- #

    def _tool_github_list_open_prs(self, arguments: dict[str, Any]) -> str:
        owner = require_str(arguments, "owner", max_length=39)
        repo = require_str(arguments, "repo", max_length=100)
        limit = bounded_int(arguments, "limit", default=20, minimum=1, maximum=50)
        try:
            result = McpGitHubClient().list_open_pull_requests(owner, repo, limit=limit)
        except McpGitHubError as exc:
            return f"Error: {exc}"
        return json.dumps(result, ensure_ascii=False, indent=2)

    def _tool_github_create_branch(self, arguments: dict[str, Any]) -> str:
        owner = require_str(arguments, "owner", max_length=39)
        repo = require_str(arguments, "repo", max_length=100)
        branch = require_str(arguments, "branch", max_length=100)
        try:
            result = McpGitHubClient().create_branch(owner, repo, branch)
        except McpGitHubError as exc:
            return f"Error: {exc}"
        return json.dumps(result, ensure_ascii=False, indent=2)

    def _tool_list_grok_agents(self, arguments: dict[str, Any]) -> str:
        try:
            lines = [self.registry.format_list()]
        except GrokRegistryError as exc:
            return f"Error: {exc}"
        client = GrokBotGatewayClient()
        if not client.is_configured():
            lines.append("\nGateway not configured on SoraBot.")
            return "\n".join(lines)
        try:
            live = client.list_agents()
            lines.append("\nLive gateway roster:")
            for agent in live[:30]:
                agent_id = agent.get("id") or agent.get("agentId") or "?"
                name = str(agent.get("name") or "(unnamed)")[:80]
                lines.append(f"- {name} (`{agent_id}`)")
        except GrokBotGatewayError as exc:
            lines.append(f"\nGateway error: {exc}")
        return "\n".join(lines)

    def _tool_delegate_to_grok_agent(self, arguments: dict[str, Any]) -> str:
        agent_ref = require_str(arguments, "agent", max_length=128)
        prompt = require_str(arguments, "prompt", max_length=MAX_PROMPT_LENGTH)
        wait = optional_bool(arguments, "wait")

        try:
            agent_id = self.registry.resolve(agent_ref)
        except GrokRegistryError as exc:
            return f"Error: {exc}"
        if not agent_id:
            return f"Error: `{agent_ref}` is not a registered Grok agent (or is ambiguous)."

        client = GrokBotGatewayClient()
        try:
            result = client.send_prompt(agent_id=agent_id, prompt=prompt, wait=wait)
        except GrokBotGatewayError as exc:
            return f"Error: {exc}"

        status = "accepted" if result.get("accepted") else "uncertain"
        lines = [f"Delegated to `{agent_id}` ({status})."]
        if wait:
            lines.append(f"Idle: {result.get('idle')}")
            reply = result.get("reply")
            if reply:
                lines.append(f"Reply:\n{reply[:1500]}")
        return "\n".join(lines)
