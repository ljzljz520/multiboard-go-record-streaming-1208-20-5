"""In-process room: demultiplex interleaved datagrams into per-game
sessions and track which game each table is currently showing."""

import time

from .protocol import Framer, parse_dg
from .session import CLOSED, GameSession


class Room:
    def __init__(self, now=time.monotonic):
        self._now = now
        self.sessions = {}          # game_id -> GameSession
        self.table_game = {}        # table  -> current game_id
        self.archive = {}           # game_id -> closed GameSession
        self.closed_events = []     # (game_id, table, closed_at)
        self._framers = {}          # table  -> Framer (per connection)

    def feed_bytes(self, table, chunk):
        framer = self._framers.setdefault(table, Framer())
        events = []
        for raw in framer.feed(chunk):
            events.extend(self.feed_dg(table, parse_dg(raw)))
        return events

    def feed_dg(self, table, dg, now=None):
        now = self._now() if now is None else now
        gid = dg["g"]
        if gid not in self.sessions:
            # First sight of this game on this table claims the table.
            # A different gid on a table whose game already exists is a
            # channel switch; the previous session stays intact.
            self.sessions[gid] = GameSession(gid, table, now)
            self.table_game[table] = gid
        session = self.sessions[gid]

        events = session.feed(dg, now)

        if session.viewable() and gid not in self.archive:
            self.archive[gid] = session
            self.closed_events.append((gid, table, session.closed_at))
        return events

    def current_game(self, table):
        return self.table_game.get(table)

    def current_view(self, table):
        gid = self.table_game.get(table)
        return self.sessions.get(gid)

    def replay(self, game_id):
        """Open a finished contest from the archive without touching any
        live table's screen."""
        return self.archive[game_id]

    def paper_labels(self):
        """Slip printed for each table: which contest is really on it."""
        return {t: gid for t, gid in sorted(self.table_game.items())}

    def closed_ids(self):
        return [gid for gid, _, _ in self.closed_events]

    def waiters(self):
        """Open games still missing prefix or result datagrams."""
        return [gid for gid, s in self.sessions.items() if s.state != CLOSED]
