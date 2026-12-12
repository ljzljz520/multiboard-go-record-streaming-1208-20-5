"""Room wall screen: one independent board per table plus end markers."""

from .session import CLOSED

MARK = {CLOSED: "[FINAL]"}


class RoomScreen:
    def __init__(self, room, tables):
        self.room = room
        self.tables = list(tables)
        self.replay_game = None  # game_id an operator has opened for review

    def show_table(self, table):
        session = self.room.current_view(table)
        if session is None:
            return f"TABLE {table}: (no signal)"
        lines = [f"TABLE {table} {MARK.get(session.state, '[LIVE]')}", session.render()]
        return "\n".join(lines)

    def open_replay(self, game_id):
        self.replay_game = game_id  # finished game viewable on demand
        return self.room.replay(game_id)

    def render_wall(self):
        blocks = []
        for table in self.tables:
            blocks.append(self.show_table(table))
        if self.replay_game is not None:
            session = self.room.replay(self.replay_game)
            blocks.append(f"REPLAY {self.replay_game}\n" + session.render())
        return "\n\n".join(blocks)
