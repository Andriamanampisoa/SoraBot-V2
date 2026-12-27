##
## SORABOT, 2026
## grok_access.py
## File description:
## Access control for Grok Bot features (chat delegation and /grok commands).
##

from __future__ import annotations

import os
from typing import Any


def allowed_grok_user_ids() -> set[int]:
    """
    Discord user IDs allowed to use Grok features, from ``GROK_ALLOWED_USER_IDS``
    (comma-separated). The bot application owner is always allowed.
    """
    raw = os.getenv("GROK_ALLOWED_USER_IDS") or ""
    result: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            result.add(int(part))
    return result


async def is_grok_authorized(bot: Any, user: Any) -> bool:
    """
    Return True when ``user`` may use Grok features.

    Bots are always refused. Humans are allowed when they own the bot
    application or are listed in ``GROK_ALLOWED_USER_IDS``.
    """
    if user is None or getattr(user, "bot", False):
        return False
    user_id = getattr(user, "id", None)
    if user_id is None:
        return False
    if int(user_id) in allowed_grok_user_ids():
        return True
    is_owner = getattr(bot, "is_owner", None)
    if is_owner is None:
        return False
    try:
        return bool(await is_owner(user))
    except Exception:
        return False
