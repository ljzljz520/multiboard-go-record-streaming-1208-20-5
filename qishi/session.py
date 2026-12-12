"""Per-game ordered decode session.

A session is keyed by game_id and owns the reorder buffer for one
contest. It never waits on other tables: a result becomes viewable the
moment its own frame is complete and every seq below it has arrived.
"""

from .board import Board, IllegalMove, decode_point, encode_point

OPEN, CLOSED = "OPEN", "CLOSED"


class GameSession:
    def __init__(self, game_id, table, now=0.0, size=9):
        self.game_id = game_id
        self.table = table
        self.board = Board(size)
        self.state = OPEN
        self.expected = 0
        self.pending = {}  # seq -> datagram, out-of-order arrivals
        self.moves = []  # canonical applied move records (with captures)
        self.rejected = []
        self.result = None
        self.created_at = now
        self.closed_at = None
        self.first_seen = now
        self.last_progress = now

    def feed(self, dg, now=0.0):
        """Apply one fully reassembled datagram.

        Returns a list of events: ('applied', rec) / ('rejected', dg, err)
        / ('closed', result). Late or duplicate datagrams produce no event.
        """
        if dg["g"] != self.game_id:
            raise ValueError("session/game id mismatch")
        self.last_progress = now
        if self.state == CLOSED:
            return []  # archived game: old tail packets can never reopen it

        seq = dg["s"]
        if seq < self.expected:
            return []  # duplicate from a reconnect resend
        if seq > self.expected:
            self.pending[seq] = dg
            return []

        events = [self._consume(dg, now)]
        self.expected += 1

        # drain everything that has become contiguous
        while self.expected in self.pending:
            nxt = self.pending.pop(self.expected)
            events.append(self._consume(nxt, now))
            self.expected += 1

        if self.state == CLOSED:
            events.append(("closed", self.result))
        return events

    def _consume(self, dg, now):
        if dg.get("t") == "M":
            try:
                cap = self.board.play(dg["c"], decode_point(dg.get("p")))
            except IllegalMove as err:
                self.rejected.append({**dg, "err": str(err)})
                return ("rejected", dg, str(err))
            rec = {**dg, "cap": [encode_point(pt) for pt in cap]}
            self.moves.append(rec)
            return ("applied", rec)

        if dg.get("t") == "R":
            self.result = dg
            self.state = CLOSED
            self.closed_at = now
            return ("result", dg)

        self.rejected.append({**dg, "err": "unknown type"})
        return ("rejected", dg, "unknown type")

    def viewable(self):
        """True once the final result frame and its whole prefix are in."""
        return self.state == CLOSED

    def transcript(self):
        return [dict(rec) for rec in self.moves]

    def render(self):
        head = (
            f"table={self.table} game={self.game_id} [{self.state}] "
            f"moves={len(self.moves)}"
        )
        if self.state == CLOSED:
            r = self.result
            head += f"  RESULT {r['winner']} ({r['reason']})"
        return head + "\n" + self.board.render()
