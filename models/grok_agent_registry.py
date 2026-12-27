##
## SORABOT, 2026
## grok_agent_registry.py
## File description:
## Persistent alias → Grok Bot agentId mapping stored as JSON.
##

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from models.grokbot_gateway import GrokBotGatewayClient, GrokBotGatewayError


def _normalize_alias(alias: str) -> str:
    cleaned = re.sub(r"\s+", " ", (alias or "").strip().lower())
    return cleaned


class GrokAgentRegistry:
    """
    Map human-friendly aliases (e.g. ``engineering``) to Grok Bot agent UUIDs.
    """

    def __init__(self, path: Path | None = None):
        root = Path(__file__).resolve().parents[1]
        self.path = path or (root / "data" / "grok_agents.json")

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"agents": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"agents": {}}
        if not isinstance(data, dict):
            return {"agents": {}}
        agents = data.get("agents")
        if not isinstance(agents, dict):
            data["agents"] = {}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def list_aliases(self) -> dict[str, dict[str, str]]:
        data = self._load()
        agents = data.get("agents") or {}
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
        raw = (alias_or_id or "").strip()
        if not raw:
            return None

        # Bare UUID / sand-subagent ids pass through unchanged.
        if re.fullmatch(r"[0-9a-fA-F-]{16,}|sand-subagent-[\w-]+", raw):
            return raw

        alias = _normalize_alias(raw)
        agents = self.list_aliases()
        if alias in agents:
            return agents[alias]["agent_id"]

        # Fuzzy: alias contained in registered key or name.
        for key, meta in agents.items():
            if alias == key or alias == _normalize_alias(meta.get("name") or ""):
                return meta["agent_id"]
            if alias in key or alias in _normalize_alias(meta.get("name") or ""):
                return meta["agent_id"]
        return None

    def set_alias(self, alias: str, agent_id: str, *, name: str | None = None) -> dict[str, str]:
        key = _normalize_alias(alias)
        agent_id = (agent_id or "").strip()
        if not key:
            raise ValueError("Alias is required.")
        if not agent_id:
            raise ValueError("agent_id is required.")

        data = self._load()
        agents = data.setdefault("agents", {})
        agents[key] = {
            "agent_id": agent_id,
            "name": (name or alias).strip() or key,
        }
        self._save(data)
        return agents[key]

    def remove_alias(self, alias: str) -> bool:
        key = _normalize_alias(alias)
        data = self._load()
        agents = data.setdefault("agents", {})
        if key not in agents:
            return False
        del agents[key]
        self._save(data)
        return True

    def resolve(
        self,
        alias_or_id: str,
        *,
        gateway: GrokBotGatewayClient | None = None,
    ) -> Optional[str]:
        """
        Resolve alias via registry, then fall back to live gateway roster by name.
        """
        resolved = self.get_agent_id(alias_or_id)
        if resolved:
            return resolved

        client = gateway or GrokBotGatewayClient()
        if not client.is_configured():
            return None

        needle = _normalize_alias(alias_or_id)
        try:
            for agent in client.list_agents():
                agent_id = str(agent.get("id") or agent.get("agentId") or "").strip()
                name = _normalize_alias(str(agent.get("name") or ""))
                if not agent_id:
                    continue
                if needle == name or needle == agent_id.lower() or needle in name:
                    return agent_id
        except GrokBotGatewayError:
            return None
        return None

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
                by_id[agent_id] = str(agent.get("name") or agent_id)

        data = self._load()
        agents = data.setdefault("agents", {})
        updated = 0
        for alias, payload in list(agents.items()):
            if isinstance(payload, str):
                agent_id = payload
                name = by_id.get(agent_id, alias)
                agents[alias] = {"agent_id": agent_id, "name": name}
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
