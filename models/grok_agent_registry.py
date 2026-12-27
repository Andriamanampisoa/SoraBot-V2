##
## SORABOT, 2026
## grok_agent_registry.py
## File description:
## Persistent alias → Grok Bot agentId mapping stored as JSON.
##

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError
from models.json_storage import JsonStorageError, atomic_write_json, lock_for, read_json

MAX_ALIAS_LENGTH = 64
AGENT_ID_PATTERN = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{3,127}")


class GrokRegistryError(RuntimeError):
    """Raised when the alias registry file cannot be read safely."""


def _normalize_alias(alias: str) -> str:
    return re.sub(r"\s+", " ", (alias or "").strip().lower())


class GrokAgentRegistry:
    """
    Map human-friendly aliases (e.g. ``engineering``) to Grok Bot agent UUIDs.

    Only registered agents can be resolved: delegation never targets an
    agent the bot owner has not explicitly mapped.
    """

    def __init__(self, path: Path | None = None):
        root = Path(__file__).resolve().parents[1]
        self.path = path or (root / "data" / "grok_agents.json")
        self._lock = lock_for(self.path)

    def _load(self) -> dict[str, Any]:
        try:
            data = read_json(self.path, default={"agents": {}})
        except JsonStorageError as exc:
            raise GrokRegistryError(
                f"Grok agent registry is unreadable ({self.path.name}); fix or remove the file."
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("agents", {}), dict):
            raise GrokRegistryError(
                f"Grok agent registry has an unexpected format ({self.path.name})."
            )
        data.setdefault("agents", {})
        return data

    def _save(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.path, data)

    def list_aliases(self) -> dict[str, dict[str, str]]:
        with self._lock:
            agents = self._load().get("agents") or {}
        result: dict[str, dict[str, str]] = {}
        for alias, payload in agents.items():
            if isinstance(payload, str):
                result[alias] = {"agent_id": payload, "name": alias}
            elif isinstance(payload, dict) and payload.get("agent_id"):
                result[alias] = {
                    "agent_id": str(payload["agent_id"]),
                    "name": str(payload.get("name") or alias),
                }
        return result

    def get_agent_id(self, alias_or_id: str) -> Optional[str]:
        """
        Resolve a reference to a registered agent id.

        Exact matches win (alias, display name, then registered agent id).
        A partial match is accepted only when it is unique; ambiguous partial
        matches return None.
        """
        raw = (alias_or_id or "").strip()
        if not raw:
            return None
        needle = _normalize_alias(raw)
        agents = self.list_aliases()

        if needle in agents:
            return agents[needle]["agent_id"]

        exact = {
            meta["agent_id"]
            for key, meta in agents.items()
            if needle == _normalize_alias(meta.get("name") or "")
            or needle == meta["agent_id"].strip().lower()
        }
        if len(exact) == 1:
            return exact.pop()
        if len(exact) > 1:
            return None

        partial = {
            meta["agent_id"]
            for key, meta in agents.items()
            if needle in key or needle in _normalize_alias(meta.get("name") or "")
        }
        if len(partial) == 1:
            return partial.pop()
        return None

    def resolve(self, alias_or_id: str, *, gateway: GrokBotGatewayClient | None = None) -> Optional[str]:
        """Resolve a reference against registered agents only (``gateway`` is ignored)."""
        return self.get_agent_id(alias_or_id)

    def set_alias(self, alias: str, agent_id: str, *, name: str | None = None) -> dict[str, str]:
        key = _normalize_alias(alias)
        agent_id = (agent_id or "").strip()
        if not key:
            raise ValueError("Alias is required.")
        if len(key) > MAX_ALIAS_LENGTH:
            raise ValueError(f"Alias is too long (max {MAX_ALIAS_LENGTH} characters).")
        if not agent_id:
            raise ValueError("agent_id is required.")
        if not AGENT_ID_PATTERN.fullmatch(agent_id):
            raise ValueError("agent_id has an invalid format.")

        with self._lock:
            data = self._load()
            agents = data.setdefault("agents", {})
            agents[key] = {
                "agent_id": agent_id,
                "name": ((name or alias).strip() or key)[:MAX_ALIAS_LENGTH],
            }
            self._save(data)
            return dict(agents[key])

    def remove_alias(self, alias: str) -> bool:
        key = _normalize_alias(alias)
        with self._lock:
            data = self._load()
            agents = data.setdefault("agents", {})
            if key not in agents:
                return False
            del agents[key]
            self._save(data)
            return True

    def format_list(self) -> str:
        aliases = self.list_aliases()
        if not aliases:
            return "No Grok Bot agent aliases registered yet."
        lines = ["Registered Grok Bot agents:"]
        for alias, meta in sorted(aliases.items()):
            lines.append(f"- `{alias}` → `{meta['agent_id']}` ({meta.get('name') or alias})")
        return "\n".join(lines)

    def sync_names_from_gateway(self, gateway: GrokBotGatewayClient | None = None) -> int:
        """
        Refresh display names for known agent IDs from the live roster.
        Returns the number of aliases updated.
        """
        client = gateway or GrokBotGatewayClient()
        if not client.is_configured():
            return 0

        try:
            roster = client.list_agents()
        except GrokBotGatewayError:
            return 0

        by_id = {}
        for agent in roster:
            agent_id = str(agent.get("id") or agent.get("agentId") or "").strip()
            if agent_id:
                by_id[agent_id] = str(agent.get("name") or agent_id)[:MAX_ALIAS_LENGTH]

        with self._lock:
            data = self._load()
            agents = data.setdefault("agents", {})
            updated = 0
            for alias, payload in list(agents.items()):
                if isinstance(payload, str):
                    agent_id = payload
                    agents[alias] = {"agent_id": agent_id, "name": by_id.get(agent_id, alias)}
                    updated += 1
                    continue
                if not isinstance(payload, dict):
                    continue
                agent_id = str(payload.get("agent_id") or "").strip()
                if agent_id in by_id and payload.get("name") != by_id[agent_id]:
                    payload["name"] = by_id[agent_id]
                    updated += 1
            if updated:
                self._save(data)
            return updated
