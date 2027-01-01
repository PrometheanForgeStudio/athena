"""Zip downloads of a selection. The browser downloads with a plain GET, and a selection
can be far too long for a URL, so it is posted first and fetched by a short-lived token."""

import secrets
import time
from dataclasses import dataclass

TTL = 60
"""Seconds to start the download in. The browser does it right away."""
MAX_TICKETS = 100


@dataclass(frozen=True)
class Selection:
    user_id: int
    location: int
    paths: tuple[str, ...]
    expires: float


class ZipTickets:
    """Kept in memory: a ticket only has to live until the download starts."""

    def __init__(self) -> None:
        self._tickets: dict[str, Selection] = {}

    def add(self, user_id: int, location: int, paths: list[str]) -> str:
        now = time.monotonic()
        for token in [t for t, s in self._tickets.items() if s.expires <= now]:
            del self._tickets[token]
        while len(self._tickets) >= MAX_TICKETS:
            del self._tickets[next(iter(self._tickets))]
        token = secrets.token_urlsafe(32)
        self._tickets[token] = Selection(user_id, location, tuple(paths), now + TTL)
        return token

    def get(self, token: str, user_id: int) -> Selection | None:
        """The selection, for the user who posted it only."""
        found = self._tickets.get(token)
        if found is None or found.user_id != user_id or found.expires <= time.monotonic():
            return None
        return found
