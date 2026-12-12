"""Channel switch and reconnect.

Switch: table number unchanged, but a new game_id means a different
contest; late packets of the old game cannot close or overwrite the new
one. Reconnect: same game_id resumes the still-open original game and
deduplicates resent prefix packets.
"""

import unittest

from qishi import Room, RoomScreen, decode_transcript
from qishi.scenario import build_switch_reconnect_scenario


class SwitchReconnectTest(unittest.TestCase):
    def setUp(self):
        self.scn = build_switch_reconnect_scenario()
        self.streams = self.scn["streams"]
        self.truth = self.scn["truth"]
        self.room = Room()

    def _assert_matches_standalone(self, gid):
        board, moves, rejected = decode_transcript(self.streams[gid])
        session = self.room.sessions[gid]
        self.assertEqual(session.board.snapshot(), board.snapshot())
        self.assertEqual(
            [(m["c"], m["p"], m["cap"]) for m in session.moves],
            [(m["c"], m["p"], m["cap"]) for m in moves],
        )
        self.assertEqual(
            [(r["s"], r["err"]) for r in session.rejected],
            [(r["s"], r["err"]) for r in rejected],
        )
        self.assertEqual(session.result, self.truth[gid][1])

    def test_switch_keeps_table_number_but_changes_contest(self):
        room = self.room
        table = self.scn["switch"]["table"]
        old, new = self.scn["switch"]["old"], self.scn["switch"]["new"]
        old_stream, new_stream = self.streams[old], self.streams[new]

        # identical move prefixes: packets alone cannot name the contest
        self.assertEqual(
            [(d["c"], d["p"]) for d in old_stream[:6]],
            [(d["c"], d["p"]) for d in new_stream[:6]],
        )

        # old short game fully delivered and closed first
        for dg in old_stream:
            room.feed_dg(table, dg)
        self.assertEqual(room.current_game(table), old)
        self.assertTrue(room.sessions[old].viewable())
        old_archive = room.replay(old)

        # operator flips the channel: new game id takes the same table
        for dg in new_stream:
            room.feed_dg(table, dg)
        self.assertEqual(room.current_game(table), new)
        self.assertTrue(room.sessions[new].viewable())
        self._assert_matches_standalone(new)

        # old tail packet returns late: routed to the archived old game,
        # never reopens it and never shuts the new game
        tail = old_stream[-1]
        events = room.feed_dg(table, tail)
        self.assertEqual(events, [])
        self.assertEqual(room.current_game(table), new)
        self.assertTrue(room.sessions[new].viewable())
        self.assertIs(room.replay(old), old_archive)

        # paper slip on the table names the contest really being shown
        self.assertEqual(room.paper_labels()[table], new)

    def test_reconnect_resumes_open_game_with_dedup(self):
        room = self.room
        table = self.scn["reconnect"]["table"]
        gid = self.scn["reconnect"]["game"]
        stream = self.streams[gid]
        cut = len(stream) // 2

        # connection drops halfway; result never arrived, game stays open
        for dg in stream[:cut]:
            room.feed_dg(table, dg)
        session = room.sessions[gid]
        self.assertEqual(session.state, "OPEN")
        moves_before = len(session.moves)

        # reconnect: server resends from the beginning before the tail
        resent = list(stream[:cut]) + list(stream[cut:])
        for dg in resent:
            room.feed_dg(table, dg)

        self.assertEqual(room.current_game(table), gid)  # same contest
        self.assertTrue(session.viewable())
        rejected_seqs = {r["s"] for r in session.rejected}
        tail_accepted = len([
            d for d in stream[cut:]
            if d.get("t") == "M" and d["s"] not in rejected_seqs
        ])
        self.assertEqual(len(session.moves), moves_before + tail_accepted)
        self._assert_matches_standalone(gid)

    def test_screen_shows_final_markers_and_replay(self):
        room = self.room
        for table, gid in self.scn["tables"].items():
            for dg in self.streams[gid]:
                room.feed_dg(table, dg)
        screen = RoomScreen(room, self.scn["tables"].keys())
        wall = screen.render_wall()
        for table in self.scn["tables"]:
            self.assertIn(f"TABLE {table} [FINAL]", wall)
        for table, gid in self.scn["tables"].items():
            self._assert_matches_standalone(gid)


if __name__ == "__main__":
    unittest.main()
