##
## SORABOT, 2026
## grok_proposals.py
## File description:
## Server-side store of Grok delegation proposals awaiting a button confirmation.
##

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

# A proposal must be confirmed within this delay (seconds).
PROPOSAL_TTL_SECONDS = 600
MAX_PENDING_PROPOSALS = 200


@dataclass(frozen=True)
class GrokProposal:
    """Exact delegation shown to the user; sent unchanged once confirmed."""

    proposal_id: str
    author_id: int
    channel_id: int
    agent_ref: str
    agent_id: str
    prompt: str
    wait: bool
    expires_at: float = field(compare=False)

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (now if now is not None else time.monotonic()) >= self.expires_at


class GrokProposalStore:
    """
    Thread-safe in-memory store. A proposal can be consumed only once,
    only by its author, and only before it expires.
    """

    def __init__(self, ttl_seconds: float = PROPOSAL_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._items: dict[str, GrokProposal] = {}
        self._lock = threading.Lock()

    def create(
        self,
        *,
        author_id: int,
        channel_id: int,
        agent_ref: str,
        agent_id: str,
        prompt: str,
        wait: bool = False,
    ) -> GrokProposal:
        proposal = GrokProposal(
            proposal_id=secrets.token_urlsafe(12),
            author_id=int(author_id),
            channel_id=int(channel_id),
            agent_ref=agent_ref,
            agent_id=agent_id,
            prompt=prompt,
            wait=bool(wait),
            expires_at=time.monotonic() + self.ttl_seconds,
        )
        with self._lock:
            self._purge_locked()
            while len(self._items) >= MAX_PENDING_PROPOSALS:
                oldest = min(self._items.values(), key=lambda item: item.expires_at)
                self._items.pop(oldest.proposal_id, None)
            self._items[proposal.proposal_id] = proposal
        return proposal

    def get(self, proposal_id: str) -> Optional[GrokProposal]:
        with self._lock:
            proposal = self._items.get(proposal_id)
            if proposal is None or proposal.is_expired():
                self._items.pop(proposal_id, None)
                return None
            return proposal

    def consume(self, proposal_id: str, user_id: int) -> Optional[GrokProposal]:
        """
        Atomically remove and return the proposal if ``user_id`` is its author
        and it has not expired. Return None otherwise (nothing is removed when
        another user tries).
        """
        with self._lock:
            proposal = self._items.get(proposal_id)
            if proposal is None:
                return None
            if proposal.is_expired():
                self._items.pop(proposal_id, None)
                return None
            if proposal.author_id != int(user_id):
                return None
            return self._items.pop(proposal_id)

    def discard(self, proposal_id: str) -> None:
        with self._lock:
            self._items.pop(proposal_id, None)

    def __len__(self) -> int:
        with self._lock:
            self._purge_locked()
            return len(self._items)

    def _purge_locked(self) -> None:
        now = time.monotonic()
        for key in [key for key, item in self._items.items() if item.is_expired(now)]:
            self._items.pop(key, None)
