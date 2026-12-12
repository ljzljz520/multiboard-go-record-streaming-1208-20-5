"""Table-scoped stream demultiplexer for the league confirmation flow.

The original :class:`qishi.room.Room` keys decoded sessions by ``game_id``
alone, which is correct for the capture scenarios where one 局号 names one
contest. The league extension adds the seat-swap case: two physical tables
may share one 局号 after the teams exchange seats. This hub therefore keys
every decoder by the composite ``(table, game_id)`` and keeps one byte framer
per physical table connection. The table number is the explicit routing key
from the very first chunk — it is never inferred from a game id.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .league import TableOutcome
from .protocol import Framer, parse_dg
from .session import GameSession


class TableStreamHub:
    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self.framers: dict[int, Framer] = {}
        self.sessions: dict[tuple[int, str], GameSession] = {}
        self.table_game: dict[int, str] = {}
        self.bytes_seen: dict[int, int] = {}

    def feed_bytes(self, table: int, chunk: bytes, now: float | None = None):
        framer = self.framers.setdefault(table, Framer())
        self.bytes_seen[table] = self.bytes_seen.get(table, 0) + len(chunk)
        events = []
        for raw in framer.feed(chunk):
            events.extend(self.feed_dg(table, parse_dg(raw), now))
        return events

    def feed_dg(self, table: int, dg: dict[str, Any], now: float | None = None):
        stamp = self._now() if now is None else now
        gid = dg["g"]
        key = (table, gid)
        session = self.sessions.get(key)
        if session is None:
            session = GameSession(gid, table, stamp)
            self.sessions[key] = session
        self.table_game[table] = gid
        return session.feed(dg, stamp)

    def session(self, table: int, game_id: str) -> GameSession | None:
        return self.sessions.get((table, game_id))

    def outcome(self, table: int, game_id: str) -> TableOutcome | None:
        session = self.session(table, game_id)
        if session is None or not session.viewable():
            return None
        return TableOutcome.from_session(session)

    def closed_keys(self) -> list[tuple[int, str]]:
        return [key for key, s in self.sessions.items() if s.viewable()]

    def open_keys(self) -> list[tuple[int, str]]:
        return [key for key, s in self.sessions.items() if not s.viewable()]

    def partial_bytes(self, table: int) -> int:
        framer = self.framers.get(table)
        return framer.partial() if framer else 0
